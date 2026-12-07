"""Milestone 5 phase 5.5: event-driven jobs (vault changed -> brain.sync, PR merged -> review.merged)."""
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

import app.job_queue  # noqa: F401 - registers the jobs / schedules tables before the engine fixture
from app import escalations
from app.job_contract import JobState
from app.job_queue import SqlJobQueue
from app.job_scheduler.events import (MAX_EVENTS_PER_LOOK, PR_MERGED, VAULT_CHANGED, Event, EventWatcher,
                                      MergedPrSource, SettingsEventStore, VaultChangedSource, event_key,
                                      run_git, set_enabled)
from app.merge_review import parse_numstat, review_files, review_merge
from app.models import AuditLog
from app.worker_runtime import Worker, WorkerSettings
from app.worker_runtime.system_jobs import HANDLERS, SystemJobError
from fakes_scheduler import FakeQueue, Pause
from worker_helpers import sessions

UTC = timezone.utc
T0 = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)


class MemStore:
    def __init__(self, enabled=None):
        self.state, self.on = {}, dict(enabled or {})

    def get_state(self, source):
        return self.state.get(source)

    def set_state(self, source, state):
        if state is None:
            self.state.pop(source, None)
        else:
            self.state[source] = dict(state)

    def enabled(self):
        return dict(self.on)


class Scripted:
    """A source that returns what the test tells it to."""
    key, kind = "scripted", "brain.sync"

    def __init__(self):
        self.next = []
        self.looks = []

    def look(self, state, now):
        self.looks.append(state)
        if state is None:
            return [], {"n": 0}
        found, self.next = self.next, []
        return found, {"n": state["n"] + len(found)}


def watcher(sources, store=None, queue=None, paused=False, ev=None):
    q = queue or FakeQueue()
    st = store or MemStore({s.key: True for s in sources})
    sink = ev if ev is not None else []
    return EventWatcher(q, sources, st, Pause(paused), lambda a, t, d: sink.append((a, t, d))), q, st, sink


# ---------- the watcher ----------
def test_first_look_takes_a_baseline_then_one_job_per_event():
    src = Scripted()
    w, q, st, ev = watcher([src])
    assert w.tick(T0).enqueued == [] and st.get_state("scripted") == {"n": 0}
    src.next = [Event("a", {"x": 1})]
    jobs = w.tick(T0 + timedelta(minutes=1)).enqueued
    assert [(j.kind, j.idempotency_key) for j in jobs] == [("brain.sync", "event:scripted:a")]
    assert jobs[0].payload["event_source"] == "scripted" and jobs[0].payload["x"] == 1
    assert [a for a, _, _ in ev] == ["event.enqueued"]


def test_the_same_event_twice_is_one_job():
    src = Scripted()
    q = FakeQueue()
    a, _, store, _ = watcher([src], queue=q)
    b = EventWatcher(q, [src], store, Pause())  # a second scheduler process on the same queue
    a.tick(T0)
    src.next = [Event("same")]
    a.tick(T0 + timedelta(minutes=1))
    src.next = [Event("same")]
    b.tick(T0 + timedelta(minutes=1))
    assert len(q.jobs) == 1 and q.enqueue_calls == 2


def test_disabled_source_enqueues_nothing_and_starts_fresh_when_switched_on():
    src = Scripted()
    store = MemStore({"scripted": True})
    w, q, _, _ = watcher([src], store=store)
    w.tick(T0)
    store.on["scripted"] = False
    src.next = [Event("while-off")]
    w.tick(T0 + timedelta(minutes=1))
    assert store.get_state("scripted") is None and q.jobs == {}
    store.on["scripted"] = True
    w.tick(T0 + timedelta(minutes=2))  # baseline only: nothing from the time it was off
    assert q.jobs == {}


def test_pause_enqueues_nothing_and_keeps_the_state():
    src = Scripted()
    w, q, st, _ = watcher([src])
    w.tick(T0)
    w.is_paused = Pause(True)
    src.next = [Event("later")]
    assert w.tick(T0 + timedelta(minutes=1)).paused is True
    assert q.jobs == {} and st.get_state("scripted") == {"n": 0} and src.looks == [None]
    w.is_paused = Pause(False)
    assert len(w.tick(T0 + timedelta(minutes=2)).enqueued) == 1


def test_a_failing_source_does_not_stop_the_others():
    class Broken:
        key, kind = "broken", "brain.sync"

        def look(self, state, now):
            raise RuntimeError("git not found")
    ok = Scripted()
    w, q, st, ev = watcher([Broken(), ok])
    w.tick(T0)
    ok.next = [Event("x")]
    r = w.tick(T0 + timedelta(minutes=1))
    assert "broken" in r.errors and len(r.enqueued) == 1
    assert ("event_source.failed", "event_source:broken") in [(a, t) for a, t, _ in ev]


def test_both_sources_ship_disabled(db, engine):
    store = SettingsEventStore(sessions(engine))
    assert store.enabled() == {VAULT_CHANGED: False, PR_MERGED: False}
    set_enabled(db, PR_MERGED, True)
    db.commit()
    assert store.enabled() == {VAULT_CHANGED: False, PR_MERGED: True}
    store.set_state(PR_MERGED, {"head": "x"})
    assert store.get_state(PR_MERGED) == {"head": "x"}
    store.set_state(PR_MERGED, None)
    assert store.get_state(PR_MERGED) is None
    with pytest.raises(KeyError):
        set_enabled(db, "nope", True)


# ---------- vault changed ----------
def note(root: Path, rel: str, text: str, age_s: float = 600) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def test_vault_change_gives_one_sync_after_a_quiet_minute(tmp_path):
    root = tmp_path / "vault"
    note(root, "Decisions/a.md", "# A")
    src = VaultChangedSource(lambda: root, quiet_s=60)
    now = datetime.now(UTC)
    events, state = src.look(None, now)
    assert events == [] and state["notes"] == 1
    assert src.look(state, now) == ([], state)  # nothing changed

    note(root, "Decisions/b.md", "# B", age_s=5)  # just saved: wait
    assert src.look(state, now)[0] == []
    events, new = src.look(state, now + timedelta(seconds=90))
    assert len(events) == 1 and events[0].payload["notes"] == 2 and events[0].payload["notes_before"] == 1
    assert new["notes"] == 2

    # deleting the note again returns the old fingerprint, but it is a new event (the index must drop it)
    (root / "Decisions/b.md").unlink()
    again, back = src.look(new, now + timedelta(minutes=5))
    assert len(again) == 1 and back["fingerprint"] == state["fingerprint"]
    assert again[0].event_id != events[0].event_id


def test_vault_ignores_what_the_sync_skips(tmp_path):
    root = tmp_path / "vault"
    note(root, "Notes/a.md", "# A")
    src = VaultChangedSource(lambda: root, quiet_s=0)
    _, state = src.look(None, datetime.now(UTC))
    note(root, ".obsidian/workspace.md", "x")
    note(root, "Templates/t.md", "x")
    note(root, "README.md", "x")
    note(root, "Notes/image.png", "x")
    assert src.look(state, datetime.now(UTC))[0] == []


def test_missing_vault_is_an_error_not_an_empty_vault(tmp_path):
    with pytest.raises(FileNotFoundError):
        VaultChangedSource(lambda: tmp_path / "nope").look(None, datetime.now(UTC))


def test_vault_event_runs_brain_sync_on_the_worker(db, engine):
    from app.config import settings
    root = Path(settings.brain_dir)
    note(root, "Decisions/first.md", "---\ntitle: First\n---\nfirst note")
    sf = sessions(engine)
    queue = SqlJobQueue(sf, now=lambda: datetime.now(UTC) + timedelta(minutes=3))  # the event job is due
    store = SettingsEventStore(sf)
    set_enabled(db, VAULT_CHANGED, True)
    db.commit()
    w = EventWatcher(queue, [VaultChangedSource(lambda: root, quiet_s=0)], store, Pause())
    w.tick()
    note(root, "Decisions/second.md", "---\ntitle: Second\n---\nsecond note")
    jobs = w.tick(datetime.now(UTC) + timedelta(minutes=1)).enqueued
    assert [j.kind for j in jobs] == ["brain.sync"] and jobs[0].idempotency_key.startswith("event:vault-changed:")
    db.commit()
    worker = Worker(queue, sf, WorkerSettings(id="ev1", poll_s=0.01), heartbeat_thread=False)
    assert worker.run_once() is not None
    assert queue.get(jobs[0].id).state == JobState.SUCCEEDED
    db.expire_all()
    synced = db.scalars(select(AuditLog).where(AuditLog.action == "brain.synced")).all()
    assert synced and synced[-1].details["added"] == 2


# ---------- pull request merged ----------
class FakeGit:
    def __init__(self, head, log=""):
        self.head, self.log, self.calls = head, log, []

    def __call__(self, repo, *args):
        self.calls.append(args)
        if args[0] == "rev-parse":
            return self.head
        if args[0] == "log":
            return self.log
        return ""


SHA = [f"{i:040x}" for i in range(1, 40)]


def test_merged_pr_source_baseline_then_one_event_per_merge():
    git = FakeGit(SHA[0])
    src = MergedPrSource(lambda: Path("."), interval_s=300, git=git)
    events, state = src.look(None, T0)
    assert events == [] and state["head"] == SHA[0]
    git.head = SHA[3]
    git.log = f"{SHA[1]}\x1fMerge pull request #50 from x/y\n{SHA[2]}\x1fMerge branch 'z'\n"
    assert src.look(state, T0 + timedelta(minutes=2))[0] == []  # inside the interval: no fetch at all
    assert sum(1 for c in git.calls if c[0] == "fetch") == 1
    events, state = src.look(state, T0 + timedelta(minutes=6))
    assert [(e.event_id, e.payload["pr"]) for e in events] == [(SHA[1], 50), (SHA[2], None)]
    assert state["head"] == SHA[3]
    log_call = [c for c in git.calls if c[0] == "log"][0]
    assert "--first-parent" in log_call and f"{SHA[0]}..origin/main" in log_call


def test_merged_pr_source_catches_up_in_batches():
    git = FakeGit(SHA[0])
    src = MergedPrSource(lambda: Path("."), interval_s=0, git=git)
    _, state = src.look(None, T0)
    git.head = SHA[30]
    git.log = "".join(f"{SHA[i]}\x1fMerge pull request #{i} from a/b\n" for i in range(1, 31))
    events, state = src.look(state, T0 + timedelta(minutes=1))
    assert len(events) == MAX_EVENTS_PER_LOOK and state["head"] == events[-1].event_id


def test_merged_pr_source_refuses_a_strange_head():
    src = MergedPrSource(lambda: Path("."), git=FakeGit("fatal: bad revision"))
    with pytest.raises(RuntimeError):
        src.look(None, T0)


def git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env).stdout.strip()


@pytest.fixture()
def repos(tmp_path):
    """A bare 'origin' with one merge commit on main, and a clone that has not fetched it yet."""
    origin, work, clone = tmp_path / "origin.git", tmp_path / "work", tmp_path / "clone"
    git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "--quiet", str(origin), str(work))
    (work / "README.md").write_text("x")
    git(work, "checkout", "--quiet", "-b", "main")
    git(work, "add", "-A")
    git(work, "commit", "--quiet", "-m", "start")
    git(work, "push", "--quiet", "origin", "main")
    git(tmp_path, "clone", "--quiet", str(origin), str(clone))
    git(work, "checkout", "--quiet", "-b", "feature")
    mig = work / "services/api/alembic/versions/0009_x.py"
    mig.parent.mkdir(parents=True)
    mig.write_text("revision = '0009'\n")
    code = work / "services/api/app/thing.py"
    code.parent.mkdir(parents=True)
    code.write_text("X = 1\n")
    git(work, "add", "-A")
    git(work, "commit", "--quiet", "-m", "feature")
    git(work, "checkout", "--quiet", "main")
    git(work, "merge", "--quiet", "--no-ff", "-m", "Merge pull request #77 from me/feature", "feature")
    git(work, "push", "--quiet", "origin", "main")
    return origin, work, clone


def test_merged_pr_found_and_reviewed_with_real_git(repos, db, engine):
    origin, work, clone = repos
    merge = git(work, "rev-parse", "HEAD")
    start = git(clone, "rev-parse", "HEAD")
    src = MergedPrSource(lambda: clone, interval_s=0)
    events, _ = src.look({"head": start, "checked_at": T0.isoformat()}, T0 + timedelta(minutes=1))
    assert [(e.event_id, e.payload["pr"]) for e in events] == [(merge, 77)]
    assert git(clone, "rev-parse", "HEAD") == start  # fetch only: the working tree did not move

    out = review_merge(db, events[0].payload, "worker:test", repo=clone)
    assert out["pr"] == 77 and out["files_changed"] == 2 and set(out["findings"]) == {"migration", "no_tests"}
    rows = {r.action: r for r in db.scalars(select(AuditLog).where(
        AuditLog.action.in_(("review.merged", "review.flagged"))))}
    assert rows["review.merged"].target == "pr:77"
    assert [f["code"] for f in rows["review.flagged"].details["findings"]] == ["migration", "no_tests"]
    alerts = escalations.system_escalations(db)
    assert alerts and alerts[0]["action"] == "review.flagged"


def test_review_fetches_a_commit_it_does_not_have(repos, db):
    origin, work, clone = repos
    merge = git(work, "rev-parse", "HEAD")
    out = review_merge(db, {"sha": merge, "branch": "main", "pr": 77}, "worker:test", repo=clone)
    assert out["files_changed"] == 2


def test_review_refuses_a_bad_commit_id(db):
    with pytest.raises(SystemJobError):
        review_merge(db, {"sha": "HEAD; rm -rf /"}, "worker:test", git=FakeGit(SHA[0]))
    assert "review.merged" in HANDLERS


def test_clean_merge_is_recorded_but_not_flagged(db):
    numstat = "3\t1\tservices/api/app/ops.py\n10\t0\tservices/api/tests/test_ops.py\n"
    out = review_merge(db, {"sha": SHA[5], "pr": 9}, "worker:test", git=lambda repo, *a: numstat if a[0] == "diff" else "",
                       repo=Path("."))
    assert out["findings"] == [] and out["lines_added"] == 13
    assert db.scalars(select(AuditLog).where(AuditLog.action == "review.flagged")).all() == []
    assert db.scalars(select(AuditLog).where(AuditLog.action == "review.merged")).one().target == "pr:9"


def test_review_findings():
    r = review_files([("services/api/uv.lock", 5, 5), (".env", 1, 0), ("services/api/.env.example", 1, 0),
                      ("services/api/app/policy.py", 2, 2), ("services/api/app/job_contract.py", 1, 1),
                      ("certs/server.key", 1, 0), ("services/api/tests/test_policy.py", 4, 0)])
    codes = {f["code"]: f["files"] for f in r["findings"]}
    assert set(codes) == {"dependencies", "secret_file", "settings", "safety", "contract"}
    assert codes["secret_file"] == [".env", "certs/server.key"]  # .env.example is not a secret
    assert r["tests_changed"] == 1
    ui = review_files([("apps/web/app/page.tsx", 1, 1)])
    assert [f["code"] for f in ui["findings"]] == ["no_tests"]
    assert review_files([("docs/README.md", 1, 1)])["findings"] == []


def test_numstat_renames_and_binaries():
    rows = parse_numstat("-\t-\tdocs/img.png\n2\t0\tservices/{old => new}/a.py\n1\t1\tx.py => y.py\n")
    assert rows == [("docs/img.png", None, None), ("services/new/a.py", 2, 0), ("y.py", 1, 1)]


# ---------- founder controls ----------
def test_ops_lists_event_sources_and_the_founder_switches_them(client, db):
    listed = {s["key"]: s for s in client.get("/ops").json()["event_sources"]}
    assert set(listed) == {VAULT_CHANGED, PR_MERGED}
    assert listed[PR_MERGED]["enabled"] is False and listed[PR_MERGED]["kind"] == "review.merged"
    r = client.post(f"/ops/event-sources/{PR_MERGED}", json={"enabled": True})
    assert r.status_code == 200 and r.json() == {"key": PR_MERGED, "enabled": True}
    assert {s["key"]: s["enabled"] for s in client.get("/ops").json()["event_sources"]}[PR_MERGED] is True
    assert db.scalars(select(AuditLog).where(AuditLog.action == "event_source.enabled")).one().target == \
        f"event_source:{PR_MERGED}"
    assert client.post("/ops/event-sources/nope", json={"enabled": True}).status_code == 404
    client.headers.pop("Authorization")
    assert client.post(f"/ops/event-sources/{PR_MERGED}", json={"enabled": False}).status_code == 401


def test_event_key_format():
    assert event_key("pr-merged", "abc") == "event:pr-merged:abc"
    assert run_git  # the real runner is importable without git being called

"""Phase 5.5: event-driven jobs. Events produce jobs through the same idempotent queue (`event:<type>:<id>`).

Covered:
- triggers ship switched off; switching on never back-fills; switching off forgets the state
- vault changed -> one brain.sync job, only after the vault has been quiet (an editing burst = one job)
- an agent pull request merged -> one review.followup job; merged before switch-on -> none; closed -> none
- two dispatchers / a repeated tick -> one job per event; the global pause enqueues nothing
- the review.followup job is read-only, costs nothing, and flags what deserves a look
- founder-only switch in /ops, audited
No network, no gh, no model: gh is replaced by a stand-in.
"""
from __future__ import annotations

import os
import time
from datetime import timedelta

import pytest
from sqlalchemy import select

import app.job_queue  # noqa: F401 - registers the jobs / schedules tables before the engine fixture
from app import control, job_events
from app.config import settings
from app.job_contract import JobSpec, JobState
from app.job_events import (EventDispatcher, PrMergedWatcher, TriggerStore, VaultWatcher, event_key,
                            vault_fingerprint)
from app.job_queue import JobRow
from app.models import Artifact, AuditLog, ModelUsage, Project, Task
from app.worker_runtime.system_jobs import HANDLERS, REVIEW_FOLLOWUP

from test_m5_integration import Clock, worker
from worker_helpers import sessions

PR1 = "https://github.com/example/demo/pull/7"
PR2 = "https://github.com/example/demo/pull/8"


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def queue(engine, clock):
    from app.job_queue import SqlJobQueue
    return SqlJobQueue(sessions(engine), now=clock)


def jobs(db) -> list[JobRow]:
    db.expire_all()
    out = db.scalars(select(JobRow).order_by(JobRow.id)).all()
    db.commit()
    return out


def audit(db, action: str) -> list[AuditLog]:
    db.expire_all()
    out = db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
    db.commit()
    return out


def note(name: str, text: str = "A note.") -> None:
    p = settings.brain_dir / "Notes" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\nstatus: assumption\n---\n# {name}\n\n{text}\n", encoding="utf-8")
    # make sure the modification time moves even on file systems with coarse timestamps
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


class FakePrs:
    """Stands in for `gh pr view --json state`: url -> state; records every call."""

    def __init__(self, states: dict[str, str]):
        self.states = states
        self.calls: list[str] = []

    def __call__(self, url: str) -> str | None:
        self.calls.append(url)
        return self.states.get(url)


def add_pr(db, url: str) -> int:
    """An agent request with a Developer step that opened `url`. Returns the root request id."""
    project = db.scalars(select(Project)).first()
    root = Task(project_id=project.id, title="Add a thing", kind="root", status="done")
    db.add(root)
    db.flush()
    root.root_id = root.id
    step = Task(project_id=project.id, parent_id=root.id, root_id=root.id, step_key="developer",
                title="Build it", kind="work", status="done")
    db.add(step)
    db.flush()
    db.add(Artifact(task_id=step.id, kind="pull_request", uri=url))
    db.commit()
    return root.id


def dispatcher(engine, queue, watchers, paused=lambda: False):
    return EventDispatcher(queue, TriggerStore(sessions(engine)), watchers, paused)


# ---------- keys and switches ----------
def test_event_key_shape():
    assert event_key("pr.merged", "example/demo#7") == "event:pr.merged:example/demo#7"


def test_triggers_ship_switched_off_and_do_nothing(db, engine, queue, clock):
    note("a.md")
    d = dispatcher(engine, queue, {"vault-changed": VaultWatcher(settle_s=0)})
    note("b.md")
    for i in range(3):
        assert d.tick(clock.now + timedelta(minutes=i)).enqueued == []
    assert jobs(db) == []
    assert TriggerStore(sessions(engine)).state("vault-changed") is None  # not even polled


def test_unknown_trigger_is_refused(engine):
    with pytest.raises(KeyError):
        TriggerStore(sessions(engine)).set_enabled("no-such-trigger", True)


# ---------- vault changed -> brain.sync ----------
def test_vault_change_enqueues_one_brain_sync_after_it_settles(db, engine, queue, clock):
    note("a.md")
    store = TriggerStore(sessions(engine))
    store.set_enabled("vault-changed", True)
    d = dispatcher(engine, queue, {"vault-changed": VaultWatcher(settle_s=120)})
    t = clock.now
    assert d.tick(t).enqueued == []                    # first poll: baseline only, the existing note is no event
    assert d.tick(t + timedelta(minutes=1)).enqueued == []  # nothing changed

    note("b.md")                                       # the founder is editing ...
    assert d.tick(t + timedelta(minutes=2)).enqueued == []
    note("b.md", "More text.")                         # ... still editing
    assert d.tick(t + timedelta(minutes=3)).enqueued == []
    assert d.tick(t + timedelta(minutes=4)).enqueued == []  # quiet for 1 minute: not yet
    done = d.tick(t + timedelta(minutes=6)).enqueued   # quiet for 3 minutes: one sync
    assert len(done) == 1 and done[0].kind == "brain.sync"
    assert done[0].idempotency_key.startswith("event:vault.changed:")
    assert done[0].payload["trigger"] == "vault-changed"
    assert d.tick(t + timedelta(minutes=7)).enqueued == []  # no change since: nothing more
    assert len(jobs(db)) == 1
    assert store.info("vault-changed")["last_event_at"]

    # the worker runs it like the nightly sync ($0, no model)
    clock.now = t + timedelta(minutes=8)
    assert worker(engine, queue, clock).run_once().action == "completed"
    job = jobs(db)[0]
    assert job.state == "succeeded" and job.result["added"] == 2


def test_two_dispatchers_make_one_job_per_vault_change(db, engine, queue, clock):
    note("a.md")
    TriggerStore(sessions(engine)).set_enabled("vault-changed", True)
    one = dispatcher(engine, queue, {"vault-changed": VaultWatcher(settle_s=60)})
    two = dispatcher(engine, queue, {"vault-changed": VaultWatcher(settle_s=60)})
    t = clock.now
    one.tick(t)
    note("b.md")
    one.tick(t + timedelta(minutes=1))
    state_before = TriggerStore(sessions(engine)).state("vault-changed")
    a = one.tick(t + timedelta(minutes=3)).enqueued
    # the second instance read the same state before the first saved its new one (a lost race)
    TriggerStore(sessions(engine)).set_state("vault-changed", state_before)
    b = two.tick(t + timedelta(minutes=3)).enqueued
    assert len(a) == 1 and len(b) == 1 and a[0].id == b[0].id
    assert len(jobs(db)) == 1


def test_undoing_an_edit_later_is_a_new_event(db, engine, queue, clock):
    root = settings.brain_dir
    note("a.md")
    TriggerStore(sessions(engine)).set_enabled("vault-changed", True)
    d = dispatcher(engine, queue, {"vault-changed": VaultWatcher(settle_s=0)})
    t = clock.now
    d.tick(t)
    base = vault_fingerprint(root)
    note("b.md")
    d.tick(t + timedelta(minutes=1))
    assert len(d.tick(t + timedelta(minutes=2)).enqueued) == 1
    (root / "Notes" / "b.md").unlink()                  # back to the original files
    assert vault_fingerprint(root) == base
    d.tick(t + timedelta(minutes=3))
    assert len(d.tick(t + timedelta(minutes=4)).enqueued) == 1
    assert len(jobs(db)) == 2


def test_skipped_files_are_not_vault_changes(engine):
    note("a.md")
    root = settings.brain_dir
    fp = vault_fingerprint(root)
    (root / "Templates").mkdir()
    (root / "Templates" / "t.md").write_text("# template", encoding="utf-8")
    (root / "README.md").write_text("# readme", encoding="utf-8")
    (root / "Notes" / "image.png").write_bytes(b"png")
    assert vault_fingerprint(root) == fp


def test_missing_vault_is_no_event(db, engine, queue, clock):
    TriggerStore(sessions(engine)).set_enabled("vault-changed", True)
    d = dispatcher(engine, queue, {"vault-changed": VaultWatcher(settle_s=0)})
    for i in range(3):
        assert d.tick(clock.now + timedelta(minutes=i)).enqueued == []
    assert jobs(db) == []


def test_switching_off_and_on_again_does_not_back_fill(db, engine, queue, clock):
    note("a.md")
    store = TriggerStore(sessions(engine))
    store.set_enabled("vault-changed", True)
    d = dispatcher(engine, queue, {"vault-changed": VaultWatcher(settle_s=0)})
    t = clock.now
    d.tick(t)
    store.set_enabled("vault-changed", False)
    note("b.md")                                       # changed while the trigger was off
    d.tick(t + timedelta(minutes=1))
    store.set_enabled("vault-changed", True)
    for i in range(2, 5):
        assert d.tick(t + timedelta(minutes=i)).enqueued == []
    assert jobs(db) == []


def test_pause_enqueues_nothing_and_the_change_is_picked_up_after(db, engine, queue, clock):
    note("a.md")
    TriggerStore(sessions(engine)).set_enabled("vault-changed", True)
    paused = {"on": False}
    d = dispatcher(engine, queue, {"vault-changed": VaultWatcher(settle_s=0)}, paused=lambda: paused["on"])
    t = clock.now
    d.tick(t)
    paused["on"] = True
    note("b.md")
    for i in range(1, 4):
        r = d.tick(t + timedelta(minutes=i))
        assert r.paused and r.enqueued == []
    paused["on"] = False
    d.tick(t + timedelta(minutes=5))
    assert len(d.tick(t + timedelta(minutes=6)).enqueued) == 1


def test_a_broken_trigger_does_not_stop_the_others(db, engine, queue, clock):
    class Broken:
        def poll(self, state, now):
            raise RuntimeError("boom")

    note("a.md")
    store = TriggerStore(sessions(engine))
    store.set_enabled("vault-changed", True)
    store.set_enabled("pr-merged", True)
    d = dispatcher(engine, queue, {"pr-merged": Broken(), "vault-changed": VaultWatcher(settle_s=0)})
    t = clock.now
    r = d.tick(t)
    assert "pr-merged" in r.errors and "vault-changed" not in r.errors
    note("b.md")
    d.tick(t + timedelta(minutes=1))
    assert len(d.tick(t + timedelta(minutes=2)).enqueued) == 1


# ---------- pull request merged -> review.followup ----------
def test_merged_agent_pr_enqueues_one_followup(db, engine, queue, clock):
    root_id = add_pr(db, PR1)
    add_pr(db, PR2)
    prs = FakePrs({PR1: "OPEN", PR2: "MERGED"})       # PR2 was merged before the trigger was switched on
    TriggerStore(sessions(engine)).set_enabled("pr-merged", True)
    d = dispatcher(engine, queue, {"pr-merged": PrMergedWatcher(sessions(engine), prs, interval_s=600)})
    t = clock.now
    assert d.tick(t).enqueued == []                    # baseline: PR2 is remembered, not an event
    prs.states[PR1] = "MERGED"
    assert d.tick(t + timedelta(minutes=5)).enqueued == []  # polled at most every 10 minutes
    calls = len(prs.calls)
    found = d.tick(t + timedelta(minutes=11)).enqueued
    assert len(found) == 1
    job = found[0]
    assert job.kind == REVIEW_FOLLOWUP and job.idempotency_key == "event:pr.merged:example/demo#7"
    assert job.payload["url"] == PR1 and job.payload["root_id"] == root_id
    assert prs.calls[calls:] == [PR1]                  # PR2 is done: never asked again
    assert d.tick(t + timedelta(minutes=30)).enqueued == []  # merged PRs are not looked at again
    assert len(jobs(db)) == 1
    assert len(audit(db, "event.enqueued")) == 0       # the test dispatcher has no audit sink


def test_closed_pr_is_no_event_and_unreadable_pr_is_retried(db, engine, queue, clock):
    add_pr(db, PR1)
    add_pr(db, PR2)
    prs = FakePrs({PR1: "OPEN", PR2: "OPEN"})
    TriggerStore(sessions(engine)).set_enabled("pr-merged", True)
    d = dispatcher(engine, queue, {"pr-merged": PrMergedWatcher(sessions(engine), prs, interval_s=0)})
    t = clock.now
    d.tick(t)
    prs.states[PR1] = "CLOSED"
    prs.states.pop(PR2)                                # gh cannot read it right now
    assert d.tick(t + timedelta(minutes=1)).enqueued == []
    prs.states[PR2] = "MERGED"
    assert len(d.tick(t + timedelta(minutes=2)).enqueued) == 1
    assert [j.idempotency_key for j in jobs(db)] == ["event:pr.merged:example/demo#8"]


def test_non_github_and_old_prs_are_ignored(db, engine, queue, clock):
    add_pr(db, "C:/mirror/repo.git")                   # a local test mirror, not a GitHub PR
    add_pr(db, PR1)
    art = db.scalars(select(Artifact).where(Artifact.uri == PR1)).one()
    art.created_at = clock.now - timedelta(days=45)
    db.commit()
    prs = FakePrs({PR1: "MERGED"})
    w = PrMergedWatcher(sessions(engine), prs, interval_s=0)
    assert w.agent_prs(clock.now) == []


# ---------- the follow-up review job ----------
class FakeGh:
    def __init__(self, info: dict | None):
        self.info = info
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, fields: str, **_):
        self.calls.append((url, fields))
        return self.info


def merged(files: list[str], **extra) -> dict:
    return {"number": 7, "title": "Add a thing", "state": "MERGED", "mergedAt": "2026-12-07T18:00:00Z",
            "baseRefName": "main", "headRefName": "agent/req-1-developer", "additions": 40, "deletions": 3,
            "changedFiles": len(files), "files": [{"path": p} for p in files], **extra}


def run_followup(db, engine, queue, clock, root_id):
    job = queue.enqueue(JobSpec(kind=REVIEW_FOLLOWUP, idempotency_key=event_key("pr.merged", "example/demo#7"),
                                payload={"url": PR1, "repo": "example/demo", "number": 7, "root_id": root_id}))
    return job, worker(engine, queue, clock).run_once()


def test_followup_review_is_read_only_and_flags_what_needs_a_look(db, engine, queue, clock, monkeypatch):
    root_id = add_pr(db, PR1)
    step = db.scalars(select(Task).where(Task.root_id == root_id, Task.step_key == "developer")).one()
    db.add(AuditLog(actor="agent:qa", action="review.recorded", target=f"task:{step.id}",
                    details={"verdict": "PASS"}))
    db.commit()
    gh = FakeGh(merged(["services/api/app/budget.py", "services/api/app/thing.py"]))
    monkeypatch.setattr(job_events, "gh_pr_view", gh)
    usage_before = len(db.scalars(select(ModelUsage)).all())
    job, report = run_followup(db, engine, queue, clock, root_id)
    assert report.action == "completed"
    row = jobs(db)[0]
    assert row.state == "succeeded"
    r = row.result
    assert r["qa_verdict"] == "PASS" and r["files_changed"] == 2
    assert r["flags"] == ["sensitive_paths", "code_without_tests"] and r["needs_a_look"] is True
    assert r["sensitive_paths"] == ["services/api/app/budget.py"]
    assert [e.target for e in audit(db, "review.followup")] == ["pr:example/demo#7"]
    assert len(gh.calls) == 1 and gh.calls[0][0] == PR1   # read once, with `gh pr view` only
    assert len(db.scalars(select(ModelUsage)).all()) == usage_before  # no model call, $0


def test_followup_with_tests_and_qa_pass_needs_no_look(db, engine, queue, clock, monkeypatch):
    root_id = add_pr(db, PR1)
    step = db.scalars(select(Task).where(Task.root_id == root_id, Task.step_key == "developer")).one()
    db.add(AuditLog(actor="agent:qa", action="review.recorded", target=f"task:{step.id}",
                    details={"verdict": "PASS"}))
    db.commit()
    monkeypatch.setattr(job_events, "gh_pr_view",
                        FakeGh(merged(["services/api/app/thing.py", "services/api/tests/test_thing.py"])))
    run_followup(db, engine, queue, clock, root_id)
    r = jobs(db)[0].result
    assert r["flags"] == [] and r["needs_a_look"] is False and r["tests_changed"] == 1


def test_followup_without_qa_pass_is_flagged(db, engine, queue, clock, monkeypatch):
    root_id = add_pr(db, PR1)
    monkeypatch.setattr(job_events, "gh_pr_view", FakeGh(merged(["docs/readme-notes.md"])))
    run_followup(db, engine, queue, clock, root_id)
    r = jobs(db)[0].result
    assert r["qa_verdict"] is None and r["flags"] == ["no_qa_pass"]


def test_followup_of_an_unmerged_pr_fails_without_retry(db, engine, queue, clock, monkeypatch):
    monkeypatch.setattr(job_events, "gh_pr_view", FakeGh(merged([], state="OPEN")))
    job, report = run_followup(db, engine, queue, clock, None)
    assert report.action == "failed" and "not merged" in report.detail
    assert queue.get(job.id).state == JobState.FAILED


def test_followup_retries_when_gh_cannot_be_read(db, engine, queue, clock, monkeypatch):
    monkeypatch.setattr(job_events, "gh_pr_view", FakeGh(None))
    job, report = run_followup(db, engine, queue, clock, None)
    assert queue.get(job.id).state == JobState.QUEUED      # retried later with backoff
    assert queue.get(job.id).attempts == 1


def test_gh_pr_view_only_reads_github_pr_urls():
    calls = []
    assert job_events.gh_pr_view("C:/mirror/repo.git", "state", run=lambda *a, **k: calls.append(a)) is None
    assert calls == []

    class Proc:
        returncode, stdout, stderr = 0, '{"state": "MERGED"}', ""

    seen = []
    out = job_events.gh_pr_view(PR1, "state", run=lambda args, **k: seen.append(args) or Proc())
    assert out == {"state": "MERGED"}
    assert seen[0][1:] == ["pr", "view", PR1, "--json", "state"]   # read-only subcommand


def test_worker_takes_followup_jobs_by_default():
    from app.worker_runtime import WorkerSettings
    assert REVIEW_FOLLOWUP in HANDLERS
    assert REVIEW_FOLLOWUP in WorkerSettings(_env_file=None).kind_list()


# ---------- Operations ----------
def test_ops_shows_triggers_switched_off_and_the_founder_switches_them(client, db, engine):
    s = client.get("/ops").json()
    assert {t["key"]: t["enabled"] for t in s["triggers"]} == {"vault-changed": False, "pr-merged": False}
    r = client.post("/ops/triggers/pr-merged", json={"enabled": True})
    assert r.status_code == 200 and r.json() == {"key": "pr-merged", "enabled": True}
    s = client.get("/ops").json()
    assert {t["key"]: t["enabled"] for t in s["triggers"]}["pr-merged"] is True
    assert [e.target for e in audit(db, "trigger.enabled")] == ["trigger:pr-merged"]
    assert client.post("/ops/triggers/nope", json={"enabled": True}).status_code == 404
    client.post("/ops/triggers/pr-merged", json={"enabled": False})
    assert len(audit(db, "trigger.disabled")) == 1


def test_ops_trigger_switch_is_founder_only(client):
    client.headers.pop("Authorization")
    assert client.post("/ops/triggers/vault-changed", json={"enabled": True}).status_code in (401, 403)


def test_scheduler_once_runs_the_event_tick(engine, monkeypatch, capsys, tmp_path):
    """`python -m app.job_scheduler --once` also ticks the triggers (all off: nothing enqueued)."""
    from app.job_scheduler import __main__ as entry
    monkeypatch.setattr(settings, "database_url", str(engine.url.render_as_string(hide_password=False)))
    assert entry.main(["--once"]) == 0
    out = capsys.readouterr().out
    assert '"events"' in out and '"enqueued": []' in out

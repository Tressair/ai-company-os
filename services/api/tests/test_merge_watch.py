"""Follow-up to phase 5.5: merge watch (new merges on main -> pr.merged) and the free merge checklist."""
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select

import app.job_queue  # noqa: F401 - registers the jobs table before the engine fixture
from app import control, escalations, events
from app.job_queue import JobRow
from app.merge_review import (MAX_MERGES_PER_LOOK, STATE_KEY, _state, parse_numstat, review_files, review_merge,
                              watch_merges)
from app.models import AuditLog, Task
from app.worker_runtime import system_jobs

UTC = timezone.utc
T0 = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)
SHA = [f"{i:040x}" for i in range(1, 40)]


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


def merges(*items):
    return "".join(f"{sha}\x1f{subject}\n" for sha, subject in items)


def rule_on(db, on=True):
    events.set_rule(db, events.PR_MERGED, on, "founder")


def watch(db, git, now=T0, interval_s=300):
    return watch_merges(db, events.queue_for(db), now=now, git=git, repo=Path("."), branch="main",
                        interval_s=interval_s)


def followup_jobs(db):
    db.expire_all()
    return db.scalars(select(JobRow).where(JobRow.kind == "review.followup").order_by(JobRow.id)).all()


# ---------- merge watch ----------
def test_rule_off_means_no_fetch_at_all(db):
    git = FakeGit(SHA[0])
    assert watch(db, git) is None and git.calls == []


def test_baseline_then_one_pr_merged_event_per_merge(db):
    rule_on(db)
    git = FakeGit(SHA[0])
    assert watch(db, git) == {"baseline": SHA[0][:12]} and followup_jobs(db) == []
    git.head = SHA[3]
    git.log = merges((SHA[1], "Merge pull request #50 from me/x"), (SHA[2], "Merge branch 'local'"))
    assert watch(db, git, T0 + timedelta(minutes=2)) is None  # inside the interval: no fetch
    assert sum(1 for c in git.calls if c[0] == "fetch") == 1
    out = watch(db, git, T0 + timedelta(minutes=6))
    assert out["merges"] == 2 and len(out["events"]) == 1  # the merge naming no PR is skipped
    [job] = followup_jobs(db)
    assert job.idempotency_key == "event:pr.merged:50"
    assert job.payload["number"] == 50 and job.payload["sha"] == SHA[1] and job.payload["branch"] == "main"
    assert _state(db)["head"] == SHA[3]
    log_call = [c for c in git.calls if c[0] == "log"][0]
    assert "--first-parent" in log_call and f"{SHA[0]}..origin/main" in log_call


def test_same_merge_seen_twice_is_one_job(db):
    rule_on(db)
    git = FakeGit(SHA[0])
    watch(db, git)
    git.head, git.log = SHA[2], merges((SHA[1], "Merge pull request #7 from a/b"))
    watch(db, git, T0 + timedelta(minutes=10))
    # a crash before the head moved: the next look sees the same merge again
    from app.models import Setting
    db.get(Setting, STATE_KEY).value = {"head": SHA[0], "checked_at": T0.isoformat()}
    db.commit()
    watch(db, git, T0 + timedelta(minutes=20))
    assert len(followup_jobs(db)) == 1


def test_paused_system_does_not_look_and_loses_nothing(db):
    rule_on(db)
    git = FakeGit(SHA[0])
    watch(db, git)
    control.set_pause(db, True, "maintenance", "founder")
    git.head, git.log = SHA[2], merges((SHA[1], "Merge pull request #8 from a/b"))
    assert watch(db, git, T0 + timedelta(minutes=10)) is None
    assert _state(db)["head"] == SHA[0] and followup_jobs(db) == []
    control.set_pause(db, False, "", "founder")
    watch(db, git, T0 + timedelta(minutes=11))
    assert [j.payload["number"] for j in followup_jobs(db)] == [8]


def test_switching_the_rule_off_forgets_the_baseline(db):
    rule_on(db)
    git = FakeGit(SHA[0])
    watch(db, git)
    rule_on(db, False)
    assert watch(db, git, T0 + timedelta(minutes=10)) is None and _state(db) is None
    rule_on(db)
    git.head, git.log = SHA[5], merges((SHA[4], "Merge pull request #9 from a/b"))
    assert "baseline" in watch(db, git, T0 + timedelta(minutes=20))  # nothing from the time it was off
    assert followup_jobs(db) == []


def test_long_outage_catches_up_in_batches(db):
    rule_on(db)
    git = FakeGit(SHA[0])
    watch(db, git, interval_s=0)
    git.head = SHA[30]
    git.log = merges(*[(SHA[i], f"Merge pull request #{i} from a/b") for i in range(1, 31)])
    watch(db, git, T0 + timedelta(minutes=1), interval_s=0)
    assert len(followup_jobs(db)) == MAX_MERGES_PER_LOOK and _state(db)["head"] == SHA[MAX_MERGES_PER_LOOK]


def test_strange_git_answer_is_an_error(db):
    rule_on(db)
    with pytest.raises(RuntimeError):
        watch(db, FakeGit("fatal: bad revision"))


# ---------- real git ----------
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


def test_real_git_merge_to_followup_with_checklist(repos, db, monkeypatch):
    from app.config import settings
    origin, work, clone = repos
    merge, start = git(work, "rev-parse", "HEAD"), git(clone, "rev-parse", "HEAD")
    monkeypatch.setattr(settings, "events_repo_dir", clone)
    rule_on(db)
    from app.models import Setting
    db.add(Setting(key=STATE_KEY, value={"head": start, "checked_at": T0.isoformat()}))
    db.commit()
    out = watch_merges(db, events.queue_for(db), now=T0 + timedelta(minutes=10))
    assert out["merges"] == 1
    assert git(clone, "rev-parse", "HEAD") == start  # fetch only: the working tree did not move
    [job] = followup_jobs(db)
    assert job.payload["sha"] == merge and job.payload["number"] == 77

    result = system_jobs.review_followup(db, job.payload, "worker:test")
    assert set(result["checklist"]["findings"]) == {"migration", "no_tests"}
    assert db.get(Task, result["request"]).status == "blocked"  # the follow-up itself is unchanged: parked
    flagged = db.scalars(select(AuditLog).where(AuditLog.action == "review.flagged")).one()
    assert flagged.target == "pr:77" and [f["code"] for f in flagged.details["findings"]] == ["migration", "no_tests"]
    alerts = escalations.system_escalations(db)
    assert alerts and alerts[0]["action"] == "review.flagged"


def test_checklist_fetches_a_commit_it_does_not_have(repos, db):
    origin, work, clone = repos
    out = review_merge(db, {"sha": git(work, "rev-parse", "HEAD"), "branch": "main", "number": 77},
                       "worker:test", repo=clone)
    assert out["files_changed"] == 2


# ---------- checklist ----------
def test_followup_without_sha_runs_no_checklist(db):
    out = system_jobs.review_followup(db, {"number": 44, "title": "x"}, "worker:test")
    assert "checklist" not in out
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "review.merged")) == 0


def test_a_failing_checklist_never_stops_the_followup(db, monkeypatch, tmp_path):
    from app.config import settings
    monkeypatch.setattr(settings, "events_repo_dir", tmp_path)  # not a git checkout
    out = system_jobs.review_followup(db, {"number": 45, "title": "x", "sha": SHA[3]}, "worker:test")
    assert "error" in out["checklist"] and db.get(Task, out["request"]).status == "blocked"
    assert db.scalars(select(AuditLog).where(AuditLog.action == "review.checklist_failed")).one().target == "pr:45"


def test_checklist_refuses_a_bad_commit_id(db):
    with pytest.raises(system_jobs.SystemJobError):
        review_merge(db, {"sha": "HEAD; rm -rf /"}, "worker:test", git=FakeGit(SHA[0]))


def test_clean_merge_is_recorded_but_not_flagged(db):
    numstat = "3\t1\tservices/api/app/ops.py\n10\t0\tservices/api/tests/test_ops.py\n"
    out = review_merge(db, {"sha": SHA[5], "pr": 9}, "worker:test",
                       git=lambda repo, *a: numstat if a[0] == "diff" else "", repo=Path("."))
    assert out["findings"] == [] and out["lines_added"] == 13
    assert db.scalars(select(AuditLog).where(AuditLog.action == "review.flagged")).all() == []


def test_review_findings():
    r = review_files([("services/api/uv.lock", 5, 5), (".env", 1, 0), ("services/api/.env.example", 1, 0),
                      ("services/api/app/policy.py", 2, 2), ("services/api/app/job_contract.py", 1, 1),
                      ("certs/server.key", 1, 0), ("services/api/tests/test_policy.py", 4, 0)])
    codes = {f["code"]: f["files"] for f in r["findings"]}
    assert set(codes) == {"dependencies", "secret_file", "settings", "safety", "contract"}
    assert codes["secret_file"] == [".env", "certs/server.key"]  # .env.example is not a secret
    assert [f["code"] for f in review_files([("apps/web/app/page.tsx", 1, 1)])["findings"]] == ["no_tests"]
    assert review_files([("docs/README.md", 1, 1)])["findings"] == []


def test_numstat_renames_and_binaries():
    rows = parse_numstat("-\t-\tdocs/img.png\n2\t0\tservices/{old => new}/a.py\n1\t1\tx.py => y.py\n")
    assert rows == [("docs/img.png", None, None), ("services/new/a.py", 2, 0), ("y.py", 1, 1)]

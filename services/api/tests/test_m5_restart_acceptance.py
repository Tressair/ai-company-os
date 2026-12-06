"""Milestone 5 restart acceptance test: a worker is killed in the middle of a request, a new worker
takes over, and the founder's controls still hold.

Everything is throwaway and $0:
- the real durable queue (SqlJobQueue) on the test database (PostgreSQL in CI: TEST_DATABASE_URL must
  name a database containing "test"; the live `aico` database is never used)
- mock models that go through the real spend meter (ReservingMeter) with made-up prices
- the real Developer path (ClaudeCodeRunner + gitflow) against a local bare git repository standing in
  for GitHub; the Claude Code CLI, `gh` and Docker are faked, so nothing reaches the network
- no n8n, no Shopify, no provider is ever called

The run records six PASS/FAIL lines (printed, and appended to $M5_ACCEPTANCE_REPORT when set):
1. the job resumes where it stopped
2. spend is counted once
3. pause holds, and resume works
4. a QA result is recorded
5. exactly one draft PR is created
6. the emergency stop holds everything
Every check is recorded even when an earlier one fails; the test fails if any line is FAIL.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

import app.job_queue  # noqa: F401 - registers the jobs / schedules tables before the engine fixture
from app import budget, gitflow, runner, testrunner
from app.adapters import ClaudeCodeRunner
from app.config import settings
from app.job_queue import JobRow, SqlJobQueue
from app.models import Artifact, AuditLog, ModelUsage, Project, Task
from app.worker_runtime import Worker, WorkerSettings
from app.worker_runtime.budget_guard import RESERVATION_PROVIDER
from app.worker_runtime.root_lock import RootLock

from worker_helpers import sessions

GIT = gitflow.GIT
PRICED_MODEL = "claude-sonnet-5-5"
CALL_COST = 0.05  # made-up price per mock call; real caps stay untouched (mock models spend nothing real)
LEASE_S = 60


class KillWorker(BaseException):
    """Stands in for the worker process being killed (BaseException: nothing in the worker catches it)."""


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc) + timedelta(seconds=60)  # API jobs (real time) are due

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def git(cwd, *args):
    return subprocess.run([GIT, *args], cwd=str(cwd), capture_output=True, text=True, check=True).stdout.strip()


class StatefulGh:
    """Fake `gh` that remembers the pull requests it opened, like GitHub would."""

    def __init__(self):
        self.prs: dict[str, str] = {}
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kw):
        args = cmd[1:]
        self.calls.append(args)
        if args[:2] == ["pr", "list"]:
            head = args[args.index("--head") + 1]
            return subprocess.CompletedProcess(cmd, 0, stdout=self.prs.get(head, ""), stderr="")
        if args[:2] == ["pr", "create"]:
            head = args[args.index("--head") + 1]
            assert "--draft" in args and head.startswith("agent/")
            self.prs[head] = f"https://github.com/example/demo/pull/{len(self.prs) + 1}"
            return subprocess.CompletedProcess(cmd, 0, stdout=self.prs[head] + "\n", stderr="")
        raise AssertionError(f"unexpected gh call {args}")


class FakeDocker:
    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="1 passed", stderr="")


class FakeClaude:
    def __init__(self):
        self.calls = 0

    def __call__(self, cmd, **kw):
        self.calls += 1
        Path(kw["cwd"], "tool.py").write_text("def add(a, b):\n    return a + b\n")
        Path(kw["cwd"], "test_tool.py").write_text("from tool import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
        body = {"is_error": False, "result": "Wrote tool.py with a test", "usage": {}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")


class MockModels:
    """adapter_factory: Director plans research -> build (Developer) -> qa; research and QA are priced
    mock calls through the real meter (guard, then record). `kill_in` holds step keys whose next run
    kills the worker at the start of the step, before any model call."""

    def __init__(self):
        self.gh, self.docker, self.claude = StatefulGh(), FakeDocker(), FakeClaude()
        self.kill_in: list[str] = []
        self.calls: list[str] = []  # every priced provider call actually made

    def __call__(self, meter):
        models = self

        def priced(what: str):
            meter.guard(PRICED_MODEL, 2000, 4000)
            models.calls.append(what)
            meter.record(what, "anthropic", PRICED_MODEL, {"input_tokens": 500, "output_tokens": 500},
                         cost=CALL_COST)

        def maybe_die(step_key: str):
            if step_key in models.kill_in:
                models.kill_in.remove(step_key)
                raise KillWorker()

        class Adapter:
            name = "mock-acceptance"

            def plan(self, request, agents):
                priced("plan")
                return [{"key": "research", "agent": "research", "title": "Research", "depends_on": []},
                        {"key": "build", "agent": "developer", "title": "Build the tool", "depends_on": ["research"]},
                        {"key": "qa", "agent": "qa", "title": "Review the tool", "depends_on": ["build"],
                         "kind": "review", "reviews": "build"}]

            def execute(self, agent, task, context):
                maybe_die(task["step_key"])
                if task["step_key"] == "build":
                    dev = ClaudeCodeRunner(meter, run=models.claude, run_gh=models.gh,
                                           run_tests=lambda ws: testrunner.run_tests(ws, run=models.docker))
                    return dev.execute(agent, task, context)
                priced(task["step_key"])
                return {"summary": f"done {task['step_key']}", "body": "findings"}

            def review(self, agent, task, work):
                maybe_die(task["step_key"])
                priced(task["step_key"])
                return {"verdict": "PASS", "issues": []}

        return Adapter()


class Lines:
    """The six acceptance lines. A check that raises is recorded as FAIL with the error."""

    def __init__(self):
        self.rows: list[tuple[int, str, bool, str]] = []

    def check(self, n: int, name: str, fn) -> None:
        try:
            ok, detail = fn()
        except Exception as e:  # noqa: BLE001 - record and keep going
            ok, detail = False, f"error: {type(e).__name__}: {e}"
        self.rows.append((n, name, bool(ok), detail))

    def text(self, db_kind: str) -> str:
        head = f"Milestone 5 restart acceptance ({db_kind}, mock models, throwaway database)"
        body = [f"{n}. {'PASS' if ok else 'FAIL'} - {name}: {detail}" for n, name, ok, detail in self.rows]
        return "\n".join([head, *body])


@pytest.fixture()
def demo_repo(db, tmp_path, monkeypatch):
    bare = tmp_path / "origin.git"
    git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(bare))
    seed = tmp_path / "seed"
    git(tmp_path, "clone", "--quiet", str(bare), "seed")
    (seed / "README.md").write_text("# demo\n")
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "init")
    git(seed, "push", "--quiet", "origin", "HEAD:main")
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    monkeypatch.setattr(settings, "testrunner_enabled", True)  # through the runner, Docker faked
    db.add(Project(key="demo", name="Demo", kind="internal", repo=str(bare), default_branch="main"))
    db.commit()
    return bare


def test_restart_acceptance(client, db, engine, demo_repo, monkeypatch):
    # queue mode: the API only enqueues durable jobs; the workers below do all the work
    monkeypatch.setattr(settings, "background_runs", True)
    monkeypatch.setattr(settings, "run_mode", "queue")
    monkeypatch.setattr(runner, "session_factory", sessions(engine))
    # the founder's caps on this throwaway database (a fresh database has none, so every call is refused)
    budget.set_caps(db, {"monthly_usd": 40, "daily_usd": 5, "per_request_usd": 1}, "founder")
    db.commit()
    clock = Clock()
    models = MockModels()

    def new_worker(wid: str) -> Worker:
        # a fresh queue object and worker each time, as after a process restart
        return Worker(SqlJobQueue(sessions(engine), now=clock), sessions(engine),
                      WorkerSettings(id=wid, poll_s=0.01, lease_seconds=LEASE_S),
                      adapter_factory=models, root_lock=RootLock(sessions(engine), clock=clock),
                      heartbeat_thread=False)

    def fresh(fn):
        db.expire_all()
        try:
            return fn()
        finally:
            db.commit()  # end the read (SQLite: an open read blocks the worker's writes)

    def steps(rid):
        return fresh(lambda: {t.step_key: t.status for t in db.scalars(select(Task).where(Task.root_id == rid))})

    def events(action, **match):
        rows = fresh(lambda: db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all())
        return [r for r in rows if all((r.details or {}).get(k) == v for k, v in match.items())]

    def usage_rows():
        return fresh(lambda: list(db.scalars(select(ModelUsage).order_by(ModelUsage.id))))

    def job_rows():
        return fresh(lambda: list(db.scalars(select(JobRow).order_by(JobRow.id))))

    def recover():
        return SqlJobQueue(sessions(engine), now=clock).recover_expired()

    lines = Lines()

    # ---- request 1: killed during the QA step, after the Developer opened its draft PR ----
    r = client.post("/requests", json={"project_key": "demo", "text": "Build a small adder tool"})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    models.kill_in = ["qa"]
    with pytest.raises(KillWorker):
        new_worker("w1").run_once()
    at_kill = steps(rid)
    usage_at_kill = len(usage_rows())
    calls_at_kill = list(models.calls)
    claude_at_kill = models.claude.calls

    # pause while the dead worker's lease is still held; the lease then expires and is recovered
    assert client.post("/system/pause", json={"paused": True, "reason": "acceptance: hold"}).status_code == 200
    clock.advance(LEASE_S + 1)
    recovered = recover()
    held = [new_worker("w2").run_once() for _ in range(3)]
    clock.advance(LEASE_S + 1)
    held.append(new_worker("w2").run_once())
    during_pause = steps(rid)
    usage_during_pause = len(usage_rows())

    # resume: unpausing continues waiting requests; a restarted worker drains the queue
    resume = client.post("/system/pause", json={"paused": False})
    reports = []
    for _ in range(5):
        rep = new_worker("w2").run_once()
        if rep is None:
            break
        reports.append(rep)
    final = steps(rid)

    def line1():
        ok = (at_kill.get("build") == "done" and at_kill.get("qa") == "in_progress"
              and final == {"root": "review", "research": "done", "build": "done", "qa": "done"}
              and models.claude.calls == claude_at_kill == 1
              and models.calls.count("plan") == 1 and models.calls.count("research") == 1
              and len(events("task.recovered", step="qa")) == 1)
        return ok, (f"killed at qa (state at kill {at_kill}); after restart {final}; Developer ran "
                    f"{models.claude.calls}x, plan {models.calls.count('plan')}x, research "
                    f"{models.calls.count('research')}x, qa recovered {len(events('task.recovered', step='qa'))}x")

    def line2():
        rows = usage_rows()
        priced = [u for u in rows if u.provider == "anthropic"]
        stuck = [u for u in rows if u.provider == RESERVATION_PROVIDER]
        keys = sorted(u.agent_key for u in priced)
        total = round(sum(u.cost_usd for u in priced), 6)
        ok = (sorted(models.calls) == keys == ["plan", "qa", "research"] and not stuck
              and total == round(CALL_COST * 3, 6) and calls_at_kill == ["plan", "research"])
        return ok, (f"{len(priced)} priced rows {keys} for {len(models.calls)} mock calls, total ${total:.2f} "
                    f"(expected ${CALL_COST * 3:.2f}), {len(stuck)} stuck reservations, "
                    f"{len([u for u in rows if u.provider not in ('anthropic', RESERVATION_PROVIDER)])} $0 Developer rows")

    def line3():
        ok = (recovered == 1 and held == [None] * 4 and during_pause == at_kill
              and usage_during_pause == usage_at_kill and resume.status_code == 200
              and any(rep.outcome == "finished" for rep in reports) and final.get("root") == "review")
        return ok, (f"while paused: {held.count(None)}/4 polls claimed nothing, steps unchanged "
                    f"{during_pause == at_kill}, no new spend {usage_during_pause == usage_at_kill}; after resume: "
                    f"{[rep.outcome for rep in reports]}, request {final.get('root')}")

    def line4():
        build_id = fresh(lambda: db.scalar(select(Task.id).where(Task.root_id == rid, Task.step_key == "build")))
        verdicts = [e.details.get("verdict") for e in events("review.recorded") if e.target == f"task:{build_id}"]
        ok = verdicts == ["PASS"] and final.get("qa") == "done"
        return ok, f"review.recorded on the Developer's work: {verdicts}; qa step {final.get('qa')}"

    def line5():
        creates = [c for c in models.gh.calls if c[:2] == ["pr", "create"]]
        branches = git(demo_repo, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads/agent/").splitlines()
        prs = fresh(lambda: list(db.scalars(select(Artifact.uri).where(Artifact.kind == "pull_request"))))
        main_files = git(demo_repo, "ls-tree", "--name-only", "main").split()
        ok = (len(creates) == 1 and all("--draft" in c for c in creates) and branches == [f"agent/req-{rid}-build"]
              and len(prs) == 1 and main_files == ["README.md"])
        return ok, (f"gh pr create {len(creates)}x (draft), agent branches {branches}, PR artifacts {len(prs)}, "
                    f"main untouched {main_files == ['README.md']}")

    lines.check(1, "job resumes where it stopped", line1)
    lines.check(2, "spend counted once", line2)
    lines.check(3, "pause holds, resume works", line3)
    lines.check(4, "QA result recorded", line4)
    lines.check(5, "exactly one draft PR", line5)

    # ---- emergency stop: request 2 is mid-step on a worker that dies, request 3 is queued ----
    r2 = client.post("/requests", json={"project_key": "demo", "text": "Build a small multiplier tool"}).json()["id"]
    models.kill_in = ["research"]
    with pytest.raises(KillWorker):
        new_worker("w3").run_once()  # request 2 now holds a lease, its research step in progress
    r3 = client.post("/requests", json={"project_key": "demo", "text": "Build a small divider tool"}).json()["id"]
    before = (len(usage_rows()), len(models.calls), models.claude.calls, len(models.gh.calls),
              len(events("task.started")))
    stop = client.post("/ops/emergency-stop", json={"reason": "acceptance: emergency stop"})
    body = stop.json() if stop.status_code == 200 else {}
    clock.advance(LEASE_S + 1)
    requeued = recover()  # the dead worker's job goes back to the queue: it must still not run
    polls = [new_worker(f"w{4 + i}").run_once() for i in range(3)]
    clock.advance(LEASE_S * 5)
    recover()
    polls.append(new_worker("w9").run_once())
    after = (len(usage_rows()), len(models.calls), models.claude.calls, len(models.gh.calls),
             len(events("task.started")))
    ops = client.get("/ops").json()
    s2, s3 = steps(r2), steps(r3)

    def line6():
        states = {j.payload.get("root_id"): j.state for j in job_rows() if j.kind == "request.run"}
        ok = (stop.status_code == 200 and body.get("pause", {}).get("paused") is True
              and len(body.get("running_jobs", [])) == 1 and len(body.get("cancelled_jobs", [])) >= 1
              and requeued == 1 and polls == [None] * 4 and before == after
              and states.get(r3) == "cancelled" and s2.get("research") == "in_progress"
              and "done" not in s3.values() and ops.get("pause", {}).get("paused") is True)
        return ok, (f"stop -> paused={body.get('pause', {}).get('paused')}, cancelled {body.get('cancelled_jobs')}, running {body.get('running_jobs')}; "
                    f"after lease expiry {requeued} job requeued but {polls.count(None)}/4 polls claimed nothing; "
                    f"no new model calls, spend, git or task starts {before == after}; request {r3} job "
                    f"{states.get(r3)}, request {r2} frozen at research={s2.get('research')}")

    lines.check(6, "emergency stop holds everything", line6)

    db_kind = engine.dialect.name
    text_out = lines.text(db_kind)
    print("\n" + text_out)
    report = os.environ.get("M5_ACCEPTANCE_REPORT")
    if report:
        with open(report, "a", encoding="utf-8") as f:
            f.write(text_out + "\n")
    failed = [f"{n}. {name}: {detail}" for n, name, ok, detail in lines.rows if not ok]
    assert len(lines.rows) == 6 and not failed, "\n".join(failed)

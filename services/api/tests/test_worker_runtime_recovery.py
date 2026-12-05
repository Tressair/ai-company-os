"""Crash recovery: a worker killed after the Developer's draft PR was opened, but before the job was
completed, is recovered by the next worker without a second branch or pull request.

The Developer runs through the real ClaudeCodeRunner and the real gitflow, against a local bare git
repository standing in for GitHub. The Claude Code CLI, `gh` and Docker are faked; nothing reaches
the network. The Developer's tests still go through the isolated test runner (testrunner.run_tests).
"""
import json
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import gitflow, testrunner
from app.adapters import ClaudeCodeRunner
from app.config import settings
from app.job_contract import JobState
from app.models import Artifact, AuditLog, Project, Task

from fakes_jobqueue import FakeJobQueue
from worker_helpers import enqueue, make_worker, submit

GIT = gitflow.GIT


class KillWorker(BaseException):
    """Stands in for the worker process being killed (not an Exception: nothing may catch it)."""


def git(cwd, *args):
    return subprocess.run([GIT, *args], cwd=str(cwd), capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture()
def origin(tmp_path):
    bare = tmp_path / "origin.git"
    git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(bare))
    seed = tmp_path / "seed"
    git(tmp_path, "clone", "--quiet", str(bare), "seed")
    (seed / "README.md").write_text("# demo\n")
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "init")
    git(seed, "push", "--quiet", "origin", "HEAD:main")
    return bare


class StatefulGh:
    """Fake `gh`: remembers the pull requests it opened, like GitHub would."""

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
            self.prs[head] = f"https://github.com/me/demo/pull/{len(self.prs) + 1}"
            return subprocess.CompletedProcess(cmd, 0, stdout=self.prs[head] + "\n", stderr="")
        raise AssertionError(f"unexpected gh call {args}")


class FakeDocker:
    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="1 passed", stderr="")


def claude_writes(cmd, **kw):
    Path(kw["cwd"], "tool.py").write_text("def add(a, b):\n    return a + b\n")
    Path(kw["cwd"], "test_tool.py").write_text("from tool import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    body = {"is_error": False, "result": "Wrote tool.py with a test", "usage": {}}
    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")


class DevPipeline:
    """Plans build (Developer) -> QA review. The Developer is the real ClaudeCodeRunner.
    `kill_after_pr` kills the worker right after the first Developer run opened its draft PR."""

    def __init__(self, gh, docker, kill_after_pr: list):
        self.gh, self.docker, self.kill_after_pr = gh, docker, kill_after_pr

    def __call__(self, meter):
        pipeline = self

        class Adapter:
            name = "dev-pipeline"

            def plan(self, request, agents):
                return [{"key": "build", "agent": "developer", "title": "Build the tool", "depends_on": []},
                        {"key": "qa", "agent": "qa", "title": "Review the tool", "depends_on": ["build"],
                         "kind": "review", "reviews": "build"}]

            def execute(self, agent, task, context):
                dev = ClaudeCodeRunner(meter, run=claude_writes, run_gh=pipeline.gh,
                                       run_tests=lambda ws: testrunner.run_tests(ws, run=pipeline.docker))
                out = dev.execute(agent, task, context)
                if pipeline.kill_after_pr:
                    pipeline.kill_after_pr.pop()
                    raise KillWorker()
                return out

            def review(self, agent, task, work):
                assert "PASSED" in work["result"]  # QA sees the isolated test run
                return {"verdict": "PASS", "issues": []}

        return Adapter()


@pytest.fixture()
def demo(db, origin, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    monkeypatch.setattr(settings, "testrunner_enabled", True)  # through the runner, with Docker faked
    db.add(Project(key="demo", name="Demo", kind="internal", repo=str(origin), default_branch="main"))
    db.commit()
    return origin


def agent_branches(origin) -> list[str]:
    return git(origin, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads/agent/").splitlines()


def test_killed_worker_is_recovered_without_duplicate_branch_or_pr(db, engine, demo):
    gh, docker = StatefulGh(), FakeDocker()
    models = DevPipeline(gh, docker, kill_after_pr=[True])
    q = FakeJobQueue()
    rid = submit(db, "Build a small adder tool", project_key="demo")
    job = enqueue(q, rid)

    with pytest.raises(KillWorker):
        make_worker(engine, q, models, wid="w1").run_once()
    # The PR exists, the job is still leased by the dead worker, the step is half-done.
    assert list(gh.prs) == [f"agent/req-{rid}-build"]
    assert q.get(job.id).state == JobState.LEASED
    db.expire_all()
    build = db.scalar(select(Task).where(Task.root_id == rid, Task.step_key == "build"))
    assert build.status == "in_progress"

    # The lease (and the request lock) expire; another worker picks the job up.
    assert make_worker(engine, q, models, wid="w2").run_once() is None  # nothing claimable yet
    q.advance(301)
    assert q.recover_expired() == 1
    report = make_worker(engine, q, models, wid="w2").run_once()
    assert report.action == "completed" and report.outcome == "finished"

    j = q.get(job.id)
    assert j.state == JobState.SUCCEEDED and j.attempts == 2
    assert q.results[job.id]["recovered_steps"] == 1
    db.expire_all()
    assert db.get(Task, rid).status == "review"
    # exactly one agent branch and one draft PR
    assert agent_branches(demo) == [f"agent/req-{rid}-build"]
    assert sum(1 for c in gh.calls if c[:2] == ["pr", "create"]) == 1
    prs = list(db.scalars(select(Artifact.uri).where(Artifact.kind == "pull_request")))
    assert prs == ["https://github.com/me/demo/pull/1"]
    assert git(demo, "ls-tree", "--name-only", "main").split() == ["README.md"]  # main untouched
    # both Developer runs went through the isolated test runner (no network, read-only workspace)
    assert len(docker.calls) == 2
    for cmd in docker.calls:
        assert cmd[:2] == ["docker", "run"] and cmd[cmd.index("--network") + 1] == "none"
        assert "--read-only" in cmd and any(a.endswith(":/work:ro") for a in cmd)
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "task.recovered")) == 1


def test_step_that_keeps_killing_workers_stops_for_the_founder(db, engine, demo, monkeypatch):
    monkeypatch.setattr(settings, "max_task_retries", 0)
    gh, docker = StatefulGh(), FakeDocker()
    q = FakeJobQueue()
    rid = submit(db, "Build a small adder tool", project_key="demo")
    job = enqueue(q, rid)
    with pytest.raises(KillWorker):
        make_worker(engine, q, DevPipeline(gh, docker, kill_after_pr=[True]), wid="w1").run_once()
    q.advance(301)
    q.recover_expired()
    report = make_worker(engine, q, DevPipeline(gh, docker, kill_after_pr=[]), wid="w2").run_once()
    assert report.action == "failed" and "interrupted" in report.detail
    assert q.get(job.id).state == JobState.FAILED  # not retried: the founder decides
    db.expire_all()
    assert db.get(Task, rid).status == "blocked"
    assert len(docker.calls) == 1  # the step was not run a second time

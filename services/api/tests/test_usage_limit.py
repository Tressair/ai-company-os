"""A provider usage limit (Claude's 5-hour limit) stops the request at once: no immediate retries, one
recorded stop, the request blocked for the founder, who resumes it after the reset."""
import json
import subprocess

import pytest
from sqlalchemy import select

from app.adapters import UsageLimitReached
from app.adapters.claude_code import ClaudeCodeRunner, usage_limit_check
from app.budget import Meter
from app.config import settings
from app.models import AuditLog, Project, Task
from app.orchestrator import Orchestrator

DEV = {"key": "developer", "name": "Developer Agent", "role": "code", "model_provider": "claude-code",
       "model_id": "local"}
TASK = {"id": 1, "title": "Build a thing", "description": "", "request": "Build a thing", "round": 1,
        "attempts": 0, "project": "os", "project_kind": "internal"}
LIMIT = "You've hit your 5-hour limit · resets 6:30am (Europe/Berlin) · out of usage credits"


@pytest.mark.parametrize("text", [LIMIT, "Claude AI usage limit reached|1765000000"])
def test_usage_limit_messages_are_recognised(text):
    with pytest.raises(UsageLimitReached):
        usage_limit_check(text)


def test_other_errors_stay_retryable():
    usage_limit_check("Overloaded, try again")  # no exception


@pytest.mark.parametrize("json_out", [True, False])
def test_runner_raises_usage_limit(db, monkeypatch, tmp_path, json_out):
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")

    def run(cmd, **kw):
        out = json.dumps({"is_error": True, "result": LIMIT, "usage": {}}) if json_out else ""
        return subprocess.CompletedProcess(cmd, 1, stdout=out, stderr="" if json_out else LIMIT)
    with pytest.raises(UsageLimitReached):
        ClaudeCodeRunner(Meter(db), run=run).execute(DEV, TASK, [])


class LimitedDeveloper:
    def __init__(self):
        self.calls = 0

    def plan(self, request, agents):
        return [{"key": "build", "agent": "developer", "title": "Write the tool", "depends_on": []}]

    def execute(self, agent, task, context):
        self.calls += 1
        raise UsageLimitReached(LIMIT)

    def review(self, agent, task, work):
        return {"verdict": "PASS", "issues": []}


def test_usage_limit_blocks_the_request_after_one_attempt(db):
    adapter = LimitedDeveloper()
    project = db.scalar(select(Project).where(Project.key == "os"))
    root = Orchestrator(db, adapter=adapter).submit_request(project, "Write the tool")
    Orchestrator(db, adapter=adapter).run(root.id)  # a duplicate job does not try again either
    db.expire_all()
    assert adapter.calls == 1
    assert db.get(Task, root.id).status == "blocked"
    build = db.scalar(select(Task).where(Task.root_id == root.id, Task.step_key == "build"))
    assert build.status == "todo"  # left for the founder's resume after the reset
    stops = list(db.scalars(select(AuditLog).where(AuditLog.action == "task.stopped")))
    assert len(stops) == 1 and stops[0].details["error"] == "UsageLimitReached"
    assert list(db.scalars(select(AuditLog).where(AuditLog.action == "task.error"))) == []

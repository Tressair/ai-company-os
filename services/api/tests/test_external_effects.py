"""External effects are never replayed on our own: an n8n trigger interrupted by a dead worker may already
have run, so recovery stops it for the founder instead of sending it again; and each trigger carries a
stable idempotency key the workflow can use to drop a repeat delivery."""
import json

import httpx
from sqlalchemy import select

from app.adapters import N8nRunner
from app.models import AuditLog, Project, Task
from app.orchestrator import Orchestrator
from app.worker_runtime.orchestrator_adapter import recover_interrupted


class Planner:
    def plan(self, request, agents):
        return [{"key": "research", "agent": "research", "title": "Look", "depends_on": []},
                {"key": "write", "agent": "strategy", "title": "Write", "depends_on": ["research"]}]

    def execute(self, agent, task, context):
        return {"summary": "ok", "body": "ok"}

    def review(self, agent, task, work):
        return {"verdict": "PASS", "issues": []}


def test_an_interrupted_n8n_trigger_is_not_sent_again(db):
    project = db.scalar(select(Project).where(Project.key == "os"))
    orch = Orchestrator(db, adapter=Planner(), launcher=lambda *a, **k: None)
    root = orch.submit_request(project, "Run the trend scout")
    orch._step(root.id)  # plan only
    db.commit()
    step = db.scalar(select(Task).where(Task.root_id == root.id, Task.step_key == "research"))
    other = db.scalar(select(Task).where(Task.root_id == root.id, Task.step_key == "write"))
    step.action = {"type": "trigger_workflow", "workflow": "trend-scout"}
    step.status = other.status = "in_progress"  # both were running when the worker died
    db.commit()

    assert recover_interrupted(orch, root, "worker:test") == 2
    db.expire_all()
    step, other = db.get(Task, step.id), db.get(Task, other.id)
    assert step.status == "failed" and "may have run" in step.result_summary
    assert other.status == "todo"  # ordinary work is simply run again
    assert db.get(Task, root.id).status == "blocked"
    assert db.scalars(select(AuditLog).where(AuditLog.action == "task.effect_uncertain")).one()


def test_n8n_trigger_carries_a_stable_idempotency_key():
    from types import SimpleNamespace

    from pydantic import SecretStr
    seen = []

    def hook(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, text="{}")
    s = SimpleNamespace(n8n_base_url="https://n8n.example", n8n_api_key=SecretStr("k"),
                        n8n_webhook_secret=SecretStr(""))
    runner = N8nRunner(settings=s, http=httpx.Client(transport=httpx.MockTransport(hook)))
    agent = {"key": "automation", "workflows": {"scout": {"name": "Scout", "webhook_path": "scout"}}}
    task = {"id": 7, "root_id": 3, "step_key": "run", "title": "Run", "request": "r",
            "action": {"type": "trigger_workflow", "workflow": "scout"}}
    runner.execute(agent, task, [])
    runner.execute(agent, dict(task, attempts=1), [])
    assert seen[0]["idempotency_key"] == seen[1]["idempotency_key"] == "aico:3:7:run"

"""Milestone 7.4: the Automation agent runs only allow-listed n8n workflows, each run approved first."""
import json

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app import n8n_actions
from app.adapters import N8nRunner, NonRetryableError, prompts
from app.config import settings
from app.models import Agent, Project, Task
from app.orchestrator import Orchestrator

HOOK_SECRET = "hook-secret-value"


@pytest.fixture()
def connected(monkeypatch):
    monkeypatch.setattr(settings, "n8n_base_url", "https://demo.app.n8n.cloud")
    monkeypatch.setattr(settings, "n8n_api_key", SecretStr("key"))
    monkeypatch.setattr(settings, "n8n_webhook_secret", SecretStr(HOOK_SECRET))
    return settings


def test_founder_manages_the_allow_list(client):
    r = client.put("/n8n/allowlist/trend-scout", json={"name": "Trend scout", "webhook_path": "/webhook/trend-scout"})
    assert r.status_code == 200 and r.json()["webhook_path"] == "trend-scout"
    assert client.put("/n8n/allowlist/Bad Key", json={"name": "x", "webhook_path": "a"}).status_code == 422
    assert client.put("/n8n/allowlist/x", json={"name": "x", "webhook_path": "../admin"}).status_code == 422
    assert set(client.get("/n8n/allowlist").json()) == {"trend-scout"}
    assert client.put("/n8n/allowlist/y", json={"name": "y", "webhook_path": "y"},
                      headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.delete("/n8n/allowlist/trend-scout").status_code == 200
    assert client.delete("/n8n/allowlist/trend-scout").status_code == 404


def test_step_naming_an_unlisted_workflow_is_refused_before_approval(db):
    n8n_actions.put(db, "trend-scout", "Trend scout", "trend-scout", actor="founder")
    assert n8n_actions.check_step(db, {"type": "trigger_workflow", "workflow": "trend-scout"}) is None
    assert "allow-list" in n8n_actions.check_step(db, {"type": "trigger_workflow", "workflow": "delete-all"})
    assert "which" in n8n_actions.check_step(db, {"type": "trigger_workflow"})
    assert n8n_actions.check_step(db, {"type": "deploy"}) is None  # other actions: the normal policy


def _step(db, action):
    orch = Orchestrator(db, launcher=lambda _id: None)
    project = db.scalar(select(Project).where(Project.key == "tressair"))
    root = orch.submit_request(project, "Run the trend scout", actor="founder")
    auto = db.scalar(select(Agent).where(Agent.key == "automation"))
    task = Task(kind="work", title="Run it", description="", project_id=project.id, root_id=root.id,
                step_key="run", depends_on=[], assignee_agent_id=auto.id, action=action)
    db.add(task)
    db.flush()
    return orch, task, root, auto


def test_orchestrator_denies_unlisted_and_asks_approval_for_listed(db):
    n8n_actions.put(db, "trend-scout", "Trend scout", "trend-scout", actor="founder")
    orch, task, root, auto = _step(db, {"type": "trigger_workflow", "workflow": "nope"})
    assert orch._action_cleared(task, auto, root) is False and task.status == "failed"
    orch, task, root, auto = _step(db, {"type": "trigger_workflow", "workflow": "trend-scout"})
    assert orch._action_cleared(task, auto, root) is False and task.status == "awaiting_approval"


class Hook:
    def __init__(self, status=200):
        self.status, self.requests = status, []

    def __call__(self, request):
        self.requests.append(request)
        return httpx.Response(self.status, text='{"ok": true}')


def test_runner_posts_only_to_the_listed_webhook_with_the_secret(connected):
    hook = Hook()
    runner = N8nRunner(settings=connected, http=httpx.Client(transport=httpx.MockTransport(hook)))
    agent = {"key": "automation", "workflows": {"trend-scout": {"name": "Trend scout", "webhook_path": "trend-scout"}}}
    out = runner.execute(agent, {"id": 7, "root_id": 3, "title": "Run it", "request": "r",
                                 "action": {"type": "trigger_workflow", "workflow": "trend-scout"}}, [])
    assert out["simulated"] is False and "HTTP 200" in out["summary"]
    req = hook.requests[0]
    assert req.method == "POST" and str(req.url) == "https://demo.app.n8n.cloud/webhook/trend-scout"
    assert req.headers["X-AICO-Secret"] == HOOK_SECRET
    assert "key" not in json.loads(req.content).values()
    with pytest.raises(NonRetryableError):
        runner.execute(agent, {"action": {"type": "trigger_workflow", "workflow": "other"}}, [])
    with pytest.raises(NonRetryableError):
        runner.execute(agent, {"action": {"type": "deploy"}}, [])
    with pytest.raises(NonRetryableError):
        N8nRunner(settings=connected, http=httpx.Client(transport=httpx.MockTransport(Hook(404)))).execute(
            agent, {"action": {"type": "trigger_workflow", "workflow": "trend-scout"}}, [])
    assert len(hook.requests) == 1


def test_director_sees_the_workflows_and_names_one():
    text = prompts.plan_system([{"key": "automation", "role": "Automation",
                                 "workflows": {"trend-scout": "Trend scout"}}])
    assert "trend-scout: Trend scout" in text
    steps = prompts.to_steps({"steps": [{"key": "run", "agent": "automation", "title": "t", "description": "",
                                         "depends_on": [], "kind": "work", "reviews": "",
                                         "action_type": "trigger_workflow", "workflow": "trend-scout"}]})
    assert steps[0]["action"] == {"type": "trigger_workflow", "workflow": "trend-scout"}
    assert "workflow" in prompts.PLAN_SCHEMA["properties"]["steps"]["items"]["required"]


def test_snapshot_offers_post_webhooks(connected):
    from app import n8n
    flows = [{"id": "w1", "name": "Tressair - Scout", "active": True, "nodes": [
        {"type": "n8n-nodes-base.webhook", "parameters": {"path": "scout", "httpMethod": "POST"}}]}]

    def handler(request):
        if request.url.path.endswith("/workflows"):
            return httpx.Response(200, json={"data": flows, "nextCursor": None})
        return httpx.Response(200, json={"data": [], "nextCursor": None})
    snap = n8n.fetch_snapshot(n8n.Client(connected, http=httpx.Client(transport=httpx.MockTransport(handler))),
                              "tressair")
    assert snap["jobs"][0]["webhook"] == {"path": "scout", "method": "POST"}

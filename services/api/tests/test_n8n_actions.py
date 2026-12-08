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
    r = client.put("/n8n/allowlist/trend-scout", json={"name": "Trend scout", "webhook_path": "/trend-scout/",
                                                      "workflow_id": "w1"})
    assert r.status_code == 200 and r.json()["webhook_path"] == "trend-scout"
    # the node's own path is kept as is, even when it begins with "webhook/"
    r = client.put("/n8n/allowlist/nested", json={"name": "Nested", "webhook_path": "webhook/scout", "workflow_id": "w9"})
    assert r.json()["webhook_path"] == "webhook/scout"
    assert client.delete("/n8n/allowlist/nested").status_code == 200
    # a key already used by another workflow is never overwritten
    clash = client.put("/n8n/allowlist/trend-scout", json={"name": "Other", "webhook_path": "other", "workflow_id": "w2"})
    assert clash.status_code == 422 and "another workflow" in clash.json()["detail"]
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


def test_run_approval_holds_only_for_the_webhook_it_was_asked_for(db):
    from app.models import Approval
    n8n_actions.put(db, "trend-scout", "Trend scout", "trend-scout", actor="founder")
    orch, task, root, auto = _step(db, {"type": "trigger_workflow", "workflow": "trend-scout"})
    orch._action_cleared(task, auto, root)
    first = db.scalar(select(Approval).where(Approval.task_id == task.id))
    assert first.details["n8n_target"]["webhook_path"] == "trend-scout"
    first.status = "approved"
    db.flush()
    assert orch._action_cleared(task, auto, root) is True
    # the entry is pointed somewhere else while the run waits: the old yes no longer counts
    n8n_actions.remove(db, "trend-scout", actor="founder")
    n8n_actions.put(db, "trend-scout", "Something else", "other-hook", actor="founder")
    assert orch._action_cleared(task, auto, root) is False and task.status == "awaiting_approval"
    fresh = db.scalars(select(Approval).where(Approval.task_id == task.id, Approval.status == "pending")).all()
    assert len(fresh) == 1 and fresh[0].details["n8n_target"]["webhook_path"] == "other-hook"
    # a pending approval for the old target is retired, not left to be approved by mistake
    n8n_actions.put(db, "trend-scout", "Third", "third-hook", actor="founder")
    orch._action_cleared(task, auto, root)
    assert fresh[0].status == "expired"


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


def test_runner_never_retries_a_run_that_may_have_started(connected):
    from app.adapters import AdapterError
    agent = {"key": "automation", "workflows": {"trend-scout": {"name": "Trend scout", "webhook_path": "trend-scout"}}}
    task = {"action": {"type": "trigger_workflow", "workflow": "trend-scout"}}

    def runner(handler):
        return N8nRunner(settings=connected, http=httpx.Client(transport=httpx.MockTransport(handler)))

    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request):
        raise httpx.ConnectError("down", request=request)
    with pytest.raises(NonRetryableError, match="may have run"):
        runner(timeout).execute(agent, task, [])
    with pytest.raises(NonRetryableError, match="may have started"):
        runner(Hook(502)).execute(agent, task, [])
    with pytest.raises(AdapterError) as e:  # nothing was sent: an ordinary retry is safe
        runner(refused).execute(agent, task, [])
    assert not isinstance(e.value, NonRetryableError)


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
    # a GET webhook listed first does not hide the POST one
    flows[0]["nodes"].insert(0, {"type": "n8n-nodes-base.webhook", "parameters": {"path": "peek", "httpMethod": "GET"}})
    snap = n8n.fetch_snapshot(n8n.Client(connected, http=httpx.Client(transport=httpx.MockTransport(handler))),
                              "tressair")
    assert snap["jobs"][0]["webhook"] == {"path": "scout", "method": "POST"}

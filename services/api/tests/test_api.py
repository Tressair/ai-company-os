from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app import policy
from app.audit import redact
from app.models import Agent, Approval, AuditLog, Task, utcnow


def submit(client, text, project="os"):
    r = client.post("/requests", json={"project_key": project, "text": text})
    assert r.status_code == 201, r.text
    return r.json()


def subtasks(client, root_id):
    return {t["step_key"]: t for t in client.get(f"/tasks/{root_id}").json()["subtasks"]}


def audit_actions(client):
    return [a["action"] for a in client.get("/audit", params={"limit": 1000}).json()]


# ---------- auth and basics ----------
def test_health_is_public(client):
    r = client.get("/health", headers={"Authorization": ""})
    assert r.status_code == 200 and r.json()["status"] == "ok"


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_endpoints_require_founder_token(client, headers):
    client.headers.pop("Authorization")
    r = client.get("/agents", headers=headers)
    assert r.status_code == 401


def test_seed_agents_projects_integrations(client):
    agents = {a["key"] for a in client.get("/agents").json()}
    assert agents == {"director", "strategy", "research", "developer", "qa", "automation"}
    projects = {p["key"]: p for p in client.get("/projects").json()}
    assert projects["tressair"]["kind"] == "connected"
    integrations = client.get("/integrations").json()
    assert all("value" not in i for i in integrations)
    assert {i["secret_ref"] for i in integrations} >= {"ANTHROPIC_API_KEY", "OPENAI_API_KEY"}


def test_create_project_and_duplicate(client):
    assert client.post("/projects", json={"key": "shop-2", "name": "Shop 2"}).status_code == 201
    assert client.post("/projects", json={"key": "shop-2", "name": "Shop 2"}).status_code == 409
    assert client.post("/projects", json={"key": "Bad Key!", "name": "x"}).status_code == 422


# ---------- collaboration flow ----------
def test_full_flow_plan_handoff_review_consolidate_accept(client):
    root = submit(client, "Build a landing page for the company")
    assert root["status"] == "review"
    steps = subtasks(client, root["id"])
    assert list(steps) == ["research", "build", "qa"]
    assert all(t["status"] == "done" for t in steps.values())
    assert steps["build"]["assignee_key"] == "developer"
    assert steps["qa"]["result_summary"].startswith("PASS")

    build = client.get(f"/tasks/{steps['build']['id']}").json()
    types = [m["type"] for m in build["messages"]]
    assert "handoff" in types and "report" in types  # research handed off to developer, developer reported
    qa = client.get(f"/tasks/{steps['qa']['id']}").json()
    assert any(m["type"] == "review" and m["payload"]["verdict"] == "PASS" for m in qa["messages"])

    root_msgs = [m for m in client.get(f"/tasks/{root['id']}").json()["messages"]]
    assert root_msgs[0]["type"] == "instruction" and root_msgs[0]["from_agent"] == "founder"
    assert root_msgs[-1]["body"].startswith("Final report")

    actions = audit_actions(client)
    for a in ("request.submitted", "task.planned", "task.completed", "review.recorded", "task.consolidated"):
        assert a in actions

    r = client.post(f"/tasks/{root['id']}/accept", json={"note": "good"})
    assert r.status_code == 200 and r.json()["status"] == "done"
    assert client.post(f"/tasks/{root['id']}/accept", json={}).status_code == 409


def test_strategy_agent_joins_business_requests(client):
    root = submit(client, "Make a business plan for a new shop")
    steps = subtasks(client, root["id"])
    assert list(steps)[0] == "strategy"
    assert steps["research"]["depends_on"] == ["strategy"]


def test_research_context_includes_knowledge(client):
    client.post("/knowledge", json={"scope": "project", "project_key": "os", "title": "Tech stack", "body": "FastAPI"})
    root = submit(client, "Build a page")
    research = subtasks(client, root["id"])["research"]
    assert "2 context item(s)" in research["result_summary"]  # founder rules + project doc


# ---------- approvals ----------
def test_deploy_pauses_for_approval_then_runs_when_approved(client):
    root = submit(client, "Build and deploy the website")
    assert root["status"] == "in_progress"
    steps = subtasks(client, root["id"])
    assert steps["release"]["status"] == "awaiting_approval"
    pending = client.get("/approvals").json()
    assert len(pending) == 1 and pending[0]["action_type"] == "deploy" and pending[0]["risk"] == "irreversible"
    assert pending[0]["details"]["reversible"] is False

    r = client.post(f"/approvals/{pending[0]['id']}/decision", json={"decision": "approve", "note": "ok"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"
    assert subtasks(client, root["id"])["release"]["status"] == "done"
    logs = client.get("/audit", params={"action": "action.executed"}).json()
    assert logs and logs[0]["details"]["simulated"] is True

    again = client.post(f"/approvals/{pending[0]['id']}/decision", json={"decision": "approve"})
    assert again.status_code == 409


def test_rejected_approval_blocks_request(client):
    root = submit(client, "Publish the new article")
    approval = client.get("/approvals").json()[0]
    assert approval["action_type"] == "publish"
    client.post(f"/approvals/{approval['id']}/decision", json={"decision": "reject", "note": "not now"})
    assert subtasks(client, root["id"])["release"]["status"] == "failed"
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "blocked"
    assert "action.executed" not in audit_actions(client)


def test_approval_expires(client, db):
    root = submit(client, "Deploy the site")
    approval = db.scalars(select(Approval).where(Approval.action_type != "plan.start")).one()
    approval.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    # the expired approval blocks the request, which becomes one escalation for the founder (phase 5.4)
    assert [a["action_type"] for a in client.get("/approvals").json()] == ["escalation"]
    expired = client.get("/approvals", params={"status": "expired"}).json()
    assert len(expired) == 1
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "blocked"


def test_payment_is_always_refused(client):
    root = submit(client, "Build it [mock:payment]")
    assert subtasks(client, root["id"])["pay"]["status"] == "failed"
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "blocked"
    # never an approval for the payment itself; only the blocked request is escalated (phase 5.4)
    assert [a["action_type"] for a in client.get("/approvals").json()] == ["escalation"]
    assert "policy.denied" in audit_actions(client)


# ---------- review loops and errors ----------
def test_qa_fail_triggers_rework_then_passes(client):
    root = submit(client, "Build and deploy the form [mock:qa-fail-once]")
    steps = subtasks(client, root["id"])
    assert steps["qa"]["result_summary"].startswith("FAIL")
    assert steps["build#2"]["status"] == "done" and steps["build#2"]["assignee_key"] == "developer"
    assert steps["qa#2"]["result_summary"].startswith("PASS")
    assert steps["release"]["depends_on"] == ["qa#2"]  # release waits for the re-review
    assert steps["release"]["status"] == "awaiting_approval"
    assert "task.rework" in audit_actions(client)


def test_qa_always_failing_escalates_to_founder(client):
    root = submit(client, "Build the form [mock:qa-fail-always]")
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "blocked"
    steps = subtasks(client, root["id"])
    assert "qa#3" in steps and steps["qa#3"]["status"] == "failed"
    assert "qa#4" not in steps


def test_transient_error_is_retried(client):
    root = submit(client, "Build a page [mock:error-once:research]")
    steps = subtasks(client, root["id"])
    assert steps["research"]["status"] == "done" and steps["research"]["attempts"] == 1
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"


def test_persistent_error_blocks_after_retries(client):
    root = submit(client, "Build a page [mock:error:research]")
    steps = subtasks(client, root["id"])
    assert steps["research"]["status"] == "failed" and steps["research"]["attempts"] == 3
    assert steps["build"]["status"] == "todo"  # never started
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "blocked"


# ---------- policy, redaction, audit ----------
def test_policy_rules(db):
    dev = db.scalars(select(Agent).where(Agent.key == "developer")).one()
    research = db.scalars(select(Agent).where(Agent.key == "research")).one()
    assert policy.evaluate(dev, "write_file").outcome == "allow"
    assert policy.evaluate(dev, "deploy").outcome == "needs_approval"
    assert policy.evaluate(dev, "payment").outcome == "deny"
    assert policy.evaluate(research, "deploy").outcome == "deny"  # not in its permissions
    assert policy.risk_of("something_new") == policy.IRREVERSIBLE


def test_redaction():
    out = redact({"api_key": "abc", "nested": {"Authorization": "x"}, "note": "use sk-abcdefghijklmnop now",
                  "agent": "developer"})
    assert out["api_key"] == "***" and out["nested"]["Authorization"] == "***"
    assert "sk-" not in out["note"] and out["agent"] == "developer"


def test_audit_log_is_append_only_in_postgres(db):
    if db.bind.dialect.name != "postgresql":
        pytest.skip("database guard exists only in PostgreSQL")
    with pytest.raises(DBAPIError):
        db.execute(text("UPDATE audit_log SET actor = 'x'"))
    db.rollback()
    with pytest.raises(DBAPIError):
        db.execute(text("DELETE FROM audit_log"))
    db.rollback()
    assert db.scalars(select(AuditLog)).first() is not None


def test_tasks_listing_filters(client):
    submit(client, "Build a page")
    roots = client.get("/tasks", params={"roots_only": True}).json()
    assert len(roots) == 1 and roots[0]["kind"] == "root"
    done = client.get("/tasks", params={"status": "done", "project_key": "os"}).json()
    assert len(done) == 3
    assert all(isinstance(t["id"], int) for t in done)
    assert Task.__tablename__ == "tasks"

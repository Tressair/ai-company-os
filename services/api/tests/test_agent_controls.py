"""Milestone 5, phase 5.3: per-agent pause and agent-level tool permissions (mock agents, $0)."""
from app import control
from app.models import Task


def submit(client, text):
    r = client.post("/requests", json={"project_key": "os", "text": text})
    assert r.status_code == 201, r.text
    return r.json()


def steps(client, root_id):
    return {t["step_key"]: t for t in client.get(f"/tasks/{root_id}").json()["subtasks"]}


def audit(client):
    return client.get("/audit", params={"limit": 1000}).json()


def test_paused_agent_holds_its_step_and_others_keep_working(client):
    r = client.post("/agents/developer/pause", json={"paused": True, "reason": "checking its output"})
    assert r.status_code == 200 and r.json()["paused"] is True
    root = submit(client, "Build a landing page for the company")
    s = steps(client, root["id"])
    assert s["research"]["status"] == "done"  # research is not paused
    assert s["build"]["status"] == "todo"  # waits for the developer
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "in_progress"  # waiting, not blocked
    agents = {a["key"]: a for a in client.get("/ops").json()["agents"]}
    assert agents["developer"]["paused"] and agents["developer"]["pause"]["reason"] == "checking its output"
    assert not agents["research"]["paused"]

    r = client.post("/agents/developer/pause", json={"paused": False})
    assert r.status_code == 200 and root["id"] in r.json()["continued_requests"]
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"
    actions = [(a["action"], a["target"]) for a in audit(client)]
    assert ("agent.paused", "agent:developer") in actions and ("agent.resumed", "agent:developer") in actions


def test_paused_director_leaves_new_requests_unplanned(client, db):
    client.post("/agents/director/pause", json={"paused": True})
    root = submit(client, "Write a short research note")
    assert root["status"] == "todo" and steps(client, root["id"]) == {}
    client.post("/agents/director/pause", json={"paused": False})
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"


def test_global_pause_still_wins_over_agent_resume(client):
    client.post("/system/pause", json={"paused": True, "reason": "maintenance"})
    client.post("/agents/qa/pause", json={"paused": True})
    root = submit(client, "Build a landing page for the company")
    client.post("/agents/qa/pause", json={"paused": False})
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "todo"  # still globally paused


def test_pause_unknown_agent_is_404(client):
    assert client.post("/agents/nobody/pause", json={"paused": True}).status_code == 404


def test_pause_state_survives_in_settings(db):
    control.set_agent_pause(db, "qa", True, "r", "founder")
    control.set_agent_pause(db, "research", True, "", "founder")
    control.set_agent_pause(db, "qa", False, "", "founder")
    assert set(control.agent_pauses(db)) == {"research"}
    assert control.is_agent_paused(db, "research") and not control.is_agent_paused(db, "qa")


def test_permissions_are_validated_and_audited(client):
    assert client.put("/agents/qa/permissions", json={"actions": ["read", "fly"]}).status_code == 422
    assert client.put("/agents/qa/permissions", json={"actions": ["read", "payment"]}).status_code == 422
    assert client.put("/agents/nobody/permissions", json={"actions": ["read"]}).status_code == 404
    r = client.put("/agents/qa/permissions", json={"actions": ["read", "run_tests", "read"]})
    assert r.status_code == 200 and r.json()["permissions"]["actions"] == ["read", "run_tests"]
    changed = [a for a in audit(client) if a["action"] == "agent.permissions_changed"]
    assert changed and changed[0]["target"] == "agent:qa"


def test_developer_without_write_permission_is_refused_before_any_model_call(client, db):
    client.put("/agents/developer/permissions", json={"actions": ["read", "run_tests"]})
    root = submit(client, "Build a landing page for the company")
    assert root["status"] == "blocked"
    s = steps(client, root["id"])
    assert s["research"]["status"] == "done" and s["build"]["status"] == "failed"
    denied = [a for a in audit(client) if a["action"] == "policy.denied"]
    assert denied and denied[0]["details"]["action"] == "runner_tools"
    build = db.get(Task, s["build"]["id"])
    assert "write_file" in build.result_summary
    starts = [a for a in audit(client) if a["action"] == "task.started" and a["details"].get("step") == "build"]
    assert starts == []  # no model call was started for the refused step


def test_ops_lists_agents_in_thread_mode_too(client):
    out = client.get("/ops").json()
    keys = [a["key"] for a in out["agents"]]
    assert keys[:2] == ["director", "strategy"] and "developer" in keys
    dev = next(a for a in out["agents"] if a["key"] == "developer")
    assert "write_file" in dev["actions"] and dev["paused"] is False

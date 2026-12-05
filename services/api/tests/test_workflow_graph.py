"""Command Center second pass: workflow graph from real records, analytics additions."""
from sqlalchemy import select

from app.models import ModelUsage


def test_workflow_graph_from_real_steps_and_events(client):
    root = client.post("/requests", json={"text": "Build and deploy the form [mock:qa-fail-once]"}).json()
    g = client.get(f"/workflow/{root['id']}").json()
    ids = [n["id"] for n in g["nodes"]]
    assert ids[0] == "director" and ids[-1] == "founder"
    assert {"research", "build", "qa", "release"} <= set(ids)
    assert any(i.startswith("build#2") for i in ids) and any(i.startswith("qa#2") for i in ids)  # rework round
    edges = {(e["source"], e["target"]): e["kind"] for e in g["edges"]}
    assert edges[("director", "research")] == "plan"
    assert edges[("research", "build")] == "depends"
    assert edges[("build", "qa")] == "depends"
    assert edges[("qa", "build#2")] == "rework"
    nodes = {n["id"]: n for n in g["nodes"]}
    assert nodes["director"]["status"] == "done"
    assert nodes["qa"]["status"] == "done" and nodes["qa"]["finished_at"]  # QA verdict mapped onto the QA step
    assert nodes["research"]["started_at"] and nodes["research"]["events"] >= 2
    assert nodes["release"]["status"] == "awaiting_approval" and nodes["release"]["pending_approvals"] == 1
    actions = [e["action"] for e in g["events"]]
    assert actions[0] == "request.submitted" and "task.rework" in actions and "approval.requested" in actions
    assert all(e["step"] in set(ids) | {None} for e in g["events"])
    # after approval the run finishes and the founder node waits for the review
    approval = client.get("/approvals").json()[0]
    client.post(f"/approvals/{approval['id']}/decision", json={"decision": "approve"})
    g = client.get(f"/workflow/{root['id']}").json()
    assert {n["id"]: n for n in g["nodes"]}["founder"]["status"] == "awaiting_approval"
    assert g["root"]["status"] == "review"


def test_workflow_unknown_or_step_id_is_404(client):
    root = client.post("/requests", json={"text": "Write a note"}).json()
    detail = client.get(f"/tasks/{root['id']}").json()
    assert client.get("/workflow/99999").status_code == 404
    assert client.get(f"/workflow/{detail['subtasks'][0]['id']}").status_code == 404


def test_analytics_by_agent_and_pending_proposals(client, db):
    db.add(ModelUsage(provider="anthropic", model="claude-sonnet-5-5", agent_key="research", cost_usd=0.02))
    db.add(ModelUsage(provider="openai", model="gpt-6.2-sol", agent_key="director", cost_usd=0.01))
    db.commit()
    client.post("/requests", json={"text": "Look into it [mock:propose-note]"})
    a = client.get("/analytics").json()
    by_agent = {x["agent"]: x for x in a["api_usage"]["by_agent"]}
    assert by_agent["research"]["cost_usd"] == 0.02 and by_agent["director"]["calls"] == 1
    assert a["knowledge"]["proposals_pending"] == 1
    assert a["knowledge"]["by_kind"].get("proposal") == 1

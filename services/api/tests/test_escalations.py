"""Milestone 5, phase 5.4: blocked requests and failed self-repairs reach the founder as escalations (mock, $0)."""
from datetime import timedelta

from sqlalchemy import select

from app.audit import record
from app.models import Approval, utcnow


def submit(client, text):
    r = client.post("/requests", json={"project_key": "os", "text": text})
    assert r.status_code == 201, r.text
    return r.json()


def pending(client):
    return [a for a in client.get("/approvals").json() if a["action_type"] == "escalation"]


def actions(client):
    return [a["action"] for a in client.get("/audit", params={"limit": 1000}).json()]


def blocked_request(client):
    root = submit(client, "Build it [mock:payment]")  # payment is always refused, so the request blocks
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "blocked"
    return root


def test_blocked_request_raises_one_escalation(client):
    root = blocked_request(client)
    items = pending(client)
    assert len(items) == 1
    esc = items[0]
    assert esc["task_id"] == root["id"] and esc["risk"] == "info"
    assert esc["details"]["kind"] == "request.blocked" and esc["details"]["reason"]
    assert "escalation.raised" in actions(client)


def test_approve_retries_and_a_second_block_gives_one_new_item(client):
    root = blocked_request(client)
    esc = pending(client)[0]
    r = client.post(f"/approvals/{esc['id']}/decision", json={"decision": "approve", "note": "try again"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert "request.resumed" in actions(client)
    # the payment is refused again, so the request blocks again: one new pending item, not two
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "blocked"
    items = pending(client)
    assert len(items) == 1 and items[0]["id"] != esc["id"]


def test_reject_closes_the_request(client):
    root = blocked_request(client)
    esc = pending(client)[0]
    r = client.post(f"/approvals/{esc['id']}/decision", json={"decision": "reject", "note": "not needed"})
    assert r.status_code == 200
    task = client.get(f"/tasks/{root['id']}").json()
    assert task["status"] == "failed" and task["result_summary"].startswith("Closed by the founder")
    assert pending(client) == [] and "request.closed" in actions(client)


def test_resume_closes_the_open_escalation(client, db):
    root = blocked_request(client)
    esc_id = pending(client)[0]["id"]
    assert client.post(f"/tasks/{root['id']}/resume", json={"note": "budget raised"}).status_code == 200
    db.expire_all()
    old = db.get(Approval, esc_id)
    assert old.status == "approved" and old.note.startswith("resumed")


def test_expired_escalation_does_not_fail_the_request(client, db):
    root = blocked_request(client)
    esc = db.scalars(select(Approval).where(Approval.action_type == "escalation")).one()
    esc.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert pending(client) == []
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "blocked"  # still blocked, can be resumed


def test_system_escalations_list_and_acknowledge(client, db):
    record(db, "watchdog", "watchdog.escalated", "component:worker", {"reason": "restart did not take"})
    record(db, "scheduler", "health.alert", "health", {"problems": ["api down"]})
    record(db, "watchdog", "watchdog.repaired", "component:api", {})  # not an escalation
    db.commit()
    items = client.get("/escalations/system").json()
    assert [i["action"] for i in items] == ["health.alert", "watchdog.escalated"]
    r = client.post(f"/escalations/system/{items[1]['id']}/acknowledge")
    assert r.status_code == 200
    assert [i["action"] for i in client.get("/escalations/system").json()] == ["health.alert"]
    everything = client.get("/escalations/system", params={"all": True}).json()
    assert {i["action"]: i["acknowledged"] for i in everything} == {"health.alert": False, "watchdog.escalated": True}
    assert "escalation.acknowledged" in actions(client)


def test_acknowledge_unknown_or_other_entry_is_404(client, db):
    assert client.post("/escalations/system/999999/acknowledge").status_code == 404
    record(db, "founder", "request.submitted", "task:1", {})
    db.commit()
    other = client.get("/audit", params={"limit": 1}).json()[0]["id"]
    assert client.post(f"/escalations/system/{other}/acknowledge").status_code == 404

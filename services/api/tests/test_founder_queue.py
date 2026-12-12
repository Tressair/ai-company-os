"""Bridge B1: GET /founder/waiting lists everything waiting on the founder, oldest first (mock, $0, read only)."""
from datetime import timedelta

from app.audit import record
from app.models import Approval, StoreChange, utcnow


def waiting(client):
    r = client.get("/founder/waiting")
    assert r.status_code == 200, r.text
    return r.json()


def test_empty_when_nothing_waits(client):
    w = waiting(client)
    assert w["total"] == 0 and w["items"] == [] and w["oldest"] is None
    assert set(w["counts"]) == {"plan", "approval", "report", "system", "store"}


def test_plan_and_finished_report_and_escalation_show_up(client):
    plan = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    done = client.post("/requests", json={"text": "Write the about page"}).json()      # runs to its report
    blocked = client.post("/requests", json={"text": "Build it [mock:payment]"}).json()  # refused -> escalation
    w = waiting(client)
    by_kind = {(i["kind"], i.get("task_id", i["id"])) for i in w["items"]}
    assert ("plan", plan["id"]) in by_kind
    assert client.get(f"/tasks/{done['id']}").json()["status"] == "review"
    assert ("report", done["id"]) in by_kind
    assert ("approval", blocked["id"]) in by_kind
    assert w["total"] == len(w["items"]) == sum(w["counts"].values())
    assert [i["since"] for i in w["items"]] == sorted(i["since"] for i in w["items"])


def test_started_plan_leaves_the_list(client):
    plan = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    assert waiting(client)["counts"]["plan"] == 1
    body = {}
    p = client.get(f"/tasks/{plan['id']}/plan").json()
    if "plan_revision" in p:  # Bridge A/B: Start names the revision it approves
        body = {"plan_revision": p["plan_revision"]}
    assert client.post(f"/tasks/{plan['id']}/start", json=body).status_code == 200
    assert all(not (i["kind"] == "plan" and i["id"] == plan["id"]) for i in waiting(client)["items"])


def test_expired_approvals_and_decided_store_changes_are_left_out(client, db):
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    db.add(Approval(task_id=root["id"], requested_by="research", action_type="publish", risk="medium",
                    details={"task": "old"}, expires_at=utcnow() - timedelta(minutes=1)))
    db.add(StoreChange(source="ai:chatgpt", kind="other", target="home", summary="Rename the hero",
                       change={}, gate="approval", status="pending"))
    db.add(StoreChange(source="ai:chatgpt", kind="text", target="faq", summary="Applied already",
                       change={}, gate="auto", status="applied"))
    db.commit()
    w = waiting(client)
    assert w["counts"]["approval"] == 0
    assert [i["title"] for i in w["items"] if i["kind"] == "store"] == ["Rename the hero"]


def test_system_escalations_count_until_acknowledged(client, db):
    record(db, "watchdog", "watchdog.escalated", "component:worker", {"reason": "restart did not take"})
    db.commit()
    w = waiting(client)
    assert w["counts"]["system"] == 1
    esc = next(i for i in w["items"] if i["kind"] == "system")
    assert client.post(f"/escalations/system/{esc['id']}/acknowledge").status_code == 200
    assert waiting(client)["counts"]["system"] == 0


def test_reading_the_list_changes_nothing(client):
    client.post("/requests", json={"text": "Write the FAQ", "review_plan": True})
    before = client.get("/audit", params={"limit": 1000}).json()
    waiting(client)
    assert client.get("/audit", params={"limit": 1000}).json() == before

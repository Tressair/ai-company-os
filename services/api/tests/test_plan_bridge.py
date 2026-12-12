"""Founder-to-Execution Bridge (docs/FOUNDER_EXECUTION_BRIDGE.md, A and B): the plan has a revision and a
digest, and Start approves exactly the revision the founder reviewed, once."""
from datetime import timedelta

from sqlalchemy import select

from app.models import Approval, AuditLog, Task, utcnow


def _steps(plan: dict) -> list[dict]:
    return [{k: s[k] for k in ("key", "agent", "title", "description", "depends_on", "kind", "reviews")}
            for s in plan["steps"]]


def _audit(db, action: str) -> list[AuditLog]:
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


def _starts(db, root_id: int) -> list[Approval]:
    return list(db.scalars(select(Approval).where(Approval.task_id == root_id, Approval.action_type == "plan.start")))


def _waiting(client) -> tuple[int, dict]:
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    return root["id"], client.get(f"/tasks/{root['id']}/plan").json()


def _edit(client, root_id: int, plan: dict, title: str) -> dict:
    steps = _steps(plan)
    steps[0]["title"] = title
    r = client.put(f"/tasks/{root_id}/plan", json={"steps": steps})
    assert r.status_code == 200, r.text
    return r.json()


def test_plan_has_a_revision_and_digest_that_follow_edits(client, db):
    root_id, plan = _waiting(client)
    assert plan["plan_revision"] == 1 and len(plan["plan_digest"]) == 64
    assert client.get(f"/tasks/{root_id}/plan").json()["plan_digest"] == plan["plan_digest"]  # stable

    edited = _edit(client, root_id, plan, "Collect the ten most common questions")
    assert edited["plan_revision"] == 2 and edited["plan_digest"] != plan["plan_digest"]
    assert _audit(db, "plan.edited")[-1].details["plan_revision"] == 2

    same = client.put(f"/tasks/{root_id}/plan", json={"steps": _steps(edited)}).json()  # no change: same revision
    assert same["plan_revision"] == 2 and same["plan_digest"] == edited["plan_digest"]


def test_changed_plan_needs_a_fresh_review(client, db):
    """Acceptance test 1: Start bound to an old revision starts nothing; the current one starts once."""
    root_id, plan = _waiting(client)
    edited = _edit(client, root_id, plan, "Collect the ten most common questions")

    stale = client.post(f"/tasks/{root_id}/start", json={"plan_revision": 1})
    assert stale.status_code == 409 and "changed since you looked" in stale.json()["detail"]
    assert db.get(Task, root_id).status == "plan_review"
    assert _starts(db, root_id) == [] and _audit(db, "plan.started") == []
    rejected = _audit(db, "plan.start_rejected")
    assert len(rejected) == 1 and rejected[0].details == {"asked_revision": 1, "plan_revision": 2, "reason": "stale"}

    ok = client.post(f"/tasks/{root_id}/start", json={"plan_revision": 2, "note": "go"})
    assert ok.status_code == 200, ok.text
    [approval] = _starts(db, root_id)
    assert approval.status == "approved" and approval.decided_by == "founder"
    assert approval.details["plan_revision"] == 2 and approval.details["plan_digest"] == edited["plan_digest"]
    assert approval.dedupe_key == f"plan.start:{root_id}:2"
    started = _audit(db, "plan.started")
    assert len(started) == 1 and started[0].details["plan_digest"] == edited["plan_digest"]


def test_double_start_records_one_decision(client, db):
    """Acceptance test 4 (sequential form): the second Start of the same revision is refused."""
    root_id, plan = _waiting(client)
    assert client.post(f"/tasks/{root_id}/start", json={"plan_revision": 1}).status_code == 200
    assert client.post(f"/tasks/{root_id}/start", json={"plan_revision": 1}).status_code == 409
    assert len(_starts(db, root_id)) == 1 and len(_audit(db, "plan.started")) == 1


def test_a_start_that_loses_the_race_changes_nothing(client, db):
    """Acceptance test 4 (race form): if another Start already recorded this revision, the unique
    dedupe key refuses the second decision and the request stays as the first Start left it."""
    root_id, _ = _waiting(client)
    now = utcnow()
    db.add(Approval(task_id=root_id, requested_by="director", action_type="plan.start", risk="low",
                    details={"plan_revision": 1}, status="approved", decided_by="founder", decided_at=now,
                    expires_at=now + timedelta(seconds=1), dedupe_key=f"plan.start:{root_id}:1"))
    db.commit()
    r = client.post(f"/tasks/{root_id}/start", json={"plan_revision": 1})
    assert r.status_code == 409 and "already started" in r.json()["detail"]
    db.expire_all()
    assert db.get(Task, root_id).status == "plan_review"  # rolled back with the losing decision
    assert len(_starts(db, root_id)) == 1 and _audit(db, "plan.started") == []


def test_start_without_a_revision_is_refused(client, db):
    """Fails closed: a Start that does not say which revision it approves starts nothing."""
    root_id, _ = _waiting(client)
    assert client.post(f"/tasks/{root_id}/start", json={}).status_code == 422
    assert db.get(Task, root_id).status == "plan_review" and _starts(db, root_id) == []


def test_every_refused_start_is_audited(client, db):
    root_id, _ = _waiting(client)
    assert client.post(f"/tasks/{root_id}/start", json={"plan_revision": 5}).status_code == 409  # stale
    assert client.post(f"/tasks/{root_id}/start", json={"plan_revision": 1}).status_code == 200
    assert client.post(f"/tasks/{root_id}/start", json={"plan_revision": 1}).status_code == 409  # not waiting
    from app.main import _request_lock
    lock = _request_lock(db)
    other = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()["id"]
    assert lock.acquire(other, "worker-a/job-1", 300)
    assert client.post(f"/tasks/{other}/start", json={"plan_revision": 1}).status_code == 409  # busy
    lock.release(other, "worker-a/job-1")
    reasons = [e.details["reason"] for e in _audit(db, "plan.start_rejected")]
    assert reasons == ["stale", "not_waiting", "busy"]


def test_digest_covers_business_unit_and_spending_cap(client, db):
    root_id, plan = _waiting(client)
    assert client.put("/budget", json={"per_request_usd": 0.5}).status_code in (200, 204)
    assert client.get(f"/tasks/{root_id}/plan").json()["plan_digest"] != plan["plan_digest"]


def test_editing_a_running_plan_needs_a_fresh_start(client, db):
    root = client.post("/requests", json={"text": "Build and deploy the page"}).json()  # waits at the deploy gate
    plan = client.get(f"/tasks/{root['id']}/plan").json()
    steps = _steps(plan) + [{"key": "announce", "agent": "strategy", "title": "Announce", "description": "",
                             "depends_on": ["release"], "kind": "work", "reviews": None}]
    out = client.put(f"/tasks/{root['id']}/plan", json={"steps": steps}).json()
    assert out["status"] == "plan_review" and out["plan_revision"] == 2
    approval = client.get("/approvals").json()[0]
    client.post(f"/approvals/{approval['id']}/decision", json={"decision": "approve"})
    detail = client.get(f"/tasks/{root['id']}").json()
    assert {t["step_key"]: t["status"] for t in detail["subtasks"]}["announce"] == "todo"  # nothing ran
    assert detail["status"] == "plan_review"
    assert client.post(f"/tasks/{root['id']}/start", json={"plan_revision": 2}).status_code == 200
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"


def test_revision_must_be_positive(client):
    root_id, _ = _waiting(client)
    assert client.post(f"/tasks/{root_id}/start", json={"plan_revision": 0}).status_code == 422


def test_a_request_without_plan_review_records_the_founders_go(client, db):
    from app.models import Approval
    root = client.post("/requests", json={"text": "Write the FAQ"}).json()
    [a] = db.scalars(select(Approval).where(Approval.task_id == root["id"], Approval.action_type == "plan.start"))
    assert a.status == "approved" and a.details == {"plan_revision": 1, "source": "founder_request"}
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"

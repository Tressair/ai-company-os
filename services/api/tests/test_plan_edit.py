"""Workflow editing: the founder reviews and edits a request's plan. Started, finished and gated work
is locked; approval gates come only from the Director; every edit is audited."""
from sqlalchemy import select

from app import runner
from app.models import AuditLog, Task


def _steps(plan: dict) -> list[dict]:
    """The plan as the editor sends it back."""
    return [{k: s[k] for k in ("key", "agent", "title", "description", "depends_on", "kind", "reviews")}
            for s in plan["steps"]]


def _audit(db, action: str) -> list[AuditLog]:
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


def test_review_plan_waits_for_start(client, db):
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    assert root["status"] == "plan_review"
    assert {t["status"] for t in root["subtasks"]} == {"todo"}
    assert _audit(db, "task.started") == [] and len(_audit(db, "plan.ready_for_review")) == 1
    plan = client.get(f"/tasks/{root['id']}/plan").json()
    assert plan["editable"] is True and plan["running_now"] is False
    assert [s["key"] for s in plan["steps"]] == ["research", "build", "qa"]
    assert not any(s["locked"] for s in plan["steps"])

    started = client.post(f"/tasks/{root['id']}/start", json={"note": "looks good", "plan_revision": 1})
    assert started.status_code == 200 and started.json()["status"] == "review"
    assert len(_audit(db, "plan.started")) == 1
    assert client.post(f"/tasks/{root['id']}/start", json={"plan_revision": 1}).status_code == 409  # only once


def test_without_review_plan_the_request_runs_at_once(client):
    assert client.post("/requests", json={"text": "Write the FAQ"}).json()["status"] == "review"


def test_edit_before_start_changes_adds_and_removes_steps(client, db):
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    steps = _steps(client.get(f"/tasks/{root['id']}/plan").json())
    research = next(s for s in steps if s["key"] == "research")
    research["title"] = "Collect the ten most common questions"
    research["agent"] = "strategy"
    steps = [s for s in steps if s["key"] not in ("build", "qa")]  # drop the build and its review
    steps.append({"key": "write", "agent": "research", "title": "Write the answers", "description": "Plain words.",
                  "depends_on": ["research"], "kind": "work", "reviews": None})
    steps.append({"key": "check", "agent": "qa", "title": "Check the answers", "description": "",
                  "depends_on": ["write"], "kind": "review", "reviews": "write"})
    r = client.put(f"/tasks/{root['id']}/plan", json={"steps": steps, "note": "smaller plan"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["changes"] == {"added": ["write", "check"], "removed": ["build", "qa"], "changed": ["research"]}
    assert out["status"] == "plan_review"  # still waits for Start
    by_key = {s["key"]: s for s in out["steps"]}
    assert by_key["research"]["agent"] == "strategy" and by_key["research"]["title"].startswith("Collect")
    edits = _audit(db, "plan.edited")
    assert len(edits) == 1 and edits[0].details["removed"] == ["build", "qa"] and edits[0].details["note"] == "smaller plan"

    done = client.post(f"/tasks/{root['id']}/start", json={"plan_revision": out["plan_revision"]}).json()
    assert done["status"] == "review"
    assert {t["step_key"]: t["status"] for t in done["subtasks"]} == {"research": "done", "write": "done", "check": "done"}


def test_unchanged_plan_records_nothing(client, db):
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    steps = _steps(client.get(f"/tasks/{root['id']}/plan").json())
    r = client.put(f"/tasks/{root['id']}/plan", json={"steps": steps})
    assert r.status_code == 200 and r.json()["changes"] == {"added": [], "removed": [], "changed": []}
    assert _audit(db, "plan.edited") == []


def test_started_finished_and_gated_steps_are_locked(client, db):
    root = client.post("/requests", json={"text": "Build and deploy the page"}).json()  # stops at the deploy approval
    plan = client.get(f"/tasks/{root['id']}/plan").json()
    by_key = {s["key"]: s for s in plan["steps"]}
    assert by_key["research"]["locked_reason"] == "finished"
    assert by_key["release"]["locked_reason"] == "waiting for approval"
    steps = _steps(plan)

    no_research = [s for s in steps if s["key"] != "research"]
    r = client.put(f"/tasks/{root['id']}/plan", json={"steps": no_research})
    assert r.status_code == 409 and "cannot be removed" in r.json()["detail"]

    renamed = [dict(s, title="Ship it") if s["key"] == "release" else s for s in steps]
    r = client.put(f"/tasks/{root['id']}/plan", json={"steps": renamed})
    assert r.status_code == 409 and "cannot be changed" in r.json()["detail"]

    # adding a step after the gated one is fine, but the running request now needs a fresh Start of the
    # new revision before anything more runs; then the new step runs once the founder approves the deploy
    steps.append({"key": "announce", "agent": "strategy", "title": "Write the announcement", "description": "",
                  "depends_on": ["release"], "kind": "work", "reviews": None})
    edited = client.put(f"/tasks/{root['id']}/plan", json={"steps": steps})
    assert edited.status_code == 200 and edited.json()["status"] == "plan_review"
    assert _audit(db, "plan.reapproval_required")[0].details == {"was": "in_progress", "plan_revision": 2}
    assert client.post(f"/tasks/{root['id']}/start", json={"plan_revision": 2}).status_code == 200
    approval = client.get("/approvals").json()[0]
    client.post(f"/approvals/{approval['id']}/decision", json={"decision": "approve"})
    detail = client.get(f"/tasks/{root['id']}").json()
    assert {t["step_key"]: t["status"] for t in detail["subtasks"]}["announce"] == "done"
    assert detail["status"] == "review"


def test_approval_gates_cannot_be_added_or_removed(client, db):
    root = client.post("/requests", json={"text": "Build and deploy the page", "review_plan": True}).json()
    steps = _steps(client.get(f"/tasks/{root['id']}/plan").json())
    for s in steps:
        if s["key"] == "release":
            s["title"] = "Deploy to the test site"  # still todo: editable, but its gate stays
    steps.append({"key": "pay", "agent": "automation", "title": "Pay the host", "description": "",
                  "depends_on": ["qa"], "kind": "work", "reviews": None, "action": {"type": "payment"}})
    assert client.put(f"/tasks/{root['id']}/plan", json={"steps": steps}).status_code == 200
    tasks = {t.step_key: t for t in db.scalars(select(Task).where(Task.root_id == root["id"]))}
    db.expire_all()
    assert tasks["release"].action == {"type": "deploy"} and tasks["release"].title == "Deploy to the test site"
    assert tasks["pay"].action is None  # an action sent by the editor is ignored


def test_invalid_plans_are_refused_and_nothing_changes(client, db):
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    base = _steps(client.get(f"/tasks/{root['id']}/plan").json())

    def put(steps):
        return client.put(f"/tasks/{root['id']}/plan", json={"steps": steps})

    circle = [dict(s, depends_on=["qa"]) if s["key"] == "research" else s for s in base]
    assert put(circle).status_code == 422 and "circle" in put(circle).json()["detail"]
    unknown_agent = [dict(s, agent="nobody") if s["key"] == "build" else s for s in base]
    assert put(unknown_agent).status_code == 422
    unknown_dep = [dict(s, depends_on=["ghost"]) if s["key"] == "build" else s for s in base]
    assert put(unknown_dep).status_code == 422
    duplicate = base + [dict(base[0])]
    assert put(duplicate).status_code == 422
    rework_key = base + [dict(base[0], key="build#2")]
    assert put(rework_key).status_code == 422  # "#" is reserved for rework rounds
    review_of_nothing = base + [{"key": "x", "agent": "qa", "title": "Review", "description": "",
                                 "depends_on": [], "kind": "review", "reviews": None}]
    assert put(review_of_nothing).status_code == 422
    assert _audit(db, "plan.edited") == []
    assert [s["key"] for s in client.get(f"/tasks/{root['id']}/plan").json()["steps"]] == ["research", "build", "qa"]


def test_finished_request_cannot_be_edited(client):
    root = client.post("/requests", json={"text": "Write the FAQ"}).json()
    client.post(f"/tasks/{root['id']}/accept", json={})
    plan = client.get(f"/tasks/{root['id']}/plan").json()
    assert plan["editable"] is False
    assert client.put(f"/tasks/{root['id']}/plan", json={"steps": _steps(plan)}).status_code == 409


def test_no_edit_while_a_step_is_running(client, monkeypatch):
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    steps = _steps(client.get(f"/tasks/{root['id']}/plan").json())
    monkeypatch.setattr(runner, "state", lambda: {"running": root["id"], "queued": []})
    r = client.put(f"/tasks/{root['id']}/plan", json={"steps": steps})
    assert r.status_code == 409 and "running" in r.json()["detail"]


def test_plan_endpoints_need_sign_in_and_unknown_request_is_404(client):
    assert client.get("/tasks/99999/plan").status_code == 404
    assert client.post("/tasks/99999/start", json={"plan_revision": 1}).status_code == 404
    assert client.get("/tasks/1/plan", headers={"Authorization": ""}).status_code == 401


def _lock(db):
    from sqlalchemy.orm import sessionmaker
    from app.worker_runtime.root_lock import RootLock
    return RootLock(sessionmaker(bind=db.get_bind()))


def test_plan_is_locked_while_a_queue_worker_runs_the_request(client, db):
    """Queue mode: the worker runs the request in another process, so the plan editor checks the request
    lock the worker holds instead of the API's own runner."""
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    lock = _lock(db)
    assert lock.acquire(root["id"], "worker-a/job-1", 300)
    plan = client.get(f"/tasks/{root['id']}/plan").json()
    assert plan["running_now"] is True
    steps = _steps(plan)
    steps[0]["title"] = "Changed while a worker runs the request"
    r = client.put(f"/tasks/{root['id']}/plan", json={"steps": steps})
    assert r.status_code == 409 and "running right now" in r.json()["detail"]
    assert _audit(db, "plan.edited") == []
    assert lock.holder(root["id"])["owner"] == "worker-a/job-1"  # the worker's lock is left alone

    lock.release(root["id"], "worker-a/job-1")
    assert client.get(f"/tasks/{root['id']}/plan").json()["running_now"] is False
    r = client.put(f"/tasks/{root['id']}/plan", json={"steps": steps})
    assert r.status_code == 200, r.text
    assert lock.holder(root["id"]) is None  # the editor releases the lock it took for the save


def test_expired_worker_lock_does_not_block_the_plan(client, db):
    from datetime import datetime, timedelta, timezone
    from app.worker_runtime.root_lock import RootLock
    from sqlalchemy.orm import sessionmaker
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    past = RootLock(sessionmaker(bind=db.get_bind()), clock=lambda: datetime.now(timezone.utc) - timedelta(hours=1))
    assert past.acquire(root["id"], "dead-worker/job-1", 60)  # expired 59 minutes ago
    plan = client.get(f"/tasks/{root['id']}/plan").json()
    assert plan["running_now"] is False
    assert client.put(f"/tasks/{root['id']}/plan", json={"steps": _steps(plan)}).status_code == 200

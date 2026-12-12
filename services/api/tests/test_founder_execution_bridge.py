"""Founder-to-Execution Bridge (docs/FOUNDER_EXECUTION_BRIDGE.md): nothing runs that the founder has not
approved, a yes counts only for the plan revision the founder saw, and a lost or repeated launch never
loses or doubles a request. One test per acceptance test in the spec."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import control
from app.job_queue import JobRow, SqlJobQueue
from app.models import Approval, AuditLog, Message, Task
from app.orchestrator import PLAN_START_ACTION, ConflictError, Orchestrator
from app.worker_runtime.launcher import make_launcher
from app.worker_runtime.relaunch import relaunch_sweeper


def _steps(plan: dict) -> list[dict]:
    return [{k: s[k] for k in ("key", "agent", "title", "description", "depends_on", "kind", "reviews")}
            for s in plan["steps"]]


def _audit(db, action: str, root_id: int | None = None) -> list[AuditLog]:
    q = select(AuditLog).where(AuditLog.action == action)
    if root_id is not None:
        q = q.where(AuditLog.target == f"task:{root_id}")
    return list(db.scalars(q.order_by(AuditLog.id)))


def _start_approvals(db, root_id: int) -> list[Approval]:
    return list(db.scalars(select(Approval).where(Approval.task_id == root_id,
                                                  Approval.action_type == PLAN_START_ACTION)))


def _jobs(db, root_id: int) -> list[JobRow]:
    db.expire_all()
    return [j for j in db.scalars(select(JobRow).where(JobRow.kind == "request.run"))
            if (j.payload or {}).get("root_id") == root_id]


def _new_request(client) -> int:
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    assert root["status"] == "plan_review"
    return root["id"]


def _sessions(db):
    return sessionmaker(bind=db.get_bind(), expire_on_commit=False)


def _queue_orchestrator(db) -> tuple[Orchestrator, SqlJobQueue]:
    queue = SqlJobQueue(_sessions(db))
    return Orchestrator(db, launcher=make_launcher(queue)), queue


# 1 ------------------------------------------------------------------------------------------------
def test_changed_plan_needs_a_fresh_approval(client, db):
    rid = _new_request(client)
    plan = client.get(f"/tasks/{rid}/plan").json()
    assert plan["plan_revision"] == 1 and len(plan["plan_digest"]) == 64
    first_digest = plan["plan_digest"]

    steps = _steps(plan)
    steps[0]["title"] = "Collect the ten most common questions"
    edited = client.put(f"/tasks/{rid}/plan", json={"steps": steps}).json()
    assert edited["plan_revision"] == 2 and edited["plan_digest"] != first_digest

    stale = client.post(f"/tasks/{rid}/start", json={"plan_revision": 1})
    assert stale.status_code == 409 and "changed since you looked" in stale.json()["detail"]
    assert _start_approvals(db, rid) == [] and _audit(db, "plan.started", rid) == []
    assert db.get(Task, rid).status == "plan_review"

    ok = client.post(f"/tasks/{rid}/start", json={"plan_revision": 2})
    assert ok.status_code == 200, ok.text
    [approval] = _start_approvals(db, rid)
    assert approval.status == "approved" and approval.decided_by
    assert approval.details["plan_revision"] == 2 and approval.details["plan_digest"] == edited["plan_digest"]
    assert approval.details["bound"] is True
    assert _audit(db, "plan.started", rid)[0].details["plan_digest"] == edited["plan_digest"]
    assert _audit(db, "plan.started_unbound", rid) == []


def test_changed_plan_queues_no_job_and_the_right_revision_queues_one(client, db):
    rid = _new_request(client)
    steps = _steps(client.get(f"/tasks/{rid}/plan").json())
    steps[0]["title"] = "Changed"
    client.put(f"/tasks/{rid}/plan", json={"steps": steps})
    orch, _ = _queue_orchestrator(db)
    with pytest.raises(ConflictError):
        orch.start(rid, plan_revision=1)
    assert _jobs(db, rid) == []
    orch.start(rid, plan_revision=2)
    [job] = _jobs(db, rid)
    assert job.idempotency_key == f"request.run:{rid}:start:2" and job.state == "queued"


def test_a_start_without_a_revision_still_works_and_is_audited_as_unbound(client, db):
    rid = _new_request(client)
    assert client.post(f"/tasks/{rid}/start", json={}).status_code == 200
    assert len(_audit(db, "plan.started_unbound", rid)) == 1
    assert _start_approvals(db, rid)[0].details["bound"] is False


# 2 ------------------------------------------------------------------------------------------------
def test_split_verdict_waits_for_both_reviews_on_the_current_revision(client, db):
    rid = _new_request(client)
    steps = _steps(client.get(f"/tasks/{rid}/plan").json())
    steps = [s for s in steps if s["key"] != "qa"]
    for key, agent in (("finance", "qa"), ("claims", "strategy")):
        steps.append({"key": key, "agent": agent, "title": f"{key} review", "description": "",
                      "depends_on": ["build"], "kind": "review", "reviews": "build"})
    assert client.put(f"/tasks/{rid}/plan", json={"steps": steps}).status_code == 200
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": 2}).json()["status"] == "review"
    assert len(_audit(db, "task.consolidated", rid)) == 1

    # Finance passed, Claims failed: the request is blocked. The founder has the work redone.
    db.expire_all()
    by_key = {t.step_key: t for t in db.scalars(select(Task).where(Task.root_id == rid, Task.id != rid))}
    by_key["claims"].status = "failed"
    db.get(Task, rid).status = "blocked"
    db.commit()
    paused_launch = Orchestrator(db, launcher=lambda root_id: None)
    paused_launch.resume(rid, redo=["build"])
    db.expire_all()
    by_key = {t.step_key: t for t in db.scalars(select(Task).where(Task.root_id == rid, Task.id != rid))}
    assert by_key["finance"].status == "todo" and by_key["finance"].result_summary == ""  # its old pass is void
    assert by_key["claims"].status == "todo"
    assert _audit(db, "review.reset", rid)[-1].details["reviews"] == ["finance"]
    assert len(_audit(db, "task.consolidated", rid)) == 1  # no final report while the reviews are open

    Orchestrator(db).run(rid)
    db.expire_all()
    assert db.get(Task, rid).status == "review"
    assert len(_audit(db, "task.consolidated", rid)) == 2  # one new report, after both reviews passed again


def test_editing_reviewed_work_reopens_its_reviews(client, db):
    rid = _new_request(client)
    db.expire_all()
    qa = db.scalar(select(Task).where(Task.root_id == rid, Task.step_key == "qa"))
    qa.status, qa.result_summary = "done", "PASS on the old build"  # a stale verdict from an earlier run
    db.commit()
    steps = _steps(client.get(f"/tasks/{rid}/plan").json())
    for s in steps:
        if s["key"] == "build":
            s["description"] = "Build it differently"
    assert client.put(f"/tasks/{rid}/plan", json={"steps": steps}).status_code == 200
    db.expire_all()
    qa = db.get(Task, qa.id)
    assert qa.status == "todo" and qa.result_summary == ""
    assert _audit(db, "plan.edited", rid)[-1].details["reviews_reset"] == ["qa"]


# 3 ------------------------------------------------------------------------------------------------
def test_a_restart_before_the_final_report_commits_gives_exactly_one_report(client, db, monkeypatch):
    rid = _new_request(client)
    real = Orchestrator._lessons
    calls = {"n": 0}

    def crash_once(self, root, children):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("worker killed while writing the final report")
        return real(self, root, children)

    monkeypatch.setattr(Orchestrator, "_lessons", crash_once)
    orch = Orchestrator(db, launcher=lambda root_id: None)
    orch.start(rid, plan_revision=1)
    with pytest.raises(RuntimeError):
        orch.run(rid)
    db.rollback()  # the crashed transaction is gone, as after a process restart
    assert _audit(db, "task.consolidated", rid) == []

    Orchestrator(db).run(rid)  # the next worker
    Orchestrator(db).run(rid)  # and a duplicate job: nothing left to do
    db.expire_all()
    assert len(_audit(db, "task.consolidated", rid)) == 1
    reports = db.scalar(select(func.count()).select_from(Message).where(
        Message.task_id == rid, Message.type == "report", Message.body.like("Final report%")))
    assert reports == 1


# 4 ------------------------------------------------------------------------------------------------
def test_a_double_start_is_one_job(client, db):
    rid = _new_request(client)
    orch, _ = _queue_orchestrator(db)
    orch.start(rid, plan_revision=1)
    with pytest.raises(ConflictError):
        orch.start(rid, plan_revision=1)  # double click / retried HTTP call
    assert len(_jobs(db, rid)) == 1 and len(_start_approvals(db, rid)) == 1

    # Even a second Start that got past the status check (two API processes) cannot add a job.
    from app.job_queue.queue import enqueue_in_session
    from app.job_contract import JobSpec
    enqueue_in_session(db, JobSpec(kind="request.run", idempotency_key=f"request.run:{rid}:start:1",
                                   payload={"root_id": rid}))
    db.commit()
    assert len(_jobs(db, rid)) == 1


def test_start_waits_while_the_plan_is_being_edited(client, db):
    from app.worker_runtime.root_lock import RootLock
    rid = _new_request(client)
    lock = RootLock(_sessions(db))
    assert lock.acquire(rid, "api:plan-edit:other-tab", 60)
    r = client.post(f"/tasks/{rid}/start", json={"plan_revision": 1})
    assert r.status_code == 409 and db.get(Task, rid).status == "plan_review"
    lock.release(rid, "api:plan-edit:other-tab")
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": 1}).status_code == 200


# 5 ------------------------------------------------------------------------------------------------
def test_a_lost_launch_is_relaunched_once(client, db):
    rid = _new_request(client)
    Orchestrator(db, launcher=lambda root_id: None).start(rid, plan_revision=1)  # the API died before enqueue
    assert db.get(Task, rid).status == "in_progress" and _jobs(db, rid) == []

    queue = SqlJobQueue(_sessions(db))
    later = lambda: datetime.now(timezone.utc) + timedelta(minutes=10)  # noqa: E731
    sweep = relaunch_sweeper(_sessions(db), queue, clock=later)
    assert [r["root_id"] for r in sweep()] == [rid]
    [job] = _jobs(db, rid)
    assert job.state == "queued" and ":relaunch:" in job.idempotency_key
    assert len(_audit(db, "request.relaunched", rid)) == 1
    assert sweep() == []  # its job is queued: nothing more

    job.state = "succeeded"  # the run happened but changed nothing (e.g. it crashed at once)
    db.commit()
    assert sweep() == [] and len(_jobs(db, rid)) == 1  # the same state is never relaunched twice


def test_the_sweep_waits_for_quiet_and_does_nothing_while_paused(client, db):
    rid = _new_request(client)
    Orchestrator(db, launcher=lambda root_id: None).start(rid, plan_revision=1)
    queue = SqlJobQueue(_sessions(db))
    assert relaunch_sweeper(_sessions(db), queue)() == []  # changed just now: it may still be launching
    control.set_pause(db, True, "test", "founder")
    db.commit()
    later = lambda: datetime.now(timezone.utc) + timedelta(minutes=10)  # noqa: E731
    assert relaunch_sweeper(_sessions(db), queue, clock=later)() == []
    assert _jobs(db, rid) == []


def test_a_request_waiting_for_an_approval_is_not_relaunched(client, db):
    root = client.post("/requests", json={"text": "Build and deploy the page"}).json()  # stops at the deploy gate
    queue = SqlJobQueue(_sessions(db))
    later = lambda: datetime.now(timezone.utc) + timedelta(minutes=10)  # noqa: E731
    assert relaunch_sweeper(_sessions(db), queue, clock=later)() == []
    assert _jobs(db, root["id"]) == []


# 6 ------------------------------------------------------------------------------------------------
def test_pause_still_wins_after_a_start(client, db):
    rid = _new_request(client)
    control.set_pause(db, True, "test", "founder")
    db.commit()
    orch, _ = _queue_orchestrator(db)
    orch.start(rid, plan_revision=1)  # the approval is recorded and the run queued...
    assert len(_start_approvals(db, rid)) == 1 and len(_jobs(db, rid)) == 1
    Orchestrator(db).run(rid)  # ...but a worker that picks it up sends no model call while paused
    db.expire_all()
    children = list(db.scalars(select(Task).where(Task.root_id == rid, Task.id != rid)))
    assert {c.status for c in children} == {"todo"} and all(c.attempts == 0 for c in children)

    control.set_pause(db, False, "test", "founder")
    db.commit()
    Orchestrator(db).run(rid)
    db.expire_all()
    assert db.get(Task, rid).status == "review"

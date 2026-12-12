"""Founder-to-Execution Bridge, section C, in queue mode: the founder's Start and its job are saved
in one transaction, a repeated Start can't add a job, and the scheduler relaunches a running request
whose job was lost (after a grace period, at most twice, then the request is blocked for the founder)."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import control, runner
from app.config import settings
from app.job_queue import JobRow, SqlJobQueue
from app.models import Approval, AuditLog, Task, utcnow
from app.worker_runtime import Worker, WorkerSettings
from app.worker_runtime.relaunch import sweep_lost_launches
from app.worker_runtime.root_lock import RootLock

from worker_helpers import sessions


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc) + timedelta(seconds=60)  # API jobs (real time) are due

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def queue(engine, clock):
    return SqlJobQueue(sessions(engine), now=clock)


@pytest.fixture()
def queue_mode(monkeypatch, engine):
    monkeypatch.setattr(settings, "background_runs", True)
    monkeypatch.setattr(settings, "run_mode", "queue")
    monkeypatch.setattr(runner, "session_factory", sessions(engine))


def _worker(engine, queue, clock) -> Worker:
    return Worker(queue, sessions(engine), WorkerSettings(id="w1", poll_s=0.01),
                  root_lock=RootLock(sessions(engine), clock=clock), heartbeat_thread=False)


def _jobs(db) -> list[JobRow]:
    db.expire_all()
    rows = list(db.scalars(select(JobRow).order_by(JobRow.id)))
    db.commit()  # end the read (SQLite: an open read blocks the worker's writes)
    return rows


def _audit(db, action: str) -> list[AuditLog]:
    db.expire_all()
    rows = list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))
    db.commit()
    return rows


def _planned(client, db, engine, queue, clock, text="Write the FAQ") -> int:
    rid = client.post("/requests", json={"project_key": "os", "text": text, "review_plan": True}).json()["id"]
    assert _worker(engine, queue, clock).run_once().action == "completed"  # the Director plans it
    db.expire_all()
    assert db.get(Task, rid).status == "plan_review"
    db.commit()
    return rid


def _start_jobs(db, rid) -> list[JobRow]:
    return [j for j in _jobs(db) if j.idempotency_key.startswith(f"request.run:{rid}:start:")]


def test_start_saves_its_job_with_the_decision(client, db, engine, queue, clock, queue_mode):
    rid = _planned(client, db, engine, queue, clock)
    r = client.post(f"/tasks/{rid}/start", json={"plan_revision": 1})
    assert r.status_code == 200, r.text
    [job] = _start_jobs(db, rid)
    assert job.idempotency_key == f"request.run:{rid}:start:1" and job.state == "queued"
    approval_id = _audit(db, "plan.started")[-1].details["approval_id"]
    assert job.payload == {"root_id": rid, "plan_revision": 1, "approval_id": approval_id}
    assert _audit(db, "plan.started")[-1].details["job_key"] == job.idempotency_key

    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": 1}).status_code == 409
    assert len(_start_jobs(db, rid)) == 1  # a repeated Start adds no job

    assert _worker(engine, queue, clock).run_once().outcome == "finished"
    db.expire_all()
    assert db.get(Task, rid).status == "review"


def test_a_refused_start_leaves_no_job(client, db, engine, queue, clock, queue_mode):
    rid = _planned(client, db, engine, queue, clock)
    now = utcnow()
    db.add(Approval(task_id=rid, requested_by="director", action_type="plan.start", risk="low", details={},
                    status="approved", decided_by="founder", decided_at=now, expires_at=now,
                    dedupe_key=f"plan.start:{rid}:1"))  # another Start won the race
    db.commit()
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": 1}).status_code == 409
    assert _start_jobs(db, rid) == []  # rolled back with the losing decision
    db.expire_all()
    assert db.get(Task, rid).status == "plan_review"


def _lost(client, db, engine, queue, clock, queue_mode_unused=None) -> int:
    """A started request whose job is gone (cancelled before any worker took it)."""
    rid = _planned(client, db, engine, queue, clock)
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": 1}).status_code == 200
    [job] = _start_jobs(db, rid)
    queue.cancel(job.id, "lost in a test")
    return rid


def _sweep(db, engine, queue, clock, minutes=10):
    out = sweep_lost_launches(db, queue, RootLock(sessions(engine), clock=clock),
                              now=utcnow() + timedelta(minutes=minutes))
    db.commit()
    return out


def test_lost_launch_is_relaunched_after_the_grace_period(client, db, engine, queue, clock, queue_mode):
    rid = _lost(client, db, engine, queue, clock)
    assert _sweep(db, engine, queue, clock, minutes=0) is None  # just started: left alone
    assert _sweep(db, engine, queue, clock) == {"relaunched": [rid], "blocked": []}
    approval_id = _audit(db, "plan.started")[-1].details["approval_id"]
    queued = [j for j in _jobs(db) if j.state == "queued"
              and j.payload == {"root_id": rid, "plan_revision": 1, "approval_id": approval_id}]
    assert len(queued) == 1  # the relaunch is bound to the exact approval it runs under
    assert [e.details for e in _audit(db, "request.relaunched")] == [{"attempt": 1, "approval_id": approval_id}]
    assert _sweep(db, engine, queue, clock) is None  # it has a job now

    assert _worker(engine, queue, clock).run_once().outcome == "finished"
    db.expire_all()
    assert db.get(Task, rid).status == "review"


def test_relaunch_gives_up_after_two_tries_and_blocks_for_the_founder(client, db, engine, queue, clock, queue_mode):
    rid = _lost(client, db, engine, queue, clock)
    for attempt in (1, 2):
        assert _sweep(db, engine, queue, clock) == {"relaunched": [rid], "blocked": []}
        for j in _jobs(db):
            if j.state == "queued":
                queue.cancel(j.id, "lost again")
    assert _sweep(db, engine, queue, clock) == {"relaunched": [], "blocked": [rid]}
    db.expire_all()
    assert db.get(Task, rid).status == "blocked"
    esc = db.scalar(select(Approval).where(Approval.task_id == rid, Approval.action_type == "escalation"))
    assert esc is not None and esc.status == "pending"
    db.commit()
    assert _sweep(db, engine, queue, clock) is None  # blocked requests are the founder's


def test_no_relaunch_while_paused_or_waiting_for_an_approval(client, db, engine, queue, clock, queue_mode):
    rid = _lost(client, db, engine, queue, clock)
    control.set_pause(db, True, reason="test", actor="founder")
    db.commit()
    assert _sweep(db, engine, queue, clock) is None
    control.set_pause(db, False, reason="test", actor="founder")
    db.commit()

    gated = client.post("/requests", json={"project_key": "os", "text": "Build and deploy the page"}).json()["id"]
    assert _worker(engine, queue, clock).run_once().action == "completed"
    db.expire_all()
    assert any(t.status == "awaiting_approval" for t in db.scalars(select(Task).where(Task.root_id == gated)))
    db.commit()
    out = _sweep(db, engine, queue, clock)
    assert out == {"relaunched": [rid], "blocked": []}  # only the lost one, not the one waiting for approval


def test_a_job_for_an_old_revision_runs_nothing(client, db, engine, queue, clock, queue_mode):
    """The job carries the revision and approval it was started under; if the plan changed after that,
    the worker runs nothing and records job.superseded. The founder's next Start brings its own job."""
    rid = _planned(client, db, engine, queue, clock)
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": 1}).status_code == 200
    db.expire_all()
    db.execute(Task.__table__.update().where(Task.id == rid).values(plan_revision=2, status="in_progress"))
    db.commit()  # stands in for an edit that landed after the job was queued
    report = _worker(engine, queue, clock).run_once()
    assert report.action == "completed"
    [sup] = _audit(db, "job.superseded")
    assert "revision 2" in sup.details["reason"]
    db.expire_all()
    assert all(t.status == "todo" for t in db.scalars(select(Task).where(Task.root_id == rid, Task.id != rid)))
    db.commit()


def test_a_job_whose_approval_is_gone_runs_nothing(client, db, engine, queue, clock, queue_mode):
    rid = _planned(client, db, engine, queue, clock)
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": 1}).status_code == 200
    db.expire_all()
    a = db.scalar(select(Approval).where(Approval.task_id == rid, Approval.action_type == "plan.start"))
    a.status = "rejected"  # revoked
    db.commit()
    assert _worker(engine, queue, clock).run_once().action == "completed"
    assert "no longer approved" in _audit(db, "job.superseded")[0].details["reason"]


def test_sweep_does_not_revive_an_unstarted_revision(client, db, engine, queue, clock, queue_mode):
    rid = _lost(client, db, engine, queue, clock)
    db.expire_all()
    db.execute(Task.__table__.update().where(Task.id == rid).values(plan_revision=2))
    db.commit()  # revision 2 was never started by the founder
    assert _sweep(db, engine, queue, clock) is None


def test_relaunch_keeps_the_approval_and_revoking_it_stops_the_work(client, db, engine, queue, clock, queue_mode):
    """Codex checkpoint 12 Dec: the scheduler relaunches a lost Start, then the approval is revoked before a
    worker picks the job up. The relaunch carries the exact approval; on pickup it is re-checked, nothing
    runs, and the request goes back to plan review (a state the founder can act on), never left in
    progress with nothing running, and never retried on its own."""
    rid = _lost(client, db, engine, queue, clock)
    assert _sweep(db, engine, queue, clock)["relaunched"] == [rid]
    a = db.scalar(select(Approval).where(Approval.task_id == rid, Approval.action_type == "plan.start"))
    relaunched = [j for j in _jobs(db) if j.state == "queued" and (j.payload or {}).get("root_id") == rid]
    assert len(relaunched) == 1 and relaunched[0].payload["approval_id"] == a.id
    a.status = "rejected"
    db.commit()

    assert _worker(engine, queue, clock).run_once().action == "completed"
    db.expire_all()
    root = db.get(Task, rid)
    steps = list(db.scalars(select(Task).where(Task.root_id == rid, Task.id != rid)))
    assert steps and all(s.status == "todo" for s in steps)  # no child work ran
    assert root.status == "plan_review" and root.plan_revision == 2
    assert _audit(db, "job.superseded") and _audit(db, "plan.reauthorization_required")
    db.commit()
    assert _sweep(db, engine, queue, clock, minutes=60) is None  # nothing retries revoked work
    db.expire_all()
    assert db.get(Task, rid).status == "plan_review"
    assert [j for j in _jobs(db) if j.state == "queued"] == []
    db.commit()

    # the founder's way forward: Start the new revision, which runs under its own fresh approval
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": 2}).status_code == 200
    _worker(engine, queue, clock).run_once()
    db.expire_all()
    assert db.get(Task, rid).status == "review"
    db.commit()


def test_a_run_without_its_approval_goes_back_to_plan_review(client, db, engine, queue, clock, queue_mode):
    """Any run path (here a job without an approval id, as from resume or unpause) is checked by the run
    itself: a revoked approval stops it and returns the request to plan review."""
    rid = _planned(client, db, engine, queue, clock)
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": 1}).status_code == 200
    db.expire_all()
    for j in _jobs(db):
        if j.state == "queued":
            j.payload = {"root_id": rid}  # an unbound job, as older paths create
    a = db.scalar(select(Approval).where(Approval.task_id == rid, Approval.action_type == "plan.start"))
    a.status = "rejected"
    db.commit()
    _worker(engine, queue, clock).run_once()
    db.expire_all()
    assert db.get(Task, rid).status == "plan_review"
    assert all(t.status == "todo" for t in db.scalars(select(Task).where(Task.root_id == rid, Task.id != rid)))
    assert _audit(db, "run.unauthorized")
    db.commit()

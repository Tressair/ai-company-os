"""Milestone 5 integration: the real PostgreSQL/SQLite job queue + the worker + the scheduler + the API,
together. Mock agents only (no provider is ever called, no money can be spent).

Acceptance points covered here (docs/MILESTONE_5_PLAN.md):
- a coordinated Director -> Research -> Developer -> QA workflow runs end to end through the queue
- a request survives a worker being killed mid-step: the next worker resumes it, nothing done twice
- QA verifies the output before the request is ready for review
- founder approvals cannot be bypassed by re-running jobs
- spending limits stop a queued request without retrying it
- the emergency stop pauses, cancels queued jobs and lets nothing new start
- scheduled maintenance jobs run on the worker; schedules ship disabled
- the operations view (`GET /ops`) shows the real queue, worker and schedule state
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

import app.job_queue  # noqa: F401 - registers the jobs / schedules tables before the engine fixture
from app import budget, control, ops, runner
from app.config import settings
from app.job_contract import JobSpec, JobState, Schedule
from app.job_queue import JobRow, ScheduleStore, SqlJobQueue, build_schedule_source, ensure_default_schedules
from app.job_scheduler.scheduler import Scheduler
from app.job_scheduler.store import SettingsCursorStore, SettingsHeartbeatStore
from app.models import Approval, AuditLog, Task
from app.worker_runtime import Worker, WorkerSettings, request_job
from app.worker_runtime.root_lock import RootLock

from worker_helpers import Models, sessions, submit


class Clock:
    """One shared clock for the queue and the request lock, so a test can let leases expire."""

    def __init__(self):
        # a minute ahead of real time: jobs the API enqueues (on real time) are already due here
        self.now = datetime.now(timezone.utc) + timedelta(seconds=60)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class KillWorker(BaseException):
    """Stands in for the worker process being killed (BaseException: nothing in the worker catches it)."""


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def queue(engine, clock):
    return SqlJobQueue(sessions(engine), now=clock)


@pytest.fixture()
def queue_mode(monkeypatch, engine):
    """The API sends requests to the durable queue instead of the in-process thread."""
    monkeypatch.setattr(settings, "background_runs", True)
    monkeypatch.setattr(settings, "run_mode", "queue")
    monkeypatch.setattr(runner, "session_factory", sessions(engine))


def worker(engine, queue, clock, wid="w1", adapter_factory=None, heartbeats=None, **cfg) -> Worker:
    return Worker(queue, sessions(engine), WorkerSettings(id=wid, poll_s=0.01, **cfg),
                  adapter_factory=adapter_factory, root_lock=RootLock(sessions(engine), clock=clock),
                  heartbeat_thread=False, heartbeats=heartbeats)


def done_reading(db, value):
    """End the test session's read transaction (SQLite: an open read blocks the worker's writes)."""
    db.commit()
    return value


def steps(db, root_id) -> dict[str, str]:
    db.expire_all()
    return done_reading(db, {t.step_key: t.status for t in db.scalars(select(Task).where(Task.root_id == root_id))})


def events(db, action: str, **match) -> list[AuditLog]:
    db.expire_all()
    rows = db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
    return done_reading(db, [r for r in rows if all((r.details or {}).get(k) == v for k, v in match.items())])


def jobs(db) -> list[JobRow]:
    db.expire_all()
    return done_reading(db, list(db.scalars(select(JobRow).order_by(JobRow.id))))


# ---------- coordinated workflow end to end ----------
def test_request_runs_end_to_end_through_the_queue(client, db, engine, queue, clock, queue_mode):
    r = client.post("/requests", json={"project_key": "os", "text": "Build a CSV to Markdown converter"})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    # the API only queued it: nothing ran in the API process
    assert [(j.kind, j.state, j.payload) for j in jobs(db)] == [("request.run", "queued", {"root_id": rid})]
    assert "done" not in steps(db, rid).values()

    report = worker(engine, queue, clock).run_once()
    assert report.action == "completed" and report.outcome == "finished"
    # Director planned, Research -> Developer -> QA ran in order, QA passed, founder reviews next
    assert steps(db, rid) == {"root": "review", "research": "done", "build": "done", "qa": "done"}
    started = [e.target for e in events(db, "task.started")]
    order = done_reading(db, {t.step_key: f"task:{t.id}" for t in db.scalars(select(Task).where(Task.root_id == rid))})
    assert started == [order["research"], order["build"], order["qa"]]
    assert [e.details["verdict"] for e in events(db, "review.recorded")] == ["PASS"]
    assert jobs(db)[0].state == "succeeded" and jobs(db)[0].result["root_status"] == "review"

    status = client.get("/ops").json()
    assert status["run_mode"] == "queue" and status["queue_installed"] is True
    assert status["queue"]["succeeded"] == 1 and status["jobs"][0]["state"] == "succeeded"


def test_killed_worker_mid_step_is_resumed_by_the_next_worker(db, engine, queue, clock):
    from app.adapters import get_adapter
    rid = submit(db, "Build a slugify helper")
    queue.enqueue(request_job(rid))

    def dies_in_build(meter):
        mock = get_adapter(meter)
        real = mock.execute

        def execute(agent, task, context):
            if task["step_key"] == "build":
                raise KillWorker()
            return real(agent, task, context)
        mock.execute = execute
        return mock

    with pytest.raises(KillWorker):
        worker(engine, queue, clock, "w1", adapter_factory=dies_in_build, lease_seconds=60).run_once()
    # the dead worker left its job leased and the build step half-done
    assert jobs(db)[0].state == "leased"
    assert steps(db, rid)["build"] == "in_progress" and steps(db, rid)["research"] == "done"

    # "restart": a new queue object and a new worker process; the old lease runs out first
    assert worker(engine, SqlJobQueue(sessions(engine), now=clock), clock, "w2").run_once() is None
    clock.advance(61)
    restarted = SqlJobQueue(sessions(engine), now=clock)
    assert restarted.recover_expired() == 1
    report = worker(engine, restarted, clock, "w2").run_once()
    assert report.action == "completed" and report.outcome == "finished"
    assert steps(db, rid) == {"root": "review", "research": "done", "build": "done", "qa": "done"}
    # nothing done twice: Research ran once, the interrupted build was recovered once, one job, 2 attempts
    research_id = db.scalar(select(Task.id).where(Task.root_id == rid, Task.step_key == "research"))
    assert len([e for e in events(db, "task.completed") if e.target == f"task:{research_id}"]) == 1
    assert len(events(db, "task.recovered", step="build")) == 1
    assert len(jobs(db)) == 1 and jobs(db)[0].state == "succeeded" and jobs(db)[0].attempts == 2


# ---------- founder governance ----------
def test_approval_cannot_be_bypassed_by_rerunning_jobs(client, db, engine, queue, clock, queue_mode):
    rid = client.post("/requests", json={"project_key": "os", "text": "Build the site and deploy it"}).json()["id"]
    w = worker(engine, queue, clock)
    assert w.run_once().outcome == "waiting"
    assert steps(db, rid)["release"] == "awaiting_approval"
    # a second job for the same request (e.g. a duplicate launch) changes nothing
    queue.enqueue(request_job(rid))
    assert w.run_once().outcome == "waiting"
    assert events(db, "action.executed") == [] and steps(db, rid)["release"] == "awaiting_approval"

    approval = done_reading(db, db.scalar(select(Approval).where(Approval.status == "pending")))
    r = client.post(f"/approvals/{approval.id}/decision", json={"decision": "approve", "note": "ok"})
    assert r.status_code == 200, r.text
    assert w.run_once().outcome == "finished"  # the approval queued a new job
    assert len(events(db, "action.executed")) == 1 and steps(db, rid)["release"] == "done"


def test_agent_pause_through_the_queue(client, db, engine, queue, clock, queue_mode):
    """Phase 5.3: a paused agent's step waits; the job ends 'waiting', and resuming the agent queues the
    request again so the next worker finishes it."""
    assert client.post("/agents/qa/pause", json={"paused": True}).status_code == 200
    rid = client.post("/requests", json={"project_key": "os", "text": "Build a CSV to Markdown converter"}).json()["id"]
    w = worker(engine, queue, clock)
    assert w.run_once().outcome == "waiting"
    assert steps(db, rid) == {"root": "in_progress", "research": "done", "build": "done", "qa": "todo"}
    r = client.post("/agents/qa/pause", json={"paused": False})
    assert r.status_code == 200 and rid in r.json()["continued_requests"]
    assert w.run_once().outcome == "finished"
    assert steps(db, rid)["qa"] == "done" and steps(db, rid)["root"] == "review"


def test_spending_limit_stops_a_queued_request_without_retry(db, engine, queue, clock):
    budget.set_caps(db, {"monthly_usd": 40, "daily_usd": 5, "per_request_usd": 0.10}, "founder")
    db.commit()
    rid = submit(db)
    job = queue.enqueue(request_job(rid))
    models = Models()  # each fake call may cost up to ~$0.40: above the $0.10 per-request cap
    report = worker(engine, queue, clock, adapter_factory=models).run_once()
    assert report.action == "failed" and report.outcome == "blocked"
    assert queue.get(job.id).state == JobState.FAILED  # not retried: a retry would hit the same cap
    assert models.calls == []  # refused before any call was sent
    assert steps(db, rid)["root"] == "blocked"


def test_emergency_stop_pauses_and_cancels_queued_jobs(client, db, engine, queue, clock, queue_mode):
    rid = client.post("/requests", json={"project_key": "os", "text": "Build a tiny tool"}).json()["id"]
    later = queue.enqueue(JobSpec(kind="report.daily", idempotency_key="report:test"))
    r = client.post("/ops/emergency-stop", json={"reason": "test stop"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["pause"]["paused"] is True and sorted(body["cancelled_jobs"]) == sorted([jobs(db)[0].id, later.id])
    assert all(j.state == "cancelled" for j in jobs(db))
    assert worker(engine, queue, clock).run_once() is None  # paused: nothing is claimed
    assert "done" not in steps(db, rid).values()
    assert len(events(db, "system.emergency_stop")) == 1

    # unpausing continues the request through a new job
    assert client.post("/system/pause", json={"paused": False}).status_code == 200
    assert worker(engine, queue, clock).run_once().outcome == "finished"
    assert steps(db, rid)["root"] == "review"


def test_only_queued_jobs_can_be_cancelled(client, db, engine, queue, clock):
    job = queue.enqueue(JobSpec(kind="report.daily", idempotency_key="report:a"))
    lease = queue.claim("w9", lease_seconds=60)
    assert lease.job.id == job.id
    r = client.post(f"/ops/jobs/{job.id}/cancel", json={"reason": "no"})
    assert r.status_code == 409 and "pause switch" in r.json()["detail"]
    other = queue.enqueue(JobSpec(kind="report.daily", idempotency_key="report:b"))
    r = client.post(f"/ops/jobs/{other.id}/cancel", json={"reason": "not needed"})
    assert r.status_code == 200 and r.json()["state"] == "cancelled"
    assert len(events(db, "job.cancelled")) == 1
    assert client.post("/ops/jobs/99999/cancel").status_code == 404


@pytest.mark.parametrize("emergency", [False, True])
def test_ops_cancellation_preserves_a_job_claimed_before_the_update(client, db, queue, monkeypatch, emergency):
    job = queue.enqueue(JobSpec(kind="report.daily", idempotency_key="concurrent-claim"))
    cancel_queued = SqlJobQueue.cancel_queued
    lease = None

    def claim_then_cancel(self, job_id, reason):
        nonlocal lease
        lease = queue.claim("concurrent-worker", lease_seconds=60)
        assert lease is not None and lease.job.id == job_id
        return cancel_queued(self, job_id, reason)

    monkeypatch.setattr(SqlJobQueue, "cancel_queued", claim_then_cancel)
    if emergency:
        response = client.post("/ops/emergency-stop")
        assert response.status_code == 200
        assert response.json()["cancelled_jobs"] == []
        assert response.json()["running_jobs"] == [job.id]
    else:
        response = client.post(f"/ops/jobs/{job.id}/cancel")
        assert response.status_code == 409

    assert queue.complete(lease, {"finished": True}).state == JobState.SUCCEEDED
    assert events(db, "job.cancelled") == []


def test_ops_endpoints_need_the_founder(client):
    client.headers.pop("Authorization")
    assert client.get("/ops").status_code == 401
    assert client.post("/ops/emergency-stop").status_code == 401
    assert client.post("/ops/schedules/daily-report", json={"enabled": True}).status_code == 401


# ---------- schedules and maintenance jobs ----------
def test_default_schedules_ship_disabled_and_the_founder_turns_them_on(client, db, engine):
    assert sorted(ensure_default_schedules(sessions(engine))) == ["brain-sync-nightly", "daily-report", "n8n-refresh", "shopify-refresh", "tressair-weekly",
                                                               "weekly-lessons"]
    assert ensure_default_schedules(sessions(engine)) == []  # idempotent, never changes existing ones
    listed = {s["key"]: s for s in client.get("/ops").json()["schedules"]}
    assert listed["daily-report"]["enabled"] is False and listed["daily-report"]["next_run_at"] is None

    r = client.post("/ops/schedules/daily-report", json={"enabled": True})
    assert r.status_code == 200 and r.json() == {"key": "daily-report", "enabled": True}
    listed = {s["key"]: s for s in client.get("/ops").json()["schedules"]}
    assert listed["daily-report"]["enabled"] is True and listed["daily-report"]["next_run_at"]
    assert len(events(db, "schedule.enabled")) == 1
    assert client.post("/ops/schedules/nope", json={"enabled": True}).status_code == 404
    # re-seeding never switches it back off
    ensure_default_schedules(sessions(engine))
    assert ScheduleStore(sessions(engine)).get("daily-report").enabled is True


def test_scheduled_maintenance_job_runs_on_the_worker(db, engine, queue, clock, tmp_path):
    sf = sessions(engine)
    ScheduleStore(sf).upsert(Schedule(key="report-every-minute", kind="report.daily", cron="* * * * *",
                                      tz="UTC", enabled=True, missed_run_policy="skip"))
    sched = Scheduler(queue, build_schedule_source(sf), SettingsCursorStore(sf), lambda: False)
    t0 = clock.now.replace(second=0, microsecond=0)
    assert sched.tick(t0).enqueued == []          # first tick only sets the cursor
    assert len(sched.tick(t0 + timedelta(minutes=1)).enqueued) == 1
    # the Operations page shows when it last ran (it used to stay "never")
    assert ScheduleStore(sf).last_run_at("report-every-minute") == t0 + timedelta(minutes=1)
    # a second scheduler instance on the same minute adds nothing (one job per occurrence)
    second = Scheduler(SqlJobQueue(sf, now=clock), build_schedule_source(sf), SettingsCursorStore(sf), lambda: False)
    second.tick(t0 + timedelta(minutes=1))
    assert len(jobs(db)) == 1

    clock.advance(120)  # the job is due
    report = worker(engine, queue, clock).run_once()
    assert report.action == "completed"
    job = jobs(db)[0]
    assert job.kind == "report.daily" and job.state == "succeeded" and "spend_usd" in job.result
    assert len(events(db, "report.daily")) == 1


def test_brain_sync_job_refuses_without_a_vault_and_is_not_retried(db, engine, queue, clock):
    job = queue.enqueue(JobSpec(kind="brain.sync", idempotency_key="sync:1"))
    report = worker(engine, queue, clock).run_once()  # the test vault folder does not exist
    assert report.action == "failed" and "brain sync refused" in report.detail
    assert queue.get(job.id).state == JobState.FAILED


def test_brain_sync_job_indexes_the_vault(db, engine, queue, clock):
    (settings.brain_dir / "Notes").mkdir(parents=True)
    (settings.brain_dir / "Notes" / "hello.md").write_text("---\nstatus: assumption\n---\n# Hello\n\nA note.\n",
                                                          encoding="utf-8")
    job = queue.enqueue(JobSpec(kind="brain.sync", idempotency_key="sync:2"))
    assert worker(engine, queue, clock).run_once().action == "completed"
    assert queue.get(job.id).state == JobState.SUCCEEDED
    assert jobs(db)[0].result["added"] == 1


def test_worker_heartbeat_is_visible_in_ops(client, db, engine, queue, clock):
    beats = SettingsHeartbeatStore(sessions(engine))
    w = worker(engine, queue, clock, "pc-worker-1", heartbeats=beats)
    stop = threading.Event()
    t = threading.Thread(target=w.run_forever, args=(stop,))
    t.start()
    try:
        for _ in range(200):
            if "pc-worker-1" in beats.last_seen():
                break
            threading.Event().wait(0.02)
        status = client.get("/ops").json()  # while the worker runs
    finally:
        stop.set()
        t.join(5)
    assert [x["id"] for x in status["workers"]] == ["pc-worker-1"]
    assert status["health"]["ok"] is True
    # a clean stop removes the heartbeat, so a stopped worker is not reported stale later
    assert client.get("/ops").json()["workers"] == []


def test_ops_without_migration_0006(client, monkeypatch):
    monkeypatch.setattr(ops, "queue_installed", lambda db: False)
    status = client.get("/ops").json()
    assert status["queue_installed"] is False and "0006" in status["note"]
    assert client.post("/ops/schedules/daily-report", json={"enabled": True}).status_code == 409
    # the emergency stop still pauses everything, even without the queue
    r = client.post("/ops/emergency-stop")
    assert r.status_code == 200 and r.json()["pause"]["paused"] is True


def test_thread_mode_stays_the_default(client):
    assert settings.run_mode == "thread"
    assert client.get("/system").json()["run_mode"] == "thread"


def test_lease_check_before_commit_is_read_only_and_sees_a_lost_lease(db, engine, queue, clock):
    """The worker checks its lease right before committing a step without writing (SQLite would wait
    on the step's own write lock); a reclaimed lease is still seen as lost."""
    queue.enqueue(JobSpec(kind="report.daily", idempotency_key="lease:1"))
    lease = queue.claim("w1", lease_seconds=30)
    assert queue.lease_held(lease) is True
    before = jobs(db)[0].updated_at
    assert queue.lease_held(lease) is True and jobs(db)[0].updated_at == before  # nothing written
    clock.advance(31)
    queue.recover_expired()
    assert queue.claim("w2", lease_seconds=30) is not None
    assert queue.lease_held(lease) is False


def test_daily_report_catches_up_once_after_the_pc_was_off(db, engine, queue, clock):
    """The 9-11 December 2026 case, end to end: the founder's daily report (07:30 Rome), the PC off at 07:30 for
    three days, then the scheduler restarts. With the shipped run_once policy exactly one catch-up report is
    queued, the worker runs it, and a second scheduler instance in the same minute adds nothing."""
    from app.job_scheduler.wiring import audit_events

    sf = sessions(engine)
    ensure_default_schedules(sf)
    store = ScheduleStore(sf)
    shipped = store.get("daily-report")
    assert (shipped.cron, shipped.tz, shipped.missed_run_policy) == ("30 7 * * *", "Europe/Rome", "run_once")
    store.enable("daily-report")  # the founder switched it on from Operations
    assert store.get("daily-report").enabled is True

    def scheduler():  # a fresh process: nothing kept in memory, the cursor lives in the database
        return Scheduler(SqlJobQueue(sf, now=clock), build_schedule_source(sf), SettingsCursorStore(sf),
                         lambda: False, events=audit_events(sf))

    def daily(result):
        return [j for j in result.enqueued if j.kind == "report.daily"]

    utc = timezone.utc
    first = scheduler()
    assert daily(first.tick(datetime(2026, 12, 8, 6, 0, tzinfo=utc))) == []  # first tick only sets the cursor
    on_time = daily(first.tick(datetime(2026, 12, 8, 6, 31, tzinfo=utc)))
    assert len(on_time) == 1 and on_time[0].payload["catch_up"] is False
    assert worker(engine, queue, clock).run_once().action == "completed"

    # the PC is off over 07:30 on 9, 10 and 11 December; the scheduler comes back on 11 December at 12:56 Rome
    restarted = scheduler()
    caught_up = daily(restarted.tick(datetime(2026, 12, 11, 11, 56, tzinfo=utc)))
    assert len(caught_up) == 1
    assert caught_up[0].payload["catch_up"] is True and caught_up[0].payload["missed_occurrences"] == 3
    assert caught_up[0].payload["occurrence"] == "2026-12-11T06:30:00+00:00"
    assert len(events(db, "schedule.catch_up")) >= 1
    assert scheduler().tick(datetime(2026, 12, 11, 11, 56, tzinfo=utc)).enqueued == []  # no double report

    assert worker(engine, queue, clock).run_once().action == "completed"
    reports = [j for j in jobs(db) if j.kind == "report.daily"]
    assert [j.state for j in reports] == ["succeeded", "succeeded"]
    assert store.last_run_at("daily-report") == datetime(2026, 12, 11, 6, 30, tzinfo=utc)

"""Milestone 5 integration: the real durable queue (lane 1) + the worker (lane 2) + the scheduler and
health check (lane 3), wired together on the test database. No provider is called."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from app import budget, control
from app.job_contract import JobSpec, JobState
from app.job_queue import SqlJobQueue, ScheduleStore, StoreScheduleSource, build_queue, build_schedule_source
from app.job_scheduler.health import evaluate
from app.job_scheduler.scheduler import Scheduler
from app.job_scheduler.store import DEFAULT_SCHEDULES, SettingsCursorStore, SettingsHeartbeatStore
from app.worker_runtime import Worker, WorkerSettings, make_launcher
from app.worker_runtime.root_lock import RootLock

from worker_helpers import Models, submit


@pytest.fixture()
def sf(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture()
def caps(db):
    budget.set_caps(db, {"monthly_usd": 40, "daily_usd": 5, "per_request_usd": 1.5}, "founder")
    db.commit()


def worker(sf, queue, models=None, kinds="request.run", wid="w1"):
    return Worker(queue, sf, WorkerSettings(id=wid, poll_s=0.01, kinds=kinds), adapter_factory=models or Models(),
                  root_lock=RootLock(sf), heartbeat_thread=False, liveness=SettingsHeartbeatStore(sf).beat)


def test_default_factories_are_the_durable_queue(sf):
    assert isinstance(build_queue(sf), SqlJobQueue)
    assert WorkerSettings().queue_factory == "app.job_queue:default_queue"


def test_request_runs_end_to_end_through_the_durable_queue(db, sf, caps):
    q = build_queue(sf)
    rid = submit(db)
    make_launcher(q)(rid)  # what the API will do instead of runner.launch
    report = worker(sf, q).run_once()
    assert report.action == "completed" and report.outcome == "finished"
    assert q.stats().get("succeeded") == 1 and q.stats().get("queued", 0) == 0


def test_defaults_are_seeded_disabled_and_never_overwritten(sf):
    src = build_schedule_source(sf)
    assert {s.key for s in src.list_schedules()} == {s.key for s in DEFAULT_SCHEDULES}
    assert all(not s.enabled for s in src.list_schedules())
    store = ScheduleStore(sf)
    store.enable("brain-sync-nightly")
    assert StoreScheduleSource(store).seed_defaults() == []  # already there: left alone
    assert store.get("brain-sync-nightly").enabled


def test_scheduler_enqueues_one_job_and_worker_runs_brain_sync(db, sf, caps, monkeypatch):
    calls = []
    from app import brain
    monkeypatch.setattr(brain, "sync_vault",
                        lambda db, actor, allow_empty=False: calls.append(actor) or {"added": ["a.md"], "updated": [],
                                                                                      "removed": [], "unchanged": 3,
                                                                                      "errors": []})
    q, src = build_queue(sf), build_schedule_source(sf)
    ScheduleStore(sf).upsert(next(s for s in DEFAULT_SCHEDULES if s.key == "brain-sync-nightly"))
    src.list_schedules()
    ScheduleStore(sf).enable("brain-sync-nightly")
    paused = lambda: False  # noqa: E731
    t0 = datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc)  # 03:00 Europe/Rome, before the 03:15 run
    events = []
    a = Scheduler(q, src, SettingsCursorStore(sf), paused, lambda *e: events.append(e))
    b = Scheduler(q, build_schedule_source(sf), SettingsCursorStore(sf), paused, lambda *e: None)
    a.tick(t0); b.tick(t0)  # first tick only sets the cursor
    later = t0 + timedelta(minutes=30)  # 03:30 Rome: the 03:15 occurrence is due
    a.tick(later); b.tick(later)
    assert q.stats().get("queued") == 1  # two schedulers, one occurrence, one job

    assert worker(sf, q).run_once() is None  # a request.run-only worker leaves brain.sync alone
    assert q.stats().get("queued") == 1
    report = worker(sf, q, kinds="request.run,brain.sync").run_once()
    assert report.action == "completed" and calls == ["worker:w1"]
    assert q.stats().get("succeeded") == 1


def test_pause_blocks_worker_and_health_sees_live_worker(db, sf, caps):
    q = build_queue(sf)
    rid = submit(db)
    make_launcher(q)(rid)
    control.set_pause(db, True, "test", "founder"); db.commit()
    w = worker(sf, q)
    assert w.run_once() is None
    w._beat_liveness()
    beats = SettingsHeartbeatStore(sf).last_seen()
    assert "w1" in beats
    report = evaluate(q.stats(), beats, datetime.now(timezone.utc), paused=True)
    assert not [a for a in report.alerts if a["code"] == "worker.none"]

"""Fixes found while planning the 24-hour reliability test (docs/RELIABILITY_TEST_24H.md, F1 and F2)."""
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import sessionmaker

from app import budget

from app.adapters import mock as mock_module
from app.adapters.mock import MockAdapter
from app.job_scheduler.health import Thresholds, evaluate
from app.job_scheduler.store import SettingsHeartbeatStore
from app.worker_runtime import Worker, WorkerSettings
from fakes_jobqueue import FakeJobQueue
from worker_helpers import Models, enqueue, make_worker, submit, wait_for

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


# ---- F1: a killed worker must not leave a permanent worker.stale alert ----------------------------

def test_replaced_worker_is_listed_as_gone_not_alerted():
    beats = {"host-111": NOW - timedelta(hours=2), "host-222": NOW - timedelta(seconds=5)}
    r = evaluate({"queued": 0}, beats, NOW, paused=False)
    assert r.ok and r.alerts == [] and r.gone == ["host-111"]
    assert r.as_dict()["gone"] == ["host-111"]


def test_recently_dead_worker_still_alerts_even_with_a_live_one():
    beats = {"old": NOW - timedelta(minutes=10), "new": NOW - timedelta(seconds=5)}
    r = evaluate({"queued": 0}, beats, NOW, paused=False)
    assert [(a["code"], a["worker"]) for a in r.alerts] == [("worker.stale", "old")] and r.gone == []


def test_dead_worker_with_no_replacement_keeps_alerting():
    r = evaluate({"queued": 0}, {"only": NOW - timedelta(days=2)}, NOW, paused=False)
    assert [a["code"] for a in r.alerts] == ["worker.stale"] and r.gone == []


def test_gone_threshold_is_configurable():
    beats = {"old": NOW - timedelta(minutes=10), "new": NOW}
    r = evaluate({"queued": 0}, beats, NOW, paused=False, thresholds=Thresholds(worker_gone_s=300))
    assert r.ok and r.gone == ["old"]


def test_heartbeat_store_forget(engine):
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    hb = SettingsHeartbeatStore(sf)
    hb.beat("w1", NOW)
    hb.beat("w2", NOW)
    hb.forget("w1")
    hb.forget("never-seen")  # no error
    assert set(hb.last_seen()) == {"w2"}


class RecordingHeartbeats:
    def __init__(self):
        self.beats, self.forgotten = [], []

    def beat(self, worker_id, at=None):
        self.beats.append(worker_id)

    def forget(self, worker_id):
        self.forgotten.append(worker_id)


def test_clean_stop_removes_the_worker_heartbeat(engine):
    hb = RecordingHeartbeats()
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    w = Worker(FakeJobQueue(), sf, WorkerSettings(id="w-clean", poll_s=0.01), heartbeat_thread=False,
               heartbeats=hb)
    stop = threading.Event()
    t = threading.Thread(target=w.run_forever, args=(stop,))
    t.start()
    stop.wait(0.2)
    stop.set()
    t.join(timeout=5)
    assert hb.beats and hb.forgotten == ["w-clean"]


# ---- F4: a long step must keep the worker's liveness heartbeat fresh ------------------------------

def test_long_step_keeps_the_liveness_heartbeat_fresh(db, engine):
    budget.set_caps(db, {"monthly_usd": 40, "daily_usd": 5, "per_request_usd": 1.5}, "founder")
    db.commit()
    q = FakeJobQueue()
    hb = RecordingHeartbeats()

    def slow_step():
        # a long model call: the lease thread must also report the worker alive. The fake clock moves
        # 50 s (inside the 300 s lease) only after each renewal, so a slow machine cannot expire the lease.
        for n in range(1, 4):
            q.advance(50)
            if not wait_for(lambda: len(hb.beats), n):
                return

    job = enqueue(q, submit(db))
    w = make_worker(engine, q, Models(hooks={"research": slow_step}), heartbeat_thread=True,
                    lease_seconds=300, heartbeat_s=0.005)
    w.heartbeats = hb
    report = w.run_once()  # run_once alone never calls beat_alive: only the lease thread can
    assert report.action == "completed" and len(hb.beats) >= 3
    assert q.get(job.id).state.value == "succeeded"


# ---- F2: slow mock steps, so a kill lands inside a running step ----------------------------------

def _task(text):
    return {"id": 1, "title": "Implement", "request": text, "attempts": 0}


def test_mock_slow_directive_sleeps(monkeypatch):
    slept = []
    monkeypatch.setattr(mock_module.time, "sleep", lambda s: slept.append(s))
    agent = {"key": "developer", "name": "Developer"}
    MockAdapter().execute(agent, _task("Build it [mock:slow:45]"), [])
    MockAdapter().execute(agent, _task("Build it [mock:slow:9999]"), [])
    MockAdapter().execute(agent, _task("Build it"), [])
    assert slept == [45, mock_module.MAX_SLOW_S]

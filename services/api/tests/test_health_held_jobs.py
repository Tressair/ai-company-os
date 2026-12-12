"""A hung step must still raise an alert.

Since the long-step fix (#25), a worker's lease thread renews the lease *and* reports the worker alive
while a step runs, so a long Claude Code step no longer looks like a dead worker. The flip side: a step
that never ends keeps its job leased and its worker "alive" forever. `job.held_too_long` closes that gap:
it fires when one worker has held a job longer than `job_max_leased_s` since claiming it (heartbeats do
not reset the clock).
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import sessionmaker

import app.job_queue  # noqa: F401 - registers the jobs table before the engine fixture
from app import budget
from app.job_contract import JobSpec, JobState
from app.job_queue import SqlJobQueue
from app.job_queue.fake import InMemoryJobQueue
from app.job_scheduler.health import Thresholds, evaluate
from app.worker_runtime import Worker, WorkerSettings
from app.worker_runtime.root_lock import RootLock

from worker_helpers import Models, enqueue, submit, wait_for

T0 = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
LIMIT = Thresholds().job_max_leased_s


class Clock:
    def __init__(self, start: datetime = T0):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def sessions(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


def codes(report) -> list[str]:
    return [a["code"] for a in report.alerts]


# ---- the health rule --------------------------------------------------------------------------------

def test_job_held_longer_than_the_limit_alerts():
    fresh = {"w1": T0}
    assert codes(evaluate({"leased": 1, "oldest_leased_s": LIMIT}, fresh, T0, False)) == []
    report = evaluate({"leased": 1, "oldest_leased_s": LIMIT + 1}, fresh, T0, False)
    assert codes(report) == ["job.held_too_long"] and not report.ok
    assert report.alerts[0] == {"code": "job.held_too_long", "oldest_leased_s": LIMIT + 1, "limit_s": LIMIT}


def test_held_job_alerts_even_while_paused():
    # a paused worker still finishes its current step; a step that never ends is still a problem
    report = evaluate({"leased": 1, "oldest_leased_s": LIMIT + 60}, {"w1": T0}, T0, paused=True)
    assert codes(report) == ["job.held_too_long"]


def test_held_job_limit_is_configurable_and_the_default_is_45_minutes():
    assert LIMIT == 2700
    th = Thresholds(job_max_leased_s=600)
    assert codes(evaluate({"oldest_leased_s": 601}, {"w1": T0}, T0, False, thresholds=th)) == ["job.held_too_long"]
    assert codes(evaluate({}, {"w1": T0}, T0, False)) == []  # older queues without the number: no alert


# ---- the queue reports how long the current lease has been held -------------------------------------

def test_sql_queue_reports_the_longest_held_lease(engine):
    clock = Clock()
    q = SqlJobQueue(sessions(engine), now=clock)
    assert q.stats()["oldest_leased_s"] == 0
    q.enqueue(JobSpec(kind="report.daily", idempotency_key="held-1"))
    lease = q.claim("w1", lease_seconds=300)
    clock.advance(200)
    lease = q.heartbeat(lease, 300)  # renewing the lease does not reset the held time
    clock.advance(100)
    assert q.stats()["oldest_leased_s"] == 300
    q.complete(lease, {})
    assert q.stats()["oldest_leased_s"] == 0


def test_sql_queue_held_time_restarts_after_recovery(engine):
    clock = Clock()
    q = SqlJobQueue(sessions(engine), now=clock)
    q.enqueue(JobSpec(kind="report.daily", idempotency_key="held-2"))
    q.claim("w1", lease_seconds=60)
    clock.advance(61)
    assert q.recover_expired() == 1 and q.stats()["oldest_leased_s"] == 0  # back in the queue
    q.claim("w2", lease_seconds=60)
    clock.advance(10)
    assert q.stats()["oldest_leased_s"] == 10  # measured from the new claim, not the first one


def test_in_memory_queue_reports_the_longest_held_lease():
    clock = Clock()
    q = InMemoryJobQueue(now=clock)
    q.enqueue(JobSpec(kind="report.daily", idempotency_key="held-3"))
    lease = q.claim("w1", lease_seconds=300)
    clock.advance(120)
    q.heartbeat(lease, 300)
    assert q.stats()["oldest_leased_s"] == 120
    q.complete(lease, {})
    assert q.stats()["oldest_leased_s"] == 0


# ---- end to end: a hung step keeps its lease and its worker alive, and is still caught ---------------

class CountingQueue(SqlJobQueue):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.renewals = 0

    def heartbeat(self, lease, lease_seconds=300):
        out = super().heartbeat(lease, lease_seconds)
        self.renewals += 1
        return out


class ClockHeartbeats:
    """Liveness heartbeats stamped with the test clock, so the health check sees them as the queue does."""

    def __init__(self, clock: Clock):
        self.clock, self.last = clock, {}

    def beat(self, worker_id, at=None):
        self.last[worker_id] = self.clock()

    def forget(self, worker_id):
        self.last.pop(worker_id, None)


def test_hung_step_raises_job_held_too_long_while_lease_and_worker_stay_fresh(db, engine):
    budget.set_caps(db, {"monthly_usd": 40, "daily_usd": 5, "per_request_usd": 1.5}, "founder")
    db.commit()
    clock = Clock(datetime.now(timezone.utc))
    q = CountingQueue(sessions(engine), now=clock)
    hb = ClockHeartbeats(clock)
    entered, release = threading.Event(), threading.Event()

    def hangs():  # the research step's model call never returns until the test lets it
        entered.set()
        release.wait(60)

    rid = submit(db)
    job = enqueue(q, rid)
    w = Worker(q, sessions(engine), WorkerSettings(id="w1", poll_s=0.01, lease_seconds=300, heartbeat_s=0.005),
               adapter_factory=Models(hooks={"research": hangs}), root_lock=RootLock(sessions(engine), clock=clock),
               heartbeat_thread=True, heartbeats=hb)
    out: dict = {}
    runner = threading.Thread(target=lambda: out.setdefault("report", w.run_once()), daemon=True)
    runner.start()
    try:
        assert entered.wait(20), "the step never started"
        before_limit = after_limit = None
        for n in range(1, LIMIT // 50 + 2):  # 50 s at a time (inside the 300 s lease), past the limit
            renewed = q.renewals
            clock.advance(50)
            # Wait for one full beat *after* the clock moved: the lease renewed again and the worker's
            # liveness stamped with the new time. The thread beats every 5 ms, so a plain renewal count
            # runs far ahead of the loop; on a busy PC a beat can fail ("database is locked") and the
            # check then saw a liveness stamp from several advances ago (2026-12-12: worker.stale 500 s).
            assert wait_for(lambda: q.renewals, renewed + 1), "the lease thread stopped renewing"
            assert wait_for(lambda: int(hb.last.get("w1") == clock()), 1), "the worker stopped reporting alive"
            report = evaluate(q.stats(), hb.last, clock(), paused=False)
            if n * 50 == LIMIT - 100:  # 43 min 20 s in
                before_limit = report
            after_limit = report
        # just before the limit: the hung step looks perfectly healthy (lease renewed, worker beating)
        assert before_limit is not None and before_limit.ok, before_limit.alerts
        # past the limit: still no worker.stale (the lease thread keeps the worker "alive")...
        assert "worker.stale" not in codes(after_limit)
        assert after_limit.workers["w1"] <= 60
        assert q.stats()["leased"] == 1
        # ...but the held job is reported
        assert codes(after_limit) == ["job.held_too_long"]
        assert after_limit.alerts[0]["oldest_leased_s"] > LIMIT
    finally:
        release.set()
        runner.join(30)
    assert out["report"].action == "completed"
    assert q.get(job.id).state == JobState.SUCCEEDED
    assert q.stats()["oldest_leased_s"] == 0

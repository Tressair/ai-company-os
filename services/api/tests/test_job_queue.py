"""Milestone 5, lane 1: the job queue. Every behaviour test runs against the real SqlJobQueue (on SQLite by
default, on PostgreSQL with TEST_DATABASE_URL) AND the in-memory fake, so other lanes can trust the fake."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from app.db import make_engine
from app.job_contract import JobSpec, JobState, Schedule, StaleLease, occurrence_key
from app.job_queue import ScheduleStore, SqlJobQueue, backoff_seconds
from app.job_queue.fake import FakeClock, InMemoryJobQueue, InMemoryScheduleStore

T0 = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)


@pytest.fixture()
def clock():
    return FakeClock(T0)


@pytest.fixture(params=["sql", "memory"])
def queue(request, engine, clock):
    if request.param == "sql":
        return SqlJobQueue(sessionmaker(bind=engine, expire_on_commit=False), now=clock)
    return InMemoryJobQueue(now=clock)


@pytest.fixture(params=["sql", "memory"])
def store(request, engine, clock):
    if request.param == "sql":
        return ScheduleStore(sessionmaker(bind=engine, expire_on_commit=False), now=clock)
    return InMemoryScheduleStore()


def spec(key="k1", kind="request.run", **kw):
    return JobSpec(kind=kind, idempotency_key=key, payload=kw.pop("payload", {"root_id": 1}), **kw)


# ---- enqueue -------------------------------------------------------------------------------------------
def test_enqueue_defaults(queue):
    job = queue.enqueue(spec())
    assert job.state == JobState.QUEUED
    assert job.due_at == T0 and job.attempts == 0 and job.max_attempts == 3
    assert job.payload == {"root_id": 1} and job.last_error is None
    assert queue.get(job.id) == job
    assert queue.get(999_999) is None


def test_duplicate_idempotency_key_gives_one_job(queue):
    a = queue.enqueue(spec("same", payload={"root_id": 1}))
    b = queue.enqueue(spec("same", payload={"root_id": 2}, max_attempts=9))
    assert a.id == b.id and b.payload == {"root_id": 1} and b.max_attempts == 3  # first one wins
    assert queue.stats()["queued"] == 1


def test_duplicate_key_returns_finished_job_unchanged(queue):
    job = queue.enqueue(spec("once"))
    queue.complete(queue.claim("w"))
    again = queue.enqueue(spec("once"))
    assert again.id == job.id and again.state == JobState.SUCCEEDED
    assert queue.claim("w") is None  # a finished job is never run again


def test_scheduled_occurrence_key_dedupes(queue):
    due = T0 + timedelta(hours=1)
    key = occurrence_key("brain-sync-nightly", due)
    ids = {queue.enqueue(JobSpec(kind="brain.sync", idempotency_key=key, due_at=due)).id for _ in range(3)}
    assert len(ids) == 1


def test_enqueue_validation(queue):
    with pytest.raises(ValueError):
        queue.enqueue(JobSpec(kind="", idempotency_key="x"))
    with pytest.raises(ValueError):
        queue.enqueue(JobSpec(kind="a", idempotency_key=""))
    with pytest.raises(ValueError):
        queue.enqueue(JobSpec(kind="a", idempotency_key="x", max_attempts=0))


def test_naive_due_at_is_utc(queue):
    job = queue.enqueue(spec(due_at=datetime(2026, 12, 5, 10, 0)))
    assert job.due_at == datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


# ---- claim ---------------------------------------------------------------------------------------------
def test_future_jobs_wait_until_due(queue, clock):
    job = queue.enqueue(spec(due_at=T0 + timedelta(minutes=10)))
    assert queue.claim("w") is None
    clock.advance(599)
    assert queue.claim("w") is None
    clock.advance(1)
    lease = queue.claim("w")
    assert lease is not None and lease.job.id == job.id


def test_claim_oldest_due_first_and_counts_attempt(queue, clock):
    late = queue.enqueue(spec("late", due_at=T0 - timedelta(seconds=10)))
    early = queue.enqueue(spec("early", due_at=T0 - timedelta(seconds=60)))
    lease = queue.claim("worker-a", lease_seconds=30)
    assert lease.job.id == early.id and lease.job.state == JobState.LEASED and lease.job.attempts == 1
    assert lease.expires_at == T0 + timedelta(seconds=30) and len(lease.token) >= 16
    assert queue.claim("worker-b").job.id == late.id
    assert queue.claim("worker-c") is None


def test_claim_filters_by_kind(queue):
    queue.enqueue(spec("a", kind="brain.sync"))
    b = queue.enqueue(spec("b", kind="report.daily"))
    assert queue.claim("w", kinds=["report.daily"]).job.id == b.id
    assert queue.claim("w", kinds=["report.daily"]) is None
    assert queue.claim("w", kinds=[]) is None
    assert queue.claim("w", kinds=["brain.sync", "x"]).job.kind == "brain.sync"


def test_claim_rejects_bad_lease_length(queue):
    queue.enqueue(spec())
    with pytest.raises(ValueError):
        queue.claim("w", lease_seconds=0)


# ---- heartbeat / complete ------------------------------------------------------------------------------
def test_heartbeat_extends_lease(queue, clock):
    queue.enqueue(spec())
    lease = queue.claim("w", lease_seconds=30)
    clock.advance(25)
    lease2 = queue.heartbeat(lease, lease_seconds=30)
    assert lease2.token == lease.token and lease2.expires_at == T0 + timedelta(seconds=55)
    clock.advance(25)  # past the first expiry, inside the new one
    assert queue.recover_expired() == 0
    assert queue.complete(lease2).state == JobState.SUCCEEDED


def test_expired_lease_is_stale_even_before_recovery(queue, clock):
    queue.enqueue(spec())
    lease = queue.claim("w", lease_seconds=30)
    clock.advance(30)
    with pytest.raises(StaleLease):
        queue.heartbeat(lease)
    with pytest.raises(StaleLease):
        queue.complete(lease, {"x": 1})
    with pytest.raises(StaleLease):
        queue.fail(lease, "boom")
    assert queue.get(lease.job.id).state == JobState.LEASED  # untouched until recover_expired runs


def test_complete_stores_result_once(queue):
    queue.enqueue(spec())
    lease = queue.claim("w")
    job = queue.complete(lease, {"pr": 7})
    assert job.state == JobState.SUCCEEDED and job.last_error is None
    assert queue.get_result(job.id) == {"pr": 7}
    with pytest.raises(StaleLease):
        queue.complete(lease, {"pr": 8})
    assert queue.get_result(job.id) == {"pr": 7}


def test_stale_lease_cannot_complete_reclaimed_job(queue, clock):
    queue.enqueue(spec())
    old = queue.claim("worker-a", lease_seconds=30)
    clock.advance(31)  # worker A hangs
    assert queue.recover_expired() == 1
    new = queue.claim("worker-b", lease_seconds=30)
    assert new.job.id == old.job.id and new.token != old.token and new.job.attempts == 2
    for call in (lambda: queue.complete(old, {"by": "a"}), lambda: queue.heartbeat(old),
                 lambda: queue.fail(old, "a gave up", retryable=False)):
        with pytest.raises(StaleLease):
            call()
    assert queue.get(new.job.id).state == JobState.LEASED
    assert queue.complete(new, {"by": "b"}).state == JobState.SUCCEEDED
    assert queue.get_result(new.job.id) == {"by": "b"}


def test_fake_token_is_stale(queue):
    from dataclasses import replace
    queue.enqueue(spec())
    lease = queue.claim("w")
    with pytest.raises(StaleLease):
        queue.complete(replace(lease, token="not-the-token"))


# ---- fail / retry --------------------------------------------------------------------------------------
def test_retry_with_backoff_then_failed(queue, clock):
    job = queue.enqueue(spec(max_attempts=3))
    lease = queue.claim("w")
    j = queue.fail(lease, "timeout", retry_in_seconds=60)
    assert j.state == JobState.QUEUED and j.attempts == 1 and j.last_error == "timeout"
    assert j.due_at == T0 + timedelta(seconds=60)
    assert queue.claim("w") is None  # waits for the backoff
    clock.advance(60)
    j = queue.fail(queue.claim("w"), "timeout again", retry_in_seconds=60)
    assert j.attempts == 2 and j.due_at == clock() + timedelta(seconds=120)  # doubled
    clock.advance(120)
    j = queue.fail(queue.claim("w"), "third", retry_in_seconds=60)
    assert j.state == JobState.FAILED and j.attempts == 3 and j.last_error == "third"
    clock.advance(10_000)
    assert queue.claim("w") is None
    assert queue.get(job.id).state == JobState.FAILED


def test_non_retryable_fails_at_once(queue):
    queue.enqueue(spec(max_attempts=5))
    j = queue.fail(queue.claim("w"), "provider account error", retryable=False)
    assert j.state == JobState.FAILED and j.attempts == 1


def test_long_errors_are_cut(queue):
    queue.enqueue(spec())
    j = queue.fail(queue.claim("w"), "x" * 10_000, retryable=False)
    assert len(j.last_error) == 2000


def test_backoff_is_capped():
    assert backoff_seconds(60, 1) == 60 and backoff_seconds(60, 2) == 120 and backoff_seconds(60, 3) == 240
    assert backoff_seconds(60, 30) == 6 * 3600
    assert backoff_seconds(0, 3) == 0


# ---- recover_expired -----------------------------------------------------------------------------------
def test_recover_expired_requeues_or_fails(queue, clock):
    a = queue.enqueue(spec("a", max_attempts=2))
    b = queue.enqueue(spec("b", max_attempts=1))
    queue.claim("w1", lease_seconds=10)
    queue.claim("w2", lease_seconds=10)
    clock.advance(5)
    assert queue.recover_expired() == 0
    clock.advance(5)
    assert queue.recover_expired() == 2
    ja, jb = queue.get(a.id), queue.get(b.id)
    assert ja.state == JobState.QUEUED and ja.due_at == clock() and "w1" in ja.last_error
    assert jb.state == JobState.FAILED and "no attempts left" in jb.last_error
    assert queue.recover_expired() == 0


# ---- cancel --------------------------------------------------------------------------------------------
def test_cancel(queue):
    queue.enqueue(spec("leased"))
    q = queue.enqueue(spec("queued", due_at=T0 + timedelta(seconds=1)))
    done = queue.enqueue(spec("done", due_at=T0 - timedelta(hours=1)))
    queue.complete(queue.claim("w"))  # the oldest due: "done"
    lease = queue.claim("w")  # "leased" ("queued" is not due yet)
    assert lease.job.idempotency_key == "leased"
    c = queue.cancel(q.id, "founder paused")
    assert c.state == JobState.CANCELLED and c.last_error == "cancelled: founder paused"
    assert queue.cancel(lease.job.id, "pause").state == JobState.CANCELLED
    with pytest.raises(StaleLease):  # the worker notices on its next call
        queue.heartbeat(lease)
    assert queue.cancel(done.id, "too late").state == JobState.SUCCEEDED
    with pytest.raises(KeyError):
        queue.cancel(999_999, "nope")
    assert queue.claim("w") is None


# ---- stats ---------------------------------------------------------------------------------------------
def test_stats(queue, clock):
    assert queue.stats() == {"queued": 0, "leased": 0, "succeeded": 0, "failed": 0, "cancelled": 0,
                             "oldest_queued_s": 0, "oldest_leased_s": 0}
    queue.enqueue(spec("old", due_at=T0 - timedelta(seconds=90)))
    queue.enqueue(spec("now"))
    queue.enqueue(spec("future", due_at=T0 + timedelta(hours=1)))  # not waiting yet: not counted in age
    queue.enqueue(spec("x", due_at=T0 - timedelta(seconds=500)))
    queue.complete(queue.claim("w"))  # "x"
    s = queue.stats()
    assert s["queued"] == 3 and s["succeeded"] == 1 and s["oldest_queued_s"] == 90
    clock.advance(10)
    assert queue.stats()["oldest_queued_s"] == 100


# ---- persistence across restarts (real database only) ---------------------------------------------------
def test_retry_count_persists_across_restart(engine, clock):
    url = engine.url.render_as_string(hide_password=False)
    q1 = SqlJobQueue(sessionmaker(bind=engine), now=clock)
    job = q1.enqueue(spec(max_attempts=3))
    q1.fail(q1.claim("w"), "first", retry_in_seconds=0)
    q1.claim("w")  # attempt 2: the process then dies without reporting

    engine2 = make_engine(url)  # a brand-new process: new engine, new sessions, nothing in memory
    try:
        clock.advance(400)
        q2 = SqlJobQueue(sessionmaker(bind=engine2), now=clock)
        assert q2.get(job.id).attempts == 2
        assert q2.recover_expired() == 1
        lease = q2.claim("w")
        assert lease.job.attempts == 3
        assert q2.fail(lease, "third", retry_in_seconds=0).state == JobState.FAILED
    finally:
        engine2.dispose()


# ---- schedules -----------------------------------------------------------------------------------------
def nightly(**kw):
    base = dict(key="brain-sync-nightly", kind="brain.sync", cron="0 3 * * *")
    return Schedule(**(base | kw))


def test_schedule_starts_disabled_and_enable(store):
    s = store.upsert(nightly())
    assert s.enabled is False and s.tz == "Europe/Rome" and s.missed_run_policy == "run_once"
    assert store.list(enabled_only=True) == []
    assert store.enable("brain-sync-nightly").enabled is True
    assert [x.key for x in store.list(enabled_only=True)] == ["brain-sync-nightly"]
    assert store.enable("brain-sync-nightly", enabled=False).enabled is False
    with pytest.raises(KeyError):
        store.enable("unknown")


def test_upsert_keeps_founder_enabled_flag(store):
    store.upsert(nightly())
    store.enable("brain-sync-nightly")
    s = store.upsert(nightly(cron="30 2 * * *", payload={"full": True}, enabled=False))
    assert s.enabled is True and s.cron == "30 2 * * *" and s.payload == {"full": True}
    assert store.get("brain-sync-nightly") == s
    assert store.get("missing") is None
    store.upsert(nightly(key="a-report", kind="report.daily"))
    assert [x.key for x in store.list()] == ["a-report", "brain-sync-nightly"]


def test_schedule_validation(store):
    for bad in (nightly(cron="0 3 * *"), nightly(missed_run_policy="always"), nightly(tz="Mars/Base"),
                nightly(key="")):
        with pytest.raises(ValueError):
            store.upsert(bad)


def test_mark_run_never_moves_backwards(store):
    store.upsert(nightly())
    assert store.last_run_at("brain-sync-nightly") is None
    store.mark_run("brain-sync-nightly", T0)
    store.mark_run("brain-sync-nightly", T0 - timedelta(days=1))
    assert store.last_run_at("brain-sync-nightly") == T0
    store.mark_run("brain-sync-nightly", T0 + timedelta(days=1))
    assert store.last_run_at("brain-sync-nightly") == T0 + timedelta(days=1)
    with pytest.raises(KeyError):
        store.mark_run("unknown", T0)

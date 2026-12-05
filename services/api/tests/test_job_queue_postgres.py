"""Milestone 5, lane 1: concurrency tests that need real row locks (FOR UPDATE SKIP LOCKED).
PostgreSQL only: run with TEST_DATABASE_URL=postgresql+psycopg://.../<name containing 'test'>.
On SQLite they are skipped (SQLite has no row locks; the unit tests cover the same rules one at a time)."""
import os
import threading
import time
from collections import Counter

import pytest
from sqlalchemy.orm import sessionmaker

from app.job_contract import JobSpec, JobState, StaleLease
from app.job_queue import JobRow, SqlJobQueue

pytestmark = pytest.mark.skipif(
    not (os.environ.get("TEST_DATABASE_URL") or "").startswith("postgresql"),
    reason="needs PostgreSQL (set TEST_DATABASE_URL)",
)


@pytest.fixture()
def queue(engine):
    return SqlJobQueue(sessionmaker(bind=engine, expire_on_commit=False))


def run_threads(n, target):
    errors: list[BaseException] = []

    def wrap(i):
        try:
            target(i)
        except BaseException as e:  # surface thread failures in the test
            errors.append(e)

    threads = [threading.Thread(target=wrap, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors


def test_two_workers_racing_for_one_job_one_wins(queue):
    for round_ in range(20):
        queue.enqueue(JobSpec(kind="request.run", idempotency_key=f"race-{round_}"))
        barrier = threading.Barrier(8)
        leases = []

        def worker(i):
            barrier.wait()
            lease = queue.claim(f"w{i}")
            if lease:
                leases.append(lease)

        run_threads(8, worker)
        assert len(leases) == 1, f"round {round_}: {len(leases)} workers got the same job"
        queue.complete(leases[0])


def test_many_workers_each_job_claimed_exactly_once(queue):
    n_jobs, n_workers = 60, 8
    for i in range(n_jobs):
        queue.enqueue(JobSpec(kind="request.run", idempotency_key=f"job-{i}"))
    claimed = Counter()
    lock = threading.Lock()
    barrier = threading.Barrier(n_workers)

    def worker(i):
        barrier.wait()
        while (lease := queue.claim(f"w{i}", lease_seconds=60)) is not None:
            with lock:
                claimed[lease.job.id] += 1
            queue.heartbeat(lease, lease_seconds=60)
            queue.complete(lease, {"by": i})

    run_threads(n_workers, worker)
    assert len(claimed) == n_jobs and set(claimed.values()) == {1}
    assert queue.stats()["succeeded"] == n_jobs


def test_skip_locked_does_not_wait_for_a_locked_row(engine, queue):
    first = queue.enqueue(JobSpec(kind="k", idempotency_key="first"))
    second = queue.enqueue(JobSpec(kind="k", idempotency_key="second"))
    Session = sessionmaker(bind=engine)
    with Session() as other, other.begin():
        other.get(JobRow, first.id, with_for_update=True)  # another transaction holds the oldest job
        started = time.monotonic()
        lease = queue.claim("w")
        assert time.monotonic() - started < 2
        assert lease.job.id == second.id


def test_concurrent_enqueue_same_key_one_job(queue):
    ids = []
    barrier = threading.Barrier(10)

    def producer(i):
        barrier.wait()
        ids.append(queue.enqueue(JobSpec(kind="brain.sync", idempotency_key="schedule:x:2026-12-05T03:00Z",
                                         payload={"by": i})).id)

    run_threads(10, producer)
    assert len(set(ids)) == 1 and queue.stats()["queued"] == 1


def test_crashing_workers_never_double_complete(queue):
    """Short real leases, workers that sometimes vanish mid-job, and a recoverer running alongside:
    every job still succeeds exactly once and a vanished worker's late write is refused."""
    n_jobs = 24
    for i in range(n_jobs):
        queue.enqueue(JobSpec(kind="request.run", idempotency_key=f"crash-{i}", max_attempts=5))
    completions = Counter()
    stale_refusals = Counter()
    lock = threading.Lock()
    stop = threading.Event()

    def recoverer():
        while not stop.is_set():
            queue.recover_expired()
            time.sleep(0.1)

    def worker(i):
        idle_rounds = 0
        while idle_rounds < 30:
            lease = queue.claim(f"w{i}", lease_seconds=1)
            if lease is None:
                idle_rounds += 1
                time.sleep(0.1)
                continue
            idle_rounds = 0
            if lease.job.attempts == 1 and lease.job.id % 3 == 0:
                time.sleep(1.3)  # this worker "hangs" past its lease; another one takes the job over
                try:
                    queue.complete(lease, {"by": i, "late": True})
                    with lock:
                        completions[lease.job.id] += 1
                except StaleLease:
                    with lock:
                        stale_refusals[lease.job.id] += 1
                continue
            queue.complete(lease, {"by": i})
            with lock:
                completions[lease.job.id] += 1

    rec = threading.Thread(target=recoverer)
    rec.start()
    try:
        run_threads(6, worker)
    finally:
        stop.set()
        rec.join(10)
    assert len(completions) == n_jobs and set(completions.values()) == {1}
    assert stale_refusals  # the hung workers really were refused
    for job_id in stale_refusals:
        assert queue.get_result(job_id).get("late") is None
        assert queue.get(job_id).state == JobState.SUCCEEDED

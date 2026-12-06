"""In-memory stand-in for the JobQueue Protocol (app/job_contract.py), used by the worker tests.

Behaves like the real queue is specified to: claim takes the oldest due QUEUED job and counts an
attempt; every later call must present the current lease token before it expires (else StaleLease);
fail() requeues while attempts remain; recover_expired() returns dead workers' jobs to the queue.
The clock is a plain attribute, so tests can move time forward without sleeping. Thread-safe.
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

from app.job_contract import Job, JobSpec, JobState, Lease, StaleLease


class FakeJobQueue:
    def __init__(self, now: datetime | None = None):
        self.now = now or datetime.now(timezone.utc)
        self._jobs: dict[int, Job] = {}
        self._leases: dict[int, Lease] = {}
        self._keys: dict[str, int] = {}
        self.results: dict[int, dict | None] = {}
        self.calls: list[tuple[str, int | None]] = []
        self._lock = threading.RLock()

    # ---------- test helpers ----------
    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += timedelta(seconds=seconds)

    def clock(self) -> datetime:
        with self._lock:
            return self.now

    def jobs(self) -> list[Job]:
        with self._lock:
            return list(self._jobs.values())

    # ---------- Protocol ----------
    def enqueue(self, spec: JobSpec) -> Job:
        with self._lock:
            if spec.idempotency_key in self._keys:
                return self._jobs[self._keys[spec.idempotency_key]]
            job = Job(id=len(self._jobs) + 1, kind=spec.kind, idempotency_key=spec.idempotency_key,
                      payload=dict(spec.payload), state=JobState.QUEUED, due_at=spec.due_at or self.now,
                      attempts=0, max_attempts=spec.max_attempts)
            self._jobs[job.id] = job
            self._keys[spec.idempotency_key] = job.id
            self.calls.append(("enqueue", job.id))
            return job

    def claim(self, worker_id: str, kinds: list[str] | None = None, lease_seconds: int = 300) -> Lease | None:
        with self._lock:
            self.calls.append(("claim", None))
            due = [j for j in self._jobs.values() if j.state == JobState.QUEUED and j.due_at <= self.now
                   and (kinds is None or j.kind in kinds)]
            if not due:
                return None
            job = min(due, key=lambda j: (j.due_at, j.id))
            job = replace(job, state=JobState.LEASED, attempts=job.attempts + 1)
            self._jobs[job.id] = job
            lease = Lease(job=job, token=uuid.uuid4().hex, expires_at=self.now + timedelta(seconds=lease_seconds))
            self._leases[job.id] = lease
            return lease

    def _check(self, lease: Lease) -> Job:
        current = self._leases.get(lease.job.id)
        job = self._jobs[lease.job.id]
        if current is None or current.token != lease.token or job.state != JobState.LEASED \
                or current.expires_at <= self.now:
            raise StaleLease(f"job {lease.job.id}: lease is no longer valid")
        return job

    def heartbeat(self, lease: Lease, lease_seconds: int = 300) -> Lease:
        with self._lock:
            self.calls.append(("heartbeat", lease.job.id))
            job = self._check(lease)
            new = Lease(job=job, token=lease.token, expires_at=self.now + timedelta(seconds=lease_seconds))
            self._leases[job.id] = new
            return new

    def complete(self, lease: Lease, result: dict[str, Any] | None = None) -> Job:
        with self._lock:
            self.calls.append(("complete", lease.job.id))
            job = replace(self._check(lease), state=JobState.SUCCEEDED)
            self._jobs[job.id] = job
            self._leases.pop(job.id, None)
            self.results[job.id] = result
            return job

    def fail(self, lease: Lease, error: str, retryable: bool = True, retry_in_seconds: int = 60) -> Job:
        with self._lock:
            self.calls.append(("fail", lease.job.id))
            job = self._check(lease)
            if retryable and job.attempts < job.max_attempts:
                job = replace(job, state=JobState.QUEUED, last_error=error,
                              due_at=self.now + timedelta(seconds=retry_in_seconds))
            else:
                job = replace(job, state=JobState.FAILED, last_error=error)
            self._jobs[job.id] = job
            self._leases.pop(job.id, None)
            return job

    def cancel(self, job_id: int, reason: str) -> Job:
        with self._lock:
            self.calls.append(("cancel", job_id))
            job = replace(self._jobs[job_id], state=JobState.CANCELLED, last_error=reason)
            self._jobs[job_id] = job
            self._leases.pop(job_id, None)
            return job

    def recover_expired(self) -> int:
        with self._lock:
            n = 0
            for job_id, lease in list(self._leases.items()):
                if lease.expires_at <= self.now:
                    job = self._jobs[job_id]
                    state = JobState.QUEUED if job.attempts < job.max_attempts else JobState.FAILED
                    self._jobs[job_id] = replace(job, state=state, last_error="lease expired", due_at=self.now)
                    del self._leases[job_id]
                    n += 1
            return n

    def get(self, job_id: int) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def stats(self) -> dict[str, int]:
        with self._lock:
            out = {s.value: 0 for s in JobState}
            for j in self._jobs.values():
                out[j.state.value] += 1
            queued = [j.due_at for j in self._jobs.values() if j.state == JobState.QUEUED and j.due_at <= self.now]
            out["oldest_queued_s"] = int((self.now - min(queued)).total_seconds()) if queued else 0
            return out

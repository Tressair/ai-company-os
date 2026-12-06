"""In-memory stand-ins for `SqlJobQueue` and `ScheduleStore`, for other lanes' tests (worker, scheduler).

Same rules as the real queue: idempotent enqueue, oldest-due-first claims, lease tokens with expiry,
StaleLease on an expired / taken-over / cancelled lease, retries with the same backoff, recovery of
expired leases. Thread-safe (one lock). Nothing is stored: a new instance is an empty queue.

    clock = FakeClock()
    q = InMemoryJobQueue(now=clock)
    q.enqueue(JobSpec(kind="request.run", idempotency_key="req-1", payload={"root_id": 1}))
    lease = q.claim("worker-a", lease_seconds=30)
    clock.advance(31)          # the lease runs out
    q.recover_expired()        # -> 1, the job is QUEUED again
"""
from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Callable

from ..job_contract import Job, JobSpec, JobState, Lease, Schedule, StaleLease
from ..models import utcnow
from .queue import MAX_ERROR_CHARS, backoff_seconds, to_utc
from .schedules import validate_schedule


class FakeClock:
    """A clock tests move by hand. Call it to read the time."""

    def __init__(self, start: datetime | None = None):
        self.t = to_utc(start) or utcnow()

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> datetime:
        self.t += timedelta(seconds=seconds)
        return self.t


@dataclass
class _Rec:
    job: Job
    token: str | None = None
    owner: str | None = None
    expires_at: datetime | None = None
    leased_at: datetime | None = None
    result: dict[str, Any] | None = None


class InMemoryJobQueue:
    def __init__(self, now: Callable[[], datetime] = utcnow):
        self._now = lambda: to_utc(now())
        self._lock = threading.Lock()
        self._jobs: dict[int, _Rec] = {}
        self._by_key: dict[str, int] = {}
        self._next_id = 1

    def enqueue(self, spec: JobSpec) -> Job:
        if not spec.kind or not spec.idempotency_key:
            raise ValueError("kind and idempotency_key are required")
        if spec.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        with self._lock:
            if spec.idempotency_key in self._by_key:
                return self._jobs[self._by_key[spec.idempotency_key]].job
            job = Job(id=self._next_id, kind=spec.kind, idempotency_key=spec.idempotency_key,
                      payload=dict(spec.payload), state=JobState.QUEUED,
                      due_at=to_utc(spec.due_at) or self._now(), attempts=0, max_attempts=spec.max_attempts)
            self._next_id += 1
            self._jobs[job.id] = _Rec(job)
            self._by_key[spec.idempotency_key] = job.id
            return job

    def claim(self, worker_id: str, kinds: list[str] | None = None, lease_seconds: int = 300) -> Lease | None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        now = self._now()
        with self._lock:
            due = [r for r in self._jobs.values() if r.job.state == JobState.QUEUED and r.job.due_at <= now
                   and (kinds is None or r.job.kind in kinds)]
            if not due:
                return None
            rec = min(due, key=lambda r: (r.job.due_at, r.job.id))
            rec.job = replace(rec.job, state=JobState.LEASED, attempts=rec.job.attempts + 1)
            rec.token, rec.owner = secrets.token_hex(16), worker_id
            rec.expires_at = now + timedelta(seconds=lease_seconds)
            rec.leased_at = now
            return Lease(job=rec.job, token=rec.token, expires_at=rec.expires_at)

    def _valid(self, lease: Lease, now: datetime) -> _Rec:
        rec = self._jobs.get(lease.job.id)
        if (rec is None or rec.job.state != JobState.LEASED or rec.token != lease.token
                or rec.expires_at is None or rec.expires_at <= now):
            raise StaleLease(f"job {lease.job.id}: lease expired, cancelled or taken over")
        return rec

    @staticmethod
    def _release(rec: _Rec) -> None:
        rec.token = rec.owner = rec.expires_at = rec.leased_at = None

    def heartbeat(self, lease: Lease, lease_seconds: int = 300) -> Lease:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        now = self._now()
        with self._lock:
            rec = self._valid(lease, now)
            rec.expires_at = now + timedelta(seconds=lease_seconds)
            return Lease(job=rec.job, token=lease.token, expires_at=rec.expires_at)

    def complete(self, lease: Lease, result: dict[str, Any] | None = None) -> Job:
        now = self._now()
        with self._lock:
            rec = self._valid(lease, now)
            rec.job = replace(rec.job, state=JobState.SUCCEEDED, last_error=None)
            rec.result = result
            self._release(rec)
            return rec.job

    def fail(self, lease: Lease, error: str, retryable: bool = True, retry_in_seconds: int = 60) -> Job:
        now = self._now()
        with self._lock:
            rec = self._valid(lease, now)
            err = (error or "")[:MAX_ERROR_CHARS]
            if retryable and rec.job.attempts < rec.job.max_attempts:
                due = now + timedelta(seconds=backoff_seconds(retry_in_seconds, rec.job.attempts))
                rec.job = replace(rec.job, state=JobState.QUEUED, due_at=due, last_error=err)
            else:
                rec.job = replace(rec.job, state=JobState.FAILED, last_error=err)
            self._release(rec)
            return rec.job

    def cancel(self, job_id: int, reason: str) -> Job:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                raise KeyError(f"job {job_id} not found")
            if rec.job.state in (JobState.QUEUED, JobState.LEASED):
                rec.job = replace(rec.job, state=JobState.CANCELLED,
                                  last_error=f"cancelled: {reason}"[:MAX_ERROR_CHARS])
                self._release(rec)
            return rec.job

    def recover_expired(self) -> int:
        now = self._now()
        moved = 0
        with self._lock:
            for rec in self._jobs.values():
                if rec.job.state != JobState.LEASED or rec.expires_at is None or rec.expires_at > now:
                    continue
                if rec.job.attempts >= rec.job.max_attempts:
                    rec.job = replace(rec.job, state=JobState.FAILED,
                                      last_error=f"lease expired on attempt {rec.job.attempts} of "
                                                 f"{rec.job.max_attempts} (worker {rec.owner} lost); no attempts left")
                else:
                    rec.job = replace(rec.job, state=JobState.QUEUED, due_at=now,
                                      last_error=f"lease expired on attempt {rec.job.attempts} "
                                                 f"(worker {rec.owner} lost); queued again")
                self._release(rec)
                moved += 1
        return moved

    def get(self, job_id: int) -> Job | None:
        with self._lock:
            rec = self._jobs.get(job_id)
            return rec.job if rec else None

    def get_result(self, job_id: int) -> dict[str, Any] | None:
        with self._lock:
            rec = self._jobs.get(job_id)
            return rec.result if rec else None

    def stats(self) -> dict[str, int]:
        now = self._now()
        with self._lock:
            out = {st.value: 0 for st in JobState}
            oldest: datetime | None = None
            held: datetime | None = None
            for rec in self._jobs.values():
                out[rec.job.state.value] += 1
                if rec.job.state == JobState.LEASED and rec.leased_at is not None:
                    held = rec.leased_at if held is None else min(held, rec.leased_at)
                if rec.job.state == JobState.QUEUED and rec.job.due_at <= now:
                    oldest = rec.job.due_at if oldest is None else min(oldest, rec.job.due_at)
        out["oldest_queued_s"] = max(0, int((now - oldest).total_seconds())) if oldest else 0
        out["oldest_leased_s"] = max(0, int((now - held).total_seconds())) if held else 0
        return out

    # test helper: every job, oldest id first
    def all_jobs(self) -> list[Job]:
        with self._lock:
            return [self._jobs[i].job for i in sorted(self._jobs)]


class InMemoryScheduleStore:
    """Same behaviour as `ScheduleStore`: upsert keeps an existing schedule's enabled flag."""

    def __init__(self):
        self._lock = threading.Lock()
        self._rows: dict[str, Schedule] = {}
        self._last_run: dict[str, datetime] = {}

    def upsert(self, schedule: Schedule) -> Schedule:
        validate_schedule(schedule)
        with self._lock:
            old = self._rows.get(schedule.key)
            new = schedule if old is None else replace(schedule, enabled=old.enabled)
            self._rows[schedule.key] = replace(new, payload=dict(new.payload))
            return self._rows[schedule.key]

    def get(self, key: str) -> Schedule | None:
        with self._lock:
            return self._rows.get(key)

    def list(self, enabled_only: bool = False) -> list[Schedule]:
        with self._lock:
            return [self._rows[k] for k in sorted(self._rows) if self._rows[k].enabled or not enabled_only]

    def enable(self, key: str, enabled: bool = True) -> Schedule:
        with self._lock:
            if key not in self._rows:
                raise KeyError(f"schedule {key!r} not found")
            self._rows[key] = replace(self._rows[key], enabled=enabled)
            return self._rows[key]

    def last_run_at(self, key: str) -> datetime | None:
        with self._lock:
            return self._last_run.get(key)

    def mark_run(self, key: str, due_at: datetime) -> None:
        due_at = to_utc(due_at)
        with self._lock:
            if key not in self._rows:
                raise KeyError(f"schedule {key!r} not found")
            if key not in self._last_run or self._last_run[key] < due_at:
                self._last_run[key] = due_at

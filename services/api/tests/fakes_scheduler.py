"""In-memory stand-ins for Lane 1's JobQueue and schedule store, used by the scheduler tests.

They follow job_contract.py: same idempotency key -> the existing job comes back; stats() reports a
count per state plus "oldest_queued_s". One FakeQueue can be shared by several Scheduler instances to
simulate two scheduler processes writing to the same database.
"""
from __future__ import annotations

import copy
import threading
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

from app.job_contract import Job, JobSpec, JobState, Lease, Schedule, StaleLease


class FakeClock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw) -> datetime:
        self.now += timedelta(**kw)
        return self.now


class FakeQueue:
    def __init__(self, clock=None):
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.jobs: dict[int, Job] = {}
        self.by_key: dict[str, int] = {}
        self.leases: dict[int, str] = {}
        self.enqueue_calls = 0
        self._lock = threading.Lock()

    def enqueue(self, spec: JobSpec) -> Job:
        with self._lock:
            self.enqueue_calls += 1
            if spec.idempotency_key in self.by_key:
                return self.jobs[self.by_key[spec.idempotency_key]]
            jid = len(self.jobs) + 1
            job = Job(id=jid, kind=spec.kind, idempotency_key=spec.idempotency_key, payload=dict(spec.payload),
                      state=JobState.QUEUED, due_at=spec.due_at or self.clock(), attempts=0,
                      max_attempts=spec.max_attempts)
            self.jobs[jid] = job
            self.by_key[spec.idempotency_key] = jid
            return job

    def claim(self, worker_id: str, kinds: list[str] | None = None, lease_seconds: int = 300) -> Lease | None:
        with self._lock:
            now = self.clock()
            for job in sorted(self.jobs.values(), key=lambda j: (j.due_at, j.id)):
                if job.state == JobState.QUEUED and job.due_at <= now and (kinds is None or job.kind in kinds):
                    job = replace(job, state=JobState.LEASED, attempts=job.attempts + 1)
                    self.jobs[job.id] = job
                    token = uuid.uuid4().hex
                    self.leases[job.id] = token
                    return Lease(job=job, token=token, expires_at=now + timedelta(seconds=lease_seconds))
            return None

    def _check(self, lease: Lease) -> Job:
        if self.leases.get(lease.job.id) != lease.token:
            raise StaleLease(str(lease.job.id))
        return self.jobs[lease.job.id]

    def heartbeat(self, lease: Lease, lease_seconds: int = 300) -> Lease:
        self._check(lease)
        return replace(lease, expires_at=self.clock() + timedelta(seconds=lease_seconds))

    def complete(self, lease: Lease, result: dict[str, Any] | None = None) -> Job:
        job = replace(self._check(lease), state=JobState.SUCCEEDED)
        self.jobs[job.id] = job
        self.leases.pop(job.id, None)
        return job

    def fail(self, lease: Lease, error: str, retryable: bool = True, retry_in_seconds: int = 60) -> Job:
        job = self._check(lease)
        state = JobState.QUEUED if retryable and job.attempts < job.max_attempts else JobState.FAILED
        job = replace(job, state=state, last_error=error)
        self.jobs[job.id] = job
        self.leases.pop(job.id, None)
        return job

    def cancel(self, job_id: int, reason: str) -> Job:
        job = replace(self.jobs[job_id], state=JobState.CANCELLED, last_error=reason)
        self.jobs[job_id] = job
        return job

    def recover_expired(self) -> int:
        return 0

    def get(self, job_id: int) -> Job | None:
        return self.jobs.get(job_id)

    def stats(self) -> dict[str, int]:
        now = self.clock()
        out = {s.value: 0 for s in JobState}
        for j in self.jobs.values():
            out[j.state.value] += 1
        due = [j.due_at for j in self.jobs.values() if j.state == JobState.QUEUED and j.due_at <= now]
        out["oldest_queued_s"] = int(max((now - d).total_seconds() for d in due)) if due else 0
        return out

    # simulate pg_dump / pg_restore of the jobs table
    def dump(self) -> dict:
        return copy.deepcopy({"jobs": self.jobs, "by_key": self.by_key})

    def restore(self, snap: dict) -> None:
        self.jobs = copy.deepcopy(snap["jobs"])
        self.by_key = copy.deepcopy(snap["by_key"])
        self.leases = {}


class FakeScheduleStore:
    def __init__(self, schedules: list[Schedule] | None = None):
        self.items: dict[str, Schedule] = {s.key: s for s in (schedules or [])}

    def list_schedules(self) -> list[Schedule]:
        return list(self.items.values())

    def add_schedule(self, s: Schedule) -> None:
        self.items[s.key] = s

    def set_enabled(self, key: str, enabled: bool) -> None:
        self.items[key] = replace(self.items[key], enabled=enabled)


class FakeCursorStore:
    def __init__(self):
        self.cursors: dict[str, datetime] = {}

    def get_cursor(self, key: str) -> datetime | None:
        return self.cursors.get(key)

    def set_cursor(self, key: str, at: datetime) -> None:
        old = self.cursors.get(key)
        if old is None or at > old:
            self.cursors[key] = at


class FakeHeartbeats:
    def __init__(self, seen: dict[str, datetime] | None = None):
        self.seen = dict(seen or {})

    def last_seen(self) -> dict[str, datetime]:
        return dict(self.seen)


class Pause:
    def __init__(self, paused: bool = False):
        self.paused = paused

    def __call__(self) -> bool:
        return self.paused

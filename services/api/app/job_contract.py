"""Milestone 5 shared contract: the one interface the queue, the worker and the scheduler agree on.

Lanes (see docs/MILESTONE_5_PLAN.md):
- Lane 1 (milestone-5-postgres-queue) implements JobQueue on PostgreSQL in app/job_queue/.
- Lane 2 (milestone-5-worker-runtime) consumes JobQueue in app/worker_runtime/.
- Lane 3 (milestone-5-scheduler-ops) produces jobs through JobQueue in app/job_scheduler/.

Lanes 2 and 3 test against an in-memory fake of this Protocol, so no lane waits for another to land.
Changing this file needs a separate PR reviewed by the founder.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Protocol


class JobState(str, Enum):
    QUEUED = "queued"        # waiting; claimable once due_at <= now
    LEASED = "leased"        # a worker holds a valid lease
    SUCCEEDED = "succeeded"  # finished; never run again
    FAILED = "failed"        # out of attempts, or a non-retryable error (e.g. provider account error)
    CANCELLED = "cancelled"  # founder or pause policy stopped it before it ran


@dataclass(frozen=True)
class JobSpec:
    kind: str                       # e.g. "request.run" (payload {"root_id": int}), "brain.sync", "report.daily"
    idempotency_key: str            # same key -> same job; enqueue returns the existing one
    payload: dict[str, Any] = field(default_factory=dict)
    due_at: datetime | None = None  # None = now (UTC)
    max_attempts: int = 3


@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    idempotency_key: str
    payload: dict[str, Any]
    state: JobState
    due_at: datetime
    attempts: int
    max_attempts: int
    last_error: str | None = None


@dataclass(frozen=True)
class Lease:
    job: Job
    token: str               # opaque; every later call must present it
    expires_at: datetime     # worker must heartbeat before this or the job becomes reclaimable


class StaleLease(Exception):
    """The lease expired or the job was reclaimed: the caller must stop and must not write results."""


class JobQueue(Protocol):
    def enqueue(self, spec: JobSpec) -> Job: ...
    def claim(self, worker_id: str, kinds: list[str] | None = None, lease_seconds: int = 300) -> Lease | None: ...
    def heartbeat(self, lease: Lease, lease_seconds: int = 300) -> Lease: ...      # raises StaleLease
    def complete(self, lease: Lease, result: dict[str, Any] | None = None) -> Job: ...  # raises StaleLease
    def fail(self, lease: Lease, error: str, retryable: bool = True, retry_in_seconds: int = 60) -> Job: ...
    def cancel(self, job_id: int, reason: str) -> Job: ...
    def recover_expired(self) -> int: ...   # returns expired leases moved back to QUEUED (or FAILED if out of attempts)
    def get(self, job_id: int) -> Job | None: ...
    def stats(self) -> dict[str, int]: ...  # count per state + oldest due QUEUED age ("oldest_queued_s") + longest-held LEASED job ("oldest_leased_s"), seconds


@dataclass(frozen=True)
class Schedule:
    key: str                 # stable name, e.g. "brain-sync-nightly"
    kind: str
    cron: str                # 5-field cron, evaluated in tz
    tz: str = "Europe/Rome"
    payload: dict[str, Any] = field(default_factory=dict)
    enabled: bool = False    # schedules start disabled: the founder turns each one on
    missed_run_policy: str = "run_once"  # "run_once" (one catch-up job) or "skip"


def occurrence_key(schedule_key: str, due_at: datetime) -> str:
    """Idempotency key for one scheduled occurrence: two schedulers produce the same key, so one job."""
    return f"schedule:{schedule_key}:{due_at.strftime('%Y-%m-%dT%H:%MZ')}"

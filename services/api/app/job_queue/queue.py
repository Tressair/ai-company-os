"""Durable job queue on PostgreSQL (Milestone 5, lane 1). Implements `job_contract.JobQueue`.

How it stays safe with several workers:
- `claim` picks the oldest due job with `SELECT ... FOR UPDATE SKIP LOCKED` on PostgreSQL, so two workers
  asking at the same moment get different jobs (or one gets nothing) without waiting on each other.
- Every claim hands out a fresh random lease token and an expiry time. `heartbeat`, `complete` and `fail`
  only change the job if the token still matches, the job is still leased and the lease has not expired.
  Otherwise they raise `StaleLease` and change nothing, so a worker that was too slow can never overwrite
  the result of the worker that took the job over.
- Each of those writes is a conditional `UPDATE ... WHERE lease_token = ... AND lease_expires_at > now`,
  checked by its row count, so the rule holds even on SQLite (tests, dev), which has no row locks.
- Every method uses its own short transaction and commits before returning: nothing is kept in memory,
  so a restarted process sees exactly what the database says (attempts included).

Times come from the Python clock (UTC), injectable for tests. Workers and the database should run with
synchronised clocks (NTP); a lease is long (default 300 s) compared with normal clock drift.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import func, inspect, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session, sessionmaker

from ..job_contract import Job, JobSpec, JobState, Lease, StaleLease
from ..models import as_utc, utcnow
from .models import JobRow

MAX_BACKOFF_S = 6 * 3600   # a retry never waits longer than 6 hours
MAX_ERROR_CHARS = 2000     # last_error is for people to read, not a log dump
_CLAIM_TRIES = 5           # SQLite only: another thread took the candidate first, try the next one


def to_utc(dt: datetime | None) -> datetime | None:
    """Naive datetimes are treated as UTC; aware ones are converted to UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def backoff_seconds(retry_in_seconds: int, attempts: int) -> int:
    """Wait before the next try: retry_in_seconds, then twice that, four times... capped at 6 hours."""
    if retry_in_seconds <= 0:
        return 0
    return int(min(retry_in_seconds * 2 ** max(attempts - 1, 0), MAX_BACKOFF_S))


def row_to_job(row: JobRow) -> Job:
    return Job(
        id=row.id, kind=row.kind, idempotency_key=row.idempotency_key, payload=dict(row.payload or {}),
        state=JobState(row.state), due_at=as_utc(row.due_at), attempts=row.attempts,
        max_attempts=row.max_attempts, last_error=row.last_error,
    )


UPGRADE_HINT = "run `uv run alembic upgrade head` in services/api"


def schema_problem(bind) -> str | None:
    """What is missing from this database for the job queue, or None if it is ready. The queue needs
    migration 0006 (the `jobs` and `schedules` tables) and 0007 (`jobs.leased_at`)."""
    insp = inspect(bind)
    if not (insp.has_table("jobs") and insp.has_table("schedules")):
        return "migrations 0006 and 0007 (jobs, schedules) are not applied to this database yet"
    if "leased_at" not in {c["name"] for c in insp.get_columns("jobs")}:
        return "migration 0007 (jobs.leased_at) is not applied to this database yet"
    return None


_NO_LEASE = {"lease_token": None, "lease_owner": None, "lease_expires_at": None, "leased_at": None}


def enqueue_in_session(session: Session, spec: JobSpec, now: datetime | None = None) -> None:
    """Add a job inside the caller's open transaction, so it commits (or rolls back) together with the
    caller's own changes: e.g. the founder's Start and the run it queues. Same idempotency rule as
    `SqlJobQueue.enqueue`: an existing key is left as it is. The caller commits."""
    if not spec.kind or not spec.idempotency_key:
        raise ValueError("kind and idempotency_key are required")
    if spec.max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    now = now or datetime.now(timezone.utc)
    values = dict(kind=spec.kind, idempotency_key=spec.idempotency_key, payload=dict(spec.payload),
                  state=JobState.QUEUED.value, due_at=to_utc(spec.due_at) or now, attempts=0,
                  max_attempts=spec.max_attempts, created_at=now, updated_at=now)
    dialect = session.get_bind().dialect.name
    if dialect in ("postgresql", "sqlite"):
        ins = (postgresql if dialect == "postgresql" else sqlite).insert(JobRow).values(**values)
        session.execute(ins.on_conflict_do_nothing(index_elements=["idempotency_key"]))
    elif session.scalar(select(JobRow.id).where(JobRow.idempotency_key == spec.idempotency_key)) is None:  # pragma: no cover
        session.add(JobRow(**values))


class SqlJobQueue:
    """`JobQueue` backed by the `jobs` table. Built for PostgreSQL; also runs on SQLite for unit tests
    (there SKIP LOCKED does not exist, so concurrent claims rely on the conditional update alone)."""

    def __init__(self, session_factory: sessionmaker | Callable[[], Session],
                 now: Callable[[], datetime] = utcnow):
        self._sessions = session_factory
        self._now = lambda: to_utc(now())

    def schema_problem(self) -> str | None:
        """None if the database has every table and column this queue uses (see schema_problem())."""
        with self._sessions() as s:
            return schema_problem(s.get_bind())

    # ---- producing -------------------------------------------------------------------------------
    def enqueue(self, spec: JobSpec) -> Job:
        """Add a job. The same idempotency key always gives the same job (the first one wins, even when
        two producers race): the existing job is returned unchanged, whatever its state."""
        if not spec.kind or not spec.idempotency_key:
            raise ValueError("kind and idempotency_key are required")
        if spec.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        now = self._now()
        values = dict(kind=spec.kind, idempotency_key=spec.idempotency_key, payload=dict(spec.payload),
                      state=JobState.QUEUED.value, due_at=to_utc(spec.due_at) or now, attempts=0,
                      max_attempts=spec.max_attempts, created_at=now, updated_at=now)
        with self._sessions() as s, s.begin():
            dialect = s.get_bind().dialect.name
            if dialect in ("postgresql", "sqlite"):
                ins = (postgresql if dialect == "postgresql" else sqlite).insert(JobRow).values(**values)
                s.execute(ins.on_conflict_do_nothing(index_elements=["idempotency_key"]))
            else:  # pragma: no cover - other databases are not supported, but keep a correct fallback
                if s.scalar(select(JobRow.id).where(JobRow.idempotency_key == spec.idempotency_key)) is None:
                    s.add(JobRow(**values))
                    s.flush()
            row = s.scalars(select(JobRow).where(JobRow.idempotency_key == spec.idempotency_key)).one()
            return row_to_job(row)

    def cancel(self, job_id: int, reason: str) -> Job:
        """Stop a job that has not finished. A worker holding its lease gets StaleLease on its next
        heartbeat / complete / fail. Cancelling a finished job changes nothing (it is returned as it is)."""
        job, _ = self._cancel(job_id, reason, (JobState.QUEUED.value, JobState.LEASED.value))
        return job

    def cancel_queued(self, job_id: int, reason: str) -> Job | None:
        """Cancel only if the job is still queued when the database applies the update."""
        job, changed = self._cancel(job_id, reason, (JobState.QUEUED.value,))
        return job if changed else None

    def _cancel(self, job_id: int, reason: str, states: tuple[str, ...]) -> tuple[Job, bool]:
        now = self._now()
        with self._sessions() as s, s.begin():
            result = s.execute(
                update(JobRow)
                .where(JobRow.id == job_id, JobRow.state.in_(states))
                .values(state=JobState.CANCELLED.value, last_error=f"cancelled: {reason}"[:MAX_ERROR_CHARS],
                        finished_at=now, updated_at=now, **_NO_LEASE)
            )
            row = s.get(JobRow, job_id)
            if row is None:
                raise KeyError(f"job {job_id} not found")
            return row_to_job(row), result.rowcount == 1

    # ---- working ---------------------------------------------------------------------------------
    def claim(self, worker_id: str, kinds: list[str] | None = None, lease_seconds: int = 300) -> Lease | None:
        """Lease the oldest due QUEUED job (optionally only of some kinds). Counts one attempt."""
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        if kinds is not None and not kinds:
            return None
        now = self._now()
        with self._sessions() as s, s.begin():
            pg = s.get_bind().dialect.name == "postgresql"
            skipped: list[int] = []
            for _ in range(_CLAIM_TRIES):
                q = select(JobRow.id).where(JobRow.state == JobState.QUEUED.value, JobRow.due_at <= now)
                if kinds is not None:
                    q = q.where(JobRow.kind.in_(kinds))
                if skipped:
                    q = q.where(JobRow.id.not_in(skipped))
                q = q.order_by(JobRow.due_at, JobRow.id).limit(1)
                if pg:
                    q = q.with_for_update(skip_locked=True)
                job_id = s.scalar(q)
                if job_id is None:
                    return None
                token = secrets.token_hex(16)
                expires = now + timedelta(seconds=lease_seconds)
                res = s.execute(
                    update(JobRow)
                    .where(JobRow.id == job_id, JobRow.state == JobState.QUEUED.value)
                    .values(state=JobState.LEASED.value, attempts=JobRow.attempts + 1, lease_token=token,
                            lease_owner=worker_id[:200], lease_expires_at=expires, leased_at=now, updated_at=now)
                    .execution_options(synchronize_session=False)
                )
                if res.rowcount == 1:
                    row = s.get(JobRow, job_id, populate_existing=True)
                    return Lease(job=row_to_job(row), token=token, expires_at=expires)
                skipped.append(job_id)  # someone else got it between our SELECT and UPDATE
            return None

    def _guarded(self, s: Session, lease: Lease, now: datetime, values: dict[str, Any]) -> JobRow:
        """Apply `values` only if this lease is still the valid one; otherwise raise StaleLease."""
        res = s.execute(
            update(JobRow)
            .where(JobRow.id == lease.job.id, JobRow.state == JobState.LEASED.value,
                   JobRow.lease_token == lease.token, JobRow.lease_expires_at > now)
            .values(updated_at=now, **values)
            .execution_options(synchronize_session=False)
        )
        if res.rowcount != 1:
            raise StaleLease(f"job {lease.job.id}: lease expired, cancelled or taken over")
        return s.get(JobRow, lease.job.id, populate_existing=True)

    def heartbeat(self, lease: Lease, lease_seconds: int = 300) -> Lease:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        now = self._now()
        expires = now + timedelta(seconds=lease_seconds)
        with self._sessions() as s, s.begin():
            row = self._guarded(s, lease, now, {"lease_expires_at": expires})
            return Lease(job=row_to_job(row), token=lease.token, expires_at=expires)

    def lease_held(self, lease: Lease) -> bool:
        """Read-only check that `lease` still owns its job (same conditions as a heartbeat, no write).
        The worker asks this right before committing a step: on SQLite a heartbeat (a write) at that
        moment would wait on the step's own uncommitted write lock."""
        now = self._now()
        with self._sessions() as s:
            return s.scalar(select(JobRow.id).where(
                JobRow.id == lease.job.id, JobRow.state == JobState.LEASED.value,
                JobRow.lease_token == lease.token, JobRow.lease_expires_at > now)) is not None

    def complete(self, lease: Lease, result: dict[str, Any] | None = None) -> Job:
        now = self._now()
        with self._sessions() as s, s.begin():
            row = self._guarded(s, lease, now, {"state": JobState.SUCCEEDED.value, "result": result,
                                                "finished_at": now, "last_error": None, **_NO_LEASE})
            return row_to_job(row)

    def fail(self, lease: Lease, error: str, retryable: bool = True, retry_in_seconds: int = 60) -> Job:
        """Record a failed attempt. Retryable and attempts left -> QUEUED again after a backoff
        (retry_in_seconds x 2^(attempts-1), at most 6 h). Otherwise -> FAILED for good."""
        now = self._now()
        with self._sessions() as s, s.begin():
            # Read the attempt count under a row lock; the guarded update below re-checks the lease.
            q = select(JobRow.attempts, JobRow.max_attempts).where(JobRow.id == lease.job.id)
            if s.get_bind().dialect.name == "postgresql":
                q = q.with_for_update()
            current = s.execute(q).first()
            if current is None:
                raise StaleLease(f"job {lease.job.id} no longer exists")
            attempts, max_attempts = current
            values: dict[str, Any] = {"last_error": (error or "")[:MAX_ERROR_CHARS], **_NO_LEASE}
            if retryable and attempts < max_attempts:
                values |= {"state": JobState.QUEUED.value,
                           "due_at": now + timedelta(seconds=backoff_seconds(retry_in_seconds, attempts))}
            else:
                values |= {"state": JobState.FAILED.value, "finished_at": now}
            return row_to_job(self._guarded(s, lease, now, values))

    def recover_expired(self) -> int:
        """Leases whose time ran out (the worker crashed or hung) go back to QUEUED, due now, or to
        FAILED if they already used every attempt. Returns how many jobs were moved."""
        now = self._now()
        moved = 0
        with self._sessions() as s, s.begin():
            q = (select(JobRow).where(JobRow.state == JobState.LEASED.value, JobRow.lease_expires_at <= now)
                 .order_by(JobRow.id))
            if s.get_bind().dialect.name == "postgresql":
                q = q.with_for_update(skip_locked=True)
            for row in s.scalars(q).all():
                if row.attempts >= row.max_attempts:
                    values = {"state": JobState.FAILED.value, "finished_at": now,
                              "last_error": f"lease expired on attempt {row.attempts} of {row.max_attempts} "
                                            f"(worker {row.lease_owner} lost); no attempts left"}
                else:
                    values = {"state": JobState.QUEUED.value, "due_at": now,
                              "last_error": f"lease expired on attempt {row.attempts} "
                                            f"(worker {row.lease_owner} lost); queued again"}
                res = s.execute(
                    update(JobRow)
                    .where(JobRow.id == row.id, JobRow.state == JobState.LEASED.value,
                           JobRow.lease_token == row.lease_token, JobRow.lease_expires_at <= now)
                    .values(updated_at=now, **values, **_NO_LEASE)
                    .execution_options(synchronize_session=False)
                )
                moved += res.rowcount
        return moved

    # ---- reading ---------------------------------------------------------------------------------
    def get(self, job_id: int) -> Job | None:
        with self._sessions() as s:
            row = s.get(JobRow, job_id)
            return row_to_job(row) if row else None

    def get_result(self, job_id: int) -> dict[str, Any] | None:
        """The result stored by `complete` (not part of the Job dataclass, so read separately)."""
        with self._sessions() as s:
            row = s.get(JobRow, job_id)
            return dict(row.result) if row and row.result is not None else None

    def stats(self) -> dict[str, int]:
        """Jobs per state (every state listed, zeros included), `oldest_queued_s`: how long the
        oldest due QUEUED job has been waiting, and `oldest_leased_s`: how long the longest-running
        LEASED job has been held by one worker since its claim (heartbeats do not reset it).
        Whole seconds, 0 if there is none."""
        now = self._now()
        with self._sessions() as s:
            counts = dict(s.execute(select(JobRow.state, func.count()).group_by(JobRow.state)).all())
            oldest = s.scalar(select(func.min(JobRow.due_at))
                              .where(JobRow.state == JobState.QUEUED.value, JobRow.due_at <= now))
            held = s.scalar(select(func.min(JobRow.leased_at)).where(JobRow.state == JobState.LEASED.value))
        out = {st.value: int(counts.get(st.value, 0)) for st in JobState}
        out["oldest_queued_s"] = max(0, int((now - as_utc(oldest)).total_seconds())) if oldest else 0
        out["oldest_leased_s"] = max(0, int((now - as_utc(held)).total_seconds())) if held else 0
        return out

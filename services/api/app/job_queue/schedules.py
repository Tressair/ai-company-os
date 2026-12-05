"""Stored schedules (the `schedules` table). Lane 3's scheduler reads them and turns each occurrence into
a job with `job_contract.occurrence_key`, so two schedulers still produce one job per occurrence.

Turning a schedule on is a founder decision, so `upsert` never switches an existing schedule on or off:
code can re-declare its schedules at every start without undoing the founder's choice. Only `enable`
changes that flag.
"""
from __future__ import annotations

from datetime import datetime
from typing import Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from ..job_contract import Schedule
from ..models import as_utc, utcnow
from .models import ScheduleRow
from .queue import to_utc

MISSED_RUN_POLICIES = ("run_once", "skip")


def row_to_schedule(row: ScheduleRow) -> Schedule:
    return Schedule(key=row.key, kind=row.kind, cron=row.cron, tz=row.tz, payload=dict(row.payload or {}),
                    enabled=bool(row.enabled), missed_run_policy=row.missed_run_policy)


def validate_schedule(schedule: Schedule) -> None:
    """Cheap shape checks. Lane 3 owns real cron parsing; this only stops obvious mistakes being stored."""
    if not schedule.key or not schedule.kind:
        raise ValueError("schedule key and kind are required")
    if len(schedule.cron.split()) != 5:
        raise ValueError(f"cron must have 5 fields, got {schedule.cron!r}")
    if schedule.missed_run_policy not in MISSED_RUN_POLICIES:
        raise ValueError(f"missed_run_policy must be one of {MISSED_RUN_POLICIES}")
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(schedule.tz)
    except Exception as e:
        raise ValueError(f"unknown time zone {schedule.tz!r}") from e


class ScheduleStore:
    def __init__(self, session_factory: sessionmaker | Callable[[], Session],
                 now: Callable[[], datetime] = utcnow):
        self._sessions = session_factory
        self._now = lambda: to_utc(now())

    def upsert(self, schedule: Schedule) -> Schedule:
        """Create the schedule, or update its definition (kind, cron, tz, payload, missed-run policy).
        A new schedule takes `schedule.enabled` (False by default); an existing one keeps its flag."""
        validate_schedule(schedule)
        for _ in range(2):  # a second try covers two processes creating the same key at once
            try:
                with self._sessions() as s, s.begin():
                    now = self._now()
                    row = s.scalars(select(ScheduleRow).where(ScheduleRow.key == schedule.key)
                                    .with_for_update()).one_or_none()
                    if row is None:
                        row = ScheduleRow(key=schedule.key, enabled=schedule.enabled, created_at=now)
                        s.add(row)
                    row.kind, row.cron, row.tz = schedule.kind, schedule.cron, schedule.tz
                    row.payload = dict(schedule.payload)
                    row.missed_run_policy = schedule.missed_run_policy
                    row.updated_at = now
                    s.flush()
                    return row_to_schedule(row)
            except IntegrityError:
                continue
        raise RuntimeError(f"could not store schedule {schedule.key!r}")  # pragma: no cover

    def get(self, key: str) -> Schedule | None:
        with self._sessions() as s:
            row = s.scalars(select(ScheduleRow).where(ScheduleRow.key == key)).one_or_none()
            return row_to_schedule(row) if row else None

    def list(self, enabled_only: bool = False) -> list[Schedule]:
        with self._sessions() as s:
            q = select(ScheduleRow).order_by(ScheduleRow.key)
            if enabled_only:
                q = q.where(ScheduleRow.enabled.is_(True))
            return [row_to_schedule(r) for r in s.scalars(q).all()]

    def enable(self, key: str, enabled: bool = True) -> Schedule:
        """Switch a schedule on (or off with enabled=False). Raises KeyError for an unknown key."""
        with self._sessions() as s, s.begin():
            row = s.scalars(select(ScheduleRow).where(ScheduleRow.key == key).with_for_update()).one_or_none()
            if row is None:
                raise KeyError(f"schedule {key!r} not found")
            row.enabled = enabled
            row.updated_at = self._now()
            return row_to_schedule(row)

    def last_run_at(self, key: str) -> datetime | None:
        """Due time of the last occurrence the scheduler enqueued (None = never)."""
        with self._sessions() as s:
            return as_utc(s.scalar(select(ScheduleRow.last_run_at).where(ScheduleRow.key == key)))

    def mark_run(self, key: str, due_at: datetime) -> None:
        """Remember that the occurrence due at `due_at` was enqueued. Never moves backwards, so a slow
        scheduler cannot make a faster one re-run old occurrences."""
        due_at = to_utc(due_at)
        with self._sessions() as s, s.begin():
            row = s.scalars(select(ScheduleRow).where(ScheduleRow.key == key).with_for_update()).one_or_none()
            if row is None:
                raise KeyError(f"schedule {key!r} not found")
            if row.last_run_at is None or as_utc(row.last_run_at) < due_at:
                row.last_run_at = due_at
                row.updated_at = self._now()

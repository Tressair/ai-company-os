"""Integration wiring (Milestone 5): the factories the worker, scheduler and health check load.

    build_queue(session_factory)            -> SqlJobQueue       (job_contract.JobQueue)
    build_schedule_source(session_factory)  -> ScheduleSource    (.list_schedules() -> list[Schedule])
    default_queue()                         -> SqlJobQueue on the app database (WORKER_QUEUE_FACTORY default)

The default schedules (app/job_scheduler/store.py) are inserted into the `schedules` table the first
time the scheduler reads it. Insert-only: a schedule the founder already has (and may have enabled or
edited) is never overwritten, and every default schedule starts disabled.
"""
from __future__ import annotations

from typing import Callable

from sqlalchemy.orm import Session

from ..job_contract import Schedule
from .queue import SqlJobQueue
from .schedules import ScheduleStore


def build_queue(session_factory: Callable[[], Session]) -> SqlJobQueue:
    return SqlJobQueue(session_factory)


class StoreScheduleSource:
    """Adapts ScheduleStore to the scheduler's ScheduleSource protocol and seeds the defaults once."""

    def __init__(self, store: ScheduleStore, defaults: tuple[Schedule, ...] | None = None):
        self.store = store
        self._defaults = defaults
        self._seeded = False

    def seed_defaults(self) -> list[str]:
        if self._defaults is None:
            from ..job_scheduler.store import DEFAULT_SCHEDULES
            self._defaults = DEFAULT_SCHEDULES
        added = []
        for s in self._defaults:
            if self.store.get(s.key) is None:
                self.store.upsert(Schedule(key=s.key, kind=s.kind, cron=s.cron, tz=s.tz, payload=dict(s.payload),
                                           enabled=False, missed_run_policy=s.missed_run_policy))
                added.append(s.key)
        self._seeded = True
        return added

    def list_schedules(self) -> list[Schedule]:
        if not self._seeded:
            self.seed_defaults()
        return self.store.list()


def build_schedule_source(session_factory: Callable[[], Session]) -> StoreScheduleSource:
    return StoreScheduleSource(ScheduleStore(session_factory))


def default_queue() -> SqlJobQueue:
    from ..db import SessionLocal
    return build_queue(SessionLocal)

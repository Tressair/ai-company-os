"""Connects the scheduler and health check to the real database and the real queue.

The pause switch, cursors and worker heartbeats use tables that exist today (`settings`).
The job queue and the `schedules` table come from Lane 1 (`app/job_queue/`). Until that lands (and
until the integration PR confirms the names), the entry points stop with a clear message instead of
guessing. The integration PR only has to make `app.job_queue` offer:

    build_queue(session_factory) -> JobQueue                 # job_contract.JobQueue
    build_schedule_source(session_factory) -> ScheduleSource # .list_schedules() -> list[Schedule]
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy.orm import Session, sessionmaker


class QueueNotAvailable(RuntimeError):
    """Lane 1's queue is not installed in this checkout yet."""


@dataclass
class Runtime:
    session_factory: Callable[[], Session]
    queue: Any
    schedules: Any
    cursors: Any
    heartbeats: Any
    is_paused: Callable[[], bool]


def paused_reader(session_factory: Callable[[], Session]) -> Callable[[], bool]:
    """Reads the founder's global pause switch fresh on every call (never cached)."""
    from ..control import is_paused

    def read() -> bool:
        with session_factory() as db:
            return is_paused(db)
    return read


def load_runtime(database_url: str | None = None, need_schedules: bool = False) -> Runtime:
    from ..config import settings
    from ..db import make_engine
    from .store import SettingsCursorStore, SettingsHeartbeatStore

    engine = make_engine(database_url or settings.database_url)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        jq = importlib.import_module("app.job_queue")
    except ModuleNotFoundError as e:
        raise QueueNotAvailable("app.job_queue (Milestone 5 lane 1) is not installed in this checkout") from e
    if not hasattr(jq, "build_queue") or (need_schedules and not hasattr(jq, "build_schedule_source")):
        raise QueueNotAvailable("app.job_queue does not offer build_queue / build_schedule_source yet "
                                "(wired by the Milestone 5 integration PR)")
    queue = jq.build_queue(sf)
    problem = getattr(queue, "schema_problem", lambda: None)()
    if problem:  # the module is there but the database is not migrated: say so, do not crash later
        raise QueueNotAvailable(f"{problem}: {jq.UPGRADE_HINT}")
    return Runtime(session_factory=sf, queue=queue,
                   schedules=jq.build_schedule_source(sf) if need_schedules else None,
                   cursors=SettingsCursorStore(sf), heartbeats=SettingsHeartbeatStore(sf),
                   is_paused=paused_reader(sf))


def audit_events(session_factory: Callable[[], Session]):
    """Scheduler events -> audit log (actor `scheduler`; details are redacted by audit.record)."""
    from ..audit import record

    def emit(action: str, target: str, details: dict) -> None:
        with session_factory() as db:
            record(db, "scheduler", action, target, details)
            db.commit()
    return emit

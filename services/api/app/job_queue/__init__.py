"""Durable job queue and schedule store (Milestone 5, lane 1). See docs/MILESTONE_5_PLAN.md.

    from app.db import SessionLocal
    from app.job_queue import SqlJobQueue, ScheduleStore
    queue = SqlJobQueue(SessionLocal)      # implements app.job_contract.JobQueue
    schedules = ScheduleStore(SessionLocal)

Tests in other lanes use `app.job_queue.fake.InMemoryJobQueue` / `InMemoryScheduleStore` instead.
"""
from .models import JobRow, ScheduleRow
from .queue import UPGRADE_HINT, SqlJobQueue, backoff_seconds, schema_problem
from .schedules import ScheduleStore

__all__ = ["JobRow", "ScheduleRow", "SqlJobQueue", "ScheduleStore", "UPGRADE_HINT", "backoff_seconds",
           "schema_problem"]


# ---------- integration wiring (Milestone 5 integration PR) ----------
# app.job_scheduler.wiring and app.worker_runtime look these up by name.
from ..job_contract import Schedule as _Schedule  # noqa: E402


class _ScheduleSource:
    """Adapts ScheduleStore to the scheduler's small ScheduleSource Protocol."""

    def __init__(self, store: ScheduleStore):
        self.store = store

    def list_schedules(self) -> list[_Schedule]:
        return self.store.list()

    def mark_run(self, key: str, due_at) -> None:
        self.store.mark_run(key, due_at)


def build_queue(session_factory) -> SqlJobQueue:
    return SqlJobQueue(session_factory)


def build_schedule_source(session_factory) -> _ScheduleSource:
    return _ScheduleSource(ScheduleStore(session_factory))


def default_queue() -> SqlJobQueue:
    """No-argument factory for WORKER_QUEUE_FACTORY=app.job_queue:default_queue (the default)."""
    from ..db import SessionLocal
    return SqlJobQueue(SessionLocal)


def ensure_default_schedules(session_factory) -> list[str]:
    """Create the default schedules (all DISABLED) if they are missing. Never switches one on and never
    changes a schedule the founder already has. Returns the keys that were created."""
    from ..job_scheduler.store import DEFAULT_SCHEDULES
    store = ScheduleStore(session_factory)
    created = []
    for s in DEFAULT_SCHEDULES:
        if store.get(s.key) is None:
            store.upsert(s)
            created.append(s.key)
    return created

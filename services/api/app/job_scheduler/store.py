"""What the scheduler reads and writes besides the job queue.

- ScheduleSource: the list of schedules. Lane 1 owns the real `schedules` table; the integration PR
  adapts its ScheduleStore to this small Protocol. Tests use an in-memory fake.
- CursorStore: per schedule, the last moment the scheduler finished looking at ("evaluated up to").
  On restart, anything between the cursor and now is a missed run and follows missed_run_policy.
- HeartbeatSource: when each worker last said it was alive (for the health check).

SettingsCursorStore and SettingsHeartbeatStore keep that state in the existing `settings` table, so this
lane needs no migration. Both are safe with two scheduler instances: the cursor only moves forward and
every enqueue is idempotent, so a lost race at worst re-enqueues a key that already exists (one job).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..job_contract import Schedule

# Every default ships DISABLED. The founder turns each one on (docs/milestone-5-operations.md).
DEFAULT_SCHEDULES: tuple[Schedule, ...] = (
    Schedule(key="brain-sync-nightly", kind="brain.sync", cron="15 3 * * *", tz="Europe/Rome",
             enabled=False, missed_run_policy="run_once"),
    Schedule(key="daily-report", kind="report.daily", cron="30 7 * * *", tz="Europe/Rome",
             enabled=False, missed_run_policy="run_once"),  # founder 2026-12-11: catch up after the PC was off
    Schedule(key="weekly-lessons", kind="lessons.weekly", cron="0 18 * * 5", tz="Europe/Rome",
             enabled=False, missed_run_policy="run_once"),  # phase 5.6: Friday 18:00, proposals only
    Schedule(key="shopify-refresh", kind="shopify.refresh", cron="5 * * * *", tz="Europe/Rome",
             enabled=False, missed_run_policy="skip"),  # phase 7.2: TRESSAIR store summary, hourly
    Schedule(key="n8n-refresh", kind="n8n.refresh", cron="10 * * * *", tz="Europe/Rome",
             enabled=False, missed_run_policy="skip"),  # phase 7.3: TRESSAIR n8n workflows and runs, hourly
    Schedule(key="tressair-weekly", kind="tressair.weekly", cron="0 8 * * 1", tz="Europe/Rome",
             enabled=False, missed_run_policy="run_once"),  # phase 7.6: Monday 08:00, weekly store note in the vault
)


class ScheduleSource(Protocol):
    def list_schedules(self) -> list[Schedule]: ...


class CursorStore(Protocol):
    def get_cursor(self, schedule_key: str) -> datetime | None: ...
    def set_cursor(self, schedule_key: str, at: datetime) -> None: ...   # must never move backwards


class HeartbeatSource(Protocol):
    def last_seen(self) -> dict[str, datetime]: ...   # worker_id -> last heartbeat (aware UTC)


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat()


def _parse(s: str | None) -> datetime | None:
    if not s:
        return None
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


CURSOR_PREFIX = "scheduler.cursor:"
HEARTBEAT_PREFIX = "worker.heartbeat:"


class SettingsCursorStore:
    """Cursors in the `settings` table, one row per schedule (key `scheduler.cursor:<schedule>`)."""

    def __init__(self, session_factory: Callable[[], Session]):
        self._sf = session_factory

    def get_cursor(self, schedule_key: str) -> datetime | None:
        from ..models import Setting
        with self._sf() as db:
            row = db.get(Setting, CURSOR_PREFIX + schedule_key)
            return _parse(row.value.get("at")) if row else None

    def set_cursor(self, schedule_key: str, at: datetime) -> None:
        from ..models import Setting
        with self._sf() as db:
            row = db.get(Setting, CURSOR_PREFIX + schedule_key)
            if row is None:
                db.add(Setting(key=CURSOR_PREFIX + schedule_key, value={"at": _iso(at)}))
            else:
                old = _parse(row.value.get("at"))
                if old is not None and old >= at:
                    return
                row.value = {"at": _iso(at)}
            db.commit()


class SettingsHeartbeatStore:
    """Worker heartbeats in the `settings` table (key `worker.heartbeat:<worker_id>`).

    Lane 2's worker calls `beat(worker_id)` every loop (also while idle or paused); the health check
    reads `last_seen()`.
    """

    def __init__(self, session_factory: Callable[[], Session]):
        self._sf = session_factory

    def beat(self, worker_id: str, at: datetime | None = None) -> None:
        from ..models import Setting
        at = at or datetime.now(timezone.utc)
        with self._sf() as db:
            row = db.get(Setting, HEARTBEAT_PREFIX + worker_id)
            if row is None:
                db.add(Setting(key=HEARTBEAT_PREFIX + worker_id, value={"at": _iso(at)}))
            else:
                row.value = {"at": _iso(at)}
            db.commit()

    def forget(self, worker_id: str) -> None:
        """A worker that stops cleanly removes its heartbeat, so the health check does not report it stale."""
        from ..models import Setting
        with self._sf() as db:
            row = db.get(Setting, HEARTBEAT_PREFIX + worker_id)
            if row is not None:
                db.delete(row)
                db.commit()

    def last_seen(self) -> dict[str, datetime]:
        from ..models import Setting
        with self._sf() as db:
            rows = db.scalars(select(Setting).where(Setting.key.like(HEARTBEAT_PREFIX + "%"))).all()
            out = {}
            for r in rows:
                at = _parse(r.value.get("at"))
                if at is not None:
                    out[r.key[len(HEARTBEAT_PREFIX):]] = at
            return out

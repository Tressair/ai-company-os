"""The scheduler: turns enabled schedules into queued jobs, one job per occurrence.

One `tick(now)`:
1. If the global pause is on, enqueue nothing and leave every cursor where it is. Time spent paused
   is treated like downtime: after unpausing, the missed-run policy decides what happens.
2. For each schedule:
   - disabled  -> nothing is enqueued; its cursor moves to now, so turning it on later never
                  back-fills the time it was off;
   - first time seen (no cursor) -> cursor set to now, nothing enqueued (no back-fill);
   - otherwise every occurrence in (cursor, now] is looked at:
       on time (due within `grace_s` of now) -> one job each;
       older (missed: scheduler was down or paused) -> "run_once": ONE catch-up job for the latest
       missed occurrence; "skip": none (recorded as an audit event).
   Then the cursor moves to now.

Every job's idempotency key is `occurrence_key(schedule, due_at)`, so two scheduler instances (or a
restart in the middle of a tick) can only ever produce one job per occurrence. A job that already
SUCCEEDED is returned by enqueue as-is and is never run again.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from ..job_contract import Job, JobQueue, JobSpec, Schedule, occurrence_key
from .cron import Cron, CronError
from .store import CursorStore, ScheduleSource

log = logging.getLogger("aico.scheduler")

POLICIES = ("run_once", "skip")
EventSink = Callable[[str, str, dict[str, Any]], None]  # (action, target, details)


@dataclass
class TickResult:
    at: datetime
    paused: bool = False
    enqueued: list[Job] = field(default_factory=list)
    skipped_missed: dict[str, int] = field(default_factory=dict)   # schedule -> occurrences dropped
    errors: dict[str, str] = field(default_factory=dict)            # schedule -> problem

    def as_dict(self) -> dict[str, Any]:
        return {"at": self.at.isoformat(), "paused": self.paused,
                "enqueued": [{"id": j.id, "kind": j.kind, "key": j.idempotency_key} for j in self.enqueued],
                "skipped_missed": self.skipped_missed, "errors": self.errors}


def _noop(action: str, target: str, details: dict[str, Any]) -> None:
    return None


class Scheduler:
    def __init__(self, queue: JobQueue, schedules: ScheduleSource, cursors: CursorStore,
                 is_paused: Callable[[], bool], events: EventSink = _noop,
                 grace_s: int = 120, max_lookback: timedelta = timedelta(days=31)):
        self.queue = queue
        self.schedules = schedules
        self.cursors = cursors
        self.is_paused = is_paused
        self.events = events
        self.grace_s = grace_s
        self.max_lookback = max_lookback

    def tick(self, now: datetime | None = None) -> TickResult:
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(second=0, microsecond=0)
        result = TickResult(at=now)
        if self.is_paused():
            result.paused = True
            return result
        for s in self.schedules.list_schedules():
            try:
                self._one(s, now, result)
            except (CronError, ValueError, KeyError) as e:  # a bad schedule must not stop the others
                result.errors[s.key] = str(e)
                self.events("schedule.invalid", s.key, {"error": str(e)})
                log.warning("schedule %s skipped: %s", s.key, e)
        return result

    def _one(self, s: Schedule, now: datetime, result: TickResult) -> None:
        if s.missed_run_policy not in POLICIES:
            raise ValueError(f"unknown missed_run_policy {s.missed_run_policy!r} (use run_once or skip)")
        cron = Cron.parse(s.cron)  # validates even disabled schedules, so mistakes show up early
        if not s.enabled:
            self.cursors.set_cursor(s.key, now)
            return
        cursor = self.cursors.get_cursor(s.key)
        if cursor is None:
            self.cursors.set_cursor(s.key, now)
            return
        start = max(cursor, now - self.max_lookback)
        on_time: list[datetime] = []
        missed: list[datetime] = []
        for due in cron.occurrences(s.tz, start, now):
            (on_time if (now - due).total_seconds() <= self.grace_s else missed).append(due)

        if missed:
            if s.missed_run_policy == "run_once":
                latest = missed[-1]
                job = self._enqueue(s, latest, catch_up=True, missed_count=len(missed))
                result.enqueued.append(job)
                self.events("schedule.catch_up", s.key, {"job_id": job.id, "occurrence": latest.isoformat(),
                                                         "missed": len(missed)})
            else:
                result.skipped_missed[s.key] = len(missed)
                self.events("schedule.missed_skipped", s.key, {"missed": len(missed),
                                                               "first": missed[0].isoformat(),
                                                               "last": missed[-1].isoformat()})
        for due in on_time:
            job = self._enqueue(s, due)
            result.enqueued.append(job)
            self.events("schedule.enqueued", s.key, {"job_id": job.id, "occurrence": due.isoformat()})
        self.cursors.set_cursor(s.key, now)

    def _enqueue(self, s: Schedule, due: datetime, catch_up: bool = False, missed_count: int = 0) -> Job:
        payload = dict(s.payload)
        payload.update({"schedule_key": s.key, "occurrence": due.isoformat(), "catch_up": catch_up})
        if catch_up:
            payload["missed_occurrences"] = missed_count
        job = self.queue.enqueue(JobSpec(kind=s.kind, idempotency_key=occurrence_key(s.key, due),
                                         payload=payload, due_at=due))
        # Record the occurrence for the Operations page ("last run"). Optional on the source; a failure here
        # must never undo or block the job that is already queued.
        mark = getattr(self.schedules, "mark_run", None)
        if mark is not None:
            try:
                mark(s.key, due)
            except Exception:  # noqa: BLE001
                pass
        return job

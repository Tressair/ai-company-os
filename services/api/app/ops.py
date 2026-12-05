"""Operations view and founder controls for the 24/7 processes (Milestone 5 integration).

Read side (`status`): run mode, pause, queue counts, recent jobs, schedules with their next run,
worker heartbeats and the same health evaluation the standalone health check uses. Reading never
writes anything (no audit event, no health snapshot).

Write side (founder only, every action audited):
- switch a schedule on or off (schedules ship disabled);
- cancel a job that has not started (a running job is never cut off mid-step: use the pause);
- emergency stop: pause switch on + every queued job cancelled. A running job finishes the step it
  is on, starts no new step or model call, and then follows WORKER_PAUSE_POLICY.

If migration 0006 has not been applied yet (no `jobs` table), the read side says so and the write
side refuses with 409 instead of failing.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from . import control
from .audit import record
from .config import settings
from .job_contract import JobState

RECENT_JOBS = 40


class QueueNotInstalled(RuntimeError):
    pass


def queue_installed(db: Session) -> bool:
    insp = inspect(db.get_bind())
    return insp.has_table("jobs") and insp.has_table("schedules")


def _sf(db: Session):
    """A session factory on the same connection settings as the request's session."""
    from sqlalchemy.orm import sessionmaker
    return sessionmaker(bind=db.get_bind(), expire_on_commit=False)


def _iso(d: datetime | None) -> str | None:
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.isoformat(timespec="seconds")


def _next_run(cron: str, tz: str, now: datetime) -> str | None:
    from .job_scheduler.cron import Cron, CronError
    try:
        return _iso(next(Cron.parse(cron).occurrences(tz, now, now + timedelta(days=366)), None))
    except (CronError, ValueError, KeyError):
        return None


def status(db: Session) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    out: dict[str, Any] = {"run_mode": settings.run_mode, "pause": control.pause_state(db),
                           "queue_installed": queue_installed(db), "checked_at": _iso(now)}
    if not out["queue_installed"]:
        out["note"] = "migration 0006 (jobs, schedules) is not applied to this database yet"
        return out
    from .job_queue import JobRow, ScheduleStore, SqlJobQueue
    from .job_scheduler.health import evaluate
    from .job_scheduler.store import SettingsHeartbeatStore
    sf = _sf(db)
    stats = SqlJobQueue(sf).stats()
    beats = SettingsHeartbeatStore(sf).last_seen()
    report = evaluate(stats, beats, now, out["pause"].get("paused", False))
    out["queue"] = stats
    out["health"] = report.as_dict()
    out["workers"] = [{"id": w, "last_seen": _iso(at), "seconds_ago": report.workers.get(w)}
                      for w, at in sorted(beats.items())]
    store = ScheduleStore(sf)
    out["schedules"] = [{"key": s.key, "kind": s.kind, "cron": s.cron, "tz": s.tz, "enabled": s.enabled,
                         "missed_run_policy": s.missed_run_policy, "last_run_at": _iso(store.last_run_at(s.key)),
                         "next_run_at": _next_run(s.cron, s.tz, now) if s.enabled else None}
                        for s in store.list()]
    rows = db.scalars(select(JobRow).order_by(JobRow.id.desc()).limit(RECENT_JOBS)).all()
    out["jobs"] = [{"id": r.id, "kind": r.kind, "state": r.state, "payload": r.payload,
                    "attempts": r.attempts, "max_attempts": r.max_attempts, "due_at": _iso(r.due_at),
                    "lease_owner": r.lease_owner, "lease_expires_at": _iso(r.lease_expires_at),
                    "last_error": r.last_error, "result": r.result, "created_at": _iso(r.created_at),
                    "finished_at": _iso(r.finished_at)} for r in rows]
    return out


def _require(db: Session) -> None:
    if not queue_installed(db):
        raise QueueNotInstalled("migration 0006 (jobs, schedules) is not applied to this database yet")


def set_schedule(db: Session, key: str, enabled: bool, actor: str) -> dict[str, Any]:
    _require(db)
    from .job_queue import ScheduleStore
    s = ScheduleStore(_sf(db)).enable(key, enabled)  # KeyError for an unknown key
    record(db, actor, "schedule.enabled" if enabled else "schedule.disabled", f"schedule:{key}",
           {"kind": s.kind, "cron": s.cron, "tz": s.tz})
    db.commit()
    return {"key": s.key, "enabled": s.enabled}


def cancel_job(db: Session, job_id: int, actor: str, reason: str = "") -> dict[str, Any]:
    _require(db)
    from .job_queue import SqlJobQueue
    q = SqlJobQueue(_sf(db))
    job = q.get(job_id)
    if job is None:
        raise KeyError(f"job {job_id} not found")
    if job.state != JobState.QUEUED:
        # A leased job is running a step right now; cutting it off would throw that step's work away.
        raise ValueError(f"job {job_id} is {job.state.value}: only queued jobs can be cancelled "
                         "(use the pause switch to stop a running job after its current step)")
    job = q.cancel(job_id, reason or f"cancelled by {actor}")
    record(db, actor, "job.cancelled", f"job:{job_id}", {"kind": job.kind, "reason": reason})
    db.commit()
    return {"id": job.id, "state": job.state.value}


def emergency_stop(db: Session, actor: str, reason: str = "") -> dict[str, Any]:
    """Pause first (so no worker claims anything new), then cancel every queued job."""
    reason = reason or "emergency stop"
    pause = control.set_pause(db, True, reason, actor)
    cancelled: list[int] = []
    if queue_installed(db):
        from .job_queue import JobRow, SqlJobQueue
        q = SqlJobQueue(_sf(db))
        queued = db.scalars(select(JobRow.id).where(JobRow.state == JobState.QUEUED.value)).all()
        db.commit()  # end this read before another connection writes (SQLite would wait on it)
        for jid in queued:
            if q.cancel(jid, reason).state == JobState.CANCELLED:
                cancelled.append(jid)
        running = db.scalars(select(JobRow.id).where(JobRow.state == JobState.LEASED.value)).all()
    else:
        running = []
    record(db, actor, "system.emergency_stop", "system",
           {"reason": reason, "cancelled_jobs": cancelled, "running_jobs": list(running)})
    db.commit()
    return {"pause": pause, "cancelled_jobs": cancelled, "running_jobs": list(running),
            "note": "running jobs finish their current step, start nothing new, then follow WORKER_PAUSE_POLICY"}

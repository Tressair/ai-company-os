"""Operations view and founder controls for the 24/7 processes (Milestone 5 integration).

Read side (`status`): run mode, pause, queue counts, recent jobs, schedules with their next run,
worker heartbeats and the same health evaluation the standalone health check uses. Reading never
writes anything (no audit event, no health snapshot).

Write side (founder only, every action audited):
- switch a schedule on or off (schedules ship disabled);
- switch an event source on or off (phase 5.5; they ship disabled too);
- cancel a job that has not started (a running job is never cut off mid-step: use the pause);
- emergency stop: pause switch on + every queued job cancelled. A running job finishes the step it
  is on, starts no new step or model call, and then follows WORKER_PAUSE_POLICY.

If migration 0006 has not been applied yet (no `jobs` table), the read side says so and the write
side refuses with 409 instead of failing.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import control, policy
from .audit import record
from .config import settings
from .job_contract import JobState
from .models import Agent, AuditLog

RECENT_JOBS = 40


class QueueNotInstalled(RuntimeError):
    pass


def queue_problem(db: Session) -> str | None:
    """What the database is missing for the job queue (migrations 0006 / 0007), or None."""
    from .job_queue import schema_problem
    return schema_problem(db.get_bind())


def queue_installed(db: Session) -> bool:
    return queue_problem(db) is None


_NOT_INSTALLED = "migrations 0006 and 0007 (jobs, schedules) are not applied to this database yet"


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


def agents(db: Session) -> list[dict[str, Any]]:
    """Every agent with its pause state and allowed actions (phase 5.3), for the Operations page."""
    pauses = control.agent_pauses(db)
    return [{"key": a.key, "name": a.name, "status": a.status, "model_provider": a.model_provider,
             "actions": policy.allowed_actions(a), "paused": a.key in pauses, "pause": pauses.get(a.key)}
            for a in db.scalars(select(Agent).order_by(Agent.id))]


def status(db: Session) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    out: dict[str, Any] = {"run_mode": settings.run_mode, "pause": control.pause_state(db),
                           "queue_installed": queue_installed(db), "checked_at": _iso(now)}
    out["agents"] = agents(db)
    if not out["queue_installed"]:
        out["note"] = queue_problem(db) or _NOT_INSTALLED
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
    out["event_sources"] = event_sources(db)
    rows = db.scalars(select(JobRow).order_by(JobRow.id.desc()).limit(RECENT_JOBS)).all()
    out["jobs"] = [{"id": r.id, "kind": r.kind, "state": r.state, "payload": r.payload,
                    "attempts": r.attempts, "max_attempts": r.max_attempts, "due_at": _iso(r.due_at),
                    "lease_owner": r.lease_owner, "lease_expires_at": _iso(r.lease_expires_at),
                    "last_error": r.last_error, "result": r.result, "created_at": _iso(r.created_at),
                    "finished_at": _iso(r.finished_at)} for r in rows]
    return out


def _require(db: Session) -> None:
    if not queue_installed(db):
        raise QueueNotInstalled(queue_problem(db) or _NOT_INSTALLED)


def set_schedule(db: Session, key: str, enabled: bool, actor: str) -> dict[str, Any]:
    _require(db)
    from .job_queue import ScheduleStore
    s = ScheduleStore(_sf(db)).enable(key, enabled)  # KeyError for an unknown key
    record(db, actor, "schedule.enabled" if enabled else "schedule.disabled", f"schedule:{key}",
           {"kind": s.kind, "cron": s.cron, "tz": s.tz})
    db.commit()
    return {"key": s.key, "enabled": s.enabled}


EVENT_SOURCE_INFO = {
    "vault-changed": ("brain.sync", "A note in the Company-Brain vault was added, changed, moved or deleted "
                                    "(after a quiet minute)"),
    "pr-merged": ("review.merged", "A pull request was merged into the default branch: read-only review, no model"),
}


def event_sources(db: Session) -> list[dict[str, Any]]:
    from .job_scheduler.events import SOURCES, SettingsEventStore
    enabled = SettingsEventStore(_sf(db)).enabled()
    out = []
    for key in SOURCES:
        last = db.scalar(select(AuditLog.ts).where(AuditLog.action == "event.enqueued",
                                                   AuditLog.target == f"event_source:{key}")
                         .order_by(AuditLog.id.desc()).limit(1))
        kind, text = EVENT_SOURCE_INFO[key]
        out.append({"key": key, "kind": kind, "description": text, "enabled": enabled.get(key, False),
                    "last_event_at": _iso(last)})
    return out


def set_event_source(db: Session, key: str, enabled: bool, actor: str) -> dict[str, Any]:
    _require(db)
    from .job_scheduler.events import set_enabled
    set_enabled(db, key, enabled)  # KeyError for an unknown source
    record(db, actor, "event_source.enabled" if enabled else "event_source.disabled", f"event_source:{key}", {})
    db.commit()
    return {"key": key, "enabled": enabled}


def cancel_job(db: Session, job_id: int, actor: str, reason: str = "") -> dict[str, Any]:
    _require(db)
    from .job_queue import SqlJobQueue
    q = SqlJobQueue(_sf(db))
    job = q.cancel_queued(job_id, reason or f"cancelled by {actor}")
    if job is None:
        raise ValueError(f"job {job_id}: only queued jobs can be cancelled "
                         "(use the pause switch to stop a running job after its current step)")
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
            if q.cancel_queued(jid, reason) is not None:
                cancelled.append(jid)
        running = db.scalars(select(JobRow.id).where(JobRow.state == JobState.LEASED.value)).all()
    else:
        running = []
    record(db, actor, "system.emergency_stop", "system",
           {"reason": reason, "cancelled_jobs": cancelled, "running_jobs": list(running)})
    db.commit()
    return {"pause": pause, "cancelled_jobs": cancelled, "running_jobs": list(running),
            "note": "running jobs finish their current step, start nothing new, then follow WORKER_PAUSE_POLICY"}

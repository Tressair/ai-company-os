"""Scheduled maintenance jobs the worker runs besides `request.run`. None of them calls a model, so
none of them can spend money.

- brain.sync     re-read the Company-Brain vault (same all-or-nothing sync as `POST /brain/sync`)
- report.daily   count the last 24 hours (requests, QA verdicts, spend, approvals waiting, failures)
                 and write them to the audit log as `report.daily`; nothing is sent anywhere
- review.followup  (phase 5.5, from a `pr.merged` event) file one read-only follow-up review request for
                 the merged pull request. It waits for the founder to look at its plan (review_plan), so
                 no step runs and nothing is spent until the founder starts it. Never twice per PR.

A handler gets a database session and the job payload and returns a result dict. It raises
`SystemJobError` for a problem a retry cannot fix (the job fails without retrying); any other
exception is treated as a crash and retried by the queue.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..audit import record
from ..models import Approval, AuditLog, ModelUsage, Task, utcnow

BRAIN_SYNC = "brain.sync"
REPORT_DAILY = "report.daily"
REVIEW_FOLLOWUP = "review.followup"


class SystemJobError(Exception):
    """Not retryable: the founder has to look at it."""


def brain_sync(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from .. import brain
    result = brain.sync_vault(db, actor, allow_empty=False)  # never clears the index on a schedule
    if result.get("error"):
        raise SystemJobError(f"brain sync refused: {result['error']}")
    return {k: (len(v) if isinstance(v, list) else v) for k, v in result.items()}


def report_daily(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    hours = int(payload.get("hours", 24)) if isinstance(payload, dict) else 24
    since = utcnow() - timedelta(hours=max(1, min(hours, 24 * 7)))
    roots = db.scalars(select(Task).where(Task.kind == "root", Task.created_at >= since)).all()
    by_status: dict[str, int] = {}
    for r in roots:
        by_status[r.status] = by_status.get(r.status, 0) + 1
    verdicts = [(d or {}).get("verdict") for d in db.scalars(select(AuditLog.details).where(
        AuditLog.ts >= since, AuditLog.action == "review.recorded"))]
    spend = float(db.scalar(select(func.coalesce(func.sum(ModelUsage.cost_usd), 0.0)).where(
        ModelUsage.ts >= since)) or 0.0)
    pending = int(db.scalar(select(func.count()).select_from(Approval).where(Approval.status == "pending")) or 0)
    crashes = int(db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.ts >= since, AuditLog.action.in_(("run.crashed", "health.alert")))) or 0)
    report = {"since": since.isoformat(timespec="seconds"), "requests": len(roots), "by_status": by_status,
              "qa_passed": verdicts.count("PASS"), "qa_failed": verdicts.count("FAIL"),
              "spend_usd": round(spend, 4), "approvals_pending": pending, "crashes_and_alerts": crashes}
    record(db, actor, "report.daily", "system", report)
    db.commit()
    return report


def review_followup(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from sqlalchemy.orm import sessionmaker

    from ..job_queue import SqlJobQueue
    from ..models import Project
    from ..orchestrator import Orchestrator
    from .launcher import make_launcher
    number = payload.get("number")
    if not isinstance(number, int) or number < 1:
        raise SystemJobError("review.followup needs a pull request number")
    target = f"pr:{number}"
    done = db.scalar(select(AuditLog).where(AuditLog.action == "review.followup_filed",
                                            AuditLog.target == target).limit(1))
    if done is not None:  # a retried job, or the same PR merged event under another id
        return {"skipped": "already filed", "request": (done.details or {}).get("request")}
    project = db.scalar(select(Project).where(Project.key == str(payload.get("project") or "os")))
    if project is None:
        raise SystemJobError(f"unknown project {payload.get('project')!r}")
    title = str(payload.get("title") or "")[:200]
    text = (f"Follow-up review of merged pull request #{number}: {title}\n\n"
            "READ ONLY: read the change, list risks, missing tests and follow-up work. Change nothing, "
            "push nothing, deploy nothing.")
    orch = Orchestrator(db, launcher=make_launcher(SqlJobQueue(sessionmaker(bind=db.get_bind(),
                                                                             expire_on_commit=False))))
    root = orch.submit_request(project, text, actor=actor, review_plan=True)
    record(db, actor, "review.followup_filed", target, {"request": root.id, "title": title})
    db.commit()
    return {"request": root.id, "number": number}


HANDLERS: dict[str, Callable[[Session, dict[str, Any], str], dict[str, Any]]] = {
    BRAIN_SYNC: brain_sync,
    REPORT_DAILY: report_daily,
    REVIEW_FOLLOWUP: review_followup,
}

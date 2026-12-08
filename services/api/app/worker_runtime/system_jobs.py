"""Scheduled maintenance jobs the worker runs besides `request.run`. None of them calls a model, so
none of them can spend money.

- brain.sync     re-read the Company-Brain vault (same all-or-nothing sync as `POST /brain/sync`)
- report.daily   count the last 24 hours (requests, QA verdicts, spend, approvals waiting, failures)
                 and write them to the audit log as `report.daily`; nothing is sent anywhere
- review.followup  (phase 5.5, from a `pr.merged` event) file one read-only follow-up review request for
                 the merged pull request, parked as an escalation on Approvals (not planned), so nothing
                 is spent until the founder retries it. Never twice per PR. When the event names the merge
                 commit, it first runs the free merge checklist (app/merge_review.py): findings such as a
                 migration or new dependencies become a System alert (`review.flagged`).
- lessons.weekly (phase 5.6) propose one lesson note per department with repeated problems this week, and
                 one decision note per action the founder declined repeatedly; proposals only (app/lessons.py)
- shopify.refresh (phase 7.2) fetch the TRESSAIR store summary (read-only queries, app/shopify.py); skipped while
                 Shopify is not connected. A failure keeps the last good summary and is not retried
- n8n.refresh    (phase 7.3) fetch the TRESSAIR workflows and their last runs from n8n (GET only, app/n8n.py)
- tressair.weekly (phase 7.6) write the week's TRESSAIR note (store, automations, store changes) into the vault
- backup.restore_test (phase 6.1) restore the newest nightly backup into a throwaway PostgreSQL container and
                 check it (app/backups.py); queued by the watchdog once a month. Never touches the live database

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
LESSONS_WEEKLY = "lessons.weekly"
BACKUP_RESTORE_TEST = "backup.restore_test"
SHOPIFY_REFRESH = "shopify.refresh"
N8N_REFRESH = "n8n.refresh"
TRESSAIR_WEEKLY = "tressair.weekly"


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
    try:  # phase 6.4: uptime of the 24/7 parts and disk space, from the watchdog's history
        from ..ops_history import report_line
        report["ops"] = report_line()
    except Exception:  # noqa: BLE001 - the report never fails over this
        pass
    try:  # phase 7.2: the TRESSAIR store (sales, products on sale, low stock); no customer data
        from .. import shopify
        from ..config import settings
        store = shopify.report_section(db, settings)
        if store is not None:
            report["tressair"] = store
    except Exception:  # noqa: BLE001 - the report never fails over this
        pass
    record(db, actor, "report.daily", "system", report)
    db.commit()
    return report


def review_followup(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """Files the follow-up as a request that is NOT launched: it is parked as an escalation on Approvals.
    Retry plans it (one planning call, then it waits for the plan review); Close request drops it. So a
    merged PR never spends anything until the founder says so. Safe to retry: the request carries a
    marker, and a retry finds and finishes the same request instead of filing a second one."""
    from ..models import Project
    from ..orchestrator import Orchestrator
    number = payload.get("number")
    if not isinstance(number, int) or number < 1:
        raise SystemJobError("review.followup needs a pull request number")
    checklist = _merge_checklist(db, payload, actor)
    marker = f"[followup:pr:{number}]"
    root = db.scalar(select(Task).where(Task.kind == "root", Task.description.contains(marker))
                     .order_by(Task.id).limit(1))
    if root is None:
        project = db.scalar(select(Project).where(Project.key == str(payload.get("project") or "os")))
        if project is None:
            raise SystemJobError(f"unknown project {payload.get('project')!r}")
        title = str(payload.get("title") or "")[:200]
        text = (f"Follow-up review of merged pull request #{number}: {title}\n\n"
                "READ ONLY: read the change, list risks, missing tests and follow-up work. Change nothing, "
                "push nothing, deploy nothing.\n\n" + marker)
        orch = Orchestrator(db, launcher=lambda _root_id: None)  # parked, never launched from here
        root = orch.submit_request(project, text, actor=actor, review_plan=True)
    else:
        orch = Orchestrator(db, launcher=lambda _root_id: None)
    if root.status == "todo" and not db.scalar(select(Task.id).where(Task.root_id == root.id,
                                                                     Task.id != root.id).limit(1)):
        orch._block_root(root, f"Follow-up review of merged PR #{number} is ready. Retry plans it (one "
                               "planning call; it then waits for your plan review). Close request drops it.")
        record(db, actor, "review.followup_filed", f"pr:{number}", {"request": root.id})
        db.commit()
        return {"request": root.id, "number": number, **({"checklist": checklist} if checklist else {})}
    return {"skipped": "already filed", "request": root.id, **({"checklist": checklist} if checklist else {})}


def _merge_checklist(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any] | None:
    """The free, read-only merge checklist (app/merge_review.py) when the event carries the merge commit
    (the merge watch sends it; a hand-sent event may not). A checklist problem never stops the follow-up."""
    sha = payload.get("sha")
    if not sha:
        return None
    from ..merge_review import review_merge
    try:
        out = review_merge(db, payload, actor)
        return {"findings": out["findings"], "files_changed": out["files_changed"]}
    except Exception as e:  # noqa: BLE001 - git missing, commit not reachable, ...
        db.rollback()
        msg = f"{type(e).__name__}: {str(e)[:200]}"
        record(db, actor, "review.checklist_failed", f"pr:{payload.get('number')}", {"error": msg})
        db.commit()
        return {"error": msg}


def lessons_weekly(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from ..lessons import propose_weekly
    return propose_weekly(db, actor)


def shopify_refresh(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from .. import shopify
    from ..config import settings
    if not shopify.configured(settings):
        return {"skipped": "Shopify not connected"}
    value = shopify.refresh(db, settings)
    if value.get("error"):
        # The error is already stored with the snapshot; fail the job so Operations shows it.
        raise SystemJobError(f"Shopify refresh failed: {value['error']}")
    return {"products": value["products"]["total"], "low_stock": len(value["low_stock"]["items"]),
            "orders_24h": value["sales"]["last_24h"]["orders"]}


def n8n_refresh(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from .. import n8n
    from ..config import settings
    if not n8n.configured(settings):
        return {"skipped": "n8n not connected"}
    value = n8n.refresh(db, settings)
    if value.get("error"):
        # The error is already stored with the snapshot; fail the job so Operations shows it.
        raise SystemJobError(f"n8n refresh failed: {value['error']}")
    return {**value["counts"], "failures_24h": len(value["failures_24h"])}


def tressair_weekly(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from ..config import settings
    from ..tressair_research import weekly_note
    return weekly_note(db, settings)


def backup_restore_test(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from ..backups import restore_test_job
    return restore_test_job(db, payload, actor)


HANDLERS: dict[str, Callable[[Session, dict[str, Any], str], dict[str, Any]]] = {
    BRAIN_SYNC: brain_sync,
    REPORT_DAILY: report_daily,
    REVIEW_FOLLOWUP: review_followup,
    LESSONS_WEEKLY: lessons_weekly,
    BACKUP_RESTORE_TEST: backup_restore_test,
    SHOPIFY_REFRESH: shopify_refresh,
    N8N_REFRESH: n8n_refresh,
    TRESSAIR_WEEKLY: tressair_weekly,
}

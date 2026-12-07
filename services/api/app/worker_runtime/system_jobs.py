"""Scheduled maintenance jobs the worker runs besides `request.run`. None of them calls a model, so
none of them can spend money.

- brain.sync     re-read the Company-Brain vault (same all-or-nothing sync as `POST /brain/sync`)
- report.daily   count the last 24 hours (requests, QA verdicts, spend, approvals waiting, failures)
                 and write them to the audit log as `report.daily`; nothing is sent anywhere
- review.followup  read-only look at an agent pull request that was merged (phase 5.5, made by the
                 `pr-merged` event trigger): what changed, sensitive paths, code without tests, the
                 request's QA verdict. Written to the audit log as `review.followup`; nothing is
                 posted to GitHub and no model is called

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


# Paths where a merged change deserves the founder's eye even when QA passed.
SENSITIVE_PREFIXES = ("infra/", ".github/", "services/api/migrations/", "docker-compose")
SENSITIVE_FILES = ("app/policy.py", "app/budget.py", "app/control.py", "app/config.py", "app/gitflow.py",
                   ".env", ".env.example")
CODE_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".jsx", ".ps1", ".sh", ".sql")
PR_FIELDS = "number,title,state,mergedAt,baseRefName,headRefName,additions,deletions,changedFiles,files"


def _is_test(path: str) -> bool:
    p = path.lower()
    return "/tests/" in f"/{p}" or "/test_" in f"/{p}" or ".test." in p or ".spec." in p


def _sensitive(path: str) -> bool:
    return path.startswith(SENSITIVE_PREFIXES) or path.endswith(SENSITIVE_FILES)


def qa_verdict(db: Session, root_id: int | None) -> str | None:
    """The last QA verdict recorded on any step of the request (None if there was no review)."""
    if not root_id:
        return None
    ids = [f"task:{i}" for i in db.scalars(select(Task.id).where((Task.root_id == root_id) | (Task.id == root_id)))]
    if not ids:
        return None
    row = db.scalars(select(AuditLog.details).where(AuditLog.action == "review.recorded",
                                                    AuditLog.target.in_(ids)).order_by(AuditLog.id.desc())).first()
    return (row or {}).get("verdict")


def review_followup(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from .. import job_events
    url = str(payload.get("url") or "")
    parsed = job_events.parse_pr_url(url)
    if parsed is None:
        raise SystemJobError(f"not a GitHub pull request URL: {url[:200]!r}")
    repo, number = parsed
    info = job_events.gh_pr_view(url, PR_FIELDS)
    if info is None:  # gh offline or rate-limited: let the queue retry with backoff
        raise RuntimeError(f"could not read {repo}#{number} with gh")
    if str(info.get("state", "")).upper() != "MERGED":
        raise SystemJobError(f"{repo}#{number} is not merged (state {info.get('state')!r})")
    files = [str(f.get("path", "")) for f in (info.get("files") or []) if isinstance(f, dict)]
    code = [p for p in files if p.endswith(CODE_SUFFIXES) and not _is_test(p)]
    tests = [p for p in files if _is_test(p)]
    sensitive = [p for p in files if _sensitive(p)]
    additions, deletions = int(info.get("additions") or 0), int(info.get("deletions") or 0)
    root_id = payload.get("root_id") if isinstance(payload.get("root_id"), int) else None
    verdict = qa_verdict(db, root_id)
    flags = []
    if sensitive:
        flags.append("sensitive_paths")
    if code and not tests:
        flags.append("code_without_tests")
    if additions + deletions > 800 or len(files) > 25:
        flags.append("large_change")
    if verdict != "PASS":
        flags.append("no_qa_pass")
    report = {"repo": repo, "number": number, "url": url, "title": str(info.get("title", ""))[:200],
              "merged_at": info.get("mergedAt"), "base": info.get("baseRefName"), "head": info.get("headRefName"),
              "root_id": root_id, "qa_verdict": verdict, "files_changed": len(files), "additions": additions,
              "deletions": deletions, "tests_changed": len(tests), "sensitive_paths": sensitive[:20],
              "flags": flags, "needs_a_look": bool(flags)}
    record(db, actor, "review.followup", f"pr:{repo}#{number}", report)
    db.commit()
    return report


HANDLERS: dict[str, Callable[[Session, dict[str, Any], str], dict[str, Any]]] = {
    BRAIN_SYNC: brain_sync,
    REPORT_DAILY: report_daily,
    REVIEW_FOLLOWUP: review_followup,
}

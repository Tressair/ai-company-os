"""Totals for the Command Center. Every number is counted from the database; nothing is estimated
except where the name says so (estimated costs come from token counts x published prices)."""
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import budget, control, runner
from .models import Agent, Approval, AuditLog, KnowledgeDoc, ModelUsage, Task

STARTED_AT = datetime.now(timezone.utc)
FAILURE_ACTIONS = ("run.crashed", "brain.write_failed", "task.blocked")


def _utc(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def summary(db: Session, days: int = 7) -> dict:
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)

    # agents
    agents = db.scalars(select(Agent)).all()
    busy_ids = set(db.scalars(select(Task.assignee_agent_id).where(
        Task.status == "in_progress", Task.kind != "root")))
    # tasks (steps) and requests (roots)
    step_status = dict(db.execute(select(Task.status, func.count()).where(Task.kind != "root")
                                  .group_by(Task.status)).all())
    root_status = dict(db.execute(select(Task.status, func.count()).where(Task.kind == "root")
                                  .group_by(Task.status)).all())
    # QA verdicts
    reviews = db.scalars(select(Task.result_summary).where(Task.kind == "review",
                                                           Task.status.in_(("done", "failed")))).all()
    qa = Counter("pass" if r.startswith("PASS") else "fail" if r.startswith("FAIL") else "other" for r in reviews)
    # workflow execution time: request created -> last step finished, for finished requests
    durations = []
    for root in db.scalars(select(Task).where(Task.kind == "root", Task.status.in_(("review", "done")))
                           .order_by(Task.id.desc()).limit(50)):
        last = db.scalar(select(func.max(Task.updated_at)).where(Task.root_id == root.id, Task.id != root.id))
        if last is not None:
            durations.append((_utc(last) - _utc(root.created_at)).total_seconds())
    # API usage
    usage_rows = db.execute(select(ModelUsage.ts, ModelUsage.provider, ModelUsage.input_tokens,
                                   ModelUsage.output_tokens, ModelUsage.cost_usd, ModelUsage.agent_key,
                                   ModelUsage.model, ModelUsage.cache_read_tokens, ModelUsage.cache_write_tokens)
                            .where(ModelUsage.ts >= since)).all()
    # failures and knowledge
    failures = dict(db.execute(select(AuditLog.action, func.count()).where(
        AuditLog.action.in_(FAILURE_ACTIONS), AuditLog.ts >= since).group_by(AuditLog.action)).all())
    kinds = dict(db.execute(select(KnowledgeDoc.kind, func.count()).group_by(KnowledgeDoc.kind)).all())
    statuses = dict(db.execute(select(KnowledgeDoc.status, func.count()).group_by(KnowledgeDoc.status)).all())
    knowledge_updates = db.scalar(select(func.count()).select_from(KnowledgeDoc)
                                  .where(KnowledgeDoc.updated_at >= since)) or 0

    # daily series (UTC days)
    day_keys = [(since + timedelta(days=i)).date().isoformat() for i in range(days)]
    series = {d: {"day": d, "requests": 0, "steps_done": 0, "steps_failed": 0, "cost_usd": 0.0, "calls": 0}
              for d in day_keys}
    for created in db.scalars(select(Task.created_at).where(Task.kind == "root", Task.created_at >= since)):
        k = _utc(created).date().isoformat()
        if k in series:
            series[k]["requests"] += 1
    for status, updated in db.execute(select(Task.status, Task.updated_at).where(
            Task.kind != "root", Task.status.in_(("done", "failed")), Task.updated_at >= since)):
        k = _utc(updated).date().isoformat()
        if k in series:
            series[k]["steps_done" if status == "done" else "steps_failed"] += 1
    by_provider: dict[str, dict] = {}
    by_agent: dict[str, dict] = {}
    by_model: dict[tuple[str, str], dict] = {}
    for ts, provider, tin, tout, cost, agent_key, model, cread, cwrite in usage_rows:
        m = by_model.setdefault((provider, model or ""), {
            "provider": provider, "model": model or "", "calls": 0, "input_tokens": 0, "output_tokens": 0,
            "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.0, "agents": set()})
        m["calls"] += 1
        m["input_tokens"] += tin or 0
        m["output_tokens"] += tout or 0
        m["cache_read_tokens"] += cread or 0
        m["cache_write_tokens"] += cwrite or 0
        m["cost_usd"] += float(cost or 0)
        m["agents"].add(agent_key or "?")
        a = by_agent.setdefault(agent_key or "?", {"agent": agent_key or "?", "calls": 0, "cost_usd": 0.0})
        a["calls"] += 1
        a["cost_usd"] += float(cost or 0)
        k = _utc(ts).date().isoformat()
        if k in series:
            series[k]["cost_usd"] += float(cost or 0)
            series[k]["calls"] += 1
        p = by_provider.setdefault(provider, {"provider": provider, "calls": 0, "input_tokens": 0,
                                              "output_tokens": 0, "cost_usd": 0.0})
        p["calls"] += 1
        p["input_tokens"] += tin or 0
        p["output_tokens"] += tout or 0
        p["cost_usd"] += float(cost or 0)
    for s in series.values():
        s["cost_usd"] = round(s["cost_usd"], 4)
    for p in list(by_provider.values()) + list(by_agent.values()) + list(by_model.values()):
        p["cost_usd"] = round(p["cost_usd"], 4)
    for m in by_model.values():
        m["agents"] = sorted(m["agents"])
    # memory: agent proposals waiting for the founder, verified share
    memory_pending = db.scalar(select(func.count()).select_from(Approval).where(
        Approval.status == "pending", Approval.action_type == "memory_note")) or 0

    spend = budget.summary(db)
    return {
        "generated_at": now.isoformat(),
        "window_days": days,
        "agents": {"total": len(agents), "active": sum(a.status == "active" for a in agents),
                   "busy": len(busy_ids - {None})},
        "requests": {"by_status": root_status, "total": sum(root_status.values())},
        "tasks": {"by_status": step_status, "completed": step_status.get("done", 0),
                  "pending": sum(step_status.get(s, 0) for s in ("todo", "in_progress", "awaiting_approval")),
                  "failed": step_status.get("failed", 0)},
        "approvals_pending": db.scalar(select(func.count()).select_from(Approval)
                                       .where(Approval.status == "pending")) or 0,
        "qa": {"pass": qa["pass"], "fail": qa["fail"]},
        "execution_seconds": {"count": len(durations),
                              "avg": round(sum(durations) / len(durations), 1) if durations else None,
                              "max": round(max(durations), 1) if durations else None},
        "failures": failures,
        "api_usage": {"calls": len(usage_rows), "by_provider": sorted(by_provider.values(), key=lambda p: -p["calls"]),
                      "by_agent": sorted(by_agent.values(), key=lambda a: -a["cost_usd"]),
                      "by_model": sorted(by_model.values(), key=lambda m: (-m["cost_usd"], -m["calls"]))},
        "routing": routing_summary(db, since),
        "costs": {"spent_today_usd": spend["spent_today_usd"], "spent_month_usd": spend["spent_month_usd"],
                  "caps": spend["caps"], "estimated": True},
        "knowledge": {"by_kind": kinds, "by_status": statuses, "updated_in_window": knowledge_updates,
                      "proposals_pending": memory_pending},
        "system": {"api_started_at": STARTED_AT.isoformat(),
                   "uptime_seconds": int((now - STARTED_AT).total_seconds()),
                   "database": db.bind.dialect.name, "paused": control.is_paused(db), "runner": runner.state()},
        "daily": list(series.values()),
    }


def routing_summary(db: Session, since: datetime) -> dict:
    """Phase 5.8: how often the model router (5.7) picked something other than an agent's default, and why."""
    rows = db.scalars(select(AuditLog).where(AuditLog.action == "model.routed", AuditLog.ts >= since)
                      .order_by(AuditLog.id.desc())).all()
    by_route: Counter = Counter()
    by_reason: Counter = Counter()
    for a in rows:
        d = a.details or {}
        by_route[str(d.get("route") or "default (fallback)")] += 1
        by_reason[str(d.get("reason") or "?")[:80]] += 1
    recent = [{"at": _utc(a.ts).isoformat(timespec="seconds"), "agent": a.target.removeprefix("agent:"),
               "route": (a.details or {}).get("route") or "default",
               "model": "/".join(str((a.details or {}).get(k) or "") for k in ("provider", "model_id")).strip("/"),
               "reason": str((a.details or {}).get("reason") or "")[:120], "call": (a.details or {}).get("call")}
              for a in rows[:15]]
    return {"routed": len(rows), "by_route": dict(by_route), "by_reason": dict(by_reason.most_common(8)),
            "recent": recent}


MEMORY_ACTIONS = {
    # action -> daily-series bucket
    "brain.note_written": "written", "knowledge.created": "written",
    "brain.proposal_approved": "approved", "knowledge.status_changed": "changed",  # see _bucket
    "brain.proposal_rejected": "rejected", "brain.proposal_refused": "rejected",
    "brain.synced": "synced", "knowledge.docs_loaded": "synced",
    "brain.sync_failed": "failed", "brain.write_failed": "failed",
    "lessons.proposed": "proposed",
}
BUCKETS = ("written", "proposed", "approved", "rejected", "changed", "synced", "failed")


def _bucket(action: str, details: dict | None) -> str:
    """A status change counts as an approval only when it makes a note verified; a downgrade or a
    no-op request is a plain status change."""
    if action == "knowledge.status_changed":
        d = details or {}
        return "approved" if d.get("new") == "verified" and d.get("old") != "verified" else "changed"
    return MEMORY_ACTIONS[action]
DETAIL_KEYS = ("path", "kind", "status", "from", "to", "old", "new", "title", "reason", "error", "request",
               "department", "scope")


def _summary_of(details: dict) -> str:
    """A short, safe line from an audit entry's details (already redacted when recorded)."""
    parts = []
    for k in DETAIL_KEYS:
        v = (details or {}).get(k)
        if v not in (None, "", [], {}):
            parts.append(f"{k}: {str(v)[:80]}")
    if not parts and details:  # brain.synced keeps counts only
        parts = [f"{k}: {v}" for k, v in details.items() if isinstance(v, (int, float))][:6]
    return " · ".join(parts)[:240]


def memory_activity(db: Session, days: int = 7, limit: int = 30) -> dict:
    """Phase 5.8: what happened to the company memory, from the audit log (brain.*, knowledge.*, lessons.*)."""
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    actions = tuple(MEMORY_ACTIONS)
    counts = dict(db.execute(select(AuditLog.action, func.count()).where(
        AuditLog.action.in_(actions), AuditLog.ts >= since).group_by(AuditLog.action)).all())
    day_keys = [(since + timedelta(days=i)).date().isoformat() for i in range(days)]
    series = {d: {"day": d, **{b: 0 for b in BUCKETS}} for d in day_keys}
    totals = {b: 0 for b in BUCKETS}
    for action, ts, details in db.execute(select(AuditLog.action, AuditLog.ts, AuditLog.details).where(
            AuditLog.action.in_(actions), AuditLog.ts >= since)):
        b = _bucket(action, details)
        totals[b] += 1
        k = _utc(ts).date().isoformat()
        if k in series:
            series[k][b] += 1
    recent = db.scalars(select(AuditLog).where(AuditLog.action.in_(actions), AuditLog.ts >= since)
                        .order_by(AuditLog.id.desc()).limit(limit)).all()
    pending = db.scalar(select(func.count()).select_from(Approval).where(
        Approval.status == "pending", Approval.action_type == "memory_note")) or 0
    return {"generated_at": now.isoformat(), "window_days": days, "totals": totals, "by_action": counts,
            "proposals_pending": pending, "daily": list(series.values()),
            "recent": [{"id": a.id, "at": _utc(a.ts).isoformat(timespec="seconds"), "actor": a.actor,
                        "action": a.action, "bucket": _bucket(a.action, a.details), "target": a.target,
                        "summary": _summary_of(a.details)} for a in recent]}

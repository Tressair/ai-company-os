"""Bridge B1: one list of everything waiting on the founder (docs/research/NICK_SARAEV_INTEGRATION.md).

Today what needs the founder is spread over five places: plans to review (Tasks), approvals and stuck-request
escalations (Approvals), finished requests with a final report (Tasks, "review"), system escalations
(watchdog, health) and store changes held by the gates. This module only READS those places and returns one
list, oldest first, so the founder can batch-review a few times a day instead of watching runs.

Nothing is stored, changed or sent here, and no model is called. Each item links to the page where the
founder decides; deciding still goes through the existing endpoints and their checks.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import escalations
from .models import Approval, StoreChange, Task, as_utc, utcnow

KINDS = ("plan", "approval", "report", "system", "store")
STORE_WAITING = ("pending", "held")
LIMIT_PER_KIND = 100


def _item(kind: str, id_: int, title: str, since, link: str, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "id": id_, "title": (title or "")[:200], "since": as_utc(since).isoformat(),
            "link": link, **extra}


def waiting(db: Session) -> dict[str, Any]:
    now = utcnow()
    items: list[dict[str, Any]] = []

    roots = db.scalars(select(Task).where(Task.kind == "root", Task.status.in_(("plan_review", "review")))
                       .order_by(Task.id).limit(2 * LIMIT_PER_KIND))
    for t in roots:
        kind = "plan" if t.status == "plan_review" else "report"
        items.append(_item(kind, t.id, t.title, t.updated_at or t.created_at, f"/tasks?id={t.id}"))

    approvals = db.scalars(select(Approval).where(Approval.status == "pending").order_by(Approval.id)
                           .limit(LIMIT_PER_KIND))
    for a in approvals:
        if a.expires_at is not None and as_utc(a.expires_at) <= now:
            continue  # the expiry sweep will close it; nothing left to decide
        details = a.details or {}
        title = details.get("title") or details.get("task") or details.get("request") or a.action_type
        items.append(_item("approval", a.id, str(title), a.created_at, "/approvals",
                           action_type=a.action_type, risk=a.risk, task_id=a.task_id))

    for e in escalations.system_escalations(db, limit=LIMIT_PER_KIND):
        items.append({"kind": "system", "id": e["id"], "title": e["action"], "since": e["created_at"],
                      "link": "/approvals", "target": e["target"]})

    store = db.scalars(select(StoreChange).where(StoreChange.status.in_(STORE_WAITING))
                       .order_by(StoreChange.id).limit(LIMIT_PER_KIND))
    for s in store:
        items.append(_item("store", s.id, s.summary or f"{s.kind} change: {s.target}", s.created_at,
                           "/projects", change_kind=s.kind, source=s.source))

    items.sort(key=lambda i: i["since"])
    counts = {k: sum(1 for i in items if i["kind"] == k) for k in KINDS}
    oldest = items[0]["since"] if items else None
    return {"total": len(items), "counts": counts, "oldest": oldest, "items": items}

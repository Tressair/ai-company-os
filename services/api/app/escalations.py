"""System escalations (Milestone 5, phase 5.4): what the founder must read and decide that is not tied to a
request. Blocked requests are escalated as approvals (`escalation` items, see Orchestrator._escalate); this
module covers the system side: repairs the watchdog could not make (`watchdog.escalated`) and health
alerts written by the health check (`health.alert`).

They are read from the audit log, so nothing new is stored except which ones the founder acknowledged
(one settings row, no migration). Acknowledging only hides an item; the audit log keeps everything.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .audit import record
from .models import AuditLog, Setting, as_utc, utcnow

ACTIONS = ("watchdog.escalated", "health.alert")
ACK_KEY = "escalations_acknowledged"
WINDOW = timedelta(days=7)
MAX_ACKS = 500


def _acks(db: Session) -> list[int]:
    row = db.get(Setting, ACK_KEY)
    return list((row.value or {}).get("ids", [])) if row else []


def system_escalations(db: Session, include_acknowledged: bool = False, limit: int = 50) -> list[dict[str, Any]]:
    since = utcnow() - WINDOW
    acks = set(_acks(db))
    rows = db.scalars(select(AuditLog).where(AuditLog.action.in_(ACTIONS), AuditLog.ts >= since)
                      .order_by(AuditLog.id.desc()).limit(limit * 4))
    out = []
    for r in rows:
        if r.id in acks and not include_acknowledged:
            continue
        out.append({"id": r.id, "action": r.action, "target": r.target, "details": r.details,
                    "created_at": as_utc(r.ts).isoformat(), "acknowledged": r.id in acks})
        if len(out) >= limit:
            break
    return out


def acknowledge(db: Session, audit_id: int, actor: str) -> None:
    entry = db.get(AuditLog, audit_id)
    if entry is None or entry.action not in ACTIONS:
        raise KeyError(audit_id)
    ids = [i for i in _acks(db) if i != audit_id] + [audit_id]
    value = {"ids": ids[-MAX_ACKS:]}
    row = db.get(Setting, ACK_KEY)
    if row is None:
        db.add(Setting(key=ACK_KEY, value=value))
    else:
        row.value = value
    record(db, actor, "escalation.acknowledged", f"audit:{audit_id}", {"action": entry.action})
    db.commit()

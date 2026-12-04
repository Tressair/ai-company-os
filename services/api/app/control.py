"""Founder controls: the global pause switch.

While paused, the orchestrator starts no new step and sends no model call. A step that is
already running finishes. New requests are accepted and wait. Unpausing continues them.
"""
from sqlalchemy.orm import Session

from .audit import record
from .models import Setting, utcnow

KEY = "pause"


def pause_state(db: Session) -> dict:
    row = db.get(Setting, KEY)
    return dict(row.value) if row else {"paused": False, "reason": "", "since": None, "by": None}


def is_paused(db: Session) -> bool:
    return bool(pause_state(db).get("paused"))


def set_pause(db: Session, paused: bool, reason: str, actor: str) -> dict:
    value = {"paused": paused, "reason": reason if paused else "",
             "since": utcnow().isoformat() if paused else None, "by": actor}
    row = db.get(Setting, KEY)
    if row is None:
        db.add(Setting(key=KEY, value=value))
    else:
        row.value = value
    record(db, actor, "system.paused" if paused else "system.unpaused", "system", {"reason": reason})
    db.commit()
    return value

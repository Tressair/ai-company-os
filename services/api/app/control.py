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


# ---------- per-agent pause (Milestone 5, phase 5.3) ----------
# Kept in one settings row ({agent_key: {"reason", "since", "by"}}), so no migration is needed.
# A paused agent starts no new step and gets no model call. A step it is already running finishes.
# Other agents keep working on their own steps; a request waits where it needs the paused agent.
AGENT_PAUSES_KEY = "agent_pauses"


def agent_pauses(db: Session) -> dict:
    row = db.get(Setting, AGENT_PAUSES_KEY)
    return dict(row.value) if row and row.value else {}


def is_agent_paused(db: Session, agent_key: str) -> bool:
    return agent_key in agent_pauses(db)


def set_agent_pause(db: Session, agent_key: str, paused: bool, reason: str, actor: str) -> dict:
    """Returns the agent's pause entry ({} when not paused). Commits."""
    pauses = agent_pauses(db)
    if paused:
        pauses[agent_key] = {"reason": reason, "since": utcnow().isoformat(), "by": actor}
    else:
        pauses.pop(agent_key, None)
    row = db.get(Setting, AGENT_PAUSES_KEY)
    if row is None:
        db.add(Setting(key=AGENT_PAUSES_KEY, value=pauses))
    else:
        row.value = pauses  # a new dict, so the JSON column is marked changed
    record(db, actor, "agent.paused" if paused else "agent.resumed", f"agent:{agent_key}",
           {"reason": reason} if paused else {})
    db.commit()
    return pauses.get(agent_key, {})

"""Event-driven workflows (Milestone 5, phase 5.5).

Besides cron schedules, an *event* can now produce a job. Every event goes through the same durable,
idempotent queue: the job's idempotency key is `event:<type>:<event id>`, so the same event delivered
twice (a retry, two watchers, a restart) still gives exactly one job.

Event types and the job each one starts:

    vault.changed  ->  brain.sync        notes in the Company-Brain vault changed since the last sync
                                         (seen by the scheduler; waits until nobody edited for QUIET_S)
    pr.merged      ->  review.followup   a pull request was merged (the scheduler's merge watch in
                                         app/merge_review.py, POST /events/incoming or the CLI); the job
                                         files a read-only follow-up review request and parks it on
                                         Approvals unplanned, so nothing is spent until the founder retries it

Each rule is OFF until the founder switches it on (same as schedules). Rules live in one settings row
(`event_rules`), so no migration is needed. Every event is audited: `event.received` with the job it
started, or with `ignored` and why (rule off, system paused, unknown type).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .audit import record
from .job_contract import JobQueue, JobSpec
from .models import AuditLog, Setting, as_utc

RULES_KEY = "event_rules"
VAULT_CHANGED = "vault.changed"
PR_MERGED = "pr.merged"
REVIEW_FOLLOWUP = "review.followup"
QUIET_S = 120  # a vault change starts a sync only after the notes were left alone this long
MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Rule:
    type: str
    job_kind: str
    description: str


RULES: dict[str, Rule] = {
    VAULT_CHANGED: Rule(VAULT_CHANGED, "brain.sync", "Vault notes changed: read the Company-Brain vault again"),
    PR_MERGED: Rule(PR_MERGED, REVIEW_FOLLOWUP,
                    "Pull request merged (seen by the scheduler's merge watch, or sent by hand): free checklist, then a "
                    "read-only follow-up review parked on Approvals until you retry it"),
}

_ID = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")


class EventError(ValueError):
    """The event itself is wrong (unknown type, bad id): the caller gets a 4xx."""


def _row(db: Session) -> dict[str, Any]:
    row = db.get(Setting, RULES_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def rules(db: Session) -> list[dict[str, Any]]:
    state = _row(db)
    return [{"type": r.type, "job_kind": r.job_kind, "description": r.description,
             "enabled": bool((state.get(r.type) or {}).get("enabled", False)),
             "changed_by": (state.get(r.type) or {}).get("by")} for r in RULES.values()]


def is_enabled(db: Session, type_: str) -> bool:
    return bool((_row(db).get(type_) or {}).get("enabled", False))


def set_rule(db: Session, type_: str, enabled: bool, actor: str) -> dict[str, Any]:
    if type_ not in RULES:
        raise EventError(f"unknown event type {type_!r}")
    state = _row(db)
    state[type_] = {"enabled": bool(enabled), "by": actor}
    row = db.get(Setting, RULES_KEY)
    if row is None:
        db.add(Setting(key=RULES_KEY, value=state))
    else:
        row.value = state
    record(db, actor, "event.rule_changed", f"event:{type_}", {"enabled": bool(enabled)})
    db.commit()
    return next(r for r in rules(db) if r["type"] == type_)


def event_key(type_: str, event_id: str) -> str:
    return f"event:{type_}:{event_id}"


def emit(db: Session, queue: JobQueue, type_: str, event_id: str, payload: dict[str, Any] | None = None,
         actor: str = "system") -> dict[str, Any]:
    """Turn one event into (at most) one job. Returns what happened; never raises for a switched-off rule."""
    from .control import is_paused
    rule = RULES.get(type_)
    if rule is None:
        raise EventError(f"unknown event type {type_!r}")
    event_id = str(event_id).strip()
    if not _ID.match(event_id):
        raise EventError("event id: 1-80 letters, digits or . _ : -")
    payload = dict(payload or {})
    out: dict[str, Any] = {"type": type_, "id": event_id, "job_kind": rule.job_kind}
    if not is_enabled(db, type_):
        out["ignored"] = "rule is off"
    elif is_paused(db):
        out["ignored"] = "system is paused"
    if "ignored" in out:
        record(db, actor, "event.received", f"event:{type_}", {**out, "payload": payload})
        db.commit()
        return out
    db.commit()  # the queue writes in its own session
    job = queue.enqueue(JobSpec(kind=rule.job_kind, idempotency_key=event_key(type_, event_id),
                                payload={**payload, "event": {"type": type_, "id": event_id}},
                                max_attempts=MAX_ATTEMPTS))
    out.update(job_id=job.id, job_state=job.state.value if hasattr(job.state, "value") else str(job.state))
    record(db, actor, "event.received", f"event:{type_}", {**out, "payload": payload})
    db.commit()
    return out


def has_secret(value: Any) -> bool:
    """Checks every string in a payload on its own (a dict's repr would hide NAME_KEY=value lines)."""
    from .audit import looks_secret
    if isinstance(value, str):
        return looks_secret(value)
    if isinstance(value, dict):
        return any(has_secret(k) or has_secret(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(has_secret(v) for v in value)
    return False


def queue_for(db: Session) -> JobQueue:
    """The durable queue on the same database as `db` (API and CLI)."""
    from .job_queue import SqlJobQueue
    return SqlJobQueue(sessionmaker(bind=db.get_bind(), expire_on_commit=False))


# ---------- vault watcher (called by the scheduler every tick) ----------
def vault_changes(db: Session) -> tuple[list[str], float]:
    """Notes edited, added or removed since the index last took them in, and the newest modification time
    among the edited ones (the quiet period applies to edits in progress only)."""
    from . import brain
    from .connections import _vault_files
    from .models import KnowledgeDoc
    files = _vault_files(brain.vault())
    if not files:
        return [], 0.0  # an empty or missing vault never starts a sync (it would be refused anyway)
    last = db.execute(select(AuditLog.ts, AuditLog.details).where(AuditLog.action == "brain.synced")
                      .order_by(AuditLog.id.desc()).limit(1)).first()
    since = as_utc(last[0]).timestamp() if last else 0.0
    # notes the last sync refused (they look like they hold a credential) stay out of the index on
    # purpose; they only count as changed again once edited after that sync
    refused = set(((last[1] or {}).get("refused_paths") or []) if last else [])
    indexed = {p: max(since, as_utc(ts).timestamp() if ts else 0.0) for p, ts in db.execute(
        select(KnowledgeDoc.source_path, KnowledgeDoc.updated_at).where(KnowledgeDoc.source_path.is_not(None))).all()}
    # edited since indexed; new paths (imported or renamed notes keep an old mtime) count whatever their mtime
    changed = sorted(rel for rel, mtime in files.items()
                     if (rel not in indexed and not (rel in refused and mtime <= since + 2))
                     or (rel in indexed and mtime > indexed[rel] + 2))
    removed = sorted(p for p in indexed if p not in files)  # deleted or renamed away: the index is stale
    newest = max((files[r] for r in changed if r in indexed), default=0.0)  # new paths need no quiet wait
    return changed + [f"(removed) {p}" for p in removed], newest


def watch_vault(db: Session, queue: JobQueue, now_ts: float, quiet_s: int = QUIET_S) -> dict[str, Any] | None:
    """One look at the vault. Emits `vault.changed` (one job per distinct set of edits) once the notes
    have been left alone for `quiet_s`; returns None when there is nothing to do or the rule is off."""
    if not is_enabled(db, VAULT_CHANGED):
        return None
    changed, newest = vault_changes(db)
    if not changed or now_ts - newest < quiet_s:
        return None
    fingerprint = hashlib.sha256(f"{newest:.3f}|{'|'.join(changed)}".encode()).hexdigest()[:16]
    return emit(db, queue, VAULT_CHANGED, fingerprint, {"changed": changed[:20], "count": len(changed)},
                actor="scheduler")


def vault_watcher(session_factory: Callable[[], Session], queue: JobQueue,
                  clock: Callable[[], float] | None = None) -> Callable[[], dict[str, Any] | None]:
    import time
    clock = clock or time.time

    def tick() -> dict[str, Any] | None:
        with session_factory() as db:
            return watch_vault(db, queue, clock())
    return tick

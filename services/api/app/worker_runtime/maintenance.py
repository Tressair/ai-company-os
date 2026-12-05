"""Maintenance job kinds the worker can run besides `request.run` (Milestone 5 integration).

Each handler gets a database session and the job payload, does its work without any model call,
and returns a small result dict. A handler that raises makes the job retry (queue backoff).
Kinds only run on a worker whose WORKER_KINDS lists them.
"""
from __future__ import annotations

from typing import Any, Callable

from sqlalchemy.orm import Session


def brain_sync(db: Session, payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from .. import brain
    result = brain.sync_vault(db, actor, allow_empty=bool(payload.get("allow_empty", False)))
    db.commit()
    # counts only: note paths stay out of the queue's result column
    return {k: (len(v) if isinstance(v, list) else v) for k, v in result.items()
            if k in ("added", "updated", "renamed", "removed", "unchanged", "refused", "errors", "aborted")}


HANDLERS: dict[str, Callable[[Session, dict[str, Any], str], dict[str, Any]]] = {
    "brain.sync": brain_sync,
}

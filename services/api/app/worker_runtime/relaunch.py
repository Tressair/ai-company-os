"""Lost-launch sweep (Founder-to-Execution Bridge, design C): a request that should be running but has
no job is queued again, once.

How a launch gets lost: outside queue mode (or on rows from before the Bridge) a request's status is
committed first and the run is queued afterwards. If the API dies or the enqueue fails in between, the
request waits in `todo` / `in_progress` with nothing to run it. Before this sweep only unpausing
(`continue_all`) picked it up.

The scheduler calls the sweeper once per tick. It does nothing while the global pause is on. A request is
relaunched only when all of these hold:
- it is `todo` (waiting to be planned) or `in_progress`, and has been quiet for `QUIET_S`;
- no `request.run` job for it is queued or leased, and no worker or plan edit holds its request lock;
- it has something to run now: planning (Director not paused), a `todo` step whose dependencies are done
  and whose agent is not paused, or every step done (the final report).
A request that only waits for an approval is left alone.

The job's idempotency key is built from the request's last change, so the same state is relaunched at
most once, whichever scheduler finds it: if the relaunched run changes nothing, no second job follows.
Every relaunch is audited as `request.relaunched`.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import control
from ..audit import record
from ..job_contract import JobQueue, JobSpec
from ..models import Task, as_utc
from .launcher import DEFAULT_MAX_ATTEMPTS
from .root_lock import RootLock
from .worker import REQUEST_RUN

QUIET_S = 120  # a request changed this recently may still be launching on its own: wait


def _runnable(root: Task, children: list[Task], paused_agents: dict) -> bool:
    if root.status == "todo":
        return not children and "director" not in paused_agents
    if not children:
        return False
    by_key = {c.step_key: c for c in children}
    if all(c.status == "done" for c in children):
        return True  # the final report is due
    for t in children:
        if t.status == "todo" and all(k in by_key and by_key[k].status == "done" for k in t.depends_on or []):
            if t.assignee is None or t.assignee.key not in paused_agents:
                return True
    return False


def lost_requests(db: Session, live_roots: set[int], lock: RootLock, now: datetime,
                  quiet_s: int = QUIET_S) -> list[tuple[Task, datetime]]:
    """Requests that should run and have no job: [(root, its last change)]."""
    if control.is_paused(db):
        return []
    paused_agents = control.agent_pauses(db)
    out = []
    for root in db.scalars(select(Task).where(Task.kind == "root", Task.status.in_(("todo", "in_progress")))):
        if root.id in live_roots or lock.held_by_other(root.id):
            continue
        children = list(db.scalars(select(Task).where(Task.root_id == root.id, Task.id != root.id)))
        changed = max([as_utc(root.updated_at)] + [as_utc(c.updated_at) for c in children])
        if (now - changed).total_seconds() < quiet_s:
            continue
        if _runnable(root, children, paused_agents):
            out.append((root, changed))
    return out


def _live_roots(session_factory: Callable[[], Session]) -> set[int]:
    from ..job_queue.models import JobRow
    with session_factory() as s:
        payloads = s.scalars(select(JobRow.payload).where(
            JobRow.kind == REQUEST_RUN, JobRow.state.in_(("queued", "leased"))))
        return {int(p["root_id"]) for p in payloads if isinstance(p, dict) and "root_id" in p}


def relaunch_sweeper(session_factory: Callable[[], Session], queue: JobQueue,
                     clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                     quiet_s: int = QUIET_S) -> Callable[[], list[dict[str, Any]]]:
    lock = RootLock(session_factory)

    def sweep() -> list[dict[str, Any]]:
        now = clock()
        live = _live_roots(session_factory)
        done = []
        with session_factory() as db:
            for root, changed in lost_requests(db, live, lock, now, quiet_s):
                key = f"{REQUEST_RUN}:{root.id}:relaunch:{changed.strftime('%Y%m%dT%H%M%S%f')}"
                from ..job_queue.models import JobRow
                if db.scalar(select(JobRow.id).where(JobRow.idempotency_key == key)) is not None:
                    continue  # this exact state was relaunched already and the run changed nothing
                job = queue.enqueue(JobSpec(kind=REQUEST_RUN, idempotency_key=key,
                                            payload={"root_id": root.id}, max_attempts=DEFAULT_MAX_ATTEMPTS))
                record(db, "scheduler", "request.relaunched", f"task:{root.id}",
                       {"job_id": job.id, "status": root.status, "quiet_since": changed.isoformat()})
                done.append({"root_id": root.id, "job_id": job.id})
            db.commit()
        return done

    return sweep


__all__ = ["QUIET_S", "lost_requests", "relaunch_sweeper"]

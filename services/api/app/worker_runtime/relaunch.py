"""Safety net for lost launches (Bridge, section C).

A request that is running (`in_progress`) but has no queued or running `request.run` job, nobody
holding its request lock and a step that could run now was launched and then lost: for example a job
written before the Bridge, or a crash between a commit and an enqueue on an older code path. The
scheduler tick relaunches such a request, audited as `request.relaunched`. It waits a grace period
first (a request that just changed is left alone), respects the global pause and agent pauses, and
gives up after `cap` relaunches: the request goes to `blocked` with an escalation for the founder.

A request that waits for an approval has nothing runnable and is never relaunched.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import control
from ..audit import record
from ..job_contract import JobQueue, JobState
from ..job_queue.models import JobRow
from ..models import Approval, AuditLog, Task, as_utc, utcnow
from .launcher import request_job
from .root_lock import RootLock
from .worker import REQUEST_RUN

GRACE_S = 300  # a request that changed less than 5 minutes ago is left alone
CAP = 2  # relaunches per request before it is blocked for the founder


def runnable(db: Session, root_id: int, paused_agents: dict) -> bool:
    """Would a run of this request do something now? (Mirrors Orchestrator._step without running it.)"""
    children = list(db.scalars(select(Task).where(Task.root_id == root_id, Task.id != root_id)))
    if not children:
        return False
    by_key = {c.step_key: c for c in children}
    for t in children:
        if t.status == "todo" and all(k in by_key and by_key[k].status == "done" for k in t.depends_on):
            if t.assignee is None or t.assignee.key not in paused_agents:
                return True
    return all(c.status == "done" for c in children)  # only the final report is left


def _authorized(db: Session, root: Task) -> bool:
    """A request that went through plan review is relaunched only under an approved plan.start of its
    current revision. (Requests without plan review have no such decision yet; see the spec's single
    approval pathway.)"""
    starts = list(db.scalars(select(Approval).where(Approval.task_id == root.id,
                                                    Approval.action_type == "plan.start")))
    if not starts and root.plan_revision in (None, 1):
        return True
    rev = root.plan_revision or 1
    return any(a.status == "approved" and (a.details or {}).get("plan_revision") == rev for a in starts)


def sweep_lost_launches(db: Session, queue: JobQueue, lock: RootLock, now: datetime | None = None,
                        grace_s: int = GRACE_S, cap: int = CAP) -> dict[str, Any] | None:
    now = now or utcnow()
    if control.is_paused(db):
        return None
    roots = list(db.scalars(select(Task).where(Task.kind == "root", Task.status == "in_progress")))
    if not roots:
        return None
    active = {int((j.payload or {}).get("root_id", -1)) for j in db.scalars(select(JobRow).where(
        JobRow.kind == REQUEST_RUN, JobRow.state.in_((JobState.QUEUED.value, JobState.LEASED.value))))}
    paused_agents = control.agent_pauses(db)
    relaunched, blocked = [], []
    for root in roots:
        if root.id in active or as_utc(root.updated_at) > now - timedelta(seconds=grace_s):
            continue
        if lock.held_by_other(root.id) or not runnable(db, root.id, paused_agents):
            continue
        if not _authorized(db, root):
            continue  # a reviewed request whose current revision was never started: the founder's call
        tries = db.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.action == "request.relaunched", AuditLog.target == f"task:{root.id}")) or 0
        if tries >= cap:
            from ..orchestrator import Orchestrator
            Orchestrator(db, launcher=lambda _rid: None)._block_root(
                root, f"it stopped running and {tries} automatic relaunches did not finish it; "
                      "check the worker, then Resume")
            db.commit()
            blocked.append(root.id)
            continue
        queue.enqueue(request_job(root.id, plan_revision=root.plan_revision or 1))
        record(db, "system:scheduler", "request.relaunched", f"task:{root.id}", {"attempt": tries + 1})
        db.commit()
        relaunched.append(root.id)
    return {"relaunched": relaunched, "blocked": blocked} if relaunched or blocked else None


def relaunch_watcher(session_factory: Callable[[], Session], queue: JobQueue) -> Callable[[], dict | None]:
    lock = RootLock(session_factory)

    def tick() -> dict | None:
        with session_factory() as db:
            return sweep_lost_launches(db, queue, lock)
    return tick

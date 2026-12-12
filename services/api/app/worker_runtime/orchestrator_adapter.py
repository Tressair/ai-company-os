"""The narrow adapter between a worker and the existing Orchestrator.

It runs one request the same way `Orchestrator.run()` does (one `_step` at a time, commit after each
step), with three additions a long-running worker needs:

- before every step it asks `should_stop()` (lease lost, or the global pause switched on), so a
  worker stops *between* steps: the step that is running finishes, no new step starts;
- when the lease was lost during a step, that step's last changes are rolled back instead of
  committed: a worker that no longer owns the job must not write its results;
- on start it recovers steps a killed worker left half-done (status `in_progress`), so the request
  can continue. Re-running a Developer step is safe: gitflow continues the existing `agent/*` branch
  and finds the existing draft pull request instead of opening a second one.

The Orchestrator itself is unchanged; it gets a ReservingMeter so every model call reserves budget.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import control
from ..adapters import get_adapter
from ..audit import record
from ..config import settings
from ..models import Message, Task
from ..orchestrator import ROOT_STOPPED, Orchestrator
from .budget_guard import ReservingMeter

# Outcomes of one run
FINISHED = "finished"            # request is in review / done
BLOCKED = "blocked"              # stopped for the founder (budget, provider account problem, cut-off answer, QA...)
PAUSED = "paused"                # pause switch on: stopped between steps
WAITING = "waiting"              # waiting for an approval (or nothing runnable)
LEASE_LOST = "lease_lost"        # another worker owns the job now: nothing more was written
NOT_FOUND = "not_found"


@dataclass
class RunOutcome:
    status: str
    root_status: str = ""
    detail: str = ""
    steps: int = 0
    recovered: int = 0


def _external_effect(t: Task) -> bool:
    """A step whose call acts outside this system (an n8n workflow trigger)."""
    return (t.action or {}).get("type") == "trigger_workflow" or (
        t.assignee is not None and t.assignee.model_provider == "n8n")


def recover_interrupted(orch: Orchestrator, root: Task, actor: str) -> int:
    """Steps left `in_progress` by a worker that died. The caller holds the request lock, so no
    other worker is running them. Each recovery counts as an attempt, so a step that keeps killing
    its worker stops for the founder instead of spending money in a loop."""
    db = orch.db
    count = 0
    for t in db.scalars(select(Task).where(Task.root_id == root.id, Task.id != root.id,
                                           Task.status == "in_progress").order_by(Task.id)):
        t.attempts += 1
        count += 1
        record(db, actor, "task.recovered", f"task:{t.id}",
               {"root": root.id, "step": t.step_key, "attempt": t.attempts})
        if _external_effect(t):
            # It may already have triggered the workflow before the worker died: never replay it on our own.
            t.status = "failed"
            t.result_summary = ("Interrupted while triggering an n8n workflow: it may have run. Check its "
                                "executions in n8n, then Resume to run it again only if it did not.")
            record(db, actor, "task.effect_uncertain", f"task:{t.id}", {"root": root.id, "step": t.step_key})
            orch._block_root(root, f"'{t.title}' was interrupted while triggering n8n; it may have run.")
        elif t.attempts > settings.max_task_retries:
            t.status = "failed"
            t.result_summary = f"Interrupted {t.attempts} times (worker stopped mid-step)."
            orch._block_root(root, f"'{t.title}' was interrupted {t.attempts} times.")
        else:
            t.status = "todo"
    db.commit()
    return count


def block_reason(db: Session, root_id: int) -> str:
    return db.scalar(select(Message.body).where(
        Message.task_id == root_id, Message.type == "error").order_by(Message.id.desc()).limit(1)) or ""


class OrchestratorRun:
    def __init__(self, db: Session, session_factory, adapter_factory: Callable | None = None,
                 actor: str = "worker", max_steps: int = 200):
        self.db = db
        self.meter = ReservingMeter(db, session_factory)
        adapter = (adapter_factory or get_adapter)(self.meter)
        self.orch = Orchestrator(db, adapter=adapter, launcher=lambda _rid: None)
        self.orch.meter = self.meter  # the orchestrator binds task/request ids on this meter
        self.actor = actor
        self.max_steps = max_steps

    def run(self, root_id: int, still_owned: Callable[[], bool] = lambda: True,
            lease_valid: Callable[[], bool] | None = None) -> RunOutcome:
        """`still_owned()` renews the lease (and the request lock) and says whether this worker still
        owns the job; it is asked before every step. `lease_valid()` renews only the queue lease and
        is asked before a finished step is committed. (No other database write may happen while the
        step's changes are uncommitted: on SQLite that would wait on our own write lock.)"""
        lease_valid = lease_valid or still_owned
        db = self.db
        root = db.get(Task, root_id)
        if root is None or root.kind != "root":
            return RunOutcome(NOT_FOUND, detail=f"request {root_id} not found")
        if not still_owned():
            return RunOutcome(LEASE_LOST)
        recovered = 0
        if root.status not in ROOT_STOPPED:
            recovered = recover_interrupted(self.orch, root, self.actor)
        steps = 0
        try:
            for _ in range(self.max_steps):
                if steps and not still_owned():
                    return RunOutcome(LEASE_LOST, steps=steps, recovered=recovered)
                if control.is_paused(db):
                    break
                progressed = self.orch._step(root_id)
                if not lease_valid():
                    db.rollback()  # we no longer own the job: drop this step's results
                    return RunOutcome(LEASE_LOST, steps=steps, recovered=recovered)
                db.commit()
                self.meter.release_pending()  # a call that failed in this step reported no usage
                steps += 1
                if not progressed:
                    break
            else:
                self.orch._block_root(root, f"step limit ({self.max_steps}) reached")
                db.commit()
        finally:
            db.rollback()  # nothing uncommitted may be left when the reservation is freed
            self.meter.release_pending()
        db.refresh(root)
        return self._classify(root, steps, recovered)

    def _classify(self, root: Task, steps: int, recovered: int) -> RunOutcome:
        db = self.db
        out = RunOutcome("", root_status=root.status, steps=steps, recovered=recovered)
        if root.status in ("review", "done"):
            out.status = FINISHED
        elif root.status in ("blocked", "failed"):
            out.status, out.detail = BLOCKED, block_reason(db, root.id)
        elif control.is_paused(db):
            out.status = PAUSED
        else:
            out.status = WAITING
        return out

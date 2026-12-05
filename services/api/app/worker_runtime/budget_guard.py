"""Budget reservation: several workers can run at once and still never cross a spend cap together.

The single-worker runner relied on running requests one after another. With N workers, two of them
could both pass `Meter.guard()` and then both spend. ReservingMeter closes that gap:

1. guard(): under one lock shared by every worker (a PostgreSQL advisory lock, plus a thread lock for
   workers in the same process), check the caps against everything already committed, *including
   other workers' open reservations*, then commit a `model_usage` row holding the call's worst-case
   cost (provider "reservation"). The lock is released only after that row is committed.
2. record(): replace that reservation row with the real tokens and cost, committed at once.
3. A call that failed before record() frees its reservation (release_pending), exactly as the
   single-worker code records nothing for a failed call.

The cap checks themselves are the unchanged `Meter.guard()` from app/budget.py, run on a separate
database session so they see every worker's committed rows. If a worker is killed between guard()
and record(), its reservation stays counted at the worst-case cost: safe (it can only block spending,
never allow too much) and visible in /usage as provider "reservation".
"""
from __future__ import annotations

import threading
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import pricing
from ..budget import Meter
from ..models import ModelUsage, utcnow

RESERVATION_PROVIDER = "reservation"
ADVISORY_LOCK_KEY = 7_405_001  # arbitrary constant: "AI Company OS budget"
_process_lock = threading.Lock()


@contextmanager
def budget_lock(session: Session):
    """Serialise every budget check + reservation across threads and (on PostgreSQL) processes.
    The advisory lock is transaction-scoped: it is released when the caller commits or rolls back."""
    with _process_lock:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": ADVISORY_LOCK_KEY})
        try:
            yield
        except BaseException:
            session.rollback()
            raise


class ReservingMeter(Meter):
    """Drop-in Meter for workers. `db` is the orchestrator's session (kept for compatibility);
    every usage row is written through its own short sessions from `session_factory`."""

    def __init__(self, db: Session, session_factory):
        super().__init__(db)
        self._sessions = session_factory
        self.pending_id: int | None = None

    def guard(self, model: str, prompt_chars: int, max_output_tokens: int) -> float:
        self.release_pending()  # the previous call never reported usage: it failed
        s = self._sessions()
        try:
            with budget_lock(s):
                check = Meter(s)
                check.bind(self.task_id, self.root_id)
                est = check.guard(model, prompt_chars, max_output_tokens)  # raises BudgetExceeded
                row = ModelUsage(ts=utcnow(), task_id=self.task_id, root_id=self.root_id, agent_key="",
                                 provider=RESERVATION_PROVIDER, model=model, cost_usd=est,
                                 note="reserved: worst-case estimate until the call reports its real cost")
                s.add(row)
                s.commit()  # visible to every other worker before the lock is released
                self.pending_id = row.id
            return est
        finally:
            s.close()

    def record(self, agent_key: str, provider: str, model: str, usage: dict,
               cost: float | None = None, note: str = "") -> float:
        if cost is None:
            cost = pricing.cost_usd(model, usage)
        s = self._sessions()
        try:
            with budget_lock(s):
                row = s.get(ModelUsage, self.pending_id) if self.pending_id is not None else None
                if row is None:  # e.g. Claude Code subscription calls, which have no guard
                    row = ModelUsage(task_id=self.task_id, root_id=self.root_id)
                    s.add(row)
                row.ts = utcnow()
                row.agent_key, row.provider, row.model = agent_key, provider, model
                row.input_tokens = int(usage.get("input_tokens", 0))
                row.output_tokens = int(usage.get("output_tokens", 0))
                row.cache_read_tokens = int(usage.get("cache_read_tokens", 0))
                row.cache_write_tokens = int(usage.get("cache_write_tokens", 0))
                row.cost_usd, row.note = cost, note[:200]
                s.commit()
                self.pending_id = None
            return cost
        finally:
            s.close()

    def release_pending(self) -> None:
        """Free the reservation of a call that failed before reporting its usage."""
        if self.pending_id is None:
            return
        s = self._sessions()
        try:
            with budget_lock(s):
                row = s.get(ModelUsage, self.pending_id)
                if row is not None and row.provider == RESERVATION_PROVIDER:
                    s.delete(row)
                s.commit()
                self.pending_id = None
        finally:
            s.close()

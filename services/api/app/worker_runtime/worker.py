"""The worker loop: claim a `request.run` job, run it through the Orchestrator, report the result.

One job at a time per worker; run several worker processes for parallel requests. What keeps
parallel workers safe:
- the queue lease (one worker per job), renewed by a heartbeat thread while a step runs;
- the request lock (one worker per request, see root_lock.py);
- budget reservation before every model call (see budget_guard.py);
- the global pause: no job is claimed while paused, and a running job stops after its current step.

Job results:
- request finished (review/done) or waiting for an approval -> complete
- request blocked (budget, provider account problem, cut-off answer, refusal, QA, policy...) ->
  fail, NOT retryable: the founder has to act, and a retry would cost the same again
- crash (unexpected exception) -> fail, retryable (the queue retries up to max_attempts)
- pause -> WORKER_PAUSE_POLICY: requeue (default) or cancel
- lease lost (StaleLease) -> stop at once and write nothing more; the new owner continues
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable

from .. import control
from ..audit import record
from ..job_contract import JobQueue, Lease, StaleLease
from . import orchestrator_adapter as oa
from .root_lock import RootLock
from .settings import WorkerSettings

log = logging.getLogger("aico.worker")

REQUEST_RUN = "request.run"


@dataclass
class JobReport:
    """What happened to one claimed job (returned by run_once, for logs and tests)."""
    job_id: int
    action: str            # completed | failed | requeued | cancelled | busy | lease_lost
    outcome: str = ""      # the RunOutcome status, when the request ran
    detail: str = ""
    extra: dict = field(default_factory=dict)


class LeaseKeeper:
    """Holds the current lease and renews it (and the request lock) until stopped."""

    def __init__(self, queue: JobQueue, lease: Lease, lease_seconds: int, every_s: float,
                 on_beat: Callable[[], bool] | None = None, thread: bool = True):
        self.queue = queue
        self._lease = lease
        self.lease_seconds = lease_seconds
        self.every_s = every_s
        self.on_beat = on_beat or (lambda: True)
        self._lock = threading.Lock()
        self._lost = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="aico-heartbeat", daemon=True) if thread else None

    @property
    def lease(self) -> Lease:
        with self._lock:
            return self._lease

    def lost(self) -> bool:
        return self._lost.is_set()

    def beat(self, renew_lock: bool = True) -> bool:
        """Renew the lease (and, unless renew_lock is False, the request lock). False = lost."""
        if self.lost():
            return False
        with self._lock:
            try:
                self._lease = self.queue.heartbeat(self._lease, self.lease_seconds)
            except StaleLease:
                self._lost.set()
                return False
            except Exception:  # a database hiccup: keep the lease until it really expires
                log.exception("heartbeat failed for job %s", self._lease.job.id)
                return True
        if not renew_lock:
            return True
        try:
            kept = self.on_beat()
        except Exception:  # database hiccup: the lock simply expires later if this keeps failing
            log.exception("could not renew the request lock for job %s", self._lease.job.id)
            return True
        if not kept:  # the request lock was taken over: treat like a lost lease
            self._lost.set()
            return False
        return True

    def still_valid(self) -> bool:
        """Does this worker still own the job? Read-only when the queue offers `lease_held` (the
        PostgreSQL/SQLite queue does), otherwise a heartbeat without renewing the request lock."""
        if self.lost():
            return False
        check = getattr(self.queue, "lease_held", None)
        if check is None:
            return self.beat(renew_lock=False)
        try:
            held = check(self.lease)
        except Exception:  # a database hiccup: keep the lease until it really expires
            log.exception("lease check failed for job %s", self.lease.job.id)
            return True
        if not held:
            self._lost.set()
        return held

    def _loop(self) -> None:
        while not self._stop.wait(self.every_s):
            if not self.beat():
                return

    def __enter__(self):
        if self._thread is not None:
            self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


class Worker:
    def __init__(self, queue: JobQueue, session_factory, cfg: WorkerSettings | None = None,
                 adapter_factory: Callable | None = None, root_lock: RootLock | None = None,
                 heartbeat_thread: bool = True, heartbeats=None):
        self.queue = queue
        self.sessions = session_factory
        self.cfg = cfg or WorkerSettings()
        self.cfg.check()
        self.worker_id = self.cfg.worker_id()
        self.actor = f"worker:{self.worker_id}"
        self.adapter_factory = adapter_factory
        self.root_lock = root_lock or RootLock(session_factory)
        self.heartbeat_thread = heartbeat_thread
        # Worker liveness for the health check (SettingsHeartbeatStore); None = not reported.
        self.heartbeats = heartbeats

    def handled_kinds(self) -> list[str]:
        from .system_jobs import HANDLERS
        known = {REQUEST_RUN, *HANDLERS}
        return [k for k in self.cfg.kind_list() if k in known]

    def beat_alive(self) -> None:
        if self.heartbeats is None:
            return
        try:
            self.heartbeats.beat(self.worker_id)
        except Exception:  # a database hiccup must not stop the worker; the health check notices
            log.exception("could not record the worker heartbeat")

    def forget_alive(self) -> None:
        """Clean stop: remove this worker's heartbeat (a killed worker cannot; the health check then
        lists it as gone once a live worker replaces it)."""
        forget = getattr(self.heartbeats, "forget", None)
        if forget is None:
            return
        try:
            forget(self.worker_id)
        except Exception:
            log.exception("could not remove the worker heartbeat")

    # ---------- helpers ----------
    def is_paused(self) -> bool:
        db = self.sessions()
        try:
            return control.is_paused(db)
        finally:
            db.close()

    def _audit(self, action: str, target: str, details: dict) -> None:
        db = self.sessions()
        try:
            record(db, self.actor, action, target, details)
            db.commit()
        except Exception:
            db.rollback()
            log.exception("could not write audit event %s", action)
        finally:
            db.close()

    # ---------- the loop ----------
    def run_once(self) -> JobReport | None:
        """Claim and run at most one job. None = nothing claimed (paused, or queue empty)."""
        if self.is_paused():
            return None  # global pause: nothing new is dispatched
        kinds = self.handled_kinds()
        if not kinds:
            return None
        lease = self.queue.claim(self.worker_id, kinds=kinds, lease_seconds=self.cfg.lease_seconds)
        if lease is None:
            return None
        return self.process(lease)

    def run_forever(self, stop: threading.Event) -> None:
        """Until `stop` is set: run jobs, sleep poll_s when idle. A running job is finished first."""
        log.info("worker %s started (kinds=%s, pause policy=%s)", self.worker_id, self.cfg.kinds,
                 self.cfg.pause_policy)
        while not stop.is_set():
            self.beat_alive()  # also while idle or paused: the health check sees the worker is alive
            try:
                report = self.run_once()
            except Exception:
                log.exception("worker loop error")
                report = None
            if report is None:
                try:
                    self.queue.recover_expired()  # jobs of dead workers become claimable again
                except Exception:
                    log.exception("recover_expired failed")
                stop.wait(self.cfg.poll_s)
        self.forget_alive()
        log.info("worker %s stopped", self.worker_id)

    def process(self, lease: Lease) -> JobReport:
        job = lease.job
        if job.kind != REQUEST_RUN:
            return self.process_system(lease)
        root_id = job.payload.get("root_id") if isinstance(job.payload, dict) else None
        if job.kind != REQUEST_RUN or not isinstance(root_id, int) or isinstance(root_id, bool):
            return self._fail(lease, f"invalid job: kind {job.kind!r}, payload {job.payload!r}", retryable=False)
        owner = f"{self.worker_id}/job-{job.id}"
        if not self.root_lock.acquire(root_id, owner, self.cfg.lease_seconds):
            # another worker is running this request right now; this job runs again shortly
            return self._finish(lease, "busy", lambda l: self.queue.fail(
                l, f"request {root_id} is being run by another worker", retryable=True,
                retry_in_seconds=self.cfg.busy_retry_s))

        stale = self._superseded(job.payload, root_id)
        if stale:
            # The job was bound to a plan revision / approval that no longer holds (the plan was edited
            # or the decision is gone): run nothing; the founder's next Start brings its own job.
            self._audit("job.superseded", f"task:{root_id}", {"job": job.id, "reason": stale})
            report = self._finish(lease, "completed", lambda l: self.queue.complete(
                l, {"outcome": "superseded", "reason": stale}))
            self.root_lock.release(root_id, owner)
            return report

        def renew_lock() -> bool:
            # also tell the health check this worker is alive: a long step (Claude Code may take 15 min)
            # must not look like a dead worker
            self.beat_alive()
            return self.root_lock.acquire(root_id, owner, self.cfg.lease_seconds)

        keeper = LeaseKeeper(self.queue, lease, self.cfg.lease_seconds, self.cfg.heartbeat_every(),
                             on_beat=renew_lock, thread=self.heartbeat_thread)
        db = self.sessions()
        try:
            with keeper:
                try:
                    run = oa.OrchestratorRun(db, self.sessions, self.adapter_factory, actor=self.actor,
                                             max_steps=self.cfg.max_steps)
                    outcome = run.run(root_id, still_owned=keeper.beat,
                                      lease_valid=keeper.still_valid)
                except Exception as e:  # crash: recorded, the job is retried by the queue
                    log.exception("request %s crashed in job %s", root_id, job.id)
                    db.rollback()
                    error = f"{type(e).__name__}: {e}"[:300]
                    self._audit("run.crashed", f"task:{root_id}", {"error": error, "job": job.id})
                    report = self._fail(keeper.lease, error, retryable=True)
                    self.root_lock.release(root_id, owner)
                    return report
            report = self._report(keeper, outcome)
            if report.action != "lease_lost":
                self.root_lock.release(root_id, owner)
            return report
        finally:
            db.close()

    def process_system(self, lease: Lease) -> JobReport:
        """A maintenance job (system_jobs.py): no model call, no request lock. The lease is renewed once
        before the result is written, so a job reclaimed meanwhile writes nothing."""
        from .system_jobs import HANDLERS, SystemJobError
        job = lease.job
        handler = HANDLERS.get(job.kind)
        if handler is None:
            return self._fail(lease, f"no handler for job kind {job.kind!r}", retryable=False)
        db = self.sessions()
        try:
            try:
                result = handler(db, job.payload if isinstance(job.payload, dict) else {}, self.actor)
            except SystemJobError as e:
                db.rollback()
                return self._fail(lease, str(e), retryable=False)
            except Exception as e:
                db.rollback()
                log.exception("job %s (%s) crashed", job.id, job.kind)
                return self._fail(lease, f"{type(e).__name__}: {e}"[:300], retryable=True)
        finally:
            db.close()
        return self._finish(lease, "completed", lambda l: self.queue.complete(l, result))

    def _superseded(self, payload: dict, root_id: int) -> str:
        """Bridge: a job that carries `plan_revision` (and `approval_id`) runs only if the request is still
        on that revision and the approval is still an approved plan.start for it. '' = fine to run."""
        if "plan_revision" not in payload:
            return ""
        from ..models import Approval, Task
        db = self.sessions()
        try:
            root = db.get(Task, root_id)
            if root is None:
                return ""  # the run reports not_found itself
            if (root.plan_revision or 1) != payload["plan_revision"]:
                return f"plan is at revision {root.plan_revision}, job was for {payload['plan_revision']}"
            if "approval_id" in payload:
                a = db.get(Approval, payload["approval_id"])
                if (a is None or a.task_id != root_id or a.action_type != "plan.start" or a.status != "approved"
                        or (a.details or {}).get("plan_revision") != payload["plan_revision"]):
                    why = "the approval this job runs under is gone or no longer approved"
                    # never left in progress with nothing running: back to plan review for a fresh Start
                    from ..orchestrator import Orchestrator
                    Orchestrator(db, launcher=lambda *_a, **_k: None).require_reauthorization(root, why)
                    db.commit()
                    return why
            return ""
        finally:
            db.close()

    # ---------- results ----------
    def _report(self, keeper: LeaseKeeper, out: oa.RunOutcome) -> JobReport:
        lease = keeper.lease
        if out.status == oa.LEASE_LOST or keeper.lost():
            self._audit("job.lease_lost", f"job:{lease.job.id}", {"steps": out.steps})
            return JobReport(lease.job.id, "lease_lost", out.status)
        result = {"outcome": out.status, "root_status": out.root_status, "steps": out.steps,
                  "recovered_steps": out.recovered}
        if out.status in (oa.FINISHED, oa.WAITING):
            return self._finish(lease, "completed", lambda l: self.queue.complete(l, result), out)
        if out.status in (oa.BLOCKED, oa.NOT_FOUND):
            detail = out.detail or out.status
            return self._fail(lease, detail, retryable=False, out=out)
        if out.status == oa.PAUSED:
            if self.cfg.pause_policy == "cancel":
                return self._finish(lease, "cancelled",
                                    lambda l: self.queue.cancel(l.job.id, "paused by the founder"), out)
            return self._finish(lease, "requeued", lambda l: self.queue.fail(
                l, "paused by the founder", retryable=True, retry_in_seconds=self.cfg.pause_retry_s), out)
        return self._fail(lease, f"unexpected outcome {out.status!r}", retryable=True, out=out)

    def _fail(self, lease: Lease, error: str, retryable: bool, out: oa.RunOutcome | None = None) -> JobReport:
        action = "failed" if not retryable else "requeued"
        return self._finish(lease, action, lambda l: self.queue.fail(l, error[:500], retryable=retryable), out,
                            detail=error)

    def _finish(self, lease: Lease, action: str, call: Callable[[Lease], object],
                out: oa.RunOutcome | None = None, detail: str = "") -> JobReport:
        try:
            job = call(lease)
        except StaleLease:  # reclaimed meanwhile: the new owner reports the result
            self._audit("job.lease_lost", f"job:{lease.job.id}", {"while": action})
            return JobReport(lease.job.id, "lease_lost", out.status if out else "", detail)
        self._audit(f"job.{action}", f"job:{lease.job.id}",
                    {"outcome": out.status if out else "", "detail": detail[:300]})
        state = getattr(getattr(job, "state", None), "value", "")
        return JobReport(lease.job.id, action, out.status if out else "", detail, {"state": state})

"""Runs requests in the background so the API answers straight away.

One worker thread, one request at a time: spend caps are checked before each model call, and running
requests one after another means two requests can never both pass a cap check and then both spend.
(Parallel runs come later, with a budget reservation step.)
"""
import logging
import threading
from collections import deque

from .audit import record
from .db import SessionLocal

log = logging.getLogger("aico.runner")

session_factory = SessionLocal  # tests swap this for their own database
_cond = threading.Condition()
_queue: deque[int] = deque()
_current: int | None = None
_thread: threading.Thread | None = None


def launch(root_id: int) -> None:
    """Queue a request to run. Queuing a request that is already waiting does nothing; queuing the
    one that is running makes it run once more afterwards (e.g. an approval arrived meanwhile)."""
    global _thread
    with _cond:
        if root_id not in _queue:
            _queue.append(root_id)
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, name="aico-runner", daemon=True)
            _thread.start()
        _cond.notify()


def state() -> dict:
    with _cond:
        return {"running": _current, "queued": list(_queue)}


def wait_idle(timeout: float = 30.0) -> bool:
    """For tests and shutdown: wait until nothing is running or queued."""
    with _cond:
        return _cond.wait_for(lambda: _current is None and not _queue, timeout=timeout)


def run_one(root_id: int) -> None:
    from .orchestrator import Orchestrator  # late import: orchestrator imports a lot
    db = session_factory()
    try:
        Orchestrator(db).run(root_id)
    except Exception as e:  # a crash must not kill the worker; it is recorded for the founder
        log.exception("request %s crashed", root_id)
        db.rollback()
        try:
            record(db, "system", "run.crashed", f"task:{root_id}", {"error": f"{type(e).__name__}: {e}"[:300]})
            db.commit()
        except Exception:
            db.rollback()
            log.exception("could not record the crash of request %s", root_id)
    finally:
        db.close()


def _worker() -> None:
    global _current
    while True:
        with _cond:
            if not _queue:
                _cond.wait(timeout=60)
                if not _queue:
                    continue
            _current = _queue.popleft()
        try:
            run_one(_current)
        finally:
            with _cond:
                _current = None
                _cond.notify_all()

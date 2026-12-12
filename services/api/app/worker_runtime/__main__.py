"""Standalone worker: `python -m app.worker_runtime [--once] [--check]` (run from services/api).

It needs a JobQueue. Set WORKER_QUEUE_FACTORY to "module:function" (the PostgreSQL queue from
lane 1, wired in the integration PR). Ctrl+C / SIGTERM stops the worker after the current job;
a second Ctrl+C stops it at once (the job's lease then expires and another worker continues it).
"""
from __future__ import annotations

import argparse
import importlib
import logging
import signal
import sys
import threading

from .settings import WorkerSettings


def load_queue(path: str):
    if not path or ":" not in path:
        raise SystemExit("WORKER_QUEUE_FACTORY is not set (expected 'module:function' returning a JobQueue). "
                         "The PostgreSQL queue arrives with Milestone 5 lane 1.")
    module, _, func = path.partition(":")
    try:
        factory = getattr(importlib.import_module(module), func)
    except (ImportError, AttributeError) as e:
        raise SystemExit(f"WORKER_QUEUE_FACTORY {path!r} could not be loaded: {e}") from None
    return factory()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.worker_runtime", description="AI Company OS worker")
    parser.add_argument("--once", action="store_true", help="run at most one job, then exit")
    parser.add_argument("--check", action="store_true", help="check the settings and the queue, then exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    cfg = WorkerSettings()
    try:
        cfg.check()
    except ValueError as e:
        print(f"invalid worker settings: {e}", file=sys.stderr)
        return 2
    from ..db import wait_for_database
    if not wait_for_database(log=logging.getLogger("aico.worker")):
        print("worker not started: the database did not answer within 300 s", file=sys.stderr)
        return 1
    queue = load_queue(cfg.queue_factory)
    problem = getattr(queue, "schema_problem", lambda: None)()
    if problem:  # not migrated yet: a clear message and exit 2, instead of failing on every loop
        print(f"worker not started: {problem}: run `uv run alembic upgrade head` in services/api",
              file=sys.stderr)
        return 2
    from ..db import SessionLocal
    from .worker import Worker
    from ..job_scheduler.store import SettingsHeartbeatStore
    worker = Worker(queue, SessionLocal, cfg, heartbeats=SettingsHeartbeatStore(SessionLocal))
    if args.check:
        print(f"worker {worker.worker_id}: settings ok, queue stats {queue.stats()}, paused={worker.is_paused()}")
        return 0
    if args.once:
        report = worker.run_once()
        print(report or "nothing to do")
        return 0

    stop = threading.Event()

    def on_signal(signum, _frame):
        if stop.is_set():
            raise KeyboardInterrupt
        logging.getLogger("aico.worker").info("stopping after the current job (signal %s)", signum)
        stop.set()

    signal.signal(signal.SIGINT, on_signal)
    for name in ("SIGTERM", "SIGBREAK"):  # SIGBREAK: Ctrl+Break on Windows (a clean stop from a script)
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), on_signal)
    worker.run_forever(stop)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

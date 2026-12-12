"""Scheduler process: `uv run python -m app.job_scheduler` (from services/api).

    --once           run one tick and exit (prints the result as JSON)
    --interval 60    seconds between ticks (default 60)
    --check          only validate the enabled/disabled schedules' cron expressions, enqueue nothing

Stops cleanly on Ctrl+C / SIGTERM. Exit code 2 if the queue (Milestone 5 lane 1) is not available.
"""
from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading

from .cron import Cron, CronError

log = logging.getLogger("aico.scheduler")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.job_scheduler")
    p.add_argument("--once", action="store_true")
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--check", action="store_true", help="validate the default schedules and exit")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    if a.check:
        from .store import DEFAULT_SCHEDULES
        bad = 0
        for s in DEFAULT_SCHEDULES:
            try:
                Cron.parse(s.cron)
                print(f"ok   {s.key:24} {s.cron:15} {s.tz:15} enabled={s.enabled} missed={s.missed_run_policy}")
            except CronError as e:
                bad += 1
                print(f"BAD  {s.key}: {e}")
        return 1 if bad else 0

    from ..db import wait_for_database
    if not wait_for_database(log=log):
        print("scheduler not started: the database did not answer within 300 s", file=sys.stderr)
        return 1
    from .scheduler import Scheduler
    from .wiring import QueueNotAvailable, audit_events, load_runtime
    try:
        rt = load_runtime(need_schedules=True)
    except QueueNotAvailable as e:
        print(f"scheduler not started: {e}", file=sys.stderr)
        return 2
    from ..job_queue import ensure_default_schedules
    created = ensure_default_schedules(rt.session_factory)  # created disabled; the founder turns them on
    if created:
        log.info("default schedules created (disabled): %s", ", ".join(created))
    sched = Scheduler(rt.queue, rt.schedules, rt.cursors, rt.is_paused, audit_events(rt.session_factory))
    from ..events import vault_watcher
    watch = vault_watcher(rt.session_factory, rt.queue)  # phase 5.5: vault.changed -> brain.sync (rule off by default)
    from ..merge_review import merge_watcher
    merges = merge_watcher(rt.session_factory, rt.queue)  # new merges on main -> pr.merged (same rule switch)
    from ..worker_runtime.relaunch import relaunch_watcher
    lost = relaunch_watcher(rt.session_factory, rt.queue)  # Bridge C: running requests whose job was lost

    if a.once:
        print(json.dumps(sched.tick().as_dict(), indent=2))
        return 0

    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):  # SIGBREAK: Ctrl+Break on Windows
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    log.info("scheduler started (tick every %ss)", a.interval)
    while not stop.is_set():
        try:
            r = sched.tick()
            if r.enqueued or r.errors or r.skipped_missed:
                log.info("tick %s", json.dumps(r.as_dict()))
            ev = watch()
            if ev:
                log.info("event %s", json.dumps(ev))
        except Exception:  # keep running: a database blip must not kill the 24/7 process
            log.exception("tick failed; retrying next interval")
        try:  # separate, like the merge watch below
            rl = lost()
            if rl:
                log.info("relaunch %s", json.dumps(rl))
        except Exception:
            log.exception("relaunch sweep failed; retrying next interval")
        try:  # separate: a git or network problem must never stop the schedules or the vault watcher
            mw = merges()
            if mw:
                log.info("merge watch %s", json.dumps(mw))
        except Exception:
            log.exception("merge watch failed; retrying next interval")
        stop.wait(a.interval)
    log.info("scheduler stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())

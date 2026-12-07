"""Milestone 5, lane 3: scheduling and health for the 24/7 processes.

- cron.py       5-field cron evaluated in each schedule's time zone (standard library only)
- scheduler.py  enabled schedules -> one queued job per occurrence (occurrence_key), missed-run policy,
                never while the global pause is on
- health.py     worker heartbeat staleness and queue growth -> alert (audit event + JSON, exit code)
- drill.py      checks used by the PostgreSQL restore drill (infra/milestone5/)
- events.py     event-driven jobs (phase 5.5): vault changed -> brain.sync, PR merged -> review.merged
- store.py      schedule / cursor / heartbeat interfaces and the default (disabled) schedules
- wiring.py     connects everything to the real database and Lane 1's queue

Entry points: `python -m app.job_scheduler` and `python -m app.job_scheduler.health`.
See docs/milestone-5-operations.md.
"""
from .cron import Cron, CronError
from .scheduler import Scheduler, TickResult
from .store import DEFAULT_SCHEDULES

# health.py is not imported here so `python -m app.job_scheduler.health` runs without a double import.
__all__ = ["Cron", "CronError", "DEFAULT_SCHEDULES", "Scheduler", "TickResult"]

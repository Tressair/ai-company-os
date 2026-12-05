"""Checks for the PostgreSQL restore drill (driven by infra/milestone5/restore-drill.sh / .ps1).

The drill proves that after a backup and a restore:
- the schedules are all still there, unchanged;
- a job that had SUCCEEDED is still SUCCEEDED, and the scheduler re-enqueueing the same occurrence gets
  that same job back (so the work is not done again);
- a job that was QUEUED is still QUEUED (it will run after the restore);
- the scheduler cursors are back where they were.

    python -m app.job_scheduler.drill seed   --database-url <throwaway db> --manifest drill.json
    (backup, wipe, restore)
    python -m app.job_scheduler.drill verify --database-url <throwaway db> --manifest drill.json

Safety: it refuses any database whose name does not contain "drill" or "test", so it can never write
drill jobs into the live database.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

from ..job_contract import JobSpec, JobState, occurrence_key

DRILL_SCHEDULE = "restore-drill"


def _sched_view(source) -> list[dict[str, Any]]:
    if source is None:
        return []
    return sorted(({"key": s.key, "kind": s.kind, "cron": s.cron, "tz": s.tz, "enabled": s.enabled,
                    "missed_run_policy": s.missed_run_policy} for s in source.list_schedules()),
                  key=lambda d: d["key"])


def seed(queue, schedules, cursors, now: datetime | None = None) -> dict[str, Any]:
    """Put known state in the database and describe it in a manifest."""
    now = (now or datetime.now(timezone.utc)).replace(second=0, microsecond=0)
    done_at = now - timedelta(hours=1)
    done_key = occurrence_key(DRILL_SCHEDULE, done_at)
    queue.enqueue(JobSpec(kind="drill.noop", idempotency_key=done_key, due_at=done_at,
                          payload={"schedule_key": DRILL_SCHEDULE, "occurrence": done_at.isoformat()}))
    lease = queue.claim("restore-drill", kinds=["drill.noop"])
    if lease is None or lease.job.idempotency_key != done_key:
        raise RuntimeError("drill could not claim its own seed job (is another worker running on this db?)")
    done = queue.complete(lease, {"drill": True})
    waiting_at = now + timedelta(days=1)
    waiting = queue.enqueue(JobSpec(kind="drill.noop", idempotency_key=occurrence_key(DRILL_SCHEDULE, waiting_at),
                                    due_at=waiting_at, payload={"schedule_key": DRILL_SCHEDULE}))
    cursors.set_cursor(DRILL_SCHEDULE, now)
    return {"seeded_at": now.isoformat(),
            "succeeded": {"id": done.id, "key": done_key, "due_at": done_at.isoformat()},
            "queued": {"id": waiting.id, "key": waiting.idempotency_key, "due_at": waiting_at.isoformat()},
            "cursor": now.isoformat(), "schedules": _sched_view(schedules), "stats": queue.stats()}


def verify(queue, schedules, cursors, manifest: dict[str, Any]) -> list[str]:
    """Empty list = the restore kept everything. Otherwise one line per problem."""
    problems: list[str] = []
    s = manifest["succeeded"]
    job = queue.get(s["id"])
    if job is None or job.state != JobState.SUCCEEDED:
        problems.append(f"succeeded job {s['id']} is {job.state.value if job else 'missing'} after restore")
    again = queue.enqueue(JobSpec(kind="drill.noop", idempotency_key=s["key"],
                                  due_at=datetime.fromisoformat(s["due_at"])))
    if again.id != s["id"] or again.state != JobState.SUCCEEDED:
        problems.append(f"re-enqueue of {s['key']} gave job {again.id} ({again.state.value}): work would be redone")
    q = manifest["queued"]
    job = queue.get(q["id"])
    if job is None or job.state != JobState.QUEUED:
        problems.append(f"queued job {q['id']} is {job.state.value if job else 'missing'} after restore")
    cur = cursors.get_cursor(DRILL_SCHEDULE)
    if cur is None or cur != datetime.fromisoformat(manifest["cursor"]):
        problems.append(f"scheduler cursor is {cur} after restore, expected {manifest['cursor']}")
    after = _sched_view(schedules)
    if after != manifest["schedules"]:
        problems.append(f"schedules changed: before {manifest['schedules']} after {after}")
    return problems


def _guard(url: str) -> None:
    from sqlalchemy.engine import make_url
    name = (make_url(url).database or "").lower()
    if "drill" not in name and "test" not in name:
        raise SystemExit(f"refusing to run the drill on database {name!r}: its name must contain 'drill' or 'test'")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.job_scheduler.drill")
    p.add_argument("step", choices=["seed", "verify"])
    p.add_argument("--database-url", required=True)
    p.add_argument("--manifest", required=True)
    a = p.parse_args(argv)
    _guard(a.database_url)
    from .wiring import QueueNotAvailable, load_runtime
    try:
        rt = load_runtime(a.database_url)
    except QueueNotAvailable as e:
        print(f"drill not run: {e}", file=sys.stderr)
        return 2
    try:
        from ..job_queue import build_schedule_source  # type: ignore[attr-defined]
        sched = build_schedule_source(rt.session_factory)
    except (ImportError, AttributeError):
        sched = None
    if a.step == "seed":
        from ..db import Base
        from .. import models  # noqa: F401  (registers the tables)
        Base.metadata.create_all(rt.session_factory.kw["bind"])
        manifest = seed(rt.queue, sched, rt.cursors)
        with open(a.manifest, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        print(f"seeded: {json.dumps(manifest)}")
        return 0
    with open(a.manifest, encoding="utf-8") as f:
        manifest = json.load(f)
    problems = verify(rt.queue, sched, rt.cursors, manifest)
    for line in problems:
        print(f"FAIL {line}")
    print("restore drill PASSED" if not problems else f"restore drill FAILED ({len(problems)} problems)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())

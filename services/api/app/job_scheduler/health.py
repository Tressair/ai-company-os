"""Health check for the 24/7 processes: are workers alive, is the queue draining?

Run it standalone (exit code 0 = healthy, 1 = alert raised, 2 = the check itself could not run):

    uv run python -m app.job_scheduler.health            # prints JSON, writes alerts to the audit log
    uv run python -m app.job_scheduler.health --stdout-only

Alerts:
- worker.stale   a worker's last heartbeat is older than `worker_stale_s`. A heartbeat older than
                 `worker_gone_s` while another worker is alive is listed under `gone` instead: that worker
                 was replaced (for example killed and restarted under a new process id), so it is not an alert.
- worker.none    jobs are waiting and no worker has ever sent a heartbeat
- queue.stuck    the oldest due queued job has waited longer than `queue_max_age_s`
- job.held_too_long  one worker has held a job longer than `job_max_leased_s` since claiming it. The
                 worker's lease thread keeps the lease and its liveness heartbeat fresh even while a step
                 hangs, so this is the alert that catches a hung step. Raised even while paused (a paused
                 worker still finishes its current step, so a step that never ends is still a problem).
- queue.backlog  more than `queue_max_queued` jobs are queued
- queue.growing  the queued count rose by at least `queue_growth_min` since the previous check

While the global pause is on, workers dispatch nothing by design, so the queue alerts are not raised
(the report still shows the numbers and `paused: true`). Worker heartbeats are still checked.

Where alerts go is pluggable (`AlertSink`). Today: stdout and the audit log (`health.alert`).
Push or email is a founder decision (docs/milestone-5-operations.md) and is not built.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from .store import HeartbeatSource

SNAPSHOT_KEY = "health.last_snapshot"
_URL_PASSWORD = re.compile(r"(://[^:/@\s]+:)[^@\s]+@")


@dataclass(frozen=True)
class Thresholds:
    worker_stale_s: int = 180
    queue_max_age_s: int = 900
    queue_max_queued: int = 50
    queue_growth_min: int = 10
    worker_gone_s: int = 900   # stale this long while another worker is alive -> "gone", not an alert
    # longer than any step should take: Claude Code (15 min) or a model call with retries (~30 min)
    job_max_leased_s: int = 2700


@dataclass
class HealthReport:
    ok: bool
    checked_at: datetime
    paused: bool
    alerts: list[dict[str, Any]] = field(default_factory=list)
    queue: dict[str, int] = field(default_factory=dict)
    workers: dict[str, float] = field(default_factory=dict)   # worker_id -> seconds since heartbeat
    gone: list[str] = field(default_factory=list)  # replaced workers whose old heartbeat is ignored

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "checked_at": self.checked_at.isoformat(), "paused": self.paused,
                "alerts": self.alerts, "queue": self.queue, "workers": self.workers, "gone": self.gone}


def evaluate(stats: dict[str, int], heartbeats: dict[str, datetime], now: datetime, paused: bool,
             previous_queued: int | None = None, thresholds: Thresholds = Thresholds()) -> HealthReport:
    """Pure function: numbers in, report out. Easy to test, no I/O."""
    t = thresholds
    alerts: list[dict[str, Any]] = []
    ages = {w: round((now - at).total_seconds(), 1) for w, at in sorted(heartbeats.items())}
    someone_alive = any(age <= t.worker_stale_s for age in ages.values())
    gone: list[str] = []
    for w, age in ages.items():
        if age > t.worker_gone_s and someone_alive:
            gone.append(w)  # replaced by a live worker: report it, do not alert forever
        elif age > t.worker_stale_s:
            alerts.append({"code": "worker.stale", "worker": w, "seconds_since_heartbeat": age,
                           "limit_s": t.worker_stale_s})
    queued = int(stats.get("queued", 0))
    oldest = int(stats.get("oldest_queued_s", 0) or 0)
    if not heartbeats and queued > 0:
        alerts.append({"code": "worker.none", "queued": queued})
    held = int(stats.get("oldest_leased_s", 0) or 0)
    if held > t.job_max_leased_s:
        alerts.append({"code": "job.held_too_long", "oldest_leased_s": held, "limit_s": t.job_max_leased_s})
    if not paused:
        if oldest > t.queue_max_age_s:
            alerts.append({"code": "queue.stuck", "oldest_queued_s": oldest, "limit_s": t.queue_max_age_s})
        if queued > t.queue_max_queued:
            alerts.append({"code": "queue.backlog", "queued": queued, "limit": t.queue_max_queued})
        if previous_queued is not None and queued - previous_queued >= t.queue_growth_min:
            alerts.append({"code": "queue.growing", "queued": queued, "previous": previous_queued,
                           "limit": t.queue_growth_min})
    return HealthReport(ok=not alerts, checked_at=now, paused=paused, alerts=alerts,
                        queue={k: int(v or 0) for k, v in stats.items()}, workers=ages, gone=gone)


# ---- alert destinations -------------------------------------------------------------------------

class AlertSink(Protocol):
    def send(self, report: HealthReport) -> None: ...


class StdoutSink:
    def __init__(self, stream=None):
        self.stream = stream or sys.stdout

    def send(self, report: HealthReport) -> None:
        print(json.dumps(report.as_dict(), indent=2), file=self.stream)


class AuditSink:
    """Writes one `health.alert` audit event per unhealthy check (nothing when healthy)."""

    def __init__(self, session_factory: Callable):
        self._sf = session_factory

    def send(self, report: HealthReport) -> None:
        if report.ok:
            return
        from ..audit import record
        with self._sf() as db:
            record(db, "health-check", "health.alert", "system",
                   {"alerts": report.alerts, "queue": report.queue, "paused": report.paused})
            db.commit()


class MultiSink:
    def __init__(self, *sinks: AlertSink):
        self.sinks = sinks

    def send(self, report: HealthReport) -> None:
        for s in self.sinks:
            s.send(report)


# ---- running against the real database ----------------------------------------------------------

class StatsSource(Protocol):
    def stats(self) -> dict[str, int]: ...


def run_check(queue: StatsSource, heartbeats: HeartbeatSource, is_paused: Callable[[], bool],
              snapshot_get: Callable[[], int | None], snapshot_set: Callable[[int], None],
              sink: AlertSink, now: datetime | None = None, thresholds: Thresholds = Thresholds()) -> HealthReport:
    now = now or datetime.now(timezone.utc)
    stats = queue.stats()
    report = evaluate(stats, heartbeats.last_seen(), now, is_paused(), snapshot_get(), thresholds)
    snapshot_set(int(stats.get("queued", 0)))
    sink.send(report)
    return report


def health_payload(report: HealthReport) -> dict[str, Any]:
    """What a `GET /health/ops` endpoint returns (wired into main.py by the integration PR)."""
    return report.as_dict()


def _settings_snapshot(session_factory):
    from ..models import Setting

    def get() -> int | None:
        with session_factory() as db:
            row = db.get(Setting, SNAPSHOT_KEY)
            return int(row.value["queued"]) if row and "queued" in row.value else None

    def put(queued: int) -> None:
        with session_factory() as db:
            row = db.get(Setting, SNAPSHOT_KEY)
            value = {"queued": queued, "at": datetime.now(timezone.utc).isoformat()}
            if row is None:
                db.add(Setting(key=SNAPSHOT_KEY, value=value))
            else:
                row.value = value
            db.commit()
    return get, put


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.job_scheduler.health", description=__doc__.split("\n")[0])
    p.add_argument("--stdout-only", action="store_true", help="do not write the alert to the audit log")
    p.add_argument("--worker-stale-s", type=int, default=Thresholds.worker_stale_s)
    p.add_argument("--queue-max-age-s", type=int, default=Thresholds.queue_max_age_s)
    p.add_argument("--queue-max-queued", type=int, default=Thresholds.queue_max_queued)
    p.add_argument("--queue-growth-min", type=int, default=Thresholds.queue_growth_min)
    p.add_argument("--worker-gone-s", type=int, default=Thresholds.worker_gone_s)
    p.add_argument("--job-max-leased-s", type=int, default=Thresholds.job_max_leased_s)
    a = p.parse_args(argv)
    th = Thresholds(a.worker_stale_s, a.queue_max_age_s, a.queue_max_queued, a.queue_growth_min, a.worker_gone_s,
                    a.job_max_leased_s)
    try:
        from .wiring import load_runtime
        rt = load_runtime()
        get, put = _settings_snapshot(rt.session_factory)
        sink: AlertSink = StdoutSink() if a.stdout_only else MultiSink(StdoutSink(), AuditSink(rt.session_factory))
        report = run_check(rt.queue, rt.heartbeats, rt.is_paused, get, put, sink, thresholds=th)
    except Exception as e:  # the check itself failed: that is also something to alert on
        from ..audit import redact
        msg = _URL_PASSWORD.sub(r"\1***@", redact(f"{type(e).__name__}: {e}"))
        print(json.dumps({"ok": False, "error": f"health check could not run: {msg}"}))
        return 2
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())

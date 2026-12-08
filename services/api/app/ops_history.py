"""Health history, disk space and log size (Milestone 6, phase 6.4).

`/ops` only ever showed "now". The watchdog already looks at every part every 5 minutes, so it now also
writes one line per look to `logs/health-history.jsonl` (kept 30 days, a few hundred KB):

    {"t": "...", "postgres": true, "api": true, "worker": true, "scheduler": true, "disk_free_gb": 120.4}

From that file `summary()` gives the uptime of each part over the last 24 hours and 7 days, which the
Operations page and the daily report show. A file, not a table: it must keep working while PostgreSQL is
down (that is exactly when it matters), and it needs no migration.

Also here:
- `disk()`: free space on the drive that holds the project (database dumps, logs, the vault). Below
  `DISK_LOW_GB` it is a `disk.low` alert, and the watchdog tells the founder once.
- `rotate_logs()`: the API, worker and scheduler keep their log open for days. Since 2026-12-08 each runs
  under `app/log_writer.py`, which rolls its own log over at `LOG_MAX_MB`; this is the backstop for any other
  log: the watchdog copies a log above `LOG_MAX_MB` to `<name>.log.1` and empties the original, but only when
  it can open it for writing first (a locked log is skipped and reported). Older copies beyond `.3` go.
"""
from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT

log = logging.getLogger(__name__)
LOG_DIR = PROJECT_ROOT / "logs"
HISTORY = LOG_DIR / "health-history.jsonl"
KEEP = timedelta(days=30)
PARTS = ("postgres", "api", "worker", "scheduler")
DISK_LOW_GB = 5.0
LOG_MAX_MB = 20
LOG_COPIES = 3
LOG_ALERT_MB = 200  # a log this big was not rotated (for example the file is locked): say so


def sample(obs, now: datetime, disk_free_gb: float | None) -> dict[str, Any]:
    """One line from a watchdog observation. A part is up when it runs and (API) answers / (worker) beats."""
    worker_ok = obs.running.get("worker", True) and (obs.worker_alive is not False)
    return {"t": now.isoformat(timespec="seconds"), "postgres": bool(obs.db_ok),
            "api": bool(obs.api_ok) and obs.running.get("api", True),
            "worker": bool(worker_ok) if obs.db_ok else None,  # unknown while the database is down
            "scheduler": obs.running.get("scheduler", True), "disk_free_gb": disk_free_gb}


def record(line: dict[str, Any], path: Path | None = None, now: datetime | None = None) -> None:
    path = path or HISTORY
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
    _prune(path, now or datetime.fromisoformat(line["t"]))


def _prune(path: Path, now: datetime) -> None:
    """Drop lines older than KEEP, at most once a day (only when the first line is more than a day too old)."""
    try:
        with path.open(encoding="utf-8") as f:
            first = json.loads(f.readline() or "{}")
    except (OSError, ValueError):
        return
    if not first.get("t") or now - datetime.fromisoformat(first["t"]) < KEEP + timedelta(days=1):
        return
    keep = [ln for ln in read(path) if now - datetime.fromisoformat(ln["t"]) <= KEEP]
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(ln) + "\n" for ln in keep), encoding="utf-8")
    tmp.replace(path)


def read(path: Path | None = None, since: datetime | None = None) -> list[dict[str, Any]]:
    path = path or HISTORY
    out = []
    try:
        with path.open(encoding="utf-8") as f:
            for raw in f:
                try:
                    ln = json.loads(raw)
                    if since is None or datetime.fromisoformat(ln["t"]) >= since:
                        out.append(ln)
                except (ValueError, KeyError):
                    continue  # a half-written line (power cut) is skipped
    except OSError:
        pass
    return out


def uptime(lines: list[dict[str, Any]]) -> dict[str, float | None]:
    """Share of looks in which each part was up, in percent (None = no looks that could tell)."""
    out: dict[str, float | None] = {}
    for part in PARTS:
        seen = [ln[part] for ln in lines if ln.get(part) is not None]
        out[part] = round(100.0 * sum(1 for v in seen if v) / len(seen), 1) if seen else None
    return out


def summary(path: Path | None = None, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    week = read(path, now - timedelta(days=7))
    day = [ln for ln in week if datetime.fromisoformat(ln["t"]) >= now - timedelta(hours=24)]
    downs = [ln for ln in day if not all(ln.get(p) in (True, None) for p in PARTS)]
    return {"samples_24h": len(day), "samples_7d": len(week), "uptime_24h": uptime(day), "uptime_7d": uptime(week),
            "last": week[-1] if week else None,
            "down_24h": [{"t": ln["t"], "down": [p for p in PARTS if ln.get(p) is False]} for ln in downs[-20:]]}


def disk(path: Path | None = None) -> dict[str, Any]:
    path = path or PROJECT_ROOT
    try:
        u = shutil.disk_usage(path)
    except OSError as e:
        return {"error": str(e)[:200]}
    free = round(u.free / 2**30, 1)
    return {"free_gb": free, "total_gb": round(u.total / 2**30, 1), "low": free < DISK_LOW_GB}


def logs(directory: Path | None = None) -> list[dict[str, Any]]:
    directory = directory or LOG_DIR
    out = []
    for p in sorted(directory.glob("*.log")) if directory.is_dir() else []:
        try:
            out.append({"name": p.name, "mb": round(p.stat().st_size / 2**20, 1)})
        except OSError:
            continue
    return out


def rotate_logs(directory: Path | None = None, max_mb: float = LOG_MAX_MB,
                copies: int = LOG_COPIES) -> dict[str, list[str]]:
    """Copy each log above max_mb to .1 (older ones move up to .copies) and empty it.

    Only a log this process can open for writing is touched: it is opened first and nothing is copied or moved
    when that fails. A log still held by cmd.exe's `>>` redirection (services started before the log writer,
    app/log_writer.py) cannot be emptied, and copying it anyway pushed the same text from .1 to .2 to .3 on every
    watchdog run. Such a log is reported under "skipped" and left alone; a restart moves the service onto the
    log writer, which rolls its own log over. Returns {"rotated": [...], "skipped": [...]} (log names)."""
    directory = directory or LOG_DIR
    out: dict[str, list[str]] = {"rotated": [], "skipped": []}
    for p in sorted(directory.glob("*.log")) if directory.is_dir() else []:
        try:
            if p.stat().st_size <= max_mb * 2**20:
                continue
        except OSError:
            continue
        try:
            f = p.open("r+b")  # can it be emptied? (a locked log fails here, before anything is copied)
        except OSError:
            out["skipped"].append(p.name)
            continue
        try:
            with f:
                for i in range(copies, 1, -1):
                    older = p.with_name(f"{p.name}.{i - 1}")
                    if older.exists():
                        older.replace(p.with_name(f"{p.name}.{i}"))
                shutil.copyfile(p, p.with_name(f"{p.name}.1"))
                f.truncate(0)  # same file: the program keeps appending to it
            out["rotated"].append(p.name)
        except OSError:
            out["skipped"].append(p.name)
    if out["skipped"]:
        log.warning("logs not rotated (held open by another program): %s", ", ".join(out["skipped"]))
    return out


def alerts(d: dict[str, Any], log_sizes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    if d.get("low"):
        out.append({"code": "disk.low", "free_gb": d.get("free_gb"), "limit_gb": DISK_LOW_GB})
    for lg in log_sizes:
        if lg["mb"] > LOG_ALERT_MB:
            out.append({"code": "logs.large", "name": lg["name"], "mb": lg["mb"]})
    return out


def report_line(now: datetime | None = None) -> dict[str, Any]:
    """For the daily report: last 24 hours of uptime plus disk space."""
    s = summary(now=now)
    return {"uptime_24h": s["uptime_24h"], "samples_24h": s["samples_24h"], "disk_free_gb": disk().get("free_gb")}

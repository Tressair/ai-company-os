"""Watchdog: finds broken parts of the 24/7 stack, repairs them, and tells the founder only when a repair
does not work (Milestone 5, plan step C3).

Run once every few minutes by Windows Task Scheduler (infra/milestone5/install-tasks.ps1):
    uv run python -m app.watchdog            # check, repair, notify if needed
    uv run python -m app.watchdog --dry-run  # say what it would do, change nothing

What it checks, and the repair for each:
| Problem | Repair |
|---|---|
| PostgreSQL does not answer | start Docker Desktop if Docker is not running (phase 6.3), then start / restart the `ai-company-postgres` container |
| API does not answer on 127.0.0.1:8010/health | restart the API task |
| worker or scheduler task is not running | start it |
| dashboard task (only when installed with `-Dashboard`) is not running | start it |
| worker heartbeat stale (`worker.stale`), or a job held too long (`job.held_too_long`: a hung step) | restart the worker task; the job's lease runs out and the next worker resumes it |
| jobs waiting and no worker has ever reported (`worker.none`) | start the worker task |
| newest nightly backup missing, too small or older than 26 h (phase 6.1) | run `infra\\backup.ps1` now (at most once an hour) |
| the last passing restore test is older than 30 days, or none yet (phase 6.1) | queue a `backup.restore_test` job for the worker (at most once a day) |
| off-site copy set up but the newest backup has no copy, or the folder is gone (phase 6.2) | encrypt and copy it now (at most every 3 h) |

A restore test that failed is not repaired: the founder is told once per failed test.
Every 30 minutes it also runs the free integration checks (app/integration_health.py: Docker, sandbox image,
vault, GitHub sign-in or the agents' token and its expiry, reach, model keys, Claude Code, Ollama) and tells the founder once when one starts
failing, with the fix.

A part that started (or was restarted) less than `STARTUP_GRACE` ago is left alone while it is running:
on a busy PC the API can take minutes to answer /health and a new worker minutes to send its first
heartbeat, and restarting it again only starts the wait over. Straight after a repair the watchdog only
checks what a repair can fix at once (the task runs, PostgreSQL answers); whether the API answers or the
worker beats is judged on a later run, once the grace is over.

Every repair is written to the audit log (`watchdog.repaired`). The founder is notified (Windows pop-up
plus `watchdog.escalated` in the audit log) only when a repair fails, or when the same part had to be
repaired more than `MAX_REPAIRS` times within an hour: that points to a real bug, so the watchdog stops
repairing that part for `HOLD_OFF` and leaves it to the founder.

It never changes budgets, approvals, schedules, the pause switch or any data. While the founder's
pause is on it still keeps the processes alive (a paused worker must keep sending heartbeats).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

MAX_REPAIRS = 3  # per part within WINDOW; one more means a real bug -> escalate instead
WINDOW = timedelta(hours=1)
HOLD_OFF = timedelta(minutes=30)
STARTUP_GRACE = timedelta(minutes=10)  # a running part younger than this is still starting: no repair
TASK_PARTS = ("api", "worker", "scheduler", "dashboard")
# repository root /logs (git-ignored *.log; this .json is ignored through /logs/ in .gitignore)
LOG_DIR = Path(__file__).resolve().parents[3] / "logs"
DEFAULT_STATE = LOG_DIR / "watchdog-state.json"
COMPONENTS = ("postgres", "api", "worker", "scheduler", "dashboard", "backup", "restore_test", "offsite")
# Slow parts are tried at most once per gap, and a failed try counts as a try (no pop-up every 5 minutes).
MIN_GAP = {"backup": timedelta(hours=1), "restore_test": timedelta(hours=24), "offsite": timedelta(hours=3)}
WORKER_ALERTS = {"worker.stale", "worker.none", "job.held_too_long"}


@dataclass
class Observation:
    """What one check saw. `None` means the check could not tell (e.g. the database is down)."""
    db_ok: bool
    api_ok: bool | None
    running: dict[str, bool]  # task name -> running (api, worker, scheduler; dashboard only when installed)
    alerts: list[dict[str, Any]] = field(default_factory=list)
    started: dict[str, datetime] = field(default_factory=dict)  # task part -> when its runner last started
    # Some worker sent a heartbeat within the stale limit. Then a `worker.stale` alert is the leftover of a
    # worker that was ended and already replaced (it stays stale until health lists it as gone, 15 min).
    worker_alive: bool | None = None
    # Phase 6.1 (None = not checked, e.g. the database is down)
    backup_state: str | None = None          # app.backups.inspect_backups state: ok / stale / missing / too_small
    restore_due: bool | None = None          # no passing restore test within RESTORE_EVERY
    restore_failed_at: str | None = None     # time of the last restore test, when it failed
    restore_problems: list[str] = field(default_factory=list)
    offsite_state: str | None = None         # app.offsite.status state: off / ok / behind / unreachable
    integration_failures: list[dict[str, Any]] = field(default_factory=list)  # checks that just started failing
    disk_low: bool | None = None             # phase 6.4: free space on the project drive below DISK_LOW_GB
    disk_free_gb: float | None = None


@dataclass
class Repair:
    component: str
    reason: str


def plan_repairs(obs: Observation) -> list[Repair]:
    """Pure: observation in, repairs out (each part at most once, PostgreSQL first)."""
    out: list[Repair] = []
    if not obs.db_ok:
        out.append(Repair("postgres", "PostgreSQL does not answer"))
    if obs.api_ok is False or not obs.running.get("api", True):
        out.append(Repair("api", "API does not answer on /health" if obs.api_ok is False else "API task not running"))
    if not obs.running.get("scheduler", True):
        out.append(Repair("scheduler", "scheduler task not running"))
    if not obs.running.get("dashboard", True):
        out.append(Repair("dashboard", "dashboard task not running"))
    codes = sorted({a.get("code") for a in obs.alerts} & WORKER_ALERTS)
    if obs.worker_alive:
        # Restarting the live worker would not clear a replaced worker's stale entry, only add one more
        # (2026-12-07: the entry outlives STARTUP_GRACE, so every later run restarted the worker again).
        codes = [c for c in codes if c != "worker.stale"]
    if not obs.running.get("worker", True):
        out.append(Repair("worker", "worker task not running"))
    elif codes and obs.db_ok:
        out.append(Repair("worker", "health alert: " + ", ".join(codes)))
    if obs.db_ok and obs.backup_state in ("missing", "stale", "too_small"):
        out.append(Repair("backup", f"nightly backup {obs.backup_state}"))
    elif obs.db_ok and obs.backup_state == "ok" and obs.restore_due:
        out.append(Repair("restore_test", "monthly restore test due"))
    if obs.backup_state == "ok" and obs.offsite_state in ("behind", "unreachable"):
        out.append(Repair("offsite", "off-site copy " + ("missing for the newest backup" if obs.offsite_state ==
                                                          "behind" else "folder not reachable")))
    return out


def starting(obs: Observation, history: dict[str, Any], component: str, now: datetime) -> bool:
    """Is this task part running but still within STARTUP_GRACE of its last start or repair?"""
    if component not in TASK_PARTS or not obs.running.get(component, True):
        return False  # a stopped task is started at once
    times = [t for t in [obs.started.get(component)] if t is not None]
    times += [datetime.fromisoformat(t) for t in (history.get(component) or {}).get("repairs", [])]
    return any(now - t < STARTUP_GRACE for t in times)


def still_broken(obs: Observation, component: str) -> bool:
    """Right after a repair: did it fail to take? Only what a repair fixes at once is checked here."""
    if component == "postgres":
        return not obs.db_ok
    if component == "backup":  # the backup runs synchronously: a good one must be there now
        return obs.backup_state not in (None, "ok")
    if component == "restore_test":  # only queued: the worker's result is judged on a later run
        return False
    if component == "offsite":
        return obs.offsite_state not in (None, "ok", "off")
    return not obs.running.get(component, True)


def allowed(history: dict[str, Any], component: str, now: datetime) -> tuple[bool, str]:
    """May this part be repaired now? No while held off, or after MAX_REPAIRS within WINDOW."""
    entry = history.get(component) or {}
    gap = MIN_GAP.get(component)
    if gap and any(now - datetime.fromisoformat(t) < gap for t in entry.get("tries", [])):
        return False, "tried recently"
    held = entry.get("held_until")
    if held and datetime.fromisoformat(held) > now:
        return False, "held off after repeated repairs"
    recent = [t for t in entry.get("repairs", []) if now - datetime.fromisoformat(t) < WINDOW]
    if len(recent) >= MAX_REPAIRS:
        return False, f"repaired {len(recent)} times in the last hour"
    return True, ""


def remember(history: dict[str, Any], component: str, now: datetime, hold: bool = False) -> None:
    entry = history.setdefault(component, {})
    if component in MIN_GAP:
        gap = MIN_GAP[component]
        entry["tries"] = [t for t in entry.get("tries", []) if now - datetime.fromisoformat(t) < gap] + [now.isoformat()]
    entry["repairs"] = [t for t in entry.get("repairs", []) if now - datetime.fromisoformat(t) < WINDOW]
    if hold:
        entry["held_until"] = (now + HOLD_OFF).isoformat()
    else:
        entry["repairs"].append(now.isoformat())


class Actions(Protocol):
    def observe(self) -> Observation: ...
    def repair(self, component: str) -> None: ...
    def notify(self, title: str, text: str) -> None: ...


class Store(Protocol):
    def load(self) -> dict[str, Any]: ...
    def save(self, history: dict[str, Any]) -> None: ...
    def audit(self, action: str, details: dict[str, Any]) -> None: ...


@dataclass
class RunResult:
    repaired: list[dict[str, str]] = field(default_factory=list)
    escalated: list[dict[str, str]] = field(default_factory=list)
    ok: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "repaired": self.repaired, "escalated": self.escalated}


def run_once(actions: Actions, store: Store, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
             dry_run: bool = False) -> RunResult:
    result = RunResult()
    obs = actions.observe()
    repairs = plan_repairs(obs)
    history = store.load()
    t = now()
    report = failed_restore_report(obs, history)
    told = [{"component": f"integration:{f['name']}", "reason": f"{f.get('detail')}. {f.get('fix', '')}".strip()}
            for f in obs.integration_failures]
    disk_entry = history.get("disk") or {}
    if obs.disk_low and not disk_entry.get("reported"):
        told.append({"component": "disk", "reason": f"only {obs.disk_free_gb} GB free on the project drive: "
                                                    "make room (old downloads, the recycle bin)"})
        if not dry_run:
            history["disk"] = {"reported": t.isoformat()}
    elif obs.disk_low is False and disk_entry.get("reported") and not dry_run:
        history.pop("disk", None)  # fine again: tell again next time it runs low
        _safe(store.save, history)
    if not repairs and not report and not told:
        return result
    if report and not dry_run:
        history.setdefault("restore_test", {})["reported"] = obs.restore_failed_at
        result.escalated.append(report)
    if not dry_run:
        result.escalated.extend(told)
    repairs = [r for r in repairs if not starting(obs, history, r.component, t)]
    if not repairs and not result.escalated:
        return result  # only parts that are still starting: look again on the next run
    result.ok = False
    if dry_run:
        result.repaired = [{"component": r.component, "reason": r.reason, "dry_run": "yes"} for r in repairs]
        return result
    for r in repairs:
        ok, why = allowed(history, r.component, t)
        if not ok:
            if why == "tried recently":
                continue  # a slow part (backup, restore test): its last try is still recent
            if why.startswith("repaired"):  # the limit was just reached: hold off and tell the founder once
                remember(history, r.component, t, hold=True)
                result.escalated.append({"component": r.component, "reason": f"{r.reason}; {why}"})
            continue  # held off: already reported
        try:
            actions.repair(r.component)
        except Exception as e:  # noqa: BLE001 - a failed repair is exactly what the founder must hear about
            result.escalated.append({"component": r.component, "reason": f"{r.reason}; repair failed: {e}"})
            if r.component in MIN_GAP:
                remember(history, r.component, t)  # counts as a try: next one after the gap
            continue
        remember(history, r.component, t)
        result.repaired.append({"component": r.component, "reason": r.reason})
    # Re-check what was repaired: a repair that did not take is also escalated.
    if result.repaired:
        after = actions.observe()
        for rep in list(result.repaired):
            if still_broken(after, rep["component"]):
                result.escalated.append({"component": rep["component"],
                                         "reason": rep["reason"] + "; still broken after the repair"})
        # The second look can run the integration checks for the first time (PostgreSQL was down on the
        # first look). Those failures are stored as seen, so they are told now or never.
        result.escalated.extend({"component": f"integration:{f['name']}",
                                 "reason": f"{f.get('detail')}. {f.get('fix', '')}".strip()}
                                for f in after.integration_failures)
    for rep in result.repaired:
        _safe(store.audit, "watchdog.repaired", rep)
    for esc in result.escalated:
        _safe(store.audit, "watchdog.escalated", esc)
    if result.escalated:
        lines = "; ".join(f"{e['component']}: {e['reason']}" for e in result.escalated)
        _safe(actions.notify, "AI Company OS needs you", lines[:250])
    _safe(store.save, history)
    return result


def failed_restore_report(obs: Observation, history: dict[str, Any]) -> dict[str, Any] | None:
    """A failed restore test is told to the founder once (per failed test), not repaired."""
    at = obs.restore_failed_at
    if not at or (history.get("restore_test") or {}).get("reported") == at:
        return None
    why = "; ".join(obs.restore_problems[:3]) or "see Operations"
    return {"component": "restore_test", "reason": f"the backup restore test of {at[:10]} failed: {why}"}


def _safe(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:  # noqa: BLE001 - reporting must never stop the watchdog
        pass


# ---- the real PC (Windows Task Scheduler + Docker) -----------------------------------------------

TASKS = {"api": "AI Company OS - API", "worker": "AI Company OS - worker",
         "scheduler": "AI Company OS - scheduler", "dashboard": "AI Company OS - dashboard"}
OPTIONAL_TASKS = {"dashboard"}  # registered only with install-tasks.ps1 -Dashboard: not installed is not broken
# How each part's own processes show in their command lines (the program run-service.ps1 starts, also inside
# the log writer's or the old cmd.exe runner's line). A line matches when it holds every string of one entry.
# The runner's log writer (and the old cmd.exe runner) names the part's log: the dashboard's says only
# `npm.cmd run serve`, so that is how its top is found.
SIGNATURES = {"api": (("app.main:app", "8010"),), "worker": (("app.worker_runtime",),),
              "scheduler": (("app.job_scheduler",),),
              "dashboard": (("next start", "3000"), ("run serve", "dashboard.log"))}
# Process table: pid, parent pid, creation time (UTC, ISO) and command line. CIM: nothing to install.
PROCESS_LIST_PS = (
    "Get-CimInstance Win32_Process | ForEach-Object { [pscustomobject]@{ pid = [int]$_.ProcessId; "
    "ppid = [int]$_.ParentProcessId; created = $(if ($_.CreationDate) { "
    "$_.CreationDate.ToUniversalTime().ToString('o') } else { '' }); cmd = [string]$_.CommandLine } } "
    "| ConvertTo-Json -Compress"
)


def list_processes(run=subprocess.run, windows: bool | None = None) -> list[dict[str, Any]] | None:
    """Every process on the PC as {pid, ppid, created, cmd}; None when the table cannot be read (not Windows)."""
    import os
    if not (os.name == "nt" if windows is None else windows):
        return None
    try:
        p = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PROCESS_LIST_PS],
                capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            return None
        rows = json.loads(p.stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return [rows] if isinstance(rows, dict) else list(rows)


def stray_roots(procs: list[dict[str, Any]], component: str, keep: set[int] = frozenset()) -> list[int]:
    """Pure: the tops of the process trees that still run `component` but that no live runner owns.

    A tree belongs to the part when its top is the part's runner (`run-service.ps1 ... -Name <part>`, old or
    current) or a process that runs the part's program and whose parent is gone (its runner was ended on its
    own, e.g. by `schtasks /End`, which leaves the children running: 2026-12-08 rollout, two copies of a service
    ran from an old cmd.exe tree). A program process whose parent is alive belongs to someone else (the
    reliability test starts its own API and worker) and is left alone. `keep` (the watchdog and its parents)
    is never returned."""
    import re
    by_pid = {int(p["pid"]): p for p in procs if p.get("pid") is not None}
    runner = re.compile(r"run-service\.ps1.*-Name\s+['\"]?" + re.escape(component) + r"\b", re.IGNORECASE)
    sigs = SIGNATURES.get(component, ())

    def created(p):
        try:
            return datetime.fromisoformat(str(p.get("created") or "").replace("Z", "+00:00"))
        except ValueError:
            return None

    def orphan(p) -> bool:
        parent = by_pid.get(int(p.get("ppid") or 0))
        if parent is None:
            return True
        a, b = created(parent), created(p)
        return a is not None and b is not None and a > b  # the parent's pid was reused by a newer process

    out = []
    for pid, p in by_pid.items():
        if pid in keep:
            continue
        cmd = str(p.get("cmd") or "")
        if runner.search(cmd) or (any(all(s in cmd for s in sig) for sig in sigs) and orphan(p)):
            out.append(pid)
    # only the tops: a match inside another match's tree is ended with it
    tops = []
    for pid in out:
        up, seen = by_pid[pid], set()
        while True:
            pp = int(up.get("ppid") or 0)
            if pp in seen or pp not in by_pid or orphan(up):
                tops.append(pid)
                break
            if pp in out:
                break
            seen.add(pp)
            up = by_pid[pp]
    return sorted(tops)
CONTAINER = "ai-company-postgres"
DOCKER_DESKTOP = Path(r"C:\Program Files\Docker\Docker\Docker Desktop.exe")  # the all-users install
# Docker Desktop can also be installed for one user only (CoreBookR5 is: 2026-12-10 the watchdog could not
# restart PostgreSQL because it looked only in Program Files). AICO_DOCKER_DESKTOP overrides both.
DOCKER_DESKTOP_USER = (
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "DockerDesktop" / "Docker Desktop.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "DockerDesktop" / "frontend" / "Docker Desktop.exe",
) if os.environ.get("LOCALAPPDATA") else ()


def docker_desktop() -> Path | None:
    """The Docker Desktop program to start, or None when it is not installed where we look."""
    override = os.environ.get("AICO_DOCKER_DESKTOP")
    for p in ([Path(override)] if override else []) + [DOCKER_DESKTOP, *DOCKER_DESKTOP_USER]:
        if p.is_file():
            return p
    return None


DOCKER_WAIT = 150  # seconds; the watchdog task may run 4 minutes in all
DOCKER_FIRST_TRIES = (20, 25)  # the first look, with one retry, inside DOCKER_WAIT
API_HEALTH = "http://127.0.0.1:8010/health"


def _uptime() -> timedelta | None:
    """Time since Windows booted, or None when it cannot be read (not Windows)."""
    try:
        import ctypes
        f = ctypes.windll.kernel32.GetTickCount64
        f.restype = ctypes.c_uint64
        return timedelta(milliseconds=f())
    except Exception:  # noqa: BLE001
        return None


class WindowsActions:
    dry_run = False  # main() sets it: a dry run stores no integration results (they would count as told)

    def __init__(self, session_factory, run=subprocess.run, children=None, sleep=None, uptime=_uptime,
                 clock=None, processes=None):
        self._sf = session_factory
        self._run = run
        self._processes = processes if processes is not None else list_processes
        if children is None:
            from .reliability.procs import child_pids as children
        self._children = children
        if clock is None and sleep is not None:  # tests: a fake sleep moves a fake clock
            fake = [0.0]
            real_sleep = sleep

            def sleep(s, _f=fake, _s=real_sleep):
                _f[0] += s
                _s(s)
            clock = lambda: fake[0]  # noqa: E731
        if sleep is None:
            import time
            sleep = time.sleep
        if clock is None:
            import time
            clock = time.monotonic
        self._sleep = sleep
        self._clock = clock
        self._uptime = uptime

    def _db_ok(self) -> bool:
        from sqlalchemy import text
        try:
            with self._sf() as db:
                db.execute(text("SELECT 1"))
            return True
        except Exception:  # noqa: BLE001
            return False

    def _task_running(self, name: str) -> bool:
        p = self._run(["schtasks", "/Query", "/TN", name, "/FO", "CSV", "/NH"], capture_output=True, text=True)
        return p.returncode == 0 and "Running" in (p.stdout or "")

    def _task_installed(self, name: str) -> bool:
        p = self._run(["schtasks", "/Query", "/TN", name], capture_output=True, text=True)
        return p.returncode == 0

    def _running_parts(self) -> dict[str, bool]:
        out = {}
        for k, v in TASKS.items():
            up = self._task_running(v)
            if up or k not in OPTIONAL_TASKS or self._task_installed(v):
                out[k] = up
        return out

    def _strays(self, component: str) -> list[int]:
        """Tops of old process trees of this part that no runner owns any more (see stray_roots). Raises when
        the process table cannot be read: starting without knowing could run two copies."""
        import os
        procs = self._processes()
        if procs is None:
            raise RuntimeError(f"could not read the process table to end old {component} copies; not restarting it")
        if not procs:
            return []
        by_pid = {int(p["pid"]): p for p in procs if p.get("pid") is not None}
        keep, pid = set(), os.getpid()
        while pid in by_pid and pid not in keep:  # the watchdog itself and the processes that started it
            keep.add(pid)
            pid = int(by_pid[pid].get("ppid") or 0)
        keep.add(os.getpid())
        return stray_roots(procs, component, keep)

    def _started(self) -> dict[str, datetime]:
        """run-service.ps1 writes logs/<part>.pid when it starts the part: its time is the start time. After a
        boot the pid files are from before it until each runner writes its own (minutes on a busy PC), so
        the boot time counts as a start too."""
        out: dict[str, datetime] = {}
        up = self._uptime()
        boot = datetime.now(timezone.utc) - up if up is not None and up < STARTUP_GRACE else None
        for part in TASKS:
            try:
                out[part] = datetime.fromtimestamp((LOG_DIR / f"{part}.pid").stat().st_mtime, timezone.utc)
            except OSError:
                pass
            if boot is not None and (part not in out or out[part] < boot):
                out[part] = boot
        return out

    def _end_tree(self, pid: int) -> None:
        """End a runner and everything under it. `taskkill /T` reads the tree once, so a child that `uv`
        starts at that moment survives with a dead parent (first live install, 2026-12-07: three workers
        ran at once). Note the tree first, end it, then end any process whose parent was in it, until
        none is left."""
        tree, todo = {pid}, [pid]
        while todo:
            for c in self._children(todo.pop()):
                if c not in tree:
                    tree.add(c)
                    todo.append(c)
        self._run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
        for _ in range(5):
            strays = [c for p in list(tree) for c in self._children(p) if c not in tree]
            if not strays:
                break
            tree.update(strays)
            for c in strays:
                self._run(["taskkill", "/PID", str(c), "/T", "/F"], capture_output=True, text=True)
            self._sleep(1)

    def observe(self) -> Observation:
        obs = self._observe()
        if getattr(self, "first_obs", None) is None:
            self.first_obs = obs  # the look before any repair: what main() writes to the health history
        return obs

    def _observe(self) -> Observation:
        from .ops_history import disk
        d = disk()
        db_ok = self._db_ok()
        try:
            with urllib.request.urlopen(API_HEALTH, timeout=10) as r:  # noqa: S310 - fixed local URL
                api_ok = r.status == 200
        except Exception:  # noqa: BLE001
            api_ok = False
        running = self._running_parts()
        alerts: list[dict[str, Any]] = []
        worker_alive = None  # unknown while PostgreSQL is down (before 6.1 this name was unset then: crash)
        if db_ok:
            from .job_scheduler.health import Thresholds, evaluate
            from .job_scheduler.wiring import paused_reader
            from .job_scheduler.store import SettingsHeartbeatStore
            from .job_queue import SqlJobQueue
            report = evaluate(SqlJobQueue(self._sf).stats(), SettingsHeartbeatStore(self._sf).last_seen(),
                              datetime.now(timezone.utc), paused_reader(self._sf)())
            alerts = report.alerts
            worker_alive = any(age <= Thresholds.worker_stale_s for age in report.workers.values())
        backup_state = restore_due = restore_failed_at = None
        restore_problems: list[str] = []
        if db_ok:
            backup_state, restore_due, restore_failed_at, restore_problems = self._backups()
        return Observation(db_ok=db_ok, api_ok=api_ok, running=running, alerts=alerts, started=self._started(),
                           worker_alive=worker_alive, backup_state=backup_state, restore_due=restore_due,
                           restore_failed_at=restore_failed_at, restore_problems=restore_problems,
                           offsite_state=self._offsite(),
                           integration_failures=self._integrations() if db_ok else [],
                           disk_low=d.get("low"), disk_free_gb=d.get("free_gb"))

    def _integrations(self) -> list[dict[str, Any]]:
        """Run the free integration checks when due (every 30 min) and return those that just started failing.
        Docker is left out: a Docker problem is repaired through PostgreSQL, not reported on its own."""
        from . import integration_health as ih
        from .config import settings
        try:
            now = datetime.now(timezone.utc)
            with self._sf() as db:
                before = ih.state(db)
                if not ih.due(before, now):
                    return []
                results = ih.run_checks(settings, run=self._run, repos=ih.project_repos(db), now=now, db=db)
                value = ih.merge(before, results, now) if self.dry_run else ih.store(db, results, now)
            return [dict(f, fix=ih.FIX.get(f["name"], "")) for f in ih.newly_failing(value) if f["name"] != "docker"]
        except Exception:  # noqa: BLE001 - a check must never stop the watchdog
            return []

    def _offsite(self) -> str | None:
        from . import offsite
        from .config import settings
        try:
            return offsite.status(settings.backup_dir, settings.offsite_dir,
                                  settings.offsite_key.get_secret_value())["state"]
        except Exception:  # noqa: BLE001 - never stops the watchdog
            return None

    def _backups(self):
        from . import backups
        from .config import settings
        try:
            from . import offsite
            now = datetime.now(timezone.utc)
            with self._sf() as db:
                state = backups.restore_test_state(db)
            failed = state.get("at") if state and state.get("ok") is False else None
            offsite_on = offsite.configured(settings.offsite_dir, settings.offsite_key.get_secret_value())
            return (backups.inspect_backups(settings.backup_dir, now)["state"],
                    backups.restore_test_due(state, now, offsite_on),
                    failed, list((state or {}).get("problems") or []))
        except Exception:  # noqa: BLE001 - a backup check must never stop the watchdog
            return None, None, None, []

    def repair(self, component: str) -> None:
        if component == "backup":
            from .backups import run_backup
            run_backup(self._run)
            return
        if component == "offsite":
            from . import offsite
            from .config import settings
            offsite.sync(settings.backup_dir, settings.offsite_dir, settings.offsite_key.get_secret_value())
            return
        if component == "restore_test":
            from .backups import RESTORE_JOB
            from .job_contract import JobSpec
            from .job_queue import SqlJobQueue
            day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            SqlJobQueue(self._sf).enqueue(JobSpec(kind=RESTORE_JOB, idempotency_key=f"{RESTORE_JOB}:{day}",
                                                  payload={"by": "watchdog"}, max_attempts=2))
            return
        if component == "postgres":
            self._ensure_docker()
            cmd = ["docker", "restart", CONTAINER]
            p = self._run(cmd, capture_output=True, text=True, timeout=180)
        else:
            name = TASKS[component]
            # run-service.ps1 records its own process id; ending that whole tree also stops the uv / python
            # child, which `schtasks /End` alone could leave behind (a hung worker holding its job).
            try:
                pid = int((LOG_DIR / f"{component}.pid").read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                pid = None
            if pid:
                self._end_tree(pid)
            self._run(["schtasks", "/End", "/TN", name], capture_output=True, text=True)
            # `schtasks /End` and a stale or missing pid file can leave an older copy running (2026-12-08: an old
            # cmd.exe tree kept a second worker alive, and the dashboard's old server held its port). End every
            # tree of this part that no runner owns before the new one starts; never start a second copy.
            for _ in range(3):
                strays = self._strays(component)
                if not strays:
                    break
                for s in strays:
                    self._end_tree(s)
                self._sleep(1)
            else:
                left = self._strays(component)
                if left:
                    raise RuntimeError(f"old {component} processes {left} would not end; not starting a second copy")
            p = self._run(["schtasks", "/Run", "/TN", name], capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout or f"exit {p.returncode}").strip()[:200])

    def _docker_up(self, timeout: float = 30) -> bool:
        from .integration_health import DOCKER_PROBE  # `docker ps -q`: `docker info` is too slow on this PC
        try:
            return self._run(DOCKER_PROBE, capture_output=True, text=True,
                             timeout=max(1, int(timeout))).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _ensure_docker(self) -> None:
        """Docker Desktop's auto-start is off on this PC (docs/SECURITY.md section 7): after a reboot or a crash
        the database cannot come back by itself. Start Docker Desktop and wait up to DOCKER_WAIT for it."""
        # One deadline for everything, probes included: a hung probe (up to its timeout) counts too,
        # so the watchdog stays inside its 4-minute task limit and still gets to tell the founder.
        deadline = self._clock() + DOCKER_WAIT
        # Slow is not down: two tries before Docker Desktop is started (it answers late when busy).
        for t in DOCKER_FIRST_TRIES:
            left = deadline - self._clock()
            if left > 0 and self._docker_up(timeout=min(t, left)):
                return
        exe = docker_desktop()
        if exe is None:
            looked = ", ".join(str(p) for p in (DOCKER_DESKTOP, *DOCKER_DESKTOP_USER))
            raise RuntimeError(f"Docker is not running and Docker Desktop was not found at {looked} "
                               "(set AICO_DOCKER_DESKTOP to its path)")
        self._run(["cmd", "/c", "start", "", str(exe)], capture_output=True, text=True, timeout=30)
        while True:
            left = deadline - self._clock()
            if left <= 0:
                break
            self._sleep(min(5, left))
            left = deadline - self._clock()
            if left <= 0:
                break
            if self._docker_up(timeout=min(30, left)):
                return
        raise RuntimeError(f"Docker Desktop was started but Docker did not answer within {DOCKER_WAIT} s")

    def notify(self, title: str, text: str) -> None:
        """Windows pop-up with the built-in notification API (nothing to install)."""
        def esc(s: str) -> str:
            return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")
        ps = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]"
            " | Out-Null;"
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]"
            " | Out-Null;"
            "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
            f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text>"
            f"<text>{esc(text)}</text></binding></visual></toast>');"
            "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app)"
            ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
        )
        self._run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                  text=True, timeout=30)


class LocalStore:
    """Repair history in a local JSON file (it must work while PostgreSQL is down); audit in the database
    when it answers."""

    def __init__(self, path: Path, session_factory):
        self._path = path
        self._sf = session_factory

    def load(self) -> dict[str, Any]:
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, history: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(history, indent=1), encoding="utf-8")

    def audit(self, action: str, details: dict[str, Any]) -> None:
        from .audit import record
        with self._sf() as db:
            record(db, "watchdog", action, f"component:{details.get('component')}", details)
            db.commit()


def _keep_history(actions: "WindowsActions") -> None:
    """Phase 6.4: one line of health history per run, and log rotation. Never stops the watchdog."""
    from . import ops_history
    obs = getattr(actions, "first_obs", None)
    if obs is not None:
        _safe(ops_history.record, ops_history.sample(obs, datetime.now(timezone.utc), obs.disk_free_gb))
    _safe(ops_history.rotate_logs)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.watchdog", description=__doc__.split("\n")[0])
    p.add_argument("--dry-run", action="store_true", help="report what would be repaired; change nothing")
    p.add_argument("--state", type=Path, default=DEFAULT_STATE, help="repair history file (JSON)")
    a = p.parse_args(argv)
    from sqlalchemy.orm import sessionmaker
    from .config import settings
    from .db import make_engine
    sf = sessionmaker(bind=make_engine(settings.database_url), expire_on_commit=False)
    actions = WindowsActions(sf)
    actions.dry_run = a.dry_run
    result = run_once(actions, LocalStore(a.state, sf), dry_run=a.dry_run)
    if not a.dry_run:
        _keep_history(actions)
    print(json.dumps(result.as_dict()))
    return 0 if not result.escalated else 1


if __name__ == "__main__":
    sys.exit(main())

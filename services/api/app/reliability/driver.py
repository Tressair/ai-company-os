"""The driver: prepares the test database, starts the processes, submits load, injects faults, samples
everything once a minute and enforces the abort rules. Writes into one run folder:

    run.json        profile, start, end, how it ended
    ledger.jsonl    every submitted request (variant, expected end) and every approval decision
    faults.jsonl    every fault: start and end
    samples.jsonl   one line per sample (queue, workers, health, memory, connections, spend)
    logs/*.log      output of the API, workers and schedulers

Nothing is sent anywhere. Only mock agents; only a database whose name contains "reliability" or "test".
"""
from __future__ import annotations

import json
import os
import shlex
import signal
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from .procs import Proc, python_cmd, wait_http
from .profiles import KILL_TARGET, VARIANTS, Fault, Profile

API_DIR = Path(__file__).resolve().parents[2]          # services/api
SAFE_WORDS = ("reliability", "test")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Unsafe(SystemExit):
    pass


def check_safe(database_url: str) -> None:
    url = make_url(database_url)
    name = (url.database or "").lower()
    if not url.drivername.startswith("postgresql"):
        raise Unsafe("the reliability test needs PostgreSQL (SKIP LOCKED, advisory locks)")
    if not any(w in name for w in SAFE_WORDS):
        raise Unsafe(f"refusing database {name!r}: its name must contain 'reliability' or 'test' "
                     "(the live database is never used)")


def redacted(database_url: str) -> str:
    return make_url(database_url).render_as_string(hide_password=True)


def child_env(database_url: str, extra: dict[str, str] | None = None, brain_dir: Path | None = None) -> dict[str, str]:
    """Environment for every process under test. Variables override .env, so the live settings in .env
    cannot leak in: mock agents, no API keys, queue mode, the test database, and a copy of the vault (mock
    requests write Lesson and Decision notes; they must never land in the real Company-Brain)."""
    env = dict(os.environ)
    env.update({"DATABASE_URL": database_url, "MODEL_MODE": "mock", "RUN_MODE": "queue",
                "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "", "LIVE_PROVIDERS": "",
                "TESTRUNNER_ENABLED": "false", "PYTHONUNBUFFERED": "1"})
    if brain_dir is not None:
        env["BRAIN_DIR"] = str(brain_dir)
    env.update(extra or {})
    return env


# ---------- prepare ----------

def prepare(database_url: str, reset: bool = False) -> None:
    """Create the test database (pgvector), migrate it to head and seed agents and projects."""
    check_safe(database_url)
    url = make_url(database_url)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        exists = c.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database})
        if exists and reset:
            c.execute(text(f'DROP DATABASE "{url.database}" WITH (FORCE)'))
            exists = False
        if exists:
            raise SystemExit(f"database {url.database!r} already exists; use --reset to start from empty")
        c.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    eng.dispose()
    env = child_env(database_url)
    for args in (python_cmd("alembic", "upgrade", "head"), python_cmd("app.cli", "seed")):
        r = subprocess.run(args, cwd=API_DIR, env=env, capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(f"{' '.join(args[1:])} failed:\n{r.stdout}\n{r.stderr}")
    print(f"prepared {redacted(database_url)}: migrated to head and seeded")


# ---------- the run ----------

class Driver:
    def __init__(self, profile: Profile, out: Path, database_url: str, port: int = 8030,
                 db_restart_cmd: str = "", token: str = ""):
        check_safe(database_url)
        self.p, self.out, self.database_url, self.port = profile, out, database_url, port
        self.db_restart_cmd = db_restart_cmd
        self.token = token
        self.base = f"http://127.0.0.1:{port}"
        self.engine = create_engine(database_url, pool_pre_ping=True, pool_size=2, max_overflow=2)
        self.sf = sessionmaker(bind=self.engine, expire_on_commit=False)
        out.mkdir(parents=True, exist_ok=True)
        logs = out / "logs"
        self.brain = out / "brain"
        env = child_env(database_url, brain_dir=self.brain)
        wenv = {**env, **profile.worker_env}
        sched = python_cmd("app.job_scheduler", "--interval", str(profile.scheduler_interval_s))
        self.procs = {
            "api": Proc("api", python_cmd("uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)),
                        env, API_DIR, logs),
            "w1": Proc("w1", python_cmd("app.worker_runtime"), {**wenv, "WORKER_ID": "w1"}, API_DIR, logs),
            "scheduler": Proc("scheduler", sched, env, API_DIR, logs),
            "w2": Proc("w2", python_cmd("app.worker_runtime"), {**wenv, "WORKER_ID": "w2"}, API_DIR, logs),
            "scheduler2": Proc("scheduler2", sched, env, API_DIR, logs),
        }
        self.t0 = 0.0
        self.pending: list[tuple[float, str, dict]] = []   # (monotonic due, action, args)
        self.kill_wait: dict | None = None
        self.n_submitted = 0
        self.decisions = 0
        self.abort_reason = ""

    # ----- records -----
    def _write(self, name: str, row: dict) -> None:
        row = {"t": round(self.t(), 1), "at": utcnow().isoformat(timespec="seconds"), **row}
        with open(self.out / name, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")

    def t(self) -> float:
        return time.monotonic() - self.t0 if self.t0 else 0.0

    def fault(self, name: str, phase: str, **detail) -> None:
        self._write("faults.jsonl", {"fault": name, "phase": phase, **detail})
        print(f"[{self.t():8.0f}s] fault {name} {phase} {detail if detail else ''}", flush=True)

    # ----- HTTP to the API under test -----
    def http(self, method: str, path: str, body: dict | None = None, retry_s: float = 60) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        end = time.monotonic() + retry_s
        while True:
            req = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Authorization": f"Bearer {self.token}",
                                                  "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read() or b"null")
            except urllib.error.HTTPError as e:
                if e.code < 500 or time.monotonic() > end:
                    raise
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                if time.monotonic() > end:
                    raise
            time.sleep(1)

    # ----- setup -----
    def setup(self) -> None:
        from ..config import settings
        if settings.model_mode != "mock" and os.environ.get("MODEL_MODE", "mock") != "mock":
            raise Unsafe("MODEL_MODE must be mock for the reliability test")
        if not self.token:
            raise SystemExit("FOUNDER_TOKEN is not set (needed to call the API under test)")
        with self.sf() as db:
            roots = db.scalar(text("SELECT count(*) FROM tasks WHERE kind = 'root'"))
            if roots:
                raise SystemExit(f"the test database already holds {roots} requests: run `prepare --reset` first")
        from ..job_contract import Schedule
        from ..job_queue import ScheduleStore, ensure_default_schedules
        ensure_default_schedules(self.sf)
        store = ScheduleStore(self.sf)
        for s in self.p.schedules:
            store.upsert(Schedule(key=s.key, kind=s.kind, cron=s.cron, tz="Europe/Rome",
                                  payload={"hours": 24}, enabled=True, missed_run_policy=s.policy))
            store.enable(s.key, True)
        store.enable("brain-sync-nightly", self.p.brain_sync)
        store.enable("daily-report", False)

    def start(self) -> None:
        self.setup()
        if not self.brain.exists():  # a copy of the vault: brain.sync reads it, mock requests write into it
            from ..config import settings
            src = Path(settings.brain_dir)
            if src.is_dir():
                shutil.copytree(src, self.brain)
            else:
                self.brain.mkdir(parents=True)
        self.t0 = time.monotonic()
        meta = {"profile": asdict(self.p), "database": redacted(self.database_url), "port": self.port,
                "start": utcnow().isoformat(), "python": sys.version.split()[0], "platform": sys.platform,
                "utc_offset_s": -time.altzone if time.daylight and time.localtime().tm_isdst else -time.timezone}
        (self.out / "run.json").write_text(json.dumps(meta, indent=2, default=str))
        self.procs["api"].start()
        if not wait_http(self.base + "/health", 90):
            raise SystemExit("the API under test did not start; see logs/api.log")
        self.procs["w1"].start()
        self.procs["scheduler"].start()
        self.fault("start", "end", pids={k: p.pid for k, p in self.procs.items() if p.alive()})

    # ----- load -----
    def submit(self, variant, text_: str | None = None) -> int | None:
        body = {"project_key": "os", "text": text_ or variant.text}
        try:
            r = self.http("POST", "/requests", body)
        except Exception as e:
            self._write("ledger.jsonl", {"type": "submit_failed", "variant": variant.name, "error": str(e)[:300]})
            return None
        self._write("ledger.jsonl", {"type": "request", "root_id": r["id"], "variant": variant.name,
                                     "expect_root": variant.expect_root, "expect_job": variant.expect_job})
        return r["id"]

    def in_idle(self, t: float) -> bool:
        return self.p.idle[0] <= t < self.p.idle[1]

    # ----- faults -----
    def later(self, delay: float, action: str, **args) -> None:
        self.pending.append((time.monotonic() + delay, action, args))

    def run_fault(self, f: Fault) -> None:
        name = f.name
        if name == "kill_worker":
            if self.in_idle(f.at_s):
                self._kill_worker(f.target, f.down_s, idle=True)
            else:  # submit a slow request and kill the worker while it runs one of its steps
                rid = self.submit(KILL_TARGET, KILL_TARGET.text.format(slow=self.p.kill_slow_s))
                self.kill_wait = {"target": f.target, "down_s": f.down_s, "root": rid,
                                  "deadline": time.monotonic() + max(180, 6 * self.p.kill_slow_s)}
                self.fault(name, "armed", worker=f.target, root=rid)
        elif name == "restart_api":
            self.fault(name, "start")
            self.procs["api"].kill()
            self.procs["api"].start()
            ok = wait_http(self.base + "/health", 90)
            self.fault(name, "end", ok=ok, pid=self.procs["api"].pid)
        elif name == "kill_scheduler":
            self.fault(name, "start", pid=self.procs["scheduler"].pid)
            self.procs["scheduler"].kill()
            self.later(f.down_s, "restart", proc="scheduler", fault=name)
        elif name in ("pause", "emergency_stop"):
            if name == "pause":
                self.http("POST", "/system/pause", {"paused": True, "reason": "reliability test: pause"})
                self.fault(name, "start")
            else:
                r = self.http("POST", "/ops/emergency-stop", {"reason": "reliability test: emergency stop"})
                self.fault(name, "start", cancelled=len(r.get("cancelled_jobs", [])), running=r.get("running_jobs"))
            self.later(f.down_s, "unpause", fault=name)
        elif name == "start_extra":
            self.procs["w2"].start()
            self.procs["scheduler2"].start()
            self.fault(name, "start", w2=self.procs["w2"].pid, scheduler2=self.procs["scheduler2"].pid)
        elif name == "stop_extra":
            clean_w = self.procs["w2"].stop(timeout=max(120, 10 * self.p.kill_slow_s))
            clean_s = self.procs["scheduler2"].stop(timeout=60)
            self.fault("start_extra", "end", w2_clean=clean_w, scheduler2_clean=clean_s)
        elif name == "db_restart":
            if not self.db_restart_cmd:
                self.fault(name, "skipped", reason="no --db-restart-cmd given")
                return
            self.fault(name, "start")
            r = subprocess.run(shlex.split(self.db_restart_cmd, posix=os.name != "nt"), capture_output=True,
                               text=True, timeout=300)
            self.later(f.down_s, "db_restart_end", rc=r.returncode, out=(r.stdout + r.stderr)[-300:])
        elif name == "approvals":
            self.decide_approvals()

    def _kill_worker(self, target: str, down_s: int, idle: bool, root: int | None = None) -> None:
        proc = self.procs[target]
        self.fault("kill_worker", "start", worker=target, pid=proc.pid, idle=idle, root=root)
        proc.kill()
        # probe the health check just before the restart: the stale alert must be visible by then
        self.later(max(down_s - 5, 1), "health_probe")
        self.later(down_s, "restart", proc=target, fault="kill_worker")

    def decide_approvals(self) -> None:
        try:
            pending = self.http("GET", "/approvals?status=pending")
        except Exception as e:
            self.fault("approvals", "error", error=str(e)[:200])
            return
        n = 0
        # escalations (phase 5.4) are the founder's read-and-decide items for blocked requests; the test
        # leaves them alone so blocked variants stay blocked and only real action approvals are decided
        for a in sorted((a for a in pending if a.get("action_type") != "escalation"), key=lambda a: a["id"]):
            decision = "approve" if self.decisions % 2 == 0 else "reject"
            self.decisions += 1
            with self.sf() as db:
                root = db.scalar(text("SELECT root_id FROM tasks WHERE id = :i"), {"i": a["task_id"]})
            try:
                self.http("POST", f"/approvals/{a['id']}/decision",
                          {"decision": decision, "note": "reliability test"})
            except Exception as e:
                self._write("ledger.jsonl", {"type": "decision_failed", "approval_id": a["id"], "error": str(e)[:200]})
                continue
            self._write("ledger.jsonl", {"type": "decision", "approval_id": a["id"], "root_id": root,
                                         "decision": decision})
            n += 1
        self.fault("approvals", "end", decided=n)

    def run_pending(self) -> None:
        now = time.monotonic()
        due = [x for x in self.pending if x[0] <= now]
        self.pending = [x for x in self.pending if x[0] > now]
        for _, action, args in due:
            if action == "restart":
                proc = self.procs[args["proc"]]
                proc.start()
                time.sleep(3)
                ok = proc.alive()
                self.fault(args["fault"], "end", proc=args["proc"], pid=proc.pid, ok=ok)
                if not ok:
                    self.abort(f"{args['proc']} did not come back after {args['fault']}")
            elif action == "unpause":
                self.http("POST", "/system/pause", {"paused": False, "reason": "reliability test: resume"})
                self.fault(args["fault"], "end")
            elif action == "db_restart_end":
                self.fault("db_restart", "end", rc=args["rc"], out=args["out"])
            elif action == "health_probe":
                self.health(probe=True)

    def check_kill_wait(self) -> None:
        kw = self.kill_wait
        if not kw:
            return
        started = False
        if kw["root"] is not None:
            with self.sf() as db:
                started = bool(db.scalar(text(
                    "SELECT count(*) FROM audit_log WHERE action = 'task.started' AND details->>'root' = :r"),
                    {"r": str(kw["root"])}))
        if started or time.monotonic() > kw["deadline"]:
            if started:
                time.sleep(min(self.p.kill_slow_s / 2, 30))  # well inside the running step
            self.kill_wait = None
            self._kill_worker(kw["target"], kw["down_s"], idle=False, root=kw["root"])

    # ----- monitoring -----
    def health(self, probe: bool = False, final: bool = False) -> int:
        env = child_env(self.database_url, brain_dir=self.brain)
        r = subprocess.run(python_cmd("app.job_scheduler.health", *self.p.health_args), cwd=API_DIR, env=env,
                           capture_output=True, text=True, timeout=120)
        try:
            report = json.loads(r.stdout)
        except ValueError:
            report = {"raw": (r.stdout + r.stderr)[-500:]}
        self._write("samples.jsonl", {"type": "health", "probe": probe, "final": final, "exit": r.returncode,
                                      "alerts": report.get("alerts", []), "workers": report.get("workers", {}),
                                      "gone": report.get("gone", []), "paused": report.get("paused"),
                                      "error": report.get("error")})
        return r.returncode

    def sample(self) -> dict:
        from .. import ops
        row: dict[str, Any] = {"type": "sample"}
        try:
            with self.sf() as db:
                st = ops.status(db)
                row["queue"] = st.get("queue", {})
                row["paused"] = bool(st.get("pause", {}).get("paused"))
                row["workers"] = {w["id"]: w["seconds_ago"] for w in st.get("workers", [])}
                row["alerts"] = [a.get("code") for a in st.get("health", {}).get("alerts", [])]
                row["pg_connections"] = db.scalar(text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"))
                row["db_mb"] = round(db.scalar(text("SELECT pg_database_size(current_database())")) / 2**20, 1)
                row["spend_usd"] = float(db.scalar(text("SELECT coalesce(sum(cost_usd), 0) FROM model_usage "
                                                        "WHERE provider <> 'reservation'")) or 0)
                row["usage_rows"] = db.scalar(text("SELECT count(*) FROM model_usage"))
                row["crashes_10min"] = db.scalar(text(
                    "SELECT count(*) FROM audit_log WHERE action = 'run.crashed' "
                    "AND ts > now() - interval '10 minutes'"))
        except Exception as e:  # the database may be restarting: record it, keep going
            row["error"] = f"{type(e).__name__}: {e}"[:300]
        row["rss_mb"] = {k: p.rss_mb() for k, p in self.procs.items() if p.alive()}
        row["pids"] = {k: p.pid for k, p in self.procs.items() if p.alive()}
        self._write("samples.jsonl", row)
        return row

    def abort(self, reason: str) -> None:
        if not self.abort_reason:
            self.abort_reason = reason
            print(f"ABORT: {reason}", flush=True)
            try:
                self.http("POST", "/ops/emergency-stop", {"reason": f"reliability test aborted: {reason}"}, retry_s=10)
            except Exception:
                pass

    def check_abort(self, row: dict) -> None:
        if (row.get("spend_usd") or 0) > 0:
            self.abort(f"real spend recorded: ${row['spend_usd']}")
        if (row.get("crashes_10min") or 0) > self.p.abort_crashes_10min:
            self.abort(f"crash loop: {row['crashes_10min']} run.crashed events in 10 minutes")
        if (row.get("db_mb") or 0) > self.p.abort_db_mb:
            self.abort(f"test database is {row['db_mb']} MB")

    # ----- main loop -----
    def run(self) -> int:
        self.start()
        faults = sorted(self.p.faults, key=lambda f: f.at_s)
        next_submit, next_sample, next_health, i = 0.0, 0.0, float(self.p.health_every_s), 0
        try:
            while not self.abort_reason:
                t = self.t()
                if t >= self.p.duration_s:
                    break
                if t >= next_submit:
                    if not self.in_idle(t):
                        self.submit(VARIANTS[i % len(VARIANTS)])
                        i += 1
                    next_submit += self.p.submit_every_s
                while faults and faults[0].at_s <= t:
                    self.run_fault(faults.pop(0))
                self.check_kill_wait()
                self.run_pending()
                if t >= next_sample:
                    self.check_abort(self.sample())
                    next_sample += self.p.sample_every_s
                if t >= next_health:
                    self.health()
                    next_health += self.p.health_every_s
                time.sleep(0.5)
            self.finish_pending()
            self.drain()
        except KeyboardInterrupt:
            self.abort("stopped by hand (Ctrl+C)")
        finally:
            signal.signal(signal.SIGINT, signal.SIG_IGN)  # a second Ctrl+C must not cut the clean shutdown short
            self.shutdown()
        return 0 if not self.abort_reason else 3

    def finish_pending(self) -> None:
        """Faults still in progress at the end (a process down, a pause on) are ended now."""
        self.pending = [(0.0, action, args) for _, action, args in self.pending]
        self.run_pending()

    def drain(self) -> None:
        self.fault("drain", "start")
        end = time.monotonic() + self.p.drain_s
        next_sample = 0.0
        while time.monotonic() < end and not self.abort_reason:
            if time.monotonic() >= next_sample:
                row = self.sample()
                q = row.get("queue", {})
                if not q.get("leased") and not q.get("oldest_queued_s"):
                    break
                next_sample = time.monotonic() + self.p.sample_every_s
            time.sleep(1)
        # let one more health check see the quiet system, after the heartbeats are fresh again
        time.sleep(max(2 * self.p.poll_s, 5))
        self.health(final=True)
        self.sample()
        self.fault("drain", "end")

    def shutdown(self) -> None:
        for name in ("w2", "scheduler2", "w1", "scheduler", "api"):
            self.procs[name].stop(timeout=60)
        meta = json.loads((self.out / "run.json").read_text())
        meta.update({"end": utcnow().isoformat(), "aborted": self.abort_reason or None,
                     "submitted": sum(1 for _ in open(self.out / "ledger.jsonl")) if (self.out / "ledger.jsonl").exists() else 0})
        (self.out / "run.json").write_text(json.dumps(meta, indent=2, default=str))
        self.engine.dispose()
        print(f"run finished{' (ABORTED: ' + self.abort_reason + ')' if self.abort_reason else ''}; "
              f"now run: python -m app.reliability check --out {self.out}", flush=True)

"""Milestone 6 phase 6.1: backup health, the automatic restore test, and the watchdog's backup repairs."""
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import backups, watchdog
from app.watchdog import Observation, plan_repairs, run_once

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def dump(directory: Path, name: str, age: timedelta, size: int = 5000) -> Path:
    p = directory / name
    p.write_bytes(b"x" * size)
    ts = (NOW - age).timestamp()
    os.utime(p, (ts, ts))
    return p


# ---- inspect_backups / alerts -------------------------------------------------------------------

def test_no_backup_folder_is_missing(tmp_path):
    b = backups.inspect_backups(tmp_path / "nope", NOW)
    assert b["state"] == "missing" and b["count"] == 0
    assert [a["code"] for a in backups.alerts(b, None, NOW)] == ["backup.missing"]


def test_newest_backup_decides(tmp_path):
    dump(tmp_path, "aico_2026-12-01_030000.dump", timedelta(days=7))
    dump(tmp_path, "aico_2026-12-08_030000.dump", timedelta(hours=9))
    (tmp_path / "notes.txt").write_text("ignored")
    b = backups.inspect_backups(tmp_path, NOW)
    assert b["state"] == "ok" and b["count"] == 2 and b["newest"] == "aico_2026-12-08_030000.dump"
    assert b["age_hours"] == 9.0 and backups.alerts(b, None, NOW) == []


def test_stale_and_too_small(tmp_path):
    dump(tmp_path, "aico_old.dump", timedelta(hours=27))
    assert backups.inspect_backups(tmp_path, NOW)["state"] == "stale"
    dump(tmp_path, "aico_new.dump", timedelta(hours=1), size=100)
    b = backups.inspect_backups(tmp_path, NOW)
    assert b["state"] == "too_small"
    assert backups.alerts(b, None, NOW)[0]["code"] == "backup.too_small"


def test_restore_test_due_and_alerts():
    assert backups.restore_test_due(None, NOW)  # never run: due, but not an alert by itself
    passed = {"ok": True, "at": (NOW - timedelta(days=3)).isoformat()}
    assert not backups.restore_test_due(passed, NOW)
    old = {"ok": True, "at": (NOW - timedelta(days=31)).isoformat()}
    assert backups.restore_test_due(old, NOW)
    ok_backup = {"state": "ok"}
    assert backups.alerts(ok_backup, old, NOW) == []
    very_old = {"ok": True, "at": (NOW - timedelta(days=40)).isoformat()}
    assert [a["code"] for a in backups.alerts(ok_backup, very_old, NOW)] == ["restore_test.overdue"]
    failed = {"ok": False, "at": NOW.isoformat(), "problems": ["table agents is empty"],
              "last_pass_at": (NOW - timedelta(days=2)).isoformat()}
    assert [a["code"] for a in backups.alerts(ok_backup, failed, NOW)] == ["restore_test.failed"]
    assert not backups.restore_test_due(failed, NOW)  # the earlier pass still counts for "due"


# ---- the restore test (Docker faked) ------------------------------------------------------------

TOC = """;
; Archive created at 2026-12-08 03:00:01 CET
221; 1259 16390 TABLE public agents aico
222; 1259 16400 TABLE public audit_log aico
223; 1259 16410 TABLE public alembic_version aico
3301; 0 16390 TABLE DATA public agents aico
"""


class FakeDocker:
    def __init__(self, restored=("public.agents", "public.audit_log", "public.alembic_version"), rows=6,
                 revision="0007", docker_up=True):
        self.calls, self.restored, self.rows, self.revision, self.up = [], restored, rows, revision, docker_up

    def __call__(self, cmd, **kw):
        assert cmd[0] == "docker" and kw.get("timeout")
        self.calls.append(cmd)
        out, code = "", 0
        if cmd[1] == "info":
            code = 0 if self.up else 1
        elif cmd[1] == "exec" and "pg_restore" in cmd and "-l" in cmd:
            out = TOC
        elif cmd[1] == "exec" and "psql" in cmd:
            sql = cmd[-1]
            if "information_schema" in sql:
                out = "\n".join(self.restored) + "\n"
            elif "count(*)" in sql:
                out = f"{self.rows}\n"
            elif "alembic_version" in sql:
                out = f"{self.revision}\n"
        return subprocess.CompletedProcess(cmd, code, out, "")


def test_restore_test_passes_and_always_removes_the_container(tmp_path):
    d = FakeDocker()
    r = backups.run_restore_test(dump(tmp_path, "aico_x.dump", timedelta(hours=1)), run=d, sleep=lambda s: None,
                                 expected_revision="0007")
    assert r["ok"], r["problems"]
    assert r["tables"] == 3 and r["tables_restored"] == 3 and r["rows"] == {"agents": 6, "audit_log": 6}
    assert r["revision"] == "0007" and r["file"] == "aico_x.dump"
    assert d.calls[-1] == ["docker", "rm", "-f", backups.TEST_CONTAINER]
    run_cmd = next(c for c in d.calls if c[1] == "run")
    assert "ai-company-postgres" not in run_cmd and f"127.0.0.1:{backups.TEST_PORT}:5432" in run_cmd
    assert not any("ai-company-postgres" in c for c in d.calls)  # never the live container


def test_restore_test_reports_missing_tables_empty_rows_and_wrong_revision(tmp_path):
    d = FakeDocker(restored=("public.agents", "public.alembic_version"), rows=0, revision="0006")
    r = backups.run_restore_test(dump(tmp_path, "aico_x.dump", timedelta(hours=1)), run=d, sleep=lambda s: None,
                                 expected_revision="0007")
    assert not r["ok"]
    text = " | ".join(r["problems"])
    assert "public.audit_log" in text and "agents is empty" in text and "0006" in text
    assert d.calls[-1][:2] == ["docker", "rm"]


def test_restore_test_without_docker_raises(tmp_path):
    with pytest.raises(RuntimeError, match="Docker is not running"):
        backups.run_restore_test(tmp_path / "a.dump", run=FakeDocker(docker_up=False), sleep=lambda s: None)


def test_restore_job_records_result_and_fails_without_retry(db, tmp_path):
    from app.models import AuditLog
    from app.worker_runtime.system_jobs import HANDLERS, SystemJobError
    assert "backup.restore_test" in HANDLERS
    dump(tmp_path, "aico_a.dump", timedelta(hours=2))
    out = backups.restore_test_job(db, {}, "worker-1", directory=tmp_path, run=FakeDocker(), sleep=lambda s: None)
    assert out["ok"] and out["file"] == "aico_a.dump"
    state = backups.restore_test_state(db)
    assert state["ok"] and state["last_pass_at"] == state["at"]
    with pytest.raises(SystemJobError, match="restore test failed"):
        backups.restore_test_job(db, {"file": "../../etc/aico_a.dump"}, "worker-1", directory=tmp_path,
                                 run=FakeDocker(rows=0), sleep=lambda s: None)
    state = backups.restore_test_state(db)
    assert state["ok"] is False and state["last_pass_at"]  # the earlier pass is kept
    actions = [a.action for a in db.query(AuditLog).filter(AuditLog.action.like("backup.%"))]
    assert actions == ["backup.restore_tested", "backup.restore_failed"]
    with pytest.raises(SystemJobError, match="no backup"):
        backups.restore_test_job(db, {}, "w", directory=tmp_path / "empty", run=FakeDocker(), sleep=lambda s: None)


def test_worker_takes_restore_jobs_by_default():
    from app.worker_runtime.settings import WorkerSettings
    assert "backup.restore_test" in WorkerSettings().kind_list()


def test_run_backup_raises_on_failure():
    def run(cmd, **kw):
        assert cmd[0] == "powershell" and cmd[-1].endswith("backup.ps1")
        return subprocess.CompletedProcess(cmd, 1, "", "pg_dump failed (exit 1)")
    with pytest.raises(RuntimeError, match="pg_dump failed"):
        backups.run_backup(run)


# ---- watchdog -------------------------------------------------------------------------------------

HEALTHY = dict(db_ok=True, api_ok=True, running={"api": True, "worker": True, "scheduler": True},
               backup_state="ok", restore_due=False)


def obs(**kw):
    return Observation(**{**HEALTHY, **kw})


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class FakeActions:
    def __init__(self, observations, fail=()):
        self.observations, self.fail, self.repairs, self.notes = list(observations), set(fail), [], []

    def observe(self):
        return self.observations.pop(0) if len(self.observations) > 1 else self.observations[0]

    def repair(self, component):
        self.repairs.append(component)
        if component in self.fail:
            raise RuntimeError("Docker is not running")

    def notify(self, title, text):
        self.notes.append(text)


class MemStore:
    def __init__(self):
        self.history, self.events = {}, []

    def load(self):
        return dict(self.history)

    def save(self, history):
        self.history = history

    def audit(self, action, details):
        self.events.append((action, details["component"]))


@pytest.mark.parametrize("kw, expected", [
    ({}, []),
    ({"backup_state": "stale"}, ["backup"]),
    ({"backup_state": "missing", "restore_due": True}, ["backup"]),  # a backup first, then the test
    ({"restore_due": True}, ["restore_test"]),
    ({"db_ok": False, "backup_state": None, "restore_due": None}, ["postgres"]),
    ({"backup_state": None, "restore_due": None}, []),  # could not check: nothing to do
])
def test_plan_backup_repairs(kw, expected):
    assert [r.component for r in plan_repairs(obs(**kw))] == expected


def test_stale_backup_is_redone_once_and_not_retried_every_five_minutes():
    clock, st = Clock(), MemStore()
    a = FakeActions([obs(backup_state="stale"), obs()])
    r = run_once(a, st, now=clock)
    assert a.repairs == ["backup"] and r.escalated == [] and st.events == [("watchdog.repaired", "backup")]
    a = FakeActions([obs(backup_state="stale")])
    clock.now += timedelta(minutes=5)
    run_once(a, st, now=clock)
    assert a.repairs == []  # tried recently: wait for the gap


def test_failed_backup_pops_up_once_an_hour_at_most():
    clock, st = Clock(), MemStore()
    a = FakeActions([obs(backup_state="stale")], fail={"backup"})
    r = run_once(a, st, now=clock)
    assert r.escalated and "Docker is not running" in a.notes[0]
    for minutes in (5, 30, 55):
        clock.now = NOW + timedelta(minutes=minutes)
        run_once(a, st, now=clock)
    assert a.repairs == ["backup"] and len(a.notes) == 1
    clock.now = NOW + timedelta(minutes=61)
    run_once(a, st, now=clock)
    assert a.repairs == ["backup", "backup"] and len(a.notes) == 2


def test_backup_that_ran_but_left_no_good_file_is_escalated():
    a, st = FakeActions([obs(backup_state="stale"), obs(backup_state="stale")]), MemStore()
    r = run_once(a, st, now=Clock())
    assert r.escalated and "still broken" in r.escalated[0]["reason"]


def test_restore_test_is_queued_at_most_daily():
    clock, st = Clock(), MemStore()
    a = FakeActions([obs(restore_due=True)])
    run_once(a, st, now=clock)
    clock.now += timedelta(hours=3)
    run_once(a, st, now=clock)
    assert a.repairs == ["restore_test"] and a.notes == []
    clock.now += timedelta(hours=22)
    run_once(a, st, now=clock)
    assert a.repairs == ["restore_test", "restore_test"]


def test_failed_restore_test_is_told_once():
    clock, st = Clock(), MemStore()
    failed = obs(restore_failed_at="2026-12-08T04:00:00+00:00", restore_problems=["table agents is empty"])
    a = FakeActions([failed])
    r = run_once(a, st, now=clock)
    assert not r.ok and a.repairs == [] and "agents is empty" in a.notes[0]
    assert st.events == [("watchdog.escalated", "restore_test")]
    clock.now += timedelta(minutes=5)
    run_once(a, st, now=clock)
    assert len(a.notes) == 1
    a.observations = [obs(restore_failed_at="2026-12-09T04:00:00+00:00")]  # a new failed test: told again
    run_once(a, st, now=clock)
    assert len(a.notes) == 2


def test_dry_run_reports_without_remembering():
    st = MemStore()
    a = FakeActions([obs(backup_state="stale", restore_failed_at="2026-12-08T04:00:00+00:00")])
    r = run_once(a, st, now=Clock(), dry_run=True)
    assert r.repaired[0]["dry_run"] == "yes" and a.repairs == [] and a.notes == [] and st.history == {}


def test_windows_observe_with_postgres_down_does_not_crash(monkeypatch):
    """Before 6.1, observe() crashed (unset worker_alive) exactly when PostgreSQL was down."""
    class DownDb:
        def __enter__(self):
            raise RuntimeError("connection refused")

        def __exit__(self, *a):
            return False

    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, '"AI Company OS - x","n/a","Running"', "")

    def no_api(*a, **kw):
        raise OSError("refused")
    monkeypatch.setattr(watchdog.urllib.request, "urlopen", no_api)
    w = watchdog.WindowsActions(session_factory=lambda: DownDb(), run=run, children=lambda p: [],
                                uptime=lambda: timedelta(days=1))
    o = w.observe()
    assert o.db_ok is False and o.worker_alive is None and o.backup_state is None
    assert [r.component for r in plan_repairs(o)] == ["postgres", "api"]


def test_windows_repair_backup_and_restore_queue(monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "Backup written", "")
    queued = []

    class Q:
        def __init__(self, sf):
            pass

        def enqueue(self, spec):
            queued.append(spec)
    monkeypatch.setattr("app.job_queue.SqlJobQueue", Q)
    w = watchdog.WindowsActions(session_factory=None, run=run, children=lambda p: [], sleep=lambda s: None)
    w.repair("backup")
    assert calls[0][0] == "powershell" and calls[0][-1].endswith("backup.ps1")
    w.repair("restore_test")
    w.repair("restore_test")
    assert [q.kind for q in queued] == ["backup.restore_test"] * 2
    assert queued[0].idempotency_key == queued[1].idempotency_key  # same day: the queue keeps one job


def test_ops_shows_backups(client, tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "backup_dir", tmp_path / "none-here")
    r = client.get("/ops")
    assert r.status_code == 200
    body = r.json()
    assert body["backups"]["backups"]["state"] == "missing"  # shown even without the job queue
    assert "backup.missing" in [a["code"] for a in body["backups"]["alerts"]]


def test_backup_alerts_join_the_health_alerts(client, tmp_path, monkeypatch):
    from app import ops
    from app.config import settings
    from app.job_scheduler.health import HealthReport
    monkeypatch.setattr(settings, "backup_dir", tmp_path / "none-here")
    monkeypatch.setattr(ops, "queue_installed", lambda db: True)

    class Q:
        def __init__(self, sf):
            pass

        def stats(self):
            return {"queued": 0}
    monkeypatch.setattr("app.job_queue.SqlJobQueue", Q)
    body = client.get("/ops").json()
    assert body["health"]["ok"] is False
    assert "backup.missing" in [a["code"] for a in body["health"]["alerts"]]

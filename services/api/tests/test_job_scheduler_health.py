"""Milestone 5 lane 3: health check, settings-table stores, restore drill checks and entry points."""
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import control
from app.job_contract import JobState, Schedule
from app.job_scheduler import Scheduler, drill
from app.job_scheduler.health import (AuditSink, MultiSink, StdoutSink, Thresholds, evaluate, health_payload,
                                      run_check)
from app.job_scheduler.store import SettingsCursorStore, SettingsHeartbeatStore
from app.job_scheduler.wiring import audit_events, paused_reader
from app.models import AuditLog
from fakes_scheduler import FakeClock, FakeCursorStore, FakeHeartbeats, FakeQueue, FakeScheduleStore, Pause

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


# ---- acceptance: health flags a stale worker and a growing queue ----------------------------------

def test_healthy_when_workers_beat_and_queue_drains():
    r = evaluate({"queued": 2, "leased": 1, "oldest_queued_s": 30}, {"w1": NOW - timedelta(seconds=20)},
                 NOW, paused=False, previous_queued=3)
    assert r.ok and r.alerts == [] and r.workers == {"w1": 20.0}


def test_stale_worker_is_flagged():
    r = evaluate({"queued": 0}, {"w1": NOW - timedelta(seconds=10), "w2": NOW - timedelta(minutes=10)},
                 NOW, paused=False)
    assert not r.ok
    assert [(a["code"], a["worker"]) for a in r.alerts] == [("worker.stale", "w2")]


def test_no_worker_at_all_with_waiting_jobs_is_flagged():
    r = evaluate({"queued": 1, "oldest_queued_s": 5}, {}, NOW, paused=False)
    assert [a["code"] for a in r.alerts] == ["worker.none"]


def test_growing_queue_is_flagged():
    r = evaluate({"queued": 25, "oldest_queued_s": 60}, {"w1": NOW}, NOW, paused=False, previous_queued=10)
    assert [a["code"] for a in r.alerts] == ["queue.growing"]


def test_stuck_and_backlogged_queue_is_flagged():
    th = Thresholds(queue_max_age_s=600, queue_max_queued=5)
    r = evaluate({"queued": 6, "oldest_queued_s": 601}, {"w1": NOW}, NOW, paused=False, thresholds=th)
    assert sorted(a["code"] for a in r.alerts) == ["queue.backlog", "queue.stuck"]


def test_paused_queue_does_not_alert_but_stale_worker_still_does():
    stats = {"queued": 500, "oldest_queued_s": 99999}
    r = evaluate(stats, {"w1": NOW - timedelta(hours=1)}, NOW, paused=True, previous_queued=0)
    assert r.paused and [a["code"] for a in r.alerts] == ["worker.stale"]
    assert r.queue["queued"] == 500


def test_run_check_with_fake_queue_tracks_growth_between_checks():
    clock = FakeClock(NOW)
    q = FakeQueue(clock)
    hb = FakeHeartbeats({"w1": NOW})
    snap = {"v": None}
    out = io.StringIO()

    def check():
        return run_check(q, hb, Pause(), lambda: snap["v"], lambda v: snap.__setitem__("v", v), StdoutSink(out),
                         now=clock())
    assert check().ok  # empty queue
    from app.job_contract import JobSpec
    for i in range(12):
        q.enqueue(JobSpec(kind="request.run", idempotency_key=f"k{i}"))
    hb.seen["w1"] = clock.advance(minutes=1)
    r = check()
    assert [a["code"] for a in r.alerts] == ["queue.growing"]
    # worker dies: heartbeat stops, queue stuck
    clock.advance(minutes=20)
    r = check()
    assert {a["code"] for a in r.alerts} == {"worker.stale", "queue.stuck"}
    printed = out.getvalue()
    assert '"worker.stale"' in printed and health_payload(r)["ok"] is False


def test_alert_written_as_audit_event(db, engine):
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    r = evaluate({"queued": 1}, {}, NOW, paused=False)
    out = io.StringIO()
    MultiSink(StdoutSink(out), AuditSink(sf)).send(r)
    AuditSink(sf).send(evaluate({"queued": 0}, {"w": NOW}, NOW, paused=False))  # healthy: nothing written
    rows = db.scalars(select(AuditLog).where(AuditLog.action == "health.alert")).all()
    assert len(rows) == 1 and rows[0].actor == "health-check"
    assert rows[0].details["alerts"][0]["code"] == "worker.none"
    assert json.loads(out.getvalue())["ok"] is False


# ---- settings-table stores (real database tables, no migration) ------------------------------------

def test_settings_cursor_store_only_moves_forward(engine):
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    c = SettingsCursorStore(sf)
    assert c.get_cursor("x") is None
    c.set_cursor("x", NOW)
    c.set_cursor("x", NOW - timedelta(hours=1))  # a slower scheduler instance cannot move it back
    assert c.get_cursor("x") == NOW
    c.set_cursor("x", NOW + timedelta(minutes=1))
    assert SettingsCursorStore(sf).get_cursor("x") == NOW + timedelta(minutes=1)


def test_settings_heartbeat_store(engine):
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    hb = SettingsHeartbeatStore(sf)
    hb.beat("worker-1", NOW - timedelta(minutes=5))
    hb.beat("worker-1", NOW)
    hb.beat("worker-2", NOW - timedelta(minutes=9))
    assert hb.last_seen() == {"worker-1": NOW, "worker-2": NOW - timedelta(minutes=9)}
    r = evaluate({"queued": 0}, hb.last_seen(), NOW, paused=False)
    assert [a["worker"] for a in r.alerts] == ["worker-2"]


def test_scheduler_reads_the_real_pause_switch_and_audits(db, engine):
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    q = FakeQueue()
    sched = Scheduler(q, FakeScheduleStore([Schedule(key="s", kind="brain.sync", cron="* * * * *", enabled=True)]),
                      SettingsCursorStore(sf), paused_reader(sf), audit_events(sf))
    sched.tick(NOW)
    control.set_pause(db, True, "test", "founder")
    assert sched.tick(NOW + timedelta(minutes=1)).paused
    assert q.jobs == {}
    control.set_pause(db, False, "", "founder")
    r = sched.tick(NOW + timedelta(minutes=2))
    assert len(r.enqueued) == 2  # both minutes still within the grace window
    actions = db.scalars(select(AuditLog.action).where(AuditLog.actor == "scheduler")).all()
    assert actions.count("schedule.enqueued") == 2


# ---- restore drill (dump/restore simulated on the fake queue; the script does it on PostgreSQL) -----

def test_restore_drill_keeps_schedules_and_queued_jobs_without_redoing_work():
    clock = FakeClock(NOW)
    q, cursors = FakeQueue(clock), FakeCursorStore()
    schedules = FakeScheduleStore([Schedule(key="brain-sync-nightly", kind="brain.sync", cron="15 3 * * *")])
    manifest = drill.seed(q, schedules, cursors, now=NOW)
    snapshot = (q.dump(), dict(cursors.cursors), dict(schedules.items))
    # disaster: everything after the backup is lost / changed
    q.restore({"jobs": {}, "by_key": {}})
    cursors.cursors.clear()
    schedules.items.clear()
    assert drill.verify(q, schedules, cursors, manifest)  # verify notices the damage
    # restore the backup
    q.restore(snapshot[0])
    cursors.cursors.update(snapshot[1])
    schedules.items.update(snapshot[2])
    assert drill.verify(q, schedules, cursors, manifest) == []
    assert q.jobs[manifest["succeeded"]["id"]].state == JobState.SUCCEEDED
    assert len(q.jobs) == 2  # verify's re-enqueue returned the existing job, nothing new


def test_restore_drill_refuses_live_database_names():
    with pytest.raises(SystemExit):
        drill._guard("postgresql+psycopg://aico:x@127.0.0.1:5433/aico")
    drill._guard("postgresql+psycopg://aico:x@127.0.0.1:5544/aico_drill")
    drill._guard("sqlite:///tmp/test.db")


# ---- standalone entry points ------------------------------------------------------------------------

API_DIR = Path(__file__).resolve().parents[1]


def _run(tmp_path, module, *args, without_queue=False):
    env = {"DATABASE_URL": f"sqlite:///{tmp_path / 'entrypoint.db'}", "PATH": os.environ.get("PATH", ""),
           "MODEL_MODE": "mock", "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": ""}
    for k in ("SYSTEMROOT", "WINDIR"):  # Windows: without these, Python cannot load its socket layer
        if os.environ.get(k):
            env[k] = os.environ[k]
    command = ["-m", module, *args]
    if without_queue:
        # Block the import only in this subprocess and run the real module entry point.
        runner = """
import runpy
import sys

sys.modules["app.job_queue"] = None
sys.argv.pop(0)
runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
"""
        command = ["-c", runner, module, *args]
    return subprocess.run([sys.executable, *command], capture_output=True, text=True, timeout=60,
                          env=env, cwd=str(API_DIR))


def test_scheduler_check_entry_point_validates_defaults(tmp_path):
    p = _run(tmp_path, "app.job_scheduler", "--check")
    assert p.returncode == 0, p.stderr
    assert "brain-sync-nightly" in p.stdout and "enabled=False" in p.stdout


def test_entry_points_exit_cleanly_without_the_queue(tmp_path):
    p = _run(tmp_path, "app.job_scheduler", "--once", without_queue=True)
    assert p.returncode == 2 and "lane 1" in p.stderr
    h = _run(tmp_path, "app.job_scheduler.health", without_queue=True)
    assert h.returncode == 2
    assert json.loads(h.stdout)["ok"] is False


def test_health_error_message_never_shows_a_database_password(monkeypatch, capsys):
    from app.job_scheduler import health, wiring

    def boom(*a, **k):
        raise RuntimeError("could not connect to postgresql+psycopg://aico:s3cr3t-pw@127.0.0.1:5433/aico")
    monkeypatch.setattr(wiring, "load_runtime", boom)
    assert health.main([]) == 2
    out = capsys.readouterr().out
    assert "s3cr3t-pw" not in out and "***@" in out

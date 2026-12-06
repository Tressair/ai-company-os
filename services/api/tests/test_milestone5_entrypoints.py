"""Exercise the operational entry points against one isolated SQL database."""

import json
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import db as database
from app.config import settings
from app.job_contract import Schedule, occurrence_key
from app.job_queue import ScheduleStore, build_queue
from app.job_scheduler import scheduler
from app.job_scheduler.__main__ import main as scheduler_main
from app.job_scheduler.health import main as health_main
from app.job_scheduler.store import SettingsCursorStore
from app.models import AuditLog
from app.worker_runtime import __main__ as worker_cli


def test_scheduled_vault_sync_reaches_worker_and_health(engine, monkeypatch, capsys):
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "database_url", engine.url.render_as_string(hide_password=False))
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setenv("WORKER_QUEUE_FACTORY", "app.job_queue:default_queue")
    monkeypatch.setenv("WORKER_ID", "entrypoint-test-worker")
    monkeypatch.setenv("WORKER_KINDS", "brain.sync")
    settings.brain_dir.mkdir()
    (settings.brain_dir / "test-note.md").write_text("# Test note\n\nA scheduled vault sync.\n", encoding="utf-8")

    due = datetime(2026, 12, 5, 3, tzinfo=timezone.utc)

    class SchedulerDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return due.astimezone(tz)

    monkeypatch.setattr(scheduler, "datetime", SchedulerDateTime)
    key = "test-scheduled-vault-sync"
    schedules = ScheduleStore(sessions)
    schedules.upsert(Schedule(key=key, kind="brain.sync", cron="0 3 * * *", tz="UTC", payload={}))
    schedules.enable(key)
    SettingsCursorStore(sessions).set_cursor(key, due - timedelta(minutes=1))

    assert scheduler_main(["--once"]) == 0
    jobs = json.loads(capsys.readouterr().out)["enqueued"]
    assert [(job["kind"], job["key"]) for job in jobs] == [("brain.sync", occurrence_key(key, due))]

    assert health_main(["--stdout-only"]) == 1
    health = json.loads(capsys.readouterr().out)
    assert "worker.none" in {alert["code"] for alert in health["alerts"]}

    class StopWhenIdle(Event):
        def wait(self, timeout=None):
            self.set()
            return True

    monkeypatch.setattr(worker_cli, "threading", SimpleNamespace(Event=StopWhenIdle))
    monkeypatch.setattr(worker_cli, "signal", SimpleNamespace(SIGINT=2, signal=lambda *_: None))
    assert worker_cli.main([]) == 0
    queue = build_queue(sessions)
    assert queue.stats()["succeeded"] == 1
    with sessions() as session:
        syncs = session.scalars(select(AuditLog).where(AuditLog.action == "brain.synced")).all()
        assert [sync.actor for sync in syncs] == ["worker:entrypoint-test-worker"]

    assert scheduler_main(["--once"]) == 0
    assert json.loads(capsys.readouterr().out)["enqueued"] == []
    assert health_main(["--stdout-only"]) == 0
    health = json.loads(capsys.readouterr().out)
    assert health["ok"]
    assert health["workers"] == {}  # the worker stopped cleanly and removed its own heartbeat

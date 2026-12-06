"""The queue fallback on a real database that is not migrated yet.

Before go-live the live database has neither migration 0006 (`jobs`, `schedules`) nor 0007
(`jobs.leased_at`). Every entry point must then say so and stop cleanly, instead of crashing or failing
on every loop. This replaces the old lane-3 test "entry points exit cleanly without the queue", which
could only run when the `app.job_queue` module itself was missing, and so was always skipped.

Each case runs on a temporary SQLite file and, when TEST_DATABASE_URL points at PostgreSQL, on a separate
temporary PostgreSQL database created next to the test database (its name still contains "test") and
dropped afterwards. The live `aico` database is never used.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import inspect
from sqlalchemy.orm import sessionmaker

from app import control, ops
from app.config import settings
from app.db import make_engine
from app.job_queue import SqlJobQueue, schema_problem
from app.job_scheduler.wiring import QueueNotAvailable, load_runtime

from test_job_queue_migration import _pg_url, _sqlite_url, alembic_cfg

API_DIR = Path(__file__).resolve().parents[1]

# (revision the database is left at, what must be reported missing)
CASES = [("0005", "migrations 0006 and 0007"), ("0006", "migration 0007 (jobs.leased_at)")]


@pytest.fixture(params=["sqlite", "postgresql"])
def backend(request, tmp_path, monkeypatch):
    if request.param == "sqlite":
        url, cleanup = _sqlite_url(tmp_path), None
    else:
        made = _pg_url()
        if made is None:
            pytest.skip("needs PostgreSQL (set TEST_DATABASE_URL)")
        url, base, name = made

        def cleanup():
            admin = make_engine(base).execution_options(isolation_level="AUTOCOMMIT")
            with admin.connect() as c:
                c.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            admin.dispose()
    monkeypatch.setattr(settings, "database_url", url)  # migrations/env.py reads this
    yield url
    if cleanup:
        cleanup()


def migrated_to(url: str, revision: str):
    command.upgrade(alembic_cfg(), revision)
    return make_engine(url)


def run(url: str, *args: str) -> subprocess.CompletedProcess:
    env = {"DATABASE_URL": url, "PATH": os.environ.get("PATH", ""), "MODEL_MODE": "mock",
           "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "", "FOUNDER_TOKEN": "x"}
    for k in ("SYSTEMROOT", "WINDIR"):  # Windows: without these, Python cannot load its socket layer
        if os.environ.get(k):
            env[k] = os.environ[k]
    return subprocess.run([sys.executable, "-m", *args], capture_output=True, text=True, timeout=120,
                          env=env, cwd=str(API_DIR))


@pytest.mark.parametrize("revision,missing", CASES)
def test_schema_check_names_what_is_missing(backend, revision, missing):
    engine = migrated_to(backend, revision)
    try:
        problem = schema_problem(engine)
        assert problem is not None and missing in problem
        assert SqlJobQueue(sessionmaker(bind=engine)).schema_problem() == problem
        with pytest.raises(QueueNotAvailable, match="alembic upgrade head"):
            load_runtime(backend, need_schedules=True)
    finally:
        engine.dispose()
    command.upgrade(alembic_cfg(), "head")
    engine = make_engine(backend)
    try:
        assert schema_problem(engine) is None  # after `alembic upgrade head` the queue is ready
    finally:
        engine.dispose()


@pytest.mark.parametrize("revision,missing", CASES)
def test_operations_api_reports_it_and_the_emergency_stop_still_pauses(backend, revision, missing):
    engine = migrated_to(backend, revision)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        status = ops.status(db)
        assert status["queue_installed"] is False and missing in status["note"]
        with pytest.raises(ops.QueueNotInstalled, match=missing.split(" (")[0]):
            ops.set_schedule(db, "daily-report", True, "founder")
        stop = ops.emergency_stop(db, "founder", "test")
        assert stop["pause"]["paused"] is True and stop["cancelled_jobs"] == []
        assert control.is_paused(db)
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize("revision,missing", CASES)
def test_worker_scheduler_and_health_exit_cleanly(backend, revision, missing):
    migrated_to(backend, revision).dispose()
    for args in (("app.worker_runtime", "--check"), ("app.worker_runtime", "--once"),
                 ("app.job_scheduler", "--once")):
        p = run(backend, *args)
        assert p.returncode == 2, (args, p.stdout, p.stderr)
        assert missing in p.stderr and "alembic upgrade head" in p.stderr, (args, p.stderr)
        assert "Traceback" not in p.stderr, (args, p.stderr)
    h = run(backend, "app.job_scheduler.health", "--stdout-only")
    assert h.returncode == 2, (h.stdout, h.stderr)
    body = json.loads(h.stdout)
    assert body["ok"] is False and missing in json.dumps(body)
    # nothing was created behind the founder's back: the database is still at the same revision
    engine = make_engine(backend)
    try:
        assert ("jobs" in inspect(engine).get_table_names()) == (revision != "0005")
    finally:
        engine.dispose()

"""Milestone 5, lane 1: migration 0006 on a fresh database and on one that already has data (0005).
Runs on a temporary SQLite file, and also on PostgreSQL when TEST_DATABASE_URL points at one (a separate,
temporary database is created next to the test database and dropped afterwards)."""
import os
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.db import make_engine
from app.job_contract import JobSpec, JobState, Schedule
from app.job_queue import JobRow, ScheduleRow, ScheduleStore, SqlJobQueue

API_DIR = Path(__file__).resolve().parents[1]


def alembic_cfg() -> Config:
    cfg = Config()  # no ini file: env.py then leaves the test run's logging alone
    cfg.set_main_option("script_location", str(API_DIR / "migrations"))
    return cfg


def _sqlite_url(tmp_path):
    return f"sqlite:///{tmp_path / 'migrate.db'}"


def _pg_url():
    base = os.environ.get("TEST_DATABASE_URL") or ""
    if not base.startswith("postgresql"):
        return None
    url = make_url(base)
    name = f"{url.database}_mig_{uuid.uuid4().hex[:8]}"  # still contains 'test'
    admin = make_engine(url.render_as_string(hide_password=False)).execution_options(isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.exec_driver_sql(f'CREATE DATABASE "{name}"')
    admin.dispose()
    return url.set(database=name).render_as_string(hide_password=False), base, name


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request, tmp_path, monkeypatch):
    if request.param == "sqlite":
        url = _sqlite_url(tmp_path)
        cleanup = None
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


def _columns(engine, table):
    return {c["name"] for c in inspect(engine).get_columns(table)}


def _queue_round_trip(engine):
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    q = SqlJobQueue(Session)
    job = q.enqueue(JobSpec(kind="request.run", idempotency_key="mig-1", payload={"root_id": 1}))
    assert q.enqueue(JobSpec(kind="request.run", idempotency_key="mig-1")).id == job.id
    lease = q.claim("w")
    assert q.complete(lease, {"ok": True}).state == JobState.SUCCEEDED
    store = ScheduleStore(Session)
    assert store.upsert(Schedule(key="nightly", kind="brain.sync", cron="0 3 * * *")).enabled is False


def test_fresh_database_upgrades_to_head(db_url):
    command.upgrade(alembic_cfg(), "head")
    engine = make_engine(db_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert {"jobs", "schedules", "projects", "audit_log"} <= tables
        # the migration and the ORM models describe the same columns
        assert _columns(engine, "jobs") == set(JobRow.__table__.columns.keys())
        assert _columns(engine, "schedules") == set(ScheduleRow.__table__.columns.keys())
        uniques = {tuple(u["column_names"]) for u in inspect(engine).get_unique_constraints("jobs")}
        indexes = {tuple(i["column_names"]) for i in inspect(engine).get_indexes("jobs") if i.get("unique")}
        assert ("idempotency_key",) in uniques | indexes
        with engine.connect() as c:
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0010"
        _queue_round_trip(engine)
    finally:
        engine.dispose()


def test_existing_database_keeps_its_data(db_url):
    cfg = alembic_cfg()
    command.upgrade(cfg, "0005")
    engine = make_engine(db_url)
    try:
        with engine.begin() as c:
            c.execute(text("INSERT INTO projects (key, name, kind, status, description, default_branch, created_at) "
                           "VALUES ('keep-me', 'Keep me', 'internal', 'active', '', 'main', CURRENT_TIMESTAMP)"))
        assert "jobs" not in inspect(engine).get_table_names()

        command.upgrade(cfg, "head")
        inspect(engine).clear_cache()
        with engine.connect() as c:
            assert c.execute(text("SELECT name FROM projects WHERE key = 'keep-me'")).scalar() == "Keep me"
        _queue_round_trip(engine)

        command.downgrade(cfg, "0005")  # drops only the two new tables
        insp = inspect(engine)
        assert "jobs" not in insp.get_table_names() and "schedules" not in insp.get_table_names()
        with engine.connect() as c:
            assert c.execute(text("SELECT count(*) FROM projects WHERE key = 'keep-me'")).scalar() == 1

        command.upgrade(cfg, "head")  # and it can be applied again
        assert {"jobs", "schedules"} <= set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_tressair_rows_become_read_and_write(db_url):
    """0009: databases seeded before the founder's read-and-write rule (2026-12-08) lose the 'read-only' text."""
    from app.seed import seed
    command.upgrade(alembic_cfg(), "0008")
    engine = make_engine(db_url)
    try:
        with sessionmaker(bind=engine)() as db:
            seed(db)
        with engine.begin() as c:   # as an old database had it
            c.execute(text("UPDATE projects SET description = 'Existing AI-run business on n8n Cloud. Connected "
                           "read-only; its own rules apply.' WHERE key = 'tressair'"))
            c.execute(text("UPDATE integrations SET config = '{\"instance\": \"<n8n instance>\", \"mode\": "
                           "\"read-only\"}' WHERE name = 'n8n'"))
        command.upgrade(alembic_cfg(), "head")
        with engine.connect() as c:
            desc = c.execute(text("SELECT description FROM projects WHERE key = 'tressair'")).scalar()
            cfg = c.execute(text("SELECT config FROM integrations WHERE name = 'n8n'")).scalar()
        assert "read and write" in desc and "read-only" not in desc
        assert "read-write" in str(cfg) and "read-only" not in str(cfg)
    finally:
        engine.dispose()

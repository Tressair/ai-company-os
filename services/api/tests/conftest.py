"""Tests run on a temporary SQLite file by default.
Set TEST_DATABASE_URL to a PostgreSQL URL to run the same suite against Postgres
(the tables in that database are dropped and recreated for every test)."""
import os

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import Base, get_db, install_pg_guards, make_engine
from app.main import app
from app.seed import seed
from sqlalchemy.orm import sessionmaker

TOKEN = "test-founder-token"


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch, tmp_path):
    """Tests never see real keys or budgets from .env, so they can never spend money."""
    from pydantic import SecretStr
    monkeypatch.setattr(settings, "anthropic_api_key", SecretStr(""))
    monkeypatch.setattr(settings, "openai_api_key", SecretStr(""))
    for k in ("budget_monthly_usd", "budget_daily_usd", "budget_per_request_usd"):
        monkeypatch.setattr(settings, k, 0.0)
    monkeypatch.setattr(settings, "testrunner_enabled", False)  # unit tests never start containers
    monkeypatch.setattr(settings, "brain_dir", tmp_path / "Company-Brain")  # never the real vault
    monkeypatch.setattr(settings, "skills_dir", tmp_path / "skills")  # never the founder's installed skills
    monkeypatch.setattr(settings, "embeddings_enabled", False)  # never load the real model in tests
    monkeypatch.setattr(settings, "background_runs", False)  # requests run inline, so tests see results at once
    # The worker and scheduler entry points wait for the app's own database (app.db.engine, from .env) before
    # anything else. Tests must never contact it (on the PC that is the live PostgreSQL): answer at once.
    # test_wait_for_database.py imports the real function directly, so it still tests it.
    import app.db
    monkeypatch.setattr(app.db, "wait_for_database", lambda *args, **kwargs: True)
    monkeypatch.setattr(settings, "model_mode", "mock")  # MODEL_MODE=live in .env must never reach a test
    # never the real backups folder; one fresh backup, so /ops health is not about backups unless a test says so
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    (backup_dir / "aico_test.dump").write_bytes(b"x" * 2048)
    monkeypatch.setattr(settings, "backup_dir", backup_dir)
    monkeypatch.setattr(settings, "offsite_dir", None)  # the PC's off-site folder and key never reach a test
    monkeypatch.setattr(settings, "offsite_key", SecretStr(""))
    monkeypatch.setattr(settings, "founder_totp_secret", SecretStr(""))  # remote-access settings off in tests
    monkeypatch.setattr(settings, "remote_access", False)
    monkeypatch.setattr(settings, "cookie_secure", False)
    monkeypatch.setattr(settings, "shopify_shop", "")  # the real TRESSAIR store never reaches a test
    monkeypatch.setattr(settings, "shopify_client_id", "")
    monkeypatch.setattr(settings, "shopify_client_secret", SecretStr(""))
    monkeypatch.setattr(settings, "shopify_access_token", SecretStr(""))
    monkeypatch.setattr(settings, "n8n_base_url", "")  # the real n8n instance never reaches a test
    monkeypatch.setattr(settings, "n8n_api_key", SecretStr(""))
    monkeypatch.setattr(settings, "n8n_webhook_secret", SecretStr(""))
    monkeypatch.setattr(settings, "store_writes_enabled", False)  # no test can write to a real store
    monkeypatch.setattr(settings, "store_proposal_token", SecretStr(""))
    from app import ops_history  # the PC's real logs, history and disk never reach a test
    monkeypatch.setattr(ops_history, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(ops_history, "HISTORY", tmp_path / "logs" / "health-history.jsonl")
    monkeypatch.setattr(ops_history, "DISK_LOW_GB", 0.0)
    from app import embeddings
    embeddings.set_embedder(None)  # keyword search by default; test_brain.py switches on a stand-in
    yield
    embeddings.set_embedder(None)


_checked_servers: dict[str, str] = {}


def _shared_server(eng) -> str:
    """Tests may only use a disposable PostgreSQL server: one that holds nothing but test databases.
    2026-12-12: a test run against a throwaway database on the live server made the live PostgreSQL stop
    answering for 18 minutes (the watchdog restarted it). A database name with "test" in it is not enough;
    the whole server must be a test server (GitHub CI's, or a container started just for the tests)."""
    key = f"{eng.url.host}:{eng.url.port}"
    if key not in _checked_servers:
        with eng.connect() as conn:
            others = [r[0] for r in conn.exec_driver_sql(
                "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' "
                "AND strpos(lower(datname), 'test') = 0 ORDER BY datname")]
        _checked_servers[key] = "" if not others else (
            f"refusing to run tests on PostgreSQL server {key}: it also holds {', '.join(others)}, so it is not "
            "a disposable test server (production is never a test environment). Use GitHub CI's postgres-tests, "
            "or a container started only for the tests.")
    return _checked_servers[key]


@pytest.fixture()
def engine(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'test.db'}"
    eng = make_engine(url)
    if os.environ.get("REQUIRE_POSTGRES_TESTS") == "1" and eng.dialect.name != "postgresql":
        eng.dispose()
        pytest.fail("REQUIRE_POSTGRES_TESTS=1 requires a PostgreSQL TEST_DATABASE_URL")
    if eng.dialect.name != "sqlite" and "test" not in (eng.url.database or ""):
        # Safety: the suite drops every table, so never run it against a real database.
        raise RuntimeError(f"refusing to run tests on database {eng.url.database!r}: name must contain 'test'")
    if eng.dialect.name == "postgresql":
        problem = _shared_server(eng)
        if problem:
            eng.dispose()
            raise RuntimeError(problem)
        with eng.begin() as conn:
            conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    with eng.begin() as conn:
        install_pg_guards(conn)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture()
def db(engine):
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    session = Session()
    seed(session)
    yield session
    session.close()


@pytest.fixture()
def client(db, monkeypatch):
    monkeypatch.setattr(settings, "founder_token", TOKEN)
    monkeypatch.setattr(settings, "model_mode", "mock")
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.headers.update({"Authorization": f"Bearer {TOKEN}"})
    yield c
    app.dependency_overrides.clear()

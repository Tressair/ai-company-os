import logging
import time

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


def make_engine(url: str) -> Engine:
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


engine = make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def wait_for_database(bind: Engine | None = None, timeout_s: float = 300.0, interval_s: float = 5.0,
                      log: logging.Logger | None = None, sleep=time.sleep, clock=time.monotonic) -> bool:
    """Wait until the database answers. True when it does, False after timeout_s.

    The worker and scheduler call this first. After a PC start, Docker brings PostgreSQL up a few minutes after
    the scheduled tasks start them, and their first query used to fail and end the process until the watchdog
    restarted it (9-12 Dec 2026). Only connection errors are retried; anything else is raised.
    """
    bind = bind or engine
    deadline = clock() + timeout_s
    warned = False
    while True:
        try:
            with bind.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
            if warned and log:
                log.info("database answers now")
            return True
        except OperationalError as error:
            if clock() >= deadline:
                return False
            if not warned and log:
                log.warning("database not answering yet (%s); waiting up to %ss", type(error.orig).__name__,
                            int(timeout_s))
                warned = True
            sleep(interval_s)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# PostgreSQL guard: the audit log can only grow. UPDATE, DELETE and TRUNCATE raise an error.
AUDIT_GUARD_STATEMENTS = [
    """
    CREATE OR REPLACE FUNCTION audit_log_immutable() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'audit_log is append-only';
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS audit_log_no_change ON audit_log",
    """
    CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_immutable()
    """,
    "DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log",
    """
    CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_immutable()
    """,
]


def install_pg_guards(connection) -> None:
    """Install database-level protections. No-op on SQLite (used only in tests)."""
    if connection.dialect.name != "postgresql":
        return
    for stmt in AUDIT_GUARD_STATEMENTS:
        connection.exec_driver_sql(stmt)

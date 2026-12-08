"""Backup health and the automatic restore test (Milestone 6, phase 6.1).

The nightly Windows task "AI Company OS - nightly DB backup" runs `infra\\backup.ps1` at 03:00 and writes
`backups\\aico_<stamp>.dump`. Until now nobody noticed when it did not run (for example Docker was not
running). This module answers three questions, at no cost and without touching the live database:

1. Is there a recent, sane backup?  `inspect_backups()` -> state ok / stale / missing / too_small.
2. Can the newest backup actually be restored?  `run_restore_test()` restores it into a throwaway
   PostgreSQL container (never the live one), checks that every table in the dump came back, that the
   migration version matches and that the agents are there, then removes the container.
3. When did that last pass?  `restore_test_state()` (a `settings` row, written by `record_restore_test()`).

Who acts on it:
- `/ops` shows the state and raises `backup.*` / `restore_test.*` alerts (Operations page, Backups card).
- The watchdog (app/watchdog.py) repairs a missing or stale backup by running the backup script itself, and
  queues a `backup.restore_test` job for the worker when the last passing test is older than
  `RESTORE_EVERY` (so the monthly restore test needs no schedule to be switched on). It pops up only when
  the repair or the test fails.

    uv run python -m app.backups status                 # JSON: backups + last restore test
    uv run python -m app.backups restore-test [--file backups\\aico_<stamp>.dump]
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .config import PROJECT_ROOT

BACKUP_DIR = PROJECT_ROOT / "backups"
BACKUP_SCRIPT = PROJECT_ROOT / "infra" / "backup.ps1"
PATTERN = "aico_*.dump"
STALE_AFTER = timedelta(hours=26)       # nightly at 03:00, plus slack for a PC that starts late
MIN_BYTES = 1024                        # the same floor backup.ps1 itself uses
RESTORE_EVERY = timedelta(days=30)      # the monthly restore test (docs/SECURITY.md section 7)
RESTORE_KEY = "backup.restore_test"     # settings row with the last restore test result
RESTORE_JOB = "backup.restore_test"     # job kind run by the worker
TEST_CONTAINER = "aico-restore-test"    # never the live ai-company-postgres
TEST_IMAGE = "pgvector/pgvector:pg16"   # the image the live database already uses: no new download
TEST_PORT = 5545
TEST_DB = "aico_restore_test"
# Tables that must hold rows in any real backup of this system.
MUST_HAVE_ROWS = ("agents", "audit_log")


def _utc(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc)


def _iso(d: datetime | None) -> str | None:
    return d.isoformat(timespec="seconds") if d else None


def inspect_backups(directory: Path = BACKUP_DIR, now: datetime | None = None) -> dict[str, Any]:
    """Pure read of the backup folder. Newest file decides the state."""
    now = now or datetime.now(timezone.utc)
    files = []
    if directory.is_dir():
        for p in directory.glob(PATTERN):
            try:
                st = p.stat()
            except OSError:
                continue
            files.append((st.st_mtime, st.st_size, p))
    if not files:
        return {"state": "missing", "count": 0, "newest": None, "at": None, "age_hours": None,
                "size_bytes": None, "directory": str(directory)}
    files.sort(key=lambda f: f[0])
    mtime, size, path = files[-1]
    at = _utc(mtime)
    age = now - at
    state = "too_small" if size < MIN_BYTES else "stale" if age > STALE_AFTER else "ok"
    return {"state": state, "count": len(files), "newest": path.name, "path": str(path), "at": _iso(at),
            "age_hours": round(age.total_seconds() / 3600, 1), "size_bytes": size, "directory": str(directory)}


def restore_test_state(db) -> dict[str, Any] | None:
    from .models import Setting
    row = db.get(Setting, RESTORE_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else None


def last_pass_at(state: dict[str, Any] | None) -> datetime | None:
    if not state:
        return None
    raw = state.get("last_pass_at") or (state.get("at") if state.get("ok") else None)
    return datetime.fromisoformat(raw) if raw else None


def last_offsite_pass_at(state: dict[str, Any] | None) -> datetime | None:
    raw = (state or {}).get("last_offsite_pass_at")
    return datetime.fromisoformat(raw) if raw else None


def restore_test_due(state: dict[str, Any] | None, now: datetime, offsite_on: bool = False) -> bool:
    """Due when no test passed within RESTORE_EVERY. With the off-site copy set up, also due until a test has
    passed against the off-site copy itself: a test that fell back to the local file (off-site folder missing
    or still empty) does not count for it, so the off-site copy is not left untested for another month."""
    passed = last_pass_at(state)
    if passed is None or now - passed > RESTORE_EVERY:
        return True
    if offsite_on:
        off = last_offsite_pass_at(state)
        return off is None or now - off > RESTORE_EVERY
    return False


def alerts(backups: dict[str, Any], restore: dict[str, Any] | None, now: datetime) -> list[dict[str, Any]]:
    """Alerts for /ops. A restore test that has never run is not an alert in itself: the watchdog queues
    one; only a failed test, or one overdue by more than a week past the month, is."""
    out: list[dict[str, Any]] = []
    st = backups.get("state")
    if st == "missing":
        out.append({"code": "backup.missing", "directory": backups.get("directory")})
    elif st == "stale":
        out.append({"code": "backup.stale", "newest": backups.get("newest"), "age_hours": backups.get("age_hours"),
                    "limit_hours": STALE_AFTER.total_seconds() / 3600})
    elif st == "too_small":
        out.append({"code": "backup.too_small", "newest": backups.get("newest"), "size_bytes": backups.get("size_bytes")})
    if restore and restore.get("ok") is False:
        out.append({"code": "restore_test.failed", "at": restore.get("at"), "file": restore.get("file"),
                    "problems": restore.get("problems", [])[:5]})
    passed = last_pass_at(restore)
    if passed is not None and now - passed > RESTORE_EVERY + timedelta(days=7):
        out.append({"code": "restore_test.overdue", "last_pass_at": _iso(passed)})
    return out


def summary(db, directory: Path = BACKUP_DIR, now: datetime | None = None) -> dict[str, Any]:
    from . import offsite
    from .config import settings
    now = now or datetime.now(timezone.utc)
    b = inspect_backups(directory, now)
    r = restore_test_state(db)
    key = settings.offsite_key.get_secret_value()
    o = offsite.status(directory, settings.offsite_dir, key)
    due = restore_test_due(r, now, offsite.configured(settings.offsite_dir, key))
    return {"backups": b, "restore_test": r, "restore_test_due": due, "offsite": o,
            "alerts": alerts(b, r, now) + offsite.alerts(o)}


# ---- the restore test ---------------------------------------------------------------------------

Runner = Callable[..., subprocess.CompletedProcess]
_TOC_TABLE = re.compile(r"^\d+;\s*\d+\s+\d+\s+TABLE\s+(?!DATA\s)(\S+)\s+(\S+)\s+", re.M)


def _toc_tables(toc: str) -> set[str]:
    """Table names from `pg_restore -l` (lines like `221; 1259 16390 TABLE public agents aico`)."""
    return {f"{schema}.{name}" for schema, name in _TOC_TABLE.findall(toc)}


def run_restore_test(dump: Path, run: Runner = subprocess.run, sleep: Callable[[float], None] = time.sleep,
                     expected_revision: str | None = None) -> dict[str, Any]:
    """Restore `dump` into a throwaway container and check it. Never raises for a failed check: the result
    says ok False with the problems. Raises only when Docker itself cannot be used (then nothing was tested)."""
    started = datetime.now(timezone.utc)
    password = secrets.token_hex(12)  # throwaway, never saved
    problems: list[str] = []
    details: dict[str, Any] = {}

    def dk(*args: str, timeout: int = 300, check: bool = False) -> subprocess.CompletedProcess:
        p = run(["docker", *args], capture_output=True, text=True, timeout=timeout)
        if check and p.returncode != 0:
            raise RuntimeError(f"docker {args[0]} failed: {(p.stderr or p.stdout or '').strip()[:200]}")
        return p

    def psql(sql: str) -> str:
        p = dk("exec", TEST_CONTAINER, "psql", "-U", "drill", "-d", TEST_DB, "-At", "-c", sql, check=True)
        return p.stdout or ""

    if dk("info", timeout=60).returncode != 0:
        raise RuntimeError("Docker is not running: restore test not run")
    dk("rm", "-f", TEST_CONTAINER, timeout=60)
    try:
        dk("run", "-d", "--name", TEST_CONTAINER, "-e", "POSTGRES_USER=drill", "-e", f"POSTGRES_PASSWORD={password}",
           "-e", f"POSTGRES_DB={TEST_DB}", "-p", f"127.0.0.1:{TEST_PORT}:5432", TEST_IMAGE, check=True)
        for _ in range(60):
            if dk("exec", TEST_CONTAINER, "pg_isready", "-U", "drill", "-d", TEST_DB, timeout=30).returncode == 0:
                break
            sleep(1)
        else:
            raise RuntimeError("throwaway PostgreSQL did not start")
        sleep(2)  # the image restarts once after its first init
        dk("cp", str(dump), f"{TEST_CONTAINER}:/tmp/test.dump", check=True)
        toc = dk("exec", TEST_CONTAINER, "pg_restore", "-l", "/tmp/test.dump", check=True).stdout or ""
        expected = _toc_tables(toc)
        if not expected:
            problems.append("the backup lists no tables")
        p = dk("exec", TEST_CONTAINER, "pg_restore", "-U", "drill", "-d", TEST_DB, "--no-owner", "--no-privileges",
               "/tmp/test.dump", timeout=180)  # well inside the worker's 5-minute lease
        details["pg_restore_exit"] = p.returncode
        restored = {line.strip() for line in psql(
            "select table_schema || '.' || table_name from information_schema.tables "
            "where table_schema not in ('pg_catalog','information_schema')").splitlines() if line.strip()}
        missing = sorted(expected - restored)
        if missing:
            problems.append("tables missing after restore: " + ", ".join(missing[:10]))
        details["tables"] = len(expected)
        details["tables_restored"] = len(expected & restored)
        rows: dict[str, int] = {}
        for t in MUST_HAVE_ROWS:
            if f"public.{t}" in restored:
                rows[t] = int((psql(f"select count(*) from public.{t}").strip() or "0"))
                if rows[t] == 0:
                    problems.append(f"table {t} is empty")
            else:
                problems.append(f"table {t} not in the backup")
        details["rows"] = rows
        if "public.alembic_version" in restored:
            rev = psql("select version_num from public.alembic_version").strip()
            details["revision"] = rev
            if expected_revision and rev != expected_revision:
                problems.append(f"migration {rev or 'none'} in the backup, live database is at {expected_revision}")
        else:
            problems.append("no migration version in the backup")
    except RuntimeError as e:
        problems.append(str(e))
    finally:
        dk("rm", "-f", TEST_CONTAINER, timeout=120)
    took = (datetime.now(timezone.utc) - started).total_seconds()
    return {"ok": not problems, "at": _iso(started), "file": dump.name, "seconds": round(took, 1),
            "problems": problems, **details}


def record_restore_test(db, result: dict[str, Any], actor: str) -> dict[str, Any]:
    """Keep the result in `settings` (with the last passing time) and write it to the audit log."""
    from .audit import record
    from .models import Setting
    row = db.get(Setting, RESTORE_KEY)
    previous = dict(row.value) if row and isinstance(row.value, dict) else {}
    value = dict(result)
    value["last_pass_at"] = result["at"] if result.get("ok") else previous.get("last_pass_at")
    # Kept apart: only a pass against the decrypted off-site copy proves that copy (see restore_test_due).
    value["last_offsite_pass_at"] = (result["at"] if result.get("ok") and result.get("source") == "offsite"
                                     else previous.get("last_offsite_pass_at"))
    if row is None:
        db.add(Setting(key=RESTORE_KEY, value=value))
    else:
        row.value = value
    record(db, actor, "backup.restore_tested" if result.get("ok") else "backup.restore_failed", "system", result)
    db.commit()
    return value


def live_revision(db) -> str | None:
    from sqlalchemy import text
    try:
        return db.execute(text("select version_num from alembic_version")).scalar()
    except Exception:  # noqa: BLE001 - SQLite test databases have no alembic table
        db.rollback()
        return None


def restore_test_job(db, payload: dict[str, Any], actor: str, directory: Path = BACKUP_DIR,
                     run: Runner = subprocess.run, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """The worker's `backup.restore_test` job: test the newest backup (or `payload["file"]`). With the off-site
    copy set up (phase 6.2), the newest off-site copy is decrypted and tested instead: that proves the copy
    that would be used after losing this PC."""
    from .worker_runtime.system_jobs import SystemJobError
    name = (payload or {}).get("file")
    copy = _offsite_copy() if not name else None
    if copy is not None:
        import tempfile
        from . import offsite
        from .config import settings
        try:
            data = offsite.decrypt(copy.read_bytes(), settings.offsite_key.get_secret_value(), copy.name)
        except offsite.OffsiteError as e:
            result = {"ok": False, "at": _iso(datetime.now(timezone.utc)), "file": copy.name, "source": "offsite",
                      "problems": [str(e)]}
            record_restore_test(db, result, actor)
            raise SystemJobError(f"restore test failed: {e}") from e
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / offsite.plain_name(copy.name)
            plain.write_bytes(data)
            result = run_restore_test(plain, run=run, sleep=sleep, expected_revision=live_revision(db))
        result["source"] = "offsite"
        value = record_restore_test(db, result, actor)
        if not result["ok"]:
            raise SystemJobError("restore test failed: " + "; ".join(result["problems"])[:300])
        return {k: value.get(k) for k in ("ok", "file", "source", "seconds", "tables", "tables_restored", "rows",
                                          "revision")}
    if name:
        dump = directory / Path(str(name)).name  # a bare file name inside the backup folder, nothing else
    else:
        b = inspect_backups(directory)
        if b["state"] == "missing":
            raise SystemJobError("no backup to test")
        dump = Path(b["path"])
    if not dump.is_file():
        raise SystemJobError(f"backup {dump.name} not found")
    # Docker not usable raises RuntimeError: nothing was tested, so the queue retries later.
    result = run_restore_test(dump, run=run, sleep=sleep, expected_revision=live_revision(db))
    result["source"] = "local"
    value = record_restore_test(db, result, actor)
    if not result["ok"]:
        raise SystemJobError("restore test failed: " + "; ".join(result["problems"])[:300])
    return {k: value.get(k) for k in ("ok", "file", "source", "seconds", "tables", "tables_restored", "rows",
                                      "revision")}


def _offsite_copy() -> Path | None:
    from . import offsite
    from .config import settings
    d, key = settings.offsite_dir, settings.offsite_key.get_secret_value()
    if not offsite.configured(d, key) or not d.is_dir():
        return None
    return offsite.newest_copy(d)


def run_backup(run: Runner = subprocess.run, script: Path = BACKUP_SCRIPT) -> str:
    """Run the nightly backup script now (the watchdog's repair). Returns its output; raises on failure."""
    p = run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            capture_output=True, text=True, timeout=180)
    out = (p.stdout or "").strip()
    if p.returncode != 0:
        raise RuntimeError(((p.stderr or "") + " " + out).strip()[-200:] or f"backup exit {p.returncode}")
    return out[-200:]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.backups", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="backups and the last restore test, as JSON")
    t = sub.add_parser("restore-test", help="restore the newest backup into a throwaway container and check it")
    t.add_argument("--file", help="a backup file name inside backups\\ (default: the newest)")
    a = p.parse_args(argv)
    from sqlalchemy.orm import sessionmaker
    from .config import settings
    from .db import make_engine
    sf = sessionmaker(bind=make_engine(settings.database_url), expire_on_commit=False)
    with sf() as db:
        if a.cmd == "status":
            print(json.dumps(summary(db), indent=2, default=str))
            return 0
        try:
            out = restore_test_job(db, {"file": a.file} if a.file else {}, "founder-cli")
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"ok": False, "error": str(e)}))
            return 1
        print(json.dumps(out, indent=2, default=str))
        return 0


if __name__ == "__main__":
    sys.exit(main())

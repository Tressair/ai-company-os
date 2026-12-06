"""`python -m app.reliability prepare|run|check` (from services/api). See app/reliability/__init__.py."""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url


def default_database_url() -> str:
    """The live DATABASE_URL from .env with the database renamed to aico_reliability: same server,
    separate database."""
    from ..config import settings
    url = make_url(os.environ.get("RELIABILITY_DATABASE_URL") or settings.database_url)
    if os.environ.get("RELIABILITY_DATABASE_URL"):
        return url.render_as_string(hide_password=False)
    return url.set(database="aico_reliability").render_as_string(hide_password=False)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.reliability")
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("prepare", help="create, migrate and seed the test database")
    pr.add_argument("--database-url", default=None)
    pr.add_argument("--reset", action="store_true", help="drop the test database first")
    r = sub.add_parser("run", help="run the test (full = 24 h, dry = about 1 h)")
    r.add_argument("--profile", choices=["full", "dry"], default="full")
    r.add_argument("--database-url", default=None)
    r.add_argument("--out", default=None, help="run folder (default reliability/<profile>-<time>)")
    r.add_argument("--port", type=int, default=8030)
    r.add_argument("--db-restart-cmd", default="", help='e.g. "docker restart ai-company-postgres"')
    c = sub.add_parser("check", help="evaluate a finished run: PASS / FAIL per criterion")
    c.add_argument("--out", required=True)
    c.add_argument("--database-url", default=None)
    a = p.parse_args(argv)
    db_url = a.database_url or default_database_url()

    if a.cmd == "prepare":
        from .driver import prepare
        prepare(db_url, reset=a.reset)
        return 0
    if a.cmd == "run":
        from ..config import settings
        from .driver import Driver
        from .profiles import PROFILES
        repo = Path(__file__).resolve().parents[4]
        out = Path(a.out) if a.out else repo / "reliability" / f"{a.profile}-{datetime.now():%Y%m%d-%H%M}"
        token = os.environ.get("FOUNDER_TOKEN") or settings.founder_token
        return Driver(PROFILES[a.profile], out, db_url, a.port, a.db_restart_cmd, token).run()
    from .check import check
    return check(Path(a.out), db_url)


if __name__ == "__main__":
    sys.exit(main())

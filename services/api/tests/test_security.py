"""Milestone 6 phase 6.5: one security suite for the rules in docs/SECURITY.md.

Each rule already had its own test somewhere; this file checks them across the whole system, so that a
new endpoint, a new file or a new port cannot quietly break one:
- every API endpoint needs the founder (a route sweep, not a list someone has to keep up to date);
- sessions: forged, expired and old-token cookies are refused; the cookie is httpOnly and SameSite=Strict;
- nothing listens beyond 127.0.0.1 (compose files, the task runner, the restore test);
- secrets are redacted from the audit log, including GitHub CLI tokens;
- no secret-looking value or `.env` file is committed (a free secret scan of every tracked file);
- payments are refused for every agent, whatever its permissions; unknown actions need approval;
- vault writes stay inside Company-Brain; drill / test tooling refuses real databases.
"""
import re
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from app import audit, brain, policy
from app.config import settings
from app.main import SESSION_COOKIE, _sign, app

REPO = Path(__file__).resolve().parents[3]
PUBLIC = {("GET", "/health"), ("POST", "/auth/login"), ("POST", "/auth/logout"), ("GET", "/auth/options")}


def _routes():
    for r in app.routes:
        if isinstance(r, APIRoute):
            for m in sorted(r.methods - {"HEAD", "OPTIONS"}):
                yield m, r.path


def test_every_endpoint_needs_the_founder(client):
    client.headers.pop("Authorization")
    open_routes = []
    for method, path in _routes():
        if (method, path) in PUBLIC:
            continue
        code = client.request(method, re.sub(r"\{[^}]+\}", "1", path)).status_code
        if code != 401:
            open_routes.append(f"{method} {path} -> {code}")
    assert open_routes == [], "endpoints reachable without the founder: " + "; ".join(open_routes)
    assert len(list(_routes())) > 40  # the sweep really saw the API


def test_wrong_token_is_refused_everywhere(client):
    client.headers["Authorization"] = "Bearer " + "x" * 40
    for method, path in [("GET", "/ops"), ("POST", "/ops/emergency-stop"), ("GET", "/budget"), ("GET", "/audit")]:
        assert client.request(method, path).status_code == 401, path


def test_session_cookie_rules(client, monkeypatch):
    client.headers.pop("Authorization")
    r = client.post("/auth/login", json={"token": settings.founder_token})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert client.get("/auth/me").status_code == 200
    client.cookies.clear()
    future = int(time.time()) + 3600
    for bad in (f"{future}.{'0' * 64}",                       # forged signature
                f"{int(time.time()) - 10}.{_sign(int(time.time()) - 10)}",  # expired
                "garbage", ""):
        client.cookies.set(SESSION_COOKIE, bad)
        assert client.get("/auth/me").status_code == 401, bad
    client.cookies.set(SESSION_COOKIE, f"{future}.{_sign(future)}")
    assert client.get("/auth/me").status_code == 200
    monkeypatch.setattr(settings, "founder_token", "a-new-founder-token-" + "z" * 20)
    assert client.get("/auth/me").status_code == 401  # changing the token signs every browser out


def test_wrong_login_is_audited_without_the_guess(client, db):
    from app.models import AuditLog
    client.headers.pop("Authorization")
    assert client.post("/auth/login", json={"token": "my-guess-1234"}).status_code == 401
    row = db.query(AuditLog).filter(AuditLog.action == "auth.login_failed").one()
    assert "my-guess-1234" not in str(row.details)


def test_nothing_listens_beyond_localhost():
    for f in ("docker-compose.yml", "infra/milestone5/compose.yml"):
        text = (REPO / f).read_text(encoding="utf-8")
        ports = re.findall(r'^\s*-\s*"([^"]*:\d+)"\s*$', text, re.M)
        assert ports, f"{f}: no port mappings found (has the format changed?)"
        for port in ports:
            assert port.startswith("127.0.0.1:"), f"{f}: port {port} is not bound to 127.0.0.1"
    runner = (REPO / "infra/milestone5/run-service.ps1").read_text(encoding="utf-8")
    assert "'--host', '127.0.0.1'" in runner and "0.0.0.0" not in runner
    src = (REPO / "services/api/app/backups.py").read_text(encoding="utf-8")
    assert 'f"127.0.0.1:{TEST_PORT}:5432"' in src  # the throwaway restore-test database too


@pytest.mark.parametrize("value", [
    # built from parts so that the committed-secret scan below does not find its own fixtures
    "sk-" + "ant-api03-abcdefghijklmnop", "gh" + "p_abcdefghijklmnop1234", "github" + "_pat_11ABCDEFG0123456789_abc",
    "gh" + "o_abcdefghijklmnop1234", "gh" + "s_abcdefghijklmnop1234", "Bearer abc.def.ghi",
])
def test_audit_redacts_secret_values(value):
    out = audit.redact({"note": f"the value is {value} ok", "nested": [{"text": value}]})
    assert value not in str(out)


@pytest.mark.parametrize("value", [
    "sk-" + "ant-api03-abcdefghijklmnop",  # after a space
    "key=" + "sk-" + "proj-abcdefghijklmnop", '"' + "sk-" + "abcdefghijklmnop" + '"', "(" + "gh" + "p_abcdefghijklmnop1234)",
])
def test_keys_after_punctuation_are_still_found(value):
    assert audit.looks_secret(value)


@pytest.mark.parametrize("text", [
    "The first task-launched snapshot completed with exit 0",  # 'sk-launched' inside a word
    "risk-assessment-for-the-quarter", "desk-booking-calendar-2026",
])
def test_ordinary_hyphenated_words_are_not_keys(text):
    assert not audit.looks_secret(text)


def test_audit_redacts_secret_keys():
    out = audit.redact({"api_key": "plain", "password": "p", "FOUNDER_TOKEN": "t", "schedule_key": "daily-report"})
    assert out["api_key"] != "plain" and out["password"] != "p" and out["FOUNDER_TOKEN"] != "t"
    assert out["schedule_key"] == "daily-report"  # ordinary keys stay readable


SECRET_PATTERNS = re.compile(
    r"(sk-ant-[A-Za-z0-9_\-]{20,}|sk-proj-[A-Za-z0-9_\-]{20,}|ghp_[A-Za-z0-9]{30,}|gho_[A-Za-z0-9]{30,}|"
    r"github_pat_[A-Za-z0-9_]{40,}|AKIA[0-9A-Z]{16}|-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----|"
    r"xox[baprs]-[A-Za-z0-9-]{10,})")


def _tracked_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("git not available")
    if out.returncode != 0:
        pytest.skip("not a git checkout")
    return [REPO / p for p in out.stdout.split("\0") if p]


def test_no_secrets_or_env_files_are_committed():
    files = _tracked_files()
    names = {p.name for p in files}
    assert ".env" not in names and "credentials.json" not in names
    found = []
    for p in files:
        if p.suffix.lower() in (".png", ".jpg", ".ico", ".pdf", ".dump", ".woff", ".woff2", ".lock") or \
                p.name == "package-lock.json":
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for m in SECRET_PATTERNS.finditer(text):
            found.append(f"{p.relative_to(REPO)}: {m.group(0)[:12]}...")
    assert found == [], "secret-looking values committed: " + "; ".join(found)


def test_payments_are_refused_for_every_agent(db):
    from app.models import Agent
    for agent in db.query(Agent).all():
        agent.permissions = {"actions": ["payment", *(agent.permissions or {}).get("actions", [])]}
        d = policy.evaluate(agent, "payment")
        assert d.outcome == "deny", agent.key
    assert policy.risk_of("some_new_action_nobody_listed") == policy.IRREVERSIBLE  # unknown: needs approval


@pytest.mark.parametrize("rel", ["../outside.md", "../../etc/passwd.md", "/abs/path.md", "Notes/x.py",
                                 "Decisions/../../x.md"])
def test_vault_writes_stay_inside(rel):
    with pytest.raises(brain.BrainError):
        brain.safe_path(rel)


def test_drill_tools_refuse_real_databases():
    from app.job_scheduler import drill
    src = Path(drill.__file__).read_text(encoding="utf-8")
    assert '"drill"' in src and '"test"' in src  # the name guard is still there
    from app import backups
    assert backups.TEST_CONTAINER != "ai-company-postgres" and "test" in backups.TEST_DB

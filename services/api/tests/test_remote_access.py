"""Milestone 6 phase 6.6: two-step sign-in, Secure cookie, no token through the dashboard, remote guard."""
import time

import pytest
from pydantic import SecretStr

from app import totp
from app.config import settings

SECRET = "JBSWY3DPEHPK3PXP"


def test_rfc6238_reference_vector():
    # RFC 6238 appendix B, SHA-1, secret "12345678901234567890", T = 59 s -> 94287082 (8 digits; 6 = 287082)
    import base64
    s = base64.b32encode(b"12345678901234567890").decode()
    assert totp.code_at(s, 59 // 30) == "287082"
    assert totp.code_at(s, 1111111109 // 30) == "081804"


def test_verify_window_and_replay():
    now = 1_800_000_000.0
    step = int(now // 30)
    assert totp.verify(SECRET, totp.code_at(SECRET, step), now) == step
    assert totp.verify(SECRET, totp.code_at(SECRET, step - 1), now) == step - 1  # phone a little slow
    assert totp.verify(SECRET, totp.code_at(SECRET, step - 3), now) is None       # too old
    assert totp.verify(SECRET, totp.code_at(SECRET, step), now, last_counter=step) is None  # used already
    for bad in ("", "12345", "abcdef", "1234567"):
        assert totp.verify(SECRET, bad, now) is None
    s = totp.new_secret()
    assert len(s) == 32 and totp.uri(s).startswith("otpauth://totp/AI%20Company%20OS:founder?secret=" + s)


@pytest.fixture()
def anon(client):
    client.headers.pop("Authorization")
    return client


@pytest.fixture()
def signing_key(monkeypatch):
    monkeypatch.setattr(settings, "session_signing_key", SecretStr("test-session-signing-key-" * 2))


def test_two_step_rejects_previous_single_factor_session(anon, signing_key, monkeypatch):
    assert anon.post("/auth/login", json={"token": settings.founder_token}).status_code == 200
    monkeypatch.setattr(settings, "founder_totp_secret", SecretStr(SECRET))
    assert anon.get("/auth/me").status_code == 401


def test_two_step_requires_an_independent_signing_key(anon, monkeypatch):
    monkeypatch.setattr(settings, "founder_totp_secret", SecretStr(SECRET))
    for key in ("", settings.founder_token):
        monkeypatch.setattr(settings, "session_signing_key", SecretStr(key))
        response = anon.post("/auth/login", json={"token": settings.founder_token})
        assert response.status_code == 503
        assert "SESSION_SIGNING_KEY" in response.json()["detail"]


def test_counter_upsert_rejects_stale_claims(db):
    from app.totp_store import consume_counter

    assert consume_counter(db, 101)
    db.commit()
    assert not consume_counter(db, 101)
    assert not consume_counter(db, 100)
    assert consume_counter(db, 102)


def test_two_step_sign_in(anon, signing_key, monkeypatch):
    assert anon.get("/auth/options").json() == {"two_step": False}
    monkeypatch.setattr(settings, "founder_totp_secret", SecretStr(SECRET))
    assert anon.get("/auth/options").json() == {"two_step": True}
    token = settings.founder_token
    assert anon.post("/auth/login", json={"token": token}).status_code == 401  # code missing
    assert anon.post("/auth/login", json={"token": token, "code": "000000"}).status_code in (401,)
    code = totp.code_at(SECRET, int(time.time() // 30))
    assert anon.post("/auth/login", json={"token": "wrong", "code": code}).status_code == 401
    r = anon.post("/auth/login", json={"token": token, "code": code})
    assert r.status_code == 200 and anon.get("/auth/me").status_code == 200
    anon.cookies.clear()
    assert anon.post("/auth/login", json={"token": token, "code": code}).status_code == 401  # a code works once


def test_failed_code_is_audited_without_the_code(anon, db, signing_key, monkeypatch):
    from app.models import AuditLog
    monkeypatch.setattr(settings, "founder_totp_secret", SecretStr(SECRET))
    anon.post("/auth/login", json={"token": settings.founder_token, "code": "123456"})
    rows = db.query(AuditLog).filter(AuditLog.action == "auth.login_failed").all()
    assert rows and "123456" not in str([r.details for r in rows])


def test_remote_access_needs_two_step(anon, monkeypatch):
    monkeypatch.setattr(settings, "remote_access", True)
    r = anon.post("/auth/login", json={"token": settings.founder_token})
    assert r.status_code == 503 and "two-step" in r.json()["detail"]


def test_secure_cookie_behind_https(anon, monkeypatch):
    monkeypatch.setattr(settings, "cookie_secure", True)
    r = anon.post("/auth/login", json={"token": settings.founder_token})
    assert "secure" in r.headers["set-cookie"].lower()
    assert "secure" in anon.post("/auth/logout").headers["set-cookie"].lower()


def test_token_through_the_dashboard_is_refused(client):
    # direct call on this PC: the token works (scripts, tests)
    assert client.get("/auth/me").status_code == 200
    # the same token arriving through the dashboard's proxy: refused, only the session cookie counts there
    assert client.get("/auth/me", headers={"x-aico-via-dashboard": "1"}).status_code == 401


def test_token_alone_cannot_make_a_session_cookie(anon, monkeypatch):
    """Codex on PR 69: with two-step on, a cookie signed with the founder token alone must not work."""
    import hashlib
    import hmac
    monkeypatch.setattr(settings, "founder_totp_secret", SecretStr(SECRET))
    monkeypatch.setattr(settings, "session_signing_key", SecretStr("test-session-signing-key-" * 2))
    exp = int(time.time()) + 3600
    sig = hmac.new(settings.founder_token.encode(), f"aico-session-v1:{exp}".encode(), hashlib.sha256).hexdigest()
    anon.cookies.set("aico_session", f"{exp}.{sig}")
    assert anon.get("/auth/me").status_code == 401
    anon.cookies.clear()
    code = totp.code_at(SECRET, int(time.time() // 30))
    assert anon.post("/auth/login", json={"token": settings.founder_token, "code": code}).status_code == 200
    assert anon.get("/auth/me").status_code == 200  # a real two-step sign-in still works
    monkeypatch.setattr(settings, "founder_totp_secret", SecretStr("KRUGS4ZANFZSAYJAORSXG5A="))
    assert anon.get("/auth/me").status_code == 401  # a new two-step secret signs every browser out

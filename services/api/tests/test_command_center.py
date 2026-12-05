"""Command Center backend: dashboard sign-in, live events, analytics, background runs."""
import time

from sqlalchemy.orm import sessionmaker

from app import runner
from app.config import settings
from app.main import SESSION_COOKIE

TOKEN = "test-founder-token"  # same as conftest


def submit(client, text):
    r = client.post("/requests", json={"project_key": "os", "text": text})
    assert r.status_code == 201, r.text
    return r.json()


# ---------- sign-in ----------
def test_login_sets_cookie_that_replaces_the_bearer_token(client):
    client.headers.pop("Authorization")
    assert client.get("/agents").status_code == 401
    assert client.post("/auth/login", json={"token": "wrong"}).status_code == 401
    r = client.post("/auth/login", json={"token": TOKEN})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert TOKEN not in r.headers["set-cookie"]  # the token itself never goes to the browser
    assert client.get("/agents").status_code == 200
    assert client.get("/auth/me").json()["signed_in"] is True
    client.post("/auth/logout")
    client.cookies.clear()
    assert client.get("/agents").status_code == 401


def test_tampered_or_expired_cookie_is_refused(client):
    client.headers.pop("Authorization")
    client.post("/auth/login", json={"token": TOKEN})
    exp, sig = client.cookies[SESSION_COOKIE].split(".")
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, f"{int(exp) + 1}.{sig}")  # longer expiry, same signature
    assert client.get("/agents").status_code == 401
    from app.main import _sign
    old = int(time.time()) - 10
    client.cookies.set(SESSION_COOKIE, f"{old}.{_sign(old)}")  # correctly signed but expired
    assert client.get("/agents").status_code == 401


def test_changing_the_founder_token_signs_browsers_out(client, monkeypatch):
    client.headers.pop("Authorization")
    client.post("/auth/login", json={"token": TOKEN})
    monkeypatch.setattr(settings, "founder_token", "a-new-token")
    assert client.get("/agents").status_code == 401


def test_failed_login_is_audited_without_the_guess(client):
    client.post("/auth/login", json={"token": "my-guess-123"})
    rows = client.get("/audit", params={"action": "auth.login_failed"}).json()
    assert rows and "my-guess-123" not in str(rows)


# ---------- live events ----------
def test_events_stream_returns_real_audit_entries_after_an_id(client):
    start = max(a["id"] for a in client.get("/audit").json())
    submit(client, "Build a landing page for the company")
    r = client.get("/events", params={"after": start, "once": True})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    blocks = [b for b in r.text.split("\n\n") if b.startswith("id: ")]
    ids = [int(b.split("\n")[0][4:]) for b in blocks]
    assert ids and ids == sorted(ids) and min(ids) > start
    assert "request.submitted" in r.text and "review.recorded" in r.text
    # the same entries the audit log holds, nothing invented
    audit_ids = {a["id"] for a in client.get("/audit", params={"limit": 1000}).json() if a["id"] > start}
    assert set(ids) == audit_ids


def test_events_continue_from_last_event_id(client):
    submit(client, "Build a page")
    last = max(a["id"] for a in client.get("/audit").json())
    r = client.get("/events", params={"once": True}, headers={"Last-Event-ID": str(last - 2)})
    ids = [int(b.split("\n")[0][4:]) for b in r.text.split("\n\n") if b.startswith("id: ")]
    assert ids == [last - 1, last]


def test_events_require_sign_in(client):
    client.headers.pop("Authorization")
    assert client.get("/events", params={"once": True}).status_code == 401


# ---------- analytics ----------
def test_analytics_counts_match_the_work_done(client):
    submit(client, "Build a landing page for the company")
    a = client.get("/analytics").json()
    assert a["requests"]["total"] == 1 and a["requests"]["by_status"] == {"review": 1}
    assert a["tasks"]["completed"] == 3 and a["tasks"]["failed"] == 0
    assert a["qa"] == {"pass": 1, "fail": 0}
    assert a["execution_seconds"]["count"] == 1
    assert a["agents"]["active"] >= 5 and a["agents"]["busy"] == 0
    assert len(a["daily"]) == 7 and a["daily"][-1]["requests"] == 1
    assert a["costs"]["spent_month_usd"] == 0  # mock mode never spends
    assert a["system"]["paused"] is False


# ---------- background runs ----------
def test_requests_run_in_the_background(client, db, engine, monkeypatch):
    monkeypatch.setattr(settings, "background_runs", True)
    monkeypatch.setattr(runner, "session_factory", sessionmaker(bind=engine, expire_on_commit=False))
    root = submit(client, "Build a landing page for the company")
    assert root["status"] == "todo"  # answered before the agents ran
    assert runner.wait_idle(30)
    db.expire_all()
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"


def test_background_approval_continues_the_request(client, db, engine, monkeypatch):
    monkeypatch.setattr(settings, "background_runs", True)
    monkeypatch.setattr(runner, "session_factory", sessionmaker(bind=engine, expire_on_commit=False))
    root = submit(client, "Build and deploy the website")
    assert runner.wait_idle(30)
    db.expire_all()
    pending = client.get("/approvals").json()
    assert len(pending) == 1
    client.post(f"/approvals/{pending[0]['id']}/decision", json={"decision": "approve"})
    assert runner.wait_idle(30)
    db.expire_all()
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"


def test_a_crash_is_recorded_not_lost(client, db, engine, monkeypatch):
    monkeypatch.setattr(runner, "session_factory", sessionmaker(bind=engine, expire_on_commit=False))

    def boom(self, root_id, max_steps=200):
        raise RuntimeError("simulated crash")

    from app.orchestrator import Orchestrator
    monkeypatch.setattr(Orchestrator, "run", boom)
    runner.launch(999)
    assert runner.wait_idle(30)
    db.expire_all()
    rows = client.get("/audit", params={"action": "run.crashed"}).json()
    assert rows and "simulated crash" in rows[0]["details"]["error"]

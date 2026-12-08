"""Milestone 6 phase 6.3: free integration checks, Docker Desktop start, one pop-up per new failure."""
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from app import integration_health as ih
from app import watchdog
from app.config import settings
from app.watchdog import Observation, run_once

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
SECRET = "sk-ant-test-secret-value"


def cfg(tmp_path, **kw):
    vault = tmp_path / "Company-Brain"
    vault.mkdir(exist_ok=True)
    (vault / "note.md").write_text("# hi")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    base = dict(testrunner_enabled=True, testrunner_image="aico-testrunner:1", brain_dir=vault, events_repo_dir=repo,
                events_repo_branch="main", model_mode="live", anthropic_api_key=SecretStr(SECRET),
                openai_api_key=SecretStr(""), claude_code_exe="claude")
    base.update(kw)
    ns = SimpleNamespace(**base)
    ns.live_provider_set = lambda: set(kw.get("live", {"anthropic", "claude-code"}))
    return ns


class Run:
    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def __call__(self, cmd, **kw):
        assert kw.get("timeout")
        self.calls.append(cmd)
        name = " ".join(cmd[:2])
        if any(name.startswith(f) for f in self.fail):
            if "missing" in self.fail:
                raise FileNotFoundError(cmd[0])
            return subprocess.CompletedProcess(cmd, 1, "Logged in to github.com account X (token gho_secret)", "")
        return subprocess.CompletedProcess(cmd, 0, "Logged in to github.com account X (token gho_secret)", "")


def which(name):
    return f"/usr/bin/{name}" if name in ("gh", "git") else None


def by_name(results):
    return {r["name"]: r for r in results}


def test_all_good(tmp_path):
    seen = []

    def http(url, headers):
        seen.append((url, headers))
        return 200
    r = by_name(ih.run_checks(cfg(tmp_path), run=Run(), http=http, which=which))
    assert r["docker"]["ok"] and r["testrunner_image"]["ok"] and r["vault"]["ok"]
    assert r["github_login"]["ok"] and r["github_remote"]["ok"] and r["anthropic"]["ok"] and r["claude_code"]["ok"]
    assert r["openai"]["ok"] is None and r["ollama"]["ok"] is None  # not live / not installed: skipped
    assert seen[0][0].startswith("https://api.anthropic.com/v1/models")  # a free endpoint, no model call
    assert "gho_secret" not in str(r)  # command output is never kept


def test_failures_and_skips(tmp_path):
    codes = {"https://api.anthropic.com/v1/models?limit=1": 401, "https://api.openai.com/v1/models": 0}
    c = cfg(tmp_path, live={"anthropic", "openai"}, openai_api_key=SecretStr("sk-o"))
    r = by_name(ih.run_checks(c, run=Run(fail={"docker info", "gh auth"}), http=lambda u, h: codes[u], which=which))
    assert r["docker"] == {"name": "docker", "ok": False, "detail": "Docker is not running"}
    assert r["testrunner_image"]["ok"] is None  # needs Docker: not counted twice
    assert r["github_login"]["ok"] is False and r["anthropic"]["detail"] == "key refused (HTTP 401)"
    assert r["openai"]["detail"].startswith("no answer")
    assert r["claude_code"]["ok"] is None
    mock = by_name(ih.run_checks(cfg(tmp_path, model_mode="mock"), run=Run(), http=lambda u, h: 500, which=which))
    assert mock["anthropic"]["ok"] is None  # simulated agents: keys are not checked


def test_missing_vault_and_no_key(tmp_path):
    c = cfg(tmp_path, brain_dir=tmp_path / "nope", anthropic_api_key=SecretStr(""))
    r = by_name(ih.run_checks(c, run=Run(), http=lambda u, h: 200, which=lambda n: None))
    assert r["vault"]["ok"] is False and r["anthropic"]["detail"] == "no key in .env"
    assert r["github_login"]["ok"] is None and r["github_remote"]["ok"] is None


def test_store_tracks_when_a_failure_started(db):
    v1 = ih.store(db, [{"name": "github_login", "ok": False, "detail": "exit 1"}], NOW)
    assert [f["name"] for f in ih.newly_failing(v1)] == ["github_login"]
    v2 = ih.store(db, [{"name": "github_login", "ok": False, "detail": "exit 1"}], NOW + timedelta(minutes=30))
    assert ih.newly_failing(v2) == [] and v2["results"][0]["failing_since"] == NOW.isoformat(timespec="seconds")
    v3 = ih.store(db, [{"name": "github_login", "ok": True, "detail": "ok"}], NOW + timedelta(hours=1))
    assert ih.alerts(v3) == []
    v4 = ih.store(db, [{"name": "github_login", "ok": False, "detail": "exit 1"}], NOW + timedelta(hours=2))
    assert len(ih.newly_failing(v4)) == 1  # failing again later: told again
    assert ih.alerts(v4)[0]["fix"].startswith("The GitHub sign-in")
    assert not ih.due(v4, NOW + timedelta(hours=2, minutes=29)) and ih.due(v4, NOW + timedelta(hours=2, minutes=30))
    assert ih.due(None, NOW)


def test_ops_shows_integrations_without_secrets(client, db, monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", SecretStr(SECRET))
    ih.store(db, [{"name": "anthropic", "ok": False, "detail": "key refused (HTTP 401)"}], NOW)
    body = client.get("/ops").json()
    assert body["integrations"]["alerts"][0]["name"] == "anthropic"
    assert SECRET not in str(body)


def test_watchdog_tells_new_integration_failures_once():
    o = Observation(db_ok=True, api_ok=True, running={}, integration_failures=[
        {"name": "github_login", "ok": False, "detail": "exit 1", "fix": "run gh auth login"}])
    notes = []
    a = SimpleNamespace(observe=lambda: o, repair=lambda c: None, notify=lambda t, x: notes.append(x))
    store = SimpleNamespace(load=lambda: {}, save=lambda h: None, audit=lambda *x: None)
    r = run_once(a, store, now=lambda: NOW)
    assert r.escalated[0]["component"] == "integration:github_login" and "gh auth login" in notes[0]
    assert run_once(a, store, now=lambda: NOW, dry_run=True).escalated == []


class Docker:
    """docker info fails until Docker Desktop was started and `up_after` more checks passed."""
    def __init__(self, up_after=2, starts=True):
        self.calls, self.started, self.left, self.starts = [], False, up_after, starts

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if cmd[:2] == ["docker", "info"]:
            if self.started and self.starts:
                self.left -= 1
                return subprocess.CompletedProcess(cmd, 0 if self.left <= 0 else 1, "", "")
            return subprocess.CompletedProcess(cmd, 1, "", "")
        if cmd[0] == "cmd":
            self.started = True
        return subprocess.CompletedProcess(cmd, 0, "", "")


def test_postgres_repair_starts_docker_desktop_first(tmp_path, monkeypatch):
    exe = tmp_path / "Docker Desktop.exe"
    exe.write_text("")
    monkeypatch.setattr(watchdog, "DOCKER_DESKTOP", exe)
    d = Docker()
    w = watchdog.WindowsActions(session_factory=None, run=d, children=lambda p: [], sleep=lambda s: None)
    w.repair("postgres")
    assert ["cmd", "/c", "start", "", str(exe)] in d.calls
    assert d.calls[-1] == ["docker", "restart", "ai-company-postgres"]


def test_docker_that_never_comes_up_is_escalated(tmp_path, monkeypatch):
    exe = tmp_path / "Docker Desktop.exe"
    exe.write_text("")
    monkeypatch.setattr(watchdog, "DOCKER_DESKTOP", exe)
    w = watchdog.WindowsActions(session_factory=None, run=Docker(starts=False), children=lambda p: [],
                                sleep=lambda s: None)
    with pytest.raises(RuntimeError, match="did not answer"):
        w.repair("postgres")
    monkeypatch.setattr(watchdog, "DOCKER_DESKTOP", tmp_path / "missing.exe")
    with pytest.raises(RuntimeError, match="not found"):
        w.repair("postgres")


# ---- review fixes (Codex on PR 65) ------------------------------------------------------------------

def test_dry_run_stores_no_integration_results(engine, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(ih, "run_checks", lambda s, run=None: [{"name": "github_login", "ok": False,
                                                                "detail": "exit 1"}])
    w = watchdog.WindowsActions(session_factory=sf, run=Docker(), children=lambda p: [], sleep=lambda s: None)
    w.dry_run = True
    assert [f["name"] for f in w._integrations()] == ["github_login"]  # shown in the dry run ...
    with sf() as db:
        assert ih.state(db) is None                                     # ... but not stored as told
    w.dry_run = False
    assert [f["name"] for f in w._integrations()] == ["github_login"]  # so the real run still tells it


def test_integration_failures_found_after_a_repair_are_told():
    before = Observation(db_ok=False, api_ok=True, running={})
    after = Observation(db_ok=True, api_ok=True, running={}, integration_failures=[
        {"name": "anthropic", "ok": False, "detail": "key refused (HTTP 401)", "fix": "check the key"}])
    looks = iter([before, after])
    notes = []
    a = SimpleNamespace(observe=lambda: next(looks), repair=lambda c: None, notify=lambda t, x: notes.append(x))
    store = SimpleNamespace(load=lambda: {}, save=lambda h: None, audit=lambda *x: None)
    r = run_once(a, store, now=lambda: NOW)
    assert [x["component"] for x in r.repaired] == ["postgres"]
    assert "integration:anthropic" in [e["component"] for e in r.escalated] and "check the key" in notes[0]


def test_docker_wait_counts_slow_probes(tmp_path, monkeypatch):
    """A `docker info` that hangs until its timeout uses up the budget too: about DOCKER_WAIT in all."""
    exe = tmp_path / "Docker Desktop.exe"
    exe.write_text("")
    monkeypatch.setattr(watchdog, "DOCKER_DESKTOP", exe)
    clock = [0.0]

    def run(cmd, **kw):
        if cmd[:2] == ["docker", "info"]:
            clock[0] += kw["timeout"]  # hangs for its whole timeout
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def sleep(s):
        clock[0] += s

    w = watchdog.WindowsActions(session_factory=None, run=run, children=lambda p: [], sleep=sleep,
                                clock=lambda: clock[0])
    with pytest.raises(RuntimeError, match="did not answer"):
        w.repair("postgres")
    assert clock[0] <= watchdog.DOCKER_WAIT + 1

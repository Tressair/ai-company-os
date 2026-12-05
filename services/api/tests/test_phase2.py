"""Phase 2: spend tracking, budget caps and the live adapters.

No real API is ever called here: provider clients and the Claude Code process are replaced by
fakes that return the same shapes as the real SDKs.
"""
import json
import subprocess
from types import SimpleNamespace as NS

import pytest
from pydantic import SecretStr

from app import budget, pricing
from app.adapters import (AdapterError, AnthropicAdapter, BudgetExceeded, ClaudeCodeRunner, ModelRefusal,
                          NotConfigured, OpenAIAdapter, RoutedAdapter)
from app.budget import Meter
from app.config import settings
from app.models import ModelUsage

SONNET = {"key": "research", "name": "Research Agent", "role": "research", "model_provider": "anthropic",
          "model_id": "claude-sonnet-5-5"}
TASK = {"id": 1, "title": "Look into it", "description": "", "request": "Build a thing", "round": 1,
        "attempts": 0, "project": "os", "project_kind": "internal"}


def set_caps(db, monthly=10.0, daily=5.0, per_request=1.0):
    budget.set_caps(db, {"monthly_usd": monthly, "daily_usd": daily, "per_request_usd": per_request}, "test")
    db.commit()


# ---------- fakes ----------
def plan_json():
    step = lambda key, agent, deps, kind="work", reviews="": {  # noqa: E731
        "key": key, "agent": agent, "title": f"{key} step", "description": "", "depends_on": deps,
        "kind": kind, "reviews": reviews, "action_type": ""}
    return {"steps": [step("research", "research", []), step("build", "developer", ["research"]),
                      step("qa", "qa", ["build"], "review", "build")]}


class FakeAnthropic:
    def __init__(self, stop_reason="end_turn", payload=None, plan_output_tokens=500):
        self.calls = []
        self.stop_reason = stop_reason
        self.payload = payload
        self.plan_output_tokens = plan_output_tokens
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        props = kw["output_config"]["format"]["schema"]["properties"]
        if self.payload is not None:
            data = self.payload
        elif "steps" in props:
            data = plan_json()
        elif "verdict" in props:
            data = {"verdict": "PASS", "issues": []}
        else:
            data = {"summary": "real-looking summary", "body": "# Result"}
        out_tokens = self.plan_output_tokens if "steps" in props else 500
        usage = NS(input_tokens=1000, output_tokens=out_tokens, cache_read_input_tokens=2000,
                   cache_creation_input_tokens=0)
        return NS(usage=usage, stop_reason=self.stop_reason, stop_details=None,
                  content=[NS(type="text", text=json.dumps(data))])


class FakeOpenAI:
    def __init__(self, status="completed", refusal=False):
        self.status, self.refusal = status, refusal
        self.responses = self
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        content = [NS(type="refusal", refusal="no")] if self.refusal else [NS(type="output_text")]
        usage = NS(input_tokens=3000, output_tokens=400, input_tokens_details=NS(cached_tokens=1000))
        return NS(usage=usage, status=self.status, incomplete_details=NS(reason="max_output_tokens"),
                  output=[NS(content=content)], output_text=json.dumps({"summary": "s", "body": "b"}))


# ---------- pricing ----------
def test_cost_math():
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_tokens": 1_000_000}
    assert pricing.cost_usd("claude-opus-5-5", usage) == pytest.approx(4 + 2 + 0.2)
    assert pricing.cost_usd("gpt-6.2-sol", {"output_tokens": 1_000_000}) == pytest.approx(10)
    with pytest.raises(pricing.UnknownModelPrice):
        pricing.cost_usd("some-unknown-model", usage)


# ---------- budget ----------
def test_no_budget_means_no_real_calls(db):
    with pytest.raises(BudgetExceeded, match="no monthly budget"):
        Meter(db).guard("claude-sonnet-5-5", 1000, 1000)


def test_caps_are_enforced(db):
    set_caps(db, monthly=1.0, daily=1.0, per_request=0.05)
    m = Meter(db)
    m.bind(None, 42)
    m.guard("claude-sonnet-5-5", 3000, 1000)  # ~ $0.012: allowed
    m.record("research", "anthropic", "claude-sonnet-5-5", {"output_tokens": 4000})  # $0.04 spent
    with pytest.raises(BudgetExceeded, match="per-request"):
        m.guard("claude-sonnet-5-5", 3000, 2000)
    m.bind(None, 43)  # another request: per-request cap is fresh, monthly still counts
    m.guard("claude-sonnet-5-5", 3000, 2000)
    m.record("research", "anthropic", "claude-sonnet-5-5", {"output_tokens": 96_000})  # total $1.00
    with pytest.raises(BudgetExceeded, match="monthly"):
        m.guard("claude-haiku-5-5", 30, 10)


def test_unknown_model_is_refused(db):
    set_caps(db)
    with pytest.raises(NotConfigured, match="no price"):
        Meter(db).guard("mystery-model", 10, 10)


def test_budget_endpoints(client):
    assert client.get("/budget").json()["caps"] == {"monthly_usd": 0, "daily_usd": 0, "per_request_usd": 0}
    r = client.put("/budget", json={"monthly_usd": 40, "daily_usd": 5, "per_request_usd": 1})
    assert r.status_code == 200 and r.json()["caps"]["monthly_usd"] == 40
    assert client.put("/budget", json={"monthly_usd": -1}).status_code == 422
    changes = client.get("/audit", params={"action": "budget.changed"}).json()
    assert changes and changes[0]["details"]["new"]["daily_usd"] == 5


# ---------- Anthropic ----------
def test_anthropic_plan_and_usage(db):
    set_caps(db)
    fake = FakeAnthropic()
    a = AnthropicAdapter(Meter(db), client=fake)
    director = {**SONNET, "key": "director", "model_id": "claude-opus-5-5"}
    steps = a.plan("Build a thing", [director, SONNET])
    assert [s["key"] for s in steps] == ["research", "build", "qa"]
    assert steps[2]["reviews"] == "build" and "action" not in steps[0] and "reviews" not in steps[0]
    call = fake.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert call["output_config"]["format"]["type"] == "json_schema"
    row = db.query(ModelUsage).one()
    # 1000 in * $4 + 500 out * $20 + 2000 cache read * $0.20, per 1M
    assert row.cost_usd == pytest.approx((1000 * 4 + 500 * 20 + 2000 * 0.2) / 1e6)


def test_anthropic_refusal_is_recorded_and_not_retryable(db):
    set_caps(db)
    a = AnthropicAdapter(Meter(db), client=FakeAnthropic(stop_reason="refusal"))
    with pytest.raises(ModelRefusal):
        a.execute(SONNET, TASK, [])
    assert db.query(ModelUsage).count() == 1  # a refused call still costs money and is counted


def test_anthropic_truncated_output(db):
    set_caps(db)
    a = AnthropicAdapter(Meter(db), client=FakeAnthropic(stop_reason="max_tokens"))
    from app.adapters import NonRetryableError
    with pytest.raises(NonRetryableError, match="cut off"):  # an identical retry would be cut off again
        a.review(SONNET, TASK, {"title": "x"})


def test_truncated_step_is_not_retried(client, monkeypatch):
    fake = FakeAnthropic()
    original = fake.create

    def create(**kw):
        resp = original(**kw)
        if "steps" not in kw["output_config"]["format"]["schema"]["properties"]:
            resp.stop_reason = "max_tokens"
        return resp
    fake.create = create
    monkeypatch.setattr(settings, "model_mode", "live")
    monkeypatch.setattr(settings, "live_providers", "anthropic")
    monkeypatch.setattr(AnthropicAdapter, "client", lambda self: fake)
    client.put("/budget", json={"monthly_usd": 30, "daily_usd": 5, "per_request_usd": 1})
    root = client.post("/requests", json={"text": "Build a small tool"}).json()
    assert root["status"] == "blocked"
    assert len(fake.calls) == 2  # plan + one research call, no repeats


def test_anthropic_without_key(db, monkeypatch):
    set_caps(db)
    monkeypatch.setattr(settings, "anthropic_api_key", SecretStr(""))
    with pytest.raises(NotConfigured, match="ANTHROPIC_API_KEY"):
        AnthropicAdapter(Meter(db)).execute(SONNET, TASK, [])


def test_budget_refuses_before_sending(db):
    fake = FakeAnthropic()
    with pytest.raises(BudgetExceeded):
        AnthropicAdapter(Meter(db), client=fake).execute(SONNET, TASK, [])
    assert fake.calls == []


# ---------- OpenAI ----------
def test_openai_usage_counts_cached_separately(db):
    set_caps(db)
    fake = FakeOpenAI()
    strategy = {"key": "strategy", "name": "Strategy Agent", "role": "", "model_provider": "openai", "model_id": ""}
    out = OpenAIAdapter(Meter(db), client=fake).execute(strategy, TASK, [])
    assert out == {"summary": "s", "body": "b", "simulated": False, "proposed_notes": []}
    assert fake.calls[0]["model"] == settings.openai_default_model
    assert fake.calls[0]["text"]["format"]["strict"] is True
    row = db.query(ModelUsage).one()
    assert (row.input_tokens, row.cache_read_tokens) == (2000, 1000)


def test_openai_refusal_and_incomplete(db):
    set_caps(db)
    agent = {**SONNET, "model_provider": "openai", "model_id": "gpt-6-luna"}
    with pytest.raises(ModelRefusal):
        OpenAIAdapter(Meter(db), client=FakeOpenAI(refusal=True)).execute(agent, TASK, [])
    with pytest.raises(AdapterError, match="incomplete"):
        OpenAIAdapter(Meter(db), client=FakeOpenAI(status="incomplete")).execute(agent, TASK, [])


class _ProviderError(Exception):
    def __init__(self, msg, status_code):
        super().__init__(msg)
        self.status_code = status_code


def _raising_client(exc):
    def create(**kw):
        raise exc
    return NS(responses=NS(create=create), messages=NS(create=create))


@pytest.mark.parametrize("exc,expected", [
    (_ProviderError("Error code: 429 - You have no credits remaining.", 429), NotConfigured),
    (_ProviderError("Your credit balance is too low", 400), NotConfigured),
    (_ProviderError("invalid x-api-key", 401), NotConfigured),
    (_ProviderError("Overloaded", 529), AdapterError),
])
def test_provider_account_errors_are_not_retried(db, exc, expected):
    set_caps(db)
    agent = {**SONNET, "model_provider": "openai", "model_id": "gpt-6.2-sol"}
    with pytest.raises(AdapterError) as info:
        OpenAIAdapter(Meter(db), client=_raising_client(exc)).execute(agent, TASK, [])
    assert type(info.value) is expected
    with pytest.raises(expected):
        AnthropicAdapter(Meter(db), client=_raising_client(exc)).execute(SONNET, TASK, [])


# ---------- Claude Code runner ----------
DEV = {"key": "developer", "name": "Developer Agent", "role": "code", "model_provider": "claude-code",
       "model_id": "local"}


def fake_run(captured, returncode=0, out=None):
    def run(cmd, **kw):
        captured.update(cmd=cmd, **kw)
        body = out if out is not None else {"type": "result", "is_error": False, "result": "Added hello.py",
                                            "total_cost_usd": 0.12, "usage": {"input_tokens": 10, "output_tokens": 5}}
        return subprocess.CompletedProcess(cmd, returncode, stdout=json.dumps(body), stderr="")
    return run


def test_claude_code_runs_sandboxed(db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("FOUNDER_TOKEN", "secret")
    monkeypatch.setenv("CLAUDE_CODE_MESSAGING_TOKEN", "parent-session-token")
    monkeypatch.setenv("CLAUDECODE", "1")
    cap: dict = {}
    out = ClaudeCodeRunner(Meter(db), run=fake_run(cap)).execute(DEV, TASK, [])
    assert out["summary"] == "[tests not run] Added hello.py" and out["simulated"] is False
    assert cap["cwd"] == str((tmp_path / "ws" / "os").resolve())
    assert "ANTHROPIC_API_KEY" not in cap["env"] and "FOUNDER_TOKEN" not in cap["env"]
    assert "CLAUDE_CODE_MESSAGING_TOKEN" not in cap["env"] and "CLAUDECODE" not in cap["env"]
    assert "PATH" in cap["env"] or "Path" in cap["env"]  # normal variables are kept
    assert "Bash" not in cap["cmd"][cap["cmd"].index("--allowedTools") + 1]
    assert "Build a thing" in cap["input"]  # prompt goes on stdin
    row = db.query(ModelUsage).one()
    assert row.cost_usd == 0 and "0.1200" in row.note


def test_claude_code_report_contains_changed_files(db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    old = tmp_path / "ws" / "os" / "old.py"
    old.parent.mkdir(parents=True)
    old.write_text("untouched = True\n")

    def run(cmd, **kw):
        from pathlib import Path
        Path(kw["cwd"], "tool.py").write_text("def tool():\n    return 42\n")
        body = {"is_error": False, "result": "Wrote tool.py", "usage": {}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")

    out = ClaudeCodeRunner(Meter(db), run=run).execute(DEV, TASK, [])
    assert "### tool.py" in out["body"] and "return 42" in out["body"]
    assert "old.py" not in out["body"]  # only files changed in this run
    assert any(a["uri"].endswith("/tool.py") for a in out["artifacts"])


def test_claude_code_report_includes_isolated_test_run(db, monkeypatch, tmp_path):
    from app.testrunner import TestRun
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    seen = []
    fake_tests = lambda ws: seen.append(ws) or TestRun(True, False, 1, "1 failed, 2 passed")  # noqa: E731
    out = ClaudeCodeRunner(Meter(db), run=fake_run({}), run_tests=fake_tests).execute(DEV, TASK, [])
    assert seen == [(tmp_path / "ws" / "os").resolve()]
    assert out["summary"].startswith("[tests FAILED]")
    assert "## Test run (isolated container, no network)" in out["body"] and "1 failed, 2 passed" in out["body"]


def test_testrunner_command_is_isolated(monkeypatch, tmp_path):
    from app import testrunner
    monkeypatch.setattr(settings, "testrunner_enabled", True)
    (tmp_path / "test_x.py").write_text("def test_x():\n    assert True\n")
    cap = {}

    def run(cmd, **kw):
        cap["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="1 passed", stderr="")
    r = testrunner.run_tests(tmp_path, run=run)
    assert r.ran and r.passed and "1 passed" in r.output
    cmd = cap["cmd"]
    for flag in (["--network", "none"], ["--cap-drop", "ALL"], ["--memory", "512m"]):
        i = cmd.index(flag[0])
        assert cmd[i + 1] == flag[1]
    assert "--read-only" in cmd and any(a.endswith(":/work:ro") for a in cmd)


def test_testrunner_skips_without_tests_or_docker(monkeypatch, tmp_path):
    from app import testrunner
    monkeypatch.setattr(settings, "testrunner_enabled", True)
    assert "no test files" in testrunner.run_tests(tmp_path).reason
    (tmp_path / "test_y.py").write_text("")

    def no_docker(cmd, **kw):
        raise FileNotFoundError
    r = testrunner.run_tests(tmp_path, run=no_docker)
    assert not r.ran and "Docker" in r.reason and "Not run" in r.report()


def test_claude_code_refuses_connected_projects(db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    runner = ClaudeCodeRunner(Meter(db), run=fake_run({}))
    with pytest.raises(NotConfigured, match="connected"):
        runner.execute(DEV, {**TASK, "project": "tressair", "project_kind": "connected"}, [])
    with pytest.raises(NotConfigured, match="invalid project key"):
        runner.execute(DEV, {**TASK, "project": "../etc"}, [])


def test_claude_code_error(db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    runner = ClaudeCodeRunner(Meter(db), run=fake_run({}, 1, {"is_error": True, "result": "boom"}))
    with pytest.raises(AdapterError, match="boom"):
        runner.execute(DEV, TASK, [])


# ---------- context hand-off ----------
class RecordingAdapter:
    """Plan: research -> qa review -> report. Records what context each agent receives."""
    name = "recording"

    def __init__(self):
        self.contexts = {}

    def plan(self, request, agents):
        return [
            {"key": "research", "agent": "research", "title": "Draft", "depends_on": []},
            {"key": "qa", "agent": "qa", "title": "Review", "depends_on": ["research"], "kind": "review",
             "reviews": "research"},
            {"key": "report", "agent": "director", "title": "Deliver", "depends_on": ["qa"]},
        ]

    def execute(self, agent, task, context):
        self.contexts[agent["key"]] = context
        return {"summary": f"{agent['key']} summary", "body": f"FULL DELIVERABLE from {agent['key']} " + "x" * 50}

    def review(self, agent, task, work):
        self.contexts["qa"] = work
        return {"verdict": "PASS", "issues": []}


def test_next_agent_gets_full_results_through_a_review(db):
    from app.models import Project
    from app.orchestrator import Orchestrator
    rec = RecordingAdapter()
    root = Orchestrator(db, adapter=rec).submit_request(db.query(Project).filter_by(key="os").one(), "Do it")
    assert root.status == "review"
    assert "FULL DELIVERABLE from research" in rec.contexts["qa"]["result"]
    steps = [c for c in rec.contexts["director"] if "step" in c]
    assert [s["step"] for s in steps] == ["research", "qa"]  # reviewed work first, then the verdict
    assert "FULL DELIVERABLE from research" in steps[0]["result"]
    assert steps[1]["summary"] == "PASS" and "result" not in steps[1]


# ---------- global pause ----------
def test_global_pause_holds_requests_and_unpause_continues(client):
    r = client.post("/system/pause", json={"paused": True, "reason": "maintenance"})
    assert r.json()["pause"]["paused"] is True
    root = client.post("/requests", json={"text": "Build a small tool"}).json()
    assert root["status"] == "todo" and root["subtasks"] == []  # accepted, nothing ran
    assert client.get("/system").json()["pause"]["reason"] == "maintenance"
    r = client.post("/system/pause", json={"paused": False})
    assert r.json()["continued_requests"] == [root["id"]]
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"
    actions = [a["action"] for a in client.get("/audit").json()]
    assert "system.paused" in actions and "system.unpaused" in actions


# ---------- swapping an agent's model ----------
def test_director_can_be_switched_to_openai(client):
    r = client.patch("/agents/director", json={"model_provider": "openai", "model_id": "gpt-6.2-sol"})
    assert r.status_code == 200 and r.json()["model_provider"] == "openai"
    assert client.patch("/agents/director", json={"model_id": "gpt-unknown"}).status_code == 422
    assert client.patch("/agents/director", json={"status": "inactive"}).status_code == 422
    assert client.patch("/agents/nobody", json={"status": "active"}).status_code == 404
    entry = client.get("/audit", params={"action": "agent.updated"}).json()[0]
    assert entry["details"]["old"]["model_provider"] == "anthropic"


def test_router_sends_openai_director_plan_to_openai(db):
    calls = []
    openai_fake = NS(plan=lambda req, agents: calls.append("openai") or [])
    r = RoutedAdapter(Meter(db), {"anthropic", "openai"}, providers={"openai": openai_fake})
    r.plan("x", [{"key": "director", "model_provider": "openai", "model_id": "gpt-6.2-sol"}])
    assert calls == ["openai"]


# ---------- simulated agents are labelled for the Director ----------
def test_director_is_told_which_agents_are_simulated(db):
    set_caps(db)
    fake = FakeAnthropic()
    agents = [{**SONNET, "key": "director", "model_id": "claude-opus-5-5"}, SONNET,
              {**DEV, "role": "writes code"}]
    r = RoutedAdapter(Meter(db), {"anthropic"}, providers={"anthropic": AnthropicAdapter(Meter(db), client=fake)})
    r.plan("Write a guide", agents)
    system = fake.calls[0]["system"][0]["text"]
    assert "- developer: writes code [SIMULATED" in system
    assert "- research: research\n" in system  # live agents are not labelled
    assert "Never give real work to an agent marked SIMULATED" in system


# ---------- knowledge base ----------
def write_docs(tmp_path):
    (tmp_path / "SECURITY.md").write_text(
        "# Security\n\n## 7. Backup and recovery\nNightly backup with pg_dump; restore with "
        "infra\\restore.ps1 -File <dump>.\n\n## 5. Network\nTailscale later.\n", encoding="utf-8")
    (tmp_path / "COSTS.md").write_text("# Costs\n\n## Prices\nOpus costs $4 per million input tokens.\n",
                                       encoding="utf-8")
    (tmp_path / "LEAK.md").write_text("ANTHROPIC_API_KEY=sk-ant-abcdefgh12345678\n", encoding="utf-8")
    return sorted(tmp_path.glob("*.md"))


def test_load_docs_is_idempotent_and_refuses_secrets(db, tmp_path):
    from app.knowledge import load_docs
    paths = write_docs(tmp_path)
    r = load_docs(db, paths)
    assert sorted(r["added"]) == ["COSTS.md", "SECURITY.md"] and r["refused"] == ["LEAK.md"]
    assert load_docs(db, paths)["unchanged"] == ["COSTS.md", "SECURITY.md"]
    (tmp_path / "COSTS.md").write_text("# Costs\n\nchanged\n", encoding="utf-8")
    assert load_docs(db, paths)["updated"] == ["COSTS.md"]
    from app.models import KnowledgeDoc
    assert db.query(KnowledgeDoc).filter_by(title="doc:COSTS.md").one().version == 2


def test_context_picks_matching_sections_only(db, tmp_path):
    from app.knowledge import load_docs, select_context
    load_docs(db, write_docs(tmp_path))
    ctx = select_context(db, None, "How do I restore the database from a backup?")
    titles = [c["knowledge"] for c in ctx]
    assert "Founder rules" in " ".join(titles)  # short notes always included
    assert "SECURITY.md — 7. Backup and recovery" in titles
    assert not any("Network" in t or "COSTS" in t for t in titles)  # unrelated sections left out
    assert sum(len(c["body"]) for c in ctx) < 15000  # bounded however many docs exist


# ---------- routing + orchestrator, end to end ----------
def test_router_uses_mock_for_providers_not_live(db):
    calls = []
    live = NS(execute=lambda *a: calls.append("live") or {"summary": "x"})
    r = RoutedAdapter(Meter(db), {"anthropic"}, providers={"anthropic": live})
    r.execute(SONNET, TASK, [])
    out = r.execute(DEV, TASK, [])  # claude-code not live -> mock
    assert calls == ["live"] and out["simulated"] is True


def test_live_request_blocked_by_budget_then_resumed(client, db, monkeypatch, tmp_path):
    fake = FakeAnthropic()
    monkeypatch.setattr(settings, "model_mode", "live")
    monkeypatch.setattr(settings, "live_providers", "anthropic")
    monkeypatch.setattr(AnthropicAdapter, "client", lambda self: fake)

    r = client.post("/requests", json={"project_key": "os", "text": "Build a small tool"})
    root = r.json()
    assert root["status"] == "blocked" and fake.calls == []  # no budget -> nothing was sent
    assert client.post(f"/tasks/{root['id']}/accept", json={}).status_code == 409

    client.put("/budget", json={"monthly_usd": 30, "daily_usd": 5, "per_request_usd": 1})
    r = client.post(f"/tasks/{root['id']}/resume", json={"note": "budget set"})
    assert r.status_code == 200 and r.json()["status"] == "review", r.json()
    assert [c["model"] for c in fake.calls] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-sonnet-5-5"]
    usage = client.get("/usage", params={"root_id": root["id"]}).json()
    assert len(usage) == 3 and all(u["cost_usd"] > 0 for u in usage)
    b = client.get("/budget").json()
    assert 0 < b["spent_month_usd"] < 1 and b["model_mode"] == "live"
    assert client.post(f"/tasks/{root['id']}/resume", json={}).status_code == 409  # only blocked resumes


def test_live_budget_stop_mid_run_keeps_finished_work(client, db, monkeypatch):
    fake = FakeAnthropic(plan_output_tokens=11000)  # the plan really costs ~$0.22
    monkeypatch.setattr(settings, "model_mode", "live")
    monkeypatch.setattr(settings, "live_providers", "anthropic")
    monkeypatch.setattr(AnthropicAdapter, "client", lambda self: fake)
    # Enough for the plan (worst case ~$0.25) but not for research on top (~$0.22 + up to ~$0.08).
    client.put("/budget", json={"monthly_usd": 30, "daily_usd": 5, "per_request_usd": 0.26})
    root = client.post("/requests", json={"text": "Build a small tool"}).json()
    assert root["status"] == "blocked"
    sub = {t["step_key"]: t["status"] for t in root["subtasks"]}
    assert sub["research"] == "todo"  # stopped before sending, left runnable
    assert any("per-request budget" in m["body"] for m in root["messages"])
    client.put("/budget", json={"per_request_usd": 2})
    assert client.post(f"/tasks/{root['id']}/resume", json={}).json()["status"] == "review"


def test_resume_can_redo_finished_steps(client):
    root = client.post("/requests", json={"text": "Build a tool [mock:qa-fail-always]"}).json()
    assert root["status"] == "blocked"
    assert client.post(f"/tasks/{root['id']}/resume", json={"redo": ["nope"]}).status_code == 422
    r = client.post(f"/tasks/{root['id']}/resume", json={"redo": ["build#3"], "note": "new runner"})
    assert r.status_code == 200
    entry = client.get("/audit", params={"action": "request.resumed"}).json()[0]
    assert entry["details"]["redo"] == ["build#3"] and len(entry["details"]["retried_tasks"]) == 2

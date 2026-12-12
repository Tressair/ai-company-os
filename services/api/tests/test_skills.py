"""Skill playbooks in agent prompts, and n8n-mcp documentation tools for the Developer (opt-in)."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import connections, skills
from app.adapters import prompts
from app.adapters.base import NotConfigured
from app.adapters.claude_code import N8N_DOCS_TOOLS, ClaudeCodeRunner, n8n_docs_config
from app.budget import Meter
from app.config import settings
from app.models import Agent


def test_blank_mcp_command_reports_unavailable_without_crashing(monkeypatch):
    monkeypatch.setattr(settings, "n8n_docs_mcp_command", "  ")
    agent = SimpleNamespace(key="developer", model_provider="claude-code", permissions={"actions": ["n8n_docs"]})
    assert connections._mcp_servers([agent])[0]["installed"] is False
    with pytest.raises(NotConfigured, match="command is empty"):
        n8n_docs_config()


@pytest.mark.parametrize("command", ["n8n-mcp --stdio", "cmd /c n8n-mcp --stdio"])
def test_mcp_status_checks_executable_instead_of_final_argument(monkeypatch, command):
    monkeypatch.setattr(settings, "n8n_docs_mcp_command", command)
    monkeypatch.setattr(connections.shutil, "which", lambda executable: executable if executable == "n8n-mcp" else None)
    agent = SimpleNamespace(key="developer", model_provider="claude-code", permissions={"actions": ["n8n_docs"]})
    assert connections._mcp_servers([agent])[0]["installed"] is True


def _skill(root: Path, name: str, description: str, body: str = "Step one. Step two.") -> None:
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n",
                                          encoding="utf-8")


def test_pick_matches_the_agents_own_skills_only(tmp_path):
    _skill(tmp_path, "customer-research", "Interview customers and mine reviews for research")
    _skill(tmp_path, "n8n-workflow-patterns", "Proven n8n workflow patterns for customer research")
    picked = skills.pick("research", "Customer research on cold therapy reviews", tmp_path)
    assert [s.name for s in picked] == ["customer-research"]  # n8n skill is not on the research list
    assert skills.pick("research", "zzz unrelated", tmp_path) == []
    assert skills.pick("unknown-agent", "customer research", tmp_path) == []


def test_pick_is_capped_and_ranked(tmp_path):
    _skill(tmp_path, "marketing-plan", "Full marketing plan for a launch")
    _skill(tmp_path, "launch", "Plan a product launch with a waitlist launch plan")
    _skill(tmp_path, "pricing", "Set pricing for a launch")
    picked = skills.pick("strategy", "Launch plan for the waitlist", tmp_path)
    assert len(picked) == skills.MAX_SKILLS and picked[0].name == "launch"


def test_bad_names_and_missing_files_are_skipped(tmp_path):
    assert skills.load("../secrets", tmp_path) is None
    assert skills.load("customer-research", tmp_path) is None


def test_disabled_gives_nothing(tmp_path, monkeypatch):
    _skill(tmp_path, "customer-research", "customer research")
    monkeypatch.setattr(settings, "skills_enabled", False)
    assert skills.pick("research", "customer research", tmp_path) == []


def test_work_prompt_adds_playbook_with_its_limits(monkeypatch, tmp_path):
    _skill(tmp_path, "copy-editing", "Edit and proofread page copy", "x" * (skills.SKILL_CHARS + 50))
    monkeypatch.setattr(settings, "skills_dir", tmp_path)
    agent = {"key": "qa", "name": "QA", "role": "review"}
    plain = prompts.work_system(agent)
    with_task = prompts.work_system(agent, {"title": "Proofread the page copy"})
    assert plain == prompts.work_system(agent, None) and "<playbook" not in plain
    assert with_task.startswith(plain) and '<playbook name="copy-editing">' in with_task
    assert "The rules above always win" in with_task and "rest of this playbook not included" in with_task


# ---------- n8n-mcp for the Developer ----------
DEV = {"key": "developer", "name": "Developer Agent", "role": "code", "model_provider": "claude-code",
       "model_id": "local"}
TASK = {"title": "Build an n8n workflow node", "description": "", "project": "os", "project_kind": "internal"}


def _run(captured):
    def run(cmd, **kw):
        if "--mcp-config" in cmd:
            path = Path(cmd[cmd.index("--mcp-config") + 1])
            captured["mcp"] = json.loads(path.read_text(encoding="utf-8"))
            captured["mcp_path"] = path
        captured.update(cmd=cmd, **kw)
        body = {"is_error": False, "result": "done", "usage": {}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")
    return run


def test_developer_without_permission_gets_no_mcp(db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    cap: dict = {}
    ClaudeCodeRunner(Meter(db), run=_run(cap)).execute({**DEV, "permissions": ["write_file"]}, TASK, [])
    assert "--strict-mcp-config" in cap["cmd"] and "--mcp-config" not in cap["cmd"]
    assert "MCP_TIMEOUT" not in cap["env"]
    assert "mcp__" not in cap["cmd"][cap["cmd"].index("--allowedTools") + 1]
    cap.clear()
    ClaudeCodeRunner(Meter(db), run=_run(cap)).execute(DEV, TASK, [])  # older caller, no permissions key
    assert "--mcp-config" not in cap["cmd"] and "--strict-mcp-config" in cap["cmd"]


def test_developer_with_n8n_docs_gets_docs_only_server(db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    monkeypatch.setattr(settings, "n8n_docs_mcp_command", "cmd /c n8n-mcp")
    monkeypatch.setenv("N8N_API_KEY", "n8n-secret-should-not-leak")
    cap: dict = {}
    ClaudeCodeRunner(Meter(db), run=_run(cap)).execute({**DEV, "permissions": ["write_file", "n8n_docs"]},
                                                       TASK, [])
    tools = cap["cmd"][cap["cmd"].index("--allowedTools") + 1].split(",")
    assert {t for t in tools if t.startswith("mcp__")} == {f"mcp__n8n-docs__{t}" for t in N8N_DOCS_TOOLS}
    assert not any("n8n_create" in t or "n8n_update" in t or t.endswith("__*") for t in tools)
    server = cap["mcp"]["mcpServers"]["n8n-docs"]
    assert server["command"] == "cmd" and server["args"] == ["/c", "n8n-mcp"]
    assert server["env"]["N8N_API_KEY"] == "" and server["env"]["N8N_API_URL"] == ""
    assert server["env"]["N8N_MCP_TELEMETRY_DISABLED"] == "true"
    assert "N8N_API_KEY" not in cap["env"]
    assert cap["env"]["MCP_TIMEOUT"] == str(settings.n8n_docs_mcp_timeout_ms)  # slow sql.js start (#60)
    assert not cap["mcp_path"].exists()  # temp config removed after the run
    assert (tmp_path / "ws" / "os").resolve() not in cap["mcp_path"].resolve().parents


def test_n8n_docs_config_has_no_instance():
    env = n8n_docs_config()["mcpServers"]["n8n-docs"]["env"]
    assert env["N8N_API_URL"] == "" and env["N8N_API_KEY"] == ""


def test_n8n_docs_is_a_grantable_read_permission(client, db):
    r = client.put("/agents/developer/permissions",
                   json={"actions": ["read", "write_file", "run_tests", "n8n_docs"]})
    assert r.status_code == 200, r.text
    data = client.get("/connections/tools").json()
    acts = {a["name"]: a["risk"] for a in {x["key"]: x for x in data["agents"]}["developer"]["actions"]}
    assert acts["n8n_docs"] == "read"
    assert [s["name"] for s in data["mcp_servers"]] == ["n8n-docs"]
    assert data["mcp_servers"][0]["agents"] == ["developer"]
    assert db.query(Agent).filter_by(key="developer").one().permissions["actions"][-1] == "n8n_docs"


# ---------- the Director routes n8n docs work to the agent that holds the tools (run #54, 2026-12-12) ----------
def test_director_is_not_offered_tool_permissions_as_step_actions():
    text = prompts.plan_system([{"key": "developer", "role": "Code", "tools": ["n8n_docs"]},
                                {"key": "research", "role": "Analysis"}])
    action_line = next(line for line in text.splitlines() if line.startswith("- action_type"))
    assert "n8n_docs" not in action_line and "write_file" in action_line
    dev_line = next(line for line in text.splitlines() if line.startswith("- developer:"))
    research_line = next(line for line in text.splitlines() if line.startswith("- research:"))
    assert "validate_workflow" in dev_line and "validate_workflow" not in research_line


def test_a_planned_tool_permission_never_becomes_a_step_action():
    steps = prompts.to_steps({"steps": [{"key": "validate", "agent": "research", "title": "t", "description": "",
                                         "depends_on": [], "kind": "work", "reviews": "",
                                         "action_type": "n8n_docs", "workflow": ""}]})
    assert "action" not in steps[0]


def test_planner_sees_which_agent_holds_the_n8n_docs_tools(db):
    from app.models import Project
    from app.orchestrator import Orchestrator
    dev = db.query(Agent).filter_by(key="developer").one()
    dev.permissions = {"actions": [*dev.permissions["actions"], "n8n_docs"]}
    db.commit()
    seen = {}

    class Planner:
        name = "planner"

        def plan(self, request, agents):
            seen.update({a["key"]: a for a in agents})
            raise RuntimeError("stop after planning")

    Orchestrator(db, adapter=Planner()).submit_request(db.query(Project).filter_by(key="os").one(), "Check n8n")
    assert seen["developer"]["tools"] == ["n8n_docs"]
    dev_line = prompts.plan_system(list(seen.values())).split("- developer:")[1].split("\n")[0]
    assert "validate_node" in dev_line
    assert not seen["research"].get("tools")

"""GitHub workflow, tested against a real local git repository standing in for GitHub.
The `gh` calls (pull requests) are faked; nothing reaches the network."""
import base64
import json
import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr

from app import gitflow
from app.adapters import ClaudeCodeRunner, NotConfigured
from app.budget import Meter
from app.config import settings

GIT = gitflow.GIT
DEV = {"key": "developer", "name": "Developer Agent", "role": "code", "model_provider": "claude-code",
       "model_id": "local"}


def git(cwd, *args):
    return subprocess.run([GIT, *args], cwd=str(cwd), capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture()
def origin(tmp_path):
    """A bare repository with one commit on main, like a fresh GitHub repo."""
    bare = tmp_path / "origin.git"
    git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(bare))
    seed = tmp_path / "seed"
    git(tmp_path, "clone", "--quiet", str(bare), "seed")
    (seed / "README.md").write_text("# demo\n")
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "init")
    git(seed, "push", "--quiet", "origin", "HEAD:main")
    return bare


class FakeGh:
    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd[1:])
        assert gitflow.os.path.dirname(GIT).lower() in kw["env"]["PATH"].lower()  # gh can find git
        out = "" if cmd[1:3] == ["pr", "list"] else "https://github.com/me/demo/pull/1\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")


def claude_writes(filename, text):
    def run(cmd, **kw):
        Path(kw["cwd"], filename).write_text(text)
        body = {"is_error": False, "result": f"Wrote {filename}", "usage": {}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")
    return run


def task(origin, step="build"):
    return {"id": 9, "title": "Build the tool", "description": "", "request": "r", "round": 1, "attempts": 0,
            "project": "demo", "project_kind": "internal", "repo": str(origin), "default_branch": "main",
            "root_id": 7, "step_key": step}


def test_developer_work_goes_to_an_agent_branch_and_draft_pr(db, origin, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    gh = FakeGh()
    out = ClaudeCodeRunner(Meter(db), run=claude_writes("tool.py", "x = 1\n"), run_gh=gh).execute(
        DEV, task(origin), [])
    branch = "agent/req-7-build"
    assert git(origin, "ls-tree", "--name-only", branch).split() == ["README.md", "tool.py"]
    assert git(origin, "ls-tree", "--name-only", "main").split() == ["README.md"]  # main untouched
    assert "AI Company OS (developer agent)" in git(origin, "log", "-1", "--format=%an", branch)
    create = next(c for c in gh.calls if c[:2] == ["pr", "create"])
    assert "--draft" in create and create[create.index("--base") + 1] == "main"
    assert create[create.index("--head") + 1] == branch
    assert {"kind": "pull_request", "uri": "https://github.com/me/demo/pull/1"} in out["artifacts"]
    assert "## GitHub" in out["body"] and branch in out["body"]

    # Rework round: continues on the same branch, adds a commit
    ClaudeCodeRunner(Meter(db), run=claude_writes("tool.py", "x = 2\n"), run_gh=gh).execute(
        DEV, task(origin, "build#2"), [])
    assert git(origin, "rev-list", "--count", branch) == "3"
    assert git(origin, "show", f"{branch}:tool.py") == "x = 2"

    # Round with no new edits: QA still gets the branch's code
    def claude_idle(cmd, **kw):
        body = {"is_error": False, "result": "Nothing to change", "usage": {}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")
    out = ClaudeCodeRunner(Meter(db), run=claude_idle, run_gh=gh).execute(DEV, task(origin, "build#3"), [])
    assert "tool.py" in out["body"].split("## Files changed")[1]
    assert "(no new commit)" in out["body"]


def test_refuses_dirty_or_foreign_workspace_and_non_agent_push(origin, tmp_path):
    ws = tmp_path / "ws" / "demo"
    ws.mkdir(parents=True)
    (ws / "stray.txt").write_text("not a clone")
    with pytest.raises(NotConfigured, match="not a clone"):
        gitflow.prepare(ws, str(origin), "main", "agent/req-1-x")
    with pytest.raises(NotConfigured, match="agent/"):
        gitflow.prepare(tmp_path / "other", str(origin), "main", "main")
    ws2 = tmp_path / "ws2"
    prep = gitflow.prepare(ws2, str(origin), "main", "agent/req-1-x")
    (ws2 / "left.txt").write_text("uncommitted")
    with pytest.raises(NotConfigured, match="uncommitted"):
        gitflow.prepare(ws2, str(origin), "main", "agent/req-1-x")
    with pytest.raises(NotConfigured):
        gitflow.publish(ws2, gitflow.Prepared(branch="main", base="main", continued=False), "x")
    assert prep.branch == "agent/req-1-x"


def test_branch_names_and_remote_urls():
    assert gitflow.branch_name(14, "implement#3") == "agent/req-14-implement"
    assert gitflow.remote_url("me/demo") == "https://github.com/me/demo.git"


def test_project_repo_can_be_set_by_the_founder(client):
    r = client.patch("/projects/os", json={"repo": "someone/ai-company-os"})
    assert r.status_code == 200 and r.json()["repo"] == "someone/ai-company-os"
    assert client.patch("/projects/os", json={"repo": "not a repo"}).status_code == 422
    assert client.patch("/projects/tressair", json={"repo": "a/b"}).status_code == 422
    assert client.patch("/projects/os", json={"default_branch": "agent/x"}).status_code == 422
    assert client.patch("/projects/os", json={"repo": ""}).json()["repo"] is None


def test_runner_tools_follow_agent_permissions(db, origin, monkeypatch, tmp_path):
    """Phase 5.3: without run_tests / push_remote the runner skips them and says so; main stays untouched."""
    monkeypatch.setattr(settings, "workspaces_dir", tmp_path / "ws")
    gh, test_calls = FakeGh(), []
    dev = {**DEV, "permissions": ["read", "write_file"]}
    out = ClaudeCodeRunner(Meter(db), run=claude_writes("tool.py", "x = 1\n"), run_gh=gh,
                           run_tests=lambda cwd: test_calls.append(cwd)).execute(dev, task(origin), [])
    assert test_calls == []
    assert "no 'run_tests' permission" in out["body"] and out["summary"].startswith("[tests not run]")
    assert "Not pushed" in out["body"] and "no 'push_remote' permission" in out["body"]
    assert gh.calls == []
    assert "agent/req-7-build" not in git(origin, "branch", "--list", "agent/req-7-build")
    assert not any(a["kind"] == "pull_request" for a in out["artifacts"])


# ---- fine-grained GitHub token (plan step C5) -------------------------------------------------------

FAKE_TOKEN = "github_pat_" + "x" * 40


def _git_config(env: dict) -> dict:
    return {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}


def test_without_a_token_git_and_gh_keep_the_founders_login(monkeypatch):
    monkeypatch.setattr(settings, "github_token", SecretStr(""))
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert gitflow.auth_env() is None
    seen = {}
    gitflow.Git(run=lambda cmd, **kw: seen.update(kw) or subprocess.CompletedProcess(cmd, 0, "", ""))(Path("."), "status")
    assert seen["env"] is None  # inherits this process's environment, as before
    assert "GH_TOKEN" not in gitflow.gh_env()


def test_with_a_token_git_uses_only_the_token(monkeypatch):
    monkeypatch.setattr(settings, "github_token", SecretStr(FAKE_TOKEN))
    seen = {}

    def run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw["env"]
        return subprocess.CompletedProcess(cmd, 0, "", "")

    gitflow.Git(run=run)(Path("."), "push", "origin", "HEAD:refs/heads/agent/req-1-x")
    assert FAKE_TOKEN not in " ".join(seen["cmd"])  # never in the command line
    cfg = _git_config(seen["env"])
    assert cfg["credential.helper"] == ""  # no fallback to the founder's stored login
    header = cfg["http.https://github.com/.extraheader"]
    assert header.startswith("AUTHORIZATION: basic ")
    assert base64.b64decode(header.split()[-1]).decode() == f"x-access-token:{FAKE_TOKEN}"
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_token_config_is_added_after_existing_git_config_entries(monkeypatch):
    monkeypatch.setattr(settings, "github_token", SecretStr(FAKE_TOKEN))
    env = gitflow.auth_env({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "false"})
    cfg = _git_config(env)
    assert env["GIT_CONFIG_COUNT"] == "3" and cfg["core.autocrlf"] == "false" and cfg["credential.helper"] == ""


def test_with_a_token_gh_uses_only_the_token(monkeypatch):
    monkeypatch.setattr(settings, "github_token", SecretStr(FAKE_TOKEN))
    monkeypatch.setenv("GITHUB_TOKEN", "some-other-token")
    env = gitflow.gh_env()
    assert env["GH_TOKEN"] == FAKE_TOKEN and "GITHUB_TOKEN" not in env
    assert _git_config(env)["credential.helper"] == ""


def test_claude_code_never_gets_a_github_token(monkeypatch):
    from app.adapters import claude_code
    env = claude_code.clean_env({"PATH": "x", "GITHUB_TOKEN": FAKE_TOKEN, "GH_TOKEN": FAKE_TOKEN})
    assert env == {"PATH": "x"}


def test_github_page_says_which_login_the_agents_use(client, monkeypatch):
    monkeypatch.setattr(settings, "github_token", SecretStr(""))
    assert client.get("/connections/github").json()["tools"]["token"] is False
    monkeypatch.setattr(settings, "github_token", SecretStr(FAKE_TOKEN))
    body = client.get("/connections/github").text
    assert client.get("/connections/github").json()["tools"]["token"] is True and FAKE_TOKEN not in body

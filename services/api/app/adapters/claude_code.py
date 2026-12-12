"""Local runner for the Developer agent: Claude Code in headless mode (`claude -p`).

Safety:
- runs only inside workspaces/<project_key>; connected projects (e.g. Tressair) are refused;
- file tools only (Read, Edit, Write, Glob, Grep): no shell, no web. MCP servers from the founder's own
  Claude settings are never loaded (--strict-mcp-config). The one exception is n8n-mcp in documentation-only
  mode (node docs and validation, no n8n API key, so it cannot reach any n8n instance), and only for an
  agent with the "n8n_docs" permission, with its read-only tools listed one by one;
- provider keys and app secrets are removed from its environment, so it uses the founder's
  Claude subscription login and can never bill the API key by accident;
- prompt passed on stdin, hard timeout, JSON result parsed.
"""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from .. import gitflow, testrunner
from ..audit import redact
from ..config import settings
from . import prompts
from .base import AdapterError, NotConfigured, UsageLimitReached

ALLOWED_TOOLS = "Read,Edit,Write,Glob,Grep"
STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "N8N_API_KEY", "DATABASE_URL",
             "FOUNDER_TOKEN", "POSTGRES_PASSWORD", "TEST_DATABASE_URL", "GITHUB_TOKEN", "GH_TOKEN")
# SHOPIFY_ / N8N_ / OFFSITE_: store, automation and backup keys never reach the Developer agent (Milestone 7).
# Variables of a parent Claude session (desktop app / SDK): they would make the child think it is
# a sub-session using the parent's login, and some carry session tokens.
STRIP_PREFIXES = ("SHOPIFY_", "N8N_", "OFFSITE_", "CLAUDE_CODE_", "CLAUDE_AGENT_SDK_", "CLAUDECODE", "CLAUDE_PID",
                  "USE_LOCAL_OAUTH",
                  "USE_STAGING_OAUTH")
# n8n-mcp documentation tools (github.com/czlonkowski/n8n-mcp). Without N8N_API_URL / N8N_API_KEY it offers
# only these; the n8n_* management tools need a key and are not listed, so they stay refused even if one leaked.
N8N_DOCS_SERVER = "n8n-docs"
N8N_DOCS_TOOLS = ("tools_documentation", "search_nodes", "get_node", "validate_node", "validate_workflow",
                  "search_templates", "get_template")
SAFE_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


FILES_CHARS = 16000  # all changed-file contents passed on to the reviewer
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "node_modules"}


def snapshot(root: Path) -> dict[str, tuple[float, int]]:
    out = {}
    for p in root.rglob("*"):
        if p.is_file() and not SKIP_DIRS.intersection(p.relative_to(root).parts):
            st = p.stat()
            out[p.relative_to(root).as_posix()] = (st.st_mtime, st.st_size)
    return out


def changed_files(before: dict, after: dict) -> list[str]:
    return sorted(p for p, sig in after.items() if before.get(p) != sig)


def files_section(root: Path, paths: list[str]) -> str:
    if not paths:
        return "\n\n## Files changed\n(none)"
    parts, budget = ["\n\n## Files changed"], FILES_CHARS
    for rel in paths:
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            parts.append(f"\n### {rel}\n(binary or unreadable file)")
            continue
        if budget <= 0:
            parts.append(f"\n### {rel}\n(not included: size limit reached)")
            continue
        shown = text[:budget]
        budget -= len(shown)
        cut = "" if len(shown) == len(text) else f"\n… ({len(text) - len(shown)} more characters not shown)"
        parts.append(f"\n### {rel}\n```\n{shown}\n```{cut}")
    return "\n".join(parts)


_USAGE_LIMIT = ("hit your", "usage limit", "out of usage credits", "limit reached", "limit · resets")


def usage_limit_check(text: str) -> None:
    """Claude's subscription usage limit (e.g. "You've hit your 5-hour limit · resets 6:30am"): the run
    stops at once and is not retried; the founder resumes the request after the reset."""
    low = text.lower()
    if any(s in low for s in _USAGE_LIMIT):
        raise UsageLimitReached(f"Claude usage limit reached: {text.strip()[:200]}. Resume the request "
                                "after the limit resets.")


def clean_env(environ) -> dict:
    return {k: v for k, v in environ.items()
            if k not in STRIP_ENV and not k.upper().startswith(STRIP_PREFIXES)}


def n8n_docs_config() -> dict:
    """MCP config for n8n-mcp in documentation-only mode: no n8n address or key, telemetry off."""
    parts = settings.n8n_docs_mcp_command.split()
    if not parts:
        raise NotConfigured("The n8n documentation MCP command is empty")
    command, *args = parts
    return {"mcpServers": {N8N_DOCS_SERVER: {
        "type": "stdio", "command": command, "args": args,
        "env": {"MCP_MODE": "stdio", "LOG_LEVEL": "error", "DISABLE_CONSOLE_OUTPUT": "true",
                "N8N_MCP_TELEMETRY_DISABLED": "true", "N8N_API_URL": "", "N8N_API_KEY": ""},
    }}}


def n8n_docs_tools() -> str:
    return ",".join(f"mcp__{N8N_DOCS_SERVER}__{t}" for t in N8N_DOCS_TOOLS)


class ClaudeCodeRunner:
    name = "claude-code"

    def __init__(self, meter, run=subprocess.run, run_tests=testrunner.run_tests, git=None, run_gh=subprocess.run):
        self.meter = meter
        self._run = run
        self._run_tests = run_tests
        self._git = git or gitflow.Git()
        self._run_gh = run_gh

    def workspace(self, task: dict) -> Path:
        key = str(task.get("project", ""))
        if task.get("project_kind") == "connected":
            raise NotConfigured(f"project '{key}' is a connected system: the developer agent may not edit it")
        if not SAFE_KEY.match(key):
            raise NotConfigured(f"invalid project key for a workspace: {key!r}")
        root = Path(settings.workspaces_dir).resolve()
        path = (root / key).resolve()
        if root not in path.parents:
            raise NotConfigured("workspace path escapes the workspaces folder")
        path.mkdir(parents=True, exist_ok=True)
        return path

    def execute(self, agent: dict, task: dict, context: list[dict]) -> dict:
        cwd = self.workspace(task)
        prompt = (
            prompts.work_system(agent, task)
            + "\n\nWork only inside the current folder. Put tests in test_*.py files (pytest). After you "
              "finish, every test in this folder is run automatically in an isolated container (Python "
              "3.12 + pytest only, no network, no extra packages, read-only folder), and QA sees the real "
              "output, so use only the standard library unless the task says otherwise and do not write "
              "files from tests outside a temporary directory. When done, reply with a short summary of "
              "what you changed and why.\n\n"
            + prompts.work_user(task, context)
        )
        env = clean_env(os.environ)
        prep = None
        if task.get("repo"):  # GitHub project: work on the agent branch for this request + step
            prep = gitflow.prepare(cwd, task["repo"], task.get("default_branch") or "main",
                                   gitflow.branch_name(task.get("root_id", 0), task.get("step_key", "work")),
                                   git=self._git)
        before = snapshot(cwd)
        # Runner tools follow agents.permissions (policy.RUNNER_TOOLS). No "permissions" key = an older
        # caller that predates the check: keep the old behaviour (everything on, except n8n docs, which
        # is opt-in only).
        perms = agent.get("permissions")
        may = (lambda a: True) if perms is None else (lambda a: a in perms)
        n8n_docs = perms is not None and "n8n_docs" in perms
        tools = ALLOWED_TOOLS + ("," + n8n_docs_tools() if n8n_docs else "")
        cmd = [settings.claude_code_exe, "-p", "--output-format", "json", "--permission-mode", "acceptEdits",
               "--allowedTools", tools, "--no-session-persistence", "--strict-mcp-config"]
        if agent.get("model_id") and agent["model_id"] != "local":
            cmd += ["--model", agent["model_id"]]
        mcp_file = None
        try:
            if n8n_docs:  # outside the workspace, so it is never committed or shown to QA
                mcp_config = n8n_docs_config()
                with tempfile.NamedTemporaryFile("w", suffix=".json", prefix="aico-mcp-", delete=False,
                                                 encoding="utf-8") as f:
                    mcp_file = f.name
                    json.dump(mcp_config, f)
                cmd += ["--mcp-config", mcp_file]
                env["MCP_TIMEOUT"] = str(settings.n8n_docs_mcp_timeout_ms)  # slow first start (sql.js)
            proc = self._run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                             cwd=str(cwd), env=env, timeout=settings.claude_code_timeout_s)
        except FileNotFoundError:
            raise NotConfigured(f"Claude Code CLI '{settings.claude_code_exe}' was not found") from None
        except subprocess.TimeoutExpired:
            raise AdapterError(f"Claude Code timed out after {settings.claude_code_timeout_s}s") from None
        finally:
            if mcp_file:
                Path(mcp_file).unlink(missing_ok=True)
        try:
            out = json.loads(proc.stdout)
        except (TypeError, json.JSONDecodeError):
            usage_limit_check(proc.stderr or proc.stdout or "")
            raise AdapterError(f"Claude Code exit {proc.returncode}: {(proc.stderr or proc.stdout or '')[:300]}") \
                from None
        u = out.get("usage") or {}
        usage = {
            "input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0),
            "cache_read_tokens": u.get("cache_read_input_tokens", 0),
            "cache_write_tokens": u.get("cache_creation_input_tokens", 0),
        }
        # Subscription usage: no API bill, so cost 0; the list-price equivalent is kept as a note.
        self.meter.record(agent["key"], self.name, agent.get("model_id") or "local", usage, cost=0.0,
                          note=f"subscription; list-price equivalent ${float(out.get('total_cost_usd') or 0):.4f}")
        if proc.returncode != 0 or out.get("is_error"):
            usage_limit_check(str(out.get("result", "")))
            raise AdapterError(f"Claude Code reported an error: {str(out.get('result', ''))[:300]}")
        result = str(out.get("result", "")).strip()
        changed = changed_files(before, snapshot(cwd))
        if prep is not None and prep.continued:  # rework round: QA must see the whole branch, not just this round
            changed = sorted(set(changed) | set(gitflow.branch_files(cwd, prep, git=self._git)))
        if may("run_tests"):
            tests = self._run_tests(cwd)  # isolated container: the code is actually executed before QA
            status = ("tests PASSED" if tests.passed else "tests FAILED") if tests.ran else "tests not run"
        else:
            tests = testrunner.TestRun(False, False, None, "",
                                       f"agent '{agent.get('key')}' has no 'run_tests' permission")
            status = "tests not run"
        body = result + files_section(cwd, changed) + tests.report()
        artifacts = [{"kind": "workspace", "uri": cwd.as_uri()}] \
            + [{"kind": "file", "uri": (cwd / p).as_uri()} for p in changed]
        if prep is not None and may("push_remote"):
            body += self._publish(cwd, prep, task, status, result, tests, artifacts)
        elif prep is not None:
            body += (f"\n\n## GitHub\nNot pushed: agent '{agent.get('key')}' has no 'push_remote' permission. "
                     f"The work stays on the local branch `{prep.branch}`.")
        return {
            "summary": f"[{status}] " + (result[:1500] or "(no summary)"),
            # The reviewer must see the real code and real test output, not only a description.
            "body": body,
            "artifacts": artifacts,
            "simulated": False,
        }

    def _publish(self, cwd: Path, prep, task: dict, status: str, result: str, tests, artifacts: list) -> str:
        """Commit + push the agent branch and open / update a draft pull request. Never touches main."""
        title = f"{task.get('title', 'Agent work')} (request #{task.get('root_id')})"
        try:
            commit = gitflow.publish(cwd, prep, title, git=self._git)
            if commit is None and not prep.continued:
                return f"\n\n## GitHub\nNo changes to commit; branch `{prep.branch}` not pushed."
            pr_body = (f"Draft opened by the AI Company OS developer agent for request #{task.get('root_id')}.\n"
                       f"Merging is the founder's decision.\n\n**{status}**\n\n{result[:20000]}"
                       f"{tests.report()}")
            url = gitflow.open_draft_pr(cwd, prep, title, redact(pr_body), run=self._run_gh)
        except AdapterError as e:  # the work exists locally; retrying would redo it, so stop for the founder
            raise NotConfigured(f"work done but GitHub publish failed: {e}") from None
        artifacts.append({"kind": "pull_request", "uri": url})
        return (f"\n\n## GitHub\nBranch `{prep.branch}` (base `{prep.base}`), commit {commit or '(no new commit)'}"
                f"\nDraft pull request: {url}")

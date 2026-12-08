"""GitHub workflow for the Developer agent.

Rules (docs/SECURITY.md):
- the agent itself has no git or shell access; this module (the system) runs git;
- work happens on one branch per request and step, named `agent/req-<request>-<step>`; rework
  rounds continue on the same branch, so the pull request shows the whole history;
- the system only ever pushes `agent/*` branches and opens DRAFT pull requests;
- nothing here can push to or merge into the default branch: merging is the founder's decision.
"""
import base64
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .adapters.base import AdapterError, NotConfigured
from .config import settings

REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
def find_exe(name: str, *fallbacks: str) -> str:
    """git / gh may be installed but missing from this process's PATH (e.g. a fresh install)."""
    found = shutil.which(name)
    if found:
        return found
    for path in fallbacks:
        expanded = os.path.expandvars(path)
        if os.path.isfile(expanded):
            return expanded
    return name


GIT = find_exe("git", r"%ProgramFiles%\Git\cmd\git.exe")
GH = find_exe("gh", r"%ProgramFiles%\GitHub CLI\gh.exe")
AUTHOR = ["-c", "user.name=AI Company OS (developer agent)", "-c", "user.email=agents@ai-company-os.invalid"]


@dataclass
class Prepared:
    branch: str
    base: str
    continued: bool  # True if the branch already existed (rework round)


def branch_name(root_id: int, step_key: str) -> str:
    base = re.sub(r"[^a-z0-9-]+", "-", step_key.split("#")[0].lower()).strip("-") or "work"
    return f"agent/req-{root_id}-{base}"[:100]


def remote_url(repo: str) -> str:
    """'owner/name' -> GitHub URL. A local path or URL is used as is (tests, mirrors)."""
    if REPO_RE.match(repo):
        return f"https://github.com/{repo}.git"
    return repo


def github_token() -> str:
    return settings.github_token.get_secret_value().strip()


def auth_env(base: dict | None = None) -> dict | None:
    """Environment for the agents' git calls. With GITHUB_TOKEN set, git sends that token to github.com and
    every credential helper is switched off, so git can never fall back to the founder's own (broader) login.
    The token travels in the environment only: never in the command line, a URL or the workspace's config.
    Without a token: None, i.e. git inherits this process's environment as before."""
    token = github_token()
    if not token:
        return None
    env = dict(os.environ if base is None else base)
    n = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    for i, (key, value) in enumerate([("credential.helper", ""),  # empty value = clear the helper list
                                      ("http.https://github.com/.extraheader", f"AUTHORIZATION: basic {basic}")]):
        env[f"GIT_CONFIG_KEY_{n + i}"] = key
        env[f"GIT_CONFIG_VALUE_{n + i}"] = value
    env["GIT_CONFIG_COUNT"] = str(n + 2)
    env["GIT_TERMINAL_PROMPT"] = "0"  # a refused token fails at once instead of waiting for a password
    env["GCM_INTERACTIVE"] = "never"
    return env


class Git:
    def __init__(self, run=subprocess.run, timeout: int = 300):
        self._run = run
        self.timeout = timeout

    def __call__(self, cwd: Path, *args: str, check: bool = True) -> str:
        proc = self._run([GIT, *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=self.timeout, env=auth_env())
        if check and proc.returncode != 0:
            raise AdapterError(f"git {args[0]} failed: {(proc.stderr or proc.stdout or '').strip()[:300]}")
        return (proc.stdout or "").strip()


def prepare(workspace: Path, repo: str, base: str, branch: str, git: Git | None = None) -> Prepared:
    """Make the workspace a clean checkout of `branch` (continued if it exists, else from `base`)."""
    git = git or Git()
    if not branch.startswith("agent/"):
        raise NotConfigured("agents may only work on agent/* branches")
    if not (workspace / ".git").exists():
        if workspace.exists() and any(workspace.iterdir()):
            raise NotConfigured(f"workspace {workspace.name} has files but is not a clone of {repo}; "
                                "move them away or use a new project")
        workspace.mkdir(parents=True, exist_ok=True)
        git(workspace.parent, "clone", "--quiet", remote_url(repo), workspace.name)
    if git(workspace, "status", "--porcelain"):
        raise NotConfigured("workspace has uncommitted changes from an earlier run; the founder must check it")
    git(workspace, "fetch", "--quiet", "origin")
    exists = bool(git(workspace, "ls-remote", "--heads", "origin", branch))
    start = f"origin/{branch}" if exists else f"origin/{base}"
    git(workspace, "checkout", "--quiet", "-B", branch, start)
    return Prepared(branch=branch, base=base, continued=exists)


def publish(workspace: Path, prep: Prepared, title: str, git: Git | None = None) -> str | None:
    """Commit everything the agent changed and push the agent branch. Returns the commit id or None."""
    git = git or Git()
    if not prep.branch.startswith("agent/") or prep.branch == prep.base:
        raise NotConfigured("refusing to push anything but an agent/* branch")
    git(workspace, "add", "-A")
    if not git(workspace, "status", "--porcelain"):
        return None
    git(workspace, *AUTHOR, "commit", "--quiet", "-m", title[:200])
    git(workspace, "push", "--quiet", "-u", "origin", f"HEAD:refs/heads/{prep.branch}")
    return git(workspace, "rev-parse", "--short", "HEAD")


def branch_files(workspace: Path, prep: Prepared, git: Git | None = None) -> list[str]:
    """Files the agent branch changes compared with the base branch (existing files only)."""
    git = git or Git()
    out = git(workspace, "diff", "--name-only", f"origin/{prep.base}...HEAD", check=False)
    return [p for p in out.splitlines() if p and (workspace / p).is_file()]


def gh_env() -> dict:
    """gh shells out to git itself; make sure git's folder is on its PATH. With GITHUB_TOKEN set, gh uses only
    that token (GH_TOKEN wins over gh's stored login) and git under gh gets the same token-only setup."""
    env = auth_env() or dict(os.environ)
    git_dir = os.path.dirname(GIT)
    if git_dir and git_dir.lower() not in env.get("PATH", "").lower():
        env["PATH"] = git_dir + os.pathsep + env.get("PATH", "")
    token = github_token()
    if token:
        env["GH_TOKEN"] = token
        env.pop("GITHUB_TOKEN", None)
    return env


def open_draft_pr(workspace: Path, prep: Prepared, title: str, body: str, run=subprocess.run) -> str:
    """Open a draft pull request agent-branch -> base (or return the existing one's URL)."""
    def gh(*args: str) -> subprocess.CompletedProcess:
        return run([GH, *args], cwd=str(workspace), capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=120, env=gh_env())
    found = gh("pr", "list", "--head", prep.branch, "--state", "open", "--json", "url", "--jq", ".[0].url")
    if found.returncode == 0 and found.stdout.strip():
        return found.stdout.strip()
    made = gh("pr", "create", "--draft", "--base", prep.base, "--head", prep.branch,
              "--title", title[:200], "--body", body[:60000])
    if made.returncode != 0:
        raise AdapterError(f"could not open the pull request: {(made.stderr or made.stdout).strip()[:300]}")
    return made.stdout.strip().splitlines()[-1]

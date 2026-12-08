"""Integration health (Milestone 6, phase 6.3): is every outside part the system depends on still usable?

Each check is free (no model call, no paid request) and has a short timeout:

| Check | How | Counts only when |
|---|---|---|
| docker | `docker ps -q` (one retry) | always (PostgreSQL, the test sandbox and the restore test need it) |
| testrunner_image | `docker image inspect <TESTRUNNER_IMAGE>` | the test runner is on |
| vault | the Company-Brain folder exists and holds notes | always |
| github_login | `gh auth status` (the founder's own sign-in, used for the agents' pushes and draft PRs without a token) | no `GITHUB_TOKEN` (skipped if `gh` is not installed) |
| github_token | GitHub accepts the agents' fine-grained token (`GET /rate_limit`) and it reaches every project's repository (`GET /repos/<owner/name>`) | `GITHUB_TOKEN` is set |
| github_token_expiry | the expiry date GitHub gives for that token: fails `TOKEN_WARN_DAYS` (14) days before it | `GITHUB_TOKEN` is set and GitHub gives a date |
| github_remote | `git ls-remote origin` in the project checkout (merge watch, review follow-ups) | always |
| anthropic / openai | list the models with the key (free endpoint): proves the key is valid | that provider is live |
| claude_code | `claude --version` | `claude-code` is live |
| ollama | `GET 127.0.0.1:11434/api/tags` | `ollama` is installed |
| shopify | the TRESSAIR store key works and has read and write scopes (app/shopify.py) | Shopify keys are set |
| n8n | the n8n API key works (`GET /api/v1/workflows?limit=1`, app/n8n.py) | n8n keys are set |
| n8n_workflows | no TRESSAIR workflow failed in the last 24 h (from the last n8n summary) | n8n keys are set |

Who runs it: the watchdog, at most every `INTERVAL` (app/watchdog.py). Results are kept in the settings row
`integrations.health` and shown on Operations (`GET /ops` -> `integrations`). Docker not running is
repaired by the watchdog (it starts Docker Desktop before restarting PostgreSQL). Anything a repair cannot
fix (an expired key or sign-in) is told to the founder once, when it starts failing, with the fix to do.

    uv run python -m app.integration_health          # run the checks now and print them (stores nothing)
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

KEY = "integrations.health"
INTERVAL = timedelta(minutes=30)
TOKEN_WARN_DAYS = 14  # the agents' GitHub token: warn this many days before it expires
GITHUB_API = "https://api.github.com"

# What the founder (or the PC session) does when a check fails. Plain words: this text reaches the pop-up.
FIX = {
    "docker": "Docker Desktop is not running. The watchdog tries to start it; if this repeats, open Docker Desktop.",
    "testrunner_image": "The sandbox image for agent tests is missing: rebuild it (infra/testrunner, see README).",
    "vault": "The Obsidian vault folder is missing or empty: check Company-Brain on the PC.",
    "github_login": "The GitHub sign-in on the PC expired: run `gh auth login` (or set up the fine-grained token).",
    "github_token": "GitHub refused the agents' token, or it cannot reach a project's repository: make a new "
                    "fine-grained token with the same settings and every project repository (docs/SECURITY.md), put it "
                    "in .env as GITHUB_TOKEN and restart the worker.",
    "github_token_expiry": "The agents' GitHub token expires soon: make a new fine-grained token with the same settings "
                           "(docs/SECURITY.md), put it in .env as GITHUB_TOKEN and restart the worker.",
    "github_remote": "GitHub cannot be reached from the PC (internet down?). Merge watch waits until it is back.",
    "anthropic": "The Anthropic API key was refused: create a new key and put it in .env.",
    "openai": "The OpenAI API key was refused: create a new key and put it in .env.",
    "claude_code": "Claude Code does not start on the PC: reinstall or sign in again.",
    "ollama": "The local model server (Ollama) does not answer: start Ollama.",
    "shopify": "The TRESSAIR store key was refused or lacks a scope: give the Shopify app read AND write scopes on "
               "products, inventory and orders (docs/SHOPIFY_N8N_KEYS.md), put its keys in .env and restart the API.",
    "n8n": "n8n refused the API key or cannot be reached: make a new key in n8n (Settings, n8n API), put it in .env "
           "as N8N_API_KEY and restart the API.",
    "n8n_workflows": "A TRESSAIR workflow failed on n8n in the last 24 hours: open n8n, Executions, to see why. "
                     "This system does not change n8n workflows.",
}

Runner = Callable[..., subprocess.CompletedProcess]
Http = Callable[[str, dict[str, str]], int]  # url, headers -> HTTP status (0 = no answer)
Fetch = Callable[[str, dict[str, str]], tuple[int, dict[str, str]]]  # url, headers -> (status, lower-case headers)


def http_status(url: str, headers: dict[str, str]) -> int:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https/localhost URLs below
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:  # noqa: BLE001 - no answer at all
        return 0


def http_fetch(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str]]:
    """Like http_status, plus the response headers (lower-case names). Never the body."""
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https URL below
            return r.status, {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
    except Exception:  # noqa: BLE001 - no answer at all
        return 0, {}


def token_expiry(value: str | None) -> datetime | None:
    """GitHub's `github-authentication-token-expiration` header, e.g. "2027-03-08 03:10:29 UTC"."""
    for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M:%S %z"):
        try:
            d = datetime.strptime((value or "").strip(), fmt)
        except ValueError:
            continue
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return None


def project_repos(db) -> list[str]:
    """The GitHub repositories ("owner/name") the Developer works in: every project that has one."""
    from sqlalchemy import select

    from .models import Project
    return sorted({r.strip() for r in db.scalars(select(Project.repo)).all() if r and r.strip()})


def _github_token_checks(token: str, repos: Iterable[str], fetch: Fetch,
                         now: datetime) -> list[tuple[str, bool | None, str]]:
    """The agents' token: accepted, reaches every project repository, and not about to expire.
    The token only goes to api.github.com, in a header; it never appears in a result."""
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
         "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ai-company-os-health"}
    code, headers = fetch(f"{GITHUB_API}/rate_limit", h)  # free, does not count against the rate limit
    if code != 200:
        why = ("token refused (HTTP %d): expired or revoked" % code if code in (401, 403)
               else "no answer (internet down?)" if code == 0 else f"HTTP {code}")
        return [("github_token", False, why), ("github_token_expiry", None, "token not accepted")]
    repos = list(repos)
    missing = []
    for repo in repos:
        c, _ = fetch(f"{GITHUB_API}/repos/{urllib.parse.quote(repo, safe='/')}", h)
        if c != 200:
            missing.append(f"{repo} (HTTP {c})" if c else f"{repo} (no answer)")
    if missing:
        out = [("github_token", False, "cannot reach " + ", ".join(missing))]
    else:
        n = len(repos)
        out = [("github_token", True, f"ok, reaches {n} project repositor{'y' if n == 1 else 'ies'}" if n else "ok")]
    expires = token_expiry(headers.get("github-authentication-token-expiration"))
    if expires is None:
        out.append(("github_token_expiry", None, "GitHub gives no expiry date"))
    else:
        left = expires - now
        when = f"expires {expires:%Y-%m-%d} (in {max(left.days, 0)} days)"
        out.append(("github_token_expiry", left >= timedelta(days=TOKEN_WARN_DAYS), when))
    return out


def _cmd(run: Runner, args: list[str], timeout: int = 20, cwd: str | None = None) -> tuple[bool, str]:
    try:
        p = run(args, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    except FileNotFoundError:
        return False, f"{args[0]} not installed"
    except subprocess.TimeoutExpired:
        return False, f"{args[0]} did not answer within {timeout} s"
    # never return the output itself: `gh` prints account details; only say whether it worked
    return p.returncode == 0, "ok" if p.returncode == 0 else f"exit {p.returncode}"


# Docker Desktop on the PC is slow, not down: `docker info` takes 9-21 s and sometimes over 30 s, `docker version`
# about 6 s, `docker ps` about 2.7 s (measured 2026-12-08). `docker info` made the check flap, so the probe is the
# light `docker ps -q` (it still needs the engine to answer) with one retry before Docker counts as down.
DOCKER_PROBE = ["docker", "ps", "-q"]
DOCKER_TRIES = (20, 25)  # seconds per try; 45 s at most in all


def docker_probe(run: Runner, tries: Iterable[float] = DOCKER_TRIES) -> tuple[bool, str]:
    detail = "not checked"
    for t in tries:
        ok, detail = _cmd(run, DOCKER_PROBE, timeout=max(1, int(t)))
        if ok or detail.endswith("not installed"):
            return ok, detail
    return False, detail


def _http_check(http: Http, url: str, headers: dict[str, str]) -> tuple[bool, str]:
    code = http(url, headers)
    if code == 200:
        return True, "ok"
    if code in (401, 403):
        return False, f"key refused (HTTP {code})"
    if code == 0:
        return False, "no answer (internet down?)"
    return False, f"HTTP {code}"  # e.g. 429 or 5xx: the provider, not the key


def run_checks(settings, run: Runner = subprocess.run, http: Http = http_status,
               which: Callable[[str], str | None] = shutil.which, fetch: Fetch = http_fetch,
               repos: Iterable[str] = (), now: datetime | None = None,
               shopify_http: Any = None, n8n_http: Any = None, db: Any = None) -> list[dict[str, Any]]:
    """Every check, in a fixed order. ok None = not relevant here (skipped), with the reason.
    `repos`: the project repositories the agents' token must reach (project_repos)."""
    out: list[dict[str, Any]] = []

    def add(name: str, ok: bool | None, detail: str) -> None:
        out.append({"name": name, "ok": ok, "detail": detail})

    docker_ok, detail = docker_probe(run)
    add("docker", docker_ok, detail if docker_ok else "Docker is not running" if "exit" in detail else detail)
    if not settings.testrunner_enabled:
        add("testrunner_image", None, "test runner off")
    elif not docker_ok:
        add("testrunner_image", None, "needs Docker")
    else:
        add("testrunner_image", *_cmd(run, ["docker", "image", "inspect", settings.testrunner_image]))
    vault = settings.brain_dir
    has_notes = vault.is_dir() and next(vault.rglob("*.md"), None) is not None
    add("vault", has_notes, "ok" if has_notes else f"{vault} missing or has no notes")
    secret = getattr(settings, "github_token", None)
    token = secret.get_secret_value().strip() if secret is not None else ""
    if token:  # the agents' git and gh use only the token (app/gitflow.py): the founder's login is not used
        add("github_login", None, "not used: the agents use GITHUB_TOKEN")
    elif which("gh"):
        add("github_login", *_cmd(run, ["gh", "auth", "status", "--hostname", "github.com"], timeout=30))
    else:
        add("github_login", None, "gh not installed")
    if token:
        for name, ok, detail in _github_token_checks(token, repos, fetch, now or datetime.now(timezone.utc)):
            add(name, ok, detail)
    else:
        add("github_token", None, "not set: the agents use the founder's own gh login")
        add("github_token_expiry", None, "no token")
    if which("git") and (settings.events_repo_dir / ".git").exists():
        add("github_remote", *_cmd(run, ["git", "ls-remote", "--heads", "origin", settings.events_repo_branch],
                                   timeout=30, cwd=str(settings.events_repo_dir)))
    else:
        add("github_remote", None, "no git checkout")
    live = settings.live_provider_set() if settings.model_mode == "live" else set()
    akey = settings.anthropic_api_key.get_secret_value()
    if "anthropic" not in live:
        add("anthropic", None, "not live")
    elif not akey:
        add("anthropic", False, "no key in .env")
    else:
        add("anthropic", *_http_check(http, "https://api.anthropic.com/v1/models?limit=1",
                                      {"x-api-key": akey, "anthropic-version": "2023-06-01"}))
    okey = settings.openai_api_key.get_secret_value()
    if "openai" not in live:
        add("openai", None, "not live")
    elif not okey:
        add("openai", False, "no key in .env")
    else:
        add("openai", *_http_check(http, "https://api.openai.com/v1/models", {"Authorization": f"Bearer {okey}"}))
    if "claude-code" not in live:
        add("claude_code", None, "not live")
    else:
        add("claude_code", *_cmd(run, [settings.claude_code_exe, "--version"], timeout=60))
    if which("ollama"):
        code = http("http://127.0.0.1:11434/api/tags", {})
        add("ollama", code == 200, "ok" if code == 200 else "does not answer")
    else:
        add("ollama", None, "not installed")
    from . import shopify
    add("shopify", *shopify.check(settings, http=shopify_http))
    from . import n8n
    add("n8n", *n8n.check(settings, http=n8n_http))
    if db is not None:
        add("n8n_workflows", *n8n.failures_check(db, settings))
    else:
        add("n8n_workflows", None, "no database")
    return out


def merge(previous: dict[str, Any] | None, results: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """The new stored value: the latest results, each failing check noting since when it fails. Stores nothing."""
    before = {r["name"]: r for r in ((previous or {}).get("results") or [])}
    for r in results:
        prev = before.get(r["name"]) or {}
        if r["ok"] is False:
            r["failing_since"] = prev.get("failing_since") if prev.get("ok") is False else now.isoformat(
                timespec="seconds")
    return {"checked_at": now.isoformat(timespec="seconds"), "results": results}


def store(db, results: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Keep the latest results; note when each failing check started failing. Returns the new value."""
    from .models import Setting
    row = db.get(Setting, KEY)
    value = merge(row.value if row and isinstance(row.value, dict) else None, results, now)
    if row is None:
        db.add(Setting(key=KEY, value=value))
    else:
        row.value = value
    db.commit()
    return value


def newly_failing(value: dict[str, Any]) -> list[dict[str, Any]]:
    """Checks that started failing in this run (told to the founder once)."""
    at = value.get("checked_at")
    return [r for r in value.get("results", []) if r.get("ok") is False and r.get("failing_since") == at]


def state(db) -> dict[str, Any] | None:
    from .models import Setting
    row = db.get(Setting, KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else None


def due(value: dict[str, Any] | None, now: datetime) -> bool:
    if not value or not value.get("checked_at"):
        return True
    return now - datetime.fromisoformat(value["checked_at"]) >= INTERVAL


def alerts(value: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [{"code": "integration.failed", "name": r["name"], "detail": r.get("detail"),
             "since": r.get("failing_since"), "fix": FIX.get(r["name"], "")}
            for r in (value or {}).get("results", []) if r.get("ok") is False]


def main(argv: list[str] | None = None) -> int:
    from .config import settings
    repos: list[str] = []
    try:
        from .db import SessionLocal
        with SessionLocal() as db:
            repos = project_repos(db)
    except Exception:  # noqa: BLE001 - without the database the token is still checked, just not per repository
        pass
    results = run_checks(settings, repos=repos)
    print(json.dumps(results, indent=2))
    return 0 if all(r["ok"] is not False for r in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

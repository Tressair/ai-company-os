"""Merge watch and merge checklist (follow-up to phase 5.5): read-only, no model, $0.

1. `watch_merges` (called by the scheduler every tick): `git fetch` of the default branch, and one `pr.merged`
   event (app/events.py) per new merge commit whose message names a pull request. Off while the `pr.merged`
   rule is off; switching the rule on only takes a baseline (merges from before are not replayed). Paused:
   it does not look at all, so nothing is lost. Fetch only: it never pulls, checks out or changes files.
2. `review_merge` (run by the `review.followup` job before it files the follow-up request): reads what the
   merge changed (`git diff --numstat` against its first parent) and checks it against a short list of
   things the founder must act on after a merge:

- migration     a database migration: the live database needs `alembic upgrade head` before the API restarts
- dependencies  pyproject / uv.lock / package files: `uv sync --locked` (or npm install) before restarting
- contract      app/job_contract.py changed (its own rule: changing it needs a founder-reviewed PR)
- safety        approval policy, budget, pricing or pause code changed
- settings      .env.example changed: the live .env may need the new setting
- secret_file   a file that looks like a secret (.env, key, certificate) was committed
- no_tests      application code changed but no test changed

Every review is written to the audit log as `review.merged`. A review with at least one finding is also
written as `review.flagged`, which shows on the Approvals page under System alerts (app/escalations.py)
until the founder acknowledges it. Nothing is changed in the repository: the job only runs `git fetch`
(when the commit is not here yet), `git cat-file` and `git diff`.
"""
from __future__ import annotations

import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from sqlalchemy.orm import Session

from .audit import record
from .models import Setting

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MERGE_PR_RE = re.compile(r"Merge pull request #(\d+)")
MAX_FILES_LISTED = 50
MAX_MERGES_PER_LOOK = 20  # a long outage must not flood the queue; the rest follow on the next look
STATE_KEY = "events.merge_watch"


def run_git(repo: Path, *args: str, timeout: int = 120) -> str:
    from .gitflow import GIT
    proc = subprocess.run([GIT, *args], cwd=str(repo), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {(proc.stderr or proc.stdout or '').strip()[:300]}")
    return (proc.stdout or "").strip()


# ---------- 1. merge watch ----------
def _state(db: Session) -> dict[str, Any] | None:
    row = db.get(Setting, STATE_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) and row.value else None


def _set_state(db: Session, value: dict[str, Any] | None) -> None:
    row = db.get(Setting, STATE_KEY)
    if value is None:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(Setting(key=STATE_KEY, value=value))
    else:
        row.value = value
    db.commit()


def watch_merges(db: Session, queue, now: datetime | None = None, git: Callable[..., str] | None = None,
                 repo: Path | None = None, branch: str | None = None,
                 interval_s: int | None = None) -> dict[str, Any] | None:
    """One look for new merges. Returns what it did, or None when there was nothing to do."""
    from . import events
    from .config import settings
    from .control import is_paused
    git = git or run_git
    repo = repo or Path(settings.events_repo_dir).resolve()
    branch = branch or settings.events_repo_branch
    interval_s = settings.events_git_interval_s if interval_s is None else interval_s
    now = now or datetime.now(timezone.utc)
    if not events.is_enabled(db, events.PR_MERGED):
        if _state(db) is not None:
            _set_state(db, None)  # switched on later -> fresh baseline, no replay
        return None
    if is_paused(db):
        return None  # look again after the pause; the state has not moved, so nothing is missed
    state = _state(db)
    if state and state.get("checked_at") and             (now - datetime.fromisoformat(state["checked_at"])).total_seconds() < interval_s:
        return None
    ref = f"origin/{branch}"
    git(repo, "fetch", "--quiet", "origin", branch)
    head = git(repo, "rev-parse", ref)
    if not SHA_RE.match(head):
        raise RuntimeError(f"unexpected answer from git rev-parse {ref}: {head[:60]!r}")
    if not state or not state.get("head"):
        _set_state(db, {"head": head, "checked_at": now.isoformat()})
        return {"baseline": head[:12]}
    if head == state["head"]:
        _set_state(db, {"head": head, "checked_at": now.isoformat()})
        return None
    out = git(repo, "log", "--first-parent", "--merges", "--reverse", "--format=%H%x1f%s", f"{state['head']}..{ref}")
    merges = [(sha, subject) for sha, _, subject in (line.partition("\x1f") for line in out.splitlines())
              if SHA_RE.match(sha)]
    new_head = head
    if len(merges) > MAX_MERGES_PER_LOOK:
        merges = merges[:MAX_MERGES_PER_LOOK]
        new_head = merges[-1][0]
    emitted = []
    for sha, subject in merges:
        m = MERGE_PR_RE.search(subject)
        if not m:
            continue  # a merge that names no pull request (e.g. a local merge pushed by hand)
        number = int(m.group(1))
        emitted.append(events.emit(db, queue, events.PR_MERGED, str(number),
                                   {"number": number, "sha": sha, "title": subject[:200], "branch": branch},
                                   actor="scheduler"))
    # Only now move the head: a crash before this line means the next look emits the same events again,
    # and the same pull request number always gives the same single job.
    _set_state(db, {"head": new_head, "checked_at": now.isoformat() if new_head == head else state["checked_at"]})
    return {"merges": len(merges), "events": emitted}


def merge_watcher(session_factory, queue) -> Callable[[], dict[str, Any] | None]:
    def tick() -> dict[str, Any] | None:
        with session_factory() as db:
            return watch_merges(db, queue)
    return tick


# ---------- 2. merge checklist ----------

CHECKS: tuple[tuple[str, str, Callable[[str], bool]], ...] = (
    ("migration", "database migration: back up, then run `alembic upgrade head` on the live database "
                  "before restarting the API",
     lambda p: "/alembic/versions/" in f"/{p}" or "/migrations/versions/" in f"/{p}"),
    ("dependencies", "dependencies changed: run `uv sync --locked` (or npm install) before restarting",
     lambda p: PurePosixPath(p).name in {"pyproject.toml", "uv.lock", "package.json", "package-lock.json"}),
    ("contract", "the Milestone 5 job contract changed (it needs a founder-reviewed PR)",
     lambda p: p.endswith("app/job_contract.py")),
    ("safety", "approval policy, budget, pricing or pause code changed",
     lambda p: p.endswith(("app/policy.py", "app/budget.py", "app/pricing.py", "app/control.py"))),
    ("settings", ".env.example changed: the live .env may need the new setting",
     lambda p: PurePosixPath(p).name == ".env.example"),
    ("secret_file", "a file that looks like a secret was committed: check it and rotate the secret if real",
     lambda p: (PurePosixPath(p).name == ".env"
                or (PurePosixPath(p).name.startswith(".env.") and not p.endswith(".example"))
                or p.endswith((".pem", ".key", ".pfx", ".p12")))),
)


def _is_code(p: str) -> bool:
    return (p.startswith("services/api/app/") and p.endswith(".py")) or (
        p.startswith("apps/") and p.endswith((".ts", ".tsx")) and "/node_modules/" not in p)


def _is_test(p: str) -> bool:
    name = PurePosixPath(p).name
    return "/tests/" in f"/{p}" or name.startswith("test_") or ".test." in name or ".spec." in name


def review_files(changed: list[tuple[str, int | None, int | None]]) -> dict[str, Any]:
    """Pure part, easy to test: (path, added, deleted) rows -> findings and totals."""
    paths = [p for p, _, _ in changed]
    findings = []
    for code, text, match in CHECKS:
        hits = [p for p in paths if match(p)]
        if hits:
            findings.append({"code": code, "message": text, "files": hits[:10]})
    code_files = [p for p in paths if _is_code(p) and not _is_test(p)]
    if code_files and not any(_is_test(p) for p in paths):
        findings.append({"code": "no_tests", "message": "application code changed but no test changed",
                         "files": code_files[:10]})
    added = sum(a or 0 for _, a, _ in changed)
    deleted = sum(d or 0 for _, _, d in changed)
    return {"files_changed": len(paths), "lines_added": added, "lines_deleted": deleted,
            "tests_changed": sum(1 for p in paths if _is_test(p)), "files": paths[:MAX_FILES_LISTED],
            "findings": findings}


def parse_numstat(out: str) -> list[tuple[str, int | None, int | None]]:
    rows = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        a, d, path = parts[0], parts[1], "\t".join(parts[2:])
        if " => " in path:  # rename shown as {old => new}: keep the new path
            path = re.sub(r"\{[^{}]* => ([^{}]*)\}", r"\1", path).replace("//", "/")
            if " => " in path:
                path = path.split(" => ", 1)[1]
        rows.append((path, int(a) if a.isdigit() else None, int(d) if d.isdigit() else None))
    return rows


def review_merge(db: Session, payload: dict[str, Any], actor: str,
                 git: Callable[..., str] | None = None, repo: Path | None = None) -> dict[str, Any]:
    from .config import settings
    from .worker_runtime.system_jobs import SystemJobError
    git = git or run_git
    repo = repo or Path(settings.events_repo_dir).resolve()
    sha = str((payload or {}).get("sha") or "")
    if not SHA_RE.match(sha):
        raise SystemJobError(f"review.merged needs a full commit id, got {sha[:60]!r}")
    try:
        git(repo, "cat-file", "-e", f"{sha}^{{commit}}")
    except RuntimeError:  # not fetched into this checkout yet
        git(repo, "fetch", "--quiet", "origin", str(payload.get("branch") or settings.events_repo_branch))
        git(repo, "cat-file", "-e", f"{sha}^{{commit}}")
    numstat = git(repo, "diff", "--numstat", "-M", f"{sha}^1", sha)
    result = review_files(parse_numstat(numstat))
    pr = payload.get("pr") or payload.get("number")  # the pr.merged event calls it "number"
    subject = payload.get("subject") or payload.get("title")
    result.update({"sha": sha, "short": sha[:7], "pr": pr, "subject": subject})
    target = f"pr:{pr}" if pr else f"commit:{sha[:12]}"
    record(db, actor, "review.merged", target, result)
    if result["findings"]:
        record(db, actor, "review.flagged", target,
               {"sha": sha[:12], "pr": pr, "subject": subject,
                "findings": [{"code": f["code"], "message": f["message"], "files": f["files"][:5]}
                             for f in result["findings"]]})
    db.commit()
    return {k: result[k] for k in ("sha", "pr", "files_changed", "lines_added", "lines_deleted",
                                   "tests_changed")} | {"findings": [f["code"] for f in result["findings"]]}

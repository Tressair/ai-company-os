"""Follow-up review of a merged pull request (Milestone 5, phase 5.5): read-only, no model, $0.

The `pr-merged` event source (app/job_scheduler/events.py) queues one `review.merged` job per new merge
commit on the default branch. This job reads what the merge changed (`git diff --numstat` against its
first parent) and checks it against a short list of things the founder must act on after a merge:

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
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from sqlalchemy.orm import Session

from .audit import record

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_FILES_LISTED = 50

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
    from .job_scheduler.events import run_git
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
    result.update({"sha": sha, "short": sha[:7], "pr": payload.get("pr"), "subject": payload.get("subject")})
    target = f"pr:{payload['pr']}" if payload.get("pr") else f"commit:{sha[:12]}"
    record(db, actor, "review.merged", target, result)
    if result["findings"]:
        record(db, actor, "review.flagged", target,
               {"sha": sha[:12], "pr": payload.get("pr"), "subject": payload.get("subject"),
                "findings": [{"code": f["code"], "message": f["message"], "files": f["files"][:5]}
                             for f in result["findings"]]})
    db.commit()
    return {k: result[k] for k in ("sha", "pr", "files_changed", "lines_added", "lines_deleted",
                                   "tests_changed")} | {"findings": [f["code"] for f in result["findings"]]}

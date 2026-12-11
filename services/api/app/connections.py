"""Read-only views for the Command Center's integration pages: Obsidian vault, GitHub, tools and connections.

Everything here is read from data the system already keeps (the vault folder, the database, settings).
Nothing calls GitHub or any other outside service, nothing is written, and no secret value is returned:
for a key only "set" or "not set" is reported.
"""
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import brain, gitflow

from .config import settings
from .models import Agent, Approval, Artifact, AuditLog, Integration, KnowledgeDoc, Project, Task, as_utc
from .policy import risk_of


def _iso(dt: datetime | None) -> str | None:
    return None if dt is None else as_utc(dt).isoformat(timespec="seconds")


# ---------- Obsidian ----------
def _vault_files(root: Path) -> dict[str, float]:
    """Notes the sync would read (same skip rules as brain.sync_vault), with their modification time."""
    files: dict[str, float] = {}
    if not root.is_dir():
        return files
    for path in root.rglob("*.md"):
        rel = path.relative_to(root).as_posix()
        if brain._skipped(rel, path.name):
            continue
        try:
            files[rel] = path.stat().st_mtime
        except OSError:
            continue
    return files


def obsidian(db: Session) -> dict:
    root = brain.vault()
    files = _vault_files(root)
    status = brain.index_status(db)
    last_ok = db.scalar(select(AuditLog.ts).where(AuditLog.action == "brain.synced")
                        .order_by(AuditLog.id.desc()).limit(1))
    since = as_utc(last_ok).timestamp() if last_ok else 0.0
    # each indexed note -> when the index last took it in (a sync, or the system writing the note itself)
    indexed = {path: max(since, as_utc(ts).timestamp() if ts else 0.0) for path, ts in db.execute(
        select(KnowledgeDoc.source_path, KnowledgeDoc.updated_at).where(KnowledgeDoc.source_path.is_not(None))).all()}
    edited = [rel for rel, mtime in files.items() if rel in indexed and mtime > indexed[rel] + 2]  # 2 s clock slack
    folders: dict[str, int] = {}
    for rel in files:
        top = rel.split("/")[0] if "/" in rel else "(top level)"
        folders[top] = folders.get(top, 0) + 1
    recent = db.scalars(select(KnowledgeDoc).where(KnowledgeDoc.source_path.is_not(None))
                        .order_by(KnowledgeDoc.updated_at.desc(), KnowledgeDoc.id.desc()).limit(12)).all()
    syncs = db.scalars(select(AuditLog).where(AuditLog.action.in_(("brain.synced", "brain.sync_failed")))
                       .order_by(AuditLog.id.desc()).limit(10)).all()
    pending = db.scalar(select(func.count()).select_from(Approval).where(
        Approval.action_type == "memory_note", Approval.status == "pending")) or 0
    return {
        # only the folder name: the full path stays on this PC
        "vault": {"name": root.name, "exists": root.is_dir(), "notes": len(files),
                  "folders": [{"name": k, "notes": v} for k, v in sorted(folders.items())]},
        "pending_sync": {
            "new": sorted(rel for rel in files if rel not in indexed)[:20],
            "new_count": sum(1 for rel in files if rel not in indexed),
            "edited_since_sync": len(edited),
            "missing": sum(1 for rel in indexed if rel not in files),
        },
        "index": status,
        "proposals_pending": pending,
        "recent": [{"id": d.id, "title": d.title, "kind": d.kind, "status": d.status, "path": d.source_path,
                    "verified_by": d.verified_by, "updated_at": _iso(d.updated_at)} for d in recent],
        "syncs": [{"id": a.id, "at": _iso(a.ts), "ok": a.action == "brain.synced", "actor": a.actor,
                   "details": a.details} for a in syncs],
    }


# ---------- GitHub ----------
def _verdict(db: Session, task: Task) -> dict | None:
    """Latest QA review of this step (the review step that points at it), if there is one."""
    review = db.scalar(select(Task).where(Task.root_id == task.root_id, Task.reviews_key == task.step_key,
                                          Task.kind == "review").order_by(Task.round.desc(), Task.id.desc()).limit(1))
    if review is None:
        return None
    summary = review.result_summary or ""
    verdict = summary.split(":")[0].strip().upper() if review.status == "done" else None
    return {"task_id": review.id, "status": review.status, "round": review.round,
            "verdict": verdict if verdict in ("PASS", "FAIL") else None, "summary": summary[:300]}


def github(db: Session) -> dict:
    projects = db.scalars(select(Project).order_by(Project.id)).all()
    rows = db.execute(select(Artifact, Task).join(Task, Artifact.task_id == Task.id)
                      .where(Artifact.kind == "pull_request").order_by(Artifact.id.desc()).limit(200)).all()
    prs: list[dict] = []
    seen: set[str] = set()
    for art, task in rows:  # a rework round updates the same pull request: show it once, newest first
        if art.uri in seen:
            continue
        seen.add(art.uri)
        root = db.get(Task, task.root_id) if task.root_id else task
        project = root.project if root else None
        prs.append({
            "url": art.uri, "created_at": _iso(art.created_at),
            "branch": gitflow.branch_name(task.root_id or task.id, task.step_key),
            "base": project.default_branch if project else None,
            "project": project.key if project else None,
            "request": {"id": root.id, "title": root.title, "status": root.status} if root else None,
            "step": {"id": task.id, "key": task.step_key, "title": task.title, "status": task.status,
                     "round": task.round},
            "qa": _verdict(db, task),
        })
    counts: dict[str, int] = {}
    for p in prs:
        if p["project"]:
            counts[p["project"]] = counts.get(p["project"], 0) + 1
    return {
        "tools": {"git": bool(shutil.which(gitflow.GIT) or os.path.isfile(gitflow.GIT)),
                  "gh": bool(shutil.which(gitflow.GH) or os.path.isfile(gitflow.GH)),
                  # True = the agents use the fine-grained GITHUB_TOKEN; False = the founder's own login
                  "token": bool(gitflow.github_token())},
        "projects": [{"key": p.key, "name": p.name, "kind": p.kind, "repo": p.repo,
                      "default_branch": p.default_branch, "pull_requests": counts.get(p.key, 0)} for p in projects],
        "pull_requests": prs,
    }


# ---------- tools and connections ----------
TOOLS = {
    "anthropic": "Claude models through the Anthropic API",
    "openai": "OpenAI models through the OpenAI API",
    "claude-code": "Claude Code on this PC with your subscription: file tools only (Read, Edit, Write, Glob, Grep), "
                   "no shell, no web, no MCP servers except n8n documentation with the n8n_docs permission, "
                   "only inside workspaces/<project>",
    "n8n": "n8n: runs only workflows on the founder's allow-list, each run approved first (Milestone 7.4)",
    "mock": "simulated agent (free, for tests and previews)",
}


def _key_set(ref: str | None) -> bool | None:
    if not ref:
        return None
    if ref == "ANTHROPIC_API_KEY":
        return bool(settings.anthropic_api_key.get_secret_value())
    if ref == "OPENAI_API_KEY":
        return bool(settings.openai_api_key.get_secret_value())
    return bool(os.environ.get(ref))


def _provider_state(provider: str) -> str:
    """What a call to this provider does right now: live | simulated | not connected."""
    if provider == "mock" or settings.model_mode != "live":
        return "simulated"
    if provider not in settings.live_provider_set():
        return "simulated"
    if provider == "anthropic":
        return "live" if settings.anthropic_api_key.get_secret_value() else "missing key"
    if provider == "openai":
        return "live" if settings.openai_api_key.get_secret_value() else "missing key"
    if provider == "claude-code":
        return "live" if shutil.which(settings.claude_code_exe) else "not installed"
    if provider == "n8n":
        from . import n8n
        return "live" if n8n.configured(settings) else "missing key"
    return "not connected"


def _mcp_servers(agents) -> list[dict]:
    users = [a.key for a in agents
             if a.model_provider == "claude-code" and "n8n_docs" in (a.permissions or {}).get("actions", [])]
    if not users:
        return []
    parts = settings.n8n_docs_mcp_command.split()
    executable = parts[2] if len(parts) >= 3 and parts[:2] == ["cmd", "/c"] else next(iter(parts), "")
    return [{"name": "n8n-docs", "package": "n8n-mcp", "mode": "documentation only (no n8n API key)",
             "agents": users, "installed": bool(executable and shutil.which(executable))}]


def tools(db: Session) -> dict:
    integrations = db.scalars(select(Integration).order_by(Integration.id)).all()
    agents = db.scalars(select(Agent).order_by(Agent.id)).all()
    return {
        "model_mode": settings.model_mode,
        "integrations": [{"name": i.name, "kind": i.kind, "status": i.status, "secret_ref": i.secret_ref,
                          "key_set": _key_set(i.secret_ref), "config": i.config,
                          "state": _provider_state(i.name) if i.kind in ("llm", "local") else i.status}
                         for i in integrations],
        "agents": [{"key": a.key, "name": a.name, "status": a.status, "provider": a.model_provider,
                    "model": a.model_id, "tool": TOOLS.get(a.model_provider, a.model_provider),
                    "state": _provider_state(a.model_provider),
                    "actions": [{"name": act, "risk": risk_of(act)}
                                for act in (a.permissions or {}).get("actions", [])]} for a in agents],
        "checks": {
            "claude_code_installed": bool(shutil.which(settings.claude_code_exe)),
            "test_runner": settings.testrunner_enabled,
            "embeddings": settings.embeddings_enabled,
            "background_runs": settings.background_runs,
        },
        # Claude Code runs with MCP turned off (docs/SECURITY.md section 9), except n8n-mcp in
        # documentation-only mode for agents the founder gave the "n8n_docs" permission.
        "mcp_servers": _mcp_servers(agents),
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }

"""Workflow Engine data (Command Center, second pass): one request as a graph, built only from records.

Nodes are the request's real steps (tasks) plus two fixed ends: the Director (plans the work) and the
Founder (reviews the final report). Edges are the steps' real dependencies and review links. Each node's
state and timing come from the tasks table and the audit log; nothing is drawn that did not happen.
The dashboard reloads this whenever a live event for the request arrives.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Approval, AuditLog, Task, as_utc

MAX_EVENTS = 300


def _iso(dt) -> str | None:
    return as_utc(dt).isoformat() if dt is not None else None


def graph(db: Session, root_id: int) -> dict | None:
    root = db.get(Task, root_id)
    if root is None or root.kind != "root":
        return None
    steps = list(db.scalars(select(Task).where(Task.root_id == root.id, Task.id != root.id).order_by(Task.id)))
    ids = {t.id for t in steps} | {root.id}
    approvals = list(db.scalars(select(Approval).where(Approval.task_id.in_(ids))))
    targets = [f"task:{i}" for i in ids] + [f"approval:{a.id}" for a in approvals]
    rows = list(db.scalars(select(AuditLog).where(AuditLog.target.in_(targets))
                           .order_by(AuditLog.id.desc()).limit(MAX_EVENTS)))
    rows.reverse()  # oldest first
    by_id = {t.id: t for t in steps}
    approval_task = {f"approval:{a.id}": a.task_id for a in approvals}

    reviewer = {(t.reviews_key, t.round): t.step_key for t in steps if t.kind == "review"}

    def step_of(e: AuditLog) -> str | None:
        tid = approval_task.get(e.target)
        if tid is None and e.target.startswith("task:"):
            tid = int(e.target.split(":", 1)[1])
        if tid == root.id:
            return None
        t = by_id.get(tid)
        if t is not None and e.action == "review.recorded":  # recorded on the reviewed work: show it on QA
            return reviewer.get((t.step_key, (e.details or {}).get("round", t.round)), t.step_key)
        return t.step_key if t else None

    events, timing = [], {}
    for e in rows:
        key = step_of(e)
        events.append({"id": e.id, "ts": _iso(e.ts), "actor": e.actor, "action": e.action, "step": key,
                       "details": e.details})
        if key:
            tm = timing.setdefault(key, {"started_at": None, "finished_at": None, "events": 0})
            tm["events"] += 1
            if e.action == "task.started":
                tm["started_at"] = tm["started_at"] or _iso(e.ts)
            if e.action in ("task.completed", "review.recorded", "task.error", "task.stopped", "policy.denied"):
                tm["finished_at"] = _iso(e.ts)

    planned = any(e.action == "task.planned" for e in rows)
    nodes = [{"id": "director", "type": "director", "label": "Director", "agent": "director",
              "status": "done" if planned else ("in_progress" if root.status == "in_progress" else "todo")}]
    for t in steps:
        node = {"id": t.step_key, "type": t.kind, "label": t.title, "agent": t.assignee_key, "status": t.status,
                "round": t.round, "attempts": t.attempts, "summary": t.result_summary[:500], "task_id": t.id,
                "action": (t.action or {}).get("type") if t.action else None,
                "pending_approvals": sum(a.status == "pending" and a.task_id == t.id for a in approvals)}
        node.update(timing.get(t.step_key, {"started_at": None, "finished_at": None, "events": 0}))
        nodes.append(node)
    founder_status = {"done": "done", "review": "awaiting_approval"}.get(root.status, "todo")
    nodes.append({"id": "founder", "type": "founder", "label": "Founder review", "agent": "founder",
                  "status": founder_status})

    keys = {t.step_key for t in steps}
    edges = []
    for t in steps:
        deps = [d for d in t.depends_on if d in keys]
        if not deps:
            edges.append({"source": "director", "target": t.step_key, "kind": "plan"})
        kinds = {s.step_key: s.kind for s in steps}
        for d in deps:
            rework = kinds.get(d) == "review" and t.kind == "work" and t.round > 1
            edges.append({"source": d, "target": t.step_key, "kind": "rework" if rework else "depends"})
        if t.kind == "review" and t.reviews_key in keys and t.reviews_key not in deps:
            edges.append({"source": t.reviews_key, "target": t.step_key, "kind": "reviews"})
    needed = {e["source"] for e in edges}
    for t in steps:
        if t.step_key not in needed:
            edges.append({"source": t.step_key, "target": "founder", "kind": "report"})
    return {"root": {"id": root.id, "title": root.title, "status": root.status, "project_id": root.project_id,
                     "created_at": _iso(root.created_at), "summary": root.result_summary[:500]},
            "nodes": nodes, "edges": edges, "events": events}

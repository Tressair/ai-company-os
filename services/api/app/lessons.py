"""Weekly lessons and decisions, proposed automatically (Milestone 5, phase 5.6).

`propose_weekly(db)` looks at the last 7 days and, per department, collects what went wrong:

- QA rework: a review said FAIL (the work was sent back);
- failed steps: a step ended failed (refused action, crash, out of attempts);
- founder rejections: the founder said no to an action an agent asked for (these feed decisions only).

A department with at least MIN_EVIDENCE rework or failure items gets ONE proposed lesson note ("Weekly lessons: <dept>,
<ISO week>"). When the founder rejected the same kind of action at least twice, one proposed decision
note records it. Both land in Proposals/ as assumptions, with a low-risk memory approval for the founder
(approve = verified and moved to Lessons-Learned/ or Decisions/, reject = Proposals/Rejected). Nothing is
written as verified knowledge, no model is called (so it costs nothing), and running it twice in the same
week proposes nothing new.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import brain
from .audit import record
from .config import settings
from .models import Approval, AuditLog, Task, utcnow

MIN_EVIDENCE = 2
WINDOW = timedelta(days=7)
MAX_ITEMS = 12  # per note
SKIP_ACTIONS = ("memory_note", "escalation")


def _week(now: datetime) -> str:
    y, w, _ = now.isocalendar()
    return f"{y}-W{w:02d}"


def _dept(task: Task | None) -> str:
    return (task.assignee.department if task and task.assignee and task.assignee.department else "General")


def collect(db: Session, since: datetime) -> dict[str, list[dict[str, Any]]]:
    """Evidence per department since `since`: [{kind, task, request, text}].

    Closing a stuck request withdraws its other pending action approvals (rejected, note WITHDRAWN_NOTE)
    and fails their steps. The founder decided nothing about those actions, so neither the approvals nor
    their failed steps count as evidence."""
    from .orchestrator import WITHDRAWN_NOTE
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    withdrawn = set(db.scalars(select(Approval.task_id).where(Approval.status == "rejected",
                                                              Approval.note == WITHDRAWN_NOTE)))
    tasks = db.scalars(select(Task).where(Task.kind != "root", Task.updated_at >= since).order_by(Task.id))
    for t in tasks:
        if t.id in withdrawn:
            continue
        if t.kind == "review" and t.result_summary.startswith("FAIL"):
            work = db.scalar(select(Task).where(Task.root_id == t.root_id, Task.step_key == (t.reviews_key or ""))
                             .limit(1))
            out[_dept(work)].append({"kind": "QA rework", "task": t.id, "request": t.root_id,
                                     "text": f"{(work.title if work else t.title)[:150]}: {t.result_summary[:400]}"})
        elif t.status == "failed" and not t.result_summary.startswith("Rejected by founder"):  # those are decisions
            out[_dept(t)].append({"kind": "failed step", "task": t.id, "request": t.root_id,
                                  "text": f"{t.title[:150]}: {t.result_summary[:400]}"})
    for a in db.scalars(select(Approval).where(Approval.status == "rejected", Approval.decided_at >= since,
                                               Approval.action_type.not_in(SKIP_ACTIONS),
                                               Approval.note != WITHDRAWN_NOTE)):
        out[_dept(a.task)].append({"kind": "founder rejected", "task": a.task_id, "request": a.task.root_id,
                                   "action": a.action_type,
                                   "text": f"{a.action_type} on '{a.task.title[:150]}'" + (f": {a.note[:300]}" if a.note else "")})
    return out


def _proposed_before(db: Session, key: str) -> bool:
    """Once per department (or action) and week, even after the founder rejected the proposal (rejecting
    deletes the note, so this is read from the audit log, which keeps everything)."""
    return db.scalar(select(AuditLog.id).where(AuditLog.action == "lessons.proposed", AuditLog.target == key)
                     .limit(1)) is not None


def _propose(db: Session, key: str, kind: str, title: str, body: str, department: str, task_id: int,
             actor: str) -> int:
    from .orchestrator import MEMORY_ACTION
    doc = brain.propose_note(db, "director", title, body, kind=kind, department=department, actor=actor)
    approval = Approval(task_id=task_id, requested_by="director", action_type=MEMORY_ACTION, risk="low",
                        details={"doc_id": doc.id, "path": doc.source_path, "title": doc.title,
                                 "request": "weekly lessons", "excerpt": doc.body[:600], "reversible": True,
                                 "reason": "Proposed automatically from this week's work; approve to mark it verified."},
                        expires_at=utcnow() + timedelta(hours=max(settings.approval_ttl_hours, 24 * 7)))
    db.add(approval)
    db.flush()
    record(db, actor, "approval.requested", f"approval:{approval.id}",
           {"task": task_id, "action": MEMORY_ACTION, "risk": "low", "doc": doc.id, "weekly": kind})
    record(db, actor, "lessons.proposed", key, {"doc": doc.id, "title": title})
    return doc.id


def propose_weekly(db: Session, actor: str = "system", now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    week = _week(now)
    evidence = collect(db, now - WINDOW)
    proposed, skipped = [], []
    for dept, all_items in sorted(evidence.items()):
        items = [i for i in all_items if i["kind"] != "founder rejected"]  # rejections become decisions below
        if len(items) < MIN_EVIDENCE:
            continue
        title = f"Weekly lessons: {dept}, {week}"
        key = f"weekly-lesson:{dept}:{week}"
        if _proposed_before(db, key):
            skipped.append(title)
            continue
        counts = Counter(i["kind"] for i in items)
        lines = [f"- **{i['kind']}** (request #{i['request']}): {i['text']}" for i in items[:MAX_ITEMS]]
        body = (f"What went wrong in {dept} in the 7 days up to {now.date().isoformat()}: "
                + ", ".join(f"{n} {k}" for k, n in counts.most_common()) + ".\n\n## Evidence\n" + "\n".join(lines)
                + (f"\n- ... and {len(items) - MAX_ITEMS} more" if len(items) > MAX_ITEMS else "")
                + "\n\n## Lesson to confirm\nWhat should this team do differently? Edit this note before "
                  "approving it, or reject it if it was a one-off.\n\n## Status\nProposed automatically; "
                  "an assumption until the founder approves it.")
        try:
            proposed.append(_propose(db, key, "lesson", title, body, dept, items[-1]["task"], actor))
        except brain.BrainError as e:
            record(db, actor, "brain.proposal_refused", "lessons.weekly", {"title": title, "reason": str(e)[:200]})
    rejected = [i for items in evidence.values() for i in items if i["kind"] == "founder rejected"]
    for action, n in Counter(i["action"] for i in rejected).most_common():
        if n < MIN_EVIDENCE:
            break
        title = f"Weekly decision: founder declined '{action}' {n} times, {week}"
        key = f"weekly-decision:{action}:{week}"
        if _proposed_before(db, key):
            skipped.append(title)
            continue
        mine = [i for i in rejected if i["action"] == action]
        dept = Counter(d for d, items in evidence.items() for i in items if i in mine).most_common(1)[0][0]
        body = (f"This week the founder declined `{action}` {n} times:\n"
                + "\n".join(f"- request #{i['request']}: {i['text']}" for i in mine[:MAX_ITEMS])
                + "\n\n## Decision to confirm\nShould agents stop asking for this action in these cases? "
                  "Approve to record it as a decision, reject if each case was different.\n\n## Status\n"
                  "Proposed automatically; an assumption until the founder approves it.")
        try:
            proposed.append(_propose(db, key, "decision", title, body, dept, mine[-1]["task"], actor))
        except brain.BrainError as e:
            record(db, actor, "brain.proposal_refused", "lessons.weekly", {"title": title, "reason": str(e)[:200]})
    result = {"week": week, "departments": {d: len(i) for d, i in sorted(evidence.items())},
              "proposed": proposed, "skipped": skipped}
    record(db, actor, "lessons.weekly", "brain", result)
    db.commit()
    return result

"""Weekly lessons and decisions, proposed automatically (Milestone 5, phase 5.6).

`propose_weekly(db)` looks at the last 7 days and, per department, collects what went wrong:

- QA rework: a review said FAIL (the work was sent back);
- failed steps: a step ended failed (refused action, crash, out of attempts, approval expired);
- stuck requests: a request got stuck (and raised an escalation) for a reason no failed step or review
  shows: a spend cap or a model provider stopped a step, the step limit, a plan that could not be made.
  The line says what the founder did about it (retry or close, with the note) and how the request stands;
- founder rejections: the founder said no to an action an agent asked for (these feed decisions only).

A department with at least MIN_EVIDENCE new items gets ONE proposed lesson note ("Weekly lessons: <dept>,
<ISO week>"). When the founder rejected the same kind of action at least twice, one proposed decision
note records it. Any other founder decision with a written reason (allow or refuse an action, retry or
close a stuck request) gets a proposed decision note of its own, at most MAX_SINGLE_DECISIONS per run
(the rest wait for the next run). All of them land in Proposals/ as assumptions, with a low-risk memory
approval for the founder (approve = verified and moved to Lessons-Learned/ or Decisions/, reject =
Proposals/Rejected). Nothing is written as verified knowledge and no model is called (so it costs nothing).

Never the same evidence twice: every proposal records its sources (task, approval or audit ids) in its
`lessons.proposed` audit record (a refused one in `brain.proposal_refused`), and later runs leave those
sources out, whatever the founder did with the proposal. A second run proposes only what is new: a manual
run mid-week does not hide the rest of the week from Friday's run (that note is titled "..., part 2"),
and the next window, which overlaps this one, does not repeat it.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from . import brain
from .audit import record
from .config import settings
from .models import Approval, AuditLog, Task, as_utc, utcnow

MIN_EVIDENCE = 2
WINDOW = timedelta(days=7)
MAX_ITEMS = 12  # per note
MAX_SINGLE_DECISIONS = 5  # per run
SKIP_ACTIONS = ("memory_note", "escalation")
REFUSED = "lessons.weekly"  # target of a `brain.proposal_refused` record from this job
# A block reason that other evidence already shows (the failed step, the QA reviews, the founder's
# rejection), or a follow-up review parked on purpose (phase 5.5): not a stuck-request item of its own.
_SHOWN_ELSEWHERE = re.compile(
    r"was refused by policy|failed after \d+ attempts|was interrupted \d+ times|^qa still failing"
    r"|was rejected by the founder|^approval for .* expired|^follow-up review of merged pr", re.IGNORECASE)
_QUOTED = re.compile(r"'([^']{1,300})'")
_NOW = {"done": "accepted", "review": "finished, waiting for the founder's acceptance", "failed": "closed",
        "blocked": "still stuck", "plan_review": "waiting for the plan review", "in_progress": "running again",
        "todo": "running again"}


def _week(now: datetime) -> str:
    y, w, _ = now.isocalendar()
    return f"{y}-W{w:02d}"


def _dept(task: Task | None) -> str:
    return (task.assignee.department if task and task.assignee and task.assignee.department else "General")


def _id(target: str | None, kind: str) -> int | None:
    m = re.fullmatch(rf"{kind}:(\d+)", target or "")
    return int(m.group(1)) if m else None


def _step_named(db: Session, root: Task, reason: str) -> Task | None:
    """The latest step of the request whose title the reason quotes ('<step title>'), if any."""
    titles = _QUOTED.findall(reason or "")
    if not titles:
        return None
    return db.scalar(select(Task).where(Task.root_id == root.id, Task.id != root.id, Task.title.in_(titles))
                     .order_by(Task.id.desc()).limit(1))


def _stuck(db: Session, ev: AuditLog) -> tuple[str, dict[str, Any]] | None:
    """A `task.blocked` record as evidence, with its department, or None when other evidence shows it."""
    reason = str((ev.details or {}).get("reason") or "").strip()
    root = db.get(Task, _id(ev.target, "task") or 0)
    if root is None or root.kind != "root" or _SHOWN_ELSEWHERE.search(reason):
        return None
    step = _step_named(db, root, reason)
    esc = db.scalar(select(Approval).where(
        Approval.task_id == root.id, Approval.action_type == "escalation",
        Approval.status.in_(("approved", "rejected")), Approval.decided_at >= ev.ts)
        .order_by(Approval.decided_at, Approval.id).limit(1))
    if esc is None:
        then = "no decision yet"
    else:
        then = ("the founder retried it" if esc.status == "approved" else "the founder closed it") \
            + (f" (note: \"{esc.note[:200]}\")" if esc.note else "")
    text = (f"'{root.title[:150]}' got stuck on {as_utc(ev.ts).date().isoformat()}: {reason[:300]} "
            f"Then {then}; now {_NOW.get(root.status, root.status)}.")
    return _dept(step or root), {"kind": "stuck request", "task": root.id, "request": root.id,
                                 "source": f"blocked:{ev.id}", "text": text}


def collect(db: Session, since: datetime) -> dict[str, list[dict[str, Any]]]:
    """Evidence per department since `since`: [{kind, task, request, text, source}] (+ action and
    approval for a founder rejection). `source` names the evidence, so it is proposed only once.

    Closing a stuck request withdraws its other pending action approvals (rejected, note WITHDRAWN_NOTE)
    and fails their steps. The founder decided nothing about those actions, so neither the approvals nor
    their failed steps count as evidence. The stuck request itself does."""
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
            out[_dept(work)].append({"kind": "QA rework", "task": t.id, "request": t.root_id, "source": f"task:{t.id}",
                                     "text": f"{(work.title if work else t.title)[:150]}: {t.result_summary[:400]}"})
        elif t.status == "failed" and not t.result_summary.startswith("Rejected by founder"):  # those are decisions
            out[_dept(t)].append({"kind": "failed step", "task": t.id, "request": t.root_id, "source": f"task:{t.id}",
                                  "text": f"{t.title[:150]}: {t.result_summary[:400]}"})
    for ev in db.scalars(select(AuditLog).where(AuditLog.action == "task.blocked", AuditLog.ts >= since)
                         .order_by(AuditLog.id)):
        if (found := _stuck(db, ev)) is not None:
            out[found[0]].append(found[1])
    for a in db.scalars(select(Approval).where(Approval.status == "rejected", Approval.decided_at >= since,
                                               Approval.action_type.not_in(SKIP_ACTIONS),
                                               Approval.note != WITHDRAWN_NOTE).order_by(Approval.id)):
        out[_dept(a.task)].append({"kind": "founder rejected", "task": a.task_id, "request": a.task.root_id,
                                   "action": a.action_type, "approval": a.id, "source": f"approval:{a.id}",
                                   "text": f"{a.action_type} on '{a.task.title[:150]}'" + (f": {a.note[:300]}" if a.note else "")})
    return out


def founder_decisions(db: Session, since: datetime) -> list[dict[str, Any]]:
    """Founder decisions with a written reason since `since`, oldest first: allowing or refusing an
    action, retrying or closing a stuck request (`approval.decided` with a note; a decision about a
    proposed note is about memory, not work). Each: {source, task, department, title, body}."""
    out = []
    for ev in db.scalars(select(AuditLog).where(AuditLog.action == "approval.decided", AuditLog.ts >= since)
                         .order_by(AuditLog.id)):
        d = ev.details or {}
        note = str(d.get("note") or "").strip()
        approval = db.get(Approval, _id(ev.target, "approval") or 0)
        if not note or approval is None or d.get("action") == "memory_note" or approval.task is None:
            continue
        task = approval.task
        root = task if task.kind == "root" else db.get(Task, task.root_id or 0)
        if root is None:
            continue
        approved = d.get("decision") == "approved"
        if approval.action_type == "escalation":
            reason = str((approval.details or {}).get("reason") or "")
            step = _step_named(db, root, reason)
            verb = "retry the stuck request" if approved else "close the stuck request"
            context = f"The request was stuck: {reason[:600]}"
        else:
            step = task if task.kind != "root" else None
            verb = f"allow '{approval.action_type}'" if approved else f"refuse '{approval.action_type}'"
            context = f"The request: {root.description[:600]}"
        where = f" (step '{step.title[:120]}')" if step is not None else ""
        body = (f"On {as_utc(ev.ts).date().isoformat()} the founder decided to {verb} for request #{root.id} "
                f"'{root.title[:150]}'{where}.\n\n## Founder's reason\n{note[:2000]}\n\n## Context\n{context}\n\n"
                "## Decision to confirm\nShould this guide later work? Approve to record it as a decision, "
                "reject it if it was a one-off.\n\n## Status\nProposed automatically; an assumption until the "
                "founder approves it.")
        out.append({"source": f"approval:{approval.id}", "task": root.id, "department": _dept(step or root),
                    "title": f"Decision: {verb} (request #{root.id}: {root.title[:80]})", "body": body})
    return out


def _used(db: Session) -> set[str]:
    """Every source an earlier proposal used, or a refused one tried to: never proposed again, even after
    the founder rejected the proposal (rejecting deletes the note; the audit log keeps everything)."""
    used: set[str] = set()
    for details in db.scalars(select(AuditLog.details).where(or_(
            AuditLog.action == "lessons.proposed",
            and_(AuditLog.action == "brain.proposal_refused", AuditLog.target == REFUSED)))):
        used.update(str(s) for s in (details or {}).get("sources") or [])
    return used


def _times_proposed(db: Session, key: str) -> int:
    return len(db.scalars(select(AuditLog.id).where(AuditLog.action == "lessons.proposed",
                                                    AuditLog.target == key)).all())


def _propose(db: Session, key: str, kind: str, title: str, body: str, department: str, task_id: int,
             actor: str, sources: list[str]) -> int:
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
    record(db, actor, "lessons.proposed", key, {"doc": doc.id, "title": title, "sources": sources})
    return doc.id


def propose_weekly(db: Session, actor: str = "system", now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    week = _week(now)
    since = now - WINDOW
    evidence = collect(db, since)
    used = _used(db)
    proposed: list[int] = []
    skipped: list[str] = []

    def propose(key: str, kind: str, title: str, body: str, department: str, task_id: int,
                sources: list[str]) -> None:
        used.update(sources)
        try:
            proposed.append(_propose(db, key, kind, title, body, department, task_id, actor, sources))
        except brain.BrainError as e:  # e.g. the text looks like it holds a credential: never written
            record(db, actor, "brain.proposal_refused", REFUSED,
                   {"title": title, "reason": str(e)[:200], "sources": sources})

    for dept, all_items in sorted(evidence.items()):
        problems = [i for i in all_items if i["kind"] != "founder rejected"]  # rejections become decisions below
        items = [i for i in problems if i["source"] not in used]
        title = f"Weekly lessons: {dept}, {week}"
        if len(items) < MIN_EVIDENCE:
            if len(problems) >= MIN_EVIDENCE:
                skipped.append(title)  # already proposed by an earlier run
            continue
        key = f"weekly-lesson:{dept}:{week}"
        if n := _times_proposed(db, key):  # an earlier run this week proposed the evidence it had then
            title += f", part {n + 1}"
        counts = Counter(i["kind"] for i in items)
        lines = [f"- **{i['kind']}** (request #{i['request']}): {i['text']}" for i in items[:MAX_ITEMS]]
        body = (f"What went wrong in {dept} in the 7 days up to {now.date().isoformat()}: "
                + ", ".join(f"{n} {k}" for k, n in counts.most_common()) + ".\n\n## Evidence\n" + "\n".join(lines)
                + (f"\n- ... and {len(items) - MAX_ITEMS} more" if len(items) > MAX_ITEMS else "")
                + "\n\n## Lesson to confirm\nWhat should this team do differently? Edit this note before "
                  "approving it, or reject it if it was a one-off.\n\n## Status\nProposed automatically; "
                  "an assumption until the founder approves it.")
        propose(key, "lesson", title, body, dept, items[-1]["task"], [i["source"] for i in items])

    rejections = [i for items in evidence.values() for i in items if i["kind"] == "founder rejected"]
    for action, total in Counter(i["action"] for i in rejections).most_common():
        if total < MIN_EVIDENCE:
            break
        mine = [i for i in rejections if i["action"] == action and i["source"] not in used]
        n = len(mine)
        title = f"Weekly decision: founder declined '{action}' {n} times, {week}"
        if n < MIN_EVIDENCE:
            skipped.append(f"Weekly decision: founder declined '{action}' {total} times, {week}")
            continue
        key = f"weekly-decision:{action}:{week}"
        dept = Counter(d for d, items in evidence.items() for i in items if i in mine).most_common(1)[0][0]
        body = (f"This week the founder declined `{action}` {n} times:\n"
                + "\n".join(f"- request #{i['request']}: {i['text']}" for i in mine[:MAX_ITEMS])
                + "\n\n## Decision to confirm\nShould agents stop asking for this action in these cases? "
                  "Approve to record it as a decision, reject if each case was different.\n\n## Status\n"
                  "Proposed automatically; an assumption until the founder approves it.")
        propose(key, "decision", title, body, dept, mine[-1]["task"], [i["source"] for i in mine])

    singles = [d for d in founder_decisions(db, since) if d["source"] not in used]  # after the grouped ones
    for d in singles[:MAX_SINGLE_DECISIONS]:
        propose(f"decision:{d['source']}", "decision", d["title"], d["body"], d["department"], d["task"],
                [d["source"]])
    result = {"week": week, "departments": {d: len(i) for d, i in sorted(evidence.items())},
              "proposed": proposed, "skipped": skipped,
              "left_for_next_run": max(0, len(singles) - MAX_SINGLE_DECISIONS)}
    record(db, actor, "lessons.weekly", "brain", result)
    db.commit()
    return result

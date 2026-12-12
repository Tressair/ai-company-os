"""Central AI Director: plans a founder request into tasks, runs them in dependency order,
routes reviews, pauses for approvals and consolidates the result.

Everything goes through the database (tasks, messages, approvals, audit_log), so any agent or
person can see the full history. Phase 1 runs synchronously; Phase 2 moves this into a
LangGraph graph with checkpoints behind the same public methods.
"""
import hashlib
import json
from datetime import timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import brain, control, knowledge, policy, routing
from .adapters import ModelAdapter, NonRetryableError, get_adapter
from .audit import record
from .budget import Meter
from .config import settings
from .models import Agent, Approval, Artifact, AuditLog, KnowledgeDoc, Message, Project, Task, as_utc, utcnow

ROOT_STOPPED = {"review", "done", "failed", "blocked", "plan_review"}
PLAN_EDITABLE = {"plan_review", "in_progress", "blocked"}  # request states in which the founder may edit the plan
PLAN_FIELDS = ("agent", "title", "description", "depends_on", "kind", "reviews")
MEMORY_ACTION = "memory_note"  # approval type for an agent's proposed note (never clears an action)
ESCALATION_ACTION = "escalation"  # a "read and decide" item for the founder: no action runs on approval itself
ESCALATION_TTL_DAYS = 30  # an unanswered escalation just expires; the request stays blocked
WITHDRAWN_NOTE = "request closed by the founder"  # an action approval withdrawn when its request is closed
RUNNER_ACTION = "runner_tools"  # what a policy.denied record names when the runner itself is not allowed
MAX_PROPOSALS = 2  # proposed notes per step
CONTEXT_ITEM_CHARS = 12000  # full result of one earlier step passed to the next agent
CONTEXT_RESULT_CHARS = 24000  # all earlier-step results together (keeps prompts and cost bounded)


class OrchestratorError(Exception):
    pass


class ConflictError(OrchestratorError):
    pass


def validate_plan(steps: list[dict], agent_keys: set[str]) -> None:
    if not steps:
        raise ValueError("plan is empty")
    seen: set[str] = set()
    for s in steps:
        key = s.get("key")
        if not key or key in seen or key == "root" or "#" in key:
            raise ValueError(f"invalid or duplicate step key: {key!r}")
        if s.get("agent") not in agent_keys:
            raise ValueError(f"step {key!r}: unknown agent {s.get('agent')!r}")
        if not s.get("title"):
            raise ValueError(f"step {key!r}: missing title")
        for dep in s.get("depends_on", []):
            if dep not in seen:  # only earlier steps: prevents cycles
                raise ValueError(f"step {key!r}: depends on unknown or later step {dep!r}")
        if s.get("kind", "work") not in ("work", "review"):
            raise ValueError(f"step {key!r}: invalid kind")
        if s.get("kind") == "review" and s.get("reviews") not in seen:
            raise ValueError(f"step {key!r}: reviews unknown step {s.get('reviews')!r}")
        action = s.get("action")
        if action is not None and not (isinstance(action, dict) and isinstance(action.get("type"), str)):
            raise ValueError(f"step {key!r}: invalid action")
        seen.add(key)


def dependency_order(steps: list[dict]) -> list[dict]:
    """Steps in an order where every step comes after the steps it depends on or reviews (stable:
    keeps the given order where it can). Raises ValueError on a cycle or an unknown step."""
    keys = [s.get("key") for s in steps]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate step key")
    by_key = {s["key"]: s for s in steps}
    done: list[dict] = []
    placed: set[str] = set()
    pending = list(steps)
    while pending:
        for s in pending:
            needs = list(s.get("depends_on", [])) + ([s["reviews"]] if s.get("reviews") else [])
            unknown = [k for k in needs if k not in by_key]
            if unknown:
                raise ValueError(f"step {s['key']!r}: depends on unknown step {unknown[0]!r}")
            if all(k in placed for k in needs):
                done.append(s)
                placed.add(s["key"])
                pending.remove(s)
                break
        else:
            raise ValueError("the steps depend on each other in a circle")
    return done


def _live_providers() -> set[str] | None:
    """Providers a route may use: the live ones in live mode; any in mock mode (the mock ignores them)."""
    return settings.live_provider_set() if settings.model_mode == "live" else None


def run_blocker(db: Session, root: Task, review_plan: bool) -> str:
    """Why this request may not run now ('' = it may). A run needs an approved plan.start for the
    current plan revision: from the founder's Start, or for a request sent without plan review, from
    the request itself. A review-plan request may only be planned before that. Requests from before
    these approvals existed keep running at revision 1 (see below)."""
    rev = root.plan_revision or 1
    starts = list(db.scalars(select(Approval).where(Approval.task_id == root.id,
                                                    Approval.action_type == "plan.start")))
    if any(a.status == "approved" and (a.details or {}).get("plan_revision") == rev for a in starts):
        return ""
    if not starts and rev == 1:
        # Rows from before migration 0010 have no plan.start approval: a no-review request ran on its
        # submit, a reviewed one on the founder's Start, which was only audited (plan.started) then.
        if not review_plan:
            return ""
        if db.scalar(select(AuditLog.id).where(AuditLog.action == "plan.started",
                                               AuditLog.target == f"task:{root.id}").limit(1)):
            return ""
    if review_plan:
        return "" if root.status == "todo" else f"revision {rev} was not started by the founder"
    return f"no founder approval for revision {rev}"


class Orchestrator:
    def __init__(self, db: Session, adapter: ModelAdapter | None = None, launcher=None):
        """`launcher(root_id)` runs a request after submit / approve / resume / unpause. Default: run it
        right here (tests, CLI). The API passes runner.launch so requests run in the background."""
        self._launch = launcher or self.run
        self.db = db
        self.meter = Meter(db)
        self.adapter = adapter or get_adapter(self.meter)

    # ---------- helpers ----------
    def _agent(self, key: str) -> Agent:
        agent = self.db.scalar(select(Agent).where(Agent.key == key))
        if agent is None or agent.status != "active":
            raise OrchestratorError(f"agent '{key}' is not available")
        return agent

    def _msg(self, task: Task, from_agent: str, type_: str, body: str, to_agent: str | None = None,
             payload: dict | None = None) -> None:
        self.db.add(Message(task_id=task.id, from_agent=from_agent, to_agent=to_agent, type=type_,
                            body=body, payload=payload or {}))

    def _children(self, root_id: int) -> list[Task]:
        return list(self.db.scalars(
            select(Task).where(Task.root_id == root_id, Task.id != root_id).order_by(Task.id)))

    def _block_root(self, root: Task, reason: str) -> None:
        root.status = "blocked"
        self._msg(root, "director", "error", f"Blocked: {reason}", to_agent="founder")
        record(self.db, "agent:director", "task.blocked", f"task:{root.id}", {"reason": reason})
        self._escalate(root, reason)

    def _escalate(self, root: Task, reason: str) -> None:
        """Phase 5.4: a blocked request becomes one item on the Approvals page. Approve = retry it
        (same as Resume); reject = close it. One pending escalation per request."""
        pending = self.db.scalar(select(Approval).where(
            Approval.task_id == root.id, Approval.action_type == ESCALATION_ACTION, Approval.status == "pending"))
        if pending is not None:
            pending.details = {**pending.details, "reason": reason[:1000]}
            return
        esc = Approval(task_id=root.id, requested_by="director", action_type=ESCALATION_ACTION, risk="info",
                       details={"kind": "request.blocked", "request": root.title, "reason": reason[:1000]},
                       expires_at=utcnow() + timedelta(days=ESCALATION_TTL_DAYS))
        self.db.add(esc)
        self.db.flush()
        record(self.db, "agent:director", "escalation.raised", f"approval:{esc.id}",
               {"request": root.id, "reason": reason[:300]})

    def _close_escalations(self, root: Task, actor: str, note: str) -> None:
        for a in self.db.scalars(select(Approval).where(
                Approval.task_id == root.id, Approval.action_type == ESCALATION_ACTION,
                Approval.status == "pending")):
            a.status, a.decided_by, a.decided_at, a.note = "approved", actor, utcnow(), note

    # ---------- public API ----------
    def submit_request(self, project: Project, text: str, actor: str = "founder", review_plan: bool = False) -> Task:
        director = self._agent("director")
        title = text.strip().splitlines()[0][:120] if text.strip() else "Request"
        root = Task(project_id=project.id, title=title, description=text, assignee_agent_id=director.id,
                    status="todo", step_key="root", kind="root")
        self.db.add(root)
        self.db.flush()
        root.root_id = root.id
        self._msg(root, actor, "instruction", text, to_agent="director",
                  payload={"review_plan": True} if review_plan else None)
        record(self.db, actor, "request.submitted", f"task:{root.id}",
               {"project": project.key, **({"review_plan": True} if review_plan else {})})
        if not review_plan:
            # Single approval pathway: a request the founder sends without plan review is itself the
            # founder's go for revision 1. It is recorded like a Start, so every run checks the same thing.
            self.db.add(Approval(task_id=root.id, requested_by=actor, action_type="plan.start", status="approved",
                                 risk="low", decided_by=actor, decided_at=utcnow(), expires_at=utcnow(),
                                 details={"plan_revision": 1, "source": "founder_request"},
                                 dedupe_key=f"plan.start:{root.id}:1"))
        self.db.commit()
        self._launch(root.id)
        return root

    def run(self, root_id: int, max_steps: int = 200) -> None:
        for _ in range(max_steps):
            progressed = self._step(root_id)
            self.db.commit()
            if not progressed:
                return
        root = self.db.get(Task, root_id)
        self._block_root(root, f"step limit ({max_steps}) reached")
        self.db.commit()

    def decide_approval(self, approval_id: int, decision: str, note: str = "", actor: str = "founder") -> Approval:
        self.expire_approvals()
        approval = self.db.get(Approval, approval_id)
        if approval is None:
            raise OrchestratorError("approval not found")
        if approval.status != "pending":
            raise ConflictError(f"approval is already {approval.status}")
        if decision not in ("approve", "reject"):
            raise OrchestratorError("decision must be 'approve' or 'reject'")
        approval.status = "approved" if decision == "approve" else "rejected"
        approval.decided_by = actor
        approval.decided_at = utcnow()
        approval.note = note
        if approval.action_type == MEMORY_ACTION:
            return self._decide_memory(approval, actor, note)
        if approval.action_type == ESCALATION_ACTION:
            return self._decide_escalation(approval, actor, note)
        task = approval.task
        root = self.db.get(Task, task.root_id)
        record(self.db, actor, "approval.decided", f"approval:{approval.id}",
               {"decision": approval.status, "task": task.id, "action": approval.action_type, "note": note})
        if approval.status == "approved":
            task.status = "todo"
            self._msg(task, actor, "instruction", f"Approved: {approval.action_type}. {note}".strip(),
                      to_agent=task.assignee_key)
        else:
            task.status = "failed"
            task.result_summary = f"Rejected by founder. {note}".strip()
            self._msg(task, actor, "error", task.result_summary, to_agent=task.assignee_key)
            if root.status not in ("failed", "done"):  # never reopen a closed or finished request
                self._block_root(root, f"'{task.title}' was rejected by the founder.")
        self.db.commit()
        if approval.status == "approved":
            self._launch(root.id)
        return approval

    def _decide_escalation(self, approval: Approval, actor: str, note: str) -> Approval:
        """Approve = retry the blocked request (Resume). Reject = close it for good (status failed)."""
        root = approval.task
        record(self.db, actor, "approval.decided", f"approval:{approval.id}",
               {"decision": approval.status, "task": root.id, "action": ESCALATION_ACTION, "note": note})
        if root.status != "blocked":  # already resumed, closed or finished some other way
            approval.note = (note + f" (request was already '{root.status}')").strip()
            self.db.commit()
            return approval
        if approval.status == "approved":
            self.db.flush()
            self.resume(root.id, actor=actor, note=note or "retried from the escalation")
        else:
            root.status = "failed"
            root.result_summary = f"Closed by the founder. {note}".strip()
            # a closed request takes nothing further: its other pending action approvals go with it
            for other in self.db.scalars(select(Approval).join(Task, Task.id == Approval.task_id).where(
                    Task.root_id == root.id, Approval.status == "pending",
                    Approval.action_type.not_in((MEMORY_ACTION, ESCALATION_ACTION)))):
                other.status, other.decided_by, other.decided_at = "rejected", actor, utcnow()
                other.note = WITHDRAWN_NOTE
                if other.task.status not in ("done", "failed"):
                    other.task.status = "failed"
            self._msg(root, actor, "instruction", root.result_summary, to_agent="director")
            record(self.db, actor, "request.closed", f"task:{root.id}", {"note": note})
            self.db.commit()
        return approval

    def _decide_memory(self, approval: Approval, actor: str, note: str) -> Approval:
        """A proposed note: approve = verified and moved to its folder; reject = moved to
        Proposals/Rejected and dropped from the index. The request itself is not affected."""
        doc = self.db.get(KnowledgeDoc, approval.details.get("doc_id") or 0)
        record(self.db, actor, "approval.decided", f"approval:{approval.id}",
               {"decision": approval.status, "task": approval.task_id, "action": MEMORY_ACTION, "note": note})
        if doc is None or doc.kind != "proposal":
            approval.note = (note + " (the proposed note no longer exists)").strip()
        else:
            try:
                if approval.status == "approved":
                    brain.approve_proposal(self.db, doc, actor, note)
                    approval.details = {**approval.details, "path": doc.source_path}
                else:
                    brain.reject_proposal(self.db, doc, actor, note)
            except (brain.BrainError, OSError) as e:
                self.db.rollback()
                raise OrchestratorError(f"could not update the proposed note: {e}") from e
        self.db.commit()
        return approval

    def expire_approvals(self) -> int:
        now = utcnow()
        count = 0
        for a in list(self.db.scalars(select(Approval).where(Approval.status == "pending"))):
            if as_utc(a.expires_at) <= now and a.action_type in (MEMORY_ACTION, ESCALATION_ACTION):
                # an unanswered proposal just stays an unapproved assumption in Proposals/
                a.status, a.decided_by, a.decided_at = "expired", "system", now
                record(self.db, "system", "approval.expired", f"approval:{a.id}", {"task": a.task_id})
                count += 1
                continue
            if as_utc(a.expires_at) <= now:
                a.status = "expired"
                a.decided_by = "system"
                a.decided_at = now
                a.task.status = "failed"
                a.task.result_summary = "Approval expired without a decision."
                record(self.db, "system", "approval.expired", f"approval:{a.id}", {"task": a.task_id})
                root = self.db.get(Task, a.task.root_id)
                if root.status not in ROOT_STOPPED:
                    self._block_root(root, f"approval for '{a.task.title}' expired.")
                count += 1
        self.db.commit()
        return count

    def resume(self, root_id: int, actor: str = "founder", note: str = "", redo: list[str] | None = None) -> Task:
        """Founder retries a blocked request (e.g. after raising the budget or adding a key).
        Failed steps get a fresh set of attempts; finished steps are kept, except the step keys in
        `redo`, which run again (e.g. after the system gained a new capability)."""
        root = self.db.get(Task, root_id)
        if root is None or root.kind != "root":
            raise OrchestratorError("request not found")
        if root.status != "blocked":
            raise ConflictError(f"request is '{root.status}', only 'blocked' can be resumed")
        children = self._children(root_id)
        redo = set(redo or [])
        unknown = redo - {t.step_key for t in children}
        if unknown:
            raise OrchestratorError(f"unknown step(s) to redo: {sorted(unknown)}")
        retried = []
        for t in children:
            if t.status in ("failed", "in_progress") or t.step_key in redo:
                t.status, t.attempts = "todo", 0
                retried.append(t.id)
        # Bridge E: work that runs again is a new version, so a review that passed the old version does
        # not count for it. Such a review runs again (its old verdict stays in the log as superseded).
        redone = {t.step_key for t in children if t.step_key in redo and t.kind != "review"}
        for other in children:
            if other.kind == "review" and other.reviews_key in redone and other.status == "done":
                record(self.db, actor, "review.superseded", f"task:{other.id}",
                       {"verdict": other.result_summary[:20], "reviewed": other.reviews_key,
                        "again_as": other.step_key, "reason": "redo"})
                other.status, other.attempts, other.result_summary = "todo", 0, ""
                retried.append(other.id)
        root.status = "in_progress" if children else "todo"
        self._close_escalations(root, actor, f"resumed. {note}".strip())
        self._msg(root, actor, "instruction", f"Resumed by founder. {note}".strip(), to_agent="director")
        record(self.db, actor, "request.resumed", f"task:{root.id}",
               {"retried_tasks": retried, "redo": sorted(redo), "note": note})
        self.db.commit()
        self._launch(root.id)
        return root

    def accept(self, root_id: int, actor: str = "founder", note: str = "") -> Task:
        root = self.db.get(Task, root_id)
        if root is None or root.kind != "root":
            raise OrchestratorError("request not found")
        if root.status != "review":
            raise ConflictError(f"request is '{root.status}', only 'review' can be accepted")
        root.status = "done"
        self._msg(root, actor, "review", f"Accepted by founder. {note}".strip(), to_agent="director",
                  payload={"verdict": "ACCEPTED"})
        record(self.db, actor, "request.accepted", f"task:{root.id}", {"note": note})
        report = self._latest_report(root) or root.result_summary
        self._remember(root, "decision", f"Accepted: {root.title}",
                       f"The founder accepted request #{root.id}.\n\n## Founder note\n{note or '(none)'}\n\n"
                       f"## Request\n{root.description[:3000]}\n\n## Result\n{report[:6000]}",
                       status="verified", verified_by="founder", actor=actor,
                       department=root.assignee.department if root.assignee else None)
        self.db.commit()
        return root

    def _remember(self, root: Task, kind: str, title: str, body: str, **kw) -> None:
        """Write a note to the Company-Brain vault. A memory failure never blocks the work itself."""
        project = self.db.get(Project, root.project_id)
        try:
            with self.db.begin_nested():
                brain.write_note(self.db, kind, title, body, project=project.key if project else None,
                                 request_id=root.id, tags=[kind], **kw)
        except Exception as e:
            record(self.db, "system", "brain.write_failed", f"task:{root.id}", {"kind": kind, "error": str(e)[:300]})

    def _lessons(self, root: Task, children: list[Task]) -> None:
        """QA failed, the work was redone and then passed: record what went wrong and how it was fixed."""
        by_key = {c.step_key: c for c in children}
        for review in children:
            if review.kind != "review" or not review.result_summary.startswith("FAIL"):
                continue
            nxt = by_key.get(f"{review.step_key.split('#')[0]}#{review.round + 1}")
            if nxt is None or not nxt.result_summary.startswith("PASS"):
                continue
            work = by_key.get(nxt.reviews_key or "")
            base = (work.title.split(": ", 1)[-1] if work else review.title)[:150]
            self._remember(root, "lesson", f"Lesson: {base}",
                           f"While working on request #{root.id} ({root.title[:200]}), QA rejected round "
                           f"{review.round} of '{base}'.\n\n## What QA found\n{review.result_summary[:3000]}\n\n"
                           f"## How it was fixed (round {nxt.round}, then QA PASS)\n"
                           f"{(work.result_summary if work else '')[:3000]}\n\n"
                           "## Status\nAssumption until the founder confirms the lesson is general.",
                           status="assumption", actor="agent:director",
                           department=work.assignee.department if work and work.assignee else None)

    # ---------- the loop ----------
    # ---------- plan editing (founder) ----------
    @staticmethod
    def plan_digest(steps: list[dict], scope: dict | None = None) -> str:
        """sha256 of what the founder approves: the scope (business unit, per-request spending cap) and each
        step's key, agent, kind, dependencies, reviewed step, approval gate / write target, title and
        instructions, in plan order. Status and lock state are left out."""
        body = [[s["key"], s["agent"], s["kind"], list(s["depends_on"] or []), s["reviews"] or None,
                 s["action"], s["title"], s["description"]] for s in steps]
        payload = {"scope": scope or {}, "steps": body}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()

    def plan_scope(self, root: Task) -> dict:
        """What else the founder approves with the steps: which business unit, and its spending cap."""
        from .budget import get_caps
        project = self.db.get(Project, root.project_id)
        return {"business_unit": project.key if project else None,
                "per_request_cap_usd": float(get_caps(self.db).get("per_request_usd", 0.0))}

    def plan_of(self, root_id: int) -> tuple[Task, list[dict]]:
        """The request's plan as editable steps (in dependency order), each with `locked` and why."""
        root = self.db.get(Task, root_id)
        if root is None or root.kind != "root":
            raise OrchestratorError("request not found")
        children = self._children(root_id)
        base = [c for c in children if "#" not in c.step_key]
        reworked = {c.step_key.split("#")[0] for c in children if "#" in c.step_key}
        started = set(self.db.scalars(select(AuditLog.target).where(
            AuditLog.action == "task.started", AuditLog.target.in_([f"task:{c.id}" for c in base] or ["-"]))))
        steps = []
        for c in base:
            why = self._lock_reason(c, reworked, f"task:{c.id}" in started)
            steps.append({"key": c.step_key, "agent": c.assignee_key, "title": c.title, "description": c.description,
                          "depends_on": list(c.depends_on or []), "kind": c.kind, "reviews": c.reviews_key,
                          "action": c.action, "status": c.status, "task_id": c.id,
                          "locked": why is not None, "locked_reason": why})
        return root, dependency_order(steps) if steps else steps

    @staticmethod
    def _lock_reason(task: Task, reworked: set[str], ever_started: bool = False) -> str | None:
        if task.status != "todo":
            return {"in_progress": "running", "done": "finished", "awaiting_approval": "waiting for approval",
                    "failed": "failed"}.get(task.status, task.status)
        if task.attempts or ever_started:
            return "already tried"
        if task.step_key in reworked:
            return "has a rework round"
        return None

    def edit_plan(self, root_id: int, steps: list[dict], actor: str = "founder", note: str = "") -> dict:
        """Founder changes the steps that have not started: title, instructions, agent, dependencies;
        adds or removes steps. Steps that started, finished, wait for approval or were reworked are
        locked. Approval gates (`action`) are never set or removed here: only the Director sets them,
        and an existing step keeps its own."""
        root, current = self.plan_of(root_id)
        if root.status not in PLAN_EDITABLE:
            raise ConflictError(f"request is '{root.status}': the plan can only be edited while it waits for "
                                "review, runs or is blocked")
        if not current:
            raise ConflictError("the Director has not planned this request yet")
        old = {s["key"]: s for s in current}
        new = [{"key": s["key"], "agent": s["agent"], "title": s["title"].strip(),
                "description": s.get("description", "") or "", "depends_on": list(s.get("depends_on") or []),
                "kind": s.get("kind", "work"), "reviews": s.get("reviews") or None} for s in steps]
        new_keys = {s["key"] for s in new}
        for key, s in old.items():
            if s["locked"]:
                if key not in new_keys:
                    raise ConflictError(f"step '{key}' is {s['locked_reason']} and cannot be removed")
                mine = next(n for n in new if n["key"] == key)
                if any(mine[f] != (s[f] or None if f == "reviews" else s[f]) for f in PLAN_FIELDS):
                    raise ConflictError(f"step '{key}' is {s['locked_reason']} and cannot be changed")
        for n in new:
            n["action"] = old[n["key"]]["action"] if n["key"] in old else None  # gates come only from the Director
            if n["kind"] != "review":
                n["reviews"] = None
        try:
            ordered = dependency_order(new)
            agents = {a.key for a in self.db.scalars(select(Agent).where(Agent.status == "active"))}
            validate_plan(ordered, agents)
        except ValueError as e:
            raise OrchestratorError(f"invalid plan: {e}") from e

        removed = [k for k in old if k not in new_keys]
        added = [n["key"] for n in ordered if n["key"] not in old]
        changed = [n["key"] for n in ordered if n["key"] in old and not old[n["key"]]["locked"]
                   and any(n[f] != (old[n["key"]][f] or None if f == "reviews" else old[n["key"]][f])
                           for f in PLAN_FIELDS)]
        if not (removed or added or changed):
            return {"added": [], "removed": [], "changed": []}
        agent_ids = {a.key: a.id for a in self.db.scalars(select(Agent))}
        # Only rows that are still untouched are changed: if the worker started a step meanwhile,
        # nothing is written and the founder is told to look again.
        for key in removed:
            tid = old[key]["task_id"]
            self.db.execute(delete(Message).where(Message.task_id == tid))
            if self.db.execute(delete(Task).where(Task.id == tid, Task.status == "todo", Task.attempts == 0)).rowcount != 1:
                self.db.rollback()
                raise ConflictError(f"step '{key}' started meanwhile; reload and try again")
        for key in changed:
            n = next(x for x in ordered if x["key"] == key)
            res = self.db.execute(update(Task).where(Task.id == old[key]["task_id"], Task.status == "todo",
                                                     Task.attempts == 0).values(
                title=n["title"][:300], description=n["description"], assignee_agent_id=agent_ids[n["agent"]],
                depends_on=n["depends_on"], kind=n["kind"], reviews_key=n["reviews"]))
            if res.rowcount != 1:
                self.db.rollback()
                raise ConflictError(f"step '{key}' started meanwhile; reload and try again")
        for n in ordered:
            if n["key"] in added:
                self.db.add(Task(project_id=root.project_id, parent_id=root.id, root_id=root.id, step_key=n["key"],
                                 title=n["title"][:300], description=n["description"],
                                 assignee_agent_id=agent_ids[n["agent"]], depends_on=n["depends_on"],
                                 kind=n["kind"], reviews_key=n["reviews"], action=None, priority=root.priority))
        # Same transaction as the step changes: a Start bound to the old revision can no longer pass.
        new_revision = (root.plan_revision or 1) + 1
        self.db.execute(update(Task).where(Task.id == root.id).values(plan_revision=Task.plan_revision + 1))
        diff = {"added": added, "removed": removed, "changed": changed}
        summary = "; ".join(f"{k}: {', '.join(v)}" for k, v in diff.items() if v)
        was = root.status
        if was in ("in_progress", "blocked"):
            # The approval the request ran under was for the old plan: nothing more runs until the founder
            # starts the new revision (steps that already ran are locked and keep their results).
            self.db.execute(update(Task).where(Task.id == root.id).values(status="plan_review"))
            record(self.db, actor, "plan.reapproval_required", f"task:{root.id}",
                   {"was": was, "plan_revision": new_revision})
        self._msg(root, actor, "instruction", f"Plan edited by the founder ({summary}). {note}".strip(),
                  to_agent="director", payload={"plan_edit": diff})
        record(self.db, actor, "plan.edited", f"task:{root.id}", {**diff, "note": note[:500],
                                                                  "plan_revision": new_revision})
        self.db.commit()
        self.db.expire_all()
        return diff

    def start(self, root_id: int, plan_revision: int, actor: str = "founder", note: str = "") -> Task:
        """Founder reviewed the plan: the request starts running.

        With `plan_revision`, Start approves exactly that revision: if the plan changed since the founder
        looked, nothing starts (ConflictError, audited as plan.start_rejected). The decision is kept as an
        approved `plan.start` Approval holding the revision and digest; its unique dedupe key means two
        racing Starts record one decision and launch once. Every refusal is audited as plan.start_rejected."""
        root = self.db.get(Task, root_id)
        if root is None or root.kind != "root":
            raise OrchestratorError("request not found")
        if not isinstance(plan_revision, int) or isinstance(plan_revision, bool) or plan_revision < 1:
            raise OrchestratorError("plan_revision is required")
        current = root.plan_revision or 1
        if root.status != "plan_review":
            self._reject_start(root, actor, plan_revision, current, "not_waiting",
                               f"request is '{root.status}', only a plan waiting for review can be started")
        if plan_revision != current:
            self._reject_start(root, actor, plan_revision, current, "stale")
        _, steps = self.plan_of(root_id)
        scope = self.plan_scope(root)
        digest = self.plan_digest(steps, scope)
        # Conditional: only one caller moves the request out of plan_review, and only on this revision.
        res = self.db.execute(update(Task).where(Task.id == root.id, Task.status == "plan_review",
                                                 Task.plan_revision == current).values(status="in_progress"))
        if res.rowcount != 1:
            self.db.rollback()
            self.db.expire_all()
            root = self.db.get(Task, root_id)
            if root.status != "plan_review":
                self._reject_start(root, actor, plan_revision, root.plan_revision or 1, "not_waiting",
                                   f"request is '{root.status}', only a plan waiting for review can be started")
            self._reject_start(root, actor, plan_revision, root.plan_revision or 1, "stale")
        now = utcnow()
        approval = Approval(task_id=root.id, requested_by="director", action_type="plan.start", risk="low",
                            details={"plan_revision": current, "plan_digest": digest, "steps": len(steps),
                                     "scope": scope},
                            status="approved", decided_by=actor, decided_at=now, note=note[:2000],
                            expires_at=now, dedupe_key=f"plan.start:{root.id}:{current}")
        self.db.add(approval)
        try:
            self.db.flush()  # the unique dedupe key decides here if another Start won the race
        except IntegrityError:
            self.db.rollback()
            self._reject_start(self.db.get(Task, root_id), actor, plan_revision, current, "already_started",
                               "this plan revision was already started")
        self._msg(root, actor, "instruction", f"Plan approved by the founder (revision {current}). {note}".strip(),
                  to_agent="director")
        details = {"note": note[:500], "plan_revision": current, "plan_digest": digest}
        details["approval_id"] = approval.id
        in_tx = getattr(self._launch, "enqueue_in", None)  # queue mode: the job is saved with the decision
        if in_tx is not None:
            in_tx(self.db, root.id, current, approval.id)
            details["job_key"] = f"request.run:{root.id}:start:{current}"
        record(self.db, actor, "plan.started", f"task:{root.id}", details)
        try:
            self.db.commit()
        except IntegrityError:  # another Start recorded this revision first
            self.db.rollback()
            self._reject_start(self.db.get(Task, root_id), actor, plan_revision, current, "already_started",
                               "this plan revision was already started")
        self.db.expire_all()
        root = self.db.get(Task, root_id)
        if in_tx is None:  # thread / inline mode: run after the commit, as before
            self._launch(root.id)
        return root

    def _reject_start(self, root: Task, actor: str, asked: int, current: int, reason: str,
                      message: str = "the plan changed since you looked; review it again") -> None:
        record(self.db, actor, "plan.start_rejected", f"task:{root.id}",
               {"asked_revision": asked, "plan_revision": current, "reason": reason})
        self.db.commit()
        raise ConflictError(message)

    def require_reauthorization(self, root: Task, reason: str, actor: str = "system") -> None:
        """A request that may not run (its approval was revoked or never given) is not left in progress
        with nothing running: it goes back to plan review under a new revision, which the founder sees
        and can Start again. Finished steps keep their results; nothing is retried on its own."""
        if root.status not in ("todo", "in_progress", "blocked"):
            return
        was, rev = root.status, (root.plan_revision or 1) + 1
        self.db.execute(update(Task).where(Task.id == root.id).values(status="plan_review", plan_revision=rev))
        self.db.refresh(root)
        record(self.db, actor, "plan.reauthorization_required", f"task:{root.id}",
               {"was": was, "plan_revision": rev, "reason": reason[:300]})
        self._msg(root, actor, "error", f"Stopped before running: {reason}. Review the plan and press Start "
                  "to run it again.", to_agent="founder")

    def continue_all(self) -> list[int]:
        """Run every request that is waiting to run (used after unpausing)."""
        roots = list(self.db.scalars(select(Task.id).where(
            Task.kind == "root", Task.status.in_(("todo", "in_progress")))))
        for rid in roots:
            self._launch(rid)
        return roots

    def _step(self, root_id: int) -> bool:
        if control.is_paused(self.db):
            return False  # global pause: nothing new starts, no model call is sent
        root = self.db.get(Task, root_id)
        if root is None or root.status in ROOT_STOPPED:
            return False
        why = run_blocker(self.db, root, self._wants_plan_review(root))
        if why:
            # Every way a request can run (worker job, resume, unpause, relaunch, approval) ends here:
            # nothing runs without the founder's go for the current plan revision.
            record(self.db, "system", "run.unauthorized", f"task:{root.id}",
                   {"plan_revision": root.plan_revision or 1, "reason": why})
            self.require_reauthorization(root, why)
            return False
        paused_agents = control.agent_pauses(self.db)
        if root.status == "todo":
            if "director" in paused_agents:
                return False  # the Director is paused: the request waits to be planned
            self._plan(root)
            return True
        children = self._children(root_id)
        by_key = {c.step_key: c for c in children}
        for t in children:
            if t.status == "todo" and all(k in by_key and by_key[k].status == "done" for k in t.depends_on):
                if t.assignee is not None and t.assignee.key in paused_agents:
                    continue  # this agent is paused: its step waits, other agents' steps may still run
                self._execute(t, root, by_key)
                return True
        if children and all(c.status == "done" for c in children):
            self._consolidate(root, children)
            return True
        return False  # waiting for approvals (or nothing runnable)

    def _plan(self, root: Task) -> None:
        from . import n8n_actions
        flows = n8n_actions.for_agent(self.db)
        agents = [{"key": a.key, "name": a.name, "role": a.role, "model_provider": a.model_provider,
                   "model_id": a.model_id,
                   **({"workflows": {k: v["name"] for k, v in flows.items()}} if a.model_provider == "n8n" else {}),
                   # tool permissions its own runs carry (the Director must route that work to this agent)
                   **({"tools": sorted(policy.TOOL_PERMISSIONS & set(policy.allowed_actions(a)))}
                      if a.model_provider == "claude-code" else {})}
                  for a in self.db.scalars(select(Agent).where(Agent.status == "active"))]
        director = next((a for a in agents if a["key"] == "director"), None)
        if director is not None:  # privacy and cost only: planning is never routed for being "simple"
            routed, _ = routing.choose(self.db, director, call="plan", kind="plan", texts=(root.description,),
                                       live=_live_providers())
            agents = [routed if a is director else a for a in agents]
        self.meter.bind(root.id, root.id)
        try:
            steps = self.adapter.plan(root.description, agents)
            validate_plan(steps, {a["key"] for a in agents})
        except Exception as e:  # noqa: BLE001 - any planning failure escalates to the founder
            self._block_root(root, f"planning failed: {e}")
            return
        for s in steps:
            agent = self._agent(s["agent"])
            self.db.add(Task(
                project_id=root.project_id, parent_id=root.id, root_id=root.id, step_key=s["key"],
                title=s["title"][:300], description=s.get("description", ""), assignee_agent_id=agent.id,
                depends_on=list(s.get("depends_on", [])), kind=s.get("kind", "work"),
                reviews_key=s.get("reviews"), action=s.get("action"), priority=root.priority,
            ))
        root.status = "in_progress"
        lines = []
        for i, s in enumerate(steps, 1):
            after = f" (after: {', '.join(s['depends_on'])})" if s.get("depends_on") else ""
            lines.append(f"{i}. [{s['agent']}] {s['title']}{after}")
        self._msg(root, "director", "report", "Plan:\n" + "\n".join(lines), to_agent="founder",
                  payload={"plan": steps})
        record(self.db, "agent:director", "task.planned", f"task:{root.id}", {"steps": len(steps)})
        if self._wants_plan_review(root):
            root.status = "plan_review"  # nothing runs until the founder presses Start
            record(self.db, "agent:director", "plan.ready_for_review", f"task:{root.id}", {"steps": len(steps)})

    def _wants_plan_review(self, root: Task) -> bool:
        first = self.db.scalar(select(Message).where(Message.task_id == root.id, Message.type == "instruction")
                               .order_by(Message.id).limit(1))
        return bool(first and (first.payload or {}).get("review_plan"))

    def _execute(self, task: Task, root: Task, by_key: dict[str, Task]) -> None:
        agent = task.assignee
        runner = policy.check_runner(agent)
        if runner.outcome == "deny":
            self._deny(task, agent, root, RUNNER_ACTION, runner.reason)
            return
        if task.action and not self._action_cleared(task, agent, root):
            return
        task.status = "in_progress"
        record(self.db, f"agent:{agent.key}", "task.started", f"task:{task.id}",
               {"root": root.id, "step": task.step_key, "agent": agent.key, "round": task.round})
        self.db.commit()  # visible now: the dashboard shows this agent working while the model call runs
        info = {"id": task.id, "title": task.title, "description": task.description, "round": task.round,
                "attempts": task.attempts, "request": root.description, "action": task.action,
                "project": root.project.key, "project_kind": root.project.kind,
                "repo": root.project.repo, "default_branch": root.project.default_branch,
                "root_id": root.id, "step_key": task.step_key}
        agent_info = {"key": agent.key, "name": agent.name, "role": agent.role,
                      "model_provider": agent.model_provider, "model_id": agent.model_id,
                      "permissions": policy.allowed_actions(agent)}
        if agent.model_provider == "n8n":  # Milestone 7.4: the runner may call only these webhooks
            from . import n8n_actions
            agent_info["workflows"] = n8n_actions.for_agent(self.db)
        self.meter.bind(task.id, root.id)
        try:
            # the material actually sent (earlier results, memory, the reviewed work) counts for privacy
            material = self._work_of(by_key[task.reviews_key]) if task.kind == "review" else self._context(task, by_key)
            agent_info, _ = routing.choose(self.db, agent_info, call=task.kind, kind=task.kind,
                                           texts=(task.title, task.description, root.description),
                                           private_texts=(json.dumps(material, default=str),),
                                           live=_live_providers())
            if task.kind == "review":
                result = self.adapter.review(agent_info, info, material)
                verdict = str(result.get("verdict", "")).upper()
                if verdict not in ("PASS", "FAIL"):
                    raise ValueError(f"invalid review verdict {result.get('verdict')!r}")
            else:
                result = self.adapter.execute(agent_info, info, material)
        except NonRetryableError as e:  # budget, refusal, missing key: retrying would not help
            task.status = "todo"  # left runnable: POST /tasks/{root}/resume continues after the fix
            self._msg(task, "system", "error", f"{type(e).__name__}: {str(e)[:500]}", to_agent="founder")
            record(self.db, "system", "task.stopped", f"task:{task.id}", {"error": type(e).__name__,
                                                                           "detail": str(e)[:300]})
            self._block_root(root, f"'{task.title}' stopped: {e}")
            return
        except Exception as e:  # noqa: BLE001 - adapter errors are recorded and retried
            self._handle_error(task, root, e)
            return
        if task.kind == "review":
            self._apply_review(task, root, agent, result, by_key)
        else:
            self._apply_work(task, agent, result, by_key)

    def _action_cleared(self, task: Task, agent: Agent, root: Task) -> bool:
        atype = task.action.get("type", "")
        d = policy.evaluate(agent, atype)
        if d.outcome == "deny":
            self._deny(task, agent, root, atype, d.reason)
            return False
        from . import n8n_actions
        refused = n8n_actions.check_step(self.db, task.action)  # Milestone 7.4: allow-listed workflows only
        if refused:
            self._deny(task, agent, root, atype, refused)
            return False
        if d.outcome == "allow":
            return True
        approvals = list(self.db.scalars(select(Approval).where(  # memory-note approvals never clear an action
            Approval.task_id == task.id, Approval.action_type.not_in((MEMORY_ACTION, ESCALATION_ACTION)))))
        target = n8n_actions.target(self.db, task.action)
        if target is not None:  # Milestone 7.4: an approval holds only for the webhook it was asked for
            stale = [a for a in approvals if (a.details or {}).get("n8n_target") != target]
            for a in stale:
                if a.status == "pending":
                    a.status, a.decided_by, a.decided_at = "expired", "system", utcnow()
                    a.note = "the n8n allow-list entry changed; a new approval was asked"
                    record(self.db, "system", "approval.expired", f"approval:{a.id}",
                           {"task": task.id, "reason": "n8n allow-list changed"})
            approvals = [a for a in approvals if a not in stale]
        if any(a.status == "approved" for a in approvals):
            return True
        if any(a.status == "pending" for a in approvals):
            task.status = "awaiting_approval"
            return False
        approval = Approval(
            task_id=task.id, requested_by=agent.key, action_type=atype, risk=d.risk,
            details={"task": task.title, "request": root.title, "action": task.action,
                     "reversible": d.risk != policy.IRREVERSIBLE, "reason": d.reason}
            | ({"n8n_target": target} if target is not None else {}),
            expires_at=utcnow() + timedelta(hours=settings.approval_ttl_hours),
        )
        self.db.add(approval)
        self.db.flush()
        task.status = "awaiting_approval"
        self._msg(task, agent.key, "question", f"Approval needed: '{atype}' ({d.risk}) for '{task.title}'.",
                  to_agent="founder", payload={"approval_id": approval.id})
        record(self.db, f"agent:{agent.key}", "approval.requested", f"approval:{approval.id}",
               {"task": task.id, "action": atype, "risk": d.risk})
        return False

    def _deny(self, task: Task, agent: Agent, root: Task, atype: str, reason: str) -> None:
        task.status = "failed"
        task.result_summary = f"Denied: {reason}"
        self._msg(task, "system", "error", f"Action '{atype}' denied: {reason}", to_agent=agent.key)
        record(self.db, "system", "policy.denied", f"task:{task.id}",
               {"action": atype, "agent": agent.key, "reason": reason})
        self._block_root(root, f"'{task.title}' was refused by policy: {reason}")

    def _context(self, task: Task, by_key: dict[str, Task]) -> list[dict]:
        """Full results of the steps this task depends on. A review step brings along the work it
        reviewed, so the next agent sees the deliverable, not only 'PASS'."""
        ctx: list[dict] = []
        seen: set[str] = set()
        budget = CONTEXT_RESULT_CHARS

        def add(dep: Task) -> None:
            nonlocal budget
            if dep.step_key in seen:
                return
            seen.add(dep.step_key)
            if dep.kind == "review" and dep.reviews_key in by_key:
                add(by_key[dep.reviews_key])  # the reviewed work first, then the verdict
            item = {"memory": "short-term", "step": dep.step_key, "agent": dep.assignee_key, "title": dep.title,
                    "summary": dep.result_summary}
            if dep.kind != "review":
                result = self._latest_report(dep)
                if result and result != dep.result_summary and budget > 0:
                    item["result"] = result[:min(budget, CONTEXT_ITEM_CHARS)]
                    budget -= len(item["result"])
            ctx.append(item)

        for k in task.depends_on:
            if k in by_key:
                add(by_key[k])
        root = self.db.get(Task, task.root_id)
        query = f"{task.title}\n{task.description}\n{root.description if root else ''}"
        ctx += knowledge.select_context(self.db, task.project_id, query, exclude_root=task.root_id,
                                        department=task.assignee.department if task.assignee else None)
        if task.project is not None and task.project.key == "tressair":  # Milestone 7.2: the store as it is now
            from . import shopify
            item = shopify.context_item(self.db)
            if item:
                ctx.append(item)
        return ctx

    def _latest_report(self, task: Task) -> str:
        return self.db.scalar(select(Message.body).where(
            Message.task_id == task.id, Message.type == "report").order_by(Message.id.desc()).limit(1)) or ""

    def _work_of(self, target: Task) -> dict:
        arts = self.db.scalars(select(Artifact.uri).where(Artifact.task_id == target.id))
        report = self._latest_report(target)
        work = {"title": target.title, "summary": target.result_summary, "result": (report or "")[:20000],
                "artifacts": list(arts)}
        # Citations: the work and the steps it built on (e.g. Research) may cite knowledge as
        # [source: <anchor>]. QA gets each cited excerpt with its label to check it supports the claim.
        by_key = {t.step_key: t for t in self.db.scalars(select(Task).where(Task.root_id == target.root_id))}
        upstream = [self._latest_report(by_key[k]) for k in target.depends_on if k in by_key]
        cited = brain.resolve_citations(self.db, report, *upstream)
        if cited:
            work["cited_sources"] = cited
        return work

    def _apply_work(self, task: Task, agent: Agent, result: dict, by_key: dict[str, Task]) -> None:
        summary = str(result.get("summary", "")).strip() or "(no summary)"
        task.result_summary = summary[:2000]
        self._msg(task, agent.key, "report", str(result.get("body") or summary), to_agent="director",
                  payload={k: v for k, v in result.items() if k != "body"})
        for art in result.get("artifacts", []) or []:
            self.db.add(Artifact(task_id=task.id, kind=art.get("kind", "file"), uri=str(art["uri"])))
        self._propose_notes(task, agent, result.get("proposed_notes") or [])
        if task.action:
            record(self.db, f"agent:{agent.key}", "action.executed", f"task:{task.id}",
                   {"action": task.action, "simulated": bool(result.get("simulated"))})
        task.status = "done"
        record(self.db, f"agent:{agent.key}", "task.completed", f"task:{task.id}", {"step": task.step_key})
        for dep in by_key.values():
            if task.step_key in dep.depends_on and dep.status == "todo":
                self._msg(dep, agent.key, "handoff", f"Input ready from '{task.title}': {summary[:300]}",
                          to_agent=dep.assignee_key, payload={"from_task": task.id})

    def _propose_notes(self, task: Task, agent: Agent, proposals: list) -> None:
        """Agents may propose notes for long-term memory. Each one lands in Proposals/ as an assumption
        with a low-risk approval for the founder; the request carries on without waiting."""
        root = self.db.get(Task, task.root_id)
        for p in [p for p in proposals if isinstance(p, dict)][:MAX_PROPOSALS]:
            try:
                doc = brain.propose_note(self.db, agent.key, p.get("title", ""), p.get("body", ""),
                                         kind=str(p.get("kind") or "note"), project=root.project.key,
                                         request_id=root.id, department=agent.department)
            except brain.BrainError as e:
                record(self.db, f"agent:{agent.key}", "brain.proposal_refused", f"task:{task.id}",
                       {"reason": str(e)[:200]})
                continue
            approval = Approval(
                task_id=task.id, requested_by=agent.key, action_type=MEMORY_ACTION, risk="low",
                details={"doc_id": doc.id, "path": doc.source_path, "title": doc.title, "request": root.title,
                         "excerpt": doc.body[:600], "reversible": True,
                         "reason": "Agent proposes a note for long-term memory; approve to mark it verified."},
                expires_at=utcnow() + timedelta(hours=settings.approval_ttl_hours))
            self.db.add(approval)
            self.db.flush()
            record(self.db, f"agent:{agent.key}", "approval.requested", f"approval:{approval.id}",
                   {"task": task.id, "action": MEMORY_ACTION, "risk": "low", "doc": doc.id})

    def _apply_review(self, task: Task, root: Task, agent: Agent, result: dict, by_key: dict[str, Task]) -> None:
        verdict = str(result["verdict"]).upper()
        issues = [str(i) for i in result.get("issues", []) or []]
        target = by_key[task.reviews_key]
        body = f"{verdict}: {target.title}" + ("".join(f"\n- {i}" for i in issues))
        self._msg(task, agent.key, "review", body, to_agent=target.assignee_key,
                  payload={"verdict": verdict, "issues": issues, "reviewed_task": target.id})
        task.result_summary = (verdict + (": " + "; ".join(issues) if issues else ""))[:2000]
        task.status = "done"
        record(self.db, f"agent:{agent.key}", "review.recorded", f"task:{target.id}",
               {"verdict": verdict, "round": task.round})
        if verdict == "PASS":
            return
        if task.round > settings.max_rework_rounds:
            task.status = "failed"
            self._block_root(root, f"QA still failing after {task.round} round(s) on '{target.title}'.")
            return
        r = task.round + 1
        work_key = f"{target.step_key.split('#')[0]}#{r}"
        review_key = f"{task.step_key.split('#')[0]}#{r}"
        base_title = target.title.split(": ", 1)[1] if target.title.startswith("Rework") else target.title
        rework = Task(
            project_id=root.project_id, parent_id=root.id, root_id=root.id, step_key=work_key,
            title=f"Rework (round {r}): {base_title}"[:300],
            description=target.description + "\n\nQA issues to fix:" + "".join(f"\n- {i}" for i in issues),
            assignee_agent_id=target.assignee_agent_id, depends_on=[task.step_key], kind="work",
            round=r, action=target.action, priority=root.priority,
        )
        re_review = Task(
            project_id=root.project_id, parent_id=root.id, root_id=root.id, step_key=review_key,
            title=f"Re-review (round {r}): {base_title}"[:300], description=task.description,
            assignee_agent_id=task.assignee_agent_id, depends_on=[work_key], kind="review",
            reviews_key=work_key, round=r, priority=root.priority,
        )
        # Steps that waited for the failed review now wait for the new one.
        for t in by_key.values():
            if task.step_key in t.depends_on:
                t.depends_on = [review_key if k == task.step_key else k for k in t.depends_on]
        self.db.add_all([rework, re_review])
        record(self.db, "agent:director", "task.rework", f"task:{target.id}", {"round": r, "issues": issues})
        self._carry_reviews_to(target, task, work_key, r, root, by_key)

    def _carry_reviews_to(self, target: Task, failed: Task, work_key: str, r: int, root: Task,
                          by_key: dict[str, Task]) -> None:
        """Bridge E: a verdict counts only for the version of the work it reviewed. When one reviewer
        fails a step that other reviewers also check, the rework is new work: a reviewer that already
        passed the old version reviews the rework again (its old verdict stays in the log, marked
        superseded), and a reviewer that has not run yet reviews the rework instead of the old version.
        No final report until every reviewer passes the current version."""
        for other in list(by_key.values()):
            if other.kind != "review" or other.id == failed.id or other.reviews_key != target.step_key:
                continue
            if other.status == "todo" and not other.attempts:
                other.reviews_key = work_key
                other.depends_on = [work_key if k == target.step_key else k for k in (other.depends_on or [])]
                if work_key not in other.depends_on:
                    other.depends_on = [*other.depends_on, work_key]
                record(self.db, "agent:director", "review.retargeted", f"task:{other.id}",
                       {"from": target.step_key, "to": work_key})
                continue
            if other.status != "done":
                continue
            new_key = f"{other.step_key.split('#')[0]}#{r}"
            if new_key in by_key:
                continue
            again = Task(
                project_id=root.project_id, parent_id=root.id, root_id=root.id, step_key=new_key,
                title=f"Re-review (round {r}): {other.title.split(': ', 1)[-1]}"[:300],
                description=other.description, assignee_agent_id=other.assignee_agent_id,
                depends_on=[work_key], kind="review", reviews_key=work_key, round=r, priority=root.priority)
            for t in by_key.values():
                if other.step_key in (t.depends_on or []):
                    t.depends_on = [new_key if k == other.step_key else k for k in t.depends_on]
            self.db.add(again)
            by_key[new_key] = again
            record(self.db, "agent:director", "review.superseded", f"task:{other.id}",
                   {"verdict": other.result_summary[:20], "reviewed": target.step_key, "again_as": new_key})

    def _handle_error(self, task: Task, root: Task, error: Exception) -> None:
        task.attempts += 1
        self._msg(task, "system", "error", f"{type(error).__name__}: {str(error)[:500]}", to_agent="director")
        record(self.db, "system", "task.error", f"task:{task.id}",
               {"attempt": task.attempts, "error": str(error)[:300]})
        if task.attempts > settings.max_task_retries:
            task.status = "failed"
            task.result_summary = f"Failed after {task.attempts} attempts: {str(error)[:300]}"
            self._block_root(root, f"'{task.title}' failed after {task.attempts} attempts.")
        else:
            task.status = "todo"

    def _consolidate(self, root: Task, children: list[Task]) -> None:
        lines = [f"- [{c.assignee_key}] {c.title}: {c.result_summary[:300]}" for c in children]
        summary = f"All {len(children)} steps finished for: {root.title}"
        root.result_summary = summary
        root.status = "review"
        self._msg(root, "director", "report", "Final report\n" + summary + "\n" + "\n".join(lines),
                  to_agent="founder", payload={"steps": len(children)})
        record(self.db, "agent:director", "task.consolidated", f"task:{root.id}", {"steps": len(children)})
        self._lessons(root, children)

import asyncio
import hashlib
import hmac
import json
import time

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import (analytics, brain, budget, connections, control, conversation, escalations, knowledge, ops,
               n8n, n8n_actions, policy, pricing, runner, schemas, shopify, store_changes, tressair_research, tressair_status, workflow)
from . import events as eventbus
from . import founder_queue
from .audit import looks_secret, record
from .config import settings
from .db import get_db
from .models import Agent, Approval, AuditLog, Integration, KnowledgeDoc, Message, ModelUsage, Project, Task
from .orchestrator import ConflictError, Orchestrator, OrchestratorError

app = FastAPI(title="AI Company OS — Core API", version="0.1.0")
_bearer = HTTPBearer(auto_error=False)
SESSION_COOKIE = "aico_session"
VIA_DASHBOARD = "x-aico-via-dashboard"  # set by apps/web/proxy.ts on every /api request it passes on


# ---------- sign-in ----------
def _two_step_key() -> str:
    key = settings.session_signing_key.get_secret_value()
    return key if len(key) >= 32 and key not in (settings.founder_token, settings.founder_totp_secret.get_secret_value()) else ""


def _sign(expiry: int) -> str:
    token = settings.founder_token.encode()
    totp_secret = settings.founder_totp_secret.get_secret_value()
    if totp_secret:
        key = hmac.digest(_two_step_key().encode(), f"aico-session-v2:{totp_secret}".encode(), "sha256")
        message = f"aico-session-v2:{expiry}:".encode() + token
        return hmac.new(key, message, hashlib.sha256).hexdigest()
    return hmac.new(token, f"aico-session-v1:{expiry}".encode(), hashlib.sha256).hexdigest()


def _session_valid(value: str | None) -> bool:
    two_step = bool(settings.founder_totp_secret.get_secret_value())
    if (settings.remote_access and not two_step) or (two_step and not _two_step_key()):
        return False
    if not value or "." not in value:
        return False
    exp, sig = value.split(".", 1)
    return exp.isdigit() and int(exp) > time.time() and hmac.compare_digest(sig, _sign(int(exp)))


def require_founder(cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
                    session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
                    via_dashboard: str | None = Header(default=None, alias=VIA_DASHBOARD)) -> str:
    if not settings.founder_token:
        raise HTTPException(503, "FOUNDER_TOKEN is not configured")
    # The raw token works only for direct calls on this PC (scripts, tests). Through the dashboard (which
    # may be reachable from other devices, phase 6.6) only the session cookie counts, so the two-step
    # sign-in cannot be skipped by sending the token as a header. The dashboard's proxy also strips it.
    if cred is not None and not via_dashboard and hmac.compare_digest(cred.credentials.encode(),
                                                                       settings.founder_token.encode()):
        return "founder"
    if _session_valid(session):
        return "founder"
    raise HTTPException(401, "invalid or missing token", headers={"WWW-Authenticate": "Bearer"})


def _launcher():
    """Where a request goes when it should run: the durable queue (run_mode=queue), the in-process
    background thread (default), or inline (tests, background_runs off)."""
    if not settings.background_runs:
        return None
    if settings.run_mode == "queue":
        from .job_queue import SqlJobQueue
        from .worker_runtime.launcher import make_launcher
        return make_launcher(SqlJobQueue(runner.session_factory))
    return runner.launch


def _orchestrator(db: Session) -> Orchestrator:
    return Orchestrator(db, launcher=_launcher())


@app.post("/auth/login")
def login(body: schemas.LoginIn, response: Response, db: Session = Depends(get_db)):
    if not settings.founder_token:
        raise HTTPException(503, "FOUNDER_TOKEN is not configured")
    totp_secret = settings.founder_totp_secret.get_secret_value()
    if settings.remote_access and not totp_secret:
        raise HTTPException(503, "remote access is on but two-step sign-in is not set up (FOUNDER_TOTP_SECRET)")
    if totp_secret and not _two_step_key():
        raise HTTPException(503, "two-step sign-in requires an independent SESSION_SIGNING_KEY")
    if not hmac.compare_digest(body.token.encode(), settings.founder_token.encode()):
        record(db, "anonymous", "auth.login_failed", "dashboard", {})
        db.commit()
        time.sleep(0.5)  # slows down guessing
        raise HTTPException(401, "wrong token")
    if totp_secret:
        from . import totp
        from .totp_store import consume_counter

        counter = totp.verify(totp_secret, body.code or "")
        if counter is None or not consume_counter(db, counter):
            record(db, "anonymous", "auth.login_failed", "dashboard", {"reason": "two-step code"})
            db.commit()
            time.sleep(0.5)
            raise HTTPException(401, "two-step code missing, wrong or already used")
    expiry = int(time.time()) + settings.session_days * 86400
    response.set_cookie(SESSION_COOKIE, f"{expiry}.{_sign(expiry)}", max_age=settings.session_days * 86400,
                        httponly=True, samesite="strict", secure=settings.cookie_secure, path="/")
    record(db, "founder", "auth.login", "dashboard", {"two_step": bool(totp_secret)})
    db.commit()
    return {"signed_in": True, "expires_at": expiry}


@app.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict", secure=settings.cookie_secure)
    return {"signed_in": False}


@app.get("/auth/me")
def me(actor: str = Depends(require_founder)):
    return {"signed_in": True, "actor": actor}


@app.get("/auth/options")
def auth_options():
    """Public: tells the sign-in page whether to ask for a two-step code. Reveals nothing secret."""
    return {"two_step": bool(settings.founder_totp_secret.get_secret_value())}


# ---------- live events ----------
def _event_rows(db: Session, after: int, limit: int = 200) -> list[dict]:
    rows = db.scalars(select(AuditLog).where(AuditLog.id > after).order_by(AuditLog.id).limit(limit))
    return [schemas.AuditOut.model_validate(r).model_dump(mode="json") for r in rows]


def _sse(row: dict) -> str:
    return f"id: {row['id']}\nevent: audit\ndata: {json.dumps(row)}\n\n"


def _poll_events(after: int) -> list[dict]:
    with runner.session_factory() as s:
        return _event_rows(s, after)


@app.get("/events")
async def events(request: Request, after: int | None = Query(None, ge=0), once: bool = False,
                 last_event_id: str | None = Header(None), db: Session = Depends(get_db),
                 _: str = Depends(require_founder)):
    """Server-sent events: every audit-log entry (agent handoffs, QA verdicts, approvals, spend...)
    the moment it is written. Real events only: the stream is the audit log itself."""
    if after is None and last_event_id and last_event_id.isdigit():
        after = int(last_event_id)  # the browser reconnected: continue where it stopped
    if after is None:
        after = db.scalar(select(func.coalesce(func.max(AuditLog.id), 0))) or 0
    if once:  # one batch, then close (tests, simple polling clients)
        return StreamingResponse(iter([_sse(r) for r in _event_rows(db, after)]), media_type="text/event-stream")

    async def stream():
        last, quiet = after, 0.0
        yield "retry: 3000\n\n"
        while not await request.is_disconnected():
            rows = await asyncio.to_thread(_poll_events, last)
            for r in rows:
                last = r["id"]
                yield _sse(r)
            quiet = 0.0 if rows else quiet + settings.events_poll_s
            if quiet >= 15:
                yield ": keep-alive\n\n"
                quiet = 0.0
            await asyncio.sleep(settings.events_poll_s)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/analytics")
def get_analytics(days: int = Query(7, ge=1, le=90), db: Session = Depends(get_db),
                  _: str = Depends(require_founder)):
    return analytics.summary(db, days)


@app.get("/analytics/memory")
def get_memory_activity(days: int = Query(7, ge=1, le=90), limit: int = Query(30, ge=1, le=200),
                        db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Phase 5.8: memory activity (notes written, proposals approved or rejected, syncs, failures)."""
    return analytics.memory_activity(db, days, limit)


def _project(db: Session, key: str) -> Project:
    p = db.scalar(select(Project).where(Project.key == key))
    if p is None:
        raise HTTPException(404, f"project '{key}' not found")
    return p


def _task_detail(db: Session, task: Task) -> schemas.TaskDetail:
    messages = db.scalars(select(Message).where(Message.task_id == task.id).order_by(Message.id))
    subtasks = db.scalars(select(Task).where(Task.parent_id == task.id).order_by(Task.id))
    approvals = db.scalars(select(Approval).where(Approval.task_id == task.id).order_by(Approval.id))
    base = schemas.TaskOut.model_validate(task).model_dump()
    return schemas.TaskDetail(
        **base,
        messages=[schemas.MessageOut.model_validate(m) for m in messages],
        subtasks=[schemas.TaskOut.model_validate(t) for t in subtasks],
        approvals=[schemas.ApprovalOut.model_validate(a) for a in approvals],
    )


@app.get("/workflow/{root_id}")
def get_workflow(root_id: int, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """One request as a graph (steps, dependencies, review and rework links) with its audit events."""
    g = workflow.graph(db, root_id)
    if g is None:
        raise HTTPException(404, "request not found")
    return g


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": db.bind.dialect.name, "model_mode": settings.model_mode}


@app.get("/agents", response_model=list[schemas.AgentOut])
def list_agents(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    return db.scalars(select(Agent).order_by(Agent.id)).all()


@app.patch("/agents/{key}", response_model=schemas.AgentOut)
def update_agent(key: str, body: schemas.AgentPatch, db: Session = Depends(get_db),
                 actor: str = Depends(require_founder)):
    """Swap an agent's provider / model (e.g. Director -> OpenAI) without code changes."""
    agent = db.scalar(select(Agent).where(Agent.key == key))
    if agent is None:
        raise HTTPException(404, f"agent '{key}' not found")
    changes = body.model_dump(exclude_none=True)
    provider = changes.get("model_provider", agent.model_provider)
    model = changes.get("model_id", agent.model_id)
    if provider in ("anthropic", "openai") and model:
        try:
            pricing.price_of(model)
        except pricing.UnknownModelPrice as e:
            raise HTTPException(422, str(e))
    if key == "director" and changes.get("status") == "inactive":
        raise HTTPException(422, "the director cannot be deactivated")
    old = {k: getattr(agent, k) for k in changes}
    for k, v in changes.items():
        setattr(agent, k, v)
    record(db, actor, "agent.updated", f"agent:{key}", {"old": old, "new": changes})
    db.commit()
    return agent


@app.post("/agents/{key}/pause")
def pause_agent(key: str, body: schemas.AgentPauseIn, db: Session = Depends(get_db),
                actor: str = Depends(require_founder)):
    """Pause or resume one agent. Paused: it starts no new step (a running step finishes); requests wait
    where they need it while other agents keep working. Resuming continues the waiting requests."""
    if db.scalar(select(Agent).where(Agent.key == key)) is None:
        raise HTTPException(404, f"agent '{key}' not found")
    entry = control.set_agent_pause(db, key, body.paused, body.reason, actor)
    continued = [] if body.paused else _orchestrator(db).continue_all()
    return {"agent": key, "paused": body.paused, "pause": entry, "continued_requests": continued}


@app.put("/agents/{key}/permissions", response_model=schemas.AgentOut)
def set_agent_permissions(key: str, body: schemas.AgentPermissionsIn, db: Session = Depends(get_db),
                          actor: str = Depends(require_founder)):
    """Set the action types an agent may use. Founder only; audited. Payments can never be granted."""
    agent = db.scalar(select(Agent).where(Agent.key == key))
    if agent is None:
        raise HTTPException(404, f"agent '{key}' not found")
    actions = list(dict.fromkeys(a.strip() for a in body.actions if a.strip()))
    unknown = [a for a in actions if a not in policy.ACTION_RISK]
    if unknown:
        raise HTTPException(422, f"unknown action type(s): {', '.join(unknown)}")
    if any(policy.risk_of(a) == policy.FORBIDDEN for a in actions):
        raise HTTPException(422, "payments can never be granted to an agent")
    old = policy.allowed_actions(agent)
    agent.permissions = {**(agent.permissions or {}), "actions": actions}
    record(db, actor, "agent.permissions_changed", f"agent:{key}", {"old": old, "new": actions})
    db.commit()
    return agent


@app.get("/agents/{key}/routes")
def get_agent_routes(key: str, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Phase 5.7: the agent's extra model routes (cheap, private) and the latest routing decisions."""
    from . import routing
    if db.scalar(select(Agent).where(Agent.key == key)) is None:
        raise HTTPException(404, f"agent '{key}' not found")
    recent = db.scalars(select(AuditLog).where(AuditLog.action == "model.routed", AuditLog.target == f"agent:{key}")
                        .order_by(AuditLog.id.desc()).limit(20))
    return {"routes": routing.routes(db, key),
            "decisions": [{"at": a.ts.isoformat(), **(a.details or {})} for a in recent]}


@app.put("/agents/{key}/routes")
def set_agent_routes(key: str, body: schemas.AgentRoutesIn, db: Session = Depends(get_db),
                     actor: str = Depends(require_founder)):
    """Set an agent's extra routes: {"cheap": {"provider", "model_id"} | null, "private": ... | null}.
    Models need a price (so the caps apply); `local` is accepted for `private` only and is not used until
    a local model is installed. Founder only; audited."""
    from . import routing
    agent = db.scalar(select(Agent).where(Agent.key == key))
    if agent is None:
        raise HTTPException(404, f"agent '{key}' not found")
    if agent.model_provider not in routing.ROUTABLE and body.model_dump(exclude_none=True):
        raise HTTPException(422, f"'{key}' runs on {agent.model_provider}, a tool runner; it keeps its own model")
    try:
        return {"routes": routing.set_routes(db, key, body.model_dump(exclude_none=True), actor)}
    except routing.RouteError as e:
        raise HTTPException(422, str(e))


@app.get("/system")
def system_status(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    return {"pause": control.pause_state(db), "model_mode": settings.model_mode,
            "live_providers": sorted(settings.live_provider_set()),
            "background_runs": settings.background_runs, "run_mode": settings.run_mode,
            "runner": runner.state()}


@app.post("/system/pause")
def pause(body: schemas.PauseIn, db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    state = control.set_pause(db, body.paused, body.reason, actor)
    continued = [] if body.paused else _orchestrator(db).continue_all()
    return {"pause": state, "continued_requests": continued}


# ---------- operations (Milestone 5): queue, workers, schedules, health, emergency stop ----------
@app.get("/ops")
def ops_status(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    return ops.status(db)


@app.post("/ops/schedules/{key}")
def ops_schedule(key: str, body: schemas.ScheduleToggleIn, db: Session = Depends(get_db),
                 actor: str = Depends(require_founder)):
    try:
        return ops.set_schedule(db, key, body.enabled, actor)
    except ops.QueueNotInstalled as e:
        raise HTTPException(409, str(e))
    except KeyError:
        raise HTTPException(404, f"schedule '{key}' not found")


@app.post("/ops/jobs/{job_id}/cancel")
def ops_cancel_job(job_id: int, body: schemas.ReasonIn | None = None, db: Session = Depends(get_db),
                   actor: str = Depends(require_founder)):
    try:
        return ops.cancel_job(db, job_id, actor, (body.reason if body else "") or "")
    except ops.QueueNotInstalled as e:
        raise HTTPException(409, str(e))
    except KeyError:
        raise HTTPException(404, f"job {job_id} not found")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/ops/emergency-stop")
def ops_emergency_stop(body: schemas.ReasonIn | None = None, db: Session = Depends(get_db),
                       actor: str = Depends(require_founder)):
    return ops.emergency_stop(db, actor, (body.reason if body else "") or "")


@app.get("/projects", response_model=list[schemas.ProjectOut])
def list_projects(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    return db.scalars(select(Project).order_by(Project.id)).all()


@app.post("/projects", response_model=schemas.ProjectOut, status_code=201)
def create_project(body: schemas.ProjectIn, db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    if db.scalar(select(Project).where(Project.key == body.key)):
        raise HTTPException(409, "project key already exists")
    p = Project(**body.model_dump())
    db.add(p)
    record(db, actor, "project.created", f"project:{body.key}", {"kind": body.kind})
    db.commit()
    return p


@app.patch("/projects/{key}", response_model=schemas.ProjectOut)
def update_project(key: str, body: schemas.ProjectPatch, db: Session = Depends(get_db),
                   actor: str = Depends(require_founder)):
    p = _project(db, key)
    changes = body.model_dump(exclude_none=True)
    if "repo" in changes:
        if p.kind == "connected":
            raise HTTPException(422, "connected projects cannot get a developer repository")
        changes["repo"] = changes["repo"] or None  # "" removes the link
    if changes.get("default_branch", "").startswith("agent/"):
        raise HTTPException(422, "the default branch cannot be an agent branch")
    old = {k: getattr(p, k) for k in changes}
    for k, v in changes.items():
        setattr(p, k, v)
    record(db, actor, "project.updated", f"project:{key}", {"old": old, "new": changes})
    db.commit()
    return p


@app.post("/requests", response_model=schemas.TaskDetail, status_code=201)
def submit_request(body: schemas.RequestIn, db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    project = _project(db, body.project_key)
    root = _orchestrator(db).submit_request(project, body.text, actor=actor, review_plan=body.review_plan)
    db.refresh(root)
    return _task_detail(db, root)


@app.get("/tasks", response_model=list[schemas.TaskOut])
def list_tasks(
    project_key: str | None = None,
    status: str | None = None,
    roots_only: bool = False,
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    _: str = Depends(require_founder),
):
    q = select(Task).order_by(Task.id.desc()).limit(limit)
    if project_key:
        q = q.where(Task.project_id == _project(db, project_key).id)
    if status:
        q = q.where(Task.status == status)
    if roots_only:
        q = q.where(Task.kind == "root")
    return db.scalars(q).all()


@app.get("/tasks/{task_id}", response_model=schemas.TaskDetail)
def get_task(task_id: int, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    return _task_detail(db, task)


@app.post("/tasks/{task_id}/accept", response_model=schemas.TaskDetail)
def accept_task(task_id: int, body: schemas.AcceptIn, db: Session = Depends(get_db),
                actor: str = Depends(require_founder)):
    try:
        root = _orchestrator(db).accept(task_id, actor=actor, note=body.note)
    except ConflictError as e:
        raise HTTPException(409, str(e))
    except OrchestratorError as e:
        raise HTTPException(404, str(e))
    return _task_detail(db, root)


@app.post("/tasks/{task_id}/resume", response_model=schemas.TaskDetail)
def resume_task(task_id: int, body: schemas.ResumeIn, db: Session = Depends(get_db),
                actor: str = Depends(require_founder)):
    try:
        root = _orchestrator(db).resume(task_id, actor=actor, note=body.note, redo=body.redo)
    except ConflictError as e:
        raise HTTPException(409, str(e))
    except OrchestratorError as e:
        raise HTTPException(422 if "redo" in str(e) else 404, str(e))
    db.refresh(root)
    return _task_detail(db, root)


PLAN_EDIT_LOCK_S = 60  # the plan editor holds the request lock this long at most while it saves


def _request_lock(db: Session):
    """The request lock queue workers take while they run a request (worker_runtime/root_lock.py)."""
    from sqlalchemy.orm import sessionmaker
    from .worker_runtime.root_lock import RootLock
    return RootLock(sessionmaker(bind=db.get_bind(), expire_on_commit=False))


def _running_now(db: Session, root_id: int) -> bool:
    """A step of this request is running: in the API's own runner (thread mode) or in a queue worker."""
    return runner.state()["running"] == root_id or _request_lock(db).held_by_other(root_id)


def _plan_out(db: Session, root_id: int, changes: dict | None = None) -> schemas.PlanOut:
    try:
        root, steps = _orchestrator(db).plan_of(root_id)
    except OrchestratorError as e:
        raise HTTPException(404, str(e))
    from .orchestrator import PLAN_EDITABLE
    return schemas.PlanOut(root_id=root.id, status=root.status, steps=steps, changes=changes,
                           editable=root.status in PLAN_EDITABLE and bool(steps),
                           running_now=_running_now(db, root.id),
                           plan_revision=root.plan_revision or 1,
                           plan_digest=Orchestrator.plan_digest(steps, _orchestrator(db).plan_scope(root)))


@app.get("/tasks/{task_id}/plan", response_model=schemas.PlanOut)
def get_plan(task_id: int, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """The request's steps for the plan editor, with which ones are locked and why."""
    return _plan_out(db, task_id)


@app.put("/tasks/{task_id}/plan", response_model=schemas.PlanOut)
def edit_plan(task_id: int, body: schemas.PlanIn, db: Session = Depends(get_db),
              actor: str = Depends(require_founder)):
    """Founder edits the steps that have not started. Audited as plan.edited."""
    running = "a step of this request is running right now; edit when it waits, or pause the system first"
    if runner.state()["running"] == task_id:
        raise HTTPException(409, running)
    # Queue mode: take the request lock for the edit, so no worker runs a step of this request while the
    # plan changes (a worker that tries meanwhile gets "busy" and retries shortly).
    lock, owner = _request_lock(db), f"api:plan-edit:{actor}"
    if not lock.acquire(task_id, owner, PLAN_EDIT_LOCK_S):
        raise HTTPException(409, running)
    try:
        changes = _orchestrator(db).edit_plan(task_id, [s.model_dump() for s in body.steps], actor=actor, note=body.note)
    except ConflictError as e:
        raise HTTPException(409, str(e))
    except OrchestratorError as e:
        raise HTTPException(404 if "not found" in str(e) else 422, str(e))
    finally:
        lock.release(task_id, owner)
    return _plan_out(db, task_id, changes)


@app.post("/tasks/{task_id}/start", response_model=schemas.TaskDetail)
def start_task(task_id: int, body: schemas.StartIn, db: Session = Depends(get_db),
               actor: str = Depends(require_founder)):
    """Founder reviewed the plan: the request starts running. With `plan_revision`, only that revision
    starts: 409 if the plan changed since the founder looked."""
    # Same request lock as a plan edit: an edit and a Start of the same request never interleave.
    lock, owner = _request_lock(db), f"api:plan-start:{actor}"
    if not lock.acquire(task_id, owner, PLAN_EDIT_LOCK_S):
        from .audit import record
        record(db, actor, "plan.start_rejected", f"task:{task_id}",
               {"asked_revision": body.plan_revision, "reason": "busy"})
        db.commit()
        raise HTTPException(409, "the plan is being edited or run right now; try again in a moment")
    try:
        root = _orchestrator(db).start(task_id, body.plan_revision, actor=actor, note=body.note)
    except ConflictError as e:
        raise HTTPException(409, str(e))
    except OrchestratorError as e:
        raise HTTPException(404, str(e))
    finally:
        lock.release(task_id, owner)
    db.refresh(root)
    return _task_detail(db, root)


@app.post("/conversations")
def hold_conversation(body: schemas.ConversationIn, db: Session = Depends(get_db),
                      actor: str = Depends(require_founder)):
    """Talk time: Claude and ChatGPT take turns on the founder's topic. Mock turns are free; live
    turns use the normal budget caps and the whole conversation stays under the per-request cap.
    Refused while the system, the Research agent (Claude's side) or the Strategy agent (ChatGPT's) is paused."""
    if reason := conversation.blocked_reason(db):
        raise HTTPException(409, reason)
    if looks_secret(body.topic):
        raise HTTPException(422, "the topic looks like it contains a secret; remove it first")
    for model in (body.claude_model, body.chatgpt_model):
        if model and model not in pricing.PRICES:
            raise HTTPException(422, f"no price known for model {model!r}; add it to app/pricing.py first")
    return conversation.talk(db, body.topic, body.turns, body.first, body.claude_model, body.chatgpt_model, actor)


@app.get("/conversations")
def list_conversations(limit: int = Query(20, ge=1, le=200), db: Session = Depends(get_db),
                       _: str = Depends(require_founder)):
    rows = db.scalars(select(AuditLog).where(AuditLog.action == "conversation.held")
                      .order_by(AuditLog.id.desc()).limit(limit)).all()
    return [{"id": r.id, "ts": r.ts, **r.details} for r in rows]


@app.get("/budget")
def get_budget(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    return {**budget.summary(db), "model_mode": settings.model_mode,
            "live_providers": sorted(settings.live_provider_set())}


@app.put("/budget")
def put_budget(body: schemas.BudgetIn, db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    budget.set_caps(db, body.model_dump(exclude_none=True), actor)
    db.commit()
    return budget.summary(db)


@app.get("/usage", response_model=list[schemas.UsageOut])
def list_usage(limit: int = Query(100, ge=1, le=1000), root_id: int | None = None,
               db: Session = Depends(get_db), _: str = Depends(require_founder)):
    q = select(ModelUsage).order_by(ModelUsage.id.desc()).limit(limit)
    if root_id is not None:
        q = q.where(ModelUsage.root_id == root_id)
    return db.scalars(q).all()


@app.get("/approvals", response_model=list[schemas.ApprovalOut])
def list_approvals(status: str | None = "pending", db: Session = Depends(get_db), _: str = Depends(require_founder)):
    _orchestrator(db).expire_approvals()
    q = select(Approval).order_by(Approval.id.desc())
    if status:
        q = q.where(Approval.status == status)
    return db.scalars(q).all()


@app.post("/approvals/{approval_id}/decision", response_model=schemas.ApprovalOut)
def decide(approval_id: int, body: schemas.DecisionIn, db: Session = Depends(get_db),
           actor: str = Depends(require_founder)):
    try:
        return _orchestrator(db).decide_approval(approval_id, body.decision, body.note, actor=actor)
    except ConflictError as e:
        raise HTTPException(409, str(e))
    except OrchestratorError as e:
        raise HTTPException(404, str(e))


@app.get("/escalations/system")
def list_system_escalations(all: bool = False, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Phase 5.4: system items to read and decide (failed or repeated self-repairs, health alerts), last 7 days.
    Blocked requests are escalated as `escalation` approvals instead (GET /approvals)."""
    return escalations.system_escalations(db, include_acknowledged=all)


@app.get("/founder/waiting")
def founder_waiting(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Bridge B1: everything waiting on the founder in one list, oldest first (read only)."""
    return founder_queue.waiting(db)

@app.post("/escalations/system/{audit_id}/acknowledge")
def acknowledge_system_escalation(audit_id: int, db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    try:
        escalations.acknowledge(db, audit_id, actor)
    except KeyError:
        raise HTTPException(404, "no such system escalation")
    return {"acknowledged": audit_id}


@app.get("/events/rules")
def list_event_rules(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Phase 5.5: which events start a job. Every rule is off until the founder switches it on."""
    return eventbus.rules(db)


@app.put("/events/rules/{event_type}")
def set_event_rule(event_type: str, body: schemas.EventRuleIn, db: Session = Depends(get_db),
                   actor: str = Depends(require_founder)):
    try:
        return eventbus.set_rule(db, event_type, body.enabled, actor)
    except eventbus.EventError as e:
        raise HTTPException(404, str(e))


@app.post("/events/incoming")
def post_event(body: schemas.EventIn, db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    """Report an event (e.g. `pr.merged` with id = the PR number). The same type and id always give the
    same single job, however often it is sent."""
    payload = dict(body.payload)
    if eventbus.has_secret(payload) or looks_secret(body.id):
        raise HTTPException(422, "the payload looks like it contains a secret")
    if body.type == eventbus.PR_MERGED:
        if not body.id.isdigit():
            raise HTTPException(422, "pr.merged: id is the pull request number")
        payload["number"] = int(body.id)
    try:
        return eventbus.emit(db, eventbus.queue_for(db), body.type, body.id, payload, actor=actor)
    except eventbus.EventError as e:
        raise HTTPException(422, str(e))


@app.get("/audit", response_model=list[schemas.AuditOut])
def list_audit(limit: int = Query(100, ge=1, le=1000), action: str | None = None,
               db: Session = Depends(get_db), _: str = Depends(require_founder)):
    q = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if action:
        q = q.where(AuditLog.action == action)
    return db.scalars(q).all()


@app.get("/knowledge", response_model=list[schemas.KnowledgeOut])
def list_knowledge(project_key: str | None = None, department: str | None = None, db: Session = Depends(get_db),
                   _: str = Depends(require_founder)):
    q = select(KnowledgeDoc).order_by(KnowledgeDoc.id)
    if project_key:
        pid = _project(db, project_key).id
        q = q.where((KnowledgeDoc.scope == "global") | (KnowledgeDoc.project_id == pid))
    docs = db.scalars(q).all()
    if department:  # phase 5.6: the department layer (`dept:<name>` tag)
        tag = brain.dept_tag(department)
        docs = [d for d in docs if tag in (d.tags or [])]
    return docs


@app.get("/knowledge/departments")
def knowledge_departments(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Notes per department (decisions, lessons, proposals tagged `dept:<name>`)."""
    return knowledge.by_department(db)


@app.post("/lessons/weekly")
def run_weekly_lessons(db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    """Propose this week's lessons and decisions now (same as the `weekly-lessons` schedule). Proposals
    only, no model call; running it again in the same week proposes nothing new."""
    from .lessons import propose_weekly
    return propose_weekly(db, actor)


@app.post("/knowledge", response_model=schemas.KnowledgeOut, status_code=201)
def create_knowledge(body: schemas.KnowledgeIn, db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    project_id = None
    if body.scope == "project":
        if not body.project_key:
            raise HTTPException(422, "project_key is required for project knowledge")
        project_id = _project(db, body.project_key).id
    doc = KnowledgeDoc(scope=body.scope, project_id=project_id, title=body.title, body=body.body, tags=body.tags,
                       kind="rule", status="verified", verified_by="founder")  # standing note: every agent sees it
    db.add(doc)
    db.flush()
    brain.index_doc(db, doc)
    record(db, actor, "knowledge.created", f"knowledge:{body.title[:80]}", {"scope": body.scope})
    db.commit()
    return doc


@app.post("/knowledge/{doc_id}/status", response_model=schemas.KnowledgeOut)
def set_knowledge_status(doc_id: int, body: schemas.StatusIn, db: Session = Depends(get_db),
                         actor: str = Depends(require_founder)):
    """The founder confirms a note (verified) or downgrades it (assumption). Vault file updated too."""
    doc = db.get(KnowledgeDoc, doc_id)
    if doc is None:
        raise HTTPException(404, "knowledge not found")
    brain.set_status(db, doc, body.status, actor)
    db.commit()
    return doc


# ---------- second brain ----------
@app.post("/brain/notes", response_model=schemas.KnowledgeOut, status_code=201)
def write_brain_note(body: schemas.NoteIn, db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    if body.project_key:
        _project(db, body.project_key)
    try:
        doc = brain.write_note(db, body.kind, body.title, body.body, status=body.status,
                               verified_by="founder" if body.status == "verified" else None,
                               project=body.project_key, tags=body.tags, actor=actor)
    except brain.BrainError as e:
        raise HTTPException(422, str(e))
    db.commit()
    return doc


@app.post("/brain/sync")
def sync_brain(allow_empty: bool = False, db: Session = Depends(get_db), actor: str = Depends(require_founder)):
    """Read the vault again (after editing notes in Obsidian). All or nothing: if the vault cannot be read
    completely, nothing changes, the last valid index is kept and the answer is 409 with the reason."""
    result = brain.sync_vault(db, actor, allow_empty=allow_empty)
    if result.get("error"):
        return JSONResponse(status_code=409, content=result)
    return result


@app.get("/brain/status")
def brain_status(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Index size, labels, which embedding model built it, last sync (Knowledge Base page)."""
    return brain.index_status(db)


@app.get("/brain/search", response_model=list[schemas.SearchHit])
def search_brain(q: str = Query(min_length=2, max_length=500), project_key: str | None = None,
                 k: int = Query(6, ge=1, le=20), db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Hybrid search: exact identifiers (`#23`, `protect-main`, `agent/req-23-implement`) first, then
    sections found by meaning (keywords if the local model is unavailable). Same function the agents use."""
    pid = _project(db, project_key).id if project_key else None
    hits = brain.hybrid_search(db, q, pid, k=k, min_score=0.0)
    return [schemas.SearchHit(doc_id=h["doc"].id, title=h["doc"].title, kind=h["doc"].kind,
                              status=h["doc"].status, heading=h["chunk"].heading, text=h["chunk"].text[:1500],
                              score=h["score"], match=h["match"], matched=h["matched"], anchor=h["anchor"],
                              label=h["label"], source=brain.source_of(h["doc"]), claims=h["claims"]) for h in hits]


@app.get("/connections/obsidian")
def connections_obsidian(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Vault folders, notes waiting for a sync, recent notes and sync history (Obsidian page; read-only)."""
    return connections.obsidian(db)


@app.get("/connections/github")
def connections_github(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Projects with repositories and the agents' draft pull requests with QA results (GitHub page; read-only)."""
    return connections.github(db)


@app.get("/connections/tools")
def connections_tools(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Integrations, which agent may use which tool, and connection state (MCP page; read-only, no key values)."""
    return connections.tools(db)


@app.get("/connections/tressair")
def connections_tressair(response: Response, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """TRESSAIR n8n jobs: live from the n8n API when connected (Milestone 7.3), else the exported file."""
    response.headers["Cache-Control"] = "no-store"
    live = n8n.panel(db, settings)
    return live if live is not None else tressair_status.read_snapshot(settings.tressair_status_file)


@app.post("/connections/tressair/refresh")
def connections_tressair_refresh(response: Response, db: Session = Depends(get_db),
                                 _: str = Depends(require_founder)):
    """Ask n8n now. Without n8n the file is simply read again."""
    response.headers["Cache-Control"] = "no-store"
    if n8n.configured(settings):
        n8n.refresh(db, settings)
    return connections_tressair(response, db)


@app.get("/connections/shopify")
def connections_shopify(response: Response, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """TRESSAIR store summary (Milestone 7.1): the last kept snapshot. Never a key, no customer data."""
    response.headers["Cache-Control"] = "no-store"
    return shopify.status(db, settings)


@app.post("/connections/shopify/refresh")
def connections_shopify_refresh(response: Response, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """Fetch the store summary from Shopify now (read queries only; changes go through the store gates)."""
    response.headers["Cache-Control"] = "no-store"
    if not shopify.configured(settings):
        raise HTTPException(409, "Shopify is not connected: the app's keys are not set on the PC.")
    shopify.refresh(db, settings)
    return shopify.status(db, settings)


def require_proposer(cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
                     session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
                     via_dashboard: str | None = Header(default=None, alias=VIA_DASHBOARD)) -> str:
    """Founder, or another integrated AI holding STORE_PROPOSAL_TOKEN: that token can only submit proposals."""
    token = settings.store_proposal_token.get_secret_value()
    if token and cred is not None and not via_dashboard and hmac.compare_digest(cred.credentials.encode(),
                                                                                 token.encode()):
        return "ai"
    return require_founder(cred, session, via_dashboard)


@app.post("/store/changes")
def store_change_submit(body: schemas.StoreChangeIn, db: Session = Depends(get_db),
                        who: str = Depends(require_proposer)):
    """The one door for changes to the TRESSAIR store (Milestone 7.5). The gates decide; payments are refused."""
    label = "".join(ch for ch in body.source.lower() if ch.isalnum() or ch in "-_")[:30] or "unnamed"
    source = f"ai:{label}" if who == "ai" else ("founder" if not body.source else f"founder:{label}")
    read = shopify.Client(settings) if shopify.configured(settings) else None
    try:
        row = store_changes.submit(db, settings, source, body.kind, body.change, body.note, read_client=read)
    except store_changes.ProposalError as e:
        raise HTTPException(422, str(e)) from None
    return store_changes.as_dict(row)


@app.get("/store/changes")
def store_change_list(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    return {"rules": store_changes.rules(settings), "changes": store_changes.recent(db)}


@app.post("/store/changes/{change_id}/decision")
def store_change_decide(change_id: int, body: schemas.StoreDecisionIn, db: Session = Depends(get_db),
                        _: str = Depends(require_founder)):
    try:
        read = shopify.Client(settings) if shopify.configured(settings) else None
        row = store_changes.decide(db, settings, change_id, body.decision == "approve", read_client=read)
    except LookupError:
        raise HTTPException(404, "no such change") from None
    except store_changes.ProposalError as e:
        raise HTTPException(409, str(e)) from None
    return store_changes.as_dict(row)


@app.post("/store/changes/{change_id}/undo")
def store_change_undo(change_id: int, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    from .shopify import ShopifyError
    try:
        read = shopify.Client(settings) if shopify.configured(settings) else None
        row = store_changes.undo(db, settings, change_id, read_client=read)
    except LookupError:
        raise HTTPException(404, "no such change") from None
    except (store_changes.ProposalError, ShopifyError) as e:
        raise HTTPException(409, str(e)) from None
    return store_changes.as_dict(row)


@app.get("/tressair/research")
def tressair_templates(_: str = Depends(require_founder)):
    """Ready-made TRESSAIR research requests (Milestone 7.6)."""
    return tressair_research.templates()


@app.post("/tressair/research/{key}", response_model=schemas.TaskDetail, status_code=201)
def tressair_research_start(key: str, body: schemas.ResearchIn | None = None, db: Session = Depends(get_db),
                            actor: str = Depends(require_founder)):
    """File one research request; it is planned, then waits for the founder's Start (nothing spent before)."""
    try:
        root = tressair_research.file_request(db, _orchestrator(db), key, actor=actor,
                                              extra=body.note if body else "")
    except KeyError:
        raise HTTPException(404, "no such research template") from None
    except LookupError as e:
        raise HTTPException(409, str(e)) from None
    db.refresh(root)
    return _task_detail(db, root)


@app.get("/n8n/allowlist")
def n8n_allowlist(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    """The n8n workflows the Automation agent may run (each run still needs approval). Milestone 7.4."""
    return n8n_actions.allowlist(db)


@app.put("/n8n/allowlist/{key}")
def n8n_allowlist_put(key: str, body: schemas.N8nAllowIn, db: Session = Depends(get_db),
                      founder: str = Depends(require_founder)):
    try:
        return n8n_actions.put(db, key, body.name, body.webhook_path, actor="founder",
                               workflow_id=body.workflow_id)
    except n8n_actions.AllowListError as e:
        raise HTTPException(422, str(e)) from None


@app.delete("/n8n/allowlist/{key}")
def n8n_allowlist_delete(key: str, db: Session = Depends(get_db), _: str = Depends(require_founder)):
    if not n8n_actions.remove(db, key, actor="founder"):
        raise HTTPException(404, "not on the allow-list")
    return {"removed": key}


@app.get("/integrations", response_model=list[schemas.IntegrationOut])
def list_integrations(db: Session = Depends(get_db), _: str = Depends(require_founder)):
    return db.scalars(select(Integration).order_by(Integration.id)).all()

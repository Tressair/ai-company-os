from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class AgentOut(ORM):
    id: int
    key: str
    name: str
    role: str
    department: str
    model_provider: str
    model_id: str
    permissions: dict
    status: str


class ProjectIn(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9-]{2,64}$")
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["internal", "connected"] = "internal"
    description: str = ""


class ProjectOut(ORM):
    id: int
    key: str
    name: str
    kind: str
    status: str
    description: str
    repo: str | None
    default_branch: str


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    repo: str | None = Field(default=None, pattern=r"^([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})?$")
    default_branch: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._/-]{1,100}$")


class MessageOut(ORM):
    id: int
    task_id: int
    from_agent: str
    to_agent: str | None
    type: str
    body: str
    payload: dict
    created_at: datetime


class TaskOut(ORM):
    id: int
    project_id: int
    parent_id: int | None
    root_id: int | None
    step_key: str
    title: str
    description: str
    assignee_key: str | None
    status: str
    kind: str
    round: int
    priority: int
    depends_on: list
    action: dict | None
    attempts: int
    result_summary: str
    created_at: datetime


class ApprovalOut(ORM):
    id: int
    task_id: int
    requested_by: str
    action_type: str
    risk: str
    details: dict
    status: str
    decided_by: str | None
    decided_at: datetime | None
    note: str
    created_at: datetime
    expires_at: datetime


class TaskDetail(TaskOut):
    messages: list[MessageOut]
    subtasks: list[TaskOut]
    approvals: list[ApprovalOut]


class RequestIn(BaseModel):
    project_key: str = "os"
    text: str = Field(min_length=3, max_length=10000)
    review_plan: bool = False  # the Director plans, then the request waits for the founder's Start


class PlanStepIn(BaseModel):
    key: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")  # no "#": that marks rework rounds
    agent: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=10000)
    depends_on: list[str] = Field(default_factory=list, max_length=30)
    kind: Literal["work", "review"] = "work"
    reviews: str | None = Field(default=None, max_length=64)


class PlanIn(BaseModel):
    steps: list[PlanStepIn] = Field(min_length=1, max_length=30)
    note: str = Field(default="", max_length=2000)


class PlanStepOut(BaseModel):
    key: str
    agent: str | None
    title: str
    description: str
    depends_on: list[str]
    kind: str
    reviews: str | None
    action: dict | None
    status: str
    task_id: int
    locked: bool
    locked_reason: str | None


class PlanOut(BaseModel):
    root_id: int
    status: str
    editable: bool
    running_now: bool
    steps: list[PlanStepOut]
    changes: dict | None = None
    plan_revision: int = 1   # Start must send this back; a changed plan gets a new revision
    plan_digest: str = ""    # sha256 of exactly what is shown and approved


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=2000)


class AcceptIn(BaseModel):
    note: str = Field(default="", max_length=2000)


class StartIn(BaseModel):
    note: str = Field(default="", max_length=2000)
    # The plan revision the founder reviewed. A different current revision -> 409, nothing starts.
    # Optional for one release (older clients); a Start without it is audited as plan.started_unbound.
    plan_revision: int | None = Field(default=None, ge=1)


class ResumeIn(BaseModel):
    note: str = Field(default="", max_length=2000)
    redo: list[str] = Field(default_factory=list, max_length=20)  # step keys to run again


class AuditOut(ORM):
    id: int
    ts: datetime
    actor: str
    action: str
    target: str
    details: dict


class KnowledgeIn(BaseModel):
    scope: Literal["global", "project"] = "global"
    project_key: str | None = None
    title: str = Field(min_length=1, max_length=300)
    body: str = ""
    tags: list[str] = []


class KnowledgeOut(ORM):
    id: int
    scope: str
    project_id: int | None
    title: str
    body: str
    tags: list
    version: int
    updated_at: datetime
    kind: str
    status: str
    verified_by: str | None
    source_path: str | None


class NoteIn(BaseModel):
    kind: Literal["decision", "lesson", "project", "agent", "daily", "note"] = "note"
    title: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=50000)
    project_key: str | None = None
    status: Literal["verified", "assumption"] = "verified"  # written by the founder: verified by default
    tags: list[str] = Field(default_factory=list, max_length=20)


class StatusIn(BaseModel):
    status: Literal["verified", "assumption"]


class SearchHit(BaseModel):
    doc_id: int
    title: str
    kind: str
    status: str
    heading: str
    text: str
    score: float
    match: str = "semantic"  # exact | semantic | keyword
    matched: list[str] = Field(default_factory=list)  # identifiers found literally
    anchor: str = ""  # citation: source#heading, e.g. "Decisions/2026-12-05 Use pgvector.md#Why"
    label: str = ""  # VERIFIED | ASSUMPTION
    source: str = ""  # vault path, repository path (docs/...) or knowledge:<id>
    claims: list[dict] = Field(default_factory=list)  # claim-level labels inside this section


class LoginIn(BaseModel):
    token: str = Field(min_length=1, max_length=500)
    code: str | None = Field(default=None, max_length=12)  # two-step code, when FOUNDER_TOTP_SECRET is set


class PauseIn(BaseModel):
    paused: bool
    reason: str = Field(default="", max_length=500)


class ScheduleToggleIn(BaseModel):
    enabled: bool


class ReasonIn(BaseModel):
    reason: str = Field(default="", max_length=500)


class AgentPatch(BaseModel):
    model_provider: Literal["anthropic", "openai", "claude-code", "n8n", "mock"] | None = None
    model_id: str | None = Field(default=None, max_length=100)
    status: Literal["active", "inactive"] | None = None


class EventRuleIn(BaseModel):
    enabled: bool


class EventIn(BaseModel):
    type: str = Field(max_length=40)
    id: str = Field(min_length=1, max_length=80)
    payload: dict[str, Any] = Field(default_factory=dict)


class AgentPauseIn(BaseModel):
    paused: bool
    reason: str = Field(default="", max_length=500)


class RouteIn(BaseModel):
    provider: str = Field(max_length=30)
    model_id: str = Field(default="", max_length=100)


class AgentRoutesIn(BaseModel):
    cheap: RouteIn | None = None
    private: RouteIn | None = None


class AgentPermissionsIn(BaseModel):
    actions: list[str] = Field(max_length=20)


class BudgetIn(BaseModel):
    monthly_usd: float | None = Field(default=None, ge=0, le=10000)
    daily_usd: float | None = Field(default=None, ge=0, le=10000)
    per_request_usd: float | None = Field(default=None, ge=0, le=10000)


class UsageOut(ORM):
    id: int
    ts: datetime
    task_id: int | None
    root_id: int | None
    agent_key: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: float
    note: str


class IntegrationOut(ORM):
    id: int
    kind: str
    name: str
    status: str
    config: dict
    secret_ref: str | None


class ConversationIn(BaseModel):
    """Talk time: Claude and ChatGPT discuss a topic, taking turns."""
    topic: str = Field(min_length=3, max_length=4000)
    turns: int = Field(default=6, ge=2, le=12)
    first: Literal["claude", "chatgpt"] = "claude"
    claude_model: str = Field(default="", max_length=100)  # empty = claude-sonnet-5-5
    chatgpt_model: str = Field(default="", max_length=100)  # empty = OPENAI_DEFAULT_MODEL


class N8nAllowIn(BaseModel):
    """Milestone 7.4: put one n8n workflow on the Automation agent's allow-list."""
    name: str = Field(min_length=1, max_length=120)
    webhook_path: str = Field(min_length=1, max_length=140)
    workflow_id: str | None = Field(default=None, max_length=64)


class StoreChangeIn(BaseModel):
    """Milestone 7.5: a proposed change to the TRESSAIR store (it goes through the gates)."""
    kind: str = Field(min_length=1, max_length=20)
    change: dict[str, Any] = Field(default_factory=dict)
    note: str = Field(default="", max_length=2000)
    source: str = Field(default="", max_length=40)  # which AI proposes it, e.g. chatgpt, codex, claude


class StoreDecisionIn(BaseModel):
    decision: Literal["approve", "reject"]


class ResearchIn(BaseModel):
    note: str = Field(default="", max_length=2000)

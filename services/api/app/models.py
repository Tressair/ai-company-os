from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from pgvector.sqlalchemy import Vector

from .db import Base

# pgvector column on PostgreSQL; plain JSON list on SQLite (tests, dev) where search runs in Python
EMBEDDING = Vector(384).with_variant(JSON(), "sqlite")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; treat them as UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="internal")  # internal | connected
    status: Mapped[str] = mapped_column(String(20), default="active")
    description: Mapped[str] = mapped_column(Text, default="")
    # GitHub repository "owner/name" the Developer works in (branches + pull requests); None = local only
    repo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    default_branch: Mapped[str] = mapped_column(String(100), default="main")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(Text, default="")
    department: Mapped[str] = mapped_column(String(100), default="")
    model_provider: Mapped[str] = mapped_column(String(50), default="mock")
    model_id: Mapped[str] = mapped_column(String(100), default="")
    permissions: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), nullable=True)
    root_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    step_key: Mapped[str] = mapped_column(String(64), default="root")
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    assignee_agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id"), nullable=True)
    # todo | in_progress | awaiting_approval | review | done | failed | blocked
    status: Mapped[str] = mapped_column(String(30), default="todo", index=True)
    kind: Mapped[str] = mapped_column(String(20), default="work")  # root | work | review
    reviews_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    round: Mapped[int] = mapped_column(Integer, default=1)
    priority: Mapped[int] = mapped_column(Integer, default=3)
    depends_on: Mapped[list] = mapped_column(JSON, default=list)
    action: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    plan_revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")  # root only: founder edits + 1
    result_summary: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    assignee: Mapped[Agent | None] = relationship(Agent)
    project: Mapped[Project] = relationship(Project)

    @property
    def assignee_key(self) -> str | None:
        return self.assignee.key if self.assignee else None


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    from_agent: Mapped[str] = mapped_column(String(64))  # agent key, "founder" or "system"
    to_agent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # instruction | handoff | report | review | question | error
    type: Mapped[str] = mapped_column(String(20))
    body: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Artifact(Base):
    __tablename__ = "artifacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30), default="file")
    uri: Mapped[str] = mapped_column(Text)
    checksum: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KnowledgeDoc(Base):
    __tablename__ = "knowledge_docs"

    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(20), default="global")  # global | project
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    # Second brain (milestone 3)
    kind: Mapped[str] = mapped_column(String(30), default="note")  # doc | rule | decision | lesson | note ...
    status: Mapped[str] = mapped_column(String(20), default="assumption")  # verified | assumption
    verified_by: Mapped[str | None] = mapped_column(String(100), nullable=True)  # founder | qa | test
    source_path: Mapped[str | None] = mapped_column(String(500), nullable=True, unique=True)  # vault file
    # Hardening (2026-12-05): sha256 of the source text. An unchanged file is skipped without any work;
    # a moved file is recognised by its hash (rename) instead of being embedded again.
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)


class KnowledgeChunk(Base):
    """A section of a knowledge doc with its embedding (semantic search)."""
    __tablename__ = "knowledge_chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("knowledge_docs.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer, default=0)
    heading: Mapped[str] = mapped_column(String(300), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    embedding = mapped_column(EMBEDDING, nullable=True)
    # Claim-level labels found in this section ([verified: source, date] / [assumption]); the doc's own
    # status stays the default for everything else. NULL = none (or indexed before 2026-12-05: reindex).
    claims: Mapped[list | None] = mapped_column(JSON, nullable=True)


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    requested_by: Mapped[str] = mapped_column(String(64))
    action_type: Mapped[str] = mapped_column(String(50))
    risk: Mapped[str] = mapped_column(String(20))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending|approved|rejected|expired
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set for decisions that may be recorded only once, e.g. "plan.start:{root}:{revision}".
    dedupe_key: Mapped[str | None] = mapped_column(String(120), nullable=True, unique=True)

    task: Mapped[Task] = relationship(Task)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100), index=True)
    target: Mapped[str] = mapped_column(String(200), default="")
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class Integration(Base):
    __tablename__ = "integrations"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(100), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="planned")  # planned | available | connected | error
    config: Mapped[dict] = mapped_column(JSON, default=dict)  # non-secret settings only
    secret_ref: Mapped[str | None] = mapped_column(String(100), nullable=True)  # env var NAME, never the value


class ModelUsage(Base):
    """One row per real (or simulated) model call: tokens and cost, for the budget and reports."""
    __tablename__ = "model_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"), nullable=True, index=True)
    root_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    agent_key: Mapped[str] = mapped_column(String(64), default="")
    provider: Mapped[str] = mapped_column(String(50))
    model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Numeric(12, 6, asdecimal=False), default=0.0)
    note: Mapped[str] = mapped_column(String(200), default="")


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)


class StoreChange(Base):
    """Milestone 7.5: one proposed change to the TRESSAIR store, from any integrated AI, and what the gates
    decided. `before` keeps the old value so an applied change can be undone."""
    __tablename__ = "store_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    source: Mapped[str] = mapped_column(String(64))           # e.g. claude, chatgpt, codex, agent:research, founder
    kind: Mapped[str] = mapped_column(String(20), index=True)  # text | tags | image | price | stock | other
    target: Mapped[str] = mapped_column(String(200), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    change: Mapped[dict] = mapped_column(JSON, default=dict)
    before: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    gate: Mapped[str] = mapped_column(String(20))              # auto | approval | refused
    status: Mapped[str] = mapped_column(String(20), index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")

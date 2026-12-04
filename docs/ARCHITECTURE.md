# Architecture

_Status: approved 2026-12-04. Phase 1 core API built (see DEVELOPMENT_ROADMAP.md). Phase 1 runs the Director loop synchronously in `services/api/app/orchestrator.py`; LangGraph replaces the loop internals in Phase 2 behind the same methods._

## 1. Big picture

```
 Founder (PC / laptop / phone browser)
        │  HTTPS, login  (Phase 4: private network via Tailscale)
        ▼
 ┌────────────────────── Cloud (Phase 4; local Docker until then) ─────────────────────┐
 │  Dashboard (Next.js)  ──►  Core API (FastAPI)  ──►  PostgreSQL                      │
 │                               │                     (tasks, messages, knowledge,     │
 │                               │                      approvals, audit log)           │
 │                               ▼                                                      │
 │                     Orchestrator (Director, LangGraph)                               │
 │                     ├─ Agent runtime → model adapters (Anthropic, OpenAI, mock)      │
 │                     ├─ Policy gate  → approvals                                      │
 │                     └─ Integration adapters → n8n (webhooks / MCP), others           │
 └──────────────────────────────────────▲───────────────────────────────────────────────┘
                                        │ outbound only (PC polls for jobs)
 ┌──────────── Local PC ────────────────┴───────────┐
 │  Local Runner  → Claude Code (`claude -p`, headless) in per-project workspaces │
 │  local repos, dev/test tools                                                     │
 └──────────────────────────────────────────────────┘
```

**Key principle — the database is the shared brain.** Agents never talk through hidden chat history. Every task, hand-off, report, review and decision is a row in PostgreSQL. Any agent (or a new agent joining later) reads the same task, project context and knowledge. This is what makes agents a team instead of isolated chatbots, and it does not depend on any provider sharing history with another.

## 2. Components

| Component | Tech | Responsibility |
|---|---|---|
| Dashboard | Next.js + TypeScript + Tailwind | The 9 sections (Command Center, Agents, Projects, Tasks, Knowledge, Integrations, Activity Log, Approvals, Settings). Responsive / mobile. |
| Core API | Python 3.12 + FastAPI + SQLAlchemy + Alembic | REST + server-sent events for live updates; auth; owns all writes. |
| Database | PostgreSQL 16 (Docker locally) | Single source of truth. `pgvector` extension added only when knowledge search needs it. |
| Orchestrator | LangGraph inside the API worker | Director graph: plan → assign → execute → review → verify → report. Checkpoints stored in Postgres so a run survives restarts. |
| Agent runtime | Python, adapter pattern | One `ModelAdapter` interface; `AnthropicAdapter`, `OpenAIAdapter`, `MockAdapter` (free, deterministic, for tests). New providers = one new adapter. |
| Policy gate | Python | Every agent *action* (not every thought) is classified; risky ones create an approval and pause the task. |
| Local Runner | Python CLI on the PC | Pulls `code` jobs from the API (outbound HTTPS only), runs Claude Code headless in the project workspace, streams logs back, returns diff/summary. |
| Integration adapters | Python | n8n (webhook trigger + read via n8n API/MCP), GitHub (Phase 2+), more later. |

## 3. Data model (Phase 1)

| Table | Key fields |
|---|---|
| `projects` | id, name, kind (`internal` / `connected`), status, description |
| `agents` | id, key, name, role, department, model_provider, model_id, permissions (JSON), status |
| `tasks` | id, project_id, parent_id, title, description, assignee_agent_id, status (`todo/in_progress/review/blocked/awaiting_approval/done/failed`), priority, depends_on[], due_at, result_summary |
| `messages` | id, task_id, from_agent, to_agent, type (`instruction/handoff/report/review/question/error`), body, structured payload (JSON) |
| `artifacts` | id, task_id, kind (file, diff, url, doc), path/uri, checksum |
| `knowledge_docs` | id, scope (`global` / `project`), project_id, title, body (markdown), tags, version |
| `approvals` | id, task_id, requested_by, action_type, risk, details, status (`pending/approved/rejected/expired`), decided_by, decided_at, note |
| `audit_log` | id, ts, actor (founder/agent/system), action, target, details — **append-only** (no UPDATE/DELETE grants) |
| `integrations` | id, kind, name, status, config (non-secret only), secret_ref (name of env var / vault key, never the value) |
| `settings` | key, value |

## 4. Collaboration flow (the founder's example, as implemented)
1. Founder posts a request in Command Center → `tasks` root row + `messages(type=instruction)`.
2. **Director** plans: creates child tasks with dependencies and assignees; posts the plan as a `report`.
3. **Research** task runs → report with findings and risks.
4. **Development** task (depends on 3) → via Local Runner / Claude Code → artifacts (diff, files).
5. **QA** task (depends on 4) → `review` message: PASS or FAIL with issues. FAIL loops back to Development (max N retries, then `blocked` + founder notified).
6. Director consolidates → final `report`, root task → `review`.
7. Founder approves next steps on the Approvals page.

Errors: every adapter call has timeout + retry with backoff; a failed task records an `error` message and the Director decides retry / reassign / escalate.

### Implementation notes (Phase 1)
- Step keys: a rework round gets `build#2` / `qa#2`; any step that waited for the failed review is re-pointed to the new review.
- Errors: an adapter error is retried `MAX_TASK_RETRIES` (2) times, then the step is `failed` and the request `blocked` with a message to the founder.
- Approvals: one per action; pending → approved (step re-runs) / rejected (request blocked) / expired after 72 h (request blocked). Never auto-approved.
- Actions in Phase 1 are **simulated** by the mock adapter (`action.executed` audit entries carry `simulated: true`).
- Pinned `opentelemetry-api<1.46`: FastAPI 0.165's built-in telemetry calls the pre-1.46 `get_logger` signature.

## 5. Technology decisions and reasons

| Decision | Choice | Why / alternative |
|---|---|---|
| Frontend | Next.js + TS | Founder preference; good mobile support. Built in Phase 3 — Phase 1 uses the API's auto docs (`/docs`) for testing. |
| Backend | FastAPI | Founder preference; Python has the best LLM/LangGraph libraries. |
| Python version | 3.12 (managed by `uv`) | PC has Python 3.15, too new for some libraries' wheels. `uv` installs 3.12 per-project without touching the system Python. |
| Orchestration | LangGraph | Durable, inspectable graphs with Postgres checkpoints. Kept behind our own `Orchestrator` interface so it can be replaced. |
| Database | PostgreSQL in Docker | Docker Desktop is already installed. Tests can run against SQLite for speed. |
| Vector DB | Not in MVP | Add `pgvector` (same database, no extra service) when knowledge exceeds what simple search handles. |
| Automation | Existing n8n Cloud | Already paid and running workflows; reuse instead of self-hosting a second n8n. |
| Remote access | Tailscale (Phase 4) | Private network, nothing exposed publicly, free personal plan. Alternative: Cloudflare Tunnel + Access. |
| Hosting | Small VPS + Docker Compose (Phase 4) | Cheapest predictable option. Alternatives: Fly.io / Render / Railway. |

## 6. Repository layout (proposed)

```
MY AI Company/
├─ docs/                      # these documents
├─ services/api/              # FastAPI app, orchestrator, adapters, policy gate
│  ├─ app/ (api, db, models, orchestrator, agents, adapters, policy)
│  ├─ migrations/             # Alembic
│  └─ tests/
├─ apps/web/                  # Next.js dashboard (Phase 3)
├─ runner/                    # Local Runner for Claude Code (Phase 2)
├─ knowledge/                 # global/ and projects/<name>/ markdown, synced into DB
├─ infra/                     # backup.ps1, restore.ps1
├─ docker-compose.yml         # local PostgreSQL (127.0.0.1:5433 only)
├─ .env.example               # variable NAMES only (.env is git-ignored)
└─ README.md
```

# Development Roadmap

Legend: [x] done · [ ] open · (A) needs founder approval first

## Phase 1 — Foundation  ← current
- [x] Inspect environment (tools, Claude Code, MCP, connectors, existing Tressair system)
- [x] Identify reuse and gaps (INTEGRATIONS.md)
- [x] Propose architecture, structure, stack and costs (ARCHITECTURE.md)
- [x] Create project documentation
- [x] Install Git 2.56.1 + GitHub CLI 2.106.1, initialise the local repository (approved 2026-12-04)
- [x] Run PostgreSQL 16 in Docker (127.0.0.1:5433). Docker switched from docker-vmm to the WSL 2 engine with the founder's OK (2026-12-04); migration `0001` + seed applied to database `aico`.
- [x] Core API skeleton (FastAPI, uv, Python 3.12), `/health`
- [x] Database schema + Alembic migration `0001` (projects, agents, tasks, messages, artifacts, knowledge, approvals, audit, integrations, settings); audit log append-only in PostgreSQL
- [x] Seed the 6 agents, projects `os` + `tressair` (connected), planned integrations, global "Founder rules" (idempotent)
- [x] REST endpoints: agents, projects, requests, tasks, accept, approvals + decision, audit, knowledge, integrations
- [x] Mock model adapter + end-to-end loop: request → Director plan → research → build → QA review → consolidate
- [x] Policy gate + approval pause/resume/reject/expiry; payments always refused
- [x] QA FAIL → rework loop (max 2 rounds, then escalate); retries on errors (max 2, then escalate)
- [x] Automated tests: 20/20 pass on PostgreSQL (separate `aico_test` database), 19 + 1 skipped on SQLite
- [x] Backup / restore scripts (`infra/`): backup run, restore verified into a scratch database (agents, audit log, guard triggers intact)
- [x] Nightly backup scheduled (founder approved 2026-12-04): Windows task "AI Company OS - nightly DB backup", daily 03:00, test run succeeded

**Phase 1 is done when:** a request posted to the API produces a planned task tree, mock agents hand off and review, one step pauses for approval, and the full history is in the audit log — all verified by tests. _Status 2026-12-04: **met** — on PostgreSQL (tests) and with the live server (smoke test). Nothing open._

## Phase 2 — Multi-agent intelligence
- [ ] (A) Anthropic API key + monthly budget cap → real Director/Research/QA
- [ ] (A) OpenAI API key → Strategy agent
- [ ] LangGraph Director graph with Postgres checkpoints
- [ ] Local Runner + Claude Code headless integration
- [ ] n8n adapter (read Tressair status; trigger approved workflows)
- [ ] Knowledge system: global vs project docs, auto-summaries after each task

## Phase 3 — Dashboard
- [ ] Next.js app: Command Center, Agents, Projects, Tasks, Knowledge, Integrations, Activity Log, Approvals, Settings
- [ ] Live updates (server-sent events), mobile layout
- [ ] Founder login (2FA)

## Phase 4 — Cloud and remote access
- [ ] (A) Choose and pay for hosting
- [ ] Docker images + compose; deploy
- [ ] (A) Tailscale private access
- [ ] Off-site encrypted backups + restore test

## Phase 5 — Expansion
- [ ] More models/providers, more MCP integrations, platform's own MCP server
- [ ] Multi-business templates, cost and performance monitoring

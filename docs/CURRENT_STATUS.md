# Current Status and Phase 0 Audit (revised master prompt)

_Updated 2026-12-04, after the founder issued the revised "Master Founding & Development Prompt" (7 departments, 13 dashboard sections, Phases 0–6). This audit compares that prompt with what already exists. Nothing below has been changed yet; it needs founder approval._

## A. Environment inventory (verified today)

| Item | Status |
|---|---|
| Windows 11 Pro | ✓ |
| Claude Code 2.1.325 | ✓ installed, logged in (subscription) |
| Docker Desktop (WSL 2 engine) | ✓ running; only container: `ai-company-postgres` (healthy) |
| PostgreSQL 16 | ✓ in Docker, 127.0.0.1:5433, nightly backup at 03:00 |
| Python 3.12 via uv, Node.js 26, npm 11 | ✓ |
| Git 2.56.1 | ✓ local repo, 6 commits, **no remote** |
| GitHub CLI 2.106.1 | installed, **not logged in** → no GitHub access yet |
| **Obsidian 1.15.1** | ✓ installed. One vault: Tressair's own vault (Tressair's — **will not be touched**) |
| **Qdrant** | not installed (no container or image) |
| **Langfuse** | not installed |
| n8n | n8n Cloud, Tressair workflows — no API key for this platform yet |
| Anthropic API key | ✓ in `.env` (verified by 2 real runs) |
| OpenAI API key | **missing** |

## B. Existing integrations

- Claude Code MCP servers: `notebooklm` (connected), `openshorts` (configured, not reachable — its container is not running).
- Claude connectors (Gmail, Drive, Notion, Linear, Slack, Shopify, n8n, …) belong to Claude sessions; **our backend cannot use them** — it needs its own credentials per service.
- Tressair on n8n: proven patterns (conductor with AI budget, release/veto approvals, signed dashboard actions, audit table) — reused as ideas, never modified.

## C. Reusable — already built and verified (Phases 1–2 so far)

| Built | Covers prompt section |
|---|---|
| Core API (FastAPI) + PostgreSQL schema: projects, agents, tasks, messages, artifacts, knowledge, approvals, append-only audit log, integrations registry, usage | 5, 9 (operational records), 11 (registry, basic), 13 (audit) |
| Director orchestrator: plan → hand-offs → QA review → rework loop (max 2) → retries → consolidation → founder accept / resume | 5 (states, dependencies, handoffs, retries, history, approvals) |
| Policy gate: external / irreversible actions need approval, payments always refused, unknown = irreversible | 13 |
| Provider-independent adapter layer: Anthropic ✓ live, OpenAI (built, not yet run), Claude Code runner (built, not yet run), mock | 4 |
| Spend tracking + hard caps ($40 / $5 / $1), per-call cost recorded | 12, 13 (API spending limits) |
| Knowledge base: project docs loaded, per-task section selection | 9 (basic long-term memory, no semantic search yet) |
| Backups (nightly) + restore verified | 13 |
| 42 automated tests (PostgreSQL) | 17 |

## D. Missing for the revised prompt

| Gap | Prompt § | Note |
|---|---|---|
| **Director on OpenAI** (now runs on Claude Opus 5.5) | 2A | needs `OPENAI_API_KEY` |
| Claude Code developer: first real run | 2D | free (subscription) |
| LangGraph (durable graph, checkpoints, parallel steps) | 5 | current loop is sequential |
| Global pause switch | 13 | small |
| GitHub: login, private repo, feature branches, PRs, branch protection | 8 | free |
| Obsidian `Company-Brain` vault (new, separate from Tressair) + agent read/write | 7 | free |
| Semantic memory (find knowledge without exact names), 3 memory layers, facts vs assumptions | 9 | see E |
| Dashboard: 13 sections, dark navy / glass design, mobile, live events | 3, 6 | Next.js |
| Visual workflow engine (animated, editable, real events only) | 6 | |
| Background workers, persistent queue, scheduler, continuous-improvement cycle | 10 | |
| Analytics + daily / weekly reports; LLM observability | 12 | |
| Founder login (2FA), roles, encrypted credentials | 13 | `.env` is plain text on disk today |
| Cloud hosting + private remote access (24/7 without the PC) | 15 | costs money |
| Docs: MCP_INVENTORY, MEMORY_ARCHITECTURE, WORKFLOW_SPECIFICATION, OPERATING_COSTS, DECISION_LOG | 18 | |

## E. Proposed architecture changes (and justified alternatives)

The approved architecture stays (database = shared brain; agents communicate only through task records). Additions:

1. **Director → OpenAI** (prompt preference). Model: GPT-6.2 Sol ($2 / $10 per 1M) — cheaper than Opus 5.5; switch is one database field, no redesign.
2. **Memory**: Obsidian vault `Company-Brain` in this repository (Markdown, versioned by Git) = human-readable layer; PostgreSQL = operational + short-term; **pgvector inside the existing PostgreSQL** for semantic search instead of Qdrant at first — no extra service, same backups. Qdrant added later only if search volume or quality requires it. Embeddings computed **locally** (small open-source model) → $0 per document.
3. **Queue and workers**: a PostgreSQL-based job queue (no Redis / Celery) + one worker process + scheduler. Fewer moving parts; survives restarts.
4. **Live updates**: server-sent events (one-way server → dashboard) instead of WebSockets; simpler, enough for live status. WebSockets only if two-way streaming is needed.
5. **Observability**: our own `model_usage` already records every call and cost. Langfuse deferred to Phase 5 (self-hosting needs several extra services; cloud sends prompts to a third party — a separate decision).
6. **GitHub**: private repo; `main` protected; agents push only `agent/<task>` branches and open pull requests; founder (or approved QA) merges.

## F. Next five milestones

1. **Finish Phase 2 — first working agents.** OpenAI Director, first real Claude Code run in a scratch workspace, global pause, one real task through Director → Research → Developer → QA, shown in the audit log.
2. **GitHub.** Founder logs in (`gh auth login`); private repo; branch protection; developer agent works on branches and opens PRs.
3. **Second brain (Phase 3).** `Company-Brain` vault + sync; Decisions / Lessons-Learned written by agents; pgvector semantic search; verified-vs-assumption labels; three memory layers.
4. **Command Center (Phase 4).** Next.js dashboard, 13 sections, live events, approvals, analytics, workflow view driven by real events.
5. **24/7 operations (Phase 5).** Worker + queue + scheduler, capped improvement cycle with approvals, daily / weekly reports; then the hosting decision (approval).

## G. Cost estimate

| Item | Cost | Status |
|---|---|---|
| Model usage — measured | $0.045–0.071 per real request so far | verified |
| Model usage — normal use (5 requests / day) | ≈ $10–30 / month | estimate; hard cap $40 |
| Continuous-improvement cycle | ≈ $5–10 / month at one review a day | estimate; will get its own cap |
| Claude Code | $0 extra (existing subscription) | |
| Obsidian, Git, GitHub private repo, PostgreSQL + pgvector, local embeddings | $0 | |
| Qdrant (self-hosted) / Langfuse | $0 now (deferred) | |
| Cloud server for 24/7 (Phase 5) | small monthly VPS fee — to be quoted with current prices before deciding | needs approval |
| Tailscale (remote access) | free personal plan expected — to verify | needs approval |

## H. Security review

| Risk | Mitigation |
|---|---|
| Agents writing to the wrong Obsidian vault (Tressair) | Write access only to `Company-Brain`; path check like the Claude Code workspace check |
| GitHub token too powerful | Fine-grained token, one repository, no admin; `main` protected; agents never merge |
| 24/7 loops / self-modification | Global pause; budget caps per cycle; max depth / max rounds; improvements only in branches, merged after approval |
| Credentials in plain text (`.env`) | Phase 4–5: encrypted store (Windows DPAPI locally, provider secret store in the cloud); keys never in logs (already redacted) |
| Single shared founder token | Dashboard login with 2FA and roles before any remote access |
| Remote access | Private network (Tailscale) only; nothing exposed to the public internet |
| Prompt injection via docs, web, vault notes | Content treated as data (already in every agent prompt); risky actions always go through approvals |
| Observability tools receiving prompts | Langfuse only after a separate decision; self-hosted preferred |
| Spending | Hard caps already enforced before every call |

## Progress on milestone 1 (approved 2026-12-04)
- [x] Global pause switch
- [x] Director model swappable via `PATCH /agents/director` (ready for OpenAI)
- [x] Founder logged in the Claude Code CLI → first real Claude Code run (verified)
- [x] `OPENAI_API_KEY` + credit → Director on GPT-6.2 Sol (verified)
- [x] Isolated test runner (Docker, no network) — code is executed before QA
- [x] One real task through Director → Research → Developer → QA: request #14 passed (49 tests in the container), awaiting founder acceptance

**Milestone 1 is met.** Next: milestone 2 (GitHub).

## Progress on milestone 2 (started 2026-12-04)
- [x] Git history checked before any upload: no secrets committed
- [x] Developer git workflow built: clone → `agent/req-<n>-<step>` branch → commit → push branch → draft pull request; rework rounds continue on the same branch; `main` is never touched (tested against a local stand-in repository: 59/59 on PostgreSQL)
- [x] Projects can be linked to a repository: `PATCH /projects/{key}` (`repo`, `default_branch`); connected projects (Tressair) refused
- [x] Founder logged in the GitHub CLI (account Tressair; git uses the same login)
- [x] Private repository `Tressair/ai-company-os` created; `main` pushed (commit 0cb2386)
- [x] Branch protection on `main`: repository made public on 2026-12-05 (history cleaned of personal data first); ruleset `protect-main` active: pull requests only, no force-push, no deletion.
- [x] One real Developer run that opens a draft pull request: request #23 in the private sandbox repository `Tressair/ai-company-demo` → branch `agent/req-23-implement` → 12 tests PASSED in the container → QA PASS → draft pull request #1 (waiting for the founder; merging is the founder's decision). Cost $0.016 API.

**Milestone 2 is met**, including branch protection on `main`. Next: milestone 3 (second brain).

## Progress on milestone 3 (approved 2026-12-05)
- [x] Database switched to PostgreSQL 16 + pgvector (dump / restore into a new volume; all 12 table counts identical; old volume `ai-company_pgdata` kept as fallback)
- [x] Local embedding model (fastembed, bge-small-en-v1.5, 64 MB) — runs on this PC, $0 per use
- [x] `Company-Brain` vault (Decisions, Lessons-Learned, Projects, Agents, Daily, Notes, Templates); writes only inside it
- [x] Verified / assumption labels on every doc and note; only founder / test / QA can verify
- [x] Three memory layers in every agent's context (short-term, working, long-term) + founder rules
- [x] Semantic search (pgvector) with keyword fallback; 85 sections indexed; checked with real questions
- [x] Automatic Decision note when the founder accepts a request; Lesson note after QA rework
- [ ] First real Decision / Lesson notes: appear when the founder accepts a request (e.g. #1, #14, #23)
- [ ] Founder: open `Company-Brain` in Obsidian ("Open folder as vault")

Docs: docs/MEMORY_ARCHITECTURE.md.

## Progress on milestone 4 — Command Center, first pass (approved 2026-12-05)
- [x] Requests run in a background worker: the API answers at once (one request at a time, so spend caps stay exact)
- [x] Live event stream (`GET /events`, server-sent events read from the audit log: real events only); new `task.started` event so an agent shows as busy the moment it starts
- [x] Dashboard sign-in with the founder token → signed, httpOnly, SameSite=Strict cookie (7 days); the token is not stored in the browser
- [x] Analytics totals (`GET /analytics`): agents, requests, steps, QA, execution time, API usage, estimated costs, failures, knowledge, 7-day series
- [x] Next.js dashboard in `apps/web` (localhost only): dark navy glass design, 13-item menu, mobile drawer
- [x] Working pages: Command Center, Approvals, Task Manager, AI Agents, Projects, Activity Feed, System Settings (pause switch, spending limits)
- [x] Checked in the browser against a throwaway copy (mock agents, test database): request → live handoffs → approval → ready for review
- [ ] Second pass: Workflow Engine (animated graph from real events), Analytics page, Knowledge Base / Obsidian, GitHub, MCP; workflow editing last
- [ ] Known gap: if the API is stopped mid-request, that request stays "working" until resumed (automatic recovery comes with step 5)

Docs: docs/COMMAND_CENTER.md.

## Progress on milestone 3 hardening + Command Center second pass (overnight run 2026-12-05, draft PR #4)
Items from docs/CHATGPT_REVIEW_2026-12-05.md, section B. Built and tested in the cloud workspace; waiting for the founder's review and merge.
- [x] B1 Stack audit: LiteLLM, LangGraph, Qdrant, Redis, MinIO, Langfuse not used anywhere (docs/STACK_AUDIT.md)
- [x] B2 Sync robustness: content hash, no re-embedding of unchanged notes, rename and delete handled, an incomplete scan keeps the last valid index; backup and rebuild steps documented
- [x] B3 Hybrid search: exact identifiers (`#23`, `protect-main`, branch names) + meaning, one bounded function for the API and the agents
- [x] B4 Citations: anchors (`path#heading`) and labels everywhere; Research cites; QA gets the cited excerpts and checks them
- [x] B5 Claim-level labels: `[verified: source, date]` / `[assumption]` inside a note
- [x] B6 Agents propose memory notes → approval → the founder verifies
- [x] B7 Command Center second pass: Knowledge Base, Analytics, Workflow Engine graph (read-only)
- [x] Merged PR #2 → #3 → #4 (+ #5 test fix); on the PC: backup, migration 0005, `brain-sync` + `reindex`, PostgreSQL suite 124/124, dashboard build
- [x] Requests #1, #14, #23 accepted (first Decision notes); `Company-Brain` opened in Obsidian; weekly review Mondays 09:00 scheduled
- [x] First real end-to-end request with citations (#26, $0.28): blocked by QA, which exposed a citation-lookup bug (QA saw only the first piece of a long section); fixed, request to be resumed
- [x] Re-runs after the fixes: #33 blocked again (Research saw only pieces; fixed in PR #8); **#40 passed QA** with cited, labelled claims and a flagged assumption ($0.19; three runs $0.72 in total)
- [ ] Founder: read and accept request #40 in the dashboard; review the memory proposal from run #26 ("merge and branch-push policy not documented")
- [ ] Remove the old database volume `ai-company_pgdata` (founder confirms; cannot be undone)
- [x] Obsidian, GitHub and MCP pages (read-only; branch `milestone-4-integration-pages`)
- [x] Workflow editing: review the plan before it runs, edit steps that have not started, Start; audited (branch `milestone-4-workflow-editing`)
- [ ] Later: ESLint for the dashboard (needs new downloads)

Tests at the end of the run: 123 passed + 1 skipped on SQLite; 124/124 on a throwaway PostgreSQL 16 + pgvector database in the cloud workspace. Dashboard: typecheck and production build pass.

## Open founder decisions
1. Approve this updated plan and the milestone order.
2. Director on OpenAI: add `OPENAI_API_KEY` to `.env` (founder does it) — or keep Claude Opus as Director.
3. GitHub: founder runs `gh auth login` when milestone 2 starts.

## Progress on milestone 5 — 24/7 operations (started 2026-12-05)
Plan: docs/MILESTONE_5_PLAN.md (shared contract `app/job_contract.py`, PR #10, merged).
- [x] Lane 1 durable PostgreSQL queue + `jobs`/`schedules` tables, migration 0006 (PR #13)
- [x] Lane 2 worker runtime: leases, pause policy, budget reservation across workers, crash recovery without duplicate PRs (PR #15)
- [x] Lane 3 scheduler (cron in schedule tz, one job per occurrence, missed-run policy), health check, Compose overlay, restore drill (PR #14)
- [x] Integration wiring + tests on SQLite and PostgreSQL (milestone-5-integration)
- [ ] Founder: backup, apply 0006, run worker + scheduler on the PC, done-when restart test
- [ ] Cut-over: API enqueues `request.run` jobs instead of the in-process runner
- [ ] Founder decisions: always-on host and cost, which schedules go live, alert destination, job retention

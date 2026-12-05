# Command Center (dashboard)

The founder's dashboard for the AI Company OS. It runs on this PC only. Phone access comes with step 5, over a private network.

## Run it

Two terminals from the project folder:

```powershell
cd services/api; uv run uvicorn app.main:app --host 127.0.0.1 --port 8010
```

```powershell
cd apps/web; npm.cmd run dev
```

(`npm.cmd` works even when Windows blocks PowerShell scripts. Port 8010 is used because port 8000 belongs to another local tool.)

Open http://127.0.0.1:3000 and sign in with `FOUNDER_TOKEN` from `.env`.

The API uses `MODEL_MODE` from `.env`. In `live` mode, requests sent from the dashboard use real models and count against the spending limits.

## How it fits together

```
browser ──► Next.js dashboard (127.0.0.1:3000) ──/api/*──► Core API (127.0.0.1:8010) ──► PostgreSQL
               pages, live indicator                        background worker runs requests
               EventSource /api/events  ◄── server-sent events read from the audit log
```

- **Same origin.** The browser only talks to the dashboard, which passes `/api/*` on to the API. The sign-in cookie never leaves localhost, and the API needs no cross-origin opening.
- **Real events only.** The live stream *is* the audit log: every handoff, step start, QA verdict, approval, spend and setting change, in the order written. If the browser reconnects, it continues from the last event id. Nothing on screen moves without an event behind it.
- **Background runs.** Submitting, approving, resuming or unpausing returns at once. A single worker runs requests one at a time, so spend caps stay exact. A crash is recorded as `run.crashed`.

## Pages (first pass)

| Page | What it does |
|---|---|
| Command Center | KPIs, new request box, agents (working or idle, live), recent requests, live activity, last 7 days |
| Approvals | Waiting approvals with details, risk and expiry; approve / reject with a note; history |
| Task Manager | Requests by status; plan, steps (with dependencies, rounds, results), messages; accept or resume |
| AI Agents | Each agent's role, provider, model, month's calls and spend; change model; activate / deactivate |
| Projects | Projects with request counts; create; link a GitHub repository (not for connected projects) |
| Activity Feed | The audit log, live, with filters and search |
| System Settings | Pause switch, spending limits with meters, system state (worker, database, uptime) |

## Pages (second pass, 2026-12-05)

| Page | What it does |
|---|---|
| Workflow Engine | Pick a request; see it as a graph: Director → each real step → QA reviews → rework loops → Founder review. Node state, timing and the event list come from the tasks table and the audit log (`GET /workflow/{id}`), reloaded on every live event for that request. The edge into a step that is working right now is animated. Long plans wrap into rows of four. Click a step for its events, summary and time taken. Read-only: workflow editing comes last. |
| Knowledge Base | Index status (docs, sections, verified share, search mode, last sync, warning when a `reindex` is needed); hybrid search showing each result's citation anchor, label, match type (exact / meaning / keyword) and claim-level labels; docs and notes with filters and one-click Confirm / Mark assumption; agent proposals waiting; Sync now (shows unreadable notes when the sync stops and the index is kept). |
| Analytics | 7 / 30 / 90 days: requests, steps, QA pass rate, run times, API calls and estimated spend; per-day charts for work and cost; usage by provider; cost by agent; steps by status; knowledge by kind and label, proposals waiting; failures. |
| Approvals | Memory-note proposals are shown as title, vault path and excerpt, with what approve / reject will do. |

Obsidian, GitHub and MCP still show a plain "coming later" page instead of invented data.

## API added for the dashboard

| Endpoint | Purpose |
|---|---|
| `POST /auth/login`, `POST /auth/logout`, `GET /auth/me` | Cookie sign-in (see SECURITY.md §3) |
| `GET /events` | Server-sent events from the audit log (`?after=<id>`, `Last-Event-ID`; `?once=true` returns one batch) |
| `GET /analytics?days=7` | Totals counted from the database |
| `GET /system` | Now also shows the background worker (running, queued) |
| `GET /workflow/{root_id}` | One request as a graph: nodes (steps + Director + Founder), edges (plan, depends, reviews, rework, report), audit events (second pass) |
| `GET /brain/status`, `GET /brain/search` | Knowledge Base page (see MEMORY_ARCHITECTURE.md) |
| `GET /analytics` | Now also `api_usage.by_agent` and `knowledge.proposals_pending` |

## Known limits

- If the API stops mid-request, that request stays "working" until resumed. Automatic recovery comes with step 5.
- One request runs at a time. Parallel runs need a budget reservation step first.
- Costs shown are estimates: tokens × published prices.

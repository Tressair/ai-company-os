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
| Workflow Engine | Pick a request; see it as a graph: Director → each real step → QA reviews → rework loops → Founder review. Node state, timing and the event list come from the tasks table and the audit log (`GET /workflow/{id}`), reloaded on every live event for that request. The edge into a step that is working right now is animated. Long plans wrap into rows of four. Click a step for its events, summary and time taken. The graph itself is read-only; the plan is edited in the card below it (see Workflow editing). |
| Knowledge Base | Index status (docs, sections, verified share, search mode, last sync, warning when a `reindex` is needed); hybrid search showing each result's citation anchor, label, match type (exact / meaning / keyword) and claim-level labels; docs and notes with filters and one-click Confirm / Mark assumption; agent proposals waiting; Sync now (shows unreadable notes when the sync stops and the index is kept). |
| Analytics | 7 / 30 / 90 days: requests, steps, QA pass rate, run times, API calls and estimated spend; per-day charts for work and cost; usage by provider; cost by agent; steps by status; knowledge by kind and label, proposals waiting; failures. |
| Approvals | Memory-note proposals are shown as title, vault path and excerpt, with what approve / reject will do. |

## Integration pages (2026-12-05)

All three are read-only views of data the system already keeps. Nothing on them calls GitHub or any other outside service, and no key value is ever sent to the browser (only "set" / "not set").

| Page | What it does |
|---|---|
| Obsidian Integration | `GET /connections/obsidian`: notes per vault folder; what changed since the last sync (new notes, notes edited in Obsidian, notes deleted or moved), so you know when to press Sync now; last sync; agent proposals waiting; recently changed notes with labels; sync history; Sync now. Only the vault folder's name is returned, never its full path. A note the system writes itself is already indexed and is not counted as edited. |
| GitHub Integration | `GET /connections/github`: the Developer agent's draft pull requests (each shown once, even after rework rounds) with branch → base, project, request, step and QA's latest verdict; projects with their repository; whether git and gh are found on this PC; the rules the code enforces. A pull request is only shown as a link when it points to `https://github.com/`. |
| MCP Integrations | `GET /connections/tools`: agent mode (live / simulated); each agent's tool, model, connection state (live, simulated, missing key, not installed) and allowed actions with their risk (⚑ = only after your approval); connections with whether their key is set; checks on this PC (Claude Code, isolated test runner, local search model, background runs). No MCP server is connected to any agent: Claude Code runs with MCP turned off on purpose (docs/SECURITY.md §8). |

Every page in the menu is now a working page.

## API added for the dashboard

| Endpoint | Purpose |
|---|---|
| `POST /auth/login`, `POST /auth/logout`, `GET /auth/me` | Cookie sign-in (see SECURITY.md §3) |
| `GET /events` | Server-sent events from the audit log (`?after=<id>`, `Last-Event-ID`; `?once=true` returns one batch) |
| `GET /analytics?days=7` | Totals counted from the database |
| `GET /system` | Now also shows the background worker (running, queued) |
| `GET /workflow/{root_id}` | One request as a graph: nodes (steps + Director + Founder), edges (plan, depends, reviews, rework, report), audit events (second pass) |
| `GET /tasks/{id}/plan`, `PUT /tasks/{id}/plan`, `POST /tasks/{id}/start` | Read, edit and start a request's plan (see Workflow editing) |
| `GET /brain/status`, `GET /brain/search` | Knowledge Base page (see MEMORY_ARCHITECTURE.md) |
| `GET /analytics` | Now also `api_usage.by_agent` and `knowledge.proposals_pending` |

## Workflow editing (2026-12-05)

- **Review before it runs:** "Let me review the plan first" on the Command Center. The Director plans, nothing runs, and the request waits as *plan to review* (Task Manager filter and banner). Press **Start** on the Workflow Engine page when the plan is right.
- **Edit plan** (under the graph): change a step's title, agent, instructions and what it starts after; choose what a QA review checks; add steps and QA reviews; remove steps. Optional note, kept in the log.
- **Locked steps:** anything started, finished, retried, in a rework round or waiting for approval cannot be changed or removed. Editing is refused while a step is running, and once the request is in review, done, failed or stopped.
- **Approval gates stay with the Director:** deploy / publish / payment gates cannot be added, removed or moved by an edit; a gate sent by the editor is ignored.
- **Checked before saving:** active agents only, no unknown or circular dependencies, unique keys (`#` is reserved for rework rounds), every QA review points at a step. A refused plan changes nothing.
- **Audit:** `plan.ready_for_review`, `plan.edited` (added / removed / changed + note), `plan.started`. Saving an unchanged plan records nothing.

## Known limits

- If the API stops mid-request, that request stays "working" until resumed. Automatic recovery comes with step 5.
- One request runs at a time. Parallel runs need a budget reservation step first.
- Costs shown are estimates: tokens × published prices.

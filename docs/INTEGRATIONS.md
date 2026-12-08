# Integrations and Environment Inventory

_Inspected 2026-12-04._

## 1. Local PC (Windows 11 Pro)

| Tool | Status | Use in this project |
|---|---|---|
| Claude Code | 2.1.325 installed | Development Agent via Local Runner (`claude -p`) |
| Node.js / npm | 26.13.1 / 11.20.0 | Next.js dashboard |
| Python | 3.15.2 (system) | Too new for some libraries → use `uv` with Python 3.12 |
| uv | 0.13.9 | Python environments and packages |
| Docker Desktop | 4.99.0 / engine 29.9.3, **WSL 2 engine** (since 2026-12-04) | Local PostgreSQL (`ai-company-postgres`), later containers |
| WSL 2 | `docker-desktop` distro running; Ubuntu stopped | Docker's engine |
| Git | 2.56.1 (installed 2026-12-04) | Version control; repo initialised on `main` |
| GitHub CLI (gh) | 2.106.1 (installed 2026-12-04), not logged in | GitHub repo / PRs (Phase 2–3) |

**Docker problem (2026-12-04):** Docker Desktop is configured with the `docker-vmm` engine. Its VM starts, but the host cannot connect to the VM socket (`monitor.log`: "failed to connect … os error 10022 An invalid argument was supplied", repeated many times per second; backend: "still waiting for docker daemon to be ready"). A full restart of Docker Desktop and `wsl --shutdown` did not help.
**Fixed 2026-12-04 (founder approved):** in `%APPDATA%\Docker\settings-store.json` removed `EngineTypeWindows: docker-vmm` and set `wslEngineEnabled: true`; Docker migrated it to `EngineTypeWindows: wsl2` and the engine started in ~18 s. The previous file is kept as `settings-store.backup-2026-12-04-docker-vmm.json` in the same folder (to undo: stop Docker, copy it back over `settings-store.json`, start Docker). This affects every Docker project on this PC (e.g. openshorts), which now also runs on WSL 2.
| PostgreSQL client | missing | Not needed; Postgres runs in Docker |
| VS Code | not on PATH | optional |

## 2. Claude Code configuration
- User MCP servers: `notebooklm` (stdio, connected), `openshorts` (http://localhost:8000, currently not reachable).
- User skills: graphify, social-media analyst/sentiment, 11 `trader-*` skills, wrap-up. Not related to this project; left untouched.
- No user-level agents. The Tressair project has its own agents in its own folder.
- Environment: `ANTHROPIC_BASE_URL` is set system-wide (value not read). API calls from this platform will go through it unless overridden — to confirm with the founder.
- No `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` in the environment.

## 3. Connected cloud services (via Claude connectors)
n8n Cloud, Gmail, Google Drive/Docs/Sheets/Slides/Calendar, Notion, Linear, Asana, Slack, Figma, Shopify, Metricool, Higgsfield, Kling, Bird (WhatsApp/SMS/email), CodeWords. Several need re-authorisation (/mcp). **None of these connectors are reachable by our own backend** — they belong to Claude sessions. The platform needs its own API credentials for anything it calls directly.

## 4. Existing system to reuse: Tressair on n8n
- Workflows; core pattern already proven: **Conductor (CTO)** schedules jobs with an AI-call budget, **Release and veto** approval flow, **Dashboard page/action**, **Error alerts**.
- Data tables (n8n): `tressair_control`, `tressair_queue`, `tressair_facts`, `tressair_decisions`, `tressair_send_queue`, …
- Dashboard: served by n8n.

**Reuse plan:**
| Reuse | How |
|---|---|
| n8n Cloud instance | Automation Agent backend; no second n8n. |
| Tressair as a project | Registered as `connected` project; Phase 2 adapter reads status (jobs, errors, decisions); since 2026-12-08 the Shopify app and n8n key have read and write access (docs/SHOPIFY_N8N_KEYS.md). |
| Approval/veto + audit pattern | Same ideas re-implemented generically in the Core API (approvals table, append-only audit, signed actions). |
| Tressair Claude agents | Not merged. They stay Tressair-specific. |

### Tressair status in the Command Center

Set `TRESSAIR_STATUS_FILE` in the Core API environment to the absolute path of a private JSON snapshot
in the Tressair dashboard's existing data format. Keep the file outside the public checkout. Use an
approved dashboard payload containing `generated_at`, `control.paused`, and `jobs`. Older payloads may
omit `workflow_id`. Sample payloads should set `sample: true`.

In **Projects**, the Tressair panel shows when the snapshot was generated, pause state, and enabled,
disabled, and late jobs. **Refresh snapshot** rereads the file. Export and replace the file separately
to update the snapshot. A snapshot generated more than 24 hours ago shows an amber "may no longer
match n8n" warning (`stale: true`, with `age_hours`). The founder-authenticated endpoint returns the displayed fields and excludes
orders, approval data, action tokens, and execution payloads.

Company-Brain uses its own Obsidian vault and sync. Keep the snapshot outside the vault index.

**Not touched:** no Tressair workflow, table, file or rule is changed by this project without a separate founder decision.

## 5. Planned integrations by phase
| Phase | Integration | Credential needed |
|---|---|---|
| 1 | Mock model (free) | none |
| 2 | Anthropic API (Director, Research, QA) | `ANTHROPIC_API_KEY` — pay per use |
| 2 | OpenAI API (Strategy) | `OPENAI_API_KEY` — pay per use. A ChatGPT subscription does **not** include API access. |
| 2 | Claude Code via Local Runner | existing Claude Code login on the PC |
| 2 | n8n (webhooks + public API) | n8n API key |
| 2–3 | GitHub | GitHub account + token (fine-grained, per repo) |
| 4 | Tailscale | free personal account |
| 5 | MCP servers (exposed *by* the platform, so Claude/ChatGPT clients can talk to it) | — |

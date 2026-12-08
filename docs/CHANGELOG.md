# Changelog

## 2026-12-08 — Read and write, the rest: no "read-only" left on TRESSAIR
- Migration 0009 (data only): the seeded TRESSAIR project description and the n8n integration mode no longer say
  "read-only" on databases seeded before (shown on the Projects and MCP pages). Hand-edited rows are left alone.
- GitHub page label for a connected business, `shopify.is_read_only` renamed `is_query_only`, AGENT_ROLES,
  INTEGRATIONS, PROJECT_STATUS, MILESTONE_7_PLAN and the handoff say read and write.
- Older entries below are kept as written (history).

## 2026-12-08 — Shopify and n8n: read and write, store writes on (founder rule: no read-only setups)
- `app/shopify.py`: a key with write scopes is no longer refused. `NEEDED_SCOPES` = read and write on products,
  inventory and orders; the `shopify` health check and `python -m app.shopify check` name any that are missing
  (a `write_` scope counts for its `read_` scope). The reading client still sends no mutation: every change goes
  through the gates. `GET /connections/shopify` returns `access: "read_write"` and `writes_enabled` instead of
  `read_only`.
- `app/store_changes.py`: `WriteClient` uses the same app as the reading side (client credentials or admin token);
  `SHOPIFY_WRITE_CLIENT_ID` / `_SECRET` are removed (an old line in `.env` is ignored). `rules` returns
  `store_connected` instead of `write_app_set`.
- `STORE_WRITES_ENABLED` defaults to **true**. Gates unchanged (confirmed 2026-12-08). Tests still run with it off.
- n8n: the key gets read and write scopes; `app/n8n.py` reads the status as before; check prints `ok`.
  Workflows' published state is never changed by the system.
- Docs: `docs/SHOPIFY_N8N_KEYS.md`, `docs/CODEX_TASK_SHOPIFY_N8N_KEYS.md`, `docs/MILESTONE_7_PLAN.md`,
  `.env.example`, DECISION_LOG. Dashboard labels drop "read-only".

## 2026-12-08 — Watchdog restarts never leave an old copy running; dashboard can be restarted
- `WindowsActions.repair()` for a task part (API, worker, scheduler, dashboard) now ends every older process tree
  of that part before it starts the new one, not only the tree in `logs\<part>.pid`. It reads the process table
  (CIM `Win32_Process`, nothing to install) and ends: any `run-service.ps1 -Name <part>` runner, and any process
  running the part's program whose parent is gone (a runner ended on its own by `schtasks /End` leaves its
  children running). A copy whose parent is alive belongs to someone else (the reliability test) and is left
  alone. If an old copy will not end, or the process table cannot be read, the repair fails and the founder is
  told, instead of a second copy starting.
  Why: during the Milestone 7 rollout an old cmd.exe runner tree survived a restart, two copies of a service ran
  and had to be ended with taskkill by hand.
- `repair("dashboard")` works (it raised `KeyError`; the dashboard and phone app were down about 7 minutes). The
  watchdog also starts the dashboard task when it stops, but only when the task is installed (`-Dashboard`); a
  restarted dashboard gets the same 10-minute startup grace (it builds before it serves).
- Tests: `tests/test_watchdog.py` (+11).
- On the PC: takes effect at the watchdog's next run after `git pull` (no restart needed).

## 2026-12-08 — Log rotation that works while a service runs (Windows)
- New `app/log_writer.py`: `run-service.ps1` now starts each service through it instead of cmd.exe's `>> log`. It
  starts the program with stdout and stderr on a pipe, owns `logs\<name>.log` and rolls it over itself past 20 MB
  (`.1` to `.3`, the oldest goes). The service's exit code is passed on, so a crash is still a failed task. The pipe
  is always read: a log that cannot be written drops output (and says so later) instead of blocking the service.
  Standard library only. The runner's own 10 MB roll-over at start is gone (the log writer does it).
- `ops_history.rotate_logs()` opens a log for writing before touching it. A log it cannot empty (held by cmd.exe's
  redirection, the services started before this change) is skipped and reported (`{"rotated", "skipped"}` and a
  warning), instead of being copied to `.1` on every watchdog run and pushing the same text to `.2` and `.3`.
- Tests: `tests/test_log_writer.py` (10), `tests/test_ops_history.py` (+2, one with a real Windows share-mode lock).
- On the PC: takes effect when API, worker and scheduler are restarted (one at a time).

## 2026-12-08 — Milestone 7 phase 7.6: TRESSAIR research workflows, weekly note; Milestone 7 closed in code
- New `app/tressair_research.py`: five ready-made TRESSAIR requests (product research, trend scan, stock advice,
  campaign proposal, customer-support drafts). `GET /tressair/research`, `POST /tressair/research/{key}` (optional
  founder note). Each is filed with plan review, so it waits for the founder's Start; the text tells agents to use
  the read-only store summary and to propose only (no store changes, no messages, no spending).
- New schedule `tressair-weekly` (job `tressair.weekly`, Monday 08:00 Europe/Rome, **ships off**): writes
  "TRESSAIR week <date>" into the vault's `Projects/` folder from the store and n8n summaries and the number of
  store changes waiting. No model call.
- Projects page: card "TRESSAIR · ask the team".
- docs/MILESTONE_7_PLAN.md lists every remaining switch for the founder and the PC session.
- No new migration. Tests: `tests/test_tressair_research.py` (2).

## 2026-12-08 — Milestone 7 phase 7.5: one gated door for store changes (switched off)
- New `app/store_changes.py` and table `store_changes` (**migration 0008**). Any integrated AI submits a proposal
  (`POST /store/changes`); the founder's gates (confirmed 2026-12-08) decide: text, tags and images apply by
  themselves; a price change up to 10% and stock changes too, within daily limits (`STORE_AUTO_*`); everything else
  waits for the founder; payments, refunds, payouts, orders and checkout are refused, also when hidden in an
  "other" description. A price the system cannot read first waits for the founder.
- Every change keeps the replaced value (`before`, read with the read-only key) for **Undo**. Stock changes are sent
  with `changeFromQuantity` (Shopify refuses if the stock moved meanwhile) and an idempotency key.
- `WriteClient`: a separate Shopify app (`SHOPIFY_WRITE_CLIENT_ID` / `_SECRET`) and exactly three fixed mutation
  documents (productUpdate, productVariantsBulkUpdate, inventorySetQuantities). Kind `other` is never sent.
- **Off by default** (`STORE_WRITES_ENABLED=false`): proposals are recorded and judged, nothing is sent.
- `STORE_PROPOSAL_TOKEN` lets another AI submit proposals only (it cannot list, approve or undo).
- Endpoints: `GET /store/changes`, `POST /store/changes/{id}/decision`, `POST /store/changes/{id}/undo`.
  Projects page: card "TRESSAIR · store changes" with Approve / Reject / Undo.
- Audit: `store.change_proposed`, `_applied`, `_failed`, `_approved`, `_rejected`, `_undone`.
- Tests: `tests/test_store_changes.py` (8); migration head is now 0008.

## 2026-12-08 — Milestone 7 phase 7.4: the Automation agent runs approved n8n workflows
- New `app/n8n_actions.py`: the founder's allow-list of n8n workflows (settings row `n8n.allowlist`, key -> name and
  webhook path), managed only with the founder's sign-in: `GET /n8n/allowlist`, `PUT /n8n/allowlist/{key}`,
  `DELETE /n8n/allowlist/{key}`; audit `n8n.allowlist_set` / `n8n.allowlist_removed`.
- New runner `app/adapters/n8n_runner.py` for the `n8n` provider (used when `n8n` is in `LIVE_PROVIDERS`): it only
  POSTs to `N8N_BASE_URL/webhook/<path>` of an allow-listed workflow, with `X-AICO-Secret` when
  `N8N_WEBHOOK_SECRET` is set. Anything else is refused. No model call, no cost.
- Gates: a `trigger_workflow` step that names no workflow or one not on the allow-list is refused by policy before an
  approval is asked; an allowed one still needs the founder's approval for each run (as every external action).
- The Director sees the allowed workflows next to the Automation agent and must name one (new `workflow` field in
  the plan schema); the approval shows which workflow.
- The n8n summary records each workflow's webhook trigger (path and method). Projects page: **Allow runs** /
  **Stop allowing runs** on workflows with a POST webhook.
- Tools page: the n8n agent shows `live` when n8n is connected and live.
- No migration, no new dependency. Tests: `tests/test_n8n_actions.py` (6).

## 2026-12-08 — Milestone 7 phase 7.3: TRESSAIR automations on n8n, read-only
- New `app/n8n.py`: reads the n8n public API with `N8N_BASE_URL` (https only) and `N8N_API_KEY` (header only). GET only:
  `/api/v1/workflows` (TRESSAIR workflows by name filter `N8N_WORKFLOW_FILTER`, archived ones left out) and
  `/api/v1/executions` of the last 7 days with `includeData=false` (execution data can hold customer details and is
  never requested). Summary: on/off per workflow, last run and result, failed runs in the last 24 hours.
- `GET /connections/tressair` now answers from the live n8n summary when n8n is connected (same shape as the exported
  file, plus `source: n8n`, `failures_24h`; pause state is `null` because the public API cannot read it). Without n8n
  the exported file still works. New `POST /connections/tressair/refresh`.
- Schedule `n8n-refresh` (job `n8n.refresh`, minute 10 of every hour, **ships off**). Two integration checks: `n8n`
  (the key works) and `n8n_workflows` (no TRESSAIR run failed in 24 h); each tells the founder once.
- Projects page: the panel says "Live from n8n", On/Off per workflow, a "Last run failed" badge and a failure banner.
- No migration, no new dependency. Tests: `tests/test_n8n.py` (7).

## 2026-12-08 — Milestone 7 phase 7.2: TRESSAIR in the daily routine
- New schedule `shopify-refresh` (job `shopify.refresh`, minute 5 of every hour, Europe/Rome, **ships off**): fetches the
  read-only store summary. Skipped while Shopify is not connected; a failure keeps the last good summary.
- The daily report (`report.daily`) has a `tressair` section when Shopify is connected: orders and sales for 24 h and
  7 days, products on sale, low-stock count, when the summary was fetched and whether it is stale (over 26 h).
- Agents working on a request for the `tressair` project get the store summary as read-only context (`memory: store`,
  marked as data, not instructions). No customer data is in it.
- The worker runs `shopify.refresh` by default (`WORKER_KINDS` default extended).
- Founder confirmed the store-change gates for phase 7.5 (docs/MILESTONE_7_PLAN.md).
- `SHOPIFY_*`, `N8N_*` and `OFFSITE_*` variables are removed from the Developer agent's (Claude Code) environment.
- No migration, no new dependency. Tests: `tests/test_shopify.py` (+6).

## 2026-12-08 — Milestone 7 plan; phase 7.1: TRESSAIR store on Shopify, read-only
- New docs/MILESTONE_7_PLAN.md: TRESSAIR on Shopify and real n8n automation in six phases (read-only store, daily
  routine, n8n read-only, n8n actions behind approval, gated store changes built but off, research workflows).
- New `app/shopify.py`: a read-only Shopify client. Token by client credentials (Dev Dashboard app, 24 h, renewed
  5 min early) or an older admin-created app token. Three locks: a key with any scope that is not `read_*` is refused
  before any query; any mutation or subscription is refused before any request; the summary asks for products, stock
  and order totals only (no customer data). Keys from `.env` only, never stored or returned.
- `GET /connections/shopify` (last summary) and `POST /connections/shopify/refresh` (ask Shopify now); audit events
  `shopify.refreshed` / `shopify.refresh_failed`. A failed refresh keeps the last good summary next to the error.
- Projects page: card "TRESSAIR · Shopify store (read-only)" with sales for 24 h / 7 days / 30 days, products on sale,
  low stock. Operations: integration check `shopify` (key works and is read-only), every 30 minutes, free.
- CLI: `uv run python -m app.shopify check` and `... snapshot`.
- Codex review fixes: the write lock refuses the words "mutation" / "subscription" anywhere in a document (a quote in
  a comment could hide one from the old comment/string stripping); orders and low-stock variants are read page by
  page (up to 1,000 each), low stock is filtered to products on sale by Shopify before paging, and every sales window
  that may miss orders is marked partial. Low stock uses each variant's own `inventoryItem.tracked`.
- No migration, no new dependency (`httpx` was already there). Tests: `tests/test_shopify.py` (9).

## 2026-12-08 — Milestone 6 close-out: off-site drill stays due, slow Docker is not down, hosting cutover steps
- **The off-site restore test stays due until it really runs (Codex on #64, P2):** the restore result now records `source` (`offsite` or `local`) and a separate `last_offsite_pass_at`. With the off-site copy set up, a test that fell back to the local file (off-site folder missing or still empty) no longer counts for the month: the watchdog keeps queuing it (at most daily) until a test passes on the decrypted off-site copy.
- **Slow Docker is no longer reported as down:** Docker Desktop on the PC answers `docker info` in 9–21 s (sometimes over 30 s). The integration check and the watchdog's Docker check now use `docker ps -q` (about 3 s) with one retry (20 s, then 25 s) before Docker counts as down or Docker Desktop is started; `_ensure_docker` keeps its single deadline (`DOCKER_WAIT`).
- docs/HOSTING_OPTIONS.md: rehearsal, cutover and rollback steps and the Windows mini PC variant, taken from Codex's closed draft #70.
- docs/NEXT_SESSION_HANDOFF.md: the log-rotation finding (#67) must be checked on Windows before any code change.
- No migration, no new dependency. Tests: `tests/test_offsite.py` (+2), `tests/test_integration_health.py` (+2).

## 2026-12-08 — Phone app: the dashboard installs on Android
- The dashboard is now an installable web app (`apps/web/app/manifest.ts`, icons in `apps/web/public/icons/`). On Android, Chrome offers **Install app** once it is opened over the private https address from docs/REMOTE_ACCESS.md; it then opens full screen from a home screen icon. Free, no app store.
- A small service worker (`apps/web/public/sw.js`) shows a "can't reach your Command Center" page when the PC or Tailscale is off. It stores no API answers or pages.
- Phones get a bottom tab bar: Home, Approvals (with the waiting count), Activity, Tasks, More.
- New free CI check `.github/workflows/dashboard.yml`: type-check, build, and the phone app files are served.
- The dashboard task now serves the production build (`npm run serve` = build, then `next start`) instead of `npm run dev`, so the phone app's service worker registers (Codex P2 on #76).
- Remote access stays off; install steps in docs/PHONE_APP.md.

## 2026-12-08 — Fixes from the Codex reviews of #64 and #67
- `infra/backup.ps1` copies the dump as `aico_<stamp>.dump.partial` and renames it to `aico_<stamp>.dump` only after the size check, so the off-site sync, the health check and the restore test never see a half-written backup (Codex P1 on #64). A failed copy removes its `.partial`; leftovers older than an hour are deleted on the next run. Test: `test_half_written_backup_is_never_copied_or_counted`.
- `test_ops_and_daily_report_show_history` builds its samples from the real clock, because `/ops` and the daily report read it; with the fixed 8 Dec time it would have failed from 9 Dec on (Codex P2 on #67).

## 2026-12-08 — Integration health checks the agents' GitHub token and warns before it expires
- Two new checks in `app/integration_health.py` (run by the watchdog every 30 minutes, free): **`github_token`**: GitHub accepts `GITHUB_TOKEN` (`GET /rate_limit`, which does not count against the rate limit) and it reaches every project's repository (`GET /repos/<owner/name>`, from the projects table); **`github_token_expiry`**: the expiry date GitHub sends with every answer (`github-authentication-token-expiration`), failing 14 days before it (`TOKEN_WARN_DAYS`). Each tells the founder once, with the fix (a new token with the same settings in `.env`, then a worker restart). Two separate checks, so the founder hears once two weeks ahead and again if the token is actually refused.
- While `GITHUB_TOKEN` is set, `github_login` (the founder's own `gh` sign-in) is skipped: the agents no longer use it, so its expiry would be a false alarm. Without the token nothing changes.
- The token only goes to `api.github.com`, in a header; results keep the status and the date, never the token.
- Operations → Integrations shows them as "GitHub agent token" and "GitHub token expiry".
- No migration, no new dependency, no model call. Tests: `tests/test_integration_health.py` (9 → 15).

## 2026-12-08 — Milestone 6 phase 6.7: hosting evaluated; Milestone 6 closed
- New docs/HOSTING_OPTIONS.md: what could leave the PC and what must stay (Developer agent, Obsidian), and three priced options: keep the PC (free), an always-on mini PC at home (about $220–260 once), a small EU cloud server (Hetzner CX23/CX33, about €5.49–8.49 a month before VAT). Steps for a later move are written down.
- **Founder decision 2026-12-08: keep the PC.** Nothing bought or rented.
- Review fixes (Codex on PRs 65 and 69):
  - With two-step sign-in on, the dashboard cookie is signed with its own `SESSION_SIGNING_KEY` together with the two-step secret (#71). Before, someone who knew only the founder token could build a cookie by hand and skip the code. Remote access was off, so this was never exposed.
  - A used two-step code is claimed in one atomic database step (#71), so two sign-ins with the same code at the same moment can no longer both pass.
  - `watchdog --dry-run` no longer stores integration results, which used to mark new failures as already told.
  - Integration failures first seen after a PostgreSQL repair are now reported.
  - Starting Docker Desktop now has one deadline, including slow `docker info` checks, so the watchdog stays inside its 4-minute limit.
- Milestone 6 (operational readiness) is closed: 6.1 backups checked, repaired and restore-tested; 6.2 encrypted off-site copy (Google Drive); 6.3 integration health and Docker start; 6.4 health history, disk, log rotation; 6.5 security suite and free CI checks; 6.6 remote access prepared (off); 6.7 hosting.

## 2026-12-08 — Milestone 6 phase 6.6: remote access prepared (switched off)
- **Two-step sign-in** (`app/totp.py`, RFC 6238, standard library only): with `FOUNDER_TOTP_SECRET` set, the dashboard sign-in needs the founder token and a 6-digit authenticator code; a code works once (last step kept in the settings row `auth.totp_last`); wrong codes audited without the code and slowed. Public `GET /auth/options` tells the sign-in page whether to ask for the code. `python -m app.totp setup | now`.
- `COOKIE_SECURE=true`: the session cookie is https-only (sign-in and sign-out).
- `REMOTE_ACCESS=true`: every sign-in is refused until two-step sign-in is set up.
- **No raw token through the dashboard**: new `apps/web/proxy.ts` (Next 16 proxy) strips `Authorization` from every `/api` request and marks it `x-aico-via-dashboard`; the API refuses the raw token on that path (cookie only). Checked with a real `next build` / `next start` against an echo server. Direct calls on the PC (127.0.0.1:8010) keep working with the token.
- Guide: new docs/REMOTE_ACCESS.md (Tailscale Serve, private network only, never Funnel; founder steps and PC-session steps; how to switch off). Note: Tailscale's free Personal plan is for non-commercial use, so the plan choice is the founder's.
- All off by default; no new dependency; no migration. Tests: `tests/test_remote_access.py` (8).

## 2026-12-08 — Milestone 6 phase 6.5: security test suite and free security checks on every PR
- New `tests/test_security.py` (20) checks the rules of docs/SECURITY.md across the whole system:
  - a **route sweep**: every API endpoint (60+) refuses a caller without the founder token or session, except `/health`, `/auth/login` and `/auth/logout`; a new endpoint without the check fails the suite by itself;
  - wrong tokens refused; session cookie httpOnly + SameSite=Strict; forged, expired and old-token cookies refused; a wrong sign-in is audited without the guess;
  - every port in the compose files, the API task and the restore-test container is bound to 127.0.0.1;
  - audit redaction of keys and secret-looking values;
  - **committed-secret scan**: every tracked file is checked for API keys, GitHub tokens, AWS keys, Slack tokens and private keys, and no `.env` is tracked;
  - payments refused for every agent even when granted; unknown actions need approval; vault paths stay inside Company-Brain; drill tooling never names the live database.
- **Fixed**: audit redaction now also masks GitHub CLI / OAuth tokens (`gho_`, `ghu_`, `ghs_`, `ghr_`), not only `ghp_` personal tokens.
- New workflow `.github/workflows/security.yml` (free, no token): the security suite, `pip-audit` of the API's locked dependencies and `npm audit` (runtime, high and critical) of the dashboard, on every pull request, on `main` and weekly (Monday 05:17 UTC) so new advisories are caught without a change. First run: no known vulnerabilities in either.

## 2026-12-08 — Agents use a fine-grained GitHub token (plan step C5)
- New setting `GITHUB_TOKEN` (`.env` only, never logged). When set, every `git` call of the Developer flow (`app/gitflow.py`: clone, fetch, push of `agent/*` branches) sends the token to github.com through `GIT_CONFIG_*` environment entries and switches git's credential helpers off; `gh` (draft pull requests) gets `GH_TOKEN`. So the agents can only do what the token allows, and a refused or expired token fails at once instead of falling back to the founder's own login. Without it nothing changes.
- The token is never in a command line, URL or workspace config, and `GITHUB_TOKEN` / `GH_TOKEN` are stripped from Claude Code's environment.
- GitHub page: the git/gh tile says whether the agents use the agent token or the founder's own login (`tools.token` in `GET /connections/github`).
- Checked live (read-only): the token reads the private `ai-company-demo`; with a wrong token git and gh are refused (no fallback).
- Tests: `tests/test_gitflow.py` (+6).

## 2026-12-08 — Milestone 6 phase 6.4: health history, disk space, log rotation
- New `app/ops_history.py`. The watchdog writes one line per run (every 5 minutes) to `logs\health-history.jsonl`: database, API, worker and scheduler up or not, plus free disk space. Kept 30 days (a few hundred KB). A file, not a table, so it keeps working while PostgreSQL is down, and no migration.
- **Uptime** per part over the last 24 hours and 7 days, and the moments something was down, in `GET /ops` → `history` and on the Operations page (**Health history** card, with the last 7 days of self-repairs and the ones that were told to the founder).
- **Daily report** now carries an `ops` line: uptime over the last 24 hours and free disk space.
- **Disk space**: under 5 GB free on the project drive is a `disk.low` alert; the watchdog tells the founder once (again only after it recovered and ran low again).
- **Log rotation while running**: the API, worker and scheduler keep their log open for days, so the roll-over at start (10 MB) was not enough. The watchdog copies a log over 20 MB to `.log.1` (keeps 3) and empties it; the program keeps writing to the same file. A log over 200 MB (rotation not possible, for example locked) shows as `logs.large`.
- No migration, no new dependency, no model call. Tests: `tests/test_ops_history.py` (9).

## 2026-12-08 — Milestone 6 phase 6.3: integration health, Docker Desktop started by the watchdog
- New `app/integration_health.py`: free checks of every outside part the system depends on: Docker, the test sandbox image, the Obsidian vault, GitHub sign-in (`gh auth status`) and reach (`git ls-remote origin`), the Anthropic and OpenAI keys (the free list-models endpoint, only for live providers), Claude Code (`claude --version`, only when live) and Ollama (only when installed). No model call, nothing paid; command output (which can name the account) is never kept, only "worked / did not".
- The **watchdog** runs them every 30 minutes and keeps the result in the settings row `integrations.health`. A check that **starts** failing pops up once, with the fix in plain words (for example "The GitHub sign-in on the PC expired: run `gh auth login`"); it is not repeated every run. Failing again after a recovery is told again.
- **Repair: Docker Desktop.** Its auto-start is off on this PC, so after a reboot or crash the database could not come back by itself. Before restarting PostgreSQL the watchdog now checks `docker info`, starts Docker Desktop if needed and waits up to 150 s. Pop-up only if Docker does not come up (or Docker Desktop is not installed where expected).
- `/ops` → `integrations` (last results, `integration.failed` alerts with the fix, also in the health alerts); Operations shows an **Integrations** card.
- By hand: `uv run python -m app.integration_health` (prints the checks, stores nothing).
- No migration, no new dependency. Tests: `tests/test_integration_health.py` (9).

## 2026-12-08 — Milestone 6 phase 6.2: encrypted off-site copy of the backups
- New `app/offsite.py`: each nightly `backups\aico_<stamp>.dump` is encrypted on the PC (AES-256-GCM, file name bound in, format `AICOENC1` + nonce + ciphertext) and copied to `OFFSITE_DIR` as `aico_<stamp>.dump.enc`. Every copy is decrypted again and compared before it counts; a copy that does not read back is removed. The folder keeps the newest 30 nights; a night that fell out is not copied again. The key is only in `.env` (`OFFSITE_KEY`); `/ops` never shows it.
- **Off by default**: nothing happens until both `OFFSITE_DIR` and `OFFSITE_KEY` are set (setup: docs/MILESTONE_6_PLAN.md, "Switching on the off-site copy").
- The **watchdog** copies the newest backup when it has no copy yet (at most every 3 h; pop-up only when copying fails, for example the drive is unplugged or signed out).
- The **monthly restore test** now tests the newest off-site copy when the copy is set up (decrypted to a temp file, then the same throwaway-container restore). That proves the copy you would use after losing the PC, and that the key works.
- `/ops` → `backups.offsite`: `off`, `ok`, `behind` (alert `offsite.behind`) or `unreachable` (alert `offsite.unreachable`). The Backups card on Operations shows it. The `backups` section now shows even when the job queue is not installed.
- CLI: `uv run python -m app.offsite make-key | status | sync | decrypt --file <x.dump.enc> --out <x.dump>`.
- **New dependency** `cryptography` (free, open source; `uv sync` on the PC downloads it). No migration, no model call, nothing paid.
- Tests: `tests/test_offsite.py` (16), `tests/test_backups.py` (+1).


## 2026-12-08 — Milestone 6 phase 6.1: backups checked, repaired and restore-tested automatically
- **Backup health** (`app/backups.py`, $0, read-only): the newest `backups\aico_*.dump` decides: `ok`, `stale` (older than 26 h), `missing` or `too_small` (under 1 KB). `GET /ops` returns it under `backups` and adds `backup.stale` / `backup.missing` / `backup.too_small` to the health alerts. Operations shows a new **Backups** card. Folder: `BACKUP_DIR` (default `<project>\backups`).
- **Watchdog repairs a missed backup**: a missing, stale or too-small backup makes the watchdog run `infra\backup.ps1` itself (at most once an hour; a failed try counts, so no pop-up every 5 minutes). It pops up only when the backup fails or leaves no good file.
- **Automatic monthly restore test**: when the last passing test is older than 30 days (or there was none), the watchdog queues one `backup.restore_test` job for the worker (at most once a day, same key per day). The worker restores the newest backup into a throwaway `pgvector/pgvector:pg16` container (`aico-restore-test`, 127.0.0.1:5545, random password never saved; never the live `ai-company-postgres`), checks that every table listed in the backup came back, that `agents` and `audit_log` hold rows and that the migration version matches the live database, then removes the container. The result is kept in the settings row `backup.restore_test` (with the last passing time) and audited (`backup.restore_tested` / `backup.restore_failed`). A failed test is told to the founder once (pop-up) and shows as `restore_test.failed`; a test more than a week overdue shows as `restore_test.overdue`. By hand: `uv run python -m app.backups restore-test [--file aico_<stamp>.dump]`, status: `uv run python -m app.backups status`.
- **Fixed**: the watchdog crashed exactly when PostgreSQL was down (a variable was only set when the database answered), so it could not repair PostgreSQL. It now repairs it.
- Worker default kinds now include `backup.restore_test` (add it to `WORKER_KINDS` if the PC's `.env` sets it). **No migration**, no model call, no new install (the restore test uses the PostgreSQL image the live database already runs).
- Live rollout (local PC session): pull `main`, restart worker, API and watchdog tasks (watchdog picks up the code on its next run). The first restore test is queued by the watchdog within 5 minutes of the worker restart.
- Tests: `tests/test_backups.py` (26). Checked against a real PostgreSQL 16 + pgvector: a real `pg_dump -Fc` of a migrated, seeded database restored and passed (15/15 tables, revision 0007).

## 2026-12-08 — Phase 5.6 follow-up: more evidence, single decisions, department search, never twice
- **Stuck requests are evidence**: a request that got stuck for a reason no failed step or QA review shows (a spend cap or a model provider stopped a step, the step limit, a plan that could not be made) now counts in the weekly lessons of the department whose step it was. The line says what the founder did about the escalation (retried or closed it, with the note) and how the request stands now. Follow-up reviews parked on purpose (phase 5.5) do not count.
- **Single founder decisions**: a founder decision with a written reason (allow or refuse an action, retry or close a stuck request) becomes one proposed decision note, at most 5 per run. Rejections already grouped in a "founder declined 'x' N times" note are not proposed again on their own.
- **Department search**: the department layer now holds the 3 decisions and lessons of the agent's own department most relevant to the step (the same hybrid search, only over that department's notes; by meaning without the vector index, so a small department is never crowded out). It shares the existing 14,000-character limit with long-term memory (at most 6,000 for the department) instead of adding up to 6,000 on top. Without a query it still shows the latest notes.
- **Never the same evidence twice**: each proposal records its sources (task, approval or audit ids) in `lessons.proposed`, and later runs leave them out, whatever the founder did with the proposal. A manual run mid-week no longer hides the rest of the week from Friday's run (that note is titled "..., part 2"), and the next week's overlapping window does not repeat it.
- The agent prompt now names the department memory layer, and the mock Research agent may cite a department note.
- No migration, no model call, no change to the API shape (`POST /lessons/weekly` also returns `left_for_next_run`).
- Not in this change (a later option): founder tools for departments: `GET /brain/search?department=`, and a department on `POST /knowledge` and `POST /brain/notes`.
- Tests: `tests/test_departments.py` (8 → 15).

## 2026-12-08 — Phase 5.5 follow-up: merge watch and free merge checklist
- **Merge watch** (`app/merge_review.py`, run by the scheduler every tick): while the `pr.merged` rule is on, `git fetch origin main` in `EVENTS_REPO_DIR` (default: the project folder) at most every `EVENTS_GIT_INTERVAL_S` (300 s), then one `pr.merged` event per new first-parent merge commit whose message names a pull request (at most 20 per look). Before, `pr.merged` only arrived by hand. Fetch only: never pulls, checks out or changes files; no token needed for the public repository. Switching the rule on only takes a baseline (no replay); switching it off forgets it; paused: it does not look, so nothing is missed. A git or network problem is logged and never stops the schedules or the vault watcher. State: one settings row `events.merge_watch`, **no migration**.
- **Merge checklist** (no model, $0): when the event carries the merge commit, `review.followup` first diffs the merge against its first parent and checks it for a migration, dependency changes, the job contract, safety code (policy, budget, pricing, pause), `.env.example`, a secret-looking file and code changed without tests. Always audited as `review.merged`; with findings also `review.flagged`, shown under **System alerts** on Approvals until acknowledged. A checklist problem is audited (`review.checklist_failed`) and never stops the follow-up, which is filed and parked as before.
- Tests: `tests/test_merge_watch.py` (17, including a real git origin with a merge commit).

## 2026-12-08 — Milestone 5 phase 5.8: token usage per model, model configuration, memory activity
- **Analytics → Token usage by model**: calls, tokens in and out, cache read and write, which agents used the model, and estimated cost, for the chosen window (`api_usage.by_model` in `GET /analytics`).
- **Analytics → Model routing**: how often the 5.7 router picked a cheap or private route (or fell back to the default) and why, with the latest decisions (`routing` in `GET /analytics`, counted from `model.routed`).
- **Analytics → Memory activity**: notes written, lessons proposed, approvals (a proposal approved or a note made verified), rejections or refusals, other status changes (such as a downgrade), vault syncs and failures per day, plus the latest entries with a short summary (new `GET /analytics/memory?days=&limit=`, read from the `brain.*`, `knowledge.*` and `lessons.proposed` audit entries; nothing new is stored).
- **AI Agents**: each card for an agent that calls a model directly shows its cheap and private routes and its last routing decision, and the founder can edit the routes there (same `PUT /agents/{key}/routes` rules: priced models only; `local` only for private and unused until installed; tool runners keep their own model).
- Read-only additions, **no migration**, no model calls ($0).
- Tests: `tests/test_usage_memory.py` (4).

## 2026-12-07 — Milestone 5 phase 5.7: model routing by complexity, cost and privacy
- New `app/routing.py`: each agent keeps its own model (the default route). The founder may add a **cheap** route and a **private** route per agent with `PUT /agents/{key}/routes`. `GET /agents/{key}/routes` shows them and the latest decisions. They are kept in one settings row, so there is **no migration**.
- Before each model call the orchestrator picks a route, checking these in order:
  - **privacy**: a `[private]` mark or personal-data words send the call to the private route, or it stays on the default and the decision says so;
  - **cost**: when today's spend is at or above 80% of the daily cap, the call goes cheap;
  - **complexity**: reviews and short steps with no code or build work go cheap. Planning is never routed for being short.
- With no routes set, nothing changes. A route is used only if its provider is switched on (LIVE_PROVIDERS) and its model has a price, so the caps always apply. A `local` private route can be saved but is not used until a local model is installed with the founder's approval.
- Every non-default choice is audited as `model.routed` with its reason. Operations shows each agent's model and routes.
- Review fixes: the privacy check also reads what is actually sent (earlier results, memory, the reviewed work); a private call that has no usable private route is recorded too; tool runners (the Developer's Claude Code) are never rerouted, and routes for them are refused.
- Tests: `tests/test_routing.py` (10).

## 2026-12-07 — Milestone 5 phase 5.6: department memory and weekly proposed lessons
- **Department layer**: decisions, lessons and agent proposals now carry a `dept:<name>` tag (the agent's department; it is kept in the note's front matter, so **no migration**). Each agent's context gets a new memory layer with its own department's 3 latest decisions and lessons (verified or assumption, never unapproved proposals), between working memory and long-term search. `GET /knowledge?department=` filters, and `GET /knowledge/departments` counts. The Knowledge page has a department filter.
- **Weekly proposals** (`app/lessons.py`, job `lessons.weekly`, new schedule `weekly-lessons` Fridays 18:00 Europe/Rome, **off** by default; or `POST /lessons/weekly` / the button on the Knowledge page). It looks at the last 7 days. A department with at least 2 QA reworks or failed steps gets one proposed lesson note with the evidence. An action the founder declined at least twice gets one proposed decision note. Both go to Proposals/ with a memory approval: approve makes them verified, reject moves them to Proposals/Rejected. There is no model call ($0), nothing is written as verified, and a second run in the same week proposes nothing new.
- Worker default kinds now include `lessons.weekly` (add it to `WORKER_KINDS` if the PC's `.env` sets it).
- Review fixes: the department filter runs before the limit; a long department note stays searchable past its excerpt; a rejected weekly proposal is not proposed again that week (kept in the audit log as `lessons.proposed`).
- Tests: `tests/test_departments.py` (7); the default-schedules test now lists `weekly-lessons`.

## 2026-12-07 — Milestone 5 phase 5.5: event-driven workflows
- New `app/events.py`: an event can now start a job besides cron schedules, through the same durable queue. The idempotency key is `event:<type>:<id>`, so the same event sent twice gives one job.
- `vault.changed` → `brain.sync`: the scheduler looks at the vault every tick. Once notes changed since the last sync and nobody has touched them for 2 minutes, it queues one sync for that set of edits. New, imported, renamed and deleted notes count whatever their file time. In Docker the scheduler now mounts the vault read-only (`infra/milestone5/compose.yml`).
- `pr.merged` → `review.followup` (new $0 worker job): files one read-only follow-up review request for the merged PR and parks it as an escalation on Approvals without planning it. **Retry** plans it (one planning call), then it waits for the plan review. **Close request** drops it. Nothing is spent until the founder says so, and a retried job finds and finishes the same request. Sent with `POST /events/incoming` (`{"type": "pr.merged", "id": "<number>", "payload": {"title": ...}}`) or `uv run python -m app.cli pr-merged <number> "<title>"`.
- Every rule is **off** until the founder switches it on: `GET /events/rules`, `PUT /events/rules/{type}`, and an **Event rules** card on Operations. One settings row (`event_rules`), **no migration**. Events are refused while the system is paused, and payloads with a secret-looking string anywhere in them are refused. Everything is audited (`event.received`, `event.rule_changed`, `review.followup_filed`).
- Worker default kinds now include `review.followup`. If the PC's `.env` sets `WORKER_KINDS`, add it there too. API, worker and scheduler need a restart to pick this up.
- Tests: `tests/test_events.py` (11).

## 2026-12-07 — Scheduled tasks: output reaches the logs; watchdog repair loop fixed
- `infra/milestone5/run-service.ps1`: each process now writes straight into `logs\<name>.log` through cmd.exe's own redirection (`PYTHONUNBUFFERED=1`, `PYTHONIOENCODING=utf-8`). Before, `& $exe @argv *>> $log` under `$ErrorActionPreference = 'Stop'` turned the program's first stderr line into a terminating error in Windows PowerShell 5.1: nothing reached the logs, the runner ended and the program kept writing to a pipe nobody read. On the PC the API task then stopped answering (18:42–18:59) and the worker stopped sending heartbeats.
- `app/watchdog.py`: a `worker.stale` alert no longer restarts the worker while another worker is alive (the alert is then the leftover entry of a replaced worker, stale for up to 15 minutes; restarting only added one more, so the watchdog repaired the worker every run and escalated). The entry outlives the 10-minute startup grace of PR #46, so this is still needed with it.
- Tests: `tests/test_watchdog.py` (+5).

## 2026-12-07 — Milestone 5 phase 5.4: escalations to the founder
- A blocked request (failed step, refused action, expired approval, budget or step limit) now raises one pending `escalation` item on the Approvals page (`risk: info`, 30-day expiry, audited `escalation.raised`). One per request: a second block while it is open only updates the reason. **No migration** (uses the approvals table).
- Deciding it: **Retry** (approve) resumes the request like `POST /tasks/{id}/resume`; **Close request** (reject) marks it failed ("Closed by the founder", audited `request.closed`). Resuming from the Task Manager closes the open item. An expired escalation never fails the request; it stays blocked and can still be resumed.
- System side: `GET /escalations/system` lists failed or repeated self-repairs (`watchdog.escalated`) and health alerts (`health.alert`) from the last 7 days; `POST /escalations/system/{audit_id}/acknowledge` hides one (settings row `escalations_acknowledged`, audited `escalation.acknowledged`; the audit log keeps everything). Shown as a **System alerts** card on the Approvals page.
- Reliability test kept valid: its driver decides only action approvals (never escalations), and its check ignores escalation items, so blocked variants still end blocked.
- Closing a request also withdraws its other pending action approvals, and a late rejection never reopens a closed request. Acknowledged alerts are filtered before the list limit. The sidebar badge counts new escalations.
- Tests: `tests/test_escalations.py` (10); `test_approval_expires` and `test_payment_is_always_refused` now expect the escalation item (still never a payment approval).

## 2026-12-07 — Talk time: Claude and ChatGPT hold a conversation (PR #34)
- New `app/conversation.py`: the founder gives a topic and Claude and ChatGPT take turns (2–12, default 6), each answering the transcript so far. Stops when both say done, at the turn limit or at the first error, keeping the turns it has.
- `POST /conversations`, `GET /conversations` (history from the audit log, `conversation.held`), CLI `uv run python -m app.cli talk "<topic>" [turns]`.
- Spend: mock mode or a provider not in `LIVE_PROVIDERS` gives free placeholder turns. Live turns use the queue workers' `ReservingMeter`: the worst-case cost is reserved and committed under the shared budget lock before each call and replaced by the real cost after, so conversations and workers running at once never cross the daily or monthly cap together. A failed call frees its reservation. The whole conversation also stays under the per-request cap. Usage rows `talk-claude` / `talk-chatgpt`.
- Works with phase 5.3: Claude speaks for the Research agent and ChatGPT for the Strategy agent. A global pause or either agent paused means no conversation (409), and that agent's own model is the default model. The pauses are checked again before every turn from a fresh session, so a pause or emergency stop mid-conversation stops it before the next paid call.
- Refused for secret-looking topics and models with no price. Runs inside the API request (not a queue job), so a long live conversation takes a minute or more.
- Tests: `tests/test_conversation.py` (16, including the CLI, the budget reservation and pausing mid-conversation).

## 2026-12-07 — Docs brought up to date; schedules show their last run
- NEXT_SESSION_HANDOFF, MILESTONE_5_PLAN, PROJECT_STATUS: go-live and the 24-hour test marked done, the founder's decisions of 2026-12-07 recorded (Claude merges PRs; M6 = operational readiness, Shopify = M7; scheduled tasks + watchdog; `daily-report` on; phases one at a time), exact next steps. DEVELOPMENT_ROADMAP and CURRENT_STATUS marked historical.
- Fixed: the Operations page showed "never" as the last run of every schedule. The scheduler now records each enqueued occurrence (`ScheduleStore.mark_run`); a failure there never blocks the job.

## 2026-12-07 — Reboot-proof processes and self-repair (plan steps C1 and C3)
- `infra/milestone5/install-tasks.ps1`: API, worker and scheduler as Windows scheduled tasks (at log-on, hidden, restart 1 min after a crash, no time limit, one copy each), optional dashboard task, `-WhatIf` and `-Uninstall`. `run-service.ps1` runs each one with its log in `logs\` (git-ignored).
- New `app.watchdog` (task every 5 minutes): restarts PostgreSQL, the API, the worker or the scheduler when they are down or hung (`worker.stale`, `worker.none`, `job.held_too_long`), audits every repair, and notifies the founder (Windows pop-up, `watchdog.escalated`) only when a repair fails, does not take, or repeats more than 3 times in an hour (then it holds off 30 minutes). Repair history in `logs/watchdog-state.json`, so it works with PostgreSQL down. `--dry-run` changes nothing.
- Tests: `tests/test_watchdog.py` (15).

## 2026-12-07 — Milestone 5 phase 5.3: per-agent pause and agent tool permissions (branch `claude/project-thread-csj77y`)
- Per-agent pause: `POST /agents/{key}/pause` (`{"paused": bool, "reason": str}`), founder only, audited (`agent.paused` / `agent.resumed`). Kept in one settings row (`agent_pauses`), so **no migration**. A paused agent starts no new step and gets no model call; a step it is already running finishes. Other agents keep working; a request waits (not blocked) where it needs the paused agent; a paused Director leaves new requests unplanned. Resuming continues the waiting requests (in queue mode: new `request.run` jobs). The global pause still wins.
- Tool permissions: the Developer's runner (Claude Code) now checks the agent's allowed actions for the tools it uses on its own: no `write_file` = the step is refused before any model call (`policy.denied`, action `runner_tools`, request blocked); no `run_tests` = tests not run, with a note; no `push_remote` = work stays on the local agent branch, nothing pushed, no PR. Planned step actions were already checked (`policy.evaluate`).
- `PUT /agents/{key}/permissions` (`{"actions": [...]}`): founder only, audited (`agent.permissions_changed`); unknown action types refused; `payment` can never be granted.
- `GET /ops` lists every agent with pause state and allowed actions (thread and queue mode). Operations page: new **Agents** card with Pause / Resume and a permission editor.
- Tests: `tests/test_agent_controls.py` (8), queue-mode test in `tests/test_m5_integration.py`, runner test in `tests/test_gitflow.py`. Full suite on SQLite (Linux): 364 passed, 16 skipped (PostgreSQL-only). Dashboard typecheck and build pass; Operations page checked in a browser against a throwaway preview (SQLite, mock agents).

## 2026-12-06 — Health check catches a hung step; flaky heartbeat tests fixed (branch `m5-health-held-jobs`, draft PR)
- Review of #25 found that its long-step fix (the lease thread also reports the worker alive) hid a step that never ends: the job stayed leased and the worker looked alive, so no alert fired. New alert `job.held_too_long`: one worker has held a job longer than `job_max_leased_s` (default 2700 s, `--job-max-leased-s`) since claiming it; heartbeats do not reset it; raised even while paused.
- Migration 0007: `jobs.leased_at` (one nullable column), set at claim and cleared with the lease. `stats()` reports `oldest_leased_s` (real and in-memory queue).
- Fixed flaky tests `test_heartbeat_thread_keeps_a_long_step_alive` and `test_long_step_keeps_the_liveness_heartbeat_fresh` (failed about 1 run in 4 on PostgreSQL on Windows): the fake clock moved 50 s on a timer, so a slow heartbeat thread let the 300 s lease expire. The clock now moves only after each observed renewal (`worker_helpers.wait_for`).
- Operations page: replaced workers are shown as "gone: replaced" (grey, not an alert); the Running tile shows how long the longest job has been held and turns red past 45 minutes.
- Queue fallback on a database that is not migrated: one check (`app.job_queue.schema_problem`: tables from 0006, `jobs.leased_at` from 0007) now used by `/ops`, the worker and the scheduler. Before, the scheduler crashed with a traceback and the worker failed on every loop; now each exits with code 2 and says "run `uv run alembic upgrade head`"; `/ops` reports what is missing (also for a database with 0006 but not 0007) and the emergency stop still pauses.
- New `tests/test_queue_not_migrated.py` runs that fallback on real databases left at 0005 and at 0006 (SQLite and PostgreSQL). It replaces `test_entry_points_exit_cleanly_without_the_queue`, which only ran when the `app.job_queue` module was missing and so was always skipped: the full suite now runs with **no skips** on PostgreSQL.

## 2026-12-06 — 24-hour reliability test tooling (branch `claude/project-thread-e1nvqb`, PR #25)
- New: `python -m app.reliability prepare|run|check` and `infra/milestone5/reliability-24h.ps1` (docs/RELIABILITY_TEST_24H.md). Runs against a separate `aico_reliability` database only, mock agents only ($0): load every 15 minutes, scheduled faults (worker kills, API / scheduler / PostgreSQL restarts, pause, emergency stop, second worker and scheduler, idle window), samples every minute, and a checker that prints PASS/FAIL per criterion.
- Fixed: a killed worker left a `worker.stale` alert forever (heartbeats were never removed). A clean stop now removes the heartbeat; the health check lists a heartbeat older than `worker_gone_s` (15 min) as `gone` while another worker is alive.
- Fixed: the worker's liveness heartbeat was only written between jobs, so a step longer than 3 minutes raised a false `worker.stale`. The lease thread now refreshes it.
- New mock directive `[mock:slow:<seconds>]`; workers and the scheduler stop cleanly on Ctrl+Break (Windows).

## 2026-12-06 — #22 merged; Milestone 5 restart acceptance test (branch `m5-restart-acceptance`, draft PR)
- #22 merged into `main` (`3164769`) by Claude Code under the founder's one-time conditions: fresh throwaway `aico_test` with `REQUIRE_POSTGRES_TESTS=1`: 303 passed, 0 failed, 1 expected skip; GitHub CI green; review clean (founder-only auth on every route except login, logout and health; lease updates guarded by token and expiry; emergency stop pauses first, then cancels queued jobs race-safely; queue mode only enqueues; no secrets in tree or history).
- New `tests/test_m5_restart_acceptance.py`: real queue, mock models through the real spend meter, the real Developer path against a local bare git repository (Claude Code CLI, `gh`, Docker faked). A worker is killed in the QA step after the Developer opened its draft PR; a new worker takes over. Six recorded PASS/FAIL lines: resume where it stopped, spend counted once, pause holds and resume works, QA result recorded, exactly one draft PR, emergency stop holds everything. Results in docs/M5_RESTART_ACCEPTANCE.md.

## 2026-12-05 — Milestone 5 consolidated in draft PR #22 (founder decision)
- The founder chose one review branch: #22 (`codex/milestone-5-consolidated`) = #19 + #20 + #21. #13–#16 and #19–#21 closed; branches kept.
- From #20: Codex's checks from #17 (operational entry points end to end; expired-lease recovery and two worker processes racing for one job on PostgreSQL), `REQUIRE_POSTGRES_TESTS` guard, GitHub Actions run of the API suite on PostgreSQL 16 + pgvector.
- From #21: cancelling from Operations is one conditional update (`SqlJobQueue.cancel_queued`), so a job a worker claimed a moment earlier keeps its lease instead of being cut off.
- CI on #22: 303 passed, 1 skipped (PostgreSQL 16 + pgvector).

## 2026-12-05 — Milestone 5 integration (branch `milestone-5-ops-integration`, draft PR)
- Consolidation checkpoint: Milestones 3–4 verified against the directive (docs/PROJECT_STATUS.md); `main` at `828baa0`: SQLite 145 passed + 1 skipped, PostgreSQL 146/146.
- Lanes 1–3 (draft PRs #13, #14, #15) merged into one branch on top of `main`; only the changelog conflicted (all entries kept).
- Wiring: `app.job_queue.build_queue` / `build_schedule_source` / `default_queue` / `ensure_default_schedules` (defaults created disabled). `RUN_MODE=thread|queue` (default `thread`, unchanged): in queue mode the API enqueues a durable `request.run` job for every submit, approval, resume, Start or unpause.
- Worker: also runs the $0 maintenance jobs `brain.sync` and `report.daily` (`app/worker_runtime/system_jobs.py`), records a heartbeat every loop, defaults `WORKER_QUEUE_FACTORY=app.job_queue:default_queue`.
- API: `GET /ops`, `POST /ops/schedules/{key}`, `POST /ops/jobs/{id}/cancel` (queued only), `POST /ops/emergency-stop` (pause + cancel queued; running jobs finish their step). Founder-only, audited.
- Command Center: new Operations page (overview, health alerts, emergency stop with confirmation, workers, schedules, recent jobs). Checked in a browser against a throwaway preview (scratch SQLite, mock agents, in-process worker, ports 8021/3021): schedule switch, emergency stop, live refresh, cancel, resume.
- Fixed: the worker renewed its lease with a write right before committing a step; on SQLite that waited on the step's own lock (5 s stall and an error per step). Now a read-only `SqlJobQueue.lease_held` check. Fixed: lane 3 subprocess tests on Windows (missing `SYSTEMROOT`).
- 15 new tests in `tests/test_m5_integration.py` (real queue, mock agents, $0): end-to-end four-agent run through the queue, kill mid-step + restart without redoing work, approvals not bypassable, budget stop without retry, emergency stop, cancel rules, schedules, maintenance jobs, heartbeats, `/ops` without migration 0006.
- Docs: MILESTONE_5_PLAN (rewritten with status and phases 5.2–5.8), PROJECT_STATUS (new), NEXT_SESSION_HANDOFF (new).

## 2026-12-05 — Milestone 5 lane 2: worker runtime (branch `milestone-5-worker-runtime`, draft PR)
- New standalone worker `python -m app.worker_runtime` (`services/api/app/worker_runtime/`, docs/WORKER_RUNTIME.md): claims `request.run` jobs from the JobQueue, runs them through the unchanged Orchestrator, renews its lease with a heartbeat, and completes or fails the job. A lost lease (`StaleLease`) stops the worker without writing results. Not wired in yet: `runner.py` and the API are unchanged.
- Pause: no job is claimed while paused; a running job finishes its current step, then is requeued (default) or cancelled (`WORKER_PAUSE_POLICY`, founder decision).
- Spend caps with several workers: every model call reserves its worst-case cost under a shared lock before it is sent, so workers together can never cross the per-request, daily or monthly cap. Blocked requests (budget, provider account problem, cut-off answer) fail the job without retry.
- One worker per request (lock row in `settings`, no migration). A worker killed mid-step is recovered by the next one; a killed Developer step continues its `agent/*` branch and existing draft PR (no duplicates).
- Tests: 29 new (`tests/test_worker_runtime*.py`, in-memory fake queue, fake models / `gh` / Docker, local git repo). Full suite 155 passed + 1 skipped on SQLite, 156 passed on a throwaway PostgreSQL 16 + pgvector database.
## 2026-12-05 — Milestone 5 lane 3: scheduler, health check, deployment (branch `milestone-5-scheduler-ops`, draft PR)
- **Scheduler** (`services/api/app/job_scheduler/`, `python -m app.job_scheduler`): 5-field cron evaluated in each schedule's time zone (standard library only, no new dependency; daylight-saving gaps skipped, repeated hours fire once). One job per occurrence through `occurrence_key`, so two schedulers give one job. Missed runs after a restart: `run_once` = one catch-up job, `skip` = none (audited). Nothing is queued while the global pause is on, or for disabled schedules. Default schedules (`brain-sync-nightly`, `daily-report`) ship **disabled**. Cursors live in the existing `settings` table: no migration.
- **Health check** (`python -m app.job_scheduler.health`): stale or missing worker heartbeats, stuck / backlogged / growing queue → JSON report, `health.alert` audit event, exit code 1 (2 if the check cannot run). Queue alerts are not raised while paused. Alert destination is pluggable; push / email is a founder decision.
- **Deployment:** `infra/milestone5/` Compose overlay (api, worker, scheduler, on-demand health; 127.0.0.1 only, read-only non-root containers, no Docker socket) and a scripted restore drill in a throwaway PostgreSQL container (`restore-drill.sh` / `.ps1`). Guide: docs/milestone-5-operations.md.
- Tests: 48 new (`tests/test_job_scheduler*.py`, against in-memory fakes of Lane 1's queue). `job_contract.py` unchanged.
## 2026-12-05 — Milestone 5, lane 1: durable PostgreSQL job queue (branch `milestone-5-postgres-queue`, draft PR)
- New package `services/api/app/job_queue/`: `SqlJobQueue` implements the shared `JobQueue` contract (`app/job_contract.py`, unchanged). Jobs live in PostgreSQL, so nothing is lost when a worker or the API restarts.
- Two workers can never hold a valid lease on the same job: `claim` uses `SELECT ... FOR UPDATE SKIP LOCKED` and hands out a fresh random lease token with an expiry time. `heartbeat`, `complete` and `fail` only work while that token is still the valid one; a worker that was too slow gets `StaleLease` and its result is not written.
- Same idempotency key → the same job (also when two producers race). Future jobs wait until they are due. Failed attempts retry with backoff (the given delay, then double, at most 6 hours) until `max_attempts`, then the job is `failed`. Attempts are stored in the database, so they survive restarts. `cancel` stops a job that has not finished. `recover_expired` puts jobs of crashed workers back in the queue (or marks them failed when no attempts are left). `stats` gives counts per state and how long the oldest due job has been waiting.
- `ScheduleStore` for the `schedules` table: schedules start switched off; re-declaring a schedule in code never switches the founder's choice on or off. Remembers the last occurrence the scheduler queued (for lane 3's missed-run policy).
- `app/job_queue/fake.py`: in-memory queue, schedule store and hand-moved clock for the worker and scheduler lanes' tests. The same tests run against the real queue and the fake, so they behave alike.
- Migration **0006** (the only Milestone 5 migration) adds the `jobs` and `schedules` tables and touches nothing else. Not applied to the live database yet (founder).
- Tests: 61 new (`tests/test_job_queue*.py`). SQLite 180 passed + 8 skipped (the PostgreSQL-only ones); a throwaway PostgreSQL 16 + pgvector in the cloud workspace: 188 passed, including threaded claim races, a crash-and-reclaim run and migration 0006 on a fresh and an existing database.
## 2026-12-05 — Workflow editing (branch `milestone-4-workflow-editing`)
- **Review the plan first:** new checkbox on the Command Center (`review_plan` on `POST /requests`). The request waits as `plan_review` after the Director plans; nothing runs until the founder presses Start (`POST /tasks/{id}/start`).
- **Edit the plan:** `GET` / `PUT /tasks/{id}/plan` and a plan card under the Workflow Engine graph. Steps that have not started can be changed, added or removed; started, finished, retried and approval-waiting steps are locked. Approval gates come only from the Director. Validated (agents, dependencies, circles, keys, reviews) and applied only to steps still untouched, so a step that starts meanwhile makes the save fail instead of being overwritten.
- Audited: `plan.ready_for_review`, `plan.edited`, `plan.started`. Task Manager: "Plan to review" filter and banner.
- 10 new tests (`tests/test_plan_edit.py`). SQLite 144 passed + 1 skipped; PostgreSQL (`aico_test`) plan and connection tests 18 passed. Checked in the browser against the mock preview (test database, mock agents).

## 2026-12-05 — Command Center: Obsidian, GitHub and MCP pages (branch `milestone-4-integration-pages`)
- Three new read-only API endpoints (`app/connections.py`): `GET /connections/obsidian`, `/connections/github`, `/connections/tools`. They read the vault folder, the database and settings only: no call to GitHub or any other outside service, nothing written, no key values (only "set" / "not set"), and only the vault folder's name, not its full path.
- **Obsidian page:** notes per folder; new, edited and deleted notes since the last sync; last sync; proposals waiting; recently changed notes; sync history; Sync now (the sync card is now shared with the Knowledge Base page).
- **GitHub page:** the Developer agent's draft pull requests, each once, with branch, base, request, step and QA's latest verdict; projects and repositories; git / gh found on this PC; the push and merge rules the code enforces. Only `https://github.com/` links are clickable.
- **MCP page:** each agent's tool, model, connection state and allowed actions with risk; connections and whether their key is set; checks on this PC; no MCP server connected to agents (on purpose).
- The menu has no "soon" items left; the placeholder component was removed.
- Found and fixed during the browser check: a note the system wrote itself after a sync was counted as "edited in Obsidian". 8 new tests (`tests/test_connections.py`). 134 passed + 1 skipped; dashboard typecheck and production build pass; checked in a browser against a throwaway preview (mock agents, test database, scratchpad vault) on separate ports, so the running dashboard and API were not touched.

## 2026-12-05 — PR #4 follow-ups (branch `fix/pr4-followups`)
Found while checking the merged PR #4 on the founder's PC.
- Tests: every test now runs with mock agents (set once in `tests/conftest.py`). PR #5 fixed the one test that read `MODEL_MODE=live` from `.env` (`test_at_most_two_proposals_per_step`); this makes the whole suite independent of `.env`, so a future test cannot hit the same problem. Tests could never spend money (no keys, $0 caps). After merging `main`: 125 passed + 1 skipped with `MODEL_MODE=live` in `.env`.
- Workflow page: the mouse wheel scrolls the page instead of zooming the graph (zoom with the +/- buttons or a pinch). The canvas height follows the drawn graph, so there is no empty band. The zoom buttons sit in a row under the graph instead of covering a step. Checked in a browser against a throwaway preview (mock agents, test database): a request with a QA rework round and an approval-gated deploy.

## 2026-12-05 — Section C with the founder: merges, PC run, first cited end-to-end request
- PRs #2, #3, #4 merged into `main` (merge commits, private no-reply address). PR #5 fixed a test that read `MODEL_MODE` from the PC's `.env`.
- On the PC (`infra\after-merge.cmd`): backup, migration 0005, index rebuilt with the local model (17 docs, 152 sections), SQLite 123 passed + 1 skipped, PostgreSQL 124 passed, dashboard build passed. A second sync reported everything unchanged.
- Requests #1, #14 and #23 accepted by the founder: three Decision notes written to `Company-Brain/Decisions/`. `Company-Brain` opened as its own Obsidian vault (the Tressair vault untouched).
- Weekly review confirmed: Mondays 09:00 Europe/Rome (scheduled task, read-only report). See DECISION_LOG.
- **First real end-to-end request with citations (#26, $0.28):** Director (GPT-6.2 Sol) planned Research → QA. Research cited anchors, flagged what it could not verify and proposed one memory note (waiting in `Proposals/`). QA checked every citation and failed all three rounds, so the request was blocked. QA was right about what it was shown: the citation lookup gave QA only the **first** search piece of a long section, cut to 1,200 characters, while Research had quoted later pieces with the same anchor.
- **Third real run (#40, $0.19): QA PASS.** Research cited every statement, kept unverified points apart and flagged an assumption; QA failed round 1 for real reasons (an unresolvable citation, two documented facts left out) and passed round 2. The request waits for the founder's acceptance. Total for the three runs: $0.72 (cap $1 per request, $5 per day).
- **Fixed (third fix):** `[source: request #<id>]` (earlier requests from working memory) now resolves for QA to the same report text the agent saw, labelled VERIFIED once the founder accepted that request, otherwise ASSUMPTION. Working-memory items now carry that label too. 1 new test (fails on the old code).
- **Second real run (#33, $0.25):** QA now saw whole sections, but Research still saw only one search piece per section, so QA failed the brief for facts Research was never shown (blocked after 3 rounds again).
- **Fixed (second fix):** long-term memory items now carry the whole section behind each anchor (one item per anchor, up to 4,000 characters, 14,000 in total), the same text QA receives for a citation. Founder rules go up to 4,000 characters for the same reason. 1 new test (fails on the old code).
- **Fixed:** QA now gets the whole cited section (all pieces with that heading, at most 4,000 characters each, 16,000 in total, shortened excerpts marked `cut`); the review prompt's limit was raised from 30,000 to 45,000 characters so citations are never cut off after a long result. 2 new tests reproduce the problem (they fail on the old code).

## 2026-12-05 — Milestone 3 hardening (overnight run, branch `milestone-3-hardening`, draft PR #4)
Section B of docs/CHATGPT_REVIEW_2026-12-05.md, worked through in order. Nothing merged; the founder reviews.
- **B1 Stack audit** (docs/STACK_AUDIT.md): LiteLLM, LangGraph, Qdrant, Redis, MinIO and Langfuse are not installed, configured or used anywhere. Starting commit `50dbf1e`; 77 passed + 1 skipped on SQLite, 78/78 on a throwaway PostgreSQL 16 + pgvector database.
- **B2 Sync robustness:** every knowledge doc stores a content hash (migration 0005, `content_hash`). An unchanged sync embeds nothing and creates no duplicates; an edit re-embeds only that note; a moved / renamed note keeps its entry under the new path; a deleted note is removed. The whole vault is read before anything changes: a missing folder, an unreadable note, a suddenly empty vault or a crash while embedding keeps the last valid index (audit `brain.sync_failed`, API 409, CLI exit 1). New `GET /brain/status` and CLI `brain-status` (index size, labels, which model built the index, `reindex_needed`). Backup and rebuild steps in docs/MEMORY_ARCHITECTURE.md. 12 new tests (`tests/test_sync.py`).
- **B3 Hybrid search:** `brain.hybrid_search` combines exact lookup of identifiers (`#23`, `protect-main`, `agent/req-23-implement`, file names, backticked names; whole tokens only) with semantic search, or keywords when the model is unavailable. Bounded (≤ 20 results, ≤ 2 per doc). Used by `GET /brain/search` (results now say `match` and `matched`; no more 503 without the model) and by the long-term memory layer. 10 new tests (`tests/test_hybrid.py`).
- **B4 Citations:** every search hit and long-term memory item carries an anchor (`source#heading`: vault path, `docs/…`, `knowledge:<id>`) and its label. Research is told to cite `[source: <anchor>]` after every statement from the knowledge base and to mark assumptions; before QA reviews, the system resolves every citation in the work and in the steps it built on and hands QA the excerpts with labels (`cited_sources`; invented anchors come through as `found: false`). QA is told to FAIL invented or unsupported citations and assumptions presented as fact. 7 new tests (`tests/test_citations.py`).
- **B5 Claim-level labels:** inline `[verified: <source>, <YYYY-MM-DD>]` and `[assumption]` markers inside a note are stored per search section (migration 0005 adds `knowledge_chunks.claims`) and carried in search results, long-term memory items and cited excerpts. A verified marker without source and date, or inside an agent proposal, counts as an assumption. The note-level label stays the default. Existing notes need `reindex` once. 5 new tests (`tests/test_claims.py`).
- **B6 Agents propose memory, the founder approves:** work results may include up to 2 `proposed_notes`. Each lands in `Company-Brain/Proposals/` as an assumption with a low-risk `memory_note` approval; the request does not wait. Pending proposals are hidden from agents' memory. Approve → moved to its folder and verified by the founder; reject → moved to `Proposals/Rejected/` and never indexed; expiry → stays an unapproved assumption. A memory-note approval can never clear an action approval on the same step (tested). 8 new tests (`tests/test_proposals.py`).
- **B7 Command Center, second pass:** Knowledge Base page (index status, hybrid search with anchors / labels / claims, docs with Confirm, proposals, Sync now), Analytics page (7 / 30 / 90 days, per-day charts, provider and agent costs, steps, knowledge, failures) and Workflow Engine graph (`GET /workflow/{id}`: real steps, dependencies, review and rework links, timing and events from the audit log; live; read-only). Approvals page shows memory proposals readably. Checked in a browser against a throwaway preview (mock agents, SQLite, temporary vault): no console errors. Backend: 3 new tests (`tests/test_workflow_graph.py`). Frontend: `npm ci`, `npm run typecheck` and `npm run build` pass (the project has no lint script; adding ESLint would need new downloads, so it was left for the founder).
- Founder decision (docs/DECISION_LOG.md): cloud-model prompts keep receiving both labels (verified and assumption, each labelled); no change.

## 2026-12-05 — ChatGPT review handed to Claude Code
- ChatGPT merged three older planning chats with the Claude Code status report. Its answer, plus a comparison with what is already built, is in docs/CHATGPT_REVIEW_2026-12-05.md.
- Most of its Milestone 3 brief already exists. Real gaps (stack audit, sync robustness tests, hybrid search, citations, memory proposals, Command Center second pass) are listed there in order. "Only approved excerpts in cloud prompts" is an open founder decision.

## 2026-12-05 — Step 4 (Command Center), first pass
- Founder approved the dashboard downloads (next, react, react-dom, typescript, tailwindcss, @xyflow/react; 0 known vulnerabilities).
- Backend: requests, approvals, resumes and unpausing now start runs in a background worker (`app/runner.py`), so the API answers straight away. One request runs at a time: two requests can never both pass a spend-cap check and then both spend. A crash is recorded (`run.crashed`) instead of lost.
- Live events: `GET /events` streams every audit-log entry as it is written (server-sent events; reconnects continue from the last event). New `task.started` event, committed before the model call, so the dashboard shows who is working right now.
- Sign-in: `POST /auth/login` checks the founder token once and sets a signed, httpOnly, SameSite=Strict cookie (7 days); `POST /auth/logout`, `GET /auth/me`. Failed sign-ins are audited (without the guess). Changing `FOUNDER_TOKEN` signs every browser out.
- `GET /analytics`: totals counted from the database (agents, requests, steps, QA, execution time, API usage, estimated costs, failures, knowledge, 7-day series).
- Dashboard `apps/web` (Next.js 16, Tailwind 4): dark navy glass design, 13-item menu (6 marked "soon"), mobile drawer, live indicator. Pages: Command Center, Approvals, Task Manager, AI Agents, Projects, Activity Feed, System Settings. The browser only talks to the dashboard; `/api/*` is passed on to the API on 127.0.0.1:8010.
- Browser check against a throwaway preview (mock agents, test database, temporary vault): sign-in → new request → live handoffs → QA PASS → approval → ready for review. Fixed during the check: the 7-day chart drew no bars.
- Tests: 78/78 on PostgreSQL (new `tests/test_command_center.py`: sign-in, tampered / expired cookies, event stream, analytics, background runs, crash recording).
- Next.js telemetry switched off on this PC.

## 2026-12-05 — Step 3 (second brain)
- Founder approved two free downloads. Database moved to `pgvector/pgvector:pg16` (155 MB image): backup → new container on a new volume → restore → all 12 table counts identical, audit triggers present. Old volume `ai-company_pgdata` kept until the founder approves removing it.
- Local embeddings: `fastembed` + `BAAI/bge-small-en-v1.5` (64 MB in `.cache/models`, git-ignored). Text never leaves the PC.
- New `Company-Brain/` vault (Obsidian) with README and templates; `app/brain.py`: write notes (file + database + search index), path check (only inside the vault, never Tressair), credential check, founder edits read back by `brain-sync`.
- Labels: every doc / note is `verified` (founder, test or QA) or `assumption`; agents are told never to present assumptions as facts. Existing docs and founder rules marked verified.
- Three memory layers in every agent's context: short-term (this request), working (latest 3 finished requests of the project), long-term (semantic search; keyword fallback).
- Automatic notes: Decision when the founder accepts a request; Lesson when QA rejected work that was then fixed.
- API: `POST /brain/notes`, `POST /brain/sync`, `GET /brain/search`, `POST /knowledge/{id}/status`. CLI: `brain-sync`, `reindex`. Migration 0004 applied (backup first). `POST /knowledge` notes are standing rules (always given to agents).
- Real check on PostgreSQL: questions worded differently from the docs found the right sections (spend control, backup and recovery, GitHub rules); 0.02 s per search after loading.
- Tests: 67/67 on PostgreSQL (new: vault, labels, sync, search, layers, automatic notes).
- New doc: docs/MEMORY_ARCHITECTURE.md.

## 2026-12-05 — Repository public, `main` protected
- Founder decided to make `Tressair/ai-company-os` public so branch protection works on the free plan.
- History rewritten before publishing: commits now use the GitHub no-reply address; the founder's name, local paths, the n8n instance address and Tressair operational details removed from every commit; no keys found anywhere. Backup of the old history kept locally (`backups/`, not uploaded).
- Ruleset `protect-main`: pull requests only, no force-push, no deletion. From now on, doc and code changes reach `main` only through pull requests the founder merges.

## 2026-12-05 — Step 2 (GitHub) done: first real draft pull request
- Founder chose to keep the main repository private on the free plan (no GitHub branch protection) — docs/DECISION_LOG.md.
- New private sandbox repository `Tressair/ai-company-demo`, linked to new project `demo`.
- Request #23 (slugify tool): Director (GPT-6.2 Sol) planned → Developer (Claude Code) wrote `slugify.py` + tests on branch `agent/req-23-implement` → pushed → first attempt to open the pull request failed (`gh` could not find git; fixed by giving `gh` git's folder) → resumed → 12 tests PASSED in the container → QA PASS → **draft pull request #1** opened. `main` untouched. API cost $0.016.
- Fixed: in a rework round with no new edits, QA now gets every file the branch changed (QA had flagged it could not see the code).
- Tests: 59/59 on PostgreSQL.

## 2026-12-04 — Step 2 (GitHub), part 1: Developer works on branches with draft pull requests
- New `app/gitflow.py`: when a project has a repository, the Developer's workspace is a clone; each request step gets branch `agent/req-<request>-<step>` (rework continues on it); after Claude Code finishes the system commits, pushes only that branch and opens a draft pull request (or reuses the open one). The pull request link is added to the report. Pushing anything but `agent/*` is refused in code; merging stays with the founder.
- Projects: new columns `repo`, `default_branch` (migration 0003, applied after a backup); `PATCH /projects/{key}` to link or unlink a repository (audited).
- git / gh are found even when missing from PATH.
- Tests: 59/59 on PostgreSQL (new: real git against a local stand-in repository, faked `gh`).
- Founder logged in GitHub (account Tressair). Private repository `Tressair/ai-company-os` created in the browser at the founder's request; `main` pushed after a final check for secrets (none).
- Branch protection on `main` refused by GitHub: needs GitHub Pro for private repositories. Open founder decision.

## 2026-12-04 — Isolated test runner; first request passed by all four real agents
- Founder approved the test runner. Downloaded `python:3.12-slim` (official image) and built `aico-testrunner:1` (adds pytest 8.4.2; 209 MB on disk). Recipe: `infra/testrunner/Dockerfile`.
- After every Developer (Claude Code) step, all tests in the workspace run in a container: no network, not root, workspace read-only, 512 MB / 1 CPU / 128 processes, all capabilities dropped, 180 s timeout, container removed. Output goes into the report QA reviews; the summary starts with `[tests PASSED]` / `[tests FAILED]` / `[tests not run]`. Switch: `TESTRUNNER_ENABLED`.
- `POST /tasks/{id}/resume` accepts `redo: [step keys]` to run finished steps again (audited).
- **Milestone reached:** request #14 (csv2md tool) resumed with the last Developer round redone → 49 tests PASSED in the container → QA PASS (only non-blocking notes) → final report → status `review`, waiting for the founder's acceptance. Director: OpenAI GPT-6.2 Sol; Research + QA: Claude Sonnet 5.5; Developer: Claude Code (Pro subscription).
- API spend so far this month: $0.53 of the $40 cap.
- Tests: 55/55 on PostgreSQL.

## 2026-12-04 — Step 1, part 3: first run with all four real agents
- Founder added OpenAI credit. Request #14 (csv2md tool) resumed: **OpenAI Director planned it ($0.006), Claude Research, Claude Code Developer and Claude QA all ran for real.** Code written: `workspaces/os/csv2md.py`, `test_csv2md.py`, `EDGE_CASES.md`.
- Result: blocked after 3 QA rounds. QA was right: (1) it never saw the code, only the developer's description; (2) no one ran the tests — neither Claude Code (no shell, by design) nor QA can execute anything.
- Earlier attempt: Research was cut off at 8,000 output tokens three times (identical retries, $0.27 wasted).
- Fixed: output limits raised (work 16,000, review 8,000 tokens); agents asked to be concise; a cut-off answer is no longer retried.
- Fixed: the developer's report now includes the files it changed in that run (max 16,000 characters), so QA reviews the real code.
- QA instructions: things that cannot be checked in this environment are "Non-blocking" notes, not a reason to FAIL.
- Cost of request #14: $0.40 API (of which $0.27 the cut-off retries); Claude Code used the Pro subscription (list-price equivalent ≈ $3.38 over three rounds — counts against the subscription's usage limits).
- **Open:** an isolated test runner, so code is actually executed before QA (proposal: Docker container without network).

## 2026-12-04 — Step 1, part 2
- Founder logged in the Claude Code CLI (Pro subscription) and added `OPENAI_API_KEY` (OpenAI-side hard limit $5/month).
- **First real Claude Code run verified:** the developer runner created `greet.py` + `test_greet.py` in `workspaces/sandbox` in 19 s ($0 API cost); the generated test passes. It cannot run tests itself (no shell, by design).
- Director switched to OpenAI GPT-6.2 Sol (`PATCH /agents/director`); `LIVE_PROVIDERS=anthropic,openai,claude-code`.
- First OpenAI call refused by OpenAI: "no credits remaining" (the account has no prepaid balance). Nothing charged; request #14 blocked and resumable.
- Fixed: provider account errors (no credit, rejected key, 401/403) now stop the request at once with a clear message instead of being retried.

## 2026-12-04 — Step 1 (first working agents), part 1
- Founder approved the revised plan (docs/CURRENT_STATUS.md) and started step 1.
- Global pause switch: `POST /system/pause` (`{"paused": true, "reason": ...}`), `GET /system`. While paused nothing new starts and no model call is sent; new requests wait; unpausing continues them. Audited.
- Agent models swappable without code: `PATCH /agents/{key}` (provider / model / status, audited; unknown-price models refused; the Director cannot be deactivated). The Director can move to OpenAI as soon as `OPENAI_API_KEY` is in `.env`.
- Claude Code runner: first real run attempted. Fixed: the child process inherited the desktop app's session variables (`CLAUDE_CODE_*`, including a messaging token) — now stripped. **Open:** the stand-alone Claude Code CLI on this PC is not logged in (the desktop app uses its own login); the founder must run `claude auth login` once.

## 2026-12-04 — Second real run: two fixes
- Second real request (restore guide, $0.045) was correctly stopped by the system: the Director gave the writing to the still-simulated Developer and real QA rejected the placeholder three times.
- Fixed: the Director is now told which agents are simulated and must give real work to a real agent.
- Fixed: the knowledge base held only "Founder rules". The project docs (`docs/*.md`, `README.md`) are now loaded into it (`uv run python -m app.cli load-docs`, re-run after editing docs; files that look like they contain a credential are refused). Each agent gets the short notes plus only the doc sections that match its task (max ~9,000 characters), so cost does not grow with the number of docs.
- Tests: 42/42 on PostgreSQL.

## 2026-12-04 — First real run + context fix
- Founder set the caps ($40/month, $5/day, $1/request) and added the Anthropic key; `MODEL_MODE=live`, `LIVE_PROVIDERS=anthropic`.
- First real request (risk checklist): plan → research → QA PASS → final report, total **$0.071** (4 calls). The Anthropic adapter is now verified against the real API.
- Fixed: the next agent only received a one-paragraph summary of earlier steps (the Director had to redo the checklist after a QA "PASS"). Agents now receive the full results of the steps they depend on, and a review step brings along the work it reviewed (max 12,000 characters per step, 24,000 in total).
- Tests: 39/39 on PostgreSQL.

## 2026-12-04 — Phase 2 started: real-model plumbing, no spending yet
- Cost estimate with current Anthropic and OpenAI prices: about $0.21 per request, ~$32/month at 5 requests a day (docs/COSTS.md).
- Spend control: every model call recorded in `model_usage` (migration `0002`, applied to `aico` after a backup); hard monthly / daily / per-request caps checked before each call; caps start at $0, so no real call is possible until the founder sets them. New endpoints `GET/PUT /budget`, `GET /usage`, `POST /tasks/{id}/resume`.
- Live adapters: Anthropic (Director Opus 5.5, Research and QA Sonnet 5.5), OpenAI (Strategy, default GPT-6.2 Sol), Claude Code local runner (Developer). Providers switch on one at a time (`MODEL_MODE=live`, `LIVE_PROVIDERS`); the rest stay simulated.
- Budget stop, refusal, missing key: the request is blocked with the reason (no wasteful retries) and can be resumed.
- QA now reviews the developer's full report, not only the summary.
- Dependencies added: `anthropic` 2.17, `openai` 3.63.
- Tests: 38/38 on PostgreSQL (37 + 1 skipped on SQLite). All provider calls in tests use fakes: **the adapters have not yet been run against the real APIs** (needs keys + budget approval).

## 2026-12-04 — PostgreSQL running, Phase 1 verified
- Docker Desktop switched from the failing docker-vmm engine to WSL 2 (founder approved; settings backup kept, see INTEGRATIONS.md).
- PostgreSQL 16 container `ai-company-postgres` running on 127.0.0.1:5433; migration `0001` and seed applied to `aico`.
- Verified on the real database that the audit log rejects UPDATE ("audit_log is append-only").
- Test suite: 20/20 passed on PostgreSQL using a separate `aico_test` database (the real `aico` data is never touched by tests).
- First backup written (`backups/`, git-ignored) and restore verified into a scratch database, then dropped.
- Nightly backup scheduled (founder approved): task "AI Company OS - nightly DB backup", daily 03:00; test run through the scheduler succeeded (result 0, backup written). Requires Docker to be running.

## 2026-12-04 — Phase 1 build (founder approved Phase 1)
- Installed Git 2.56.1 and GitHub CLI 2.106.1 (winget). Initialised the git repository (`main`).
- Added `docker-compose.yml` (PostgreSQL 16, bound to 127.0.0.1:5433), `.env.example`, `.gitignore`. Generated a local `.env` with random database password and founder token (git-ignored, values never printed).
- Core API (`services/api`, Python 3.12 via uv, FastAPI, SQLAlchemy, Alembic):
  - data model + migration `0001`; audit log append-only in PostgreSQL (trigger);
  - idempotent seed: 6 agents, projects `os` and `tressair` (connected, read-only), planned integrations, "Founder rules";
  - Director orchestrator: plan → hand-offs → QA review → rework loop → consolidation → founder accept;
  - policy gate: read / internal allowed per agent; external and irreversible need approval; payments always refused;
  - approvals: approve / reject / 72 h expiry; credential redaction in audit details;
  - free mock model adapter (real providers in Phase 2);
  - bearer-token auth for the founder on every endpoint except `/health`.
- Tests: 19 passed on SQLite, 1 PostgreSQL-only test skipped. Live server smoke test passed (request → approval → completion).
- Backup and restore scripts added (`infra/`), not yet run.
- **Open:** Docker Desktop's docker-vmm engine does not start on this PC (details in INTEGRATIONS.md); PostgreSQL not running yet.
- Fixed: FastAPI 0.165 telemetry incompatible with opentelemetry-api 1.46 → pinned `<1.46`.

## 2026-12-04 — Inspection and proposal
- Environment inspected (local tools, Claude Code config, MCP servers, connectors, n8n instance, existing Tressair system). Findings in INTEGRATIONS.md.
- Created documentation: PROJECT_OVERVIEW, ARCHITECTURE (proposed), DEVELOPMENT_ROADMAP, AGENT_ROLES, INTEGRATIONS, SECURITY, CHANGELOG.

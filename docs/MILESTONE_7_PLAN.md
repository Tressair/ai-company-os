# Milestone 7: TRESSAIR on Shopify and real n8n automation (plan and status)

_Written 2026-12-08 from docs/MASTER_DIRECTIVE_V3.md ("Proposed Milestone 7 — First business unit" and the business-unit
section: read-only first, then approved research workflows) and the founder's wishes recorded in the project notes. The
founder said go on 2026-12-08 and pre-approved Claude's recommendations; one phase at a time, one PR each. Claude merges
a PR once CI and the Codex review have fully finished._

The brand is spelled **TRESSAIR**.

## Goal

The company OS can see the TRESSAIR store and the TRESSAIR n8n automations for real, report on them every day, and
propose work for the store. Changes to the store come later, only through one gated door, and only after the founder
has confirmed the gates.

## What exists today (checked 2026-12-08)

- **Store:** one TRESSAIR store on Shopify. Its address, keys, products and sales stay out of this public
  repository; they are shown only on the founder's dashboard.
- **n8n:** the TRESSAIR system runs on n8n Cloud (Conductor, daily stand-up, research, product, orders, error-alert and
  dashboard workflows). On 2026-12-07 every TRESSAIR
  workflow was switched off (unpublished). This milestone does not switch any of them on; that is the founder's call.
- **This system:** the Automation agent is still simulated (`model_provider = n8n`, mock only). The Projects page shows
  TRESSAIR's n8n jobs only from a JSON file exported by hand (`TRESSAIR_STATUS_FILE`). The policy gate already refuses
  payments always and asks the founder for every `trigger_workflow`, `publish` and other outside action.

## Fixed boundaries

- No secrets, store address, customer data or TRESSAIR business data in the public repository.
- No purchases, paid apps or new installs without the founder's yes. Budget caps $40 / $5 / $1 unchanged. Paid OpenAI
  for the Strategy agent stays off until the founder says so.
- Payments are forbidden for every agent and every AI, always.
- Store writes: none until phase 7.5 is built **and** the founder has confirmed the gates **and** made a separate
  write key. Until then the only key is read-only and the code refuses any change.
- Project threads do not touch the live PC: each phase lists the steps the local PC session runs.

## Phases

| # | What | Founder step |
|---|---|---|
| 7.1 | **Shopify read-only connection.** `app/shopify.py`: gets a token for a Dev Dashboard app (client credentials, 24 h token), refuses any key that has a scope other than `read_*`, refuses any mutation, asks only for products, stock and order totals (no customer data). Summary kept in the database; Projects page card "TRESSAIR · Shopify store (read-only)" with sales (24 h / 7 d / 30 d), products on sale, low stock; integration check `shopify` every 30 min. | Make the read-only app (below), about 5 minutes |
| 7.2 | **TRESSAIR in the daily routine.** The store summary refreshes on a schedule (`shopify-refresh`, hourly, off by default like every schedule), the daily report gets a TRESSAIR section (sales, products on sale, low stock, how fresh the summary is), and agents working on a TRESSAIR request get the store summary as read-only context. | Switch on the `shopify-refresh` schedule once 7.1 is live |
| 7.3 | **Real n8n, read-only.** An n8n API client replaces the hand-exported file: which TRESSAIR workflows exist, on or off, last run, failures, in the Projects page and the integration checks. Workflow failures become one System alert. | Create an n8n API key (n8n → Settings → n8n API), give it to the PC session |
| 7.4 | **Real n8n actions.** The Automation agent stops being simulated: it may run only workflows on an allow-list the founder approves, each run asks for approval first (as today), and the result is recorded. No workflow is created, changed, switched on or off by the system. | Approve the allow-list |
| 7.5 | **Store changes through one gated door (built, off).** Any integrated AI (Claude, Claude Code, ChatGPT, Codex, later ones) can submit a *change proposal* for the store; nothing writes directly. Gates decide: apply, ask the founder, or refuse. Every change keeps the old value so it can be undone, has daily limits, and is in the audit log. A second, separate Shopify app holds the write key. Off until the founder confirms the gates. | Confirm the gates; later make the write app |
| 7.6 | **Approved research workflows and close.** A weekly store note in the Obsidian vault; store-aware research tasks (product and trend research, stock advice, campaign proposals, customer-support drafts) as request templates that use the read-only data; results are proposals for the founder. Docs updated, Milestone 7 closed. | none |

Gates for 7.5, **confirmed by the founder on 2026-12-08**: product text, tags and images apply by themselves; a price change of at
most 10% and stock changes apply by themselves within a daily limit; everything else (new products, publishing or
archiving, discounts, larger price changes, theme, customer messages) waits for the founder; payments and refunds are
refused.

Each phase ends with: tests green (SQLite locally, PostgreSQL in CI), docs updated (this file, CHANGELOG,
NEXT_SESSION_HANDOFF), the Obsidian Current Handoff updated, and the steps for the local PC session.

## Phase 7.1: making the read-only Shopify app (founder, about 5 minutes)

Since 1 January 2026 Shopify no longer lets you create the old "custom apps" inside the store admin. New apps are made
in the free Shopify **Dev Dashboard** and installed on your own store.

1. Open the Dev Dashboard (dev.shopify.com/dashboard), signed in with the account that owns the TRESSAIR store.
2. **Create app** → start from the Dev Dashboard → name it `AI Company OS (read-only)`.
3. In the app's version, under **Access / scopes**, tick only: `read_products`, `read_inventory`, `read_orders`.
   Nothing that starts with `write_`. Release the version.
4. **Install** the app on the TRESSAIR store and approve.
5. Open the app's **Settings** and keep the **Client ID** and **Client secret** for the PC session. Do not paste the
   secret in the project chat.

If you later see "Shopify refused" for orders, the app may also need *Protected customer data* access level 1 in the
Dev Dashboard (the system still never asks for names, e-mails or addresses).

Local PC session (not the founder):
1. `git pull` on main, then add to `.env`: `SHOPIFY_SHOP=<store subdomain>`, `SHOPIFY_CLIENT_ID=...`,
   `SHOPIFY_CLIENT_SECRET=...`. Never commit `.env`.
2. `cd services\api` → `uv run python -m app.shopify check` (must say `ok ... read-only`), then
   `uv run python -m app.shopify snapshot`.
3. Restart the API task. The dashboard (the founder's `next dev`) picks up the new card by itself; a `npm run serve`
   dashboard needs a restart. The card appears on Projects, and Operations shows the check "TRESSAIR store (read-only)".

## Phase 7.3: the n8n API key

Founder: in n8n open **Settings → n8n API → Create an API key**, label `AI Company OS (read-only)`. If your n8n plan
lets you choose scopes, tick only `workflow:list`, `workflow:read`, `execution:list` and `execution:read` (all read-only; the lists need the `:list` scopes). Give the key to the PC session, not the chat.

Local PC session:
1. Add to `.env`: `N8N_BASE_URL=https://<name>.app.n8n.cloud` and `N8N_API_KEY=...`. Never commit `.env`.
2. `cd services\api` → `uv run python -m app.n8n check`, then `uv run python -m app.n8n snapshot`.
3. Restart the API task. On Operations → Schedules switch on `n8n-refresh` (hourly). The Projects page TRESSAIR
   panel now reads n8n directly; `TRESSAIR_STATUS_FILE` is no longer needed.

## Phase 7.4: letting the Automation agent run a workflow

How it works: on Projects, a TRESSAIR workflow that starts with a POST webhook shows **Allow runs**. Only allowed
workflows can be planned, and every single run still waits for your Approve on the Approvals page (or the phone app).
The system never edits, publishes or unpublishes a workflow. A workflow that is switched off in n8n cannot run.

Local PC session (after 7.3 is live):
1. Add `n8n` to `LIVE_PROVIDERS` in `.env` (for example `LIVE_PROVIDERS=anthropic,claude-code,n8n`), keep
   `MODEL_MODE=live`. Optional: `N8N_WEBHOOK_SECRET=<random>`; in n8n set the same value as Header Auth
   (`X-AICO-Secret`) on each allowed webhook, so only this system can start it.
2. Restart the API and worker tasks.

## Phase 7.5: the gated door for store changes

What exists: `POST /store/changes` takes a proposal (`kind` text, tags, image, price, stock or other, plus the
`change`). The founder's own sign-in can propose; another AI can propose (and only propose) with
`STORE_PROPOSAL_TOKEN`. The gates above decide. Projects → **TRESSAIR · store changes** lists every proposal with
Approve / Reject, and Undo for an applied text, tag, price or stock change.

While `STORE_WRITES_ENABLED` is off (the default) nothing reaches the store: proposals that would apply by
themselves are kept as `held`, and approving one only records the decision.

Switching writes on (only when the founder says so):
1. Founder: in the Dev Dashboard make a SECOND app, `AI Company OS (store changes)`, with `write_products`,
   `write_inventory`, `read_products`, `read_inventory` only. Install it on the store. Keep its Client ID and secret
   for the PC session.
2. PC session: `uv run alembic upgrade head` (migration 0008, table `store_changes`; needed even while writes stay
   off), add `SHOPIFY_WRITE_CLIENT_ID`, `SHOPIFY_WRITE_CLIENT_SECRET` and `STORE_WRITES_ENABLED=true` to `.env`,
   restart the API.

## Phase 7.6: research workflows and the weekly note

Projects → **TRESSAIR · ask the team**: product research, trend scan, stock advice, campaign proposal,
customer-support drafts. Each button files a request for the `tressair` project with plan review: the Director
plans it, then it waits for your **Start** in Tasks, so nothing is spent before you say go. Agents read the store
summary and only propose. The `tressair-weekly` schedule (Monday 08:00, ships off) writes a TRESSAIR note into the
vault's `Projects/` folder from the read-only summaries.

## What the founder and the PC session still switch on

| Step | Who | Needs |
|---|---|---|
| Read-only Shopify app, keys in `.env` | founder, PC session | phase 7.1 steps |
| `shopify-refresh`, `n8n-refresh`, `tressair-weekly` schedules on | founder (Operations → Schedules) | 7.1 / 7.3 live |
| n8n API key in `.env` | founder, PC session | phase 7.3 steps |
| `n8n` in `LIVE_PROVIDERS`, allow workflows | PC session, founder | phase 7.4 steps |
| `alembic upgrade head` (0008) | PC session | after pulling main |
| Store writes on, write app | founder decides | phase 7.5 steps |

## Status

| # | State | PR |
|---|---|---|
| 7.1 | merged; live once the founder has made the read-only app and the PC session has set the keys | #79 |
| 7.2 | merged; live with 7.1, then switch on `shopify-refresh` (Operations → Schedules) | #81 |
| 7.3 | merged; live once the founder has made the n8n API key (scopes `workflow:list`, `workflow:read`, `execution:list`, `execution:read`) and the PC session sets it | #82 |
| 7.4 | merged; live with 7.3 once `n8n` is added to `LIVE_PROVIDERS` and the founder allows a workflow | #83 |
| 7.5 | merged, switched off (migration 0008); live only when the founder says so and makes the write app | #84 |
| 7.6 | merged; research templates on Projects, weekly vault note (`tressair-weekly`, ships off). **Milestone 7 closed in code 2026-12-08** | #85 |

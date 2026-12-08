# Decision Log

Founder decisions that shape the system. Newest first. Each entry: date, decision, reason, consequence.

## 2026-12-08 — Read and write everywhere: no read-only setups
- **Decision (founder, 16:43 UTC):** "read-only and write should everywhere be done, what job is it when you
  read-only". Shopify gets ONE Dev Dashboard app with read and write scopes on products, inventory and orders; the
  n8n API key gets read and write scopes; `STORE_WRITES_ENABLED` is on by default.
- **Reason:** a system that can only look cannot do the work.
- **Consequence:** store changes still go only through the gates the founder confirmed on 2026-12-08 (text, tags,
  images auto; price up to 10 % and stock auto within a daily limit; everything else waits for the founder;
  payments, refunds, orders and checkout refused). The separate write app (`SHOPIFY_WRITE_CLIENT_ID` / `_SECRET`)
  is gone. TRESSAIR n8n workflows keep their published state; the system never publishes or unpublishes one by
  itself. The founder also asked that Claude not invent tasks they did not ask for.

## 2026-12-08 — Fine-grained GitHub token for the agents (plan step C5)
- **Decision:** the founder created a fine-grained token `ai-company-os agents` (owner Tressair, 90 days, until 2027-03-08) for `Tressair/ai-company-demo` only, with Contents and Pull requests read and write; it lives in the PC's `.env` as `GITHUB_TOKEN`.
- **Reason:** the agents only push `agent/*` branches and open draft pull requests in the demo sandbox (the only project with a repository); `ai-company-os` is public, so reading it needs no token. The founder's own `gh` login could reach every repository.
- **Consequence:** the agents' `git` and `gh` calls use only this token; a new project with another repository needs that repository added to the token (or a new token) first.

## 2026-12-06 — Claude Code may merge #22 (one-time, with conditions)
- **Decision:** the founder allowed Claude Code to merge #22 itself, only if every test passes on a throwaway PostgreSQL database with the one expected skip, GitHub CI is green, and its review finds nothing blocking.
- **Outcome:** all conditions held (303 passed, 0 failed, 1 expected skip on a fresh `aico_test`; CI green; review clean). Merged as `3164769`.
- **Consequence:** this permission covered #22 only. Every other pull request stays draft-only; the founder merges.

## 2026-12-05 — Milestone 5 review branch: PR #22
- **Decision:** Milestone 5 is reviewed and merged through draft PR #22 (`codex/milestone-5-consolidated`). It holds the integration (#19), Codex's checks from #17 and the PostgreSQL CI run (#20), and the fix for the cancel-versus-claim race (#21).
- **Closed:** #16 (parallel integration, superseded), lane PRs #13, #14 and #15 (contained in #22), and #19, #20 and #21 (contained in #22). Their branches are kept.
- **Consequence:** later Milestone 5 work branches from #22's branch. Nothing is merged or switched on until the founder merges #22 and does the go-live steps in docs/NEXT_SESSION_HANDOFF.md.

## 2026-12-05 — Weekly review: Mondays 09:00 (Europe/Rome), confirmed
- **Decision:** keep the weekly review cadence from the older planning chats. A scheduled task ("AI Company OS weekly review") runs every Monday at 08:36 Europe/Rome so the report is ready for the 09:00 review.
- **What it does:** read-only. It checks open pull requests, last week's merges, open decisions, memory proposals waiting and the latest nightly backup, then writes `Company-Brain/Daily/<date> Weekly review.md` on the PC and sends one push notification. It never merges, pushes, spends API money or deletes anything.

## 2026-12-05 — Cloud prompts: keep sending both labels (decided)
- **Question:** should long-term memory sent to cloud models (OpenAI Director, Anthropic Research / QA) contain only `verified` excerpts, as ChatGPT suggested in its review of 5 December?
- **Decision:** keep as today. Long-term memory items of both labels (`VERIFIED` and `ASSUMPTION`) go into cloud prompts, each clearly labelled; agents are told never to present assumptions as facts, and QA checks this. Pending agent proposals are never sent. Founder rules always go.
- **Reason:** agents can use recent, still-unconfirmed lessons as long as they flag them; QA citation checks catch assumptions presented as facts.
- **Consequence:** no code change. Revisit if sensitive notes start going into the vault (option: verified-only for cloud providers).

## 2026-12-05 — Command Center: local dashboard, built in two passes
- **Decision:** Next.js dashboard on this PC only (localhost). First pass: background runs, live events, cookie sign-in, analytics totals and seven working pages. Second pass: Workflow Engine, Analytics, Knowledge / Obsidian, GitHub, MCP; workflow editing last. Phone access comes with step 5, over a private network (Tailscale).
- **Reason:** useful pages first; the animated workflow graph must be driven by real events, so the event stream had to exist before it.
- **Consequence:** requests run one at a time in a background worker (keeps spend caps exact); parallel runs need a budget reservation step first.

## 2026-12-05 — Memory: pgvector + local embeddings instead of Qdrant
- **Decision:** semantic search with the pgvector extension inside the existing PostgreSQL, embeddings computed on this PC (fastembed, bge-small-en-v1.5). Founder approved the downloads (155 MB database image, ~115 MB library + model).
- **Reason:** no extra service, same backups, $0 per use, no text sent to third parties.
- **Consequence:** database image changed (dump / restore into a new volume). Qdrant only if volume or quality later requires it.

## 2026-12-05 — Sandbox repository for agent test runs
- **Decision:** agent test runs use the private `Tressair/ai-company-demo`, so experiments never touch the main repository.

## 2026-12-05 — Make the repository public (replaces "stay private" below)
- **Decision:** make `Tressair/ai-company-os` public so GitHub branch protection works on the free plan.
- **Before publishing:** full history rewritten (backup bundle kept locally in `backups/`): author set to the GitHub no-reply address; founder's name, local folder paths, the n8n instance address and Tressair operational details removed; history re-checked for keys (none).
- **Consequence:** `main` protected by ruleset `protect-main`: changes only through pull requests, no force-push, no deletion; the founder merges (no second approver needed). Everything committed from now on is public: never commit secrets, personal data or client data.

## 2026-12-05 — Stay on the free GitHub plan (no branch protection on `main`)
- **Decision:** keep the free plan; do not buy GitHub Pro; do not make the repository public.
- **Reason:** avoid a recurring cost; only the founder and this system push to the repository.
- **Consequence:** GitHub itself does not block direct pushes to `main`. `main` is protected by the code rule in `services/api/app/gitflow.py` (the system pushes only `agent/*` branches and opens draft pull requests; merging is the founder's job). Revisit if more people or tokens get write access.

## 2026-12-04 — GitHub workflow for the Developer agent
- **Decision:** private repository `Tressair/ai-company-os`; the Developer works on `agent/req-<request>-<step>` branches and opens draft pull requests; the founder merges.
- **Consequence:** uses the founder's `gh` login for now (broad access); a fine-grained token for one repository is planned.

## 2026-12-04 — Isolated test runner
- **Decision:** agent-written code is tested only inside a Docker container without network (`aico-testrunner:1`).

## 2026-12-04 — Spend caps
- **Decision:** hard caps of $40 per month, $5 per day, $1 per request for API model calls.

## 2026-12-04 — Model choice
- **Decision:** Director and Strategy on OpenAI (GPT-6.2 Sol); Research and QA on Claude Sonnet 5.5; Developer on Claude Code with the founder's Pro subscription; Automation (n8n) still simulated.

## Standing rules
- ~~Tressair (its n8n system and Obsidian vault) is read-only and is never changed by this system.~~ Replaced
  2026-12-08 (below): read and write everywhere, changes through the confirmed gates.
- The founder enters all keys and passwords and makes all payments.

# Decision Log

Founder decisions that shape the system. Newest first. Each entry: date, decision, reason, consequence.

## Open decisions (waiting for the founder)

### 2026-12-05 — Only approved excerpts in cloud-model prompts?
- **Question:** should long-term memory sent to cloud models (OpenAI Director, Anthropic Research / QA) contain only `verified` excerpts, as ChatGPT suggested in its review of 5 December?
- **Today (unchanged):** long-term memory items of **both** labels (`VERIFIED` and `ASSUMPTION`) go into the prompts, each clearly labelled; agents are told never to present assumptions as facts, and QA checks this. Pending agent proposals are never sent (they are hidden until approved). Founder rules always go.
- **Option A — keep as is:** agents see useful but unconfirmed notes (labelled), and can flag them as assumptions.
- **Option B — verified only:** less text leaves the PC and agents cannot lean on unconfirmed notes, but recent lessons stay invisible until the founder approves them.
- **Option C — per-destination switch:** verified-only for cloud providers, everything for local runs (needs a setting).
- **Not decided.** The overnight run of 2026-12-05 did not change the behaviour.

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
- Tressair (its n8n system and Obsidian vault) is read-only and is never changed by this system.
- The founder enters all keys and passwords and makes all payments.

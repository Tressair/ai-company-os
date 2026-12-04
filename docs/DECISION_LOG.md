# Decision Log

Founder decisions that shape the system. Newest first. Each entry: date, decision, reason, consequence.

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

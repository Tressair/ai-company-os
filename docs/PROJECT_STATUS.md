# Project status (living summary)

_Last updated 2026-12-11 (Milestone 7 live, schedules, paid OpenAI). Earlier update 2026-12-07. Older detail: docs/CURRENT_STATUS.md (phase 0 audit
and milestones 1–4), docs/CHANGELOG.md (every change). Next steps: docs/NEXT_SESSION_HANDOFF.md._

## Milestones

| Milestone | State | Evidence |
|---|---|---|
| 1 — Real agent execution | done | request #14 (49 tests, QA PASS) |
| 2 — GitHub delivery | done | request #23, draft PR in `Tressair/ai-company-demo`; `protect-main` ruleset |
| 3 — Second brain + hardening | done, merged | PRs #2, #4, #6–#9; request #40 passed QA with citations |
| 4 — Command Center | done, merged | PRs #3, #4, #11, #12 |
| 5 — Autonomous operations | **done, live** | live since 2026-12-06; 24-hour test passed (19/19, counted 2026-12-07); phases 5.3–5.8 merged (#36–#61) and live since 2026-12-08 |
| 6 — Operational readiness (directive v3) | **done** (2026-12-08) | docs/MILESTONE_6_PLAN.md; PRs #63–#65, #67–#69 and this one; hosting stays on the PC (docs/HOSTING_OPTIONS.md) |
| 7 — First business unit (TRESSAIR / Shopify + n8n) | **live** (2026-12-08, checked 2026-12-11) | PRs #79, #81–#85, #89, #91–#93; hourly Shopify and n8n refresh on; store writes on through the confirmed gates; 7.4 (starting n8n workflows) not switched on |

## Consolidation checkpoint (Milestones 3 and 4), verified 2026-12-05

| Directive requirement | Verified state | Evidence |
|---|---|---|
| Architecture and dependency audit | done | docs/STACK_AUDIT.md: LiteLLM, LangGraph, Qdrant, Redis, MinIO and Langfuse not used. Milestone 5 adds none (the queue is PostgreSQL) |
| Robust Second Brain sync | done | content hashes, rename / delete, all-or-nothing scans; `tests/test_sync.py` |
| Hybrid exact + semantic search | done | `brain.hybrid_search`; `tests/test_hybrid.py` |
| Citation validation by QA | done | `resolve_citations`, QA prompt; `tests/test_citations.py`; real request #40 |
| Claim-level verified / assumption labels | done | `tests/test_claims.py` |
| Agent memory proposals with founder approval | done | `Proposals/` + `memory_note` approvals; `tests/test_proposals.py` |
| Command Center improvements | done | Knowledge, Analytics, Workflow, Obsidian, GitHub, MCP pages, plan editing |
| Regression and integration testing | done | `main` at `828baa0`: SQLite 145 passed + 1 skipped, PostgreSQL 146/146 (run in this session) |

Open items carried over from Milestones 3–4 (founder actions, no code missing):
- accept request #40 in the dashboard; review the memory proposal from run #26
- remove the old database volume `ai-company_pgdata` (cannot be undone)
- ESLint for the dashboard (needs new downloads)

**Blockers for Milestone 5: none in code.** Going live needs the founder steps in docs/NEXT_SESSION_HANDOFF.md.

## The unattended 5 December session: what actually happened
The repository shows the following (not the planning documents):
- Overnight (until about 08:30): Milestone 3 hardening, PR #4, merged by the founder together with #2, #3, #5.
- Morning: follow-ups #6–#9 (citation fixes found in real runs #26 and #33; #40 passed), merged.
- 10:00–10:46: contract PR #10 merged. The three Milestone 5 lanes were built in parallel and opened as **draft**
  PRs #13, #14, #15 (not merged). PRs #11 and #12 (integration pages, workflow editing) merged.
- Nothing was deployed or switched on: no migration 0006 on the live database, no worker or scheduler running.

## Milestone 5 integration branch: test results
SQLite 290 passed + 9 skipped; PostgreSQL 16 298 passed + 1 skipped; dashboard typecheck and build pass (#19 alone).
On #22 (with #20 and #21): GitHub Actions, PostgreSQL 16 + pgvector, 303 passed + 1 skipped.
Details in docs/NEXT_SESSION_HANDOFF.md (updated at each checkpoint).

## #22 merged (2026-12-06)
Milestone 5 was reviewed through **#22** (`codex/milestone-5-consolidated`): this integration (#19) plus Codex's
checks and PostgreSQL CI (#20, from #17) plus the cancel-versus-claim race fix (#21). CI on #22: 303 passed,
1 skipped. Closed as contained or superseded: #13, #14, #15, #16, #19, #20, #21 (branches kept).
#18 (read-only Tressair snapshot in the Command Center) was later closed unmerged; it returns in Milestone 7.

## Founder decisions (2026-12-07)
1. Go live: done 2026-12-06; the 24-hour test counts as passed.
2. Cloud prompts and approved excerpts: unchanged (both labels sent, each marked, as in docs/DECISION_LOG.md, 5 Dec).
   Automatic choice between models and sources by fixed criteria is planned for phase 5.7.
3. Worker host: Windows scheduled tasks on this PC (`infra/milestone5/install-tasks.ps1`).
4. Pause policy: `requeue`.
5. Alerts: the watchdog repairs broken parts itself; Windows pop-up only when a repair fails or repeats.
6. Schedules: `brain-sync-nightly` on (since 2026-12-06), `daily-report` on.
7. Phases 5.3–5.8 one at a time; local model allowed for 5.7.
8. Milestone 6 = operational readiness; Shopify = Milestone 7 (read and write since 2026-12-08; changes by any connected AI go through the
   founder's confirmed gates).

Still open: Shopify automation limits (M7), off-site backup target, remote access or cloud host. (The fine-grained
GitHub token for the agents was created 2026-12-08: docs/SECURITY.md.)


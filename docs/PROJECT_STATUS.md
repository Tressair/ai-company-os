# Project status (living summary)

_Last updated 2026-12-05, Milestone 5 integration session. Older detail: docs/CURRENT_STATUS.md (phase 0 audit
and milestones 1–4), docs/CHANGELOG.md (every change). Next steps: docs/NEXT_SESSION_HANDOFF.md._

## Milestones

| Milestone | State | Evidence |
|---|---|---|
| 1 — Real agent execution | done | request #14 (49 tests, QA PASS) |
| 2 — GitHub delivery | done | request #23, draft PR in `Tressair/ai-company-demo`; `protect-main` ruleset |
| 3 — Second brain + hardening | done, merged | PRs #2, #4, #6–#9; request #40 passed QA with citations |
| 4 — Command Center | done, merged | PRs #3, #4, #11, #12 |
| 5 — Autonomous operations | **in progress** | lanes 1–3 (draft PRs #13, #14, #15) + integration branch `milestone-5-ops-integration` (draft PR) |
| 6 — First business integration (Tressé / Shopify) | not started (reserved) | — |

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
SQLite 290 passed + 9 skipped; PostgreSQL 16 298 passed + 1 skipped; dashboard typecheck and build pass.
Details in docs/NEXT_SESSION_HANDOFF.md (updated at each checkpoint).

## Parallel work found at push time (2026-12-05, about 16:30)
Other sessions pushed while this one was running:
- **#16** (`milestone-5-integration`, draft, 15:32): the same three lanes merged, plus queue and schedule factories,
  a worker heartbeat and `brain.sync`. It leaves `main.py` alone (no queue mode for the API yet), has no `/ops` API,
  Operations page, emergency stop or `report.daily`, and lacks the SQLite lease fix and the Windows test fix. Both
  branches change `worker.py`, `settings.py` and `job_queue/__init__.py`, so they conflict.
- **#17** (`codex/m5-schedule-worker-test`, open): extra worker recovery and contention tests.
- **#18** (`codex/tressair-status`, draft): a read-only Tressair snapshot in the Command Center. Milestone 6 scope
  per the directive; not reviewed here.

This branch (`milestone-5-ops-integration`) was **not** rebased onto #16, so that nothing another session wrote
was overwritten. The founder chooses: (a) take this branch and close #16 and the lane PRs; (b) take #16 first and
have this branch rebased on it as a follow-up (the next session does this); or (c) take #16 only.

## Pending founder decisions
1. **Which integration to take:** this branch, #16, or #16 and then this branch rebased on it (see above).
2. **Cloud prompts and approved excerpts.** The directive calls this open, but docs/DECISION_LOG.md records a
   founder decision on 5 Dec: keep sending both labels, each marked. The code follows the log. Please confirm,
   or choose "verified only for cloud providers". Milestone 5 adds no new data path to any cloud model: the
   maintenance jobs are local and $0.
3. Worker host: this PC (scheduled tasks at log-on) or the Compose overlay; later a VPS (recurring cost, needs approval).
4. Pause policy for running jobs: `requeue` (default) or `cancel`.
5. Alert destination beyond the audit log and dashboard (email or push are not built).
6. Which schedules go live (both defaults are $0 maintenance jobs).

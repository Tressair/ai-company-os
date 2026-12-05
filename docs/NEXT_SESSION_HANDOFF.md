# Next session handoff

_Read this first in a new session, then resume from "Exact next step". Update it at every checkpoint._

## Last verified checkpoint
- **Date:** 2026-12-05 (Milestone 5 integration session)
- **Branch:** `milestone-5-integration` (from `main` at `828baa0` + lanes 1–3 + integration wiring)
- **Draft PR:** see the PR list (`gh pr list --head milestone-5-integration`). Not merged: the founder merges.
- **Lane PRs it contains:** #13 (queue), #14 (scheduler/ops), #15 (worker). All drafts, all target `milestone-5-contract`.
- **Commits:** `git log --oneline main..milestone-5-integration`

## Test results at this checkpoint
| Suite | Result |
|---|---|
| `main` baseline, SQLite | 145 passed, 1 skipped |
| `main` baseline, PostgreSQL 16 (`aico_test`) | 146 passed |
| Integration branch, SQLite (code commit `ed7f739`) | 290 passed, 9 skipped (PostgreSQL-only tests) in 5 min 45 s |
| Integration branch, PostgreSQL 16 (`aico_test`) | 298 passed, 1 skipped (lane 3 "queue not installed" test) in 9 min |
| Dashboard `npm run typecheck` / `npm run build` | pass (17 routes including `/operations`) |

How to run (from `services/api`): `uv run pytest -q`. For PostgreSQL, set `TEST_DATABASE_URL` to the `aico_test`
database (the name must contain `test`; the suite drops its tables). Never point it at `aico`.

## Done in this session
1. Audit: Milestones 3–4 confirmed merged and green. The "unattended 5 December session" produced the three lane
   draft PRs and nothing live (docs/PROJECT_STATUS.md).
2. Integration: lanes merged; queue / worker / scheduler / API / dashboard wired (docs/MILESTONE_5_PLAN.md, phase 5.1).
3. Two real defects fixed (SQLite lease check before commit; Windows subprocess env in lane 3 tests).
4. 15 acceptance tests (`tests/test_m5_integration.py`).
5. Browser check of the Operations page (throwaway preview, queue mode). Four requests went through the queue,
   with one waiting for approval. Tested: switch a schedule on, emergency stop with confirmation (pause plus
   cancel queued), live refresh of new jobs, cancel a queued job, resume. Two page bugs were found and fixed: the
   page did not refresh on request or approval events (and the 15-second refresh was missing), and table columns
   ran together.
   Behaviour to know: cancelling a job does not cancel its request. Unpausing continues every waiting request,
   which creates new jobs.
6. Docs: MILESTONE_5_PLAN (rewritten), PROJECT_STATUS (new), this file (new), CHANGELOG, WORKER_RUNTIME,
   `.env.example`, Compose overlay (`RUN_MODE: queue` for the API in the overlay).

## Not done (do not report as done)
- Migration 0006 is **not** applied to the live `aico` database. No worker or scheduler is running. The API still
  runs in `thread` mode.
- The 24-hour reliability test has not been run. Continuous operation is **not** production-ready until it passes.
- Directive items 5.3–5.8 (per-agent pause and tool permissions, escalations, event-driven jobs, department memory,
  model routing, extra dashboard views) have not been started.
- The Operations page was checked in a browser against a throwaway preview only: scratch SQLite, mock agents,
  an in-process worker, ports 8021/3021. It was not checked against the live PostgreSQL database.

## Founder steps needed before going live (in order)
1. Review / merge the integration PR (or #13, #14, #15 first).
2. `infra\backup.ps1`, then from `services/api`: `uv run alembic upgrade head` (applies 0006).
3. Start `uv run python -m app.worker_runtime` and `uv run python -m app.job_scheduler` (two terminals or
   scheduled tasks). Check with `uv run python -m app.worker_runtime --check`.
4. Add `RUN_MODE=queue` to `.env`, restart the API, open Command Center → Operations.
5. Decide the questions in docs/PROJECT_STATUS.md, "Pending founder decisions" (cloud-prompt policy confirmation,
   host, pause policy, alerts, schedules).

## Exact next step
If the founder has merged and gone live (steps 1–4): write `infra/milestone5/reliability-24h.ps1` (submits a mock
request every 15 minutes, records job and step outcomes, checks for duplicates and open alerts) and start the
24-hour test with `MODEL_MODE=mock`. Otherwise: phase 5.3, per-agent pause and enforcement of agent tool
permissions in the policy gate, on a new branch from the integration branch. Keep it small, with tests first.

## Rules to keep
Repository is public: no secrets, personal data or Tressair data in commits. Draft PRs only; never merge. No
installs or paid services without founder approval. Caps $40 / $5 / $1 are not changed by agents. No Shopify or
Tressair automation (Milestone 6).

# Milestone 5: Autonomous Operations (plan and status)

_Revised 2026-12-05 (afternoon) from the founder's "Milestone 5 implementation directive", reconciled with the
repository. The repository is the source of truth: anything marked done below is in code with tests._

## Where Milestone 5 stands

| Part | State | Where |
|---|---|---|
| Shared job contract | merged (PR #10) | `services/api/app/job_contract.py` |
| Lane 1: durable PostgreSQL job queue + migration 0006 | built; PR #13 closed, contained in #22 | `app/job_queue/` |
| Lane 2: worker runtime (leases, request lock, budget reservation, pause policy, crash recovery) | built; PR #15 closed, contained in #22 | `app/worker_runtime/` |
| Lane 3: scheduler, health check, Compose overlay, restore drill | built; PR #14 closed, contained in #22 | `app/job_scheduler/`, `infra/milestone5/` |
| **Integration** (#19) + checks and PostgreSQL CI (#20) + cancel race fix (#21) | **merged** (#22, `3164769`, 2026-12-06) | see below |
| Live switch-over on the PC (migrations 0006/0007, worker + scheduler running, `RUN_MODE=queue`) | **done** 2026-12-06 | docs/NEXT_SESSION_HANDOFF.md, checkpoint |
| 24-hour reliability test | **passed** (full run 2026-12-06/07, 19/19 with the #35 checker; confirming dry run 18/18; founder counted it 2026-12-07) | docs/RELIABILITY_TEST_24H.md, handoff items 11–12 |
| Phase 5.3 per-agent pause and tool permissions | **merged** (#36) | below |
| Reboot-proof processes and self-repair watchdog | **merged** (#37), install on the PC pending | docs/milestone-5-operations.md, section 4 |

The lanes were built in parallel against the contract on the morning of 5 December. The founder chose draft
PR #22 as the single review branch: it contains all three lanes, the integration and the follow-ups.

## Phase 5.1 — Integration (in #22)

Done, with tests:
- `app.job_queue` offers `build_queue`, `build_schedule_source`, `default_queue` (the default
  `WORKER_QUEUE_FACTORY`) and `ensure_default_schedules` (creates the defaults **disabled**, never switches one on).
- API run modes: `RUN_MODE=thread` (default, unchanged behaviour) or `RUN_MODE=queue`. In queue mode, submit,
  approve, resume, Start and unpause each enqueue a durable `request.run` job instead of running inside the API.
- The worker also runs the scheduled maintenance jobs `brain.sync` and `report.daily`. They make no model call
  and cost $0. A vault that cannot be read fails the job without a retry, and the last valid index is kept.
- The worker records a heartbeat every loop, including while idle or paused, so the health check can see it.
- `GET /ops`: run mode, pause, queue counts, recent jobs, schedules with their next run, workers, health.
  Founder-only, audited actions: `POST /ops/schedules/{key}` switches a schedule on or off,
  `POST /ops/jobs/{id}/cancel` cancels queued jobs only, and `POST /ops/emergency-stop` turns the pause on and
  cancels every queued job. A running job finishes its current step and then follows `WORKER_PAUSE_POLICY`.
- Command Center: new **Operations** page (overview, health alerts, emergency stop, workers, schedules, jobs).
- Fixed while integrating: before committing a step, the worker renewed its lease with a database write. On
  SQLite that write waited on the step's own write lock, so every step stalled 5 s and logged an error. The worker
  now checks the lease read-only (`SqlJobQueue.lease_held`). The lane 2 tests used an in-memory queue, so they never
  showed this.
- Fixed: lane 3's subprocess tests failed on Windows because their environment dropped `SYSTEMROOT`.

Acceptance tests (`tests/test_m5_integration.py`, real queue, mock agents, $0):

| Directive acceptance point | Test |
|---|---|
| Agents run coordinated workflows end to end | `test_request_runs_end_to_end_through_the_queue` (Director → Research → Developer → QA, in order) |
| Tasks survive restarts; interrupted workflows resume safely | `test_killed_worker_mid_step_is_resumed_by_the_next_worker` (killed mid-Developer step; new queue object + new worker; Research not redone; 1 job, 2 attempts) plus lane 2's `test_killed_worker_is_recovered_without_duplicate_branch_or_pr` |
| QA verifies outputs | end-to-end test: `review.recorded` PASS before `review` |
| Founder approvals cannot be bypassed | `test_approval_cannot_be_bypassed_by_rerunning_jobs` |
| Spending limits enforced | `test_spending_limit_stops_a_queued_request_without_retry` plus lane 2's concurrent-cap tests |
| Emergency pause stops new work and handles active work | `test_emergency_stop_pauses_and_cancels_queued_jobs`, `test_only_queued_jobs_can_be_cancelled`, lane 2's pause-mid-step tests |
| Command Center reflects real state | `/ops` assertions in the tests above, `test_worker_heartbeat_is_visible_in_ops` |
| Scheduled workflows | `test_scheduled_maintenance_job_runs_on_the_worker` (two schedulers, one job per occurrence) |
| All regression tests pass | full suite on SQLite and PostgreSQL (results in docs/PROJECT_STATUS.md) |

Shared memory under permissions is unchanged from Milestone 3: agents read the vault through the three layers,
propose notes only, and only the founder verifies. Nothing in Milestone 5 changes that path.

## Phase 5.2 — Live switch-over and 24-hour reliability test (done; kept for reference)
1. Back up the database (`infra\backup.ps1`), then `alembic upgrade head` to apply migration 0006.
2. Start a worker (`uv run python -m app.worker_runtime`) and the scheduler (`uv run python -m app.job_scheduler`)
   on the PC. Run them as Windows scheduled tasks at log-on, or use the Compose overlay in `infra/milestone5/`.
3. Set `RUN_MODE=queue` in `.env` and restart the API.
4. In Operations, switch on `brain-sync-nightly` and `daily-report` ($0 jobs).
5. **24-hour test:** mock agents only (`MODEL_MODE=mock`, so $0). A small script submits a mock request every 15
   minutes, a test schedule runs `report.daily` hourly, and the founder (or the script) kills the worker twice and
   restarts the API once. Pass when every job ends `succeeded` or deliberately `failed`,
   there are no duplicates (one job per occurrence, one result per step), no health alert stays open, and
   `report.daily` matches the Task Manager. Script and checklist: next session (it needs the live database).

## Phase 5.3 onwards — remaining directive items
Ordered by value and risk. Each is a small PR; the founder chose one phase at a time (2026-12-07).

| # | Directive item | Gap today | Plan |
|---|---|---|---|
| 5.3 | D: per-agent pause; agent-level tool permissions | **Done 2026-12-07** (see CHANGELOG): per-agent pause checked before each step (settings row, no migration); the Developer runner's own tools (`write_file`, `run_tests`, `push_remote`) follow the agent's allowed actions; founder edits permissions; Operations shows both | — |
| 5.4 | B: escalation to the founder | **Done 2026-12-07** (see CHANGELOG): a blocked request becomes one `escalation` item on Approvals (Retry = Resume, Close request = failed); failed self-repairs and health alerts show as System alerts with Acknowledge | — |
| 5.5 | A: event-driven workflows | **Done 2026-12-07** (see CHANGELOG): `vault.changed` → `brain.sync` (scheduler watches the vault, waits 2 min of quiet) and `pr.merged` → `review.followup` (one read-only review request per PR, waits for the founder's plan review); key `event:<type>:<id>`; every rule off until switched on in Operations | — |
| 5.6 | C: decisions and lessons proposed automatically; department memory layer | **Done 2026-12-07** (see CHANGELOG): notes carry a `dept:<name>` tag; agents get their own department's latest decisions and lessons as a memory layer; `weekly-lessons` schedule (off by default) proposes lessons and decisions, never verified | — |
| 5.7 | F: model routing by complexity, cost, latency, privacy | **Done 2026-12-07** (see CHANGELOG): per-agent cheap / private routes; privacy, then cost pressure, then complexity; every choice audited; local private route waits for the install approval | — |
| 5.8 | E: token usage per model, model configuration, memory activity pages | **Done 2026-12-08** (see CHANGELOG): Analytics shows tokens per model, routing decisions and memory activity (`GET /analytics/memory`); AI Agents shows and edits each agent's routes | — |

## Fixed boundaries (unchanged)
- Budget caps: **$40 / month, $5 / day, $1 / request**. Only the founder changes them. Workers reserve budget
  before every call.
- No purchases, deployments, publications or external messages without an approval. Payments are always refused.
- Docker sandbox for agent code (no network); agents push only `agent/*` branches and open draft PRs; never merge.
- Nothing listens beyond 127.0.0.1. Remote access only after a separate founder decision (Tailscale plus sign-in).
- No Shopify or Tressair automation in Milestone 5 or 6 (Shopify is Milestone 7 under directive v3). Tressair systems stay read-only (superseded 2026-12-08: read and write, see DECISION_LOG).

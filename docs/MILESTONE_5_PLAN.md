# Milestone 5 — 24/7 operations (plan, 2026-12-05)

Source: ChatGPT master chat ("Plan Milestone 3 Changes"), 5 Dec 11:00, reconciled with the repo by Claude Code.
Shared interface: `services/api/app/job_contract.py` (this PR). Each lane branches from `milestone-5-contract`
and opens its own **draft** PR into it. Agents never merge. Integration wiring (main.py, apps/web, shared
manifests) comes in a fourth PR after review.

Persistent state lives in PostgreSQL only (no Redis). **Lane 1 owns the only migration (0006)**, which creates
both the `jobs` and `schedules` tables; lanes 2 and 3 add no migrations.

## Lane 1 — Durable PostgreSQL queue (`milestone-5-postgres-queue`)
- Files: `services/api/app/job_queue/`, `migrations/versions/0006_job_queue.py`, `services/api/tests/test_job_queue*.py`.
- Implements `JobQueue` (enqueue, claim with `FOR UPDATE SKIP LOCKED`, heartbeat, complete, fail/retry, cancel,
  expired-lease recovery, stats) and a small `ScheduleStore` for the `schedules` table.
- Tests: two workers never hold valid leases on one job; duplicate idempotency keys give one job; a stale lease
  cannot complete a reclaimed job; future jobs wait until due; retry limits persist across restarts; works on a
  fresh and an existing database (SQLite fallback for unit tests where SKIP LOCKED is unavailable, PostgreSQL tests marked).
- Founder: apply migration 0006 to the live DB (after a backup); retention for succeeded/failed jobs.

## Lane 2 — Worker execution and recovery (`milestone-5-worker-runtime`)
- Files: `services/api/app/worker_runtime/`, `services/api/tests/test_worker_runtime*.py`, standalone entry point
  `python -m app.worker_runtime`.
- Runs kind `request.run` through the existing Orchestrator via a narrow adapter; keeps `runner.py` working.
- Tests (against an in-memory fake JobQueue): pause stops new dispatch; concurrent workers never exceed
  $1/request, $5/day, $40/month (budget reservation before each call); provider account errors stop the request,
  cut-off responses don't retry; a worker killed after the draft PR is opened but before completion is recovered
  without duplicate branches/PRs; Developer tests still use the isolated runner.
- Founder: worker host and credentials; what happens to running jobs when pause is switched on.

## Lane 3 — Scheduling, health and deployment (`milestone-5-scheduler-ops`)
- Files: `services/api/app/job_scheduler/`, `services/api/tests/test_job_scheduler*.py`, `infra/milestone5/`
  (separate Compose overlay), `docs/milestone-5-operations.md`; standalone entry points for scheduler and health.
- Tests: two scheduler instances produce one job per occurrence (`occurrence_key`); restart follows the
  missed-run policy; worker outage or growing queue raises an alert (audit event + health endpoint data);
  a PostgreSQL restore drill (documented, scripted) recovers schedules and queued jobs without redoing completed work.
- Founder: hosting and recurring costs; which schedules go live; missed-run behaviour; alert destination.

## Done when
Full PostgreSQL suite green; one scheduled four-agent job survives a deliberate worker restart; spend, pause
behaviour, QA outcome and exactly one draft PR recorded.

## Integration (branch `milestone-5-integration`, 2026-12-05)
Lanes #13, #14, #15 merged on top of `main` (CHANGELOG conflicts kept every entry), plus the wiring:
- `app/job_queue/wiring.py`: `build_queue`, `build_schedule_source` (seeds the default schedules
  insert-only and **disabled**; never overwrites a schedule the founder changed), `default_queue`.
- Worker defaults to the durable queue (`WORKER_QUEUE_FACTORY=app.job_queue:default_queue`) and writes
  the liveness heartbeat the health check reads.
- Maintenance kinds (`app/worker_runtime/maintenance.py`): `brain.sync` runs `brain.sync_vault` with no
  model call. Only runs on a worker whose `WORKER_KINDS` lists it. `report.daily` has no handler yet,
  so its schedule must stay disabled.
- `services/api/app/main.py` is **not** changed: the API still runs requests through the in-process
  `runner.py`. Switching the API to enqueue `request.run` jobs (`make_launcher`) is the cut-over step,
  done after the founder has run the worker on the PC.

Checked: 280 passed / 9 skipped on SQLite; **288 passed / 1 skipped on PostgreSQL 16 + pgvector**
(includes the concurrent-claim tests); migration 0006 up, down, up on a fresh database; the scheduler,
worker `--check` and health entry points run against PostgreSQL.

### Cut-over (founder, on the PC)
1. Backup, then `uv run alembic upgrade head` (applies 0006).
2. Terminal A: `uv run python -m app.worker_runtime` (add `WORKER_KINDS=request.run,brain.sync` to
   `.env` to let it run vault syncs). Terminal B: `uv run python -m app.job_scheduler`.
3. Enable a schedule (e.g. `brain-sync-nightly`) once you want it.
4. Done-when test: one real request through the worker, stop the worker mid-run, start it again,
   check one draft PR, spend inside the caps, QA outcome recorded (small API cost).
5. Then the follow-up PR switches the API from `runner.launch` to `make_launcher(default_queue())`.

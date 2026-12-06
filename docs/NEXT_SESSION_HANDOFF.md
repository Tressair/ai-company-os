# Next session handoff

_Read this first in a new session, then resume from "Exact next step". Update it at every checkpoint._

## Last verified checkpoint
- **Date:** 2026-12-06
- **`main`:** `15d0380` = #27 merged (health check for held jobs, queue fallback). Earlier: #22 = Milestone 5 code.
- **Go-live session (2026-12-06, branch `claude/milestone-5-reliability-test-847e90`):**
  1. Main checkout fast-forwarded `828baa0` → `15d0380` (no dependency changes). Docker 29.10.1, `ai-company-postgres` healthy.
  2. Backup `backups\aico_2026-12-06_123630.dump`, 543,199 bytes, readable by `pg_restore -l`.
  3. `alembic upgrade head` on live `aico`: 0005 → 0006 → 0007. Current revision `0007 (head)`.
  4. Worker `CoreBookR5-3752` and scheduler running (Terminal-panel tabs). Default schedules created **disabled**.
     `worker_runtime --check`: settings ok, queue empty, not paused.
  5. `.env`: `RUN_MODE=queue` added (`MODEL_MODE=live` unchanged). API started on 8010, dashboard on 3000.
     `GET /ops`: `run_mode=queue`, `queue_installed=true`, worker listed, health ok, no alerts.
     Operations page checked in the founder's Chrome (existing session): run mode `queue`, worker alive,
     "Healthy", no "migration missing" warning. (The dev overlay's "1 issue" is a hydration warning caused by
     the LanguageTool browser extension, not the app.)
  6. Reliability test: `-Prepare` first failed (exit 2, `uv` help): the script called `& uv @args` (PowerShell's
     empty automatic `$args`) instead of `@uvArgs`. Fixed in draft PR #28 with the founder's go-ahead; `-Prepare` then
     passed (`aico_reliability` migrated and seeded). The test reads `.env` from the repository root, so a worktree
     run needs a local (git-ignored) copy of `.env`.
     Dry run started 12:48 from the `elegant-gauss-ef41dc` worktree: run folder
     `reliability\dry-20261206-1248` there. It ran on the code before the C2 fix below, so its result is not used.
     A fresh 1-hour dry run on the fixed code ran after #28 merged; result in item 8.
  7. **Memory check C2 was blind on Windows (fixed in #28):** the driver measured `sys.executable`, which in a uv
     venv is a ~5 MB launcher that runs the real interpreter as a child (live: API 5 → 95 MB, worker 5 → 269 MB,
     scheduler 5 → 75 MB). `procs.tree_rss_mb` now sums the process and its descendants; test
     `tests/test_reliability_procs.py`. The 12:48 dry run still used the old code, so its C2 line proves nothing.
  8. **Dry run on fixed code: FAIL, 16/18 (not aborted).** Commit `702e631` (`main` with #28 and #29), run folder
     `reliability\dry-20261206-1356` in the main checkout, 12:56:49 to 13:57:02 UTC.
     - Passed: 207 jobs, 76 requests, 9 decisions, Q4 p95 2.2 s, cost $0, 122 health checks, I4 1.4 s.
       7 tracebacks, all at deliberate faults.
     - **S1 failed:** `kill_scheduler 13:06-13:12: 2 catch-up jobs, expected exactly 1`. The restarted scheduler's
       first tick was 13:12:22 (22 s past the minute). Not yet known whether the scheduler enqueued a duplicate
       catch-up (a real bug) or the checker's window in `app/reliability/check.py` counts one job too many.
       Investigate from the run folder's job rows before changing either.
     - **C2 failed:** worker `w1` +184.7 MB over 145 samples (limit 50). Scheduler +0.1 MB / 60 samples, API
       +1.0 MB / 317 samples, DB connections 6 → 7. `w1` sits ~75 MB idle, jumps to ~248 MB at its first job, then
       stays flat at 250–260 MB. Its last restart fell in an idle window, so the 5-sample warm-up baseline in
       `rss_growth` was idle readings. This looks like one-time load at the first job, not a leak (real growth after
       it is about 10 MB), but the checker as written fails it. A fix would take the baseline after the first job
       (or after N jobs) rather than after N samples; not done.
     - Earlier: the 12:48 run (worktree `elegant-gauss-ef41dc`, commit `4716717`) passed 18/18, but with the old C2
       measurement, so it does not count.
     - Collision: other sessions started dry runs at 13:52, 13:54 and 13:56; the 13:56 `-Prepare -Reset` wiped them.
       Empty folders `dry-20261206-1352` and `-1354` are left from those. Only one session may run against
       `aico_reliability` at a time.
  `-Mode full` only after the founder says yes.

## Test results at this checkpoint
| Suite | Result |
|---|---|
| `main` baseline, SQLite | 145 passed, 1 skipped |
| `main` baseline, PostgreSQL 16 (`aico_test`) | 146 passed |
| Integration branch, SQLite (code commit `ed7f739`) | 290 passed, 9 skipped (PostgreSQL-only tests) in 5 min 45 s |
| Integration branch, PostgreSQL 16 (`aico_test`) | 298 passed, 1 skipped (lane 3 "queue not installed" test) in 9 min |
| #22 in GitHub Actions, PostgreSQL 16 + pgvector | 303 passed, 1 skipped |
| #22 before merge, fresh throwaway `aico_test`, `REQUIRE_POSTGRES_TESTS=1` | 303 passed, 0 failed, 1 skipped (the expected `test_job_scheduler_health.py:196`) |
| `m5-restart-acceptance`, fresh throwaway `aico_test`, `REQUIRE_POSTGRES_TESTS=1` | 304 passed, 0 failed, 1 skipped (the same expected skip) |
| `m5-health-held-jobs` (#27) merged with `main`, fresh throwaway `aico_test`, `REQUIRE_POSTGRES_TESTS=1` | 359 passed, 0 failed, 0 skipped (the old always-skipped test was replaced by real fallback tests) |
| Restart acceptance (6 lines) | 6/6 PASS on PostgreSQL and SQLite (docs/M5_RESTART_ACCEPTANCE.md) |
| #28 (`18194f7`), Linux, SQLite | 345 passed, 16 skipped; reliability tests 17 passed. GitHub Actions PostgreSQL check green |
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

7. 2026-12-06: #22 merged under the founder's one-time conditions; restart acceptance test written (6/6 PASS).

## Not done (do not report as done)
- (Done 2026-12-06, see checkpoint above: migrations 0006/0007 applied, worker + scheduler running, API in `queue` mode.)
- The 24-hour reliability test has not been run on the PC. Tooling and plan: docs/RELIABILITY_TEST_24H.md (PR #25).
  Continuous operation is **not** production-ready until a full run passes.
- Directive items 5.3–5.8 (per-agent pause and tool permissions, escalations, event-driven jobs, department memory,
  model routing, extra dashboard views) have not been started.
- The Operations page was checked in a browser against a throwaway preview only: scratch SQLite, mock agents,
  an in-process worker, ports 8021/3021. It was not checked against the live PostgreSQL database.

## #22 merged (2026-12-06)
Milestone 5 was reviewed through **#22** (`codex/milestone-5-consolidated`): this integration (#19) plus Codex's
checks and PostgreSQL CI (#20, from #17) plus the cancel-versus-claim race fix (#21). CI on #22: 303 passed,
1 skipped. Closed as contained or superseded: #13, #14, #15, #16, #19, #20, #21 (branches kept).
#18 (read-only Tressair snapshot in the Command Center) is separate and still open; Milestone 6 scope per the directive.

## Founder steps needed before going live (in order)
1. Done: #22 merged. Review / merge the restart acceptance PR (test only).
2. `infra\backup.ps1`, then from `services/api`: `uv run alembic upgrade head` (applies 0006 and 0007).
3. Start `uv run python -m app.worker_runtime` and `uv run python -m app.job_scheduler` (two terminals or
   scheduled tasks). Check with `uv run python -m app.worker_runtime --check`.
4. Add `RUN_MODE=queue` to `.env`, restart the API, open Command Center → Operations.
5. Decide the questions in docs/PROJECT_STATUS.md, "Pending founder decisions" (cloud-prompt policy confirmation,
   host, pause policy, alerts, schedules).

## Exact next step
The dry run on the fixed code failed 16/18 (see checkpoint item 8). Before any rerun: find out whether S1's second
catch-up job is a scheduler bug or a checker miscount, and decide with the founder how C2 should set the worker's
baseline (after its first job, not after idle samples). Fix in a draft PR, then rerun one 1-hour dry run (one session
only). `-Mode full` (24 hours) only after the founder reviews a passing dry run and says yes. Phases 5.3–5.8 wait for the
founder's go-ahead.

## Rules to keep
Repository is public: no secrets, personal data or Tressair data in commits. Draft PRs only; never merge unless the founder allows one specific merge (as for #22). No
installs or paid services without founder approval. Caps $40 / $5 / $1 are not changed by agents. No Shopify or
Tressair automation (Milestone 6).

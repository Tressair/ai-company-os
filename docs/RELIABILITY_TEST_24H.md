# Milestone 5: 24-hour reliability test

_Written 2026-12-06. This is the gate in docs/MILESTONE_5_PLAN.md phase 5.2: continuous operation is not
called production-ready until a full run passes. Tooling: `services/api/app/reliability/` and
`infra/milestone5/reliability-24h.ps1`._

## What it proves

That the queue, workers, scheduler and health check run correctly for 24 hours without anyone watching,
through deliberate faults, at $0. It covers the queue (nothing lost, nothing run twice), the scheduler (one
job per occurrence, correct catch-up), recovery (killed processes come back, finished work is never redone),
retries (crashes retry, budget/QA/policy blocks do not) and idle mode.

Not covered: real model calls, real GitHub pull requests, the Docker test runner and the budget caps (mock
agents spend $0, so caps cannot trip; they stay covered by `test_worker_runtime_budget.py`).

## Safety

- A separate database, `aico_reliability`, in the existing PostgreSQL container. The driver refuses any
  database whose name does not contain `reliability` or `test`, so the live `aico` database is never used.
- Every process under test gets `MODEL_MODE=mock`, `RUN_MODE=queue` and empty API keys, which override
  `.env`. The run aborts on the first cent of recorded spend.
- The API under test listens on 127.0.0.1:8030, next to the everyday API.
- Run folders (`reliability/`) are git-ignored and stay on the PC.
- The optional database restart (`docker restart ai-company-postgres`) also interrupts the everyday API and
  the nightly backup for a few seconds. Leave it out with `-NoDbRestart`.

## How to run it (Windows PowerShell, from the repository root)

```powershell
# once: create the test database (add -Reset before a second run)
powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\reliability-24h.ps1 -Prepare
# about 1 hour, compressed timings: checks the tooling on this PC
powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\reliability-24h.ps1 -Mode dry
# the real thing: 24 h + up to 30 min of draining
powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\reliability-24h.ps1 -Prepare -Reset
powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\reliability-24h.ps1 -Mode full
```

The script keeps the PC awake while it runs (it changes no power settings), starts the API, worker `w1`
and the scheduler, runs the load and the faults, and at the end runs the checker, which prints a PASS/FAIL
table and writes `report.md` into the run folder. Docker Desktop must be running. Ctrl+C stops everything
cleanly (the run then counts as aborted). To check a run folder again:
`... reliability-24h.ps1 -Check reliability\full-<stamp>`.

Same commands without PowerShell, from `services/api`:
`uv run python -m app.reliability prepare|run --profile full|check --out <folder>`.

## Load

One request every 15 minutes (dry: 40 s), except in the idle window, cycling through eight variants with a
known end state:

| Variant | Request | Expected end |
|---|---|---|
| plain, plain-2 | ordinary build request | `review`, job succeeded |
| strategy | mentions "strategy": five-step plan | `review` |
| qa-rework | `[mock:qa-fail-once]` | `review` after one rework round |
| step-retry | `[mock:error-once:developer]` | `review` after one step retry |
| approval | "deploy" | waits for approval; the driver approves half and rejects half later (`review` / `blocked`) |
| permanent-error | `[mock:error:research]` | `blocked`, job failed after 1 attempt |
| payment | `[mock:payment]` | refused by policy, `blocked`, job failed after 1 attempt |

Before a worker kill outside the idle window the driver submits a `[mock:slow:60]` request and kills the
worker while one of its steps is running.

Test schedules (both `report.daily`, $0): `rt-hourly-runonce` at minute 5 (`run_once`) and `rt-hourly-skip`
at minute 35 (`skip`); dry uses every minute. `brain-sync-nightly` is switched on in the test database (full only).

## Fault schedule (full; dry is the same, compressed into an hour)

| When | Fault | Expected |
|---|---|---|
| T+1h | hard-kill worker `w1` inside a running step, restart after 5 min | `worker.stale` raised; lease expires; the request finishes; steps already done are not rerun |
| T+3h | restart the API | nothing lost |
| T+4h | kill the scheduler for 70 min | `run_once`: exactly one catch-up job; `skip`: no job, one `schedule.missed_skipped` event |
| T+5h, 11h, 17h, 23h | decide waiting approvals (approve, reject, alternating) | approved → `review`, rejected → `blocked` |
| T+6h | pause 30 min | no new claims; queue alerts suppressed; catch-up after resume |
| T+8h to T+10h | second worker `w2` and a second scheduler; stopped cleanly | no duplicate jobs |
| T+12h to T+16h | idle window: no requests | fresh heartbeats, no alerts, flat connections |
| T+14h | hard-kill `w1` while idle, restart after 5 min | `worker.stale` raised, then cleared |
| T+18h | restart PostgreSQL (optional) | everything reconnects; crashed jobs retry |
| T+20h | emergency stop for 10 min | pause on, queued jobs cancelled, requests continue after resume |
| T+24h | stop load, drain up to 30 min, final health check | healthy |

## Pass criteria (what `check` prints)

| Id | Criterion |
|---|---|
| Q1 | No lost jobs: nothing `leased` or overdue `queued` at the end |
| Q2 | No duplicates: one job per idempotency key, no step completed more often than it has rounds |
| Q3 | Every request ends as its variant expects; no failed submission or decision |
| Q4 | Pickup latency (job created → planned) p95 under 15 s outside faults |
| S1, S2 | Each test schedule: a job for every occurrence while the scheduler was up; correct catch-up / skip per gap |
| S3 | Second scheduler and worker add no duplicates |
| S4 | `brain-sync-nightly` ran once and succeeded (full only) |
| R1/R2 | Killed workers' requests resume within lease + 2 polls + 60 s; finished steps never rerun |
| R3 | Non-retryable failures fail after 1 attempt; no job exceeds `max_attempts` |
| R4 | No request lock, budget reservation or half-done step left behind |
| H1 | Each worker kill raised `worker.stale` before the restart |
| H2 | No alert outside a fault window (+10 min to clear); final health check healthy |
| I1-I3 | Idle window: heartbeat age under 30 s, no alerts or errors, connections flat |
| I4 | First request after the idle window picked up within 15 s |
| C1 | $0: no `model_usage` rows at all |
| C2 | Worker, scheduler and API memory grow under 50 MB within one run; connections flat |
| C3 | Last `report.daily` matches the database |
| C4 | No traceback in the logs except at deliberate faults |

The run passes only if every line passes and it was not aborted. Abort rules: any spend, more than 5
`run.crashed` in 10 minutes, test database over 2 GB, or a process that does not come back after a fault.

## What to monitor during the run

The driver samples every minute into `samples.jsonl` (queue counts and oldest wait, worker heartbeat ages,
health alerts, memory per process, PostgreSQL connections and size, spend, recent crashes) and runs the
health check every 5 minutes. The Operations page of the API under test (port 8030) shows the same live.
`ledger.jsonl` lists every request and decision; `faults.jsonl` every fault; `logs/` each process's output.

## Fixes made while preparing the test

- **Stale heartbeat never cleared (F1).** Heartbeats are stored per `WORKER_ID` (default host + process id) and
  were never removed, so a killed worker left a `worker.stale` alert forever. Now a clean stop removes the
  worker's heartbeat, and the health check lists a heartbeat older than `worker_gone_s` (15 min) as `gone`
  instead of alerting, provided another worker is alive. With no live worker it still alerts.
- **False `worker.stale` during long steps (F4).** The liveness heartbeat was only written between jobs, so
  any step longer than 3 minutes (Claude Code steps can take 15) looked like a dead worker. The lease thread
  now refreshes it too.
- **Slow mock steps (F2).** `[mock:slow:<seconds>]` makes every step of a mock request take that long, so a
  kill lands inside a running step.
- Workers and the scheduler now also stop cleanly on Ctrl+Break (Windows), which the driver uses to stop `w2`.

## Dry run in the cloud workspace (2026-12-06, 11:00-12:00 UTC)

Linux, PostgreSQL 16 + pgvector, throwaway database, `--profile dry` with a real PostgreSQL restart. Every
fault ran and recovered: worker kill mid-step (request resumed after 64 s, no finished step rerun), API
restart, scheduler outage, pause, second worker and scheduler (stopped cleanly), idle-window worker kill,
PostgreSQL restart, emergency stop. 76 requests, 9 approval decisions, 210 jobs, $0, no tracebacks.

First report: 16/18. The two failures (S1, S2) were the checker's mistake: the scheduler outage was 3 min 23 s,
and the restart tick truncates to the minute and allows 120 s of grace, so the missed minutes were correctly
enqueued as late, on-time jobs and no catch-up was due. The checker now applies the same rule, and the dry
profile's scheduler outage (5.5 min) and pause (4 min) are long enough to force a real catch-up. With the fix
the same run reports **18/18 PASS**. A separate 5.5-minute scheduler outage on the same database gave exactly
one catch-up job (`run_once`, 3 missed) and one `schedule.missed_skipped` event (`skip`).

Not yet run on Windows: the PowerShell wrapper, Ctrl+Break stops and the memory reading via psapi.

# Worker runtime (Milestone 5, lane 2)

A standalone worker process that takes `request.run` jobs from the job queue and runs them through the
existing Orchestrator. Several workers can run at once. Code: `services/api/app/worker_runtime/`.
Interface it uses: `services/api/app/job_contract.py` (unchanged).

Status: wired by the integration branch (`milestone-5-ops-integration`). With `RUN_MODE=queue` the API passes
`make_launcher(queue)` to the Orchestrator; with the default `RUN_MODE=thread` it still uses `app/runner.py`.
Besides `request.run` the worker runs the $0 maintenance jobs `brain.sync` and `report.daily`
(`system_jobs.py`) and records a heartbeat every loop for the health check.

## Starting a worker

From `services/api`:

```
python -m app.worker_runtime --check   # check settings and the queue, then exit
python -m app.worker_runtime --once    # run at most one job, then exit
python -m app.worker_runtime           # run until Ctrl+C / SIGTERM
```

Ctrl+C or SIGTERM stops the worker **after its current job**. A second Ctrl+C stops it at once; the
job's lease then runs out and another worker continues the request.

## Settings (environment or `.env`, prefix `WORKER_`)

| Setting | Default | Meaning |
|---|---|---|
| `WORKER_QUEUE_FACTORY` | `app.job_queue:default_queue` | `module:function` that returns the JobQueue. |
| `WORKER_KINDS` | `request.run,brain.sync,report.daily,review.followup,lessons.weekly,backup.restore_test` | Job kinds this worker takes. |
| `WORKER_ID` | host name + process id | Name in leases and the audit log. |
| `WORKER_LEASE_SECONDS` | 300 | Lease length. Renewed every `WORKER_HEARTBEAT_S` (default: a third of the lease). |
| `WORKER_POLL_S` | 5 | Wait between queue checks when idle or paused. |
| `WORKER_PAUSE_POLICY` | `requeue` | What happens to a running job when the pause is switched on (below). |
| `WORKER_PAUSE_RETRY_S` | 300 | With `requeue`: when the job is tried again. |
| `WORKER_BUSY_RETRY_S` | 30 | Another worker is running the same request: try again after this. |

## What a worker does with one job

1. **Paused?** Then it claims nothing. (No new dispatch while paused.)
2. Claims a `request.run` job (payload `{"root_id": <request id>}`) and takes the **request lock**,
   so no other worker runs the same request at the same time.
3. **Recovers half-done steps.** A step left `in_progress` by a worker that died is set back to
   `todo` (it counts as an attempt; after `MAX_TASK_RETRIES` the request stops for the founder).
4. Runs the request step by step, exactly like `Orchestrator.run()`. Before each step it renews the
   lease and checks the pause switch. A heartbeat thread keeps renewing the lease during long steps.
5. Reports the result to the queue:

| Request ends as | Job |
|---|---|
| finished (review / done) or waiting for an approval | completed |
| blocked: budget cap, provider account problem (no credit, bad key), cut-off answer, refusal, QA, policy | **failed, not retried** — the founder must act; a retry would cost the same again |
| unexpected crash | failed, retried by the queue (audit `run.crashed`) |
| pause switched on | `WORKER_PAUSE_POLICY` (below) |
| lease lost (the job was given to another worker) | nothing more is written; the new owner continues |

## Pause: what happens to a running job (founder decision)

In every case the step that is already running **finishes**, then no new step and no model call
starts (this is how the pause switch already works, `app/control.py`). The setting only decides what
happens to the job afterwards:

- `requeue` (default): the job goes back to the queue and is tried again after `WORKER_PAUSE_RETRY_S`.
  While still paused, nobody claims it. This uses one of the job's attempts (`make_launcher` gives 5).
- `cancel`: the job is cancelled. Unpausing must start the request again (the integration PR makes
  "unpause" enqueue a new job, as `continue_all()` does today).

Stopping a model call halfway is not offered: the provider charges for it anyway and the answer is lost.

## Spend caps with several workers

Every model call reserves its worst-case cost **before** it is sent (`budget_guard.py`):
the cap check (the unchanged `Meter.guard()`) and the reservation happen under one lock shared by all
workers (a PostgreSQL advisory lock), and the reservation is committed before the lock is released.
So N workers together can never cross $1 per request, $5 per day or $40 per month (the founder's caps).
After the call, the reservation is replaced by the real cost. A failed call frees its reservation. If a
worker is killed mid-call, its reservation stays counted at the worst case (shown in `/usage` as
provider `reservation`): this can only block spending, never allow too much.

## Crash recovery and GitHub

If a worker is killed after the Developer's draft pull request was opened but before the job was
completed, the next worker re-runs that step. gitflow continues the existing `agent/req-<id>-<step>`
branch and finds the existing draft pull request, so there is still exactly one branch and one PR. The
Developer's tests still run in the isolated Docker test runner (no network, read-only workspace).

## Safety rules kept

Pause switch, spend caps, policy gate, vault path check, gitflow (`agent/*` branches and draft PRs
only, never `main`) and the test sandbox are unchanged; the worker only calls them. Tests use fake
model clients, a fake `gh`, a fake Docker and a local git repository: no real API is ever called.

## Tests

`services/api/tests/test_worker_runtime*.py` (29 tests) with `tests/fakes_jobqueue.py`.
Run `cd services/api && uv run pytest -q`.

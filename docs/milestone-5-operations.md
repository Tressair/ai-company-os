# Milestone 5 — running 24/7 (scheduler, health, deployment)

_Lane 3 of docs/MILESTONE_5_PLAN.md. Written 2026-12-05. Nothing here is switched on yet: the founder
decides which host runs it, which schedules go live and where alerts go (see "Needs you" at the end)._

## 1. The three processes

| Process | Command (from `services/api`) | What it does | Built by |
|---|---|---|---|
| API | `uv run uvicorn app.main:app --host 127.0.0.1 --port 8010` | dashboard backend, as today | already exists |
| Worker | `uv run python -m app.worker_runtime` | takes jobs from the queue and runs them | Lane 2 |
| Scheduler | `uv run python -m app.job_scheduler` | turns enabled schedules into queued jobs | Lane 3 (this) |

Plus one check that runs on a timer, not all the time:

| Check | Command | Result |
|---|---|---|
| Health | `uv run python -m app.job_scheduler.health` | prints JSON; exit code 0 = healthy, 1 = alert, 2 = the check could not run |

All three processes talk only to PostgreSQL. None of them opens a port except the API, and the API
listens on 127.0.0.1 only. Nothing is reachable from the internet.

## 2. How the scheduler behaves

- **Schedules** have a key, a job kind, a 5-field cron expression and a time zone (default
  `Europe/Rome`). Cron is evaluated in that time zone, so "03:15" stays 03:15 in summer and winter.
  On the night the clocks jump forward, a time inside the skipped hour does not run that night; on
  the night the clocks go back, a time inside the repeated hour runs once.
- **Every default schedule ships disabled.** Today there are two:

  | Key | Kind | When (Europe/Rome) | If missed | Status |
  |---|---|---|---|---|
  | `brain-sync-nightly` | `brain.sync` | 03:15 every day (after the 03:00 backup) | `run_once` | disabled |
  | `daily-report` | `report.daily` | 07:30 every day | `skip` | disabled |

  A disabled schedule never creates a job. Turning one on later does not catch up the time it was off.
- **One job per occurrence.** Each job's idempotency key is `schedule:<key>:<UTC time>`
  (`occurrence_key` in `app/job_contract.py`). Two scheduler copies running at once, or a scheduler
  restarting in the middle of a tick, still produce exactly one job. If that job already succeeded,
  the queue hands back the finished job and nothing runs again.
- **Missed runs.** The scheduler remembers, per schedule, the last moment it looked (a "cursor",
  stored in the existing `settings` table, so no new migration). After a restart:
  - `run_once`: everything missed becomes **one** catch-up job (for the latest missed time; the job
    payload says `catch_up: true` and how many were missed);
  - `skip`: nothing is queued; an audit event `schedule.missed_skipped` records what was skipped.
  A tick lost for up to 2 minutes is not "missed" — it just runs late.
- **Pause.** While the founder's global pause is on, the scheduler queues nothing at all and does not
  move its cursors. After unpausing, the paused time counts as missed and the policy above applies.
  The pause switch is read fresh on every tick.
- **Audit.** Every queued job, catch-up, skipped run and invalid schedule is written to the audit log
  (actor `scheduler`).
- **First start** never back-fills: a schedule the scheduler has never seen starts from "now".

Check the schedules without starting anything: `uv run python -m app.job_scheduler --check`.
Run a single tick and see what it did: `uv run python -m app.job_scheduler --once`.

### Event triggers (phase 5.5)

Besides schedules, the scheduler process polls **event triggers** on every tick (`app/job_events.py`).
An event becomes a job through the same queue, with the idempotency key `event:<type>:<id>`, so two
scheduler copies or a restart still give one job per event.

| Trigger | Event | Job | How it is found | Status |
|---|---|---|---|---|
| `vault-changed` | `vault.changed` | `brain.sync` | fingerprint of the vault notes (path, size, time); fires once the vault has been quiet for 2 minutes | disabled |
| `pr-merged` | `pr.merged` | `review.followup` | the agents' pull requests from the last 30 days, checked with `gh pr view` at most every 10 minutes | disabled |

- **Every trigger ships disabled.** Switch them in Operations → Event triggers (`POST /ops/triggers/{key}`,
  founder only, audited `trigger.enabled` / `trigger.disabled`).
- **No back-fill.** The first poll after switching on only records what is already there (the vault as
  it is, the pull requests already merged). Switching off forgets that, so switching on again starts fresh.
- **Pause.** While the global pause is on, nothing is polled or queued; a change made during the pause
  is picked up after it.
- **`review.followup`** is read-only and costs nothing: it reads the merged pull request with `gh pr view`
  and records `review.followup` in the audit log (files changed, sensitive paths such as `infra/` or
  `app/budget.py`, code without tests, large change, the request's QA verdict, and `needs_a_look`).
  It posts nothing to GitHub and calls no model. The worker takes it by default (`WORKER_KINDS`).
- Audit: `event.enqueued` per job, `trigger.failed` when a watcher fails (the other triggers keep going).
- No migration: switches and watcher state are rows in the `settings` table.

## 3. Health check and alerts

The health check reads the queue numbers (`stats()`: count per state and the age of the oldest due
queued job) and the worker heartbeats, and raises:

| Alert | Meaning | Default limit |
|---|---|---|
| `worker.stale` | a worker has not sent a heartbeat for too long | 180 s |
| `worker.none` | jobs are waiting and no worker has ever sent a heartbeat | — |
| `queue.stuck` | the oldest due job has waited too long | 900 s |
| `job.held_too_long` | one worker has held a job longer than this since claiming it: a hung step (the lease thread keeps the lease and the worker heartbeat fresh, so no other alert fires). Also raised while paused | 2700 s (`--job-max-leased-s`) |
| `queue.backlog` | too many jobs waiting | 50 |
| `queue.growing` | waiting jobs rose by this many since the previous check | +10 |

A heartbeat older than 15 minutes (`--worker-gone-s`) while another worker is alive is listed under
`gone` instead of raising `worker.stale`: that worker was replaced, for example killed and restarted under a
new process id. With no live worker it keeps alerting. A worker that stops cleanly removes its own heartbeat.

While paused, workers start nothing by design, so the three queue alerts are not raised (the numbers
are still shown, with `paused: true`). A dead worker is still reported.

Limits can be changed per run, e.g. `--worker-stale-s 300 --queue-max-age-s 1800`.

**Where alerts go:** today to the screen (JSON) and to the audit log (`health.alert`), so the Activity
Feed shows them. The destination is pluggable (`AlertSink` in `app/job_scheduler/health.py`); a push
or email destination is a founder decision and is not built. If the check itself cannot run (database
down, queue missing), it exits with code 2 and says why, without ever printing a database password.

Workers report heartbeats with `SettingsHeartbeatStore.beat(worker_id)` (Lane 2 calls it every loop,
also while idle or paused). The integration PR mounts the same report at a `GET /health/ops` endpoint
(`health_payload`), so the dashboard can show it.

## 4. Running it on Windows today

PostgreSQL already runs in Docker Desktop. Docker Desktop must be running (its auto-start is off),
exactly as for the nightly backup.

1. Open three PowerShell windows in `services\api`:
   - `uv run uvicorn app.main:app --host 127.0.0.1 --port 8010`
   - `uv run python -m app.worker_runtime`
   - `uv run python -m app.job_scheduler`
2. Health check by hand: `uv run python -m app.job_scheduler.health` (or on a timer, see below).
3. Stop any of them with Ctrl+C. The scheduler stops cleanly; a running worker step finishes its
   current call first (Lane 2).

### Scheduled tasks and the watchdog (founder approved 2026-12-07; plan steps C1 and C3)

`infra\milestone5\install-tasks.ps1` registers the processes as Windows scheduled tasks
(Task Scheduler is part of Windows; nothing is installed):

| Task | Runs | When |
|---|---|---|
| `AI Company OS - API` | uvicorn on 127.0.0.1:8010 | at log-on; restarts 1 min after a crash |
| `AI Company OS - worker` | `python -m app.worker_runtime` | at log-on; restarts 1 min after a crash |
| `AI Company OS - scheduler` | `python -m app.job_scheduler` | at log-on; restarts 1 min after a crash |
| `AI Company OS - watchdog` | `python -m app.watchdog` | every 5 minutes |
| `AI Company OS - dashboard` (only with `-Dashboard`) | `npm run dev` on 127.0.0.1:3000 | at log-on |

Each task runs hidden through `infra\milestone5\run-service.ps1`, which writes `logs\<name>.log` and
`logs\<name>.pid` in the repository (git-ignored). No time limit, never two copies of one task.

```
.\infra\milestone5\install-tasks.ps1 -WhatIf      # show what would be registered
.\infra\milestone5\install-tasks.ps1 -Start       # register and start (stop the terminal copies first)
.\infra\milestone5\install-tasks.ps1 -Uninstall   # stop and remove
Get-ScheduledTask -TaskName "AI Company OS - *" | Select TaskName, State
```

**Watchdog (self-repair).** Every 5 minutes `app.watchdog` checks and repairs:

| Problem | Repair |
|---|---|
| PostgreSQL does not answer | `docker restart ai-company-postgres` |
| API does not answer on `/health`, or its task is not running | end its process tree, run the task again |
| worker or scheduler task not running | run the task |
| `worker.stale`, `worker.none` or `job.held_too_long` | restart the worker (`worker.stale` only when no other worker is alive: a replaced worker's entry stays stale for 15 min); the held job's lease runs out and the next worker resumes it |

Every repair is in the audit log (`watchdog.repaired`, actor `watchdog`). The founder gets a Windows pop-up
(built-in notifications, and `watchdog.escalated` in the audit log) only when a repair fails, does not
take, or the same part needed more than 3 repairs within an hour. Then the watchdog leaves that part alone
for 30 minutes, because repeated repairs point to a bug. The repair history is in
`logs\watchdog-state.json`, so it works while PostgreSQL is down. `uv run python -m app.watchdog --dry-run`
shows what it would do. It never touches budgets, approvals, schedules, the pause switch or data.

**Slow starts (start-up grace, 10 minutes).** The tasks run at normal priority (4). A running API, worker or
scheduler that started, or that the watchdog restarted, less than 10 minutes ago is left alone; so is every part
for 10 minutes after Windows boots (its `logs\<name>.pid` is still from before the boot until its runner writes a
new one). A task that is not running is started at once, and PostgreSQL has no grace. The first watchdog run is
10 minutes after `install-tasks.ps1`. A restart ends the runner's whole process tree, including a child started
while it was being ended: the first live install (2026-12-07) had three workers running because of that.

Same limit as the nightly backup: everything runs only while the founder is signed in and the PC is on.

Running the processes in Docker on the PC instead (needs the image build, a one-off download of the
Python base image):

```
docker compose -f docker-compose.yml -f infra/milestone5/compose.yml config         # check the file
docker compose -f docker-compose.yml -f infra/milestone5/compose.yml up -d --build api scheduler
docker compose -f docker-compose.yml -f infra/milestone5/compose.yml run --rm health
```

The overlay (`infra/milestone5/compose.yml`) keeps the base file's rules: ports on 127.0.0.1 only,
values from the git-ignored `.env`, PostgreSQL unchanged. The containers run read-only, as a
non-root user, with all Linux capabilities dropped. **The Docker socket is never mounted into the
worker**, so a containerised worker cannot start the isolated test runner or Claude Code — Developer
jobs keep running on the PC until the founder decides otherwise.

## 5. Running it on an always-on host later

What changes: the PC no longer needs to be on. What stays: everything bound to 127.0.0.1 or the
private network, no public ports, `.env` on the host only, backups still nightly.

1. A small Linux machine (always-on mini PC at home, or a small cloud VM) with Docker.
2. Copy the repository and `.env`; `docker compose -f docker-compose.yml -f infra/milestone5/compose.yml up -d --build`.
   Restart policy `unless-stopped` brings everything back after a reboot.
3. Health check every 5 minutes from the host's timer (cron or a systemd timer):
   `docker compose ... run --rm health`. Exit code 1 or 2 means "look at it".
4. Remote access only through Tailscale (or Cloudflare Access), as planned in docs/SECURITY.md §5.
5. Backups: the same `pg_dump -Fc`, plus the off-site copy planned for Phase 4. Run the restore drill
   (section 6) once a month.
6. Developer jobs (Claude Code + test runner) need a decision: keep them on the PC, or run a worker on
   the host with its own sandbox. Not decided here.

## 6. Restore drill

`infra/milestone5/restore-drill.sh` (Linux / Git Bash) and `infra\milestone5\restore-drill.ps1`
(Windows) prove a backup can be restored without losing schedules or queued jobs and without redoing
finished work. They never touch the live database:

1. start a throwaway `pgvector/pgvector:pg16` container (`aico-restore-drill`, 127.0.0.1:5544, random
   password that is never saved);
2. migrate it (`alembic upgrade head`);
3. seed known state: one succeeded job, one queued job, a scheduler cursor, the schedules;
4. back up with `pg_dump -Fc` (as `infra/backup.ps1`);
5. drop and recreate the database;
6. restore with `pg_restore --clean --if-exists` (as `infra/restore.ps1`);
7. verify: schedules unchanged, queued job still queued, succeeded job still succeeded **and**
   re-enqueueing its occurrence returns that same finished job (no redo), cursor back.

The container is removed at the end. Exit code 0 = passed, 1 = failed, 2 = could not run.
`--from-backup backups/aico_<stamp>.dump` (`-FromBackup` on Windows) also restores a real nightly backup
into a second throwaway database and lists the row counts, which is the monthly restore test.
The drill checks (`app/job_scheduler/drill.py`) refuse any database whose name does not contain
"drill" or "test".

The drill needs Lane 1's queue: until it is merged, step 3 stops with exit code 2.

## 7. Costs (questions for the founder — nothing bought)

| Option | One-off | Monthly | Notes |
|---|---|---|---|
| Keep the PC (today) | 0 | electricity only | stops when the PC sleeps, is off, or the founder logs out |
| Always-on mini PC at home | hardware | electricity | same house network; Tailscale for remote access |
| Small cloud VM | 0 | provider price | data leaves the PC; needs the off-site backup and Tailscale anyway |
| Off-site backup storage | 0 | small storage fee | planned for Phase 4 |
| Push / email alerts | 0 | 0 to small | depends on the service chosen |

Model spend is unchanged: scheduled jobs go through the same worker and the same hard caps ($1 per
request, $5 per day, $40 per month; enforced by Lane 2 before every call) as requests from the
dashboard. `brain.sync` makes no cloud model call (embeddings are computed locally).

## Needs you (founder)

1. **Host:** keep the PC, buy an always-on mini PC, or rent a cloud VM? (recurring cost)
2. **Which schedules go live**, and their times: `brain-sync-nightly` 03:15, `daily-report` 07:30.
3. **Missed-run behaviour** per schedule: proposed `run_once` for brain sync, `skip` for the daily report.
4. **Alert destination:** audit log only (today), or also push / email — and which service.
5. **Health-check timer:** every 5 minutes via Windows Task Scheduler on the PC?
6. **Developer jobs on an always-on host:** keep them on the PC, or a separate sandboxed worker.
7. **Restore drill:** run it once after Lane 1 is merged, then monthly.

# Milestone 5 go-live checklist (founder's Windows PC)

_Written 2026-12-06 from the Milestone 5 code merged to `main` in #22 (merge commit `3164769`). Run it only with the founder at the PC: it changes the live database._

What this does: moves request runs from the API's in-memory thread to the durable PostgreSQL job queue, with a separate worker and scheduler. Every default schedule stays **off**. Plan about 45 minutes. Each step says what you should see; if you don't see it, stop and go to **Rollback**.

All commands are PowerShell, run from the project folder unless a step says `services\api`.

---

## 0. Before you start

- [ ] PR #22 is merged into `main` (done 2026-12-06).
- [ ] Any other open Milestone 5 PR that changes worker, scheduler or health-check code (at the time of writing #25) is either merged or deliberately left out. Go live from one known `main` commit and write its hash down.
- [ ] Docker Desktop is running (its auto-start is off) and `docker ps` lists `ai-company-postgres` as healthy.
- [ ] You know your `.env` is in the project folder (it holds `FOUNDER_TOKEN` and the database password).
- [ ] Set up a helper for the API calls below (one PowerShell window, keep it open):

```powershell
$token = ((Get-Content .env | Select-String '^FOUNDER_TOKEN=').Line -split '=', 2)[1].Trim()
$h = @{ Authorization = "Bearer $token" }
$api = 'http://127.0.0.1:8010'
$pgUser = 'aico'; $pgDb = 'aico'   # change if your .env uses other POSTGRES_USER / POSTGRES_DB
function Get-AicoCounts([switch]$WithJobs) {
    $tables = 'projects','agents','tasks','messages','artifacts','knowledge_docs','knowledge_chunks','approvals','audit_log','integrations','model_usage','settings'
    $q = ($tables | ForEach-Object { "select '$_' as t, count(*) as n from $_" }) -join ' union all '
    if ($WithJobs) { $q += " union all select 'jobs', count(*) from jobs union all select 'schedules', count(*) from schedules" }
    docker exec ai-company-postgres psql -U $pgUser -d $pgDb -At -F ' ' -c $q
}
```

`Get-AicoCounts` only reads (exact `count(*)` per table). Add `-WithJobs` once migration 0006 is applied.

## 1. Get the merged code

```powershell
git checkout main
git pull
cd services\api; uv sync; cd ..\..
```

- [ ] `git log --oneline -1` shows the merge of #22.
- [ ] `uv sync` finishes without errors (#22 adds no new packages, so it should change nothing).

## 2. Pause and let running work finish

Pausing first means nothing is mid-step when the run mode changes. A running step finishes; no new step or model call starts.

```powershell
Invoke-RestMethod -Method Post "$api/system/pause" -Headers $h -ContentType 'application/json' -Body '{"paused": true, "reason": "Milestone 5 go-live"}'
Invoke-RestMethod "$api/system/status" -Headers $h | ConvertTo-Json -Depth 5
```

(or use the pause switch in Command Center)

- [ ] `pause.paused` is `true`.
- [ ] Repeat the status call until `runner.running` is empty and `runner.queued` is `[]`.
- [ ] Note which requests are waiting (Command Center → Requests). When you unpause in step 10, **every** waiting request continues.
- [ ] Record the starting counts: `Get-AicoCounts | Tee-Object counts-before.txt`. These are the numbers to compare against after the migration.

## 3. Stop the API and the dashboard

- [ ] Ctrl+C in the API window (`uvicorn ... --port 8010`).
- [ ] Ctrl+C in the dashboard window (`npm.cmd run dev`).

## 4. Back up the database

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File infra\backup.ps1
```

- [ ] It prints `Backup written: ...\backups\aico_<stamp>.dump (<size> bytes)`. Write the file name down: it is your rollback point.

Recommended (about 2 minutes, never touches the live database): prove this backup restores, in a throwaway container.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File infra\milestone5\restore-drill.ps1 -FromBackup backups\aico_<stamp>.dump
```

- [ ] Exit code 0 (`$LASTEXITCODE`), and the row-count table at the end lists your tables with sensible numbers.

## 5. Apply migration 0006

Migration 0006 only **adds** two tables (`jobs`, `schedules`); it does not touch existing rows.

```powershell
cd services\api
uv run alembic current        # expect: 0005
uv run alembic upgrade head
uv run alembic current        # expect: 0006 (head)
cd ..\..
docker exec ai-company-postgres psql -U aico -d aico -c "\dt (jobs|schedules)"
```

(Replace `aico` if your `.env` uses a different `POSTGRES_USER` / `POSTGRES_DB`.)

- [ ] `alembic current` says `0006 (head)`.
- [ ] `psql` lists both `jobs` and `schedules`.
- [ ] `Get-AicoCounts -WithJobs | Tee-Object counts-after-0006.txt` matches `counts-before.txt` for every existing table (the migration adds tables and changes no rows), and `jobs` and `schedules` are `0`.

## 6. Add the worker settings to `.env`

Add these lines (leave `RUN_MODE` alone for now):

```
WORKER_ID=pc-worker-1
WORKER_PAUSE_POLICY=requeue
```

- [ ] `WORKER_ID` is set **before** you run any worker command.

Why: without it, the worker names itself `<computer name>-<process id>`, a new name on every restart. On the #22 code a restarted worker's old name then shows as `worker.stale` forever; #25 (if merged) cleans that up, but a fixed name still keeps Operations and the audit log readable.

## 7. Start the worker (new PowerShell window, keep it open)

```powershell
cd services\api
uv run python -m app.worker_runtime --check
uv run python -m app.worker_runtime
```

- [ ] `--check` prints `worker pc-worker-1: settings ok, queue stats {...}, paused=True`.
- [ ] The long-running command starts and stays quiet (it claims nothing while paused, but sends a heartbeat every few seconds).

The worker runs on the PC itself (not in Docker) on purpose: Developer jobs need Claude Code and the Docker test runner, which the containerised worker cannot reach.

## 8. Start the scheduler (new PowerShell window, keep it open)

```powershell
cd services\api
uv run python -m app.job_scheduler --check
uv run python -m app.job_scheduler
```

- [ ] `--check` prints two `ok` lines (`brain-sync-nightly`, `daily-report`) with `enabled=False`.
- [ ] On first start it logs `default schedules created (disabled): brain-sync-nightly, daily-report`, then `scheduler started (tick every 60s)`.
- [ ] Do **not** switch any schedule on today. That is a separate decision.

## 9. Switch the API to queue mode and start it

In `.env`, add (or uncomment and change):

```
RUN_MODE=queue
```

Then start the API and the dashboard in their usual windows:

```powershell
cd services\api; uv run uvicorn app.main:app --host 127.0.0.1 --port 8010
```
```powershell
cd apps\web; npm.cmd run dev
```

Check from the helper window:

```powershell
(Invoke-RestMethod "$api/system/status" -Headers $h).run_mode           # expect: queue
$ops = Invoke-RestMethod "$api/ops" -Headers $h
$ops.queue_installed; $ops.workers; $ops.schedules | Format-Table key, enabled
```

- [ ] `run_mode` is `queue`.
- [ ] `queue_installed` is `True`.
- [ ] `workers` lists `pc-worker-1` with `seconds_ago` under 30.
- [ ] Both schedules show `enabled = False`.
- [ ] http://127.0.0.1:3000 → Operations page loads and shows the same.

## 10. Unpause

```powershell
Invoke-RestMethod -Method Post "$api/system/pause" -Headers $h -ContentType 'application/json' -Body '{"paused": false, "reason": "Milestone 5 live"}'
```

- [ ] The response lists `continued_requests` (the requests you noted in step 2; empty is fine if none were waiting).
- [ ] Each of them appears as a `request.run` job on the Operations page, and the worker window logs it picking them up.

## 11. Verify

```powershell
cd services\api
uv run python -m app.job_scheduler.health; "exit code: $LASTEXITCODE"
cd ..\..
```

- [ ] Health exit code is `0` and `alerts` is `[]`. (1 = an alert to look at, 2 = the check could not run.)
- [ ] Submit one small new request in Command Center. It shows as a job that goes `queued` → `leased` → `succeeded`, and the request reaches review or done as before. If `MODEL_MODE=live`, this costs real money, inside the usual $1 / $5 / $40 caps.
- [ ] Optional durability check: while a job is running, press Ctrl+C **twice** in the worker window, start the worker again, and confirm the same request finishes with one branch / one draft PR (the lease runs out after up to 5 minutes, then the worker continues it).
- [ ] Activity Feed shows the job events, and no `run.crashed` or `health.alert`.
- [ ] Final counts: `Get-AicoCounts -WithJobs | Tee-Object counts-live.txt`. Existing tables grow only by the requests and events you just created; `schedules` is `2` (both disabled); `jobs` is at least the number of requests continued in step 10 plus your test request (an approval or unpause can add a job for the same request).

**Live when** all boxes in steps 9 to 11 are ticked. Leave the three windows (API, worker, scheduler) running.

---

## Rollback

Pick the smallest level that fixes the problem.

### A. Back to thread mode (keeps all data, takes 2 minutes)

1. Pause (as in step 2).
2. Ctrl+C the worker (once, it stops after its current job) and the scheduler.
3. In `.env`, set `RUN_MODE=thread` (or delete the line).
4. Restart the API. `(Invoke-RestMethod "$api/system/status" -Headers $h).run_mode` says `thread`.
5. Unpause. Waiting requests continue in the API's background thread, exactly as before go-live.

The `jobs` and `schedules` tables stay in the database, unused and harmless.

### B. Also remove the queue tables

Only after A. This deletes every job and schedule row.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File infra\backup.ps1
cd services\api
uv run alembic downgrade 0005
uv run alembic current        # expect: 0005
```

Worker heartbeats and scheduler cursors live in the `settings` table and stay behind; they do nothing in thread mode.

### C. Full restore from the step 4 backup

Only if data itself looks wrong. **Everything written after the backup is lost.**

1. Do A first and stop the API.
2. Take one more backup of the current state (`infra\backup.ps1`) in case you need something from it.
3. `powershell -NoProfile -ExecutionPolicy Bypass -File infra\restore.ps1 -File backups\aico_<stamp>.dump`
4. `cd services\api; uv run alembic current` should say `0005`. Start the API (thread mode).

---

## Things to know once live

- **The worker and scheduler only run while the PC is on and you are logged in**, and Docker Desktop is running. If they are down, requests wait in the queue and run when the worker starts again; nothing is lost. Auto-start through Windows Task Scheduler is a separate, optional step.
- **Unpausing continues every waiting request**, which creates new jobs.
- **Cancelling a job does not cancel its request.** Emergency stop on the Operations page = pause plus cancel all queued jobs; a running job finishes its current step first.
- **Schedules ship off.** Switching `brain-sync-nightly` (03:15) or `daily-report` (07:30) on is a separate decision, made on the Operations page.
- **The 24-hour reliability test has not been run yet.** Until it passes, treat continuous operation as not yet production-ready.
- If you ever see `worker.stale` for a name other than `pc-worker-1` (for example from a worker run before `WORKER_ID` was set), remove that leftover entry:
  `docker exec ai-company-postgres psql -U aico -d aico -c "delete from settings where key = 'worker.heartbeat:<that name>'"`

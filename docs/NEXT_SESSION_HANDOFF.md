# Next session handoff

_Read this first in a new session, then resume from "Exact next step". Update it at every checkpoint._

## Start here (2026-12-11 ~20:30 Europe/Rome)

Checked against the live PC database, GitHub and the local sessions on 2026-12-11. It replaces the 2026-12-08 "Start
here" below where the two differ. Check the live state again before you report status.

### Where things stand
1. **Milestones 5 and 6: done and live.** Nothing changed since 2026-12-08.
2. **Milestone 7: live on the PC.** `main` is at `09853dc` (#93, skill playbooks and the
   docs-only n8n help for the Developer, merged 2026-12-11); the API and worker still need a restart onto it. Alembic head 0009.
   - `shopify-refresh` and `n8n-refresh` run every hour and succeed. The founder switched them and `tressair-weekly`
     on from Operations on 2026-12-08 19:53 UTC.
   - Store writes are on through the confirmed gates (`STORE_WRITES_ENABLED` has no line in `.env`, so the default
     applies). The first gated store change was applied on 2026-12-11 at the founder's go.
   - Phase 7.4 is still not live: `n8n` is not in `LIVE_PROVIDERS`, and no workflow is allowed. Every TRESSAIR n8n
     workflow stays unpublished until the founder decides.
3. **Paid OpenAI: on** since 2026-12-08 ~20:58 (founder: "Switch on the OpenAI"). `LIVE_PROVIDERS=anthropic,openai,
   claude-code`. OpenAI has made 3 calls since then ($0.04, last on 2026-12-08). Month to date all models: about $1.49
   of the $40 cap.
4. **`weekly-lessons` is on.** The founder switched it on from Operations on 2026-12-08 16:27 UTC (audit log). Its first
   run on 2026-12-11 18:00 proposed two memory notes (Engineering and Research, week 50). They wait for the founder's
   approval in the dashboard.
5. **The daily report has not run since 2026-12-08.** The PC was off or asleep at 07:30 on 9, 10 and 11 December
   (scheduler gaps in the audit log). `daily-report` skipped missed runs, so no report was made. Founder's yes 2026-12-11:
   it now uses `run_once` (one catch-up report when the PC wakes); live after the next scheduler restart.
6. **Backups:** nightly DB backup, a weekly encrypted project snapshot (Saturdays 02:15) and a one-time check task for
   12 December 05:12 are registered. The details are in the local handoff notes, not in this repository.

### Work in progress elsewhere (do not duplicate)
- The coordinator's "Catch up on Claude Code work" thread carries out the approved store page and n8n archive work.
- A local session ("ChatGPT pinned chats review") reviewed the pinned ChatGPT chats and is updating the Codex TRESSAIR
  workflow prototype onto current `main` as the screen design for the Founder-to-Execution Bridge (merged as #94).
- Agreed order from that review: prototype to a draft PR, then the Bridge (approval binding before work is queued),
  then self-improvement and adaptive agents, then a Claude Code versus Codex comparison.

### Open for the founder
- Weekly lessons: done. The founder approved both week-50 proposals (Engineering, Research) on 2026-12-11; they are in `Lessons-Learned/`.
- 7.4: whether to add `n8n` to `LIVE_PROVIDERS` and allow any workflow.
- The old Claude project on the first account: all 19 threads and the project chat (to message 137) were read on
  2026-12-11. Every thread's work is merged or done, except the n8n rework below. The agents' fine-grained GitHub token
  (thread "Plan remaining work") is set on the PC.

### n8n workflow rework (founder, 2026-12-08)
- The founder asked for the TRESSAIR n8n workflows to be improved and reprogrammed, starting Saturday 12 December after
  the 05:00 usage reset. The audit plan found: about a third invisible to the agents, half still naming a retired
  product, and some webhooks that anyone with the address can trigger. Six workflows were archived on 2026-12-11 with
  backups first. The rest of the rework has not started. Publishing any workflow still waits for the founder.
- The plan's "new things to build": one product profile that every workflow reads (no product name inside a workflow),
  a daily retired-words check, run reports from n8n to the dashboard, a Workflow QA agent, and a rebuilt WhatsApp
  support flow for the current product.
- The thread that owns this ("Improve the 35 TRESSAIR n8n workflows") is in the old project on the first account and
  said it starts there on Saturday 05:00. Check that thread before starting the same work from this account, so it
  isn't done twice.

### Gaps found (2026-12-12 ~01:50, checked on the live PC and `main`)
What AI Company OS still lacks. Founder-gated items are marked; the rest is repo work any session can pick up.

**Backups**
- The weekly encrypted snapshot (`infra/project_snapshot.py`), the recovery script (`infra/recover_encrypted_backup.py`),
  its test and `infra/RECOVERY-KIT.md` run on the PC but are not in the repository, so CI never tests them and a
  rebuilt PC would not have them. Add them (no secrets, no paths) in a PR.
- Only one restore test has ever run (2026-12-08). The watchdog queues the next one after 30 days; nothing tests the
  encrypted snapshot restore on a schedule.
- The off-site copy is made by the watchdog after each backup, not by the backup task: 4 catch-up uploads in 3 days.
  It works, but a backup can sit without an off-site copy for up to ~3 hours.
- The one-time "December 12 backup checkpoint" task (05:12) has not run yet. Check its result after 05:12.

**Schedules**
- Every schedule needs the PC awake. It was off or asleep at 07:30 on 9–11 December, so the daily report missed three
  days. `daily-report` now catches up once (`run_once`); confirm today's 07:30 run. There is no wake timer or power
  setting that keeps the PC on (founder's call: change power settings, or accept catch-up runs).
- `shopify-refresh` and `n8n-refresh` still use `skip`, which is right for hourly refreshes.

**Tests**
- The dashboard (`apps/web`) has one test file (the prototype). No page or component tests and no dashboard test job in CI.
- No end-to-end test runs the scheduler, worker and a real schedule together after a restart (only unit tests and the
  M5 restart acceptance test).

**Docs**
- This handoff still carries the superseded 2026-12-08 "Start here" and long checkpoint history below. Trim it to the
  current state and move the history to `docs/CHANGELOG.md`.
- The backup and off-site setup is only in local notes (see the Backups item above).

**Live state**
- The live PC folder is on the branch of PR #102 (research notes), not on `main`. Its services run that code. Merge
  or switch back to `main` before the next restart.
- 7.4 (n8n live) and the n8n workflow rework are still open (see the sections above; both founder-gated).

## Start here (2026-12-08 ~12:00 Europe/Rome, superseded where the 2026-12-11 section differs)

This section is complete on its own: a new chat can resume from it without asking the founder again. The older
sections below are the detailed history; the Obsidian note `Codex-Handoff\Current Handoff.md` has the same text. Before reporting any status, check the live state first (git log on `main`,
open PRs, the project threads, `/ops` on the PC): notes go stale within hours.

### Where things stand
1. **Milestone 5 (go-live + 24 h reliability test): done.** Phases 5.3–5.8 merged (#36, #44, #50, #54, #57, #58, #59).
2. **Milestone 6 (operational readiness): done 2026-12-08.** PRs #63–#65, #67–#69, #72–#75, #77. Hosting stays on the PC.
3. **Milestone 7 (TRESSAIR on Shopify + real n8n): built 2026-12-08** (plan: docs/MILESTONE_7_PLAN.md), one PR per phase:
   7.1 Shopify (#79), 7.2 hourly refresh + daily report section (#81), 7.3 n8n status (#82),
   7.4 n8n actions via allow-list + approval (#83), 7.5 gated store-change door (#84; **on by default** since the
   read-and-write change, see item 4),
   7.6 TRESSAIR research proposals + weekly note (#85, merged; main `506c325`). All code is ready; **nothing is live until the PC rollout
   and the founder's setup steps below are done.**
4. **Store-change gates: confirmed by the founder 2026-12-08** (decision card): text, tags and images apply by
   themselves; price changes up to 10 % and stock changes apply by themselves within a daily limit; everything else
   waits for the founder; payments are always refused. **Founder rule 2026-12-08 16:43 UTC: no read-only setups.**
   One Shopify app with read and write scopes (products, inventory, orders), n8n key with read and write scopes,
   `STORE_WRITES_ENABLED` on by default; no separate write app.
5. **Phone app (#76): installed** and working over Tailscale (`tailscale serve` only, **never `funnel`**).
6. **Off-site backup:** on (Google Drive folder "AI Company OS backups"); restore drill passed 15/15 tables.
7. **Paid OpenAI: off** (`LIVE_PROVIDERS=anthropic,claude-code` on the PC since 2026-12-08 10:43); Strategy answers
   are simulated until the founder says otherwise.
8. **Fine-grained GitHub token:** done, expires 2027-03-08 (the watchdog warns 14 days ahead).

### PC rollout for Milestone 7 (local PC session owns this)
1. `git pull` on `main`; in `services/api`: `uv sync --locked`, then `uv run alembic upgrade head` (migrations 0008
   and 0009; 0009 changes the TRESSAIR project and n8n rows from "read-only" to read and write).
2. Restart worker, API and scheduler one at a time.
3. When the founder hands over the values, add to `.env` (never in chat or the repo): `SHOPIFY_SHOP`,
   `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET` (one app, read and write); `N8N_BASE_URL`, `N8N_API_KEY` (read and
   write scopes); optional `N8N_WEBHOOK_SECRET`. Remove any `STORE_WRITES_ENABLED=false` line (writes are on by
   default through the gates) and any old `SHOPIFY_WRITE_CLIENT_ID` / `_SECRET` lines. Restart API and worker, then check `/ops` shows Shopify and n8n as connected.
4. Run brain-sync (`uv run python -m app.cli brain-sync` in `services/api`).

### Founder steps (when they want)
- Step-by-step page for the keys: `docs/SHOPIFY_N8N_KEYS.md`; the Codex brief that guides the founder through it:
  `docs/CODEX_TASK_SHOPIFY_N8N_KEYS.md` (2026-12-08).
- Make the Shopify Dev Dashboard app with read and write scopes (read_/write_ products, inventory, orders), install it
  on the store, and put the Client ID and secret into the PC's `.env`.
- Make the n8n API key with read and write scopes and put it into the PC's `.env`.
- Switch on the schedules `shopify-refresh`, `n8n-refresh` and `tressair-weekly` (Operations > Schedules).
- To let the system start allowed n8n workflows (7.4): add `n8n` to `LIVE_PROVIDERS` and allow a workflow on the page; none is allowed yet.

### On hold or off until the founder says so
- Paid OpenAI for the Strategy agent. `weekly-lessons` schedule, `pr.merged` rule, cheap/private model routes, local Ollama.
- Every TRESSAIR n8n workflow stays off; the system never switches them on.
- Store writes (see item 4).

### Standing rules
- Claude merges PRs (the founder does not), only after CI is green **and** the Codex review has fully finished.
- No paid installs or services without approval. Budget caps $40 month / $5 day / $1 task never change.
- The repository is public: no secrets, keys, email addresses, personal data or TRESSAIR store data in commits.
- Brand is always spelled **TRESSAIR**.
- The founder pre-approves Claude's recommendations; steps that cannot be undone (production, store writes,
  payments, outside messages) still wait for their go. Payments are refused, always.
- Only the local Claude Code session on the PC touches the live PC.
- When work needs to continue, open a new thread proactively. Verify the live state before reporting status.
- After substantial work, update this file and the Obsidian Current Handoff note, then run brain-sync on the PC.

### Next steps, in order
1. PC session: the Milestone 7 rollout above, then brain-sync.
2. Founder: the setup steps above; then the PC session checks `/ops` and the first daily report with TRESSAIR figures.
3. Later (not started): the Shopify write app and live store changes behind the gates; phone push notifications;
   a mini PC if TRESSAIR must stay up all the time.

> Brain-sync must run on the PC after this update. Owned by the local PC session.

## Standing rule: who touches the live PC (founder, 2026-12-08: "Yes, add the rule")
- Only the live-stack session (the Claude Code session on this PC that runs the rollouts) pulls into the live checkout,
  restarts services or changes settings on the live PC.
- Other agents, Codex / ChatGPT included, do not restart services, change `.env` or switches, or pull into the live
  checkout unless the founder asks them directly.
- Codex opens pull requests only when the founder asks. The coordinating Claude session merges them once CI is green.

## Last verified checkpoint
- **Date:** 2026-12-08
- **Live on the PC (2026-12-08 07:05 local): `main` `6ed7390`** (#77; Milestone 6 closed). Rollouts today by the PC session,
  each onto the newest `main`, restarting through the tasks one at a time (one copy each, `/ops` health ok, queue empty
  first):
  - 04:40–04:42: API, worker and scheduler onto `20207c0` (#66 agents' GitHub token, M6 6.1–6.4). `uv` installed
    `cryptography` on start.
  - 06:08–06:09: API, worker and scheduler onto `fa4011b` (#72, #73 token health checks, #74).
  - 07:05: worker and API onto `6ed7390` (#77).
  - No restart needed: #75 (`backup.ps1`, pulled 06:18) and #76 (phone app, pulled 06:24). The dashboard is the
    founder's own `next dev` on 127.0.0.1:3000 and recompiled #76 itself (pages, `/manifest.webmanifest`, `/sw.js` and
    `/offline.html` answer 200).
  - Outside these sessions: Codex (ChatGPT) pulled `main` and restarted the API and worker at 04:53–05:03. It also
    switched on the off-site copy and the `vault.changed` rule (docs/CHATGPT_CODEX_REVIEW.md, section B).
  - An API task start at 06:43 was not the PC session or the watchdog. It was probably Codex (same code; Windows task
    history is off).
  - Only the PC session restarts live services (agreed with the coordinating session 2026-12-08).
- **`main`:** `d9a93c7` = #48 (task runner writes the logs; no repair loop on a replaced worker) on top of `7d96ffb` = #47 and
  `bea920e` = #46 (watchdog start-up grace, priority 4), `0b208b0` = #45 and `b9ee926` = #43 (talk time), `81c8fea` = #44 (phase 5.4
  escalations), `9fa4e98` = #42; live on the PC since 2026-12-07 19:39–19:50 (checkpoint item 15); API, worker and scheduler restarted onto `9bd6809`
  (with #50, phase 5.5; event rules off) at 20:15–20:17, one copy each, health ok; the watchdog's 20:30 run left the live
  worker alone while the replaced worker's entry was still stale (the #48 fix, confirmed live). Before: `5eea53a` = #39 (docs sync; schedules record their last run) on top of `6efd4d0` = #38 (handoff) on top of
  `8549f2f` = #37 (reboot-proof processes, watchdog), #36 (phase 5.3) and #33 (directive v3.0), merged
  by Claude 2026-12-07 18:04–18:17 local (founder's standing rule since 2026-12-07: Claude merges once CI is green), on top of `d54060b` = #35 (C2 brain-sync fix, full run record) on top of
  `3ac89a1` = #32 (handoff) on top of `760c7bf` = #31 (checker S1/C2 fixes) on top of `702e631` = #28 (reliability driver fixes), #29 (dry-run checker / timings) and #23 (go-live docs)
  merged on top of `15d0380` (#27). Earlier: #22 = Milestone 5 code.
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
     `reliability\dry-20261206-1248` there. Finished 13:48: **PASS 18/18**, not aborted (209 jobs, 76 requests,
     9 decisions, pickup p95 7.2 s, $0, 122 health checks, PostgreSQL restart included). It ran on the code before
     the C2 fix below, so its C2 line (+0.1 MB, launcher only) proves nothing; every other line stands.
     The live stack (API 8010, worker, scheduler) came through the PostgreSQL restart on its own: health ok.
     A fresh 1-hour dry run on the fixed code runs after #28 merges, mainly for C2; its result goes in this file.
  7. **Memory check C2 was blind on Windows (fixed in #28):** the driver measured `sys.executable`, which in a uv
     venv is a ~5 MB launcher that runs the real interpreter as a child (live: API 5 → 95 MB, worker 5 → 269 MB,
     scheduler 5 → 75 MB). `procs.tree_rss_mb` now sums the process and its descendants; test
     `tests/test_reliability_procs.py`. The 12:48 dry run still used the old code, so its C2 line proves nothing.
  8. **Collision, 13:52–13:57:** three sessions were asked to run the fresh dry run on `main` `702e631` (#28 + #29)
     within minutes. Each `-Prepare -Reset` drops `aico_reliability` under any run in progress: runs 1352 (aborted)
     and 1354 (never started) are void. **One session only runs the reliability test; never reset while one runs.**
  9. **Dry run `reliability\dry-20261206-1356` (main checkout, `702e631`, started by the session "Local session
     (from a project)"): FAIL 16/18**, every system line PASS (207 jobs, 76 requests, pickup p95 2.2 s, $0,
     PostgreSQL restart included). Both failures were checker false alarms, fixed on branch
     `claude/reliability-checker-s1-c2`:
     - **S1** "2 catch-up jobs, expected exactly 1": the scheduler was right (outage 13:06:50–13:12:23 → one
       catch-up for 13:09; the pause 13:13:30–13:17:30 → one for 13:14). The checker matched catch-ups with
       ±195 s on both sides, so the outage also claimed the pause's catch-up (#29 put the pause ~1 min after the
       outage). Now each catch-up belongs to the first gap ending at or after its occurrence; overlapping gaps merge.
     - **C2** "w1 grew 184.7 MB": a worker restarted in the idle window sits at 75 MB until its first request loads
       the agent code (→ ~250 MB, the same one-off jump as every worker). The worker baseline now starts 60 s after
       the first request submitted while that process is alive.
     - Re-check of a copy of that run folder with the fixed checker: **PASS 18/18**; real worker growth after
       warm-up **+10.6 MB** (limit 50), API +1.0 MB, scheduler +0.1 MB. Watch the worker's slow creep over 24 h.
  10. **Fresh dry run `reliability\dry-20261206-1526` (main checkout, `760c7bf` = #31 merged, one session only):
      PASS 18/18**, not aborted. 208 jobs, 77 requests, 9 decisions, pickup p95 9.0 s, $0, 122 health checks,
      PostgreSQL restart included; S1 2 catch-ups (outage + pause, as expected), S2 0. Memory per run (C2):
      worker +11.4 MB after warm-up (~250-260 MB warm, limit +50), API +0.5 MB, scheduler flat or falling
      (74.6 → 74.3 MB and 74.6 → 51.2 MB; the report prints "0 samples" because the checker only records the
      sample count of a run that grew, a display quirk). Connections 6 → 8. The live stack (API 8010, worker,
      scheduler) came through the PostgreSQL restart on its own: `/ops` health ok, no alerts.
  11. **Full run `reliability\full-20261206-1645` (main checkout, `760c7bf`, started after the founder's yes;
      2026-12-06 15:45:56 → 2026-12-07 15:46:48 UTC, not aborted): FAIL 18/19**. Every system line PASS: 141 jobs,
      81 requests, 9 decisions, pickup p95 5.8 s, I4 4.6 s, $0, 290 health checks, 0 tracebacks, 0 crashes, every
      fault recovered (worker kills, API restart, 70-min scheduler outage, pause, second worker + scheduler,
      PostgreSQL restart, emergency stop). S4 brain-sync-nightly ran once and succeeded. The one failure was a
      checker false alarm:
      - **C2** "w1 grew 174.4 MB": the worker sat at 247 → 257 MB for 9.5 h, then jumped once to 420 MB at
        02:15 UTC, exactly when the nightly `brain.sync` job ran (its first on that worker), and stayed flat at
        420.4–420.6 MB for 3.5 h until the idle kill. The worker restarted later never ran a brain sync and stayed
        ~250 MB (Windows then trimmed it to ~170 MB). A one-off code load, not a leak. Fixed on branch
        `claude/full-run-c2-brain-sync`: each `brain.sync` job splits the worker's run; the part before it and the
        part from 5 min after it are judged on their own. Also fixed the "0 samples" display for runs that shrank.
      - Re-check of a copy of the run folder with the fixed checker: **PASS 19/19**; worker +11.2 MB over 554
        samples, API and scheduler +0.0 MB, connections 6 → 7.
      - Worth knowing: a worker that has run a brain sync holds ~420 MB from then on.
      The live stack (API 8010, worker `CoreBookR5-3752`, scheduler) stayed healthy throughout: `/ops` after the
      run: `queue` mode, health ok, no alerts, worker seen 2.5 s before.
  12. **Founder decision 2026-12-07: the full run counts as passed** (item 11, PASS 19/19 with the #35 checker),
      after a confirming dry run. Before the reset, `aico_reliability` with the full run's data was saved to
      `reliability\full-20261206-1645\aico_reliability_after_full_run.dump` (274,252 bytes, `pg_restore -l` reads 150
      entries; `reliability\` is git-ignored).
      **Dry run `reliability\dry-20261207-1720` (main checkout, `d54060b` = #35 merged, one session only,
      16:20:27 → 17:20:41 UTC): PASS 18/18**, not aborted. 209 jobs, 76 requests, 9 decisions, pickup p95 4.1 s,
      I4 0.9 s, $0, 122 health checks, every fault recovered (worker killed mid-step resumed after 70 s, API back in
      9 s, scheduler outage, pause, second worker + scheduler, idle kill, PostgreSQL restart 12 s, emergency stop).
      S1 2 catch-ups (outage + pause), S2 0. C2: worker +10.5 MB, scheduler +0.1 MB, API +0.4 MB, connections 7 → 7.
      Started without the launcher: running `reliability-24h.ps1` needs `-ExecutionPolicy Bypass`, which the agent's
      safety check refused, so the agent ran the same two steps directly from `services/api`:
      `uv run --locked python -m app.reliability prepare --reset`, then `... run --profile dry --out <folder>
      --port 8030 --db-restart-cmd "docker restart ai-company-postgres"` and `... check --out <folder>` (this skips
      the launcher's keep-awake; the app kept the PC awake instead).
      **Not covered:** #36 (phase 5.3) and #37 (watchdog) were merged during this dry run; it tested `d54060b`
      without them. The live stack stayed healthy (`/ops` after the run: health ok, no alerts) and was not
      restarted; the main checkout is at `d54060b`.
  13. **Live stack updated to `main` `6efd4d0` (#36 phase 5.3, #37 watchdog) on the founder's yes, 2026-12-07
      18:29–18:36 local.** Before: `/ops` health ok, queue empty (nothing leased); no dependency or migration
      changes (`uv sync --locked` changed nothing); every live agent already holds the permission #36 now requires
      for its runner (developer: `read, write_file, run_tests, push_remote, deploy`), so no agent is refused.
      Backup `backups\aico_2026-12-07_182903.dump`, 768,614 bytes, `pg_restore -l` reads 150 entries.
      Main checkout fast-forwarded `d54060b` → `6efd4d0` (the founder's own uncommitted files untouched).
      Restarted in the Terminal-panel tabs: API on 8010 (its old copy waited on an open dashboard connection after
      Ctrl+C, so its tab was closed and a new "aico API 8010" tab opened), worker (stopped cleanly, now
      `CoreBookR5-17068`), scheduler (stopped cleanly at its next tick). After: `/ops` `queue` mode, health ok,
      no alerts, worker seen 6 s before, the new per-agent list shows all six agents, none paused;
      `worker_runtime --check` ok; dashboard `/operations` HTTP 200. The #37 scheduled tasks and watchdog are
      **not** installed: only the nightly backup task exists; API, worker and scheduler still run in terminal tabs.
  14. **#37 scheduled tasks installed, 2026-12-07 18:42 local (session "Milestone 5 launch and reliability test
      (fork)", founder's go once the main chat had finished).** The terminal copies (API 17344, worker 11176,
      scheduler 30684, each with its child chain) were ended by PID, then `install-tasks.ps1 -Start` (the
      `-WhatIf` preview first; it ran without an execution-policy prompt) registered and started API, worker,
      scheduler and the watchdog (dashboard not included; the nightly backup task untouched).
      **The watchdog failed on the first start and is disabled (`AI Company OS - watchdog`, Disabled):**
      - Task-started processes were slow: about 3.5 min before the hidden PowerShell ran `run-service.ps1`,
        about 5 min before the API answered `/health` (cause: Task Scheduler's default priority 7, fixed in #46).
      - The watchdog's first runs (18:47, 18:49) judged the starting API ("does not answer") and worker
        (`worker.stale`, the old heartbeat) broken and restarted them; its immediate re-check escalated
        "still broken after the repair". API restarted 3 times.
      - Each restart left the old worker running: `taskkill /T` reads the tree once, and a Python child that `uv`
        started at that moment survived with a dead parent. Three workers ran at once; the two extra ones
        (18:47, 18:49) were ended by hand (queue empty, nothing cut off).
      Since 18:51: API task (`/health` ok, PostgreSQL, live), worker task (one copy, 18:50), scheduler task. The
      session "Obsidian AI system connection" then fast-forwarded the main checkout to `b9ee926` and restarted the
      scheduler task (one copy since 18:56). API and worker still run the code of `6efd4d0`, and the tasks were
      registered before #46, so they still have priority 7.
      Fixes: #46 (merged: 10-minute grace from the pid file and from the watchdog's own repairs, narrower re-check,
      priority 4) and `claude/watchdog-startup-grace` (late children ended with the tree, grace after a boot,
      first watchdog run 10 min after install).

  15. **Scheduled tasks back on, 2026-12-07 19:39–19:50 local (this session, founder's "take over").**
      Cause of the 18:42 outage, beyond item 14: `run-service.ps1` ran `& $exe @argv *>> $log` with
      `$ErrorActionPreference = 'Stop'`. In Windows PowerShell 5.1 the program's first stderr line (Python logs to
      stderr) then became a terminating error: the logs stayed empty, the runner gave up, and the program kept
      writing to a pipe nobody read, so the API listened on 8010 but stopped answering and the worker stopped
      beating. Meanwhile (18:59–19:39) the stack ran in Terminal tabs with the tasks disabled.
      Fix #48: the runner starts the program through `cmd.exe ... >> log 2>&1` (`PYTHONUNBUFFERED=1`,
      `PYTHONIOENCODING=utf-8`), tested on the PC (4,000 mixed lines in order, path with spaces, exit code passed
      through). The watchdog no longer restarts the worker for `worker.stale` while another worker is alive (a
      replaced worker's entry stays stale for 15 min, longer than #46's grace).
      Rollout: main checkout fast-forwarded to `d9a93c7` (the founder's uncommitted files untouched); all five
      "AI Company OS - *" tasks set to priority 4 in place (`Set-ScheduledTask`; the only change since they were
      registered, so no re-register); then one at a time the Terminal copy was stopped and the task enabled and
      started: API 19:39 (answered `/health` after ~110 s), worker 19:41 (`CoreBookR5-6512`), scheduler 19:43.
      Checked: one runner → cmd → uv → python chain each, `logs\api.log`, `worker.log`, `scheduler.log` fill,
      `/ops` health ok, no alerts, queue empty, only the new worker alive. Watchdog: `--dry-run` nothing to do,
      then enabled; first run 19:50 `{"ok": true, "repaired": [], "escalated": []}`, exit 0, every 5 min.
      Not ours: a uvicorn from a Codex worktree on port 8021 (left alone). Full suite on the merged code:
      484 passed, 16 skipped (SQLite); CI green.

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
| `claude/reliability-checker-s1-c2`, Windows, SQLite | 351 passed, 16 skipped (PostgreSQL-only), 0 failed |
| `claude/full-run-c2-brain-sync`, Windows, SQLite | 354 passed, 16 skipped, 0 failed (with no repository-root `.env`; a local `.env` with `RUN_MODE=queue` makes 3 thread-mode tests fail) |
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
- **Log rotation (#67, Codex finding) must be checked on Windows first:** `ops_history.rotate_logs()` (run by the watchdog)
  copies and truncates logs that the API, worker and scheduler hold open; whether Windows lets it truncate an open log, and
  whether the writer then continues at offset 0, has not been tried on the PC. No code change until that is checked there.
- (Done 2026-12-06, see checkpoint above: migrations 0006/0007 applied, worker + scheduler running, API in `queue` mode.)
- (Done 2026-12-07: the 24-hour reliability test passed and the founder counted it, checkpoint items 11–12. It
  covered the code up to `d54060b`; #36 and #37 came after it.)
- Directive items 5.4–5.8 (escalations, event-driven jobs, department memory, model routing, extra dashboard views)
  have not been started; the founder chose one phase at a time, each as its own PR. 5.3 (per-agent pause and tool
  permissions) is merged (#36) and live since the 18:32–18:36 restart (checkpoint item 13).
- #37 is installed (checkpoint item 14): API, worker and scheduler run as scheduled tasks. The watchdog task is
  **disabled** until #46 and `claude/watchdog-startup-grace` are pulled and the tasks re-registered.
- The Operations page was checked live in the founder's Chrome at go-live (checkpoint item 5). The new Agents card
  (#36) was checked only on a throwaway preview (SQLite, mock agents).
- Fixed in the docs-sync PR #39 (live after the next restart; the 18:36 restart in item 13 predates it): `/ops` showed `last_run_at` empty for both schedules because
  the scheduler never called `mark_run` (the jobs did run: `brain-sync-nightly` succeeded 2026-12-07 02:15 UTC).

## #22 merged (2026-12-06)
Milestone 5 was reviewed through **#22** (`codex/milestone-5-consolidated`): this integration (#19) plus Codex's
checks and PostgreSQL CI (#20, from #17) plus the cancel-versus-claim race fix (#21). CI on #22: 303 passed,
1 skipped. Closed as contained or superseded: #13, #14, #15, #16, #19, #20, #21 (branches kept).
#18 (read-only Tressair snapshot in the Command Center) was later closed unmerged; it returns in Milestone 7 (step G2 of the plan).

## Founder decisions of 2026-12-07 (all recorded in docs/PROJECT_STATUS.md)
Go-live steps 1–4 of 2026-12-06 are done (checkpoint above). On 2026-12-07 the founder said yes to every
recommendation in the plan: the full run counts as passed; worker host = scheduled tasks on this PC; pause policy
stays `requeue`; `daily-report` goes on; phases 5.3–5.8 one at a time; M6 = operational readiness (directive v3,
#33), Shopify = M7; local model allowed for 5.7; cloud-prompt labels unchanged; broken parts must repair
themselves (watchdog, #37), pop-up only when a repair fails; remind the founder to create a fine-grained GitHub
token when that step comes up; merge #34 after the confirmation run.

## Exact next step
All Milestone 5 directive phases are merged (2026-12-08 00:32 UTC, `main` `681ee1a`): 5.3 #36, 5.4 #44, 5.5 #50,
5.6 #54, 5.7 #57 + #58, 5.8 #59. None needs a migration (live stays at 0007). Follow-up #55 (merge watch + free merge checklist for `pr.merged`, no migration) goes live with the same restart once merged.
1. **PC restart onto `main`: done 2026-12-08 03:41–03:43 local** onto `d9e0188` (5.3–5.8, #55 and #61): API, worker
   and scheduler, one at a time through their tasks; one copy each; `/ops` health ok, queue empty. The PC's `.env`
   does not set `WORKER_KINDS`, so the worker took the defaults (now with `review.followup` and `lessons.weekly`).
   The scheduler created `weekly-lessons` disabled. Checked: `/events/rules` (both off), `/agents/{key}/routes`
   (none set, so routing changes nothing), `/analytics`. Overnight before it: no watchdog repairs or escalations,
   03:00 backup and 03:15 brain sync ran. Since then: live on `6ed7390` (see "Last verified checkpoint").
2. **Founder switches:** `vault.changed` is **on**: Codex switched it on 2026-12-08, and the founder decided "Keep it
   on". Still off: `pr.merged`, the `weekly-lessons` schedule, and cheap / private model routes per agent (none set).
   Local private model (Ollama) only after the install approval.
3. **Plan step C5: done 2026-12-08.** Fine-grained token `ai-company-os agents` for `Tressair/ai-company-demo` only
   (Contents + Pull requests read and write; expires 2027-03-08) in the PC's `.env` as `GITHUB_TOKEN`; the agents'
   `git` and `gh` use only it (no fallback to the founder's login). Renew before 2027-03-08: the watchdog's
   integration check warns the founder 14 days ahead (`github_token_expiry`), and `github_token` fails when GitHub
   refuses it or a project's repository is not on it. Live and checked 2026-12-08: `github_token` ok (reaches
   `ai-company-demo`), `github_token_expiry` ok (89 days left), `github_login` skipped while the token is set.
4. **Milestone 6 (operational readiness) is closed (2026-12-08):** docs/MILESTONE_6_PLAN.md, PRs #63–#65, #67–#69 and the
   6.7 PR, close-out #77. **Live rollout done 2026-12-08** (live on `6ed7390`; `cryptography` installed; `.env` does not
   set `WORKER_KINDS`). Off-site copy: **on** since 2026-12-08 to the founder's Google Drive folder (`OFFSITE_DIR` and
   `OFFSITE_KEY` set by Codex; the key is in `.env` only). `/ops`: off-site ok, 14 encrypted copies.
   Restore tests 2026-12-08 passed 15/15 tables at revision 0007: 03:45 UTC from the local file, 03:57 UTC from the
   off-site copy. The off-site drill shows due again because the 03:57 result was stored before #77 added
   `last_offsite_pass_at`. The watchdog queues one more off-site restore test (at most daily), and that clears it.
   Docker Desktop is slow on this PC (`docker info` 9–30+ s, so the old check flapped). Since #77 the checks use
   `docker ps -q` with one retry. The first stored check with it (06:24 UTC) passed every check, and `/ops` showed
   no alerts.
   Remote access stays off (docs/REMOTE_ACCESS.md). Hosting: the founder chose to keep the PC (docs/HOSTING_OPTIONS.md).
   **Milestone 7 started 2026-12-08 (founder's go):** docs/MILESTONE_7_PLAN.md (TRESSAIR on Shopify + real n8n,
   phases 7.1–7.6). 7.1 (Shopify connection, `app/shopify.py`, read and write since #91) is built; live once the founder makes
   the Dev Dashboard app (read and write scopes) and the PC session sets `SHOPIFY_SHOP` / `SHOPIFY_CLIENT_ID` / `SHOPIFY_CLIENT_SECRET`
   (steps in the plan). Every TRESSAIR n8n workflow was switched off on 2026-12-07; the system does not switch them on.
   Phases 7.2–7.6 are built (daily routine, n8n status, approved n8n runs, gated store changes, on by default since #91, with
   migration 0008, research templates and weekly note). The founder confirmed the store gates on 2026-12-08. The
   switches still owed are listed at the end of docs/MILESTONE_7_PLAN.md.
5. Live talk time needs the founder's caps; the live stack already runs its code.
6. **Dashboard:** stays on the founder's own `next dev` on 127.0.0.1:3000 (founder 2026-12-08: "Leave the dashboard on
   the next dev for now"). docs/PHONE_APP.md step 2 waits for the founder. That step is the `AI Company OS - dashboard`
   task with `npm run serve`, so the phone app's service worker registers. The phone app also needs remote access,
   which stays off (`SESSION_SIGNING_KEY` not set).

Already on (checked 2026-12-08 on `/ops`): `daily-report` (07:30 Europe/Rome, first run 2026-12-08),
`brain-sync-nightly` (03:15 Europe/Rome; ran 2026-12-08 03:15), the `vault.changed` rule and the off-site copy.

## Rules to keep
Repository is public: no secrets, personal data or Tressair data in commits. PRs open as drafts; since 2026-12-07 Claude merges its own PRs once CI is green (the founder does not merge). No
installs or paid services without founder approval. Caps $40 / $5 / $1 are not changed by agents. Shopify (Milestone 7):
read and write (founder rule 2026-12-08, no read-only setups); every change goes through the confirmed gates;
payments always refused. Brand: TRESSAIR.

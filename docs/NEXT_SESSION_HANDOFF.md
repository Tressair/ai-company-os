# Next session handoff

_Read this first in a new session. Update it at every checkpoint. Older sections are in `docs/HANDOFF_HISTORY.md`._

## Start here (2026-12-11 ~20:30 Europe/Rome)

Checked against the live PC database, GitHub and the local sessions on 2026-12-11. It replaces the 2026-12-08 "Start
here" (now in `docs/HANDOFF_HISTORY.md`) where the two differ. Check the live state again before you report status.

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

### Gaps found (2026-12-12, status at ~12:30)
What AI Company OS still lacked on 2026-12-12 at 01:50, and where each item stands now.

**Closed**
- Backup and recovery scripts are in the repository with tests (#104).
- The live PC folder is back on `main` (#102 merged). Rule: the live checkout never switches branch; use worktrees.
- The daily report caught up: it ran on 2026-12-12 at 07:30 Rome and succeeded, the first since 2026-12-08.
- The 05:12 backup checkpoint failed: the 02:15 weekly snapshot was stopped at its 30-minute task limit (21 minutes
  passed before it started copying). Two manual runs at 06:35 verified (about 3 minutes each, local and Drive). If the
  next Saturday run is slow again, raise that task's time limit.
- Dashboard tests: `npm test` in `apps/web` covers the API helpers and the sign-in redirect; the Dashboard CI job runs it.
- A scheduler-to-worker test covers the 9-11 December case: the PC off over 07:30, then one catch-up report
  (`test_daily_report_catches_up_once_after_the_pc_was_off`, SQLite only).
- This handoff is trimmed; older sections are in `docs/HANDOFF_HISTORY.md`.

**Still open**
- Every schedule needs the PC awake; nothing keeps it on at night (founder's call: power settings, or accept catch-up
  runs).
- Only one restore test has ever run (2026-12-08); the watchdog queues the next one after 30 days. The encrypted
  snapshot restore is not tested on a schedule.
- The off-site copy is made by the watchdog after each backup, so a backup can sit without one for up to ~3 hours.
- 7.4 (n8n live) and the n8n workflow rework (both founder-gated, see above).

## Standing rules
- Claude merges PRs (the founder does not), only after CI is green **and** the Codex review has fully finished.
- No paid installs or services without approval. Budget caps $40 month / $5 day / $1 task never change.
- The repository is public: no secrets, keys, email addresses, personal data or TRESSAIR store data in commits.
- Brand is always spelled **TRESSAIR**.
- The founder pre-approves Claude's recommendations; steps that cannot be undone (production, store writes,
  payments, outside messages) still wait for their go. Payments are refused, always.
- Only the local Claude Code session on the PC touches the live PC.
- When work needs to continue, open a new thread proactively. Verify the live state before reporting status.
- After substantial work, update this file and the Obsidian Current Handoff note, then run brain-sync on the PC.
- Only the live-stack session (the Claude Code session on this PC that runs the rollouts) pulls into the live checkout,
  restarts services or changes settings on the live PC.
- Other agents, Codex / ChatGPT included, do not restart services, change `.env` or switches, or pull into the live
  checkout unless the founder asks them directly.
- Codex opens pull requests only when the founder asks. The coordinating Claude session merges them once CI is green.

## History
Older "Start here" sections, checkpoints and test results up to 2026-12-08 are in `docs/HANDOFF_HISTORY.md`.

# Founder-to-Execution Bridge: spec

Status: **implemented** (branch `claude/founder-execution-bridge`, 12 Dec), apart from design D (founder decision, unchanged: Option 1).
Spec first written 2026-12-11 against `main` at `59c2de9`.

What was built, in short:
- **Revision**: derived, no migration: 1 + the number of `plan.edited` rows for the request (written in the same transaction as the edit). `GET /tasks/{id}/plan` returns `plan_revision` and `plan_digest`.
- **Start** (`POST /tasks/{id}/start`, body `plan_revision`) takes the request lock, checks the revision (409 if changed), moves the request out of `plan_review` with a conditional update, and writes an approved `plan.start` approval holding revision and digest. Without a revision it still works for one release and is audited `plan.started_unbound`.
- **Queue mode** queues the run in the same transaction (`job_queue.queue.enqueue_in_session`) under `request.run:{root}:start:{revision}`.
- **Lost-launch sweep** `worker_runtime/relaunch.py`, called each scheduler tick: once per request state, never while paused, never for a request that only waits for an approval. Audited `request.relaunched`.
- **Revision-bound reviews**: when reviewed work is edited or redone, its reviews go back to `todo` with the verdict cleared (`review.reset`).
- Tests: `services/api/tests/test_founder_execution_bridge.py` (the six acceptance tests below, plus edge cases).

## Goal

Nothing the founder hasn't approved runs or spends, and an approval is valid only for exactly what the founder saw. A restart never loses an approved request and never doubles one.

## How it works today (main `59c2de9`)

| Step | Code | What happens |
|---|---|---|
| Submit | `Orchestrator.submit_request` (orchestrator.py ~152), `POST /requests` | Creates the root task, commits, then `_launch` enqueues `request.run`. With `review_plan` the first message carries `{"review_plan": true}`. |
| Plan | `_plan` (~520) | The worker runs the Director's **paid planning call** and writes the steps. If `review_plan` is set, the root goes to `plan_review` and stops. |
| Edit | `edit_plan` (~396), `POST /tasks/{id}/plan` | Takes the request lock (`RootLock`, `PLAN_EDIT_LOCK_S`). Changes only untouched `todo` steps and records `plan.edited`. |
| Start | `start` (~472), `POST /tasks/{id}/start` | Checks `status == "plan_review"`, sets `in_progress`, commits, **then** `_launch`. |
| Launch | `worker_runtime/launcher.py` | Each launch gets a fresh idempotency key (`request.run:{root}:{uuid}`). The worker's `RootLock` lets only one worker run a request. |
| Finish | `_consolidate` (~820) | Writes one final report and sets root `review` (a stopped state), all in one transaction. |

## Gaps

1. **Start is not bound to the plan the founder saw.** `start` doesn't take the request lock or check a version. An edit, from another tab or a later API call, can land between the founder reading the plan and pressing Start. The founder then "approves" a plan they never saw.
2. **Start and launch are not atomic.** `start` commits `in_progress`, then enqueues. If the API process dies or `enqueue` fails between the two, the request sits in `in_progress` with no job. Today only unpausing (`continue_all`) picks it up again. No periodic sweep exists.
3. **Planning spends before approval.** With `review_plan`, the Director's planning call (one model call, metered under the per-request cap) runs before the founder has said yes. That's cheap, but it isn't approval-first. It's a founder decision whether planning itself needs a yes (see "Open decisions").
4. **No audited decision record.** `plan.started` records a note, not *what* was approved. Later, nobody can show which exact step list the yes covered.

## Design

### A. Plan revision
- Add `plan_revision` (int, starts at 1) on the root task's existing JSON payload or a small column. A migration is fine, but prefer a nullable column with default 1.
- `_plan` sets revision 1. Every `edit_plan` that changes something increments it **in the same transaction** as the step changes.
- Every plan read (`GET /tasks/{id}` / plan endpoint) returns `plan_revision` and `plan_digest`: sha256 of the ordered `(key, agent, kind, depends_on, reviews, action, title, description)` list.

### B. Start = approve a specific revision
- `POST /tasks/{id}/start` body gains `plan_revision` (required once the UI sends it; for one release, accept a missing value and log `plan.started_unbound`).
- `start` takes the same `RootLock` as `edit_plan` and checks `status == "plan_review"` **and** `plan_revision == body.plan_revision`. If the revision differs → **409 "the plan changed since you looked; review it again"**.
- It writes an `Approval` row (action_type `plan.start`, status `approved`) holding `{plan_revision, plan_digest}`, and the audit row `plan.started` carries the same. This is the decision record (gap 4).

### C. Approve and queue atomically
- Enqueue the `request.run` job **in the same DB transaction** as the status change and approval row. `JobQueue` already lives in the same PostgreSQL database. Use a session-bound enqueue (`queue.enqueue(spec, session=self.db)`, or an outbox row the scheduler turns into a job), then a single commit.
- Idempotency key for this launch: `request.run:{root}:start:{plan_revision}`. A repeated Start (double-click, retried HTTP call) can't create a second job, and a later legitimate run (after an approval or resume) still uses the existing fresh-uuid path.
- Safety net for older rows: the scheduler tick finds roots in `in_progress` with no queued or running `request.run` job and no live lock, and relaunches them with an audit row `request.relaunched`. It respects global pause and agent pauses.

### D. Planning spend (only if the founder decides so)
- Option 1 (default, no change): planning stays before approval and is metered under the $1/request cap.
- Option 2: `review_plan` requests get a free mock/outline plan first, and the paid Director plan runs after a first yes. This needs a second approval step and is more friction. Recommend Option 1.

### E. Revision-bound reviews (from the CEO-tracer plan and PR #94)
- A review step's verdict counts only for the revision of the work it reviewed. When `edit_plan` changes a step that a `review` step `reviews`, the review step goes back to `todo` with its verdict cleared, in the same transaction. This is the server-side version of `briefAllowed` in `apps/web/lib/tressair-prototype.ts`.
- The final report (`_consolidate`) runs only when every review step is `done` on the current revision. It already writes once and stops the root in one transaction. Keep that.

## Acceptance tests (all must pass on SQLite and on disposable PostgreSQL)

1. **Changed action needs fresh approval.** Plan at revision 1, edit → revision 2, Start with `plan_revision=1` → 409, no job, no approval row. Start with 2 → one job, one approval row holding revision 2 and its digest.
2. **Split verdict waits for both on the current revision.** Finance review passes, Claims review fails, the founder edits the reviewed step → both reviews are back to `todo`. No final report until both pass again.
3. **Restart gives exactly one founder brief.** Kill the worker after both reviews pass and before `_consolidate` commits. After restart: exactly one `task.consolidated` audit row and one "Final report" message for that root.
4. **Double Start is one job.** Two concurrent `POST /start` with the same revision → one 200, one 409 (or both 200 with the same approval), and exactly one `request.run` job.
5. **Lost launch recovers.** Simulate a crash between commit and enqueue (pre-C code path, or by deleting the job row) → the scheduler sweep relaunches once and audits `request.relaunched`. While globally paused it does nothing.
6. **Pause and budget still win.** With global pause on, Start records the approval and queues, but no model call happens until unpause. A request over its $1 cap blocks as today.

## Files to touch

`services/api/app/orchestrator.py` (start, edit_plan, _plan), `services/api/app/main.py` (start body, plan output), `services/api/app/schemas.py` (`AcceptIn.plan_revision`, plan out), `services/api/app/worker_runtime/launcher.py` (session-bound enqueue/idempotency key), `services/api/app/job_scheduler/__main__.py` (lost-launch sweep), one Alembic migration if a column is used, `apps/web/components/plan-editor.tsx` (send the revision it shows; on 409, reload and say why), and tests next to `tests/test_job_queue.py` / `tests/test_milestone5_worker_processes.py`.

## Open decisions (founder)

- D: planning before approval (Option 1, recommended) or after a first yes (Option 2).
- Whether the PR #94 prototype page becomes the front end for this, or stays a demo.

Merging and deploying stay founder decisions. Nothing here changes live workflows, the store, or spend caps.

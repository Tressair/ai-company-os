# Review of earlier ChatGPT and Codex work (8 December 2026)

_Written 2026-12-08 by a read-only Claude Code session, at the founder's request ("check also on the Codex chats…").
Nothing was sent, started or changed in ChatGPT or Codex. Checked against `origin/main` at `b7f1958` (after #71)
and against all pull requests #1–#72._

## What was read

| Source | What it is | How it was read |
|---|---|---|
| ChatGPT chats: "Open Source LLM Gateway", "Build Multi Agent LLMs", "Blueprint Consolidation Options" (project "AI Company") | The original planning chats and the master thread | The first two end in handoff summaries that ChatGPT merged on 5 December. That merge is already in the repo as `docs/CHATGPT_REVIEW_2026-12-05.md`. "Blueprint Consolidation Options" was read in full in the ChatGPT app, including its 8 December status update and the Master Directive v3.0 (on main since #33) |
| ChatGPT chat "Plan Milestone 3 Changes" (project "Open Source LLMs Gateway…") | Plan for the three Milestone 5 lanes | Only the last message was read: it adopts the lane plan (one migration, shared job contract). All three lanes were merged through #10 and #22 |
| ChatGPT chats "Summarize open tasks", "Collegare Obiettivi Architettura Milestone", "Integrate Chat Project", "Ask About LLM Building Situation" | Short status and voice chats | Read in Chrome. The last one is a long voice chat that froze the tab, so only its start and end were read. Both are about the Milestone 5 prompt for Claude Code |
| ChatGPT chats "Plan Risk Review", "Pair Tablet With Codex" | Milestone 6 risk review; tablet pairing | Not reviewed: the first is the risk review this session family already read, and the second is unrelated to the OS |
| Codex desktop threads (21, see the table) | Codex tasks, voice calls and the threads they created | Read from Codex's local session logs on the PC (user and assistant messages, file changes, git and `gh` commands). The roughly 30 "vscode" sessions in that folder are Claude Code sessions that Codex imported, so they were skipped |
| Codex cloud reviews ("Edit ai-company-os" / `@codex review`) | Automatic PR reviews | Collected from GitHub: 37 Codex review comments on #34–#72 and the replies to them |
| Codex git worktrees and branches | Local and pushed Codex work | `git` in each Codex worktree; remote `codex/*` branches |

## A. Item by item

Status values: **DONE** on main, **PARTLY** done, **NOT DONE**, **CONFLICTS** with the current design, **OBSOLETE**.

### A1. Plans and proposals from ChatGPT

| Source | Item | Status | Evidence | Fits |
|---|---|---|---|---|
| LLM Gateway / Multi Agent / Blueprint | Original stack: LiteLLM, LangGraph, Qdrant, Redis, MinIO, Langfuse, vLLM/Ollama, Authentik/Keycloak, Kubernetes | **CONFLICTS → resolved** | `docs/STACK_AUDIT.md` (none used); `DECISION_LOG.md` 2026-12-05 (pgvector instead of Qdrant); `CHATGPT_REVIEW_2026-12-05.md` table "Architecture reconciliation" | Add each piece only if a real need appears (M8) |
| Collegare Obiettivi | Same stack restated as the "architecture" (Next.js + FastAPI + LangGraph + LiteLLM + Qdrant + Redis + MinIO + Authentik) | **OBSOLETE** | Same as above. `ARCHITECTURE.md` still says "Director, LangGraph" in its diagram, which is out of date | Docs fix (small) |
| CHATGPT_REVIEW 5 Dec, part B | Milestone 3 brief: stack audit, sync robustness, hybrid search, citations, claim labels, proposals, Command Center second pass | **DONE** | #2, #4, #6–#9, #11, #12 | — |
| CHATGPT_REVIEW 5 Dec, part C | Founder decision: send only approved (verified) memory to cloud models | **NOT DONE** (open founder decision) | Default unchanged; partly covered by 5.7 privacy routing (#57/#58) | Founder decision |
| CHATGPT_REVIEW 5 Dec, roadmap | M4 Command Center, M5 reliable 24/7 operations | **DONE** | M4: #3, #11, #12. M5: #10–#62 | — |
| CHATGPT_REVIEW 5 Dec, roadmap | Weekly review on Mondays 09:00 (Rome) | **PARTLY** | Daily report runs (#51). Weekly lessons exist (#54). No weekly founder report as described in directive §26 | M6.4 follow-up or M9 |
| Blueprint (Master Directive v3.0) | Save the directive in GitHub and in the Obsidian vault | **DONE** | `docs/MASTER_DIRECTIVE_V3.md` (#33); vault `01-Company/MASTER_DIRECTIVE_V3.md` exists | — |
| Blueprint | Also create `Company-Mission.md` and `Governance.md` in the vault | **NOT DONE** | Only the directive is in `01-Company/` | Low value; any time |
| Blueprint (directive §27) | Milestone 6 operational readiness | **DONE except 6.7** | #63–#69, #71; 6.7 open in #70 and #72 | M6 |
| Blueprint (directive §27) | M7 first business unit (Tressé, read-only Shopify first), M8 advanced orchestration, M9 continuous improvement, M10 multi-business | **NOT DONE** (proposals, not approved) | Directive says "proposals, not approved implementation commitments" | M7–M10 |
| Blueprint, status 8 Dec | "Verify backup restoration, watchdog recovery, Obsidian sync"; "budget reservation and pause per turn" | **DONE** | Restore drill #63; off-site restore verified live by Codex (see B); talk time fixes #45 | — |
| Blueprint, status 8 Dec | "Run an unattended 24-hour reliability test" | **DONE** | Founder accepted the corrected 19/19 result (Codex thread "Milestone 5 Status Explained"); #35 | — |
| Summarize open tasks | Open decisions: model gateway, local inference, deployment topology, final dashboard look checked on a real phone | **PARTLY** | Routing done in 5.7 without a gateway (#57). Topology: 6.7 says keep the PC (#70/#72). Local inference not chosen. No phone check recorded | Local inference → M8; phone check → any time |
| Integrate Chat Project (voice) | Immersive Command Center (Next.js + GSAP + Three.js) and a "Creative AI" department | **NOT DONE** | No GSAP/Three.js in `apps/web` | M8+ (or later), if still wanted |
| Codex "Find animated responsive dashboard(s)" | Dashboard design references for PC and phone | **NOT DONE** (ideas only) | Reference links only | Same as above |
| Ask About LLM Building Situation (voice) | Milestone 5 prompt for Claude Code (continuous execution, agents, memory proposals, approvals, cost monitoring) | **DONE** | M5 phases 5.3–5.8 (#36–#62) | — |
| Codex "AI Company OS Coding" (voice, 5 Dec) | "JARVIS": voice front end to the Director in three steps (read-only briefings → spoken tasks → actions confirmed by a tap in the Command Center, audited) | **NOT DONE** (agreed as its own milestone after migration) | Nothing in the code | M8 or own milestone after M7 |
| Codex "AI Company OS Coding" | Obsidian check from a second device: write from an agent, see it on another device, restore from backup | **PARTLY** | Restore drills exist (#63, #64). No second-device check recorded | M6 close-out or later |
| Codex "AI Company OS Coding" | Bring the existing n8n agents and workflows into the OS "and make them better" | **NOT DONE** | Read-only Tressair panel only (#18) | M7 (rule: no Tressair automation before M7) |
| Codex "AI Company Agent Redesign" (voice, 7 Dec) | New agent roles: a Product Lead with specialists, independent Finance and Claims reviewers, the coordinator renamed "AI Chief of Staff"; Plan / Goal / Practice modes | **NOT DONE** (prototype only, never pushed) | Local branch `codex/tressair-workflow-prototype` (`f0e4054`, 7 files: an AI Agents page view with synthetic data, `docs/TRESSAIR_WORKFLOW_PROTOTYPE.md`, `docs/AI_CHIEF_OF_STAFF_PROMPT_DRAFT.md`) | M7 (design input); review before any push, because it is Tressair-specific |
| Codex "AI Company Agent Redesign" | Approval and restart acceptance tests, incl. "restart after approval while the action may already be taking effect" | **PARTLY** | Restart acceptance #24, approvals #36/#44; the "restart right after approval" case is not a named test | M7 acceptance criteria |

### A2. Code and fixes Codex built

| Codex thread / PR | Item | Status | Evidence |
|---|---|---|---|
| "Fix Operations Preview Hang" → #17 | Worker process tests on real PostgreSQL; PostgreSQL in CI | **DONE** | #17 merged; `api-postgresql.yml` |
| same → #21 | Cancel never takes a job from a worker that already claimed it | **DONE** (via #22) | #21 closed, its commit is in #22 |
| same → #22 | Milestone 5 consolidated integration (Operations page, API, emergency stop) | **DONE** | #22 merged |
| same → #18; "Panel Test Count Verification" | Read-only Tressair jobs panel with a warning when the data is older than a day or cannot be dated | **DONE** | #18 merged; `tressair_status.py` `STALE_AFTER` |
| branch `codex/scheduler-fallback-test` (pushed 6 Dec, no PR) | Test: the scheduler starts when the job queue table is missing | **OBSOLETE** (very likely) | Same day, `c39fb6d` "Queue fallback on an unmigrated database: one schema check, real tests" landed on main. Branch never merged |
| "Preserve Master Directive v3.0" → #33 | Directive in repo and vault | **DONE** | #33 |
| "Review Gmail and continue Codex work" → #71 | Separate signing key for two-step sessions; each code used once (atomic) | **DONE** | #71 merged |
| same → #70 (draft) | 6.7 hosting comparison: keep the PC (vs mini PC, cloud VM) | **PARTLY / duplicate** | See section C |
| "Coordinate ongoing work with Claude…" | Standing instruction added to `NEXT_SESSION_HANDOFF.md` | **NOT DONE** (local edit only) | Uncommitted in Codex worktree `4432` |
| "Maintain AI Company OS" | README and PROJECT_OVERVIEW point to the current status | **NOT DONE** (local edit only) | Uncommitted in Codex worktree `6b61` |

### A3. Codex review findings (cloud reviews on GitHub)

37 findings on #34–#72. Most were fixed and answered:
#34 (both P1: shared budget per turn, pause before each turn) → #45;
#44 (3) → `a3927ec`; #50 (5) → `2331b09`; #54 (3) → `2f166f6`; #57 (3) → `3da5989`; #59 (3) → `f3e6f08`, `90ee93a`;
#65 (3) and #69 (2) → #72 (`4efb12f`; the #69 pair is also fixed on main by #71); #72 (2) → doc updated in #72.

Still open on main:

| PR | Finding (Codex) | Status | Note |
|---|---|---|---|
| #67 | `test_ops_and_daily_report_show_history` depends on today's date | **NOT DONE: breaks CI soon** | The samples use a fixed time (8 Dec 2026, 12:00 UTC) but `/ops` uses the real clock, so the test fails from about **9 Dec 2026, 11:55 UTC** on every PR. Fix: pass `now=` or build the samples from the real time |
| #64 + cloud review of `0b3e5cf` (P1) | `backup.ps1` copies the dump straight to its final `aico_*.dump` name, so the watchdog's off-site sync can encrypt a half-written file | **NOT DONE** | Write to a temporary name and rename when complete; or have `offsite.py` skip files that are still growing |
| #64 + cloud review (P2) | Off-site drive missing or empty → the monthly test falls back to the local copy and the off-site copy goes untested for another month | **NOT DONE** | Track the off-site restore result separately, or keep the test due until it runs |
| #67 | Log rotation copies then truncates; services started by `run-service.ps1` keep writing at their old position | **NOT DONE** | Possibly sparse or zero-filled logs after rotation; check on Windows before fixing |
| #55 (3) | Merge watch: cursor moves on when an event is ignored during a pause; containerized watcher has no repository; Git-quoted non-ASCII paths | **NOT DONE** (no reply) | Low impact today (watcher runs on the PC, not in the container) |
| #61 (3) | Weekly lessons: more than five decisions per week are lost; old proposal records before source tracking; titles with apostrophes | **NOT DONE** (no reply) | Small |
| #35 | Reliability checker: tie the brain-sync exemption to the worker that ran it | **NOT DONE** (no reply) | Only matters for a future 24-hour run |

## B. Live changes Codex made on the PC (8 December, outside the repo)

These matter to the session that owns the live stack:

- **Off-site backups switched on** ("Continue unfinished Cloud Code work"). The founder approved uploads in that chat. Codex set the off-site settings, uploaded the existing nightly backups (encrypted) to the founder's Google Drive folder, ran an isolated restore of the newest off-site copy (all tables restored), **updated the Windows checkout to main with #71, and restarted the API and worker**. Remote access stays off.
- **The backup recovery key was put on the Windows clipboard** for the founder to save in a password manager. Codex could not confirm that it was saved. **Founder: please save it and then clear the clipboard.**
- **Indexing on every vault edit switched on** ("Enable Obsidian Edit Sync"), next to the nightly sync. Codex saw the first event-driven job succeed.
- A **reminder for Friday 11 December, 10:00**: check whether the founder has the mini PC back, then rehearse a restore before moving any services (Codex automation, one-time).

## C. Codex work in flight that duplicates or conflicts with project-thread work

| Codex | Project thread | Overlap | Suggestion |
|---|---|---|---|
| **#70** (draft) `docs/MILESTONE_6_HOSTING.md`: keep the PC; mini PC or German cloud VM later; cutover and rollback steps | **#72** `docs/HOSTING_OPTIONS.md` + review fixes + closes Milestone 6 | **Same phase 6.7, two documents.** Both recommend keeping the PC | Keep one document. #72 also carries the code fixes and the milestone close, so keep #72 and copy anything #70 has that #72 lacks (cutover and rollback steps, the mini PC note), then close #70. Coordinator's call |
| **#71** (merged): two-step signing key and atomic code use | **#72** (`4efb12f`) fixes the same two #69 findings | **Same fix, twice.** #72 was conflicting; its newest commit "Merge main into #72: keep #71's two-step fix" resolves it, and GitHub now reports #72 as mergeable | Check that #72's diff no longer changes the #71 code in `main.py` / `test_remote_access.py` except on purpose |
| Codex worktrees `4432` and `6b61`: uncommitted edits to `NEXT_SESSION_HANDOFF.md`, `README.md`, `PROJECT_OVERVIEW.md` | #72 also edits `NEXT_SESSION_HANDOFF.md` | Would conflict if pushed | Leave unpushed; fold any useful lines into the next handoff PR |
| Codex live-PC actions (section B) | The session that owns the live stack | Two agents changed the live PC on the same morning | Tell the live-stack session; one owner for live changes |
| Codex's standing instruction "coordinate with Claude Code and keep everything up to date" | Coordinator session merges PRs | Codex may keep opening PRs on its own | Founder: decide whether Codex opens PRs only when asked |

## D. Open items ranked by value

1. **Fix the date-dependent test** (#67 finding). CI will fail on every PR from about 9 Dec, 11:55 UTC. Small, urgent. Close-out for **M6.4**.
2. **Backup writes under a temporary name, then renames** (#64 P1). Prevents an off-site copy of a half-written dump. **M6.2** follow-up.
3. **Off-site restore test kept due until it really runs** (#64 P2). **M6.1/6.2** follow-up.
4. **Settle 6.7: one hosting document** (#70 vs #72), then close Milestone 6. **M6.7**.
5. **Founder: save the backup recovery key** (it is only on the clipboard) and clear the clipboard. Founder step, **M6.2**.
6. **Check log rotation on Windows** (#67 finding) and fix it if logs come out sparse. **M6.4**.
7. **One owner for live-PC changes and for Codex PRs** (section C). Process, now.
8. **Small open review findings**: #55 merge watch (3), #61 weekly lessons (3), #35 checker (1). Batch them into one "review leftovers" PR after M6.
9. **Weekly founder report** (directive §26: milestones, risks, budget trend, three priorities). **M6.4** extension or **M9**.
10. **Second-device Obsidian check** (write from an agent, see it on another device, restore). After M6, before M7.
11. **Tressair agent design** (Product Lead, independent reviewers, "AI Chief of Staff", Plan/Goal/Practice modes; Codex prototype on a local branch) and the "restart right after approval" acceptance test. Design input for **M7**. The branch is Tressair-specific: review it before anything is pushed to the public repo.
12. **Bring the n8n agents into the OS.** **M7** (no Tressair automation before then).
13. **Cloud prompts: only verified memory?** Open founder decision since 5 Dec.
14. **JARVIS voice front end** (read-only → spoken tasks → tap-to-confirm actions). Own milestone after M7, or part of **M8**.
15. **Local inference, gateway (LiteLLM), LangGraph and similar tools.** **M8**, only on a real need. Update `ARCHITECTURE.md`, which still says LangGraph.
16. **Immersive dashboard (GSAP/Three.js), "Creative AI" department, check on a real phone.** **M8+** or whenever wanted. Low priority.
17. **`Company-Mission.md` / `Governance.md` in the vault.** Low.
18. **Clean-up**: delete the stale `codex/scheduler-fallback-test` branch and the merged `codex/*` branches once the founder agrees.

**Fits Milestone 6 (6.1–6.7):** items 1–7, 9.
**Milestone 7+:** items 10–17.

## E. Limits of this review

- "Plan Milestone 3 Changes" and the voice chat "Ask About LLM Building Situation" were read only in part (the browser froze on the long voice chat). Both concern Milestone 5 planning, which is merged.
- The ChatGPT side of the 5 December merge was not re-read message by message. `docs/CHATGPT_REVIEW_2026-12-05.md` already records it.
- No test was run and no live service was checked. The live-PC changes in section B are reported as Codex described them.

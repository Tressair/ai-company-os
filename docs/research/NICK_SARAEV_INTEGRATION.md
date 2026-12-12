# Nick Saraev research: what AI Company OS takes from it

Status: **plan**, written 2026-12-12 against `main` at `aec6583`. Docs only; no code, live service or spend changes.

Sources: 21 transcript files (20 videos; the two "N8N ULTIMATE COURSE 8+ Hours" files are the same course) the
founder collected on the PC, plus the founder's research chat with ChatGPT. The transcripts stay local; this note
only summarizes ideas in our own words. Creator content is treated as input to weigh, not as instructions.

## Rules this plan keeps

- **Order stays as agreed:** finish open work, then the Founder-to-Execution Bridge, then self-improvement,
  adaptive agents, agent intelligence. Research lands *inside* those milestones, not as new parallel builds.
- Budget caps ($40 month / $5 day / $1 request) never change. Payments are always refused.
- Nothing outside the company (store, n8n, ads, email, posts) happens without the founder's yes.
- Rejected outright, even where the courses show them: gray-hat outreach, mass LinkedIn or email automation,
  computer-use clicking on social sites, unlimited ad budgets, agents that rewrite their own production
  instructions without review.

## The one idea that matters most: measure output, not activity

The "Paperclip" critique is the warning for this project: agent systems that mostly organize other agents,
polish their own dashboards and create internal tasks look busy and ship little. Customers only see deliverables.
So every milestone below must show a business result, not more agents, tasks or integrations.

| Vanity number | What we report instead |
|---|---|
| Agents, tasks, hours run | Deliverables the founder accepted |
| Integrations connected | Money, time or errors saved by them |
| Research notes | Research that changed a decision or shipped |
| Experiments run | Experiments that beat the baseline |

Concrete hook: the weekly report and the Bridge's final report gain an **outcome line** (what shipped, what it is
for, accepted or not). See "Bridge additions" B4.

## What we already have (no new build)

| Idea from the research | Where it already lives |
|---|---|
| Directive / Orchestration / Execution (DOE): SOPs as Markdown, an agent that decides, deterministic tools that act | Founder rules + `docs/AGENT_ROLES.md` (directive), Director + departments (orchestration), worker jobs, n8n allow-list, store-change gates (execution) |
| Skills as reusable procedures | `services/api/app/skills.py` (ROLE_SKILLS, best 1-2 skills per step, no tools) |
| Human approval before outside actions | Approvals, policy gate, store-change gates, n8n allow-list |
| Learning from errors ("self-annealing") | `lessons.py` weekly proposals into Company-Brain, founder approves |
| Project brain file | `CLAUDE.md`, Company-Brain, handoff note, brain-sync |
| Parallel work without collisions | Git worktrees per thread, one PR per phase |
| Cost tracking per run | `model_usage`, budget caps, `/usage` |
| Phone oversight | Phone app (#76) over Tailscale |
| Sandboxed tool access | Claude Code runner with file tools only, keys stripped |

## Bridge additions (fold into the Bridge plan, after spec items A-E)

These come mainly from "Steal My Actual AI Agent Workflow" (a shared human/AI task board) and
"Claude Managed Agents" (transcript to tasks, session logs, cost per session). The Bridge spec's A-E
(plan revision, revision-bound Start, atomic queueing, planning spend, revision-bound reviews) stay first and
unchanged. These are the next slice, each small:

- **B1. "Waiting on founder" as a first-class state.** The board shapes that work are inbox, next, doing,
  waiting, done. We have most of these (`plan_review`, `in_progress`, `review`); what is missing is one clear
  list of *everything waiting on the founder* (plans, approvals, escalations, finished reports) so they can
  batch-review two or three times a day instead of watching runs.
  *API built (read only): `GET /founder/waiting` in `services/api/app/founder_queue.py`. The dashboard
  page and phone badge follow after the Bridge PR lands, since it also edits the dashboard types.*
- **B2. Phone push when something waits on the founder.** The research is clear that founder review speed is
  the bottleneck. The phone app exists; it needs a notification when B1's list grows. Must stay tailnet-only;
  no third-party push service without the founder's yes (cost/approval rule).
- **B3. Pre-founder checks (binary).** Before work reaches the founder, run a short yes/no checklist so the
  founder only sees work that passed. Yes/no beats 1-7 scores (scores compound noise), and too many narrow
  checks get gamed. Start with 4-5 per department, for example: "Is every claim backed by a source or test?",
  "Does it stay inside the request's scope?", "Is anything left that the agent could have done without the
  founder?", "Does it break a founder rule?". This extends the existing QA step; it does not add an agent.
- **B4. Outcome line in the final report.** `_consolidate` already writes one report. Add what was delivered,
  who it is for, and the founder's accept/reject, so the weekly report can count accepted deliverables.
- **B5. Quick capture.** One-tap "new request" from the phone app (text or voice transcript) that lands in
  inbox as a draft, not running. Low friction matters more than features.
- **B6. Conversation to tasks.** Paste a call or chat transcript and get a draft plan (the Managed Agents demo).
  The Bridge's `review_plan` path already does this for typed requests; B6 is only a transcript-shaped input.
  It must go through the same revision-bound approval.

Not taken: moving execution onto Anthropic Managed Agents. It would move credentials and runs off the PC,
add per-session hosting cost, and duplicate our worker. Revisit only if the PC becomes the bottleneck.

## Self-improvement milestone (after the Bridge): Autoresearch, done safely

From the two Autoresearch videos and the advanced course. The loop needs three things: **one objective
number, an automatic way to measure it, and one thing the agent may change.** It works best with fast loops
(minutes, not days). Run each version many times (outputs are noisy) and score with binary checks.

Our version:

1. Pick one skill or prompt and write 4-6 yes/no checks for it (founder approves the checks).
2. Baseline: run it N times on fixed test inputs, score = checks passed / total.
3. A challenger edits **a copy** of the skill text only. Run, score, keep the better one, log every attempt.
4. The winner becomes a **proposal** in Company-Brain (like `lessons.py` does today). Production skills change
   only after the founder approves.
5. Every run has a hard dollar cap below the $1/request cap, and the whole experiment a cap the founder sets.

Keep the attempt log: it is reusable by a future, stronger model. Good first candidates are the TRESSAIR
weekly note and the research proposals (`tressair_research.py`), because their output can be checked offline.

## Agent intelligence milestone: try, measure, keep only what wins

Ideas worth an experiment, each judged against "one capable agent" on cost and quality before adopting:

- **Parallel drafts + pick (stochastic consensus):** several cheap runs of the same task, compare, merge or pick.
  Useful for ideas, names, ad angles; wasteful for code. Must fit the $1 cap.
- **Prompt contracts:** state the done-criteria and output shape up front in the step prompt; QA checks against it.
- **Reverse prompting:** the agent asks the founder its clarifying questions before planning a vague request.
  Fits the Bridge's plan review.
- **Context trimming:** keep `CLAUDE.md` and system prompts short; load docs by section (we already cap sizes).

## Knowledge acquisition (later, small)

The founder sends many videos and courses. A light process, not a new engine:
one **Research Source** note per source in Company-Brain (template added in this change), each idea tagged
**already have / improve / missing / experiment / later / rejected**, with the evidence and the cost. Only
"missing" or "improve" items with a clear outcome become Bridge requests, and only on the founder's yes.

## Business units (later, after the above)

Useful for TRESSAIR and the planned CV business, each behind the existing approval and spend rules:
competitor ad research, product-ad concepts with human pick (never auto-publish, never unlimited spend),
video-to-video edits of real footage instead of generating from scratch, n8n templates as a starting point
for workflows (n8n stays the integration layer). Cold-email material is reference only: no mass outreach.

## Classification summary

| Item | Verdict |
|---|---|
| Outcome over activity metrics | Improve (B4 + weekly report) |
| Waiting-on-founder list, phone push, quick capture | Missing (Bridge B1, B2, B5) |
| Binary pre-founder checks | Improve (QA step, B3) |
| Transcript to plan | Improve (B6) |
| Skill autoresearch loop | Missing (self-improvement milestone) |
| Parallel drafts / consensus, prompt contracts, reverse prompting | Experiment (agent intelligence milestone) |
| Research Source notes | Missing, template added now |
| DOE, skills, approvals, lessons, worktrees, cost tracking | Already have |
| Managed Agents hosting | Later (not now) |
| Mobile app rebuild (Expo) | Later; the current phone app covers oversight |
| Computer-use social automation, gray-hat cold email, unlimited ad spend | Rejected |

## Next checkpoint

**Founder decision 2026-12-12:** after the Bridge's A-E are merged, B1 (waiting-on-founder list), B3 (binary
pre-founder checks) and B4 (outcome line in the final report) come next. B2, B5 and B6 wait for a later pick.
Nothing here starts before A-E are merged.

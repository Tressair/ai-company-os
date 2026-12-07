# Tressair workflow prototype and peer-review handoff

## Open the demo

Run the local preview from `apps/web` in the isolated prototype worktree.

```powershell
node scripts/tressair-preview.mjs
```

Open [AI Agents](http://127.0.0.1:3217/agents) and choose **Tressair workflow prototype**. The launcher uses the existing Command Center shell with a loopback fixture for its read requests. The fixture rejects writes. It starts no Core API, workers, database, integrations, or model providers. Press `Ctrl+C` in the launcher terminal to stop it. The repository's locked web dependencies must be present.

| Mode | What to try |
| --- | --- |
| Plan | Reassign demand research to Customer Insights Specialist. See the expected outputs, dependencies, independent checks, and founder gates. |
| Goal | Simulate the approved goal. Confirm the assignment follows the draft, check the two passing reviews, and read the pending founder brief. Select the incomplete sourcing, failed claims, or budget scenario and simulate again. |
| Practice | Open the accepted sample to see a completed evaluation. Each fixture starts with the sample roster. |

The Product Lead owns the evaluation. Two specialists provide demand and sourcing evidence. Independent Finance and Claims reviewers check the assessment. The AI Chief of Staff coordinates the handoff to the founder. The prototype maps this role to the existing `director` identity as a design proposal. The title appears in the prototype and the live agent record remains outside this slice.

Plan edits live in the current browser session and invalidate the previous Goal result. Goal displays a deterministic snapshot at the first stop. Practice includes a synthetic founder decision. The prototype has no persistence and creates zero real approvals, tasks, queue jobs, or spend. The sample prices, thresholds and skill versions exist only for review.

## Peer review after the 24-hour result

**Checkpoint.** Review the reliability run's actual result and owner handoff before combining work. The prototype starts from GitHub `main` at `3ac89a17c48a16dae040cce10bef2a90a2e6f5c4`. Check the base again before integration. Review the local diff and [AI Chief of Staff prompt draft](AI_CHIEF_OF_STAFF_PROMPT_DRAFT.md) together. The source CEO-Tressair project is reference material. The prototype uses the patterns of chief accountability, specialist evidence, reusable skills, and independent claims review.

| Question | Evidence to check together |
| --- | --- |
| Where should the workflow contract live? | Start with `Task.kind` (`root`, `work`, `review`), `reviews_key`, artifact references and `request.run`. Can bounded, validated metadata carry project owner, role, skill name/version and a plan revision? Define which fields the server must enforce and which are display-only before adding a task or run type. |
| How do we preserve approval safety? | Run plan edits and Start through the existing founder endpoints and request lock. Preserve action policy, independent review and server-enforced budget reservations. Decide whether the final internal decision is request acceptance or needs an audited decision record. Bind any executable authorization to its exact task, action, payload and applicable revision. Verify that edits or retries cannot convert builder metadata or the business decision into authority for an external action. |
| How does a blocked or interrupted run resume? | Review duplicate delivery, stale leases, evidence replacement and concurrent review. Existing QA can create rework rounds and redirect downstream dependencies. Test two independent reviews tied to the same assessment revision, including one passing and one failing, then a restart during rework. Decide which sibling verdicts are invalidated. Require one founder brief per reviewed revision and preserve hold reasons across restarts. |
| Who owns the next slice? | Proposed split for agreement. Claude Code traces the plan, queue, policy and recovery invariants. Codex owns the dashboard and fixture workflow. Both review the contract and edge cases. The founder decides the display title, role assignments and integration scope. |

### Existing code to review

- `apps/web/components/plan-editor.tsx` and `services/api/app/main.py` for plan review, editing, and Start.
- `services/api/app/orchestrator.py` for dependency order, action clearance, QA rework and founder acceptance.
- `services/api/app/worker_runtime/worker.py` and `budget_guard.py` in the same directory for leases, request locking, and reservations.
- `services/api/app/adapters/prompts.py` for the current Director planner schema. The draft handoff requires an explicit server-side mapping before it can be used as runtime input.

## Verification commands

The local prototype checks cover the production build, TypeScript, and six fixture tests. Headless Chrome covers entry through AI Agents, draft assignments in Goal, the pending decision and three stop cases, accepted Practice, stale-result invalidation, and mobile width. The browser observed only loopback GET requests. A separate write check received HTTP 405 from the fixture. Runtime approval enforcement and restart behavior remain peer-review items for any later integration.

Run the checks from `apps/web` with Node.js that supports native TypeScript stripping.

```powershell
node --test lib/tressair-prototype.test.mjs
npm.cmd run typecheck
npm.cmd run build
```

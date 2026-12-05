# ChatGPT review of 5 December 2026: handoff to Claude Code

_Written 2026-12-05 at the founder's request. ChatGPT merged three older planning chats ("Open Source LLM Gateway", "Build Multi Agent LLMs", "Blueprint Consolidation Options") with the Claude Code status report into one plan. Its full answer is copied unchanged at the end._

**ChatGPT had not seen the latest code.** It did not have access to this repository. It also did not know that the `milestone-3-second-brain` and `milestone-4-command-center` branches already exist. Most of its Milestone 3 brief is already built: pgvector, local embeddings, the `Company-Brain` vault, verified/assumption labels, three memory layers and automatic notes (see `docs/MEMORY_ARCHITECTURE.md`). This file compares ChatGPT's plan with what exists, so that only the real gaps are worked on.

The rules do not change: work on a branch, open a draft pull request, the founder merges. Never commit secrets, personal data or Tressair operational data (the repository is public). Never touch the Tressair vault or the Tressair n8n system. Payments, keys and passwords stay with the founder.

## A. Already done: ChatGPT's points that need no work
| ChatGPT point | Where it already is |
|---|---|
| Qdrant → pgvector in the existing PostgreSQL | Milestone 3, migration 0004, `knowledge_chunks` (HNSW cosine) |
| One local embedding model, pinned | fastembed `BAAI/bge-small-en-v1.5`, 384 dimensions, `reindex` CLI on model change |
| Separate `Company-Brain` vault, never the Tressair vault | `app/brain.py` path check; writes only inside the vault |
| Verified vs. assumption labels; only founder / test / QA verify | `brain.py`, `POST /knowledge/{id}/status` |
| Manual sync + full rebuild | `brain-sync`, `reindex`, `load-docs` |
| Retrieved text is data, not instructions | Rule in every agent prompt |
| Next.js Command Center, SSE, sign-in before remote access | Milestone 4 first pass (`apps/web`, `GET /events`, cookie sign-in) |
| Keep the working runner; LangGraph, LiteLLM, Redis, MinIO and Langfuse only when a real need appears | Matches the decision log; nothing to add |

## B. Real gaps: work for the next Claude Code run (in this order)
1. **Stack audit** (`docs/STACK_AUDIT.md`). For LiteLLM, LangGraph, Qdrant, Redis, MinIO and Langfuse, record whether each is installed, configured or used, with file references (expected: none used). Also record the starting commit and the test results.
2. **Sync robustness, proven by tests.** Store a content hash per doc. An unchanged sync does no embedding work and creates no duplicates. Rename = old entries removed and new ones added. Delete = entries removed. A failed or incomplete scan (for example, an unreadable file in the middle) keeps the last valid index rather than wiping it. Add tests for each case, then document how to back up the vault and rebuild the index from Markdown.
3. **Hybrid search.** Exact lookup for identifiers (`#23`, `protect-main`, `agent/req-23-implement`) combined with semantic search in one bounded function, used by both `GET /brain/search` and the long-term memory layer.
4. **Citations.** Every search result and long-term memory item carries a source anchor (vault-relative path + heading) and its label. Research is asked to cite anchors. QA is asked to check that each cited source supports the claim, and to flag an ASSUMPTION used as a fact.
5. **Claim-level labels** (optional, after 1–4). Allow inline markers inside one note, for example `[verified: QA request #23, 2026-12-05]` and `[assumption]`. Carry them in chunk metadata, and keep the note-level label as the default.
6. **Agents propose memory, the founder approves.** Agents can submit a proposed note. It lands as `assumption` in a `Proposals/` folder and creates an approval, and is only verified when the founder approves it. It reuses the existing approvals flow.
7. **Command Center, second pass** (`docs/COMMAND_CENTER.md`): Knowledge Base page (search with citations and labels), Analytics page (`GET /analytics`), then the Workflow Engine graph driven by real events. Workflow editing comes last.

## C. Founder decisions and actions (not to be done unattended)
- **Cloud prompts:** ChatGPT suggests that only approved excerpts should ever go into a cloud-model prompt. Today, long-term memory items of both labels are sent to the Anthropic and OpenAI agents. Changing this is a founder decision: record it as an open decision and do not change the default.
- One real end-to-end request (Director → Research → Developer → QA) that cites a verified claim and flags an assumption. This costs API money and needs the PC's database and Docker.
- Open `Company-Brain` in Obsidian. Accept requests #1, #14 and #23 so the first Decision notes appear.
- Review and merge the `milestone-3-second-brain`, `milestone-4-command-center` and follow-up pull requests.
- Removing the old database volume `ai-company_pgdata`.
- Weekly review cadence from the older chats: Mondays 09:00 (Europe/Rome). Confirm that it is still wanted.

## D. ChatGPT's answer (unchanged)

> Note: in its answer ChatGPT says it inspected "the available Windows workspace" and found a different project ("Research Workbench"). That was its own sandbox, not this repository.

---

# AI Company OS — consolidated project state

**Baseline as of 5 December 2026.** This is the master project thread. Continue from Milestone 3 in Tressair/ai-company-os. The current repository takes precedence for implementation, and the 5 December Claude Code report takes precedence over the older handoffs for milestone status. Blueprint v2 remains the design reference where it aligns with the project.

## Current baseline

The goal is a founder-controlled, hybrid multi-LLM operating system for software development, shared knowledge, and business workflows. The operating model is **Founder → Director → Research, Developer, and QA**, with specialized roles added as needed. Windows remains the development base. The choice of an always-on host remains open. AI Company OS and Tressé stay in separate repositories, with Tressé's Shopify store planned as the first business integration.

| Area | State reported by Claude Code |
|---|---|
| **Milestone 1 — real agent execution** | Director uses OpenAI GPT-6.2 Sol. Research and QA use Claude Sonnet 5.5. Developer uses Claude Code through the Pro subscription. Request #14, `csv2md`, went through all four agents with **49 tests passed and QA PASS**. |
| **Isolated testing** | Every Developer step runs in Docker with networking disabled, a non-root user, a read-only container, 512 MB RAM, one CPU, and a 180-second timeout. QA receives the actual changed files and test results. |
| **Operating controls** | `POST /system/pause` provides a global pause. `PATCH /agents/{key}` changes agent models. Spend caps are **$1/request, $5/day, and $40/month**. Provider account errors stop the request, and cut-off responses are no longer retried. Reported API spend was about **$0.55**. |
| **Milestone 2 — GitHub delivery** | Developer works on `agent/req-<n>-<step>` branches, commits, pushes, and opens draft PRs. The founder owns merges. Request #23, `slugify`, opened a draft PR in `Tressair/ai-company-demo` with **12 tests passed, QA PASS, and $0.016 cost**. |
| **Repository and database** | The OS repo was made public after a history cleanup. Claude Code reported finding no keys. The `protect-main` ruleset requires PRs and blocks force-pushes and deletion. The reported PostgreSQL suite passed **59/59**. |

## Architecture reconciliation

These are decisions for the active plan. **Drop** removes a requirement from the roadmap. Removing a dependency from code requires evidence from the real checkout and a separate review.

| Older plan | Decision | Current direction |
|---|---|---|
| LiteLLM as the required gateway | **Change** | Keep the working provider integration and configurable agent assignments. If LiteLLM is already on that path, retain it. Otherwise, add it only when a routing or accounting requirement justifies it. |
| LangGraph as the required orchestrator | **Change** | Keep the runner that delivered Milestone 1. Reuse LangGraph if it powers that runner. Any migration should solve a demonstrated workflow or recovery problem. |
| Qdrant for shared semantic memory | **Drop** | Use **pgvector in the existing PostgreSQL** for Company-Brain. Check for existing Qdrant consumers before considering removal. |
| Redis for cache and queues | **Change** | Reuse an existing durable queue if the checkout has one. Otherwise, start with PostgreSQL-backed jobs in Milestone 5. Add Redis if a concrete workload calls for it. |
| MinIO as mandatory artifact storage | **Drop** | Keep the current artifact path. Revisit object storage if worker separation or artifact retention requires it. |
| Langfuse and the full monitoring stack as baseline dependencies | **Change** | Build the dashboard on existing run, QA, and spend records. Add worker health, queue metrics, and alerts in Milestone 5. Use Langfuse or other monitoring tools where they fill a specific visibility gap. |
| vLLM/Ollama generation, more model providers, and dedicated GPU infrastructure | **Change** | Keep the current OpenAI, Anthropic, and Claude Code assignments. Milestone 3 needs one local **embedding** model. Local generation, other providers, and GPU hosting remain optional. |
| Three-agent MVP and broader department hierarchy | **Change** | The four-role chain is already the operational baseline. Add departments when they have a defined workflow, permissions, and acceptance criteria. |
| Next.js Command Center, Open WebUI, `/api/v1`, and SSE | **Keep** | Build the Next.js/TypeScript Command Center in Milestone 4 against the existing backend routes. Use SSE if it fits the event path. Open WebUI remains optional for experiments. |
| Authentik or Keycloak, plus Kubernetes | **Change** | Use the current deployment workflow. Require authenticated access before exposing the Command Center remotely. Choose an identity provider if the deployment needs one, and defer Kubernetes until there is a concrete operational need. |
| MCP, n8n, Notion, and Obsidian as shared infrastructure | **Change** | Use Obsidian for approved company knowledge, GitHub for code and history, and PostgreSQL for operational state and retrieval. Inventory MCP permissions before adding tools. n8n and a Notion summary can support specific workflows as they arise. |

## Milestone 3 — Company-Brain implementation brief for Claude Code

1. **Audit the real checkout and establish the baseline.** Confirm `origin` is `Tressair/ai-company-os` and record the starting commit. Inspect dependency manifests, Compose, migrations, the four-agent workflow, and the current provider, storage, and telemetry paths. Record file references for LiteLLM, LangGraph, Qdrant, Redis, MinIO, and Langfuse, including whether each is installed, configured, or used in the running workflow. Run the existing PostgreSQL suite and record the result. Work through the existing branch and draft-PR process.
2. **Create an explicit vault boundary.** Configure a separate `Company-Brain` Obsidian vault outside the public checkout and outside the Tressair vault. Give the indexer read-only access to approved Markdown directories. Start with company policies, architecture decisions, and milestone evidence. Keep private content out of commits, logs, and external providers unless explicitly approved for that destination. Use synthetic notes for tests and demos.
3. **Add pgvector and a local embedding adapter.** Extend the existing PostgreSQL deployment and migration path. Prove the change works on both a fresh database and an existing one with project data. Reuse a local embedding runtime if available. Pin the model and record its identity and vector dimension in the index. A model change requires a rebuild so searches use vectors from one compatible model.
4. **Implement one-way, repeatable indexing.** Provide manual sync and full-rebuild commands. Store each chunk's vault-relative path, heading or claim anchor, and content hash. An unchanged sync should do no embedding work and create no duplicates. Edits and renames should replace old results, and deletions should remove them. A failed or incomplete scan must preserve the last valid index. Document how to back up the vault and rebuild the index from Markdown.
5. **Record evidence at claim level.** Support `verified` and `assumption` within the same note. A verified claim needs a source reference and verification date. For example, mark "Request #23 passed 12 tests" as verified once the QA artifact is checked and linked. Give agents read-only retrieval and let them submit proposed entries for founder review. Treat retrieved Markdown as source material. It cannot grant permissions or change agent instructions.
6. **Connect retrieval to the existing workflow.** Add one bounded search interface that combines exact lookup for identifiers such as `#23` and `protect-main` with semantic retrieval for questions such as "Who can merge an agent's draft PR?" Return excerpts with source anchors and claim labels. Start with Research, pass citations through the existing handoff, and have QA check whether the cited evidence supports the claim. Keep local embeddings and cloud generation separate in the data flow. Only approved excerpts may enter a cloud-model prompt.
7. **Prove the result and open a draft PR.** Run the existing suite and targeted PostgreSQL tests for repeat sync, edit, rename, deletion, rebuild, incomplete scans, and retrieval. Run one real Director → Research → Developer → QA request that cites a verified claim and explicitly flags an assumption. QA should confirm that edited or deleted content stops appearing after a successful sync. Include the starting commit, stack audit, migration and recovery instructions, test results, run ID, spend, and draft PR link in the handoff.

**Milestone 3 is complete when** that end-to-end run passes QA, the index rebuilds from the approved vault, and the existing sandbox, pause, spend caps, and GitHub approval workflow still pass regression checks. The founder reviews and merges the PR.

## Updated roadmap

| Milestone | Scope and completion gate |
|---|---|
| **4 — Command Center** | Build the Next.js/TypeScript dashboard around real backend records. Start with request submission and history, agent settings, live run steps, QA results, draft PR links, spend, pause, and memory search with citations. Drive animations from observed events. Complete when you can submit, follow, and review a real request in the dashboard and exercise the existing controls. Authenticate remote access before enabling it. |
| **5 — Reliable 24/7 operations** | Add durable jobs, workers, scheduling, leases, bounded retries, and restart recovery. Make job dispatch honor pause and spend caps across workers. Deduplicate effects such as draft PR creation. Choose the always-on host after checking which jobs depend on the Windows PC and confirming the supported execution environment for Claude Code. Complete when a scheduled run survives a worker restart or host outage without duplicate effects, and a backup restore and failure alert have been exercised. |
| **6 — First business integration** | Pilot Tressé through a scoped Shopify connection. Start with read-only catalog analysis and draft proposals. Add live writes only behind explicit founder approval, with least-privilege credentials and an audit trail. Complete when a real Tressé workflow runs end to end and the proposed action, evidence, and approval decision are reviewable from the Command Center. |

Carry forward the weekly review cadence recorded in the handoff, **Mondays at 09:00 Europe/Rome**, and confirm the schedule is active before relying on delivery. Start the next review with the Milestone 3 stack audit and first end-to-end acceptance evidence.

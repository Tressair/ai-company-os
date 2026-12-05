# Stack audit (5 December 2026)

_Written by Claude Code during the overnight run of 2026-12-05, as item B1 of docs/CHATGPT_REVIEW_2026-12-05.md._

The older plans named six extra services: LiteLLM, LangGraph, Qdrant, Redis, MinIO and Langfuse. This audit checks the real code for each one. **Result: none of them is installed, configured or used.** The working system runs on FastAPI, PostgreSQL 16 + pgvector, the official Anthropic and OpenAI libraries, the Claude Code CLI and Docker (test runner only).

## Starting point

| Item | Value |
|---|---|
| Repository | `Tressair/ai-company-os` (`origin`) |
| Branch | `milestone-3-hardening` (based on `milestone-4-command-center` → `milestone-3-second-brain` → `main`) |
| Starting commit | `50dbf1e` (Docs: ChatGPT review of 5 Dec handed to Claude Code) |
| Tests at the start (SQLite, cloud workspace) | 77 passed, 1 skipped (the skipped test needs PostgreSQL) |
| Tests at the start (PostgreSQL 16 + pgvector 0.x, throwaway database in the cloud workspace) | 78 passed |
| Last PostgreSQL run on the founder's PC (from the changelog) | 78/78 |

How the audit was done: a text search of every tracked file (`git grep -i "litellm\|langgraph\|qdrant\|redis\|minio\|langfuse"`), plus the dependency lock files (`services/api/uv.lock`, `apps/web/package-lock.json`), `docker-compose.yml` and `.env.example`.

## The six services

| Service | Installed? | Configured? | Used in the running workflow? | Where it is mentioned |
|---|---|---|---|---|
| **LiteLLM** (model gateway) | No: not in `pyproject.toml` or `uv.lock` | No | No | Nowhere in the code or docs |
| **LangGraph** (orchestrator) | No: not in `pyproject.toml` or `uv.lock` | No | No. The Director loop is our own code: `services/api/app/orchestrator.py` | Plans only: `docs/ARCHITECTURE.md` (original design), `docs/DEVELOPMENT_ROADMAP.md` (unticked item), a comment at the top of `orchestrator.py` |
| **Qdrant** (vector database) | No: no container, no library | No | No. Semantic search uses pgvector inside PostgreSQL: `app/brain.py`, migration `0004_second_brain.py` | `docs/CURRENT_STATUS.md` ("not installed"), `docs/DECISION_LOG.md` and `docs/MEMORY_ARCHITECTURE.md` (decision to use pgvector instead) |
| **Redis** (cache, queue) | No: no container, no library | No | No. Background runs use one in-process worker thread: `app/runner.py` | `docs/CURRENT_STATUS.md` (plan: PostgreSQL-based queue, "no Redis") |
| **MinIO** (object storage) | No | No | No. Artifacts are rows in the `artifacts` table pointing at files in the workspace (`app/orchestrator.py`, `Artifact(...)`) | Nowhere in the code or docs |
| **Langfuse** (LLM tracing) | No | No | No. Every model call and its cost is recorded in our own `model_usage` table (`app/budget.py`, `app/adapters/live.py`) | `docs/CURRENT_STATUS.md` (deferred; a separate decision because the cloud version receives prompts) |

There is nothing to remove: no code depends on any of the six.

## What the running system actually uses

| Job | What does it | Files |
|---|---|---|
| API | FastAPI + Uvicorn | `services/api/app/main.py` |
| Database, operational state, audit log | PostgreSQL 16 in Docker (`pgvector/pgvector:pg16`), bound to 127.0.0.1 | `docker-compose.yml`, `app/models.py`, `migrations/` |
| Semantic memory | pgvector (HNSW cosine index) + local embeddings (fastembed, `BAAI/bge-small-en-v1.5`, 384 dimensions) | `app/brain.py`, `app/embeddings.py`, migration 0004 |
| Model calls | Official `anthropic` and `openai` Python libraries, called directly | `app/adapters/live.py` |
| Developer agent | Claude Code CLI (founder's subscription) | `app/adapters/claude_code.py` |
| Orchestration | Own Director loop (plan → hand-offs → QA → rework → report) | `app/orchestrator.py` |
| Background runs | One worker thread, one request at a time | `app/runner.py` |
| Spend control, usage records | Own `model_usage` table + hard caps | `app/budget.py`, `app/pricing.py` |
| Code tests by agents | Docker container without network (`aico-testrunner:1`) | `app/testrunner.py`, `infra/testrunner/Dockerfile` |
| GitHub delivery | `git` + `gh` CLI; only `agent/*` branches, draft pull requests | `app/gitflow.py` |
| Dashboard | Next.js 16 + Tailwind 4, localhost only | `apps/web/` |

## Conclusion

This matches the decision log: keep the working runner and add LiteLLM, LangGraph, Redis, MinIO or Langfuse only when a real need appears. Qdrant has been replaced by pgvector. The audit found no work to do here beyond writing this file.

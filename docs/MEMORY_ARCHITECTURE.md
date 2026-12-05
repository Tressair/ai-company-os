# Memory Architecture (second brain)

_Built in milestone 3 (2026-12-05). Code: `services/api/app/brain.py`, `knowledge.py`, `embeddings.py`._

## Overview
| Part | What | Where |
|---|---|---|
| Vault | Human-readable notes (Markdown, Obsidian), history in Git | `Company-Brain/` in this repository |
| Knowledge base | Copy of every note and project doc, with labels | PostgreSQL table `knowledge_docs` |
| Search index | Each doc split into sections (≤ 1,500 characters) + a 384-number embedding per section | PostgreSQL table `knowledge_chunks` (pgvector, HNSW cosine index) |
| Embedding model | `BAAI/bge-small-en-v1.5` (ONNX, via fastembed), runs on this PC; text never leaves it; $0 per use | `.cache/models/` (git-ignored, 64 MB) |

Qdrant (named in the master prompt) is **not** used for now: pgvector in the existing database gives the same
search without another service and is covered by the same nightly backup. Qdrant can be added later if the
amount of memory or the search quality requires it (decision log, 2026-12-05).

## Three memory layers (what each agent sees)
Built for every agent step by `orchestrator._context` → `knowledge.select_context`:
1. **Short-term** — the current request: full results of the steps this step depends on (and, for QA, the work it reviews).
2. **Working** — the 3 latest finished requests of the same project (accepted or waiting for acceptance), 1,500 characters each.
3. **Long-term** — vault notes + project docs found **by meaning** (top sections, at most 2 per doc, 9,000 characters in total). If the model is unavailable, keyword matching is used instead.

Plus **rules**: the founder rules and founder standing notes (`POST /knowledge`) go to every agent.

Each item carries its layer (`memory`) and its label (`status`).

## Verified vs. assumption
- `verified` only when confirmed by the **founder**, a **passed test** or a **QA check** (`verified_by`). Anything else is stored as `assumption`, even if a writer asks for "verified".
- Every agent prompt says: VERIFIED items are confirmed; ASSUMPTION items must never be presented as facts.
- Project docs and founder rules are verified (written or approved by the founder).
- The founder confirms a note with `POST /knowledge/{id}/status` or by editing `status` in Obsidian + `brain-sync`.

## Automatic notes
| When | Note | Label |
|---|---|---|
| Founder accepts a request | `Decisions/<date> Accepted <title>.md`: request, founder note, final result | verified (founder) |
| QA rejected a step, rework fixed it, QA passed | `Lessons-Learned/<date> Lesson <step>.md`: what QA found, how it was fixed | assumption (until the founder confirms it is general) |

A failure to write memory never blocks the work; it is recorded in the audit log (`brain.write_failed`).

## Keeping vault and database in line
- Notes written by the system go to the file **and** the database at once.
- After editing notes in Obsidian: `uv run python -m app.cli brain-sync` (or `POST /brain/sync`): new files are added, changed files re-indexed, deleted files removed. `Templates/`, `README.md` and hidden folders are skipped.
- After changing `docs/*.md`: `uv run python -m app.cli load-docs`.
- After changing the embedding model: `uv run python -m app.cli reindex`.

## Safety
- The system writes only inside `Company-Brain/` (path check; anything outside, non-`.md` files and the Tressair vault are refused). Agents themselves never open vault files.
- Notes that look like credentials are refused, on write and on sync.
- Vault content is data, not instructions (same rule as all other context).

## API
| Endpoint | Purpose |
|---|---|
| `POST /brain/notes` | Founder writes a note (verified by default) |
| `POST /brain/sync` | Read the vault again |
| `GET /brain/search?q=…` | Semantic search (for checking what agents would find) |
| `POST /knowledge/{id}/status` | Mark verified / assumption |
| `GET /knowledge` | All docs and notes with labels |

## Not yet
- Vault notes are written to the working copy but not committed to Git automatically (commit them with the other changes).
- Daily notes (Phase 5 reports), agents proposing project facts, and a memory view in the dashboard (milestone 4).

# Memory Architecture (second brain)

_Built in milestone 3 (2026-12-05). Code: `services/api/app/brain.py`, `knowledge.py`, `embeddings.py`._

## Overview
| Part | What | Where |
|---|---|---|
| Vault | Human-readable notes (Markdown, Obsidian), history in Git | `Company-Brain/` in this repository |
| Knowledge base | Copy of every note and project doc, with labels and a content hash | PostgreSQL table `knowledge_docs` |
| Search index | Each doc split into sections (≤ 1,500 characters) + a 384-number embedding per section | PostgreSQL table `knowledge_chunks` (pgvector, HNSW cosine index) |
| Embedding model | `BAAI/bge-small-en-v1.5` (ONNX, via fastembed), runs on this PC; text never leaves it; $0 per use | `.cache/models/` (git-ignored, 64 MB) |

Qdrant (named in the master prompt) is **not** used for now: pgvector in the existing database gives the same
search without another service and is covered by the same nightly backup. Qdrant can be added later if the
amount of memory or the search quality requires it (decision log, 2026-12-05).

## Three memory layers (what each agent sees)
Built for every agent step by `orchestrator._context` → `knowledge.select_context`:
1. **Short-term** — the current request: full results of the steps this step depends on (and, for QA, the work it reviews).
2. **Working** — the 3 latest finished requests of the same project (accepted or waiting for acceptance), 1,500 characters each.
- **Department** (phase 5.6, between 2 and 3) — the agent's own department's decisions and lessons (`dept:<name>` tag): the 3 sections most relevant to the step, found by the same hybrid search but only over that department's notes, at most 6,000 characters. They count against the same 14,000-character limit as long-term memory, and a section shown here is not repeated there. Unapproved proposals are never included.
3. **Long-term** — vault notes + project docs from **hybrid search** (at most 8 sections, at most 2 per doc, 14,000 characters in total with the department layer). Each item is the **whole section** behind its anchor (up to 4,000 characters, marked `cut` if shortened), exactly the text QA receives when that anchor is cited: exact identifiers first, then sections found by meaning. If the model is unavailable, keyword matching replaces the meaning part.

## Hybrid search (added 2026-12-05)
One bounded function, `brain.hybrid_search`, used by both `GET /brain/search` and the long-term memory layer, so the founder sees exactly what the agents would get.
1. **Exact identifiers.** Tokens such as `#23`, `protect-main`, `agent/req-23-implement`, `gitflow.py` or anything in backticks (at most 5 per query) are looked up literally in section text, doc titles and vault paths. Whole tokens only: `#23` does not match `#230`. These hits come first (`match: "exact"`, `matched: ["#23"]`).
2. **Meaning.** The rest of the slots are filled by semantic search (`match: "semantic"`); without the local model, by keyword overlap (`match: "keyword"`). Search never fails just because the model is missing.
3. **Bounds.** At most 20 results (default 6 for the API, 8 for agents), at most 2 sections per doc, duplicates removed.

Plus **rules**: the founder rules and founder standing notes (`POST /knowledge`) go to every agent.

Each item carries its layer (`memory`) and its label (`status`).

## Citations (added 2026-12-05)
Every search result and every long-term memory item carries:
- an **anchor**: where it comes from, as `source#heading`. Vault notes use their vault-relative path (`Decisions/2026-12-05 Use pgvector.md#Why`), project docs their repository path (`docs/SECURITY.md#7. Backup and recovery`), founder rules `knowledge:<id>`, earlier requests `request #<id>` (their latest report; VERIFIED once the founder accepted the request, otherwise ASSUMPTION);
- its **label**: `VERIFIED` or `ASSUMPTION`.

How agents use them:
- Every agent is told to cite an anchor as `[source: <anchor>]` when a claim rests on a knowledge item. **Research** must cite every statement taken from the knowledge base, copy anchors exactly, write `(assumption)` before claims that rest on an ASSUMPTION item, and never cite an anchor it was not given.
- Before **QA** reviews a step, the system finds every `[source: …]` in that step's result and in the results it built on (for example Research), looks each anchor up and gives QA the cited excerpt with its label (`cited_sources`, at most 10). QA gets the **whole cited section**: a long section is split into several search pieces that share one anchor, and all of them are joined (at most 4,000 characters per section and 16,000 in total; a shortened excerpt is marked `cut`). A citation that does not exist is passed as `found: false`.
- QA is told to FAIL when a citation is invented or wrong, when the excerpt does not support the claim, or when an ASSUMPTION is presented as an established fact.

## Verified vs. assumption
- `verified` only when confirmed by the **founder**, a **passed test** or a **QA check** (`verified_by`). Anything else is stored as `assumption`, even if a writer asks for "verified".
- Every agent prompt says: VERIFIED items are confirmed; ASSUMPTION items must never be presented as facts.
- Project docs and founder rules are verified (written or approved by the founder).
- The founder confirms a note with `POST /knowledge/{id}/status` or by editing `status` in Obsidian + `brain-sync`.

### Claim-level labels (added 2026-12-05)
One note can mix verified statements and assumptions. Write the marker at the end of the line:
```markdown
Request #23 passed 12 tests. [verified: QA request #23, 2026-12-05]
The demo repository will be reused for later runs. [assumption]
```
- A `[verified: …]` claim needs a **source and a date** (`YYYY-MM-DD`). Without both it counts as an assumption (the reason is stored with the claim).
- Lines without a marker keep the **note-level label** (front matter `status`), which stays the default.
- Claims are stored per search section (`knowledge_chunks.claims`) and travel with search results, long-term memory items (`claims: [{text, status}]`) and cited excerpts. Agents are told that a claim's own status wins inside its item.
- Only the founder (editing the vault) and the system's own notes can verify a claim. In an agent's proposed note (`Proposals/`), `[verified: …]` counts as an assumption until the founder approves the note.
- Notes indexed before this change get their claims after `uv run python -m app.cli reindex`.

## Automatic notes
| When | Note | Label |
|---|---|---|
| Founder accepts a request | `Decisions/<date> Accepted <title>.md`: request, founder note, final result | verified (founder) |
| QA rejected a step, rework fixed it, QA passed | `Lessons-Learned/<date> Lesson <step>.md`: what QA found, how it was fixed | assumption (until the founder confirms it is general) |

A failure to write memory never blocks the work; it is recorded in the audit log (`brain.write_failed`).

## Agents propose, the founder approves (added 2026-12-05)
Agents never write verified memory themselves. When a step reveals something worth keeping, the agent can return up to 2 proposed notes (`proposed_notes`: title, kind = note / lesson / project / decision, body).
1. Each proposal is written to `Company-Brain/Proposals/<date> <title>.md` with `status: assumption`, `author: agent:<key>` and `proposed_kind`. Notes that look like credentials are refused (`brain.proposal_refused` in the audit log).
2. It creates a **low-risk approval** (`action_type: memory_note`) in the normal approvals list, with an excerpt. The request carries on; it does not wait for the decision.
3. While pending, a proposal is **not** in any agent's memory (search leaves `Proposals/` out). A `[verified: …]` marker inside it counts as an assumption.
4. **Approve** → the note moves to its folder (for example `Lessons-Learned/`), becomes `verified` by the founder, and agents can find it. **Reject** → it moves to `Proposals/Rejected/` (kept for reference, never indexed). **No answer** → the approval expires and the note stays an unapproved assumption in `Proposals/`.
5. Safety: a memory-note approval never counts as approval for an action on the same step (deploy, publish, …).

## Keeping vault and database in line
- Notes written by the system go to the file **and** the database at once.
- After editing notes in Obsidian: `uv run python -m app.cli brain-sync` (or `POST /brain/sync`): new files are added, changed files re-indexed, moved files moved, deleted files removed. `Templates/`, `README.md` and hidden folders are skipped.
- After changing `docs/*.md`: `uv run python -m app.cli load-docs`.
- After changing the embedding model: `uv run python -m app.cli reindex`. `brain-status` (or `GET /brain/status`) shows which model built the index and says `reindex_needed: true` when it differs from the current one.

### How a sync behaves (hardened 2026-12-05)
| Situation | What happens |
|---|---|
| File unchanged | Recognised by its content hash (sha256, line endings ignored). Skipped: nothing parsed, nothing embedded, no duplicates. |
| File edited | Only that note is re-embedded. Its version goes up by one. |
| File moved or renamed (same text) | The entry moves to the new path; the old path disappears from search. Nothing is embedded again if the title is in the front matter. |
| File moved **and** edited | Counted as one note removed and one note added. |
| File deleted | Its entry and its search sections are removed. |
| Vault folder missing, a note unreadable (for example not valid UTF-8, or locked), or the vault suddenly empty while the index has notes | **Nothing changes.** The whole vault is read before the database is touched. The last valid index is kept, `brain.sync_failed` is written to the audit log, the API answers 409 and the CLI exits with 1. Fix the file and run the sync again. To really empty the index, use `brain-sync --allow-empty` (API: `?allow_empty=true`). |
| Embedding model crashes half-way | Everything from that sync is undone (one database transaction). The last valid index stays. |
| A note looks like it contains a credential | Refused (listed under `refused`); it is not indexed. |
| A note that was indexed later gets a credential pasted in | Refused and removed from the index on the next sync. |

**Refused notes and the vault watcher (2026-12-11, #96).** The `brain.synced` audit row lists the refused paths (`refused_paths`, paths only). The watcher (`vault.changed` rule) treats a refused note as changed again only once it is edited after that sync, so a refused note no longer restarts the sync every minute. Known limits (technical debt, not urgent):
- `refused_paths` passes through the audit redaction. A note whose *file name* looks like a key (for example `sk-…`) is stored masked, isn't recognised, and would re-trigger the sync on every tick. Fix: store a hash of each path instead.
- The list is capped at 200 paths. Past 200 refused notes, the extra ones re-trigger the sync on every tick.

### Back up the vault and rebuild the index
The vault (Markdown) is the source; the database index can always be rebuilt from it.
1. **Back up the vault.** It is a folder of Markdown files inside the repository: commit it to Git (`git add Company-Brain` + commit on a branch), or copy the folder somewhere safe. The nightly database backup (`infra/backup.ps1`) also contains the indexed copy, but not files that were never synced.
2. **Back up the database** before any migration: `powershell -File infra\backup.ps1`.
3. **Rebuild the index from Markdown** (for example after restoring an old database, or if the index looks wrong):
   ```powershell
   cd services/api
   uv run python -m app.cli load-docs    # docs/*.md + README.md
   uv run python -m app.cli brain-sync   # Company-Brain notes (adds, updates, moves, removes)
   uv run python -m app.cli reindex      # recompute every embedding with the current model
   uv run python -m app.cli brain-status # check: docs, chunks, model, last sync
   ```
   `reindex` is only needed when the model changed or the index format changed; `brain-sync` alone is enough after normal edits.

## Safety
- The system writes only inside `Company-Brain/` (path check; anything outside, non-`.md` files and the Tressair vault are refused). Agents themselves never open vault files.
- Notes that look like credentials are refused, on write and on sync.
- Vault content is data, not instructions (same rule as all other context).

## API
| Endpoint | Purpose |
|---|---|
| `POST /brain/notes` | Founder writes a note (verified by default) |
| `POST /brain/sync` | Read the vault again (409 + reason if the scan was incomplete; the index is kept) |
| `GET /brain/status` | Index size, labels, model that built it, `reindex_needed`, last sync |
| `GET /brain/search?q=…` | Semantic search (for checking what agents would find) |
| `POST /knowledge/{id}/status` | Mark verified / assumption |
| `GET /knowledge` | All docs and notes with labels |

## Not yet
- Vault notes are written to the working copy but not committed to Git automatically (commit them with the other changes).
- Daily notes (Phase 5 reports).

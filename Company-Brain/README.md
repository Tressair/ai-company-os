# Company-Brain

The long-term memory of the AI Company OS: plain Markdown notes you can read and edit in Obsidian.
This vault belongs to the AI Company OS only. Tressair's vault is separate and is never touched.

## Open it in Obsidian
Obsidian → "Open folder as vault" → choose this `Company-Brain` folder.

## Folders
| Folder | Who writes | What |
|---|---|---|
| `Decisions/` | system, when the founder accepts a request; founder | What was decided and why |
| `Lessons-Learned/` | system, when QA rejected work that was then fixed | What went wrong and how it was fixed |
| `Projects/` | founder (agents later) | Facts about a project |
| `Agents/` | founder | Notes about how an agent should work |
| `Daily/` | later: daily reports | |
| `Notes/` | founder, API | Anything else |
| `Templates/` | founder | Note templates (not read by agents) |

## Labels
Every note has a `status` at the top:
- `verified`: confirmed by the founder, a passed test or a QA check;
- `assumption`: not confirmed. Agents are told never to present it as fact.

To confirm a note, change `status: "assumption"` to `status: "verified"` and `verified_by: "founder"`,
then run `uv run python -m app.cli brain-sync` in `services\api` (or `POST /brain/sync`).

## How agents use it
Agents never open these files themselves. The system copies every note into the database, splits it
into sections and computes a local "meaning fingerprint" (embedding) for each, so an agent gets the notes
that are relevant to its task, even when the words differ. Text never leaves this PC for this.

Never write passwords, API keys or tokens here: notes that look like credentials are refused.

"""Command line helpers.

  uv run python -m app.cli seed      add the founding agents, projects, integrations (idempotent)
  uv run python -m app.cli check     show database type and row counts
  uv run python -m app.cli load-docs copy docs/*.md + README.md into the knowledge base (re-run after edits)
  uv run python -m app.cli brain-sync read the Company-Brain vault again (after editing notes in Obsidian);
                                     all or nothing: an unreadable note keeps the last valid index
  uv run python -m app.cli brain-status show what the search index holds and which model built it
  uv run python -m app.cli reindex   rebuild all search chunks + embeddings (e.g. after changing the model)
  uv run python -m app.cli talk "<topic>" [turns]
                                     talk time: Claude and ChatGPT discuss the topic, taking turns
                                     (free placeholders in mock mode; live turns use the budget caps)
  uv run python -m app.cli pr-merged <number> ["<title>"]
                                     report a merged pull request (phase 5.5): files one read-only
                                     follow-up review if the founder switched the pr.merged rule on
"""
import sys

from sqlalchemy import func, select

from . import brain, conversation
from .db import SessionLocal
from .knowledge import load_docs
from .models import Agent, AuditLog, Project, Task
from .seed import seed


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "help"
    with SessionLocal() as db:
        if cmd == "seed":
            print("seeded:", seed(db))
            return 0
        if cmd == "load-docs":
            print("knowledge docs:", load_docs(db, actor="founder:cli"))
            return 0
        if cmd == "brain-sync":
            result = brain.sync_vault(db, actor="founder:cli", allow_empty="--allow-empty" in argv)
            print("vault:", result)
            return 1 if result.get("error") else 0
        if cmd == "brain-status":
            print("index:", brain.index_status(db))
            return 0
        if cmd == "reindex":
            print("chunks indexed:", brain.reindex_all(db))
            return 0
        if cmd == "talk" and len(argv) > 2:
            if reason := conversation.blocked_reason(db):
                print("not started:", reason)
                return 1
            turns = int(argv[3]) if len(argv) > 3 and argv[3].isdigit() else 6
            result = conversation.talk(db, argv[2], turns, actor="founder:cli")
            for t in result["turns"]:
                print(f"\n[{t['name']} - {t['model']}]\n{t['message']}")
            print(f"\n-- stopped: {result['stopped']} | cost ${result['cost_usd']:.4f}")
            return 0
        if cmd == "pr-merged" and len(argv) > 2 and argv[2].isdigit():
            from . import events
            payload = {"number": int(argv[2]), "title": argv[3] if len(argv) > 3 else ""}
            print("event:", events.emit(db, events.queue_for(db), events.PR_MERGED, argv[2], payload,
                                        actor="founder:cli"))
            return 0
        if cmd == "check":
            print("database:", db.bind.dialect.name)
            for model in (Agent, Project, Task, AuditLog):
                print(f"{model.__tablename__}: {db.scalar(select(func.count()).select_from(model))}")
            return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

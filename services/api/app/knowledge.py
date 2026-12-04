"""Knowledge base: project documents as shared memory, and choosing what each agent sees.

- load_docs(): copies the project's Markdown docs into knowledge_docs (one row per file, version
  bumped when a file changes). A file that looks like it contains a credential is refused.
- select_context(): short notes (e.g. "Founder rules") always go to every agent; from the project
  docs only the sections that match the task are included, up to a fixed size, so prompts and
  cost stay small however many documents there are.
"""
import re
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .audit import _SECRET_VALUE, record
from .config import PROJECT_ROOT
from .models import KnowledgeDoc, utcnow

DOC_TAG = "project-doc"
NOTE_CHARS = 2000  # per always-included note
SECTION_CHARS = 4000  # per selected doc section
DOCS_CHARS = 9000  # all selected doc sections together
_WORD = re.compile(r"[a-z0-9][a-z0-9_\-]{3,}")
_STOP = {"this", "that", "with", "from", "have", "will", "your", "into", "about", "what", "when", "which",
         "each", "only", "them", "they", "then", "than", "there", "their", "would", "should", "could",
         "make", "more", "most", "also", "does", "done", "step", "task", "plan", "keep", "write", "under",
         "founder", "request", "agent", "agents", "part", "short", "based", "page", "guide"}
_ASSIGNMENT = re.compile(r"(?im)^[ \t]*[A-Z][A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD)[ \t]*=[ \t]*\S")


def default_doc_paths() -> list[Path]:
    return sorted((PROJECT_ROOT / "docs").glob("*.md")) + [PROJECT_ROOT / "README.md"]


def looks_secret(text: str) -> bool:
    return bool(_SECRET_VALUE.search(text) or _ASSIGNMENT.search(text))


def load_docs(db: Session, paths: list[Path] | None = None, actor: str = "system") -> dict:
    result = {"added": [], "updated": [], "unchanged": [], "refused": []}
    for path in paths or default_doc_paths():
        if not path.is_file():
            continue
        body = path.read_text(encoding="utf-8")
        title = f"doc:{path.name}"
        if looks_secret(body):
            result["refused"].append(path.name)
            continue
        doc = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.title == title, KnowledgeDoc.scope == "global"))
        if doc is None:
            db.add(KnowledgeDoc(scope="global", title=title, body=body, tags=[DOC_TAG]))
            result["added"].append(path.name)
        elif doc.body != body:
            doc.body, doc.version, doc.updated_at = body, doc.version + 1, utcnow()
            result["updated"].append(path.name)
        else:
            result["unchanged"].append(path.name)
    record(db, actor, "knowledge.docs_loaded", "knowledge", result)
    db.commit()
    return result


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def _sections(doc: KnowledgeDoc) -> list[tuple[str, str]]:
    """Split a Markdown doc at '## ' headings -> [(heading, text)]."""
    parts = re.split(r"(?m)^(?=## )", doc.body)
    out = []
    for p in parts:
        p = p.strip()
        if p:
            heading = p.splitlines()[0].lstrip("# ").strip()
            out.append((heading, p))
    return out


def select_context(db: Session, project_id: int | None, query: str) -> list[dict]:
    docs = list(db.scalars(select(KnowledgeDoc).where(
        or_(KnowledgeDoc.scope == "global", KnowledgeDoc.project_id == project_id)).order_by(KnowledgeDoc.id)))
    ctx = [{"knowledge": d.title, "body": d.body[:NOTE_CHARS]} for d in docs if DOC_TAG not in (d.tags or [])]
    q = _words(query)
    if not q:
        return ctx
    scored = []
    for d in docs:
        if DOC_TAG not in (d.tags or []):
            continue
        name = d.title.removeprefix("doc:")
        for heading, text in _sections(d):
            hits = q & _words(text)
            if not hits:
                continue
            score = len(hits) + 2 * len(q & _words(heading + " " + name))
            scored.append((score, name, heading, text))
    scored.sort(key=lambda s: -s[0])
    budget = DOCS_CHARS
    for score, name, heading, text in scored:
        if budget <= 200:
            break
        chunk = text[:min(SECTION_CHARS, budget)]
        ctx.append({"knowledge": f"{name} — {heading}", "body": chunk})
        budget -= len(chunk)
    return ctx

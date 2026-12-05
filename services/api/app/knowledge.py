"""Knowledge base: project documents as shared memory, and choosing what each agent sees.

- load_docs(): copies the project's Markdown docs into knowledge_docs (one row per file, version
  bumped when a file changes). A file that looks like it contains a credential is refused.
- select_context(): what each agent sees. Founder rules always; layer 2 (working memory: the latest
  finished requests of the project); layer 3 (long-term: vault notes + docs found by meaning via
  brain.search, keyword matching as fallback). Every item carries its VERIFIED / ASSUMPTION label.
  Fixed size limits keep prompts and cost small however much the company remembers.
"""
import re
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from . import brain
from .audit import looks_secret, record
from .config import PROJECT_ROOT
from .models import KnowledgeDoc, Message, Task, utcnow

DOC_TAG = "project-doc"
NOTE_CHARS = 2000  # per always-included note
SECTION_CHARS = 4000  # per selected doc section
DOCS_CHARS = 9000  # all selected doc sections together
WORKING_ITEMS = 3  # layer 2: latest finished requests of the same project
WORKING_CHARS = 1500  # per earlier request
_WORD = re.compile(r"[a-z0-9][a-z0-9_\-]{3,}")
_STOP = {"this", "that", "with", "from", "have", "will", "your", "into", "about", "what", "when", "which",
         "each", "only", "them", "they", "then", "than", "there", "their", "would", "should", "could",
         "make", "more", "most", "also", "does", "done", "step", "task", "plan", "keep", "write", "under",
         "founder", "request", "agent", "agents", "part", "short", "based", "page", "guide"}


def default_doc_paths() -> list[Path]:
    return sorted((PROJECT_ROOT / "docs").glob("*.md")) + [PROJECT_ROOT / "README.md"]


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
        digest = brain.content_hash(body)
        if doc is not None and doc.content_hash == digest:  # unchanged: no comparison, no embedding
            result["unchanged"].append(path.name)
            continue
        if doc is None:
            doc = KnowledgeDoc(scope="global", title=title, body=body, tags=[DOC_TAG], kind="doc",
                               status="verified", verified_by="founder", content_hash=digest)
            db.add(doc)
            db.flush()
            brain.index_doc(db, doc)
            result["added"].append(path.name)
        elif doc.body != body:
            doc.body, doc.version, doc.updated_at = body, doc.version + 1, utcnow()
            doc.content_hash = digest
            brain.index_doc(db, doc)
            result["updated"].append(path.name)
        else:  # same text, hash not stored yet (rows from before migration 0005)
            doc.content_hash = digest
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


def _label(doc: KnowledgeDoc) -> str:
    return "VERIFIED" if doc.status == "verified" else "ASSUMPTION (not verified)"


def working_memory(db: Session, project_id: int | None, exclude_root: int | None) -> list[dict]:
    """Layer 2: the latest finished requests of the same project (what was done recently)."""
    if project_id is None:
        return []
    roots = db.scalars(select(Task).where(
        Task.project_id == project_id, Task.kind == "root", Task.status.in_(("review", "done")),
        Task.id != (exclude_root or 0)).order_by(Task.id.desc()).limit(WORKING_ITEMS))
    out = []
    for r in roots:
        report = db.scalar(select(Message.body).where(Message.task_id == r.id, Message.type == "report")
                           .order_by(Message.id.desc()).limit(1)) or r.result_summary
        state = "accepted by the founder" if r.status == "done" else "waiting for founder acceptance"
        out.append({"memory": "working", "knowledge": f"Earlier request #{r.id} ({state}): {r.title[:120]}",
                    "body": report[:WORKING_CHARS]})
    return out


def select_context(db: Session, project_id: int | None, query: str, exclude_root: int | None = None) -> list[dict]:
    """Founder rules always; then working memory (layer 2); then long-term memory (layer 3):
    semantic search over vault notes + docs, or keyword matching if the local model is unavailable."""
    docs = list(db.scalars(select(KnowledgeDoc).where(
        or_(KnowledgeDoc.scope == "global", KnowledgeDoc.project_id == project_id)).order_by(KnowledgeDoc.id)))
    ctx = [{"memory": "rules", "knowledge": d.title, "status": _label(d), "body": d.body[:NOTE_CHARS]}
           for d in docs if d.kind == "rule"]
    ctx += working_memory(db, project_id, exclude_root)
    found = brain.search(db, query, project_id) if query.strip() else []
    if found is not None:  # semantic search available
        budget = DOCS_CHARS
        for hit in found:
            doc, chunk = hit["doc"], hit["chunk"]
            if doc.kind == "rule" or budget <= 200:
                continue
            text = chunk.text[:min(SECTION_CHARS, budget)]
            name = doc.title.removeprefix("doc:") + (f" — {chunk.heading}" if chunk.heading else "")
            ctx.append({"memory": "long-term", "knowledge": name, "status": _label(doc),
                        "relevance": hit["score"], "body": text})
            budget -= len(text)
        return ctx
    q = _words(query)
    if not q:
        return ctx
    scored = []
    for d in docs:
        if d.kind == "rule":
            continue
        name = d.title.removeprefix("doc:")
        for heading, text in _sections(d):
            hits = q & _words(text)
            if not hits:
                continue
            score = len(hits) + 2 * len(q & _words(heading + " " + name))
            scored.append((score, name, heading, text, d))
    scored.sort(key=lambda s: -s[0])  # (score, name, heading, text, doc)
    budget = DOCS_CHARS
    for score, name, heading, text, doc in scored:
        if budget <= 200:
            break
        chunk = text[:min(SECTION_CHARS, budget)]
        ctx.append({"memory": "long-term", "knowledge": f"{name} — {heading}", "status": _label(doc), "body": chunk})
        budget -= len(chunk)
    return ctx

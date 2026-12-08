"""Knowledge base: project documents as shared memory, and choosing what each agent sees.

- load_docs(): copies the project's Markdown docs into knowledge_docs (one row per file, version
  bumped when a file changes). A file that looks like it contains a credential is refused.
- select_context(): what each agent sees. Founder rules always; layer 2 (working memory: the latest
  finished requests of the project); the department layer (phase 5.6: the agent's own department's
  decisions and lessons most relevant to the step, `dept:<name>` tag); layer 3 (long-term: vault notes +
  docs found by meaning via brain.hybrid_search: exact identifiers + meaning, keywords as fallback). Every
  item carries its VERIFIED / ASSUMPTION label. Fixed size limits keep prompts and cost small however much
  the company remembers: the department layer and long-term memory share DOCS_CHARS.
"""
from pathlib import Path

from sqlalchemy import String, and_, cast, or_, select
from sqlalchemy.orm import Session

from . import brain
from .audit import looks_secret, record
from .config import PROJECT_ROOT
from .models import KnowledgeDoc, Message, Task, utcnow

DOC_TAG = "project-doc"
NOTE_CHARS = 4000  # per always-included note (same limit QA gets for a cited rule)
SECTION_CHARS = 4000  # per section: the whole section, as QA sees it when the section is cited
DOCS_CHARS = 14000  # all selected doc sections together
WORKING_ITEMS = 3  # layer 2: latest finished requests of the same project
WORKING_CHARS = brain.REQUEST_CHARS  # per earlier request (same text QA gets when it is cited)
LONG_TERM_ITEMS = 8  # sections from hybrid search (then cut to DOCS_CHARS)
DEPARTMENT_ITEMS = 3  # department layer: decisions / lessons of the agent's own department
DEPARTMENT_CHARS = 6000  # at most this much of DOCS_CHARS goes to the department layer
DEPARTMENT_KINDS = ("decision", "lesson")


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
                    "status": "VERIFIED" if r.status == "done" else "ASSUMPTION (not verified)",
                    "anchor": f"request #{r.id}", "body": report[:WORKING_CHARS]})
    return out


def _in_department(tag: str):
    """SQL: the decisions and lessons tagged for one department (the tag is quoted inside the JSON list)."""
    return and_(KnowledgeDoc.kind.in_(DEPARTMENT_KINDS), cast(KnowledgeDoc.tags, String).like(f'%"{tag}"%'))


def _section(db: Session, hit: dict, memory: str, limit: int, prefix: str = "") -> dict:
    """One searched section as a context item: the whole section behind its anchor (what QA gets when the
    anchor is cited), cut to `limit` characters."""
    doc, chunk = hit["doc"], hit["chunk"]
    full, claims = brain.section_text(db, doc, chunk)
    text = full[:min(SECTION_CHARS, limit)]
    name = prefix + doc.title.removeprefix("doc:") + (f" — {chunk.heading}" if chunk.heading else "")
    item = {"memory": memory, "knowledge": name, "status": _label(doc), "anchor": hit["anchor"],
            "match": hit["match"], "relevance": hit["score"], "body": text}
    if len(full) > len(text):
        item["cut"] = f"shortened to {len(text)} of {len(full)} characters"
    if hit["matched"]:
        item["matched"] = hit["matched"]
    if claims:  # claim-level labels inside this section override the item's status
        item["claims"] = [{"text": c["text"], "status": c["label"].upper()} for c in claims]
    return item


def department_memory(db: Session, project_id: int | None, department: str | None, query: str = "",
                      limit: int = DEPARTMENT_ITEMS, budget: int = DEPARTMENT_CHARS) -> list[dict]:
    """Department layer (phase 5.6): the agent's own department's decisions and lessons, so a team keeps
    its own experience. With a query, the sections most relevant to it (exact identifiers first, then
    meaning, keywords if the local model is unavailable); without one, the latest notes. At most `limit`
    items and `budget` characters (select_context counts them against DOCS_CHARS). Proposals are never
    included (unapproved memory)."""
    tag = brain.dept_tag(department)
    if not tag:
        return []
    out: list[dict] = []
    if query.strip():
        seen: set[str] = set()
        for hit in brain.hybrid_search(db, query, project_id, k=limit, only=_in_department(tag)):
            if budget <= 200:
                break
            # the SQL filter reads the JSON as text, the list decides; one item per anchor (a long section
            # is several chunks under one heading, and the item already holds the whole section)
            if tag in (hit["doc"].tags or []) and hit["anchor"] not in seen:
                seen.add(hit["anchor"])
                out.append(_section(db, hit, "department", budget, f"{department}: "))
                budget -= len(out[-1]["body"])
        return out
    docs = db.scalars(select(KnowledgeDoc).where(
        or_(KnowledgeDoc.scope == "global", KnowledgeDoc.project_id == project_id), _in_department(tag))
        .order_by(KnowledgeDoc.updated_at.desc(), KnowledgeDoc.id.desc()).limit(limit * 10))
    for d in docs:  # department first, then the limit
        if budget <= 200 or len(out) >= limit:
            break
        if tag in (d.tags or []):
            text = d.body[:min(SECTION_CHARS, budget)]
            item = {"memory": "department", "knowledge": f"{department}: {d.title}", "status": _label(d),
                    "anchor": brain.anchor(d, None), "body": text}
            if len(d.body) > len(text):
                item["cut"] = f"shortened to {len(text)} of {len(d.body)} characters"
            out.append(item)
            budget -= len(text)
    return out


def by_department(db: Session) -> dict[str, int]:
    """How many decisions, lessons and proposals each department has (Knowledge page filter)."""
    counts: dict[str, int] = {}
    for tags in db.scalars(select(KnowledgeDoc.tags)):
        for t in tags or []:
            if isinstance(t, str) and t.startswith(brain.DEPT_PREFIX):
                counts[t[len(brain.DEPT_PREFIX):]] = counts.get(t[len(brain.DEPT_PREFIX):], 0) + 1
    return dict(sorted(counts.items()))


def select_context(db: Session, project_id: int | None, query: str, exclude_root: int | None = None,
                   department: str | None = None) -> list[dict]:
    """Founder rules always; then working memory (layer 2); then the department layer (phase 5.6); then
    long-term memory (layer 3) from brain.hybrid_search: exact identifier hits (`#23`, `protect-main`, ...)
    first, then sections found by meaning, or by keywords if the local model is unavailable. The
    department layer and long-term memory share DOCS_CHARS, and a section is shown once."""
    docs = list(db.scalars(select(KnowledgeDoc).where(
        or_(KnowledgeDoc.scope == "global", KnowledgeDoc.project_id == project_id), KnowledgeDoc.kind == "rule")
        .order_by(KnowledgeDoc.id)))
    ctx = [{"memory": "rules", "knowledge": d.title, "status": _label(d), "anchor": brain.anchor(d, None),
            "body": d.body[:NOTE_CHARS]} for d in docs]
    ctx += working_memory(db, project_id, exclude_root)
    dept = department_memory(db, project_id, department, query)
    ctx += dept
    if not query.strip():
        return ctx
    budget = DOCS_CHARS - sum(len(i["body"]) for i in dept)
    seen = {i["anchor"] for i in dept}
    for hit in brain.hybrid_search(db, query, project_id, k=LONG_TERM_ITEMS):
        if hit["doc"].kind == "rule" or budget <= 200 or hit["anchor"] in seen:
            continue
        seen.add(hit["anchor"])  # one item per anchor: the agent sees exactly what QA sees for a citation
        item = _section(db, hit, "long-term", budget)
        ctx.append(item)
        budget -= len(item["body"])
    return ctx

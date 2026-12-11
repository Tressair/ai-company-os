"""Second brain: the Company-Brain Obsidian vault + semantic index (milestone 3).

Layers of memory (docs/MEMORY_ARCHITECTURE.md):
  1. short-term  - the current request: results of earlier steps (orchestrator._context)
  2. working     - recent results of the same project (knowledge.select_context)
  -  department  - (phase 5.6) the agent's own department's decisions and lessons (`dept:<name>` tag),
                   searched first within the same size limit (knowledge.department_memory)
  3. long-term   - vault notes + project docs, found by meaning (search() below)

Rules:
- the system writes notes only inside settings.brain_dir (path check; Tressair is refused);
- every note is labelled `verified` or `assumption`; only the founder, a passed test or a QA check
  can make something verified - anything else is stored as an assumption;
- a note that looks like it contains a credential is refused;
- the vault is the human-readable source; the database copy (knowledge_docs + knowledge_chunks)
  is rebuilt from it by sync_vault(), so the founder's edits in Obsidian flow back to the agents.
"""
import hashlib
import json
import re
from pathlib import Path

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session

from . import embeddings
from .audit import looks_secret, record
from .config import settings
from .models import AuditLog, KnowledgeChunk, KnowledgeDoc, Message, Project, Setting, Task, as_utc, utcnow

FOLDERS = {"decision": "Decisions", "lesson": "Lessons-Learned", "project": "Projects", "agent": "Agents",
           "daily": "Daily", "note": "Notes", "proposal": "Proposals"}
PROPOSAL_KINDS = {"note", "lesson", "project", "decision"}  # what an agent may propose
REJECTED = "Proposals/Rejected"  # rejected proposals stay readable in Obsidian but are never indexed
MAX_PROPOSAL_CHARS = 8000
VERIFIERS = {"founder", "qa", "test"}
STATUSES = {"verified", "assumption"}
CHUNK_CHARS = 1500
MIN_SCORE = 0.5  # cosine similarity below this is treated as "not related"
BRAIN_TAG = "brain"
NARROW_ROWS = 2000  # sections of a narrowed search (`only`, e.g. one department) compared by meaning here


class BrainError(ValueError):
    pass


# ---------- vault files ----------
def vault() -> Path:
    return Path(settings.brain_dir).resolve()


def safe_path(rel: str | Path) -> Path:
    """Resolve a vault-relative path; refuse anything outside the vault or not a Markdown note."""
    root = vault()
    p = (root / rel).resolve()
    if not p.is_relative_to(root):
        raise BrainError(f"refusing to write outside the Company-Brain vault: {rel}")
    if p.suffix.lower() != ".md":
        raise BrainError("vault notes must be .md files")
    return p


def slug(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9 _-]+", "", text).strip()
    return re.sub(r"\s+", " ", s)[:80] or "note"


def render(meta: dict, body: str) -> str:
    lines = ["---"] + [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in meta.items() if v is not None]
    return "\n".join(lines) + "\n---\n\n" + body.strip() + "\n"


def parse(text: str) -> tuple[dict, str]:
    m = re.match(r"(?s)^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", text)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        v = v.strip()
        try:
            meta[k.strip()] = json.loads(v)
        except ValueError:
            meta[k.strip()] = v
    return meta, m.group(2).strip()


def _clean_status(status: str | None, verified_by: str | None) -> tuple[str, str | None]:
    if status == "verified" and verified_by in VERIFIERS:
        return "verified", verified_by
    return "assumption", None


# ---------- claim-level labels ----------
# Inside one note, single statements can be labelled differently from the note itself:
#   "Request #23 passed 12 tests. [verified: QA request #23, 2026-12-05]"
#   "A small VPS is enough. [assumption]"
# A verified claim needs a source and a date (YYYY-MM-DD); without both it counts as an assumption.
# Only the founder (vault edits) and the system's own notes can verify claims: in agent proposals a
# [verified: ...] marker counts as an assumption until the founder approves the note.
CLAIM = re.compile(r"\[(verified|assumption)(?::\s*([^\]\n]{0,300}))?\]", re.IGNORECASE)
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*$")
CLAIM_TEXT = 300
MAX_CLAIMS = 30


def parse_claims(text: str, allow_verified: bool = True) -> list[dict]:
    """Claim markers in a section: one claim per line that carries a marker (the line without markers)."""
    out = []
    for line in text.splitlines():
        line = re.sub(r"`[^`]*`", "", line)  # markers inside inline code are examples, not claims
        marks = list(CLAIM.finditer(line))
        if not marks:
            continue
        claim = re.sub(r"\s{2,}", " ", CLAIM.sub("", line)).strip(" -*\t")[:CLAIM_TEXT]
        if not claim:
            continue
        m = marks[-1]
        kind, ref = m.group(1).lower(), (m.group(2) or "").strip()
        item = {"text": claim, "label": "assumption"}
        if kind == "verified":
            date = _DATE.search(ref)
            source = ref[:date.start()].rstrip(" ,;") if date else ref
            if not allow_verified:
                item["note"] = "marked verified in a proposal: not verified until the founder approves it"
            elif not (date and source):
                item["note"] = "marked verified without a source and a date (YYYY-MM-DD): treated as assumption"
            else:
                item.update(label="verified", source=source[:200], date=date.group(1))
        out.append(item)
        if len(out) >= MAX_CLAIMS:
            break
    return out


# ---------- index ----------
def _chunks(body: str) -> list[tuple[str, str]]:
    out = []
    for part in re.split(r"(?m)^(?=#{1,3} )", body):
        part = part.strip()
        if not part:
            continue
        heading = part.splitlines()[0].lstrip("# ").strip()[:300] if part.startswith("#") else ""
        for i in range(0, len(part), CHUNK_CHARS):
            out.append((heading, part[i:i + CHUNK_CHARS]))
    return out or [("", body[:CHUNK_CHARS])]


def index_doc(db: Session, doc: KnowledgeDoc) -> int:
    """(Re)build the searchable chunks of one doc. Embeddings only if the local model is available."""
    if doc.id is None:
        db.flush()
    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id))
    parts = _chunks(doc.body or "")
    emb = embeddings.get_embedder()
    vectors = emb.embed([f"{doc.title}\n{h}\n{t}" for h, t in parts]) if emb else [None] * len(parts)
    allow = doc.kind != "proposal"
    for i, ((heading, text), vec) in enumerate(zip(parts, vectors)):
        db.add(KnowledgeChunk(doc_id=doc.id, idx=i, heading=heading, text=text, embedding=vec,
                              claims=parse_claims(text, allow) or None))
    return len(parts)


def reindex_all(db: Session) -> int:
    n = 0
    for doc in db.scalars(select(KnowledgeDoc)):
        n += index_doc(db, doc)
    note_index(db)
    db.commit()
    return n


def search(db: Session, query: str, project_id: int | None = None, k: int = 6,
           min_score: float | None = None, include_proposals: bool = False, only=None) -> list[dict] | None:
    """Chunks most similar in meaning to `query`. None if the embedding model is unavailable.
    `only`: an extra SQL condition for a small set of docs (e.g. one department's notes, phase 5.6)."""
    emb = embeddings.get_embedder()
    if emb is None or not query.strip():
        return None
    min_score = MIN_SCORE if min_score is None else min_score
    qv = emb.embed([query])[0]
    scope = _scope(project_id, include_proposals, only)
    base = select(KnowledgeChunk, KnowledgeDoc).join(KnowledgeDoc, KnowledgeDoc.id == KnowledgeChunk.doc_id) \
        .where(scope, KnowledgeChunk.embedding.is_not(None))
    if db.bind.dialect.name == "postgresql" and only is None:
        dist = KnowledgeChunk.embedding.cosine_distance(qv)
        rows = [(c, d, 1.0 - float(s)) for c, d, s in db.execute(
            base.add_columns(dist).order_by(dist).limit(k * 4))]
    else:  # SQLite (small data sets in tests / dev) or a narrowed search: compute in Python. The vector
        # index would only filter its own nearest hits, so a small set could come back empty.
        if only is not None:
            base = base.order_by(KnowledgeChunk.id.desc()).limit(NARROW_ROWS)  # the newest sections
        rows = [(c, d, embeddings.cosine(qv, [float(x) for x in c.embedding])) for c, d in db.execute(base)]
        rows.sort(key=lambda r: -r[2])
    out, per_doc = [], {}
    for chunk, doc, score in rows:
        if score < min_score or per_doc.get(doc.id, 0) >= 2:
            continue
        per_doc[doc.id] = per_doc.get(doc.id, 0) + 1
        out.append({"doc": doc, "chunk": chunk, "score": round(score, 3)})
        if len(out) >= k:
            break
    return out


# ---------- citations ----------
CITE = re.compile(r"\[source:\s*([^\]\n]{1,400}?)\s*\]", re.IGNORECASE)
MAX_CITATIONS = 10
CITED_CHARS = 4000  # per cited section (a section can span several search pieces with the same heading)
CITED_TOTAL = 16000  # all cited excerpts together, so QA's prompt stays bounded
REQUEST_CHARS = 1500  # an earlier request's report, as working memory shows it (and QA gets when cited)
_REQUEST = re.compile(r"^request\s*#(\d+)$", re.IGNORECASE)


def request_excerpt(db: Session, root_id: int) -> tuple[str, str] | None:
    """An earlier request cited as `request #<id>` (working memory): its latest report and a label.
    Accepted by the founder = VERIFIED; anything else = ASSUMPTION."""
    root = db.get(Task, root_id)
    if root is None or root.kind != "root":
        return None
    report = db.scalar(select(Message.body).where(Message.task_id == root.id, Message.type == "report")
                       .order_by(Message.id.desc()).limit(1)) or root.result_summary
    return report[:REQUEST_CHARS], ("VERIFIED" if root.status == "done" else "ASSUMPTION")
_ANCHOR = re.compile(r"^(.+?\.md|knowledge:\d+)(?:#(.*))?$", re.IGNORECASE)


def source_of(doc: KnowledgeDoc) -> str:
    """Where a doc lives: vault-relative path for notes, repository path for project docs,
    knowledge:<id> for founder rules / standing notes."""
    if doc.source_path:
        return doc.source_path
    if doc.title.startswith("doc:"):
        name = doc.title.removeprefix("doc:")
        return name if name == "README.md" else f"docs/{name}"
    return f"knowledge:{doc.id}"


def anchor(doc: KnowledgeDoc, chunk: KnowledgeChunk | None) -> str:
    """Citation anchor: source + heading, e.g. `Decisions/2026-12-05 Use pgvector.md#Why`."""
    src = source_of(doc)
    return f"{src}#{chunk.heading}" if chunk is not None and chunk.heading else src


def label(doc: KnowledgeDoc) -> str:
    return "VERIFIED" if doc.status == "verified" else "ASSUMPTION"


def find_anchor(db: Session, ref: str) -> tuple[KnowledgeDoc, KnowledgeChunk | None] | None:
    m = _ANCHOR.match(ref.strip())
    if not m:
        return None
    src, heading = m.group(1), (m.group(2) or "").strip()
    if src.lower().startswith("knowledge:"):
        doc = db.get(KnowledgeDoc, int(src.split(":", 1)[1]))
    elif src == "README.md" or src.startswith("docs/"):
        doc = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.title == "doc:" + src.removeprefix("docs/"),
                                                   KnowledgeDoc.source_path.is_(None)))
    else:
        doc = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.source_path == src))
    if doc is None:
        return None
    q = select(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id).order_by(KnowledgeChunk.idx)
    if heading:
        chunk = db.scalar(q.where(KnowledgeChunk.heading == heading).limit(1))
        if chunk is None:
            return None  # the doc exists but has no such section: the citation is wrong
        return doc, chunk
    return doc, db.scalar(q.limit(1))


def section_text(db: Session, doc: KnowledgeDoc, chunk: KnowledgeChunk | None) -> tuple[str, list]:
    """The whole cited section: every search piece of the doc with the same heading, in order (long
    sections are split into several pieces that share one anchor). No heading: the whole doc."""
    if chunk is None or not chunk.heading:
        return doc.body, (chunk.claims or []) if chunk is not None else []
    pieces = list(db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id,
                                                          KnowledgeChunk.heading == chunk.heading)
                             .order_by(KnowledgeChunk.idx)))
    claims = [c for p in pieces for c in (p.claims or [])]
    return "".join(p.text for p in pieces), claims


def resolve_citations(db: Session, *texts: str) -> list[dict]:
    """Every distinct [source: <anchor>] in the texts, with the whole cited section and its label, so QA
    can check that the source exists and supports the claim. At most MAX_CITATIONS, each excerpt at most
    CITED_CHARS and all together at most CITED_TOTAL characters (marked when cut)."""
    out, seen, budget = [], set(), CITED_TOTAL
    for text in texts:
        for m in CITE.finditer(text or ""):
            ref = m.group(1).strip()
            if ref in seen:
                continue
            seen.add(ref)
            req = _REQUEST.match(ref)
            if req:  # an earlier request from working memory
                found = request_excerpt(db, int(req.group(1)))
                out.append({"anchor": ref, "found": False} if found is None else
                           {"anchor": ref, "found": True, "label": found[1], "text": found[0][:max(0, budget)]})
                budget -= len(out[-1].get("text", ""))
                if len(out) >= MAX_CITATIONS:
                    return out
                continue
            hit = find_anchor(db, ref)
            if hit is None:
                out.append({"anchor": ref, "found": False})
            else:
                doc, chunk = hit
                full, claims = section_text(db, doc, chunk)
                limit = max(0, min(CITED_CHARS, budget))
                item = {"anchor": ref, "found": True, "label": label(doc), "text": full[:limit]}
                if len(full) > limit:
                    item["cut"] = f"excerpt shortened to {limit} of {len(full)} characters"
                budget -= len(item["text"])
                if claims:
                    item["claims"] = claims
                out.append(item)
            if len(out) >= MAX_CITATIONS:
                return out
    return out


# ---------- hybrid search (exact identifiers + meaning) ----------
HYBRID_MAX_K = 20
MAX_IDENTIFIERS = 5
EXACT_ROWS = 50  # per identifier
KEYWORD_ROWS = 2000  # keyword fallback scans at most this many sections
_IDENT = re.compile(r"`([^`\s]{2,80})`|(#\d+)\b|(?<![\w/.-])([A-Za-z0-9_.]+(?:[-/][A-Za-z0-9_.]+)+|[A-Za-z0-9_-]+\.[A-Za-z]{1,5})(?![\w/-])")
_WORD = re.compile(r"[a-z0-9][a-z0-9_\-]{3,}")
_STOP = {"this", "that", "with", "from", "have", "will", "your", "into", "about", "what", "when", "which",
         "each", "only", "them", "they", "then", "than", "there", "their", "would", "should", "could",
         "make", "more", "most", "also", "does", "done", "step", "task", "plan", "keep", "write", "under",
         "founder", "request", "agent", "agents", "part", "short", "based", "page", "guide"}


def words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def identifiers(query: str) -> list[str]:
    """Exact tokens worth looking up literally: `#23`, `protect-main`, `agent/req-23-implement`,
    `gitflow.py`, anything in backticks. At most MAX_IDENTIFIERS, in order of appearance."""
    out = []
    for m in _IDENT.finditer(query):
        tok = next(g for g in m.groups() if g).strip(".,;:!?)(")
        if len(tok) >= 2 and tok.lower() not in (t.lower() for t in out) and not re.fullmatch(r"[\d.]+", tok):
            out.append(tok)
    return out[:MAX_IDENTIFIERS]


def _ident_re(tok: str) -> re.Pattern:
    """Whole-token match: `#23` must not match `#230`, `protect-main` must not match `protect-main2`."""
    return re.compile(r"(?<![\w/-])" + re.escape(tok) + r"(?![\w/-])", re.IGNORECASE)


def _scope(project_id: int | None, include_proposals: bool = False, only=None):
    """Global docs + this project's docs (and `only`, if given). Pending agent proposals are left out
    (agents must not build on unapproved memory) unless the founder asks to see them."""
    where = or_(KnowledgeDoc.scope == "global", KnowledgeDoc.project_id == project_id)
    if only is not None:
        where = and_(where, only)
    return where if include_proposals else and_(where, KnowledgeDoc.kind != "proposal")


def _exact(db: Session, idents: list[str], project_id: int | None, include_proposals: bool = False,
           only=None) -> list[tuple]:
    """Sections (or doc titles / paths) that contain an identifier literally. -> [(chunk, doc, [idents])]"""
    found: dict[int, tuple] = {}
    for tok in idents:
        low, rx = tok.lower(), _ident_re(tok)
        q = select(KnowledgeChunk, KnowledgeDoc).join(KnowledgeDoc, KnowledgeDoc.id == KnowledgeChunk.doc_id).where(
            _scope(project_id, include_proposals, only), or_(func.lower(KnowledgeChunk.text).contains(low, autoescape=True),
                                    func.lower(KnowledgeDoc.title).contains(low, autoescape=True),
                                    func.lower(KnowledgeDoc.source_path).contains(low, autoescape=True))
        ).order_by(KnowledgeChunk.doc_id, KnowledgeChunk.idx).limit(EXACT_ROWS)
        for chunk, doc in db.execute(q):
            if not (rx.search(chunk.text) or rx.search(doc.title) or rx.search(doc.source_path or "")):
                continue
            entry = found.setdefault(chunk.id, (chunk, doc, []))
            entry[2].append(tok)
    # most identifiers first; then vault notes (specific company memory) before long project docs
    return sorted(found.values(), key=lambda e: (-len(e[2]), e[1].source_path is None, e[1].id, e[0].idx))


def _keyword(db: Session, query: str, project_id: int | None, include_proposals: bool = False,
             only=None) -> list[tuple]:
    """Fallback when the local model is unavailable: word overlap. -> [(chunk, doc, score 0..1)]"""
    q = words(query)
    if not q:
        return []
    rows = db.execute(select(KnowledgeChunk, KnowledgeDoc).join(KnowledgeDoc, KnowledgeDoc.id == KnowledgeChunk.doc_id)
                      .where(_scope(project_id, include_proposals, only)).order_by(KnowledgeChunk.id)
                      .limit(KEYWORD_ROWS))
    scored = []
    for chunk, doc in rows:
        hits = q & words(chunk.text)
        if not hits:
            continue
        score = len(hits) + 2 * len(q & words(f"{chunk.heading} {doc.title.removeprefix('doc:')}"))
        scored.append((chunk, doc, round(min(1.0, score / (3 * len(q))), 3)))
    scored.sort(key=lambda r: -r[2])
    return scored


def hybrid_search(db: Session, query: str, project_id: int | None = None, k: int = 6,
                  min_score: float | None = None, include_proposals: bool = False, only=None) -> list[dict]:
    """One bounded search for people and agents: exact identifier hits first, then sections found by
    meaning (or by keywords if the local model is unavailable). At most k results (<= HYBRID_MAX_K),
    at most 2 sections per doc. Each hit: doc, chunk, score, match ("exact" | "semantic" | "keyword"),
    matched (identifiers found literally), anchor (citation: source#heading) and label (VERIFIED |
    ASSUMPTION). `only`: an extra SQL condition that narrows the docs searched (the department layer)."""
    k = max(1, min(k, HYBRID_MAX_K))
    query = query.strip()[:500]
    if not query:
        return []
    out, seen, per_doc = [], set(), {}

    def take(chunk, doc, score, match, matched=()):
        if chunk.id in seen or per_doc.get(doc.id, 0) >= 2 or len(out) >= k:
            return
        seen.add(chunk.id)
        per_doc[doc.id] = per_doc.get(doc.id, 0) + 1
        out.append({"doc": doc, "chunk": chunk, "score": score, "match": match, "matched": list(matched),
                    "anchor": anchor(doc, chunk), "label": label(doc), "claims": chunk.claims or []})

    for chunk, doc, matched in _exact(db, identifiers(query), project_id, include_proposals, only):
        take(chunk, doc, 1.0, "exact", matched)
    semantic = search(db, query, project_id, k=k, min_score=min_score, include_proposals=include_proposals,
                      only=only)
    if semantic is not None:
        for hit in semantic:
            take(hit["chunk"], hit["doc"], hit["score"], "semantic")
    else:
        for chunk, doc, score in _keyword(db, query, project_id, include_proposals, only):
            take(chunk, doc, score, "keyword")
    return out


# ---------- notes ----------
def content_hash(text: str) -> str:
    """sha256 of a note's text. Line endings are normalised so a Windows checkout hashes the same."""
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def _upsert(db: Session, rel: str, meta: dict, body: str, digest: str | None = None) -> tuple[KnowledgeDoc, bool]:
    """Create or update the database copy of one vault note. Embeds only if the text or title changed."""
    doc = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.source_path == rel))
    status, verified_by = _clean_status(meta.get("status"), meta.get("verified_by"))
    project_id = None
    if meta.get("project"):
        project_id = db.scalar(select(Project.id).where(Project.key == str(meta["project"])))
    fields = dict(title=str(meta.get("title") or Path(rel).stem)[:300], body=body,
                  kind=str(meta.get("kind") or "note")[:30], status=status, verified_by=verified_by,
                  scope="project" if project_id else "global", project_id=project_id,
                  tags=[BRAIN_TAG] + [str(t) for t in (meta.get("tags") or []) if str(t) != BRAIN_TAG])
    if doc is None:
        doc = KnowledgeDoc(source_path=rel, content_hash=digest, **fields)
        db.add(doc)
        db.flush()
        index_doc(db, doc)
        return doc, True
    if digest is not None:
        doc.content_hash = digest
    changed = any(getattr(doc, k) != v for k, v in fields.items())
    if changed:
        body_changed = doc.body != body or doc.title != fields["title"]
        for k, v in fields.items():
            setattr(doc, k, v)
        doc.version, doc.updated_at = doc.version + 1, utcnow()
        if body_changed:
            index_doc(db, doc)
    return doc, changed


def _free_path(folder: str, stem: str) -> str:
    rel, n = f"{folder}/{stem}.md", 2
    while safe_path(rel).exists():
        rel, n = f"{folder}/{stem} ({n}).md", n + 1
    return rel


DEPT_PREFIX = "dept:"


def dept_tag(department: str | None) -> str | None:
    """Department layer (phase 5.6): a note belongs to a department through a `dept:<name>` tag, so no
    migration is needed and the tag survives in the note's front matter in Obsidian."""
    name = re.sub(r"[^a-z0-9]+", "-", str(department or "").strip().lower()).strip("-")
    return f"{DEPT_PREFIX}{name}" if name else None


def write_note(db: Session, kind: str, title: str, body: str, *, status: str = "assumption",
               verified_by: str | None = None, project: str | None = None, request_id: int | None = None,
               tags: list[str] | None = None, actor: str = "system", extra: dict | None = None,
               department: str | None = None) -> KnowledgeDoc:
    """Write a new note into the vault and the index. The caller commits."""
    if (dt := dept_tag(department)) and dt not in (tags or []):
        tags = list(tags or []) + [dt]
    if looks_secret(title) or looks_secret(body):
        raise BrainError("refused: the note looks like it contains a credential")
    status, verified_by = _clean_status(status, verified_by)
    folder = FOLDERS.get(kind, FOLDERS["note"])
    rel = _free_path(folder, f"{utcnow().date().isoformat()} {slug(title)}")
    path = safe_path(rel)
    meta = {"title": title[:300], "kind": kind, "status": status, "verified_by": verified_by,
            "project": project, "request": request_id, "created": utcnow().isoformat(timespec="seconds"),
            "author": actor, **(extra or {}), "tags": tags or []}
    path.parent.mkdir(parents=True, exist_ok=True)
    text = render(meta, body)
    path.write_text(text, encoding="utf-8")
    doc, _ = _upsert(db, rel, meta, body.strip(), content_hash(text))
    record(db, actor, "brain.note_written", f"knowledge:{doc.id}",
           {"path": rel, "kind": kind, "status": status, "request": request_id})
    return doc


# ---------- agent proposals (agents propose, the founder approves) ----------
def propose_note(db: Session, agent_key: str, title: str, body: str, *, kind: str = "note",
                 project: str | None = None, request_id: int | None = None,
                 department: str | None = None, actor: str | None = None) -> KnowledgeDoc:
    """An agent's proposed note: lands in Proposals/ as an assumption. Agents do not see it in their
    memory until the founder approves it (then it moves to its folder and becomes verified)."""
    title, body = str(title).strip()[:300], str(body).strip()[:MAX_PROPOSAL_CHARS]
    if not title or not body:
        raise BrainError("a proposed note needs a title and a body")
    kind = kind if kind in PROPOSAL_KINDS else "note"
    return write_note(db, "proposal", title, body, status="assumption", project=project, request_id=request_id,
                      actor=actor or f"agent:{agent_key}", extra={"proposed_kind": kind}, department=department)


def _move(doc: KnowledgeDoc, new_rel: str, meta_update: dict) -> str:
    """Move a vault note (file + front matter). Returns the new file text."""
    old = safe_path(doc.source_path)
    meta, body = parse(old.read_text(encoding="utf-8")) if old.is_file() else ({"title": doc.title}, doc.body)
    meta.update(meta_update)
    new = safe_path(new_rel)
    new.parent.mkdir(parents=True, exist_ok=True)
    text = render(meta, body)
    new.write_text(text, encoding="utf-8")
    if old.is_file() and old != new:
        old.unlink()
    return text


def approve_proposal(db: Session, doc: KnowledgeDoc, actor: str = "founder", note: str = "") -> KnowledgeDoc:
    """Founder approved: the note moves to its folder (e.g. Lessons-Learned/) and becomes verified."""
    if doc.kind != "proposal" or not doc.source_path:
        raise BrainError("not a pending proposal")
    meta, _ = parse(safe_path(doc.source_path).read_text(encoding="utf-8")) \
        if safe_path(doc.source_path).is_file() else ({}, "")
    kind = meta.get("proposed_kind") if meta.get("proposed_kind") in PROPOSAL_KINDS else "note"
    old_rel = doc.source_path
    new_rel = _free_path(FOLDERS[kind], Path(old_rel).stem)
    text = _move(doc, new_rel, {"kind": kind, "status": "verified", "verified_by": "founder",
                                "approved": utcnow().isoformat(timespec="seconds"), "approval_note": note or None})
    doc.source_path, doc.kind, doc.status, doc.verified_by = new_rel, kind, "verified", "founder"
    doc.content_hash, doc.version, doc.updated_at = content_hash(text), doc.version + 1, utcnow()
    index_doc(db, doc)  # claim markers inside count now that the founder approved the note
    record(db, actor, "brain.proposal_approved", f"knowledge:{doc.id}", {"from": old_rel, "to": new_rel})
    return doc


def reject_proposal(db: Session, doc: KnowledgeDoc, actor: str = "founder", note: str = "") -> None:
    """Founder rejected: the file moves to Proposals/Rejected/ (kept for reference, never indexed)."""
    if doc.kind != "proposal" or not doc.source_path:
        raise BrainError("not a pending proposal")
    old_rel = doc.source_path
    new_rel = _free_path(REJECTED, Path(old_rel).stem)
    _move(doc, new_rel, {"rejected": utcnow().isoformat(timespec="seconds"), "rejection_note": note or None})
    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id))
    db.delete(doc)
    record(db, actor, "brain.proposal_rejected", f"knowledge:{doc.id}", {"from": old_rel, "to": new_rel})


def set_status(db: Session, doc: KnowledgeDoc, status: str, actor: str = "founder") -> KnowledgeDoc:
    """The founder marks a note verified (or back to assumption). Updates the vault file too."""
    if status not in STATUSES:
        raise BrainError(f"status must be one of {sorted(STATUSES)}")
    old = doc.status
    doc.status, doc.verified_by = (status, "founder") if status == "verified" else ("assumption", None)
    doc.version, doc.updated_at = doc.version + 1, utcnow()
    if doc.source_path:
        path = safe_path(doc.source_path)
        if path.is_file():
            meta, body = parse(path.read_text(encoding="utf-8"))
            meta["status"], meta["verified_by"] = doc.status, doc.verified_by
            text = render(meta, body)
            path.write_text(text, encoding="utf-8")
            doc.content_hash = content_hash(text)
    record(db, actor, "knowledge.status_changed", f"knowledge:{doc.id}", {"old": old, "new": doc.status})
    return doc


def _skipped(rel: str, name: str) -> bool:
    return (rel.startswith((".", "_", "Templates/", REJECTED + "/")) or "/." in rel
            or name.lower() == "readme.md")


def _scan(root: Path) -> tuple[dict[str, str], list[str], list[dict]]:
    """Read every note first, before anything in the database changes.
    Returns (notes by vault-relative path, refused paths, unreadable files)."""
    notes, refused, errors = {}, [], []
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        if _skipped(rel, path.name):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            errors.append({"path": rel, "error": type(e).__name__})
            continue
        if looks_secret(text):
            refused.append(rel)
            continue
        notes[rel] = text
    return notes, refused, errors


def _abort(db: Session, actor: str, result: dict, reason: str) -> dict:
    """Keep the last valid index: nothing is changed, the failure is audited."""
    db.rollback()
    result.update(error=reason, index_kept=True)
    record(db, actor, "brain.sync_failed", "brain", {"reason": reason, "errors": result["errors"][:20]})
    db.commit()
    return result


def sync_vault(db: Session, actor: str = "system", allow_empty: bool = False) -> dict:
    """Bring the database in line with the vault files (founder edits in Obsidian, new / moved / deleted notes).

    Robust by design (docs/MEMORY_ARCHITECTURE.md, "Keeping vault and database in line"):
    - unchanged files (same content hash) are skipped: no parsing, no embedding, no duplicates;
    - a moved / renamed file (same hash, new path) moves its entry: the old path disappears from search;
    - deleted files are removed from the index;
    - the whole vault is read before anything changes. If the folder is missing, any note cannot be read,
      the vault suddenly looks empty, or indexing fails half-way, nothing is changed (all or nothing)
      and the last valid index is kept.
    """
    root = vault()
    result = {"added": [], "updated": [], "renamed": [], "removed": [], "unchanged": 0, "refused": [],
              "errors": []}
    if not root.is_dir():
        return _abort(db, actor, result, "vault folder not found")
    try:
        notes, result["refused"], result["errors"] = _scan(root)
    except OSError as e:
        return _abort(db, actor, result, f"vault could not be listed ({type(e).__name__})")
    if result["errors"]:
        return _abort(db, actor, result, f"{len(result['errors'])} note(s) could not be read")
    existing = {d.source_path: d for d in db.scalars(select(KnowledgeDoc).where(KnowledgeDoc.source_path.is_not(None)))}
    if not notes and existing and not allow_empty:
        return _abort(db, actor, result, "the vault looks empty but the index has notes (use allow_empty to clear)")
    try:
        missing = {d.content_hash: rel for rel, d in existing.items() if rel not in notes and d.content_hash}
        moved = set()
        for rel, text in notes.items():
            digest = content_hash(text)
            doc = existing.get(rel)
            if doc is not None and doc.content_hash == digest:
                result["unchanged"] += 1
                continue
            renamed = False
            if doc is None and digest in missing:  # same text under a new path: a rename / move
                old_rel = missing.pop(digest)
                existing[old_rel].source_path = rel
                db.flush()
                moved.add(old_rel)
                result["renamed"].append([old_rel, rel])
                renamed = True
            meta, body = parse(text)
            _, changed = _upsert(db, rel, meta, body, digest)
            if renamed:
                continue
            if doc is None:
                result["added"].append(rel)
            elif changed:
                result["updated"].append(rel)
            else:  # only whitespace or unknown front-matter changed: nothing to embed
                result["unchanged"] += 1
        for rel, doc in existing.items():
            if rel not in notes and rel not in moved:
                result["removed"].append(rel)
                db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id))
                db.delete(doc)
        note_index(db)
        summary = {k: (len(v) if isinstance(v, list) else v) for k, v in result.items()}
        # which notes were refused (paths only, never content): the vault watcher must not keep
        # treating a refused note as "changed" until someone edits it again
        summary["refused_paths"] = result["refused"][:200]
        record(db, actor, "brain.synced", "brain", summary)
        db.commit()
    except Exception as e:  # e.g. the embedding model failed half-way: undo everything
        return _abort(db, actor, result, f"indexing failed ({type(e).__name__}: {str(e)[:200]})")
    return result


# ---------- index identity ----------
INDEX_KEY = "brain_index"


def note_index(db: Session) -> None:
    """Record which embedding model built the vectors (a model change needs `reindex`)."""
    emb = embeddings.get_embedder()
    info = {"model": emb.name if emb else None, "dim": emb.dim if emb else None,
            "updated": utcnow().isoformat(timespec="seconds")}
    row = db.get(Setting, INDEX_KEY)
    if row is None:
        db.add(Setting(key=INDEX_KEY, value=info))
    else:
        row.value = info


def index_status(db: Session) -> dict:
    """What the search index holds, which model built it, and whether a rebuild is needed."""
    docs = db.scalar(select(func.count()).select_from(KnowledgeDoc)) or 0
    chunks = db.scalar(select(func.count()).select_from(KnowledgeChunk)) or 0
    embedded = db.scalar(select(func.count()).select_from(KnowledgeChunk)
                         .where(KnowledgeChunk.embedding.is_not(None))) or 0
    by_status = dict(db.execute(select(KnowledgeDoc.status, func.count()).group_by(KnowledgeDoc.status)).all())
    by_kind = dict(db.execute(select(KnowledgeDoc.kind, func.count()).group_by(KnowledgeDoc.kind)).all())
    row = db.get(Setting, INDEX_KEY)
    built = (row.value if row else None) or {}
    emb = embeddings.get_embedder()
    current = emb.name if emb else None
    last_sync = db.scalar(select(AuditLog).where(AuditLog.action.in_(("brain.synced", "brain.sync_failed")))
                          .order_by(AuditLog.id.desc()).limit(1))
    return {"docs": docs, "chunks": chunks, "embedded_chunks": embedded, "by_status": by_status,
            "by_kind": by_kind, "index_model": built.get("model"), "index_updated": built.get("updated"),
            "current_model": current, "semantic": emb is not None,
            "reindex_needed": bool(current and built.get("model") and built["model"] != current),
            "last_sync": None if last_sync is None else {
                "at": as_utc(last_sync.ts).isoformat(timespec="seconds"), "ok": last_sync.action == "brain.synced",
                "details": last_sync.details}}

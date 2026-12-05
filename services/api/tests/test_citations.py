"""Citations (hardening item B4): anchors + labels on every result, Research cites, QA checks."""
import pytest
from sqlalchemy import select

from app import brain, embeddings, knowledge
from app.adapters import prompts
from app.models import KnowledgeChunk, KnowledgeDoc, Message, Task


@pytest.fixture()
def notes(db, monkeypatch, tmp_path):
    embeddings.set_embedder(embeddings.HashEmbedder())
    monkeypatch.setattr(brain, "MIN_SCORE", 0.15)
    v = brain.write_note(db, "decision", "Merging", "## Who merges\nOnly the founder merges draft pull requests.",
                         status="verified", verified_by="founder")
    a = brain.write_note(db, "note", "Hosting guess", "## Host\nA small VPS is probably enough for 24/7 runs.")
    guide = tmp_path / "SECURITY.md"
    guide.write_text("# Security\n\n## 7. Backup and recovery\nNightly pg_dump, 14 days kept.\n", encoding="utf-8")
    knowledge.load_docs(db, [guide])
    db.commit()
    return {"verified": v, "assumption": a}


def test_anchor_and_source_formats(db, notes):
    v = notes["verified"]
    chunk = brain.find_anchor(db, f"{v.source_path}#Who merges")[1]
    assert brain.anchor(v, chunk) == f"{v.source_path}#Who merges"
    doc = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.title == "doc:SECURITY.md"))
    assert brain.source_of(doc) == "docs/SECURITY.md"
    rule = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.kind == "rule"))
    assert brain.source_of(rule) == f"knowledge:{rule.id}"


def test_every_search_hit_has_anchor_and_label(db, notes):
    hits = brain.hybrid_search(db, "who merges draft pull requests", k=10)
    assert hits and all(h["anchor"] and h["label"] in ("VERIFIED", "ASSUMPTION") for h in hits)
    top = hits[0]
    assert top["anchor"] == f"{notes['verified'].source_path}#Who merges" and top["label"] == "VERIFIED"
    hit = brain.hybrid_search(db, "VPS hosting 24/7")[0]
    assert hit["label"] == "ASSUMPTION" and hit["anchor"].endswith("#Host")


def test_long_term_items_carry_anchor_and_label(db, notes):
    ctx = knowledge.select_context(db, None, "restore from backup pg_dump")
    item = next(c for c in ctx if c["memory"] == "long-term")
    assert item["anchor"] == "docs/SECURITY.md#7. Backup and recovery" and item["status"] == "VERIFIED"
    assert all("anchor" in c for c in ctx if c["memory"] in ("long-term", "rules"))


def test_resolve_citations(db, notes):
    v, a = notes["verified"], notes["assumption"]
    text = (f"Only the founder merges [source: {v.source_path}#Who merges]. A VPS is enough (assumption) "
            f"[source: {a.source_path}#Host]. Backups [source: docs/SECURITY.md#7. Backup and recovery]. "
            f"Made up [source: Decisions/nothing.md#X]. Wrong section [source: {v.source_path}#Nope]. "
            f"Again [source: {v.source_path}#Who merges].")
    cited = brain.resolve_citations(db, text)
    assert [c["found"] for c in cited] == [True, True, True, False, False]  # duplicate counted once
    assert cited[0]["label"] == "VERIFIED" and "founder merges" in cited[0]["text"]
    assert cited[1]["label"] == "ASSUMPTION"
    assert "pg_dump" in cited[2]["text"]
    assert brain.resolve_citations(db, "no citations here") == []
    many = " ".join(f"[source: Notes/n{i}.md]" for i in range(30))
    assert len(brain.resolve_citations(db, many)) == brain.MAX_CITATIONS


def test_prompts_ask_research_to_cite_and_qa_to_check():
    research = prompts.work_system({"key": "research", "name": "Research Agent", "role": "research"})
    developer = prompts.work_system({"key": "developer", "name": "Developer", "role": "code"})
    qa = prompts.review_system({"key": "qa", "name": "QA Agent", "role": "review"})
    assert "[source: <anchor>]" in research and "(assumption)" in research
    assert "Citations: every statement" not in developer
    assert "cited_sources" in qa and "ASSUMPTION" in qa and "found=false" in qa


def test_research_cites_and_qa_receives_cited_sources(client, db, notes, monkeypatch):
    """End to end with mock agents: Research cites anchors from long-term memory, the step QA reviews
    builds on Research, and QA gets the cited excerpts with labels."""
    from app.adapters.mock import MockAdapter
    seen = {}
    original = MockAdapter.review

    def spy(self, agent, task, work):
        seen["work"] = work
        return original(self, agent, task, work)

    monkeypatch.setattr(MockAdapter, "review", spy)
    root = client.post("/requests", json={"text": "Explain who merges draft pull requests"}).json()
    research = db.scalar(select(Task).where(Task.root_id == root["id"], Task.step_key == "research"))
    report = db.scalar(select(Message.body).where(Message.task_id == research.id, Message.type == "report"))
    assert "[source: " in report
    cited = seen["work"]["cited_sources"]
    assert cited and all(c["found"] for c in cited)
    assert {c["label"] for c in cited} <= {"VERIFIED", "ASSUMPTION"}


def test_search_endpoint_returns_citation_fields(client, notes):
    hit = client.get("/brain/search", params={"q": "who merges draft pull requests"}).json()[0]
    assert hit["anchor"].endswith("#Who merges") and hit["label"] == "VERIFIED"
    assert hit["source"] == notes["verified"].source_path


def test_citation_of_a_long_section_gives_qa_the_whole_section(db, notes):
    """Found in the first real end-to-end run (request #26): a section longer than one search piece is
    split into pieces that share one anchor. QA used to get only the first piece, cut to 1,200
    characters, so correct citations of later text looked unsupported."""
    filler = "Background sentence about the platform. " * 60  # ~2,400 characters
    doc = brain.write_note(db, "note", "Long section",
                           f"## Rules\n{filler}\nAgents may propose up to 2 notes per result.")
    db.commit()
    pieces = db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id)).all()
    assert len(pieces) >= 2 and {p.heading for p in pieces} == {"Rules"}
    cited = brain.resolve_citations(db, f"Up to 2 notes [source: {doc.source_path}#Rules].")
    assert cited[0]["found"] and "propose up to 2 notes" in cited[0]["text"]
    assert "cut" not in cited[0]


def test_cited_excerpts_are_bounded_in_total(db, notes):
    texts = []
    for i in range(6):
        d = brain.write_note(db, "note", f"Big {i}", "## Part\n" + ("Long text here. " * 280))  # ~4,500 chars
        texts.append(f"[source: {d.source_path}#Part]")
    db.commit()
    cited = brain.resolve_citations(db, " ".join(texts))
    assert all(len(c["text"]) <= brain.CITED_CHARS for c in cited)
    assert sum(len(c["text"]) for c in cited) <= brain.CITED_TOTAL
    assert "cut" in cited[0] and "shortened" in cited[0]["cut"]


def test_research_and_qa_see_the_same_text_for_an_anchor(db, notes):
    """Found in the second real run (request #33): QA got the whole cited section, Research only one
    search piece of it, so QA failed the brief for facts Research was never shown."""
    filler = "Context sentence about the platform history. " * 50  # ~2,300 characters
    doc = brain.write_note(db, "note", "Branch rules",
                           f"## Ruleset\n{filler}\nThe protect-main ruleset requires PRs and blocks force-push.",
                           status="verified", verified_by="founder")
    db.commit()
    ctx = knowledge.select_context(db, None, "protect-main ruleset force-push")
    items = [c for c in ctx if c["memory"] == "long-term" and c["anchor"] == f"{doc.source_path}#Ruleset"]
    assert len(items) == 1  # one item per anchor, not one per search piece
    assert "blocks force-push" in items[0]["body"]
    cited = brain.resolve_citations(db, f"[source: {items[0]['anchor']}]")
    assert cited[0]["text"] == items[0]["body"]  # identical text for Research and QA


def test_working_memory_request_citations_resolve(client, db, notes):
    """Found in the third real run (request #40): Research cited `request #1` from working memory and
    QA got found=false, as if the citation were invented."""
    root = client.post("/requests", json={"text": "Write a short risk checklist"}).json()
    ctx = knowledge.select_context(db, root["project_id"], "risk checklist")
    item = next(c for c in ctx if c["memory"] == "working")
    assert item["anchor"] == f"request #{root['id']}" and item["status"].startswith("ASSUMPTION")
    cited = brain.resolve_citations(db, f"As found before [source: request #{root['id']}].")
    assert cited[0]["found"] and cited[0]["label"] == "ASSUMPTION" and cited[0]["text"] == item["body"]
    client.post(f"/tasks/{root['id']}/accept", json={"note": "ok"})
    assert brain.resolve_citations(db, f"[source: request #{root['id']}]")[0]["label"] == "VERIFIED"
    assert brain.resolve_citations(db, "[source: request #99999]")[0]["found"] is False

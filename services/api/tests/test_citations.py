"""Citations (hardening item B4): anchors + labels on every result, Research cites, QA checks."""
import pytest
from sqlalchemy import select

from app import brain, embeddings, knowledge
from app.adapters import prompts
from app.models import KnowledgeDoc, Message, Task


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

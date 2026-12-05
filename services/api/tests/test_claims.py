"""Claim-level labels (hardening item B5): inline markers inside one note, carried in chunk metadata."""
import pytest
from sqlalchemy import select

from app import brain, embeddings, knowledge
from app.models import KnowledgeChunk, KnowledgeDoc

NOTE = """## Request 23
Request #23 passed 12 tests. [verified: QA request #23, 2026-12-05]
The demo repository will be reused for later runs. [assumption]
- Draft PR opened by the Developer [verified: no date given]
Plain line without a marker.
"""


@pytest.fixture(autouse=True)
def _model(monkeypatch):
    embeddings.set_embedder(embeddings.HashEmbedder())
    monkeypatch.setattr(brain, "MIN_SCORE", 0.15)


def test_parse_claims():
    claims = brain.parse_claims(NOTE)
    assert claims[0] == {"text": "Request #23 passed 12 tests.", "label": "verified",
                         "source": "QA request #23", "date": "2026-12-05"}
    assert claims[1] == {"text": "The demo repository will be reused for later runs.", "label": "assumption"}
    assert claims[2]["label"] == "assumption" and "source and a date" in claims[2]["note"]
    assert len(claims) == 3  # the plain line is not a claim: the note-level label covers it
    assert brain.parse_claims("no markers") == []
    assert brain.parse_claims("Write `[assumption]` after a line.") == []  # example in inline code


def test_proposals_cannot_verify_claims():
    claims = brain.parse_claims("It works. [verified: QA, 2026-12-05]", allow_verified=False)
    assert claims[0]["label"] == "assumption" and "founder approves" in claims[0]["note"]


def test_claims_are_stored_with_chunks_and_note_label_stays_default(db):
    doc = brain.write_note(db, "lesson", "Request 23 facts", NOTE)  # note-level: assumption
    db.commit()
    chunk = db.scalar(select(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id))
    assert doc.status == "assumption"
    assert [c["label"] for c in chunk.claims] == ["verified", "assumption", "assumption"]
    plain = brain.write_note(db, "note", "No markers", "Just text.")
    db.commit()
    assert db.scalar(select(KnowledgeChunk.claims).where(KnowledgeChunk.doc_id == plain.id)) is None


def test_claims_reach_search_context_and_citations(client, db):
    doc = brain.write_note(db, "lesson", "Request 23 facts", NOTE)
    db.commit()
    hit = brain.hybrid_search(db, "#23")[0]
    assert hit["claims"][0]["label"] == "verified"
    ctx = knowledge.select_context(db, None, "what did request #23 pass")
    item = next(c for c in ctx if c["memory"] == "long-term")
    assert item["status"].startswith("ASSUMPTION")  # note-level default
    assert item["claims"][0] == {"text": "Request #23 passed 12 tests.", "status": "VERIFIED"}
    cited = brain.resolve_citations(db, f"[source: {doc.source_path}#Request 23]")
    assert cited[0]["claims"][1]["label"] == "assumption"
    api = client.get("/brain/search", params={"q": "#23"}).json()[0]
    assert api["claims"][0]["source"] == "QA request #23"


def test_edit_in_obsidian_updates_claims_on_sync(db):
    from app.config import settings
    path = settings.brain_dir / "Notes" / "Facts.md"
    path.parent.mkdir(parents=True)
    path.write_text(brain.render({"title": "Facts"}, "Hosting is cheap. [assumption]"), encoding="utf-8")
    brain.sync_vault(db)
    path.write_text(brain.render({"title": "Facts"}, "Hosting is cheap. [verified: founder quote, 2026-12-06]"),
                    encoding="utf-8")
    assert brain.sync_vault(db)["updated"] == ["Notes/Facts.md"]
    doc_id = db.scalar(select(KnowledgeDoc.id).where(KnowledgeDoc.source_path == "Notes/Facts.md"))
    claims = db.scalar(select(KnowledgeChunk.claims).where(KnowledgeChunk.doc_id == doc_id))
    assert claims[0]["label"] == "verified" and claims[0]["date"] == "2026-12-06"

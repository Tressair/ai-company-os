"""Hybrid search (hardening item B3): exact identifiers + meaning in one bounded function."""
import pytest

from app import brain, embeddings, knowledge


@pytest.fixture()
def notes(db, monkeypatch):
    embeddings.set_embedder(embeddings.HashEmbedder())
    monkeypatch.setattr(brain, "MIN_SCORE", 0.15)
    brain.write_note(db, "decision", "GitHub rules",
                     "## Merging\nOnly the founder merges draft pull requests. Ruleset protect-main blocks "
                     "force-push.\n## Branches\nThe Developer pushes agent/req-23-implement style branches.")
    brain.write_note(db, "lesson", "Request 23", "Request #23 (slugify) passed 12 tests and QA.")
    brain.write_note(db, "lesson", "Request 230", "Request #230 was a different job about invoices.")
    brain.write_note(db, "note", "Costs", "Spending caps: $40 per month, $5 per day, $1 per request.")
    db.commit()
    return db


def test_identifiers_are_extracted():
    q = "What happened in #23 on agent/req-23-implement, and is protect-main on? See `brain.py` and gitflow.py"
    assert brain.identifiers(q) == ["#23", "agent/req-23-implement", "protect-main", "brain.py", "gitflow.py"]
    assert brain.identifiers("how do we limit spending?") == []
    assert brain.identifiers("version 1.2 costs 3.50") == []  # plain numbers are not identifiers


def test_exact_hit_comes_first_and_is_whole_token(notes):
    hits = brain.hybrid_search(notes, "#23")
    assert hits[0]["match"] == "exact" and hits[0]["doc"].title == "Request 23"
    assert hits[0]["matched"] == ["#23"]
    assert not any(h["match"] == "exact" and h["doc"].title == "Request 230" for h in hits)  # #23 != #230


def test_branch_and_ruleset_names(notes):
    hit = brain.hybrid_search(notes, "agent/req-23-implement")[0]
    assert hit["match"] == "exact" and hit["chunk"].heading == "Branches"
    hit = brain.hybrid_search(notes, "is protect-main active?")[0]
    assert hit["match"] == "exact" and hit["chunk"].heading == "Merging"


def test_question_without_identifiers_uses_meaning(notes):
    hits = brain.hybrid_search(notes, "how much spending per month is allowed")
    assert hits[0]["match"] == "semantic" and hits[0]["doc"].title == "Costs"


def test_exact_and_semantic_are_merged_without_duplicates(notes):
    hits = brain.hybrid_search(notes, "who merges draft pull requests under protect-main", k=10)
    ids = [h["chunk"].id for h in hits]
    assert len(ids) == len(set(ids))
    assert hits[0]["match"] == "exact"
    assert {h["match"] for h in hits} <= {"exact", "semantic"}


def test_bounded(notes):
    for i in range(30):
        brain.write_note(notes, "note", f"Filler {i}", f"protect-main mentioned again, filler number {i}.")
    notes.commit()
    assert len(brain.hybrid_search(notes, "protect-main", k=100)) == brain.HYBRID_MAX_K
    assert len(brain.hybrid_search(notes, "protect-main", k=3)) == 3
    per_doc = {}
    for h in brain.hybrid_search(notes, "protect-main merges", k=20):
        per_doc[h["doc"].id] = per_doc.get(h["doc"].id, 0) + 1
    assert max(per_doc.values()) <= 2


def test_keyword_fallback_without_model(notes):
    embeddings.set_embedder(None)
    hits = brain.hybrid_search(notes, "spending caps per month")
    assert hits and hits[0]["match"] == "keyword" and hits[0]["doc"].title == "Costs"
    assert brain.hybrid_search(notes, "#23")[0]["match"] == "exact"  # exact lookup needs no model


def test_like_wildcards_are_escaped(notes):
    brain.write_note(notes, "note", "Underscore", "The setting is called max_rework_rounds.")
    notes.commit()
    # "max_rework" must not match "maxXrework" through SQL LIKE's "_" wildcard
    brain.write_note(notes, "note", "Lookalike", "The value maxXrework_rounds is unrelated.")
    notes.commit()
    assert all(h["doc"].title != "Lookalike" for h in brain.hybrid_search(notes, "`max_rework_rounds`")
               if h["match"] == "exact")
    hit = brain.hybrid_search(notes, "`max_rework_rounds`")[0]
    assert hit["match"] == "exact" and hit["doc"].title == "Underscore"


def test_long_term_memory_layer_uses_hybrid_search(notes):
    ctx = knowledge.select_context(notes, None, "Check what request #23 delivered")
    long_term = [c for c in ctx if c["memory"] == "long-term"]
    assert long_term[0]["knowledge"].startswith("Request 23") and long_term[0]["match"] == "exact"
    assert long_term[0]["matched"] == ["#23"]


def test_search_endpoint_is_hybrid(client, notes):
    hits = client.get("/brain/search", params={"q": "#23"}).json()
    assert hits[0]["title"] == "Request 23" and hits[0]["match"] == "exact" and hits[0]["matched"] == ["#23"]
    embeddings.set_embedder(None)  # no model: still answers (keywords), no 503
    r = client.get("/brain/search", params={"q": "spending caps"})
    assert r.status_code == 200 and r.json()[0]["match"] == "keyword"


def test_exact_hits_prefer_vault_notes_over_project_docs(notes, tmp_path):
    doc = tmp_path / "LOG.md"
    doc.write_text("## Log\nprotect-main was mentioned in the changelog too.", encoding="utf-8")
    knowledge.load_docs(notes, [doc])
    hits = [h for h in brain.hybrid_search(notes, "protect-main", k=10) if h["match"] == "exact"]
    assert hits[0]["doc"].source_path is not None and hits[-1]["doc"].title == "doc:LOG.md"

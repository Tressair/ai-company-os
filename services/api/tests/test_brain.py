"""Second brain: vault notes, labels, semantic search, three memory layers, automatic notes."""
import pytest
from sqlalchemy import select

from app import brain, embeddings, knowledge
from app.config import settings
from app.models import KnowledgeChunk, KnowledgeDoc, Project
from app.orchestrator import Orchestrator


@pytest.fixture(autouse=True)
def _semantic(monkeypatch):
    """Deterministic stand-in for the local model (bag of hashed words): similar words = similar vectors."""
    embeddings.set_embedder(embeddings.HashEmbedder())
    monkeypatch.setattr(brain, "MIN_SCORE", 0.15)  # the stand-in scores lower than the real model


def test_vault_path_check():
    with pytest.raises(brain.BrainError):
        brain.safe_path("../outside.md")
    with pytest.raises(brain.BrainError):
        brain.safe_path("Notes/script.py")
    assert brain.safe_path("Decisions/x.md").is_relative_to(settings.brain_dir.resolve())


def test_write_note_creates_file_index_and_label(db):
    doc = brain.write_note(db, "decision", "Use pgvector", "## Why\nOne database, same backups.",
                           status="verified", verified_by="founder", project="os")
    db.commit()
    path = settings.brain_dir / doc.source_path
    meta, body = brain.parse(path.read_text(encoding="utf-8"))
    assert doc.source_path.startswith("Decisions/") and meta["status"] == "verified"
    assert doc.kind == "decision" and doc.scope == "project" and "brain" in doc.tags
    chunks = db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id)).all()
    assert chunks and all(c.embedding is not None for c in chunks)
    # Only founder / qa / test can verify: anyone else gets an assumption
    other = brain.write_note(db, "note", "Guess", "Probably fine", status="verified", verified_by="agent:research")
    assert other.status == "assumption" and other.verified_by is None


def test_note_with_credential_is_refused(db):
    with pytest.raises(brain.BrainError):
        brain.write_note(db, "note", "keys", "OPENAI_API_KEY=sk-abcdefghijklmnop")
    assert not any((settings.brain_dir).rglob("*.md"))


def test_sync_reads_founder_edits_and_deletions(db):
    vault = settings.brain_dir
    (vault / "Projects").mkdir(parents=True)
    note = vault / "Projects" / "Pricing.md"
    note.write_text(brain.render({"title": "Pricing", "kind": "project", "status": "assumption"},
                                 "Prices are in EUR."), encoding="utf-8")
    (vault / "Templates").mkdir()
    (vault / "Templates" / "T.md").write_text("template", encoding="utf-8")
    assert brain.sync_vault(db)["added"] == ["Projects/Pricing.md"]
    note.write_text(brain.render({"title": "Pricing", "kind": "project", "status": "verified",
                                  "verified_by": "founder"}, "Prices are in EUR and USD."), encoding="utf-8")
    assert brain.sync_vault(db)["updated"] == ["Projects/Pricing.md"]
    doc = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.source_path == "Projects/Pricing.md"))
    assert doc.status == "verified" and "USD" in doc.body and doc.version == 2
    (vault / "Projects" / "Other.md").write_text("Another note.", encoding="utf-8")  # vault not empty
    note.unlink()
    assert brain.sync_vault(db)["removed"] == ["Projects/Pricing.md"]
    assert db.scalar(select(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id)) is None


def test_semantic_search_ranks_related_notes_first(db):
    brain.write_note(db, "lesson", "Spending caps", "Model spending budget caps stop runaway costs.")
    brain.write_note(db, "note", "Design", "The dashboard uses dark navy glass panels.")
    db.commit()
    hits = brain.search(db, "how do we limit spending budget", min_score=0.0)
    assert hits[0]["doc"].title == "Spending caps"


def test_context_has_rules_working_and_long_term_layers(db):
    os_id = db.scalar(select(Project.id).where(Project.key == "os"))
    brain.write_note(db, "lesson", "Truncated research", "Research output was cut off; keep answers concise.",
                     project="os")
    orch = Orchestrator(db)
    done = orch.submit_request(db.get(Project, os_id), "Write a risk checklist")
    orch.run(done.id)
    done.status = "done"  # pretend the founder accepted it
    db.commit()
    ctx = knowledge.select_context(db, os_id, "research answers cut off concise")
    layers = {c["memory"] for c in ctx}
    assert {"rules", "working", "long-term"} <= layers
    lesson = next(c for c in ctx if c["knowledge"].startswith("Truncated research"))
    assert lesson["status"].startswith("ASSUMPTION")
    assert next(c for c in ctx if c["memory"] == "rules")["status"] == "VERIFIED"
    # without the model: keyword fallback still finds it
    embeddings.set_embedder(None)  # embeddings_enabled is False in tests -> no model
    ctx2 = knowledge.select_context(db, os_id, "research output concise")
    assert any(c["knowledge"].startswith("Truncated research") for c in ctx2)


def test_accept_writes_decision_and_rework_writes_lesson(client, db):
    root = client.post("/requests", json={"text": "Build and deploy the form [mock:qa-fail-once]"}).json()
    approval = client.get("/approvals").json()[0]
    client.post(f"/approvals/{approval['id']}/decision", json={"decision": "approve"})
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"
    lessons = [d for d in client.get("/knowledge").json() if d["kind"] == "lesson"]
    assert len(lessons) == 1 and lessons[0]["status"] == "assumption"
    assert (settings.brain_dir / lessons[0]["source_path"]).is_file()

    client.post(f"/tasks/{root['id']}/accept", json={"note": "Good"})
    decisions = [d for d in client.get("/knowledge").json() if d["kind"] == "decision"]
    assert len(decisions) == 1 and decisions[0]["status"] == "verified"
    assert decisions[0]["verified_by"] == "founder" and "Good" in decisions[0]["body"]


def test_founder_note_status_and_search_endpoints(client):
    r = client.post("/brain/notes", json={"kind": "project", "title": "Customers", "body": "Most customers are B2B.",
                                          "status": "assumption"})
    assert r.status_code == 201 and r.json()["status"] == "assumption"
    doc_id = r.json()["id"]
    r = client.post(f"/knowledge/{doc_id}/status", json={"status": "verified"})
    assert r.json()["status"] == "verified" and r.json()["verified_by"] == "founder"
    meta, _ = brain.parse((settings.brain_dir / r.json()["source_path"]).read_text(encoding="utf-8"))
    assert meta["status"] == "verified"
    hits = client.get("/brain/search", params={"q": "customers B2B"}).json()
    assert hits[0]["doc_id"] == doc_id
    assert client.post("/brain/notes", json={"title": "x", "body": "token ghp_abcdefghijklmnop"}).status_code == 422
    assert client.post("/brain/sync").json()["removed"] == []

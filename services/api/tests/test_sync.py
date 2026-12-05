"""Sync robustness (hardening item B2): content hash, no needless embedding, rename, delete, and an
incomplete scan never wipes the last valid index."""
import pytest
from sqlalchemy import func, select

from app import brain, embeddings, knowledge
from app.config import settings
from app.models import AuditLog, KnowledgeChunk, KnowledgeDoc


class CountingEmbedder(embeddings.HashEmbedder):
    """The test stand-in model, counting how many texts it was asked to embed."""
    def __init__(self):
        super().__init__()
        self.calls = 0
        self.fail = False

    def embed(self, texts):
        if self.fail:
            raise RuntimeError("model crashed")
        self.calls += len(texts)
        return super().embed(texts)


@pytest.fixture()
def emb():
    e = CountingEmbedder()
    embeddings.set_embedder(e)
    return e


def _note(rel: str, title: str, body: str, **meta) -> None:
    path = settings.brain_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(brain.render({"title": title, "kind": "note", **meta}, body), encoding="utf-8")


def _paths(db) -> list[str]:
    return sorted(db.scalars(select(KnowledgeDoc.source_path).where(KnowledgeDoc.source_path.is_not(None))))


def _chunk_count(db) -> int:
    return db.scalar(select(func.count()).select_from(KnowledgeChunk))


def test_content_hash_is_stored_and_ignores_line_endings(db, emb):
    _note("Notes/A.md", "A", "Alpha text.")
    brain.sync_vault(db)
    doc = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.source_path == "Notes/A.md"))
    text = (settings.brain_dir / "Notes/A.md").read_text(encoding="utf-8")
    assert doc.content_hash == brain.content_hash(text) and len(doc.content_hash) == 64
    assert brain.content_hash("a\r\nb") == brain.content_hash("a\nb")


def test_unchanged_sync_does_no_embedding_and_no_duplicates(db, emb):
    _note("Notes/A.md", "A", "Alpha text.")
    _note("Notes/B.md", "B", "## One\nBeta.\n## Two\nGamma.")
    first = brain.sync_vault(db)
    assert sorted(first["added"]) == ["Notes/A.md", "Notes/B.md"]
    calls, chunks = emb.calls, _chunk_count(db)
    assert calls > 0
    again = brain.sync_vault(db)
    assert again["added"] == again["updated"] == again["removed"] == again["renamed"] == []
    assert again["unchanged"] == 2
    assert emb.calls == calls  # nothing embedded again
    assert _chunk_count(db) == chunks  # no duplicate chunks
    assert len(_paths(db)) == 2


def test_edit_reembeds_only_the_changed_note(db, emb):
    _note("Notes/A.md", "A", "Alpha text.")
    _note("Notes/B.md", "B", "Beta text.")
    brain.sync_vault(db)
    calls = emb.calls
    _note("Notes/B.md", "B", "Beta text, edited.")
    result = brain.sync_vault(db)
    assert result["updated"] == ["Notes/B.md"] and result["unchanged"] == 1
    assert emb.calls == calls + 1  # one chunk of one note
    doc = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.source_path == "Notes/B.md"))
    assert "edited" in doc.body and doc.version == 2


def test_rename_moves_the_entry_without_embedding(db, emb):
    _note("Notes/Old name.md", "Pricing", "Prices are in EUR.")
    brain.sync_vault(db)
    doc_id = db.scalar(select(KnowledgeDoc.id).where(KnowledgeDoc.source_path == "Notes/Old name.md"))
    calls = emb.calls
    (settings.brain_dir / "Projects").mkdir()
    (settings.brain_dir / "Notes/Old name.md").rename(settings.brain_dir / "Projects/New name.md")
    result = brain.sync_vault(db)
    assert result["renamed"] == [["Notes/Old name.md", "Projects/New name.md"]]
    assert result["added"] == [] and result["removed"] == []
    assert _paths(db) == ["Projects/New name.md"]  # old path gone, no duplicate
    assert db.scalar(select(KnowledgeDoc.id).where(KnowledgeDoc.source_path == "Projects/New name.md")) == doc_id
    assert emb.calls == calls  # title comes from front matter: same text, nothing to embed
    hits = brain.search(db, "prices EUR", min_score=0.0)
    assert [h["doc"].source_path for h in hits] == ["Projects/New name.md"]


def test_rename_and_edit_at_once_is_remove_plus_add(db, emb):
    _note("Notes/X.md", "X", "First version.")
    brain.sync_vault(db)
    (settings.brain_dir / "Notes/X.md").unlink()
    _note("Notes/Y.md", "Y", "Second version.")
    result = brain.sync_vault(db)
    assert result["added"] == ["Notes/Y.md"] and result["removed"] == ["Notes/X.md"]
    assert _paths(db) == ["Notes/Y.md"]


def test_delete_removes_entries_and_chunks(db, emb):
    _note("Notes/A.md", "A", "Alpha.")
    _note("Notes/B.md", "B", "Beta.")
    brain.sync_vault(db)
    doc_id = db.scalar(select(KnowledgeDoc.id).where(KnowledgeDoc.source_path == "Notes/B.md"))
    (settings.brain_dir / "Notes/B.md").unlink()
    assert brain.sync_vault(db)["removed"] == ["Notes/B.md"]
    assert _paths(db) == ["Notes/A.md"]
    assert db.scalar(select(func.count()).select_from(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc_id)) == 0


def test_unreadable_note_keeps_the_last_valid_index(db, emb):
    _note("Notes/A.md", "A", "Alpha.")
    _note("Notes/B.md", "B", "Beta.")
    brain.sync_vault(db)
    before, chunks = _paths(db), _chunk_count(db)
    # A note in the middle becomes unreadable (here: not valid UTF-8), another one is deleted
    (settings.brain_dir / "Notes/AA broken.md").write_bytes(b"\xff\xfe\x00broken")
    (settings.brain_dir / "Notes/B.md").unlink()
    result = brain.sync_vault(db)
    assert result["index_kept"] is True and "could not be read" in result["error"]
    assert result["errors"] == [{"path": "Notes/AA broken.md", "error": "UnicodeDecodeError"}]
    assert _paths(db) == before and _chunk_count(db) == chunks  # B is NOT removed
    failed = db.scalar(select(AuditLog).where(AuditLog.action == "brain.sync_failed"))
    assert failed is not None and failed.details["errors"][0]["path"] == "Notes/AA broken.md"
    # Once the file is fixed, the next sync applies everything
    (settings.brain_dir / "Notes/AA broken.md").unlink()
    assert brain.sync_vault(db)["removed"] == ["Notes/B.md"]


def test_missing_or_empty_vault_never_wipes_the_index(db, emb, monkeypatch, tmp_path):
    _note("Notes/A.md", "A", "Alpha.")
    brain.sync_vault(db)
    monkeypatch.setattr(settings, "brain_dir", tmp_path / "not-mounted")
    result = brain.sync_vault(db)
    assert result["error"] == "vault folder not found" and _paths(db) == ["Notes/A.md"]
    (tmp_path / "not-mounted").mkdir()  # exists but empty, e.g. a folder that did not sync
    result = brain.sync_vault(db)
    assert "looks empty" in result["error"] and _paths(db) == ["Notes/A.md"]
    assert brain.sync_vault(db, allow_empty=True)["removed"] == ["Notes/A.md"]  # explicit: clear it
    assert _paths(db) == []


def test_failure_while_indexing_rolls_everything_back(db, emb):
    _note("Notes/A.md", "A", "Alpha.")
    brain.sync_vault(db)
    _note("Notes/A.md", "A", "Alpha, edited.")
    _note("Notes/B.md", "B", "Beta.")
    emb.fail = True
    result = brain.sync_vault(db)
    assert result["index_kept"] is True and "indexing failed" in result["error"]
    db.expire_all()
    assert _paths(db) == ["Notes/A.md"]
    assert db.scalar(select(KnowledgeDoc.body).where(KnowledgeDoc.source_path == "Notes/A.md")) == "Alpha."
    emb.fail = False
    result = brain.sync_vault(db)
    assert result["added"] == ["Notes/B.md"] and result["updated"] == ["Notes/A.md"]


def test_sync_endpoint_reports_409_and_status_endpoint(client, db, emb):
    _note("Notes/A.md", "A", "Alpha.")
    assert client.post("/brain/sync").json()["added"] == ["Notes/A.md"]
    (settings.brain_dir / "Notes/bad.md").write_bytes(b"\xff\xfe")
    r = client.post("/brain/sync")
    assert r.status_code == 409 and r.json()["index_kept"] is True
    (settings.brain_dir / "Notes/bad.md").unlink()
    status = client.get("/brain/status").json()
    assert status["docs"] >= 1 and status["chunks"] >= 1 and status["semantic"] is True
    assert status["index_model"] == "hash-test" and status["reindex_needed"] is False
    assert status["last_sync"]["ok"] is False  # the failed sync was the last one


def test_reindex_needed_when_the_model_changes(db, emb):
    _note("Notes/A.md", "A", "Alpha.")
    brain.sync_vault(db)
    other = embeddings.HashEmbedder()
    other.name = "another-model"
    embeddings.set_embedder(other)
    assert brain.index_status(db)["reindex_needed"] is True
    brain.reindex_all(db)
    assert brain.index_status(db)["reindex_needed"] is False


def test_load_docs_skips_unchanged_files_by_hash(db, emb, tmp_path):
    doc = tmp_path / "GUIDE.md"
    doc.write_text("## Part\nSome guide text.", encoding="utf-8")
    assert knowledge.load_docs(db, [doc])["added"] == ["GUIDE.md"]
    calls = emb.calls
    assert knowledge.load_docs(db, [doc])["unchanged"] == ["GUIDE.md"]
    assert emb.calls == calls
    row = db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.title == "doc:GUIDE.md"))
    assert row.content_hash == brain.content_hash(doc.read_text(encoding="utf-8"))

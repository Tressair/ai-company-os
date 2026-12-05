"""Agents propose memory, the founder approves (hardening item B6)."""
import pytest
from sqlalchemy import select

from app import brain, embeddings, knowledge
from app.config import settings
from app.models import Approval, KnowledgeChunk, KnowledgeDoc, Task
from app.orchestrator import MEMORY_ACTION, Orchestrator


@pytest.fixture(autouse=True)
def _model(monkeypatch):
    embeddings.set_embedder(embeddings.HashEmbedder())
    monkeypatch.setattr(brain, "MIN_SCORE", 0.15)


def _proposal(client):
    root = client.post("/requests", json={"text": "Summarise our release habits [mock:propose-note]"}).json()
    approvals = [a for a in client.get("/approvals").json() if a["action_type"] == MEMORY_ACTION]
    return root, approvals


def test_proposal_lands_as_assumption_with_an_approval(client, db):
    root, approvals = _proposal(client)
    assert len(approvals) == 1
    a = approvals[0]
    assert a["risk"] == "low" and a["requested_by"] == "research" and a["status"] == "pending"
    doc = db.get(KnowledgeDoc, a["details"]["doc_id"])
    assert doc.kind == "proposal" and doc.status == "assumption" and doc.source_path.startswith("Proposals/")
    meta, _ = brain.parse((settings.brain_dir / doc.source_path).read_text(encoding="utf-8"))
    assert meta["author"] == "agent:research" and meta["proposed_kind"] == "lesson" and meta["status"] == "assumption"
    # the request is not held up by the proposal
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"
    # a [verified: ...] marker written by an agent does not count before approval
    claims = db.scalar(select(KnowledgeChunk.claims).where(KnowledgeChunk.doc_id == doc.id))
    assert claims[0]["label"] == "assumption"


def test_agents_do_not_see_pending_proposals(client, db):
    _, approvals = _proposal(client)
    pid = db.get(KnowledgeDoc, approvals[0]["details"]["doc_id"]).project_id  # proposals belong to the project
    q = "short requests finish faster"
    assert not any(h["doc"].kind == "proposal" for h in brain.hybrid_search(db, q, pid))
    assert brain.hybrid_search(db, q, pid, include_proposals=True)[0]["doc"].kind == "proposal"
    ctx = knowledge.select_context(db, pid, q)
    assert not any("Lesson from the mock run" in c["knowledge"] for c in ctx)


def test_founder_approves_proposal_it_becomes_verified(client, db):
    _, approvals = _proposal(client)
    a = approvals[0]
    old = settings.brain_dir / a["details"]["path"]
    r = client.post(f"/approvals/{a['id']}/decision", json={"decision": "approve", "note": "true"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    doc = db.get(KnowledgeDoc, a["details"]["doc_id"])
    assert doc.kind == "lesson" and doc.status == "verified" and doc.verified_by == "founder"
    assert doc.source_path.startswith("Lessons-Learned/") and not old.exists()
    meta, _ = brain.parse((settings.brain_dir / doc.source_path).read_text(encoding="utf-8"))
    assert meta["status"] == "verified" and meta["kind"] == "lesson" and meta["approval_note"] == "true"
    # now agents find it, and the claim marker counts
    hit = brain.hybrid_search(db, "short requests finish faster", doc.project_id)[0]
    assert hit["doc"].id == doc.id and hit["label"] == "VERIFIED" and hit["claims"][0]["label"] == "verified"
    # a sync afterwards changes nothing (hash stored after the move)
    result = brain.sync_vault(db)
    assert result["added"] == result["removed"] == result["updated"] == []


def test_founder_rejects_proposal(client, db):
    _, approvals = _proposal(client)
    a = approvals[0]
    r = client.post(f"/approvals/{a['id']}/decision", json={"decision": "reject", "note": "not general"})
    assert r.json()["status"] == "rejected"
    assert db.get(KnowledgeDoc, a["details"]["doc_id"]) is None
    rejected = list((settings.brain_dir / "Proposals" / "Rejected").glob("*.md"))
    assert len(rejected) == 1 and "not general" in rejected[0].read_text(encoding="utf-8")
    brain.write_note(db, "note", "Keep vault non-empty", "x")
    db.commit()
    assert brain.sync_vault(db)["added"] == []  # rejected proposals are never indexed again


def test_memory_approval_never_clears_an_action(client, db):
    """Safety: an approved memory note on a step must not count as approval of that step's action."""
    root = client.post("/requests", json={"text": "Build and deploy the form"}).json()
    step = db.scalar(select(Task).where(Task.root_id == root["id"], Task.step_key == "release"))
    pending = db.scalar(select(Approval).where(Approval.task_id == step.id))
    assert pending.status == "pending" and step.status == "awaiting_approval"
    doc = brain.propose_note(db, "automation", "Deploy note", "Deploys happen on Fridays.")
    db.add(Approval(task_id=step.id, requested_by="automation", action_type=MEMORY_ACTION, risk="low",
                    details={"doc_id": doc.id}, status="approved", expires_at=pending.expires_at))
    step.status = "todo"  # e.g. the step is picked up again after a resume
    db.commit()
    Orchestrator(db).run(root["id"])
    db.refresh(step)
    assert step.status == "awaiting_approval"  # still waiting for the real deploy approval


def test_bad_proposals_are_refused_and_limited(db):
    with pytest.raises(brain.BrainError):
        brain.propose_note(db, "research", "keys", "OPENAI_API_KEY=sk-abcdefghijklmnopqrstu")
    with pytest.raises(brain.BrainError):
        brain.propose_note(db, "research", "", "body")
    doc = brain.propose_note(db, "research", "Odd kind", "text", kind="rule")  # agents cannot write rules
    meta, _ = brain.parse((settings.brain_dir / doc.source_path).read_text(encoding="utf-8"))
    assert meta["proposed_kind"] == "note"
    with pytest.raises(brain.BrainError):
        brain.approve_proposal(db, db.scalar(select(KnowledgeDoc).where(KnowledgeDoc.kind == "rule")))


def test_at_most_two_proposals_per_step(db, monkeypatch):
    from app.models import Project
    monkeypatch.setattr(settings, "model_mode", "mock")  # never the PC's .env mode: no planning without keys
    orch = Orchestrator(db)
    root = orch.submit_request(db.scalar(select(Project).where(Project.key == "os")), "Write notes")
    task = db.scalar(select(Task).where(Task.root_id == root.id, Task.kind == "work").order_by(Task.id).limit(1))
    orch._propose_notes(task, task.assignee, [{"title": f"N{i}", "body": "b"} for i in range(5)] + ["junk"])
    db.commit()
    assert db.scalar(select(Approval).where(Approval.action_type == MEMORY_ACTION).order_by(Approval.id.desc())) \
        is not None
    assert len(db.scalars(select(Approval).where(Approval.action_type == MEMORY_ACTION)).all()) == 2


def test_expired_proposal_does_not_block_the_request(client, db):
    from datetime import timedelta
    from app.models import utcnow
    root, approvals = _proposal(client)
    a = db.get(Approval, approvals[0]["id"])
    a.expires_at = utcnow() - timedelta(hours=1)
    db.commit()
    assert Orchestrator(db).expire_approvals() == 1
    assert a.status == "expired"
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"

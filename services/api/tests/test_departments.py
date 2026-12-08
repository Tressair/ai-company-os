"""Milestone 5, phase 5.6: department memory layer and weekly proposed lessons / decisions (mock, $0)."""
from sqlalchemy import select

from app import brain, knowledge
from app.lessons import propose_weekly
from app.models import Approval, KnowledgeDoc


def submit(client, text):
    r = client.post("/requests", json={"project_key": "os", "text": text})
    assert r.status_code == 201, r.text
    return r.json()


def docs(db, kind):
    db.expire_all()
    return list(db.scalars(select(KnowledgeDoc).where(KnowledgeDoc.kind == kind)))


def test_lessons_and_decisions_carry_the_department(client, db):
    root = submit(client, "Build and deploy the form [mock:qa-fail-once]")
    for a in client.get("/approvals").json():
        if a["action_type"] not in ("memory_note", "escalation"):
            client.post(f"/approvals/{a['id']}/decision", json={"decision": "approve"})
    lessons = docs(db, "lesson")
    assert lessons and all("dept:engineering" in d.tags for d in lessons)
    assert client.get(f"/tasks/{root['id']}").json()["status"] == "review"
    client.post(f"/tasks/{root['id']}/accept", json={"note": "good"})
    decisions = docs(db, "decision")
    assert decisions and "dept:direction" in decisions[-1].tags


def test_department_layer_reaches_only_that_department(db):
    brain.write_note(db, "lesson", "Always run the migration check", "Run it before every deploy.",
                     status="verified", verified_by="founder", department="Engineering")
    brain.propose_note(db, "developer", "Unapproved idea", "Not yet.", kind="lesson", department="Engineering")
    db.commit()
    eng = [c for c in knowledge.select_context(db, None, "", department="Engineering") if c["memory"] == "department"]
    assert [c["knowledge"] for c in eng] == ["Engineering: Always run the migration check"]  # no proposal
    assert eng[0]["status"] == "VERIFIED"
    assert not [c for c in knowledge.select_context(db, None, "", department="Research") if c["memory"] == "department"]
    assert not [c for c in knowledge.select_context(db, None, "") if c["memory"] == "department"]


def test_knowledge_department_filter_and_counts(client, db):
    brain.write_note(db, "lesson", "Eng lesson", "x", department="Engineering")
    brain.write_note(db, "decision", "Research decision", "y", department="Research")
    db.commit()
    assert [d["title"] for d in client.get("/knowledge", params={"department": "Engineering"}).json()] == ["Eng lesson"]
    counts = client.get("/knowledge/departments").json()
    assert counts["engineering"] == 1 and counts["research"] == 1


def test_weekly_job_proposes_once_and_never_verifies(client, db):
    for _ in range(2):  # two QA reworks in Engineering
        submit(client, "Build a landing page for the company [mock:qa-fail-once]")
    for _ in range(2):  # the founder declines two deploys
        submit(client, "Deploy the site")
    for a in client.get("/approvals").json():
        if a["action_type"] == "deploy":
            client.post(f"/approvals/{a['id']}/decision", json={"decision": "reject", "note": "not now"})

    out = client.post("/lessons/weekly").json()
    assert len(out["proposed"]) == 2 and out["departments"]["Engineering"] >= 2
    proposals = docs(db, "proposal")
    titles = sorted(d.title for d in proposals)
    assert any(t.startswith("Weekly lessons: Engineering, ") for t in titles)
    assert any(t.startswith("Weekly decision: founder declined 'deploy' 2 times, ") for t in titles)
    assert all(d.status == "assumption" for d in proposals)
    pending = [a for a in client.get("/approvals").json() if a["action_type"] == "memory_note"
               and a["details"]["request"] == "weekly lessons"]
    assert len(pending) == 2

    again = propose_weekly(db, "founder")
    assert again["proposed"] == [] and len(again["skipped"]) == 2

    # approving the lesson makes it verified department memory
    lesson = next(a for a in pending if a["details"]["title"].startswith("Weekly lessons: Engineering"))
    client.post(f"/approvals/{lesson['id']}/decision", json={"decision": "approve"})
    eng = [c for c in knowledge.select_context(db, None, "", department="Engineering") if c["memory"] == "department"]
    assert any("Weekly lessons: Engineering" in c["knowledge"] and c["status"] == "VERIFIED" for c in eng)


def test_quiet_week_proposes_nothing(db):
    out = propose_weekly(db, "founder")
    assert out["proposed"] == [] and db.scalar(select(Approval.id).limit(1)) is None


def test_department_memory_survives_many_newer_notes_elsewhere(db):
    from app.models import KnowledgeDoc as KD
    brain.write_note(db, "lesson", "Old engineering lesson", "keep me", department="Engineering")
    db.commit()
    for i in range(205):  # newer notes of another department
        db.add(KD(title=f"r{i}", body="x", kind="lesson", tags=["dept:research"], status="assumption"))
    db.commit()
    eng = [c for c in knowledge.select_context(db, None, "", department="Engineering") if c["memory"] == "department"]
    assert [c["knowledge"] for c in eng] == ["Engineering: Old engineering lesson"]


def test_rejected_weekly_proposal_is_not_proposed_again_that_week(client, db):
    for _ in range(2):
        submit(client, "Build a landing page for the company [mock:qa-fail-once]")
    first = propose_weekly(db, "founder")
    assert len(first["proposed"]) == 1
    pending = [a for a in client.get("/approvals").json() if a["action_type"] == "memory_note"
               and a["details"]["request"] == "weekly lessons"]
    client.post(f"/approvals/{pending[0]['id']}/decision", json={"decision": "reject"})
    again = propose_weekly(db, "founder")
    assert again["proposed"] == [] and len(again["skipped"]) == 1


def test_closing_stuck_requests_is_not_the_founder_declining_their_actions(client, db):
    """Closing a stuck request withdraws its pending action approvals ("request closed by the founder") and
    fails their steps. The founder decided nothing about those actions: no decision, no lesson from them."""
    from app.models import Task
    from app.orchestrator import WITHDRAWN_NOTE, Orchestrator
    roots = [submit(client, "Deploy the site")["id"] for _ in range(2)]
    assert len([a for a in client.get("/approvals").json() if a["action_type"] == "deploy"]) == 2
    orch = Orchestrator(db)
    for rid in roots:  # each request gets stuck for another reason, and the founder closes it
        orch._block_root(db.get(Task, rid), "something else went wrong")
    db.commit()
    for a in client.get("/approvals").json():
        if a["action_type"] == "escalation":
            client.post(f"/approvals/{a['id']}/decision", json={"decision": "reject", "note": "drop it"})
    db.expire_all()
    withdrawn = list(db.scalars(select(Approval).where(Approval.action_type == "deploy")))
    assert len(withdrawn) == 2 and all(a.status == "rejected" and a.note == WITHDRAWN_NOTE for a in withdrawn)
    assert all(db.get(Task, a.task_id).status == "failed" for a in withdrawn)

    out = propose_weekly(db, "founder")
    assert out["proposed"] == [] and out["departments"] == {}
    assert docs(db, "proposal") == []

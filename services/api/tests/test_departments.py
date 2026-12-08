"""Milestone 5, phase 5.6: department memory layer and weekly proposed lessons / decisions (mock, $0)."""
from datetime import timedelta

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

    # the deploy actions are not evidence: no failed step, no rejection, no decision about deploying
    from app.lessons import collect
    from app.models import utcnow
    items = [i for v in collect(db, utcnow() - timedelta(days=7)).values() for i in v]
    assert {i["kind"] for i in items} == {"stuck request"}  # the requests did get stuck: that is evidence
    propose_weekly(db, "founder")
    titles = [d.title for d in docs(db, "proposal")]
    assert not [t for t in titles if t.startswith("Weekly decision") or "'deploy'" in t]
    decisions = [t for t in titles if t.startswith("Decision: ")]  # the founder's own decisions: closing them
    assert len(decisions) == 2 and all(t.startswith("Decision: close the stuck request") for t in decisions)


def weekly_approvals(client):
    return [a for a in client.get("/approvals").json() if a["action_type"] == "memory_note"
            and a["details"]["request"] == "weekly lessons"]


def test_stuck_requests_are_evidence_with_what_the_founder_did(client, db, monkeypatch):
    """A step a spend cap stopped stays `todo`: no failed step, no review. The stuck request is the
    evidence, with the founder's answer to the escalation."""
    from app.adapters.base import BudgetExceeded
    from app.adapters.mock import MockAdapter
    real = MockAdapter.execute

    def capped(self, agent, task, context):
        if agent["key"] == "developer":
            raise BudgetExceeded("the daily budget would be crossed")
        return real(self, agent, task, context)

    monkeypatch.setattr(MockAdapter, "execute", capped)
    roots = [submit(client, "Build a landing page for the company")["id"] for _ in range(2)]
    assert all(client.get(f"/tasks/{r}").json()["status"] == "blocked" for r in roots)
    esc = next(a for a in client.get("/approvals").json() if a["action_type"] == "escalation"
               and a["task_id"] == roots[0])
    client.post(f"/approvals/{esc['id']}/decision", json={"decision": "reject", "note": "too costly this week"})

    out = propose_weekly(db, "founder")
    assert out["departments"]["Engineering"] == 2
    lesson = next(d for d in docs(db, "proposal") if d.title.startswith("Weekly lessons: Engineering, "))
    assert "2 stuck request" in lesson.body and "stopped: the daily budget would be crossed" in lesson.body
    assert 'the founder closed it (note: "too costly this week")' in lesson.body and "no decision yet" in lesson.body
    assert "dept:engineering" in lesson.tags and lesson.status == "assumption"
    # parked follow-up reviews (phase 5.5) and blocks another item already shows are not stuck items
    from app.lessons import _SHOWN_ELSEWHERE
    for reason in ("Follow-up review of merged PR #7 is ready.", "'x' failed after 3 attempts.",
                   "'x' was refused by policy: no", "QA still failing after 2 round(s) on 'x'.",
                   "'x' was rejected by the founder.", "approval for 'x' expired.", "'x' was interrupted 3 times."):
        assert _SHOWN_ELSEWHERE.search(reason), reason
    for reason in ("'x' stopped: no key", "step limit (40) reached", "planning failed: bad plan"):
        assert not _SHOWN_ELSEWHERE.search(reason), reason


def test_a_single_founder_decision_with_a_reason_is_proposed_once(client, db):
    root = submit(client, "Deploy the site")["id"]
    other = submit(client, "Deploy the docs")["id"]
    deploys = {a["task_id"]: a for a in client.get("/approvals").json() if a["action_type"] == "deploy"}
    by_root = {client.get(f"/tasks/{t}").json()["root_id"]: a for t, a in deploys.items()}
    client.post(f"/approvals/{by_root[root]['id']}/decision",
                json={"decision": "reject", "note": "never deploy on a Friday"})
    client.post(f"/approvals/{by_root[other]['id']}/decision", json={"decision": "approve"})  # no reason: no note

    out = propose_weekly(db, "founder")
    decisions = [d for d in docs(db, "proposal") if d.title.startswith("Decision: ")]
    assert len(decisions) == 1 and len(out["proposed"]) == 1
    d = decisions[0]
    assert d.title == f"Decision: refuse 'deploy' (request #{root}: Deploy the site)"
    assert "never deploy on a Friday" in d.body and d.status == "assumption"
    assert any(t.startswith("dept:") for t in d.tags)
    assert len(weekly_approvals(client)) == 1
    assert propose_weekly(db, "founder")["proposed"] == []  # never twice


def test_mid_week_run_does_not_hide_the_rest_of_the_week(client, db):
    first = [submit(client, "Build a landing page for the company [mock:qa-fail-once]")["id"] for _ in range(2)]
    assert len(propose_weekly(db, "founder")["proposed"]) == 1
    later = [submit(client, "Build a landing page for the company [mock:qa-fail-once]")["id"] for _ in range(2)]
    out = propose_weekly(db, "founder")
    assert len(out["proposed"]) == 1
    part2 = next(d for d in docs(db, "proposal") if d.title.endswith(", part 2"))
    assert part2.title.startswith("Weekly lessons: Engineering, ")
    assert all(f"request #{r})" in part2.body for r in later)
    assert not any(f"request #{r})" in part2.body for r in first)  # only what the first run had not seen
    again = propose_weekly(db, "founder")
    assert again["proposed"] == [] and len(again["skipped"]) == 1


def test_an_overlapping_window_does_not_repeat_evidence(client, db):
    from app.models import utcnow
    for _ in range(2):
        submit(client, "Build a landing page for the company [mock:qa-fail-once]")
    assert len(propose_weekly(db, "founder")["proposed"]) == 1
    later = propose_weekly(db, "founder", now=utcnow() + timedelta(days=3))  # the evidence is still in the window
    assert later["proposed"] == [] and later["departments"]["Engineering"] >= 2
    assert len(docs(db, "proposal")) == 1


def test_department_search_finds_the_relevant_note_within_the_limit(db):
    relevant = "## Rollback\n" + "Take a database backup before every migration rollback. " * 120  # ~6,700 chars
    brain.write_note(db, "lesson", "Migration rollback", relevant, status="verified", verified_by="founder",
                     department="Engineering")
    for i in range(4):  # newer, unrelated lessons of the same department
        brain.write_note(db, "lesson", f"Unrelated lesson {i}", f"Pick colours with care {i}.", department="Engineering")
    for i in range(8):  # plenty of company-wide knowledge on the same subject
        brain.write_note(db, "note", f"Company note {i}", "## Notes\n" + "database migration rollback steps. " * 100)
    db.commit()
    query = "Plan the database migration rollback"
    ctx = knowledge.select_context(db, None, query, department="Engineering")
    dept = [c for c in ctx if c["memory"] == "department"]
    long_term = [c for c in ctx if c["memory"] == "long-term"]
    assert dept and dept[0]["knowledge"].startswith("Engineering: Migration rollback")  # relevance, not recency
    assert not any("Unrelated" in c["knowledge"] for c in dept)
    assert sum(len(c["body"]) for c in dept) <= knowledge.DEPARTMENT_CHARS
    assert sum(len(c["body"]) for c in dept + long_term) <= knowledge.DOCS_CHARS  # one shared limit
    anchors = [c["anchor"] for c in dept + long_term]
    assert len(anchors) == len(set(anchors)) and long_term
    # another department gets none of it as department memory
    assert not [c for c in knowledge.select_context(db, None, query, department="Research")
                if c["memory"] == "department"]


def test_department_search_by_meaning_keeps_to_the_department(db):
    """With the local model on (stand-in embedder), the department layer is compared by meaning over that
    department's notes only, not through the vector index's company-wide nearest hits."""
    from app import embeddings
    embeddings.set_embedder(embeddings.HashEmbedder())
    try:
        brain.write_note(db, "lesson", "Release checklist", "Tag the release and update the changelog.",
                         status="verified", verified_by="founder", department="Engineering")
        for i in range(30):  # as close matches in another department
            brain.write_note(db, "lesson", f"Release checklist {i}", "Tag the release and update the changelog.",
                             department="Research")
        db.commit()
        hits = brain.hybrid_search(db, "Tag the release and update the changelog", None, k=3,
                                   only=knowledge._in_department("dept:engineering"))
        assert [h["doc"].title for h in hits] == ["Release checklist"] and hits[0]["match"] == "semantic"
        dept = [c for c in knowledge.select_context(db, None, "update the changelog", department="Engineering")
                if c["memory"] == "department"]
        assert [c["knowledge"] for c in dept] == ["Engineering: Release checklist"]
    finally:
        embeddings.set_embedder(None)


def test_prompt_explains_the_department_layer_and_research_cites_it():
    from app.adapters.mock import MockAdapter
    from app.adapters.prompts import COMMON
    assert "department = decisions and lessons of your own department" in COMMON
    item = {"memory": "department", "knowledge": "Engineering: Migration rollback", "status": "VERIFIED",
            "anchor": "Lessons-Learned/x.md", "body": "..."}
    out = MockAdapter().execute({"key": "research", "name": "Research"}, {"title": "t", "description": ""}, [item])
    assert "Lessons-Learned/x.md" in out["body"]

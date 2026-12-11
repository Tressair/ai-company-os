"""Milestone 5, phase 5.5: events produce jobs through the same idempotent queue (mock, $0)."""
import os
import time

from sqlalchemy import func, select

from app import brain, control, events
from app.job_queue import JobRow
from app.models import Task
from app.worker_runtime import system_jobs
from app.worker_runtime.settings import WorkerSettings


def jobs(db, kind=None):
    db.expire_all()
    q = select(func.count()).select_from(JobRow)
    if kind:
        q = q.where(JobRow.kind == kind)
    return db.scalar(q)


def test_rules_are_off_until_switched_on(client):
    rules = {r["type"]: r for r in client.get("/events/rules").json()}
    assert set(rules) == {"vault.changed", "pr.merged"}
    assert not any(r["enabled"] for r in rules.values())
    assert rules["pr.merged"]["job_kind"] == "review.followup"
    assert "event_rules" in client.get("/ops").json()


def test_event_with_rule_off_is_audited_and_ignored(client, db):
    r = client.post("/events/incoming", json={"type": "pr.merged", "id": "44", "payload": {"title": "x"}})
    assert r.status_code == 200 and r.json()["ignored"] == "rule is off"
    assert jobs(db) == 0
    audit = client.get("/audit", params={"action": "event.received"}).json()
    assert audit and audit[0]["details"]["ignored"] == "rule is off"


def test_same_event_twice_gives_one_job(client, db):
    assert client.put("/events/rules/pr.merged", json={"enabled": True}).json()["enabled"] is True
    first = client.post("/events/incoming", json={"type": "pr.merged", "id": "44", "payload": {"title": "5.4"}}).json()
    again = client.post("/events/incoming", json={"type": "pr.merged", "id": "44"}).json()
    assert first["job_id"] == again["job_id"] and jobs(db, "review.followup") == 1
    row = db.scalar(select(JobRow))
    assert row.idempotency_key == "event:pr.merged:44" and row.payload["number"] == 44


def test_paused_system_ignores_events(client, db):
    client.put("/events/rules/pr.merged", json={"enabled": True})
    control.set_pause(db, True, "maintenance", "founder")
    assert client.post("/events/incoming", json={"type": "pr.merged", "id": "7"}).json()["ignored"] == "system is paused"
    assert jobs(db) == 0


def test_bad_events_are_refused(client):
    assert client.post("/events/incoming", json={"type": "nope", "id": "1"}).status_code == 422
    assert client.post("/events/incoming", json={"type": "pr.merged", "id": "abc"}).status_code == 422
    assert client.post("/events/incoming", json={"type": "pr.merged", "id": "1",
                                        "payload": {"note": "OPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwx"}}).status_code == 422
    assert client.post("/events/incoming", json={"type": "pr.merged", "id": "1",
                                        "payload": {"title": "SERVICE_API_KEY=private-value"}}).status_code == 422
    assert client.post("/events/incoming", json={"type": "pr.merged", "id": "1",
                                        "payload": {"x": [{"y": "SERVICE_API_KEY=private-value"}]}}).status_code == 422
    assert client.put("/events/rules/nope", json={"enabled": True}).status_code == 404


def test_followup_is_parked_until_the_founder_retries_it(client, db):
    out = system_jobs.review_followup(db, {"number": 44, "title": "escalations"}, "worker:test")
    root = db.get(Task, out["request"])
    assert root.kind == "root" and "READ ONLY" in root.description and "#44" in root.title
    assert root.status == "blocked" and jobs(db, "request.run") == 0  # nothing planned, nothing spent
    esc = [a for a in client.get("/approvals").json() if a["action_type"] == "escalation"]
    assert len(esc) == 1 and esc[0]["task_id"] == root.id
    again = system_jobs.review_followup(db, {"number": 44, "title": "escalations"}, "worker:test")
    assert again == {"skipped": "already filed", "request": root.id}
    # Retry = plan it; with plan review on it then waits for the founder (mock planner, $0)
    client.post(f"/approvals/{esc[0]['id']}/decision", json={"decision": "approve"})
    assert client.get(f"/tasks/{root.id}").json()["status"] == "plan_review"


def test_followup_retry_after_a_crash_finishes_the_same_request(db):
    from app.models import Project
    from app.orchestrator import Orchestrator
    project = db.scalar(select(Project).where(Project.key == "os"))
    # the first attempt created the request and died before parking it
    Orchestrator(db, launcher=lambda _r: None).submit_request(
        project, "Follow-up review of merged pull request #9: x\n\n[followup:pr:9]", review_plan=True)
    out = system_jobs.review_followup(db, {"number": 9, "title": "x"}, "worker:test")
    assert db.get(Task, out["request"]).status == "blocked"
    assert db.scalar(select(func.count()).select_from(Task).where(Task.kind == "root")) == 1


def test_followup_without_number_fails_without_retry(db):
    import pytest
    with pytest.raises(system_jobs.SystemJobError):
        system_jobs.review_followup(db, {}, "worker:test")


def test_worker_runs_followup_jobs_by_default():
    assert "review.followup" in WorkerSettings(_env_file=None).kind_list()
    assert "review.followup" in system_jobs.HANDLERS


def _note(path, text, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))


def test_vault_change_waits_for_quiet_then_one_sync_job(db):
    queue = events.queue_for(db)
    root = brain.vault()
    old = time.time() - 3600
    _note(root / "Notes" / "a.md", "# A\nfirst", old)
    assert brain.sync_vault(db, "founder", allow_empty=False).get("error") is None
    assert events.watch_vault(db, queue, time.time()) is None  # rule off
    events.set_rule(db, events.VAULT_CHANGED, True, "founder")
    assert events.watch_vault(db, queue, time.time()) is None  # nothing changed since the sync

    edited = time.time() + 5
    _note(root / "Notes" / "a.md", "# A\nedited", edited)
    assert events.watch_vault(db, queue, edited + 30) is None  # still being edited
    first = events.watch_vault(db, queue, edited + events.QUIET_S + 1)
    assert first["job_kind"] == "brain.sync" and first["job_id"]
    second = events.watch_vault(db, queue, edited + events.QUIET_S + 61)
    assert second["job_id"] == first["job_id"] and jobs(db, "brain.sync") == 1  # same edits, same job


def test_new_or_removed_notes_count_whatever_their_mtime(db):
    queue = events.queue_for(db)
    root = brain.vault()
    old = time.time() - 7200
    _note(root / "a.md", "# A\none", old)
    _note(root / "b.md", "# B\ntwo", old)
    brain.sync_vault(db, "founder", allow_empty=False)
    events.set_rule(db, events.VAULT_CHANGED, True, "founder")
    assert events.watch_vault(db, queue, time.time()) is None

    _note(root / "imported.md", "# I\nold file copied in", old)  # keeps its old mtime
    out = events.watch_vault(db, queue, time.time())
    assert out and out["job_id"]
    brain.sync_vault(db, "founder", allow_empty=False)
    assert events.watch_vault(db, queue, time.time()) is None

    (root / "b.md").unlink()  # deleted (or renamed away)
    out = events.watch_vault(db, queue, time.time())
    assert out and jobs(db, "brain.sync") == 2


def test_a_refused_note_does_not_restart_the_sync_every_minute(db):
    """A note that looks like it holds a credential is refused by the sync and stays out of the index.
    The watcher must not report it as changed on every tick (live: 118 identical events in 2.5 hours);
    once the note is edited again it counts as changed once more."""
    queue = events.queue_for(db)
    root = brain.vault()
    old = time.time() - 3600
    _note(root / "ok.md", "# OK\nfine", old)
    _note(root / "leak.md", "TEST_API_KEY=sk-ant-abcdefgh12345678\n", old)
    events.set_rule(db, events.VAULT_CHANGED, True, "founder")
    out = brain.sync_vault(db, "founder", allow_empty=False)
    assert out["refused"] == ["leak.md"]
    assert events.watch_vault(db, queue, time.time()) is None  # refused and untouched: nothing to do
    assert events.watch_vault(db, queue, time.time() + 600) is None

    edited = time.time() + 5
    _note(root / "leak.md", "# Fixed\nthe value was removed", edited)
    out = events.watch_vault(db, queue, edited + events.QUIET_S + 1)
    assert out and out["job_kind"] == "brain.sync"


def test_an_indexed_note_that_gains_a_key_leaves_the_index_and_stays_quiet(db):
    """Follow-up to #96: a note that was indexed and later gets a credential pasted in is refused by the next
    sync and removed from the index. After that sync the watcher must stay quiet until the note is edited again."""
    from datetime import datetime, timezone

    from app.models import AuditLog
    from sqlalchemy import select

    queue = events.queue_for(db)
    root = brain.vault()
    old = time.time() - 3600
    _note(root / "ok.md", "# OK\nfine", old)
    _note(root / "later.md", "# Later\nclean for now", old)
    events.set_rule(db, events.VAULT_CHANGED, True, "founder")
    brain.sync_vault(db, "founder")

    edited = time.time() + 5
    _note(root / "later.md", "TEST_API_KEY=sk-ant-abcdefgh12345678\n", edited)
    out = events.watch_vault(db, queue, edited + events.QUIET_S + 1)
    assert out and out["job_kind"] == "brain.sync"

    res = brain.sync_vault(db, "founder")
    assert res["refused"] == ["later.md"] and res["removed"] == ["later.md"]
    # live, that sync runs after the quiet wait, so after the edit: move its audit time there
    row = db.scalars(select(AuditLog).where(AuditLog.action == "brain.synced").order_by(AuditLog.id.desc())).first()
    row.ts = datetime.fromtimestamp(edited + events.QUIET_S + 1, timezone.utc)
    db.commit()
    assert events.watch_vault(db, queue, edited + events.QUIET_S + 700) is None

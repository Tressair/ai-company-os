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
    assert client.put("/events/rules/nope", json={"enabled": True}).status_code == 404


def test_followup_files_one_read_only_request_waiting_for_plan_review(db):
    out = system_jobs.review_followup(db, {"number": 44, "title": "escalations"}, "worker:test")
    root = db.get(Task, out["request"])
    assert root.kind == "root" and "READ ONLY" in root.description and "#44" in root.title
    assert jobs(db, "request.run") == 1  # handed to the queue; the plan then waits for the founder
    again = system_jobs.review_followup(db, {"number": 44, "title": "escalations"}, "worker:test")
    assert again["skipped"] == "already filed" and jobs(db, "request.run") == 1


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

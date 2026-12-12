"""Founder-to-Execution Bridge: spec acceptance tests 3 and 6, and the redo half of section E
(docs/FOUNDER_EXECUTION_BRIDGE.md)."""
import pytest
from sqlalchemy import func, select

from app import control
from app.models import AuditLog, Message, Task
from app.orchestrator import Orchestrator


def _audit(db, action: str, target: str | None = None) -> list[AuditLog]:
    q = select(AuditLog).where(AuditLog.action == action)
    if target is not None:
        q = q.where(AuditLog.target == target)
    return list(db.scalars(q.order_by(AuditLog.id)))


def _waiting(client) -> tuple[int, int]:
    root = client.post("/requests", json={"text": "Write the FAQ", "review_plan": True}).json()
    assert root["status"] == "plan_review"
    return root["id"], client.get(f"/tasks/{root['id']}/plan").json()["plan_revision"]


def _steps(db, rid: int) -> dict[str, Task]:
    db.expire_all()
    return {t.step_key: t for t in db.scalars(select(Task).where(Task.root_id == rid, Task.id != rid))}


# Spec test 3 ----------------------------------------------------------------------------------------
def test_a_restart_before_the_final_report_commits_gives_exactly_one_report(client, db, monkeypatch):
    rid, rev = _waiting(client)
    real = Orchestrator._lessons
    calls = {"n": 0}

    def crash_once(self, root, children):  # part of the final report's transaction
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("worker killed while writing the final report")
        return real(self, root, children)

    monkeypatch.setattr(Orchestrator, "_lessons", crash_once)
    orch = Orchestrator(db, launcher=lambda root_id, *a, **k: None)
    orch.start(rid, rev)
    with pytest.raises(RuntimeError):
        orch.run(rid)
    db.rollback()  # the crashed transaction is gone, as after a process restart
    assert _audit(db, "task.consolidated", f"task:{rid}") == []

    Orchestrator(db).run(rid)  # the next worker
    Orchestrator(db).run(rid)  # and a duplicate job: nothing left to do
    db.expire_all()
    assert db.get(Task, rid).status == "review"
    assert len(_audit(db, "task.consolidated", f"task:{rid}")) == 1
    reports = db.scalar(select(func.count()).select_from(Message).where(
        Message.task_id == rid, Message.type == "report", Message.body.like("Final report%")))
    assert reports == 1


# Spec test 6 ----------------------------------------------------------------------------------------
def test_pause_still_wins_after_a_start(client, db):
    rid, rev = _waiting(client)
    control.set_pause(db, True, reason="test", actor="founder")
    db.commit()
    # Start is recorded while paused, and the run it launches sends no model call.
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": rev}).status_code == 200
    steps = _steps(db, rid)
    assert {s.status for s in steps.values()} == {"todo"} and all(s.attempts == 0 for s in steps.values())
    assert _audit(db, "task.started") == []
    assert db.get(Task, rid).status == "in_progress"

    control.set_pause(db, False, reason="test", actor="founder")
    db.commit()
    Orchestrator(db).run(rid)
    db.expire_all()
    assert db.get(Task, rid).status == "review"


# Section E, redo ------------------------------------------------------------------------------------
def test_redoing_reviewed_work_runs_its_review_again(client, db):
    rid, rev = _waiting(client)
    assert client.post(f"/tasks/{rid}/start", json={"plan_revision": rev}).json()["status"] == "review"
    assert len(_audit(db, "task.consolidated", f"task:{rid}")) == 1
    steps = _steps(db, rid)
    assert steps["qa"].reviews_key == "build" and steps["qa"].status == "done"

    db.get(Task, rid).status = "blocked"  # e.g. blocked later; the founder has the build redone
    db.commit()
    Orchestrator(db, launcher=lambda root_id, *a, **k: None).resume(rid, redo=["build"])
    steps = _steps(db, rid)
    assert steps["build"].status == "todo"
    assert steps["qa"].status == "todo" and steps["qa"].result_summary == ""  # the old pass does not count
    [superseded] = _audit(db, "review.superseded", f"task:{steps['qa'].id}")
    assert superseded.details["reason"] == "redo" and superseded.details["reviewed"] == "build"
    assert len(_audit(db, "task.consolidated", f"task:{rid}")) == 1  # no report on the old verdict

    Orchestrator(db).run(rid)
    db.expire_all()
    assert db.get(Task, rid).status == "review"
    assert _steps(db, rid)["qa"].status == "done"
    assert len(_audit(db, "task.consolidated", f"task:{rid}")) == 2  # one new report, after the new review

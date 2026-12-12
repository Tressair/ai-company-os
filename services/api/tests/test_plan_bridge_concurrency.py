"""Founder-to-Execution Bridge: two Starts of the same revision at the same moment, each in its own
database session (PostgreSQL only: SQLite serialises writers, so it cannot show a real race).
Exactly one wins: one success, one conflict, one approval, one job."""
import threading

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.job_queue import JobRow, SqlJobQueue
from app.models import Approval, Project, Task
from app.orchestrator import ConflictError, Orchestrator
from app.worker_runtime.launcher import make_launcher


def test_two_simultaneous_starts_make_one_decision_and_one_job(db, engine):
    if engine.dialect.name != "postgresql":
        pytest.skip("needs PostgreSQL: a real concurrent race")
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    project = db.scalar(select(Project).where(Project.key == "os"))
    root = Orchestrator(db, launcher=lambda _rid: None).submit_request(project, "Write the FAQ", review_plan=True)
    Orchestrator(db, launcher=lambda _rid: None).run(root.id)  # the Director plans; it waits for review
    db.expire_all()
    assert db.get(Task, root.id).status == "plan_review"
    db.commit()

    queue = SqlJobQueue(Session)
    barrier = threading.Barrier(2)
    results: list[str] = []

    def start():
        s = Session()
        try:
            orch = Orchestrator(s, launcher=make_launcher(queue))
            barrier.wait()
            orch.start(root.id, 1)
            results.append("ok")
        except ConflictError:
            results.append("conflict")
        finally:
            s.close()

    threads = [threading.Thread(target=start) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(results) == ["conflict", "ok"]
    db.expire_all()
    approvals = db.scalars(select(Approval).where(Approval.task_id == root.id, Approval.action_type == "plan.start")).all()
    jobs = [j for j in db.scalars(select(JobRow)) if (j.payload or {}).get("root_id") == root.id]
    assert len(approvals) == 1 and len(jobs) == 1
    assert jobs[0].payload["approval_id"] == approvals[0].id

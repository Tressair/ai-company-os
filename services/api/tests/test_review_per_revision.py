"""Founder-to-Execution Bridge, section E (the "split verdict" acceptance test): a review verdict counts
only for the version of the work it reviewed. When one reviewer fails a step that another reviewer
already passed, the rework is new work: both review it, and no final report goes out until both pass."""
from sqlalchemy import select

from app.models import AuditLog, Project, Task
from app.orchestrator import Orchestrator


class TwoReviewers:
    """Plans build -> finance review + claims review -> publish. `claims` fails `fails` times."""

    def __init__(self, fails: int = 1, finance_first: bool = True):
        self.fails = fails
        self.finance_first = finance_first
        self.reviewed: list[tuple[str, str]] = []  # (review step, reviewed step)

    def plan(self, request, agents):
        reviews = [{"key": "finance", "agent": "strategy", "title": "Finance review", "depends_on": ["build"],
                    "kind": "review", "reviews": "build"},
                   {"key": "claims", "agent": "qa", "title": "Claims review", "depends_on": ["build"],
                    "kind": "review", "reviews": "build"}]
        if not self.finance_first:
            reviews.reverse()
        return [{"key": "build", "agent": "developer", "title": "Write the assessment", "depends_on": []},
                *reviews,
                {"key": "publish", "agent": "research", "title": "Founder brief",
                 "depends_on": ["finance", "claims"]}]

    def execute(self, agent, task, context):
        return {"summary": f"done {task['step_key']}", "body": "result"}

    def review(self, agent, task, work):
        key = task["step_key"]
        self.reviewed.append((key, task.get("reviews_key") or ""))
        if key.startswith("claims") and self.fails > 0:
            self.fails -= 1
            return {"verdict": "FAIL", "issues": ["a claim is not backed by a source"]}
        return {"verdict": "PASS", "issues": []}


def _run(db, adapter) -> Task:
    project = db.scalar(select(Project).where(Project.key == "os"))
    return Orchestrator(db, adapter=adapter).submit_request(project, "Assess the supplier")


def _steps(db, root_id) -> dict[str, Task]:
    db.expire_all()
    return {t.step_key: t for t in db.scalars(select(Task).where(Task.root_id == root_id, Task.id != root_id))}


def _audit(db, action):
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


def test_split_verdict_reviews_the_rework_again_before_the_brief(db):
    adapter = TwoReviewers(fails=1)
    root = _run(db, adapter)
    steps = _steps(db, root.id)
    assert root.status == "review"
    # the rework was reviewed by both reviewers, and the brief came after both passed it
    assert {"build#2", "claims#2", "finance#2"} <= steps.keys()
    assert steps["finance#2"].reviews_key == "build#2" and steps["finance#2"].result_summary.startswith("PASS")
    assert steps["claims#2"].result_summary.startswith("PASS")
    assert set(steps["publish"].depends_on) == {"finance#2", "claims#2"}
    # the old verdicts stay in the log; finance's first PASS is marked superseded
    assert steps["finance"].result_summary.startswith("PASS") and steps["claims"].result_summary.startswith("FAIL")
    [sup] = _audit(db, "review.superseded")
    assert sup.target == f"task:{steps['finance'].id}" and sup.details["again_as"] == "finance#2"
    order = [k for k, _ in adapter.reviewed]
    assert order.index("finance#2") > order.index("claims") and order[-1] in ("finance#2", "claims#2")


def test_a_reviewer_that_has_not_run_yet_reviews_the_rework_instead(db):
    adapter = TwoReviewers(fails=1, finance_first=False)  # claims fails before finance has run
    root = _run(db, adapter)
    steps = _steps(db, root.id)
    assert root.status == "review"
    assert "finance#2" not in steps  # no extra round: finance simply reviewed the current version
    assert steps["finance"].reviews_key == "build#2" and "build#2" in steps["finance"].depends_on
    order = [k for k, _ in adapter.reviewed]
    assert order.index("finance") > order.index("claims") and steps["finance"].result_summary.startswith("PASS")
    assert len(_audit(db, "review.retargeted")) == 1 and _audit(db, "review.superseded") == []


def test_single_reviewer_flow_is_unchanged(db):
    class OneReviewer(TwoReviewers):
        def plan(self, request, agents):
            return [{"key": "build", "agent": "developer", "title": "Build", "depends_on": []},
                    {"key": "claims", "agent": "qa", "title": "Review", "depends_on": ["build"],
                     "kind": "review", "reviews": "build"}]
    root = _run(db, OneReviewer(fails=1))
    assert root.status == "review"
    assert set(_steps(db, root.id)) == {"build", "claims", "build#2", "claims#2"}
    assert _audit(db, "review.superseded") == [] and _audit(db, "review.retargeted") == []

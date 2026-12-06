"""Worker runtime (Milestone 5, lane 2) against the in-memory fake queue and fake model clients.
No real provider is ever called; spend goes through the real meter with fake costs."""
import threading

import pytest
from sqlalchemy import func, select

from app import budget, control, runner
from app.adapters.base import OutputTruncated
from app.adapters.live import classify_provider_error
from app.job_contract import JobState
from app.models import AuditLog, ModelUsage, Setting, Task
from app.worker_runtime import WorkerSettings, make_launcher
from app.worker_runtime.root_lock import RootLock

from fakes_jobqueue import FakeJobQueue
from worker_helpers import Models, enqueue, make_worker, sessions, submit, wait_for


@pytest.fixture()
def caps(db):
    budget.set_caps(db, {"monthly_usd": 40, "daily_usd": 5, "per_request_usd": 1.5}, "founder")
    db.commit()


def task_status(db, root_id):
    db.expire_all()
    return {t.step_key: t.status for t in db.scalars(select(Task).where(Task.root_id == root_id))}


def test_worker_runs_a_request_to_review_and_completes_the_job(db, engine, caps):
    q, models = FakeJobQueue(), Models()
    rid = submit(db)
    job = enqueue(q, rid)
    report = make_worker(engine, q, models).run_once()
    assert report.action == "completed" and report.outcome == "finished"
    assert q.get(job.id).state == JobState.SUCCEEDED
    assert q.results[job.id]["root_status"] == "review"
    assert task_status(db, rid) == {"root": "review", "research": "done", "qa": "done"}
    assert models.calls == ["plan", "research", "qa"]
    # every call recorded at its real cost; no reservation left behind
    rows = list(db.scalars(select(ModelUsage).where(ModelUsage.root_id == rid)))
    assert [r.provider for r in rows] == ["anthropic"] * 3
    assert sum(r.cost_usd for r in rows) == pytest.approx(1.05)
    # request lock released
    assert RootLock(sessions(engine)).holder(rid) is None


def test_nothing_to_do_returns_none(db, engine):
    assert make_worker(engine, FakeJobQueue(), Models()).run_once() is None


def test_pause_stops_new_dispatch(db, engine, caps):
    q, models = FakeJobQueue(), Models()
    job = enqueue(q, submit(db))
    control.set_pause(db, True, "maintenance", "founder")
    assert make_worker(engine, q, models).run_once() is None
    assert ("claim", None) not in q.calls  # not even claimed
    assert q.get(job.id).state == JobState.QUEUED and models.calls == []
    control.set_pause(db, False, "", "founder")
    assert make_worker(engine, q, models).run_once().action == "completed"


@pytest.mark.parametrize("policy,state", [("requeue", JobState.QUEUED), ("cancel", JobState.CANCELLED)])
def test_pause_during_a_step_finishes_that_step_then_stops(db, engine, caps, policy, state):
    q = FakeJobQueue()
    s = sessions(engine)

    def pause_now():
        other = s()
        control.set_pause(other, True, "founder pressed pause", "founder")
        other.close()

    models = Models(hooks={"research": pause_now})
    rid = submit(db)
    job = enqueue(q, rid)
    report = make_worker(engine, q, models, pause_policy=policy).run_once()
    assert report.outcome == "paused"
    assert models.calls == ["plan", "research"]  # research finished, QA never started
    assert task_status(db, rid) == {"root": "in_progress", "research": "done", "qa": "todo"}
    assert q.get(job.id).state == state
    if policy == "requeue":
        assert q.get(job.id).due_at > q.now  # waits pause_retry_s before it is tried again
        control.set_pause(db, False, "", "founder")
        q.advance(301)
        assert make_worker(engine, q, models).run_once().action == "completed"
        assert models.calls == ["plan", "research", "qa"]  # research was not redone
        assert task_status(db, rid)["root"] == "review"


def test_provider_account_error_fails_the_job_without_retry(db, engine, caps):
    def no_credit():
        raise classify_provider_error("anthropic", RuntimeError("Your credit balance is too low"))

    q, models = FakeJobQueue(), Models(hooks={"research": no_credit})
    rid = submit(db)
    job = enqueue(q, rid)
    report = make_worker(engine, q, models).run_once()
    assert report.action == "failed" and "credit" in report.detail
    j = q.get(job.id)
    assert j.state == JobState.FAILED and j.attempts == 1  # not requeued
    assert models.calls == ["plan", "research"]  # called once, never retried
    assert task_status(db, rid)["root"] == "blocked"
    # the failed call's reservation was released (nothing was recorded for it)
    assert db.scalar(select(func.count()).select_from(ModelUsage).where(ModelUsage.provider == "reservation")) == 0


def test_cut_off_answer_is_not_retried(db, engine, caps):
    def cut_off():
        raise OutputTruncated("output was cut off at 40000 tokens")

    q, models = FakeJobQueue(), Models(hooks={"research": cut_off})
    job = enqueue(q, submit(db))
    report = make_worker(engine, q, models).run_once()
    assert report.action == "failed"
    assert q.get(job.id).state == JobState.FAILED
    assert models.calls.count("research") == 1


def test_budget_stop_fails_the_job_without_retry(db, engine):
    budget.set_caps(db, {"monthly_usd": 40, "daily_usd": 5, "per_request_usd": 0.5}, "founder")
    db.commit()
    q, models = FakeJobQueue(), Models()
    rid = submit(db)
    job = enqueue(q, rid)
    report = make_worker(engine, q, models).run_once()
    assert report.action == "failed" and "per-request budget" in report.detail
    assert q.get(job.id).state == JobState.FAILED
    assert models.calls == ["plan"]  # the second call was refused before it was sent


def test_crash_is_recorded_and_retried(db, engine, caps, monkeypatch):
    q, models = FakeJobQueue(), Models()
    rid = submit(db)
    job = enqueue(q, rid)
    from app.worker_runtime import orchestrator_adapter as oa
    real_step = oa.Orchestrator._step
    calls = {"n": 0}

    def flaky(self, root_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database went away")
        return real_step(self, root_id)

    monkeypatch.setattr(oa.Orchestrator, "_step", flaky)
    report = make_worker(engine, q, models).run_once()
    assert report.action == "requeued"
    assert q.get(job.id).state == JobState.QUEUED
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "run.crashed")) == 1
    q.advance(61)
    assert make_worker(engine, q, models).run_once().action == "completed"
    assert RootLock(sessions(engine)).holder(rid) is None


def test_invalid_payload_fails_without_retry(db, engine):
    from app.job_contract import JobSpec
    q = FakeJobQueue()
    job = q.enqueue(JobSpec(kind="request.run", idempotency_key="bad", payload={"root_id": "7"}))
    assert make_worker(engine, q, Models()).run_once().action == "failed"
    assert q.get(job.id).state == JobState.FAILED


def test_unknown_request_fails_without_retry(db, engine):
    q = FakeJobQueue()
    job = enqueue(q, 99999)
    assert make_worker(engine, q, Models()).run_once().action == "failed"
    assert q.get(job.id).state == JobState.FAILED


def test_waiting_for_approval_completes_the_job(db, engine, caps):
    class WithApproval(Models):
        def __call__(self, meter):
            m = super().__call__(meter)
            plan = m.plan

            def plan_with_action(request, agents):
                steps = plan(request, agents)
                steps[0]["agent"] = "developer"
                steps[0]["action"] = {"type": "push_remote"}  # external: needs the founder's approval
                return steps
            m.plan = plan_with_action
            return m

    q, models = FakeJobQueue(), WithApproval()
    rid = submit(db)
    job = enqueue(q, rid)
    report = make_worker(engine, q, models).run_once()
    assert report.action == "completed" and report.outcome == "waiting"
    assert q.get(job.id).state == JobState.SUCCEEDED
    assert task_status(db, rid)["research"] == "awaiting_approval"


def test_lost_lease_stops_and_writes_no_result(db, engine, caps):
    """The job is reclaimed by another worker while a step runs: the first worker drops that
    step's result, does not complete the job and leaves the request lock to the new owner."""
    q = FakeJobQueue()
    s = sessions(engine)
    taken = {}

    def reclaimed():
        if taken:
            return  # only the first worker is overtaken
        q.advance(301)  # our lease expires...
        q.recover_expired()
        taken["lease"] = q.claim("w2", lease_seconds=300)  # ...and another worker takes the job
        lock = RootLock(s, clock=q.clock)
        assert lock.acquire(rid, "w2/job-1", 300)  # our lock expired at the same moment

    models = Models(hooks={"research": reclaimed})
    rid = submit(db)
    job = enqueue(q, rid)
    report = make_worker(engine, q, models).run_once()
    assert report.action == "lease_lost"
    assert ("complete", job.id) not in q.calls and ("fail", job.id) not in q.calls
    assert q.get(job.id).state == JobState.LEASED  # still owned by w2
    st = task_status(db, rid)
    assert st["research"] == "in_progress" and st["qa"] == "todo"  # result dropped, not marked done
    assert RootLock(s).holder(rid)["owner"] == "w2/job-1"
    # w2 finishes it: the interrupted step is recovered and run again
    w2 = make_worker(engine, q, models, wid="w2")
    w2.root_lock.release(rid, "w2/job-1")
    assert w2.process(taken["lease"]).action == "completed"
    assert task_status(db, rid)["root"] == "review"


def test_heartbeat_thread_keeps_a_long_step_alive(db, engine, caps):
    q = FakeJobQueue()
    beats = threading.Event()

    def slow_step():
        # a long model call: time passes, and the thread must renew the lease. The fake clock moves
        # 50 s (well inside the 300 s lease) only after the thread has renewed it, so a slow machine
        # cannot let the lease expire between renewals.
        def renewals():
            return len([c for c in q.calls if c[0] == "heartbeat"])
        start = renewals()
        for n in range(1, 4):
            q.advance(50)
            if not wait_for(renewals, start + n):
                return
        beats.set()

    models = Models(hooks={"research": slow_step})
    job = enqueue(q, submit(db))
    w = make_worker(engine, q, models, heartbeat_thread=True, lease_seconds=300, heartbeat_s=0.005)
    report = w.run_once()
    assert beats.is_set()
    assert report.action == "completed"
    assert q.get(job.id).state == JobState.SUCCEEDED


def test_second_job_for_a_running_request_waits(db, engine, caps):
    q, models = FakeJobQueue(), Models()
    rid = submit(db)
    enqueue(q, rid)
    lock = RootLock(sessions(engine), clock=q.clock)
    assert lock.acquire(rid, "other-worker/job-9", 300)
    report = make_worker(engine, q, models).run_once()
    assert report.action == "busy"
    assert q.get(report.job_id).state == JobState.QUEUED and models.calls == []
    lock.release(rid, "other-worker/job-9")
    q.advance(31)
    assert make_worker(engine, q, models).run_once().action == "completed"


def test_request_lock_takeover_after_expiry(db, engine):
    q = FakeJobQueue()
    lock = RootLock(sessions(engine), clock=q.clock)
    assert lock.acquire(5, "a", 300)
    assert not lock.acquire(5, "b", 300)
    assert lock.acquire(5, "a", 300)  # renew
    q.advance(301)
    assert lock.acquire(5, "b", 300)
    lock.release(5, "a")  # not the owner: no effect
    assert lock.holder(5)["owner"] == "b"
    lock.release(5, "b")
    assert db.get(Setting, RootLock.key(5)) is None


def test_launcher_enqueues_a_fresh_request_job_each_time(db):
    q = FakeJobQueue()
    launch = make_launcher(q)
    launch(3)
    launch(3)
    jobs = q.jobs()
    assert [j.payload for j in jobs] == [{"root_id": 3}, {"root_id": 3}]
    assert all(j.kind == "request.run" for j in jobs) and jobs[0].idempotency_key != jobs[1].idempotency_key


def test_settings_reject_unknown_pause_policy():
    with pytest.raises(ValueError):
        WorkerSettings(pause_policy="ignore").check()
    with pytest.raises(ValueError):
        WorkerSettings(lease_seconds=30, heartbeat_s=60).check()


def test_runner_is_unchanged_for_the_current_api():
    """runner.py keeps its in-process queue: the worker runtime is additive."""
    assert callable(runner.launch) and callable(runner.run_one) and runner.state() == {"running": None,
                                                                                       "queued": []}


def test_entry_point_refuses_to_start_without_a_queue(monkeypatch, capsys):
    from app.worker_runtime.__main__ import main
    monkeypatch.setenv("WORKER_QUEUE_FACTORY", "")
    with pytest.raises(SystemExit) as e:
        main(["--check"])
    assert "WORKER_QUEUE_FACTORY" in str(e.value)


def test_entry_point_runs_once_with_a_queue_factory(monkeypatch, capsys):
    import types
    import sys
    mod = types.ModuleType("fake_queue_mod")
    mod.make = lambda: FakeJobQueue()
    monkeypatch.setitem(sys.modules, "fake_queue_mod", mod)
    monkeypatch.setenv("WORKER_QUEUE_FACTORY", "fake_queue_mod:make")
    from app.worker_runtime import __main__ as entry
    monkeypatch.setattr("app.db.SessionLocal", None, raising=False)  # never touch the real database

    class Stub:
        def __init__(self, queue, sessions, cfg, heartbeats=None):
            self.worker_id, self.queue = "stub", queue

        def is_paused(self):
            return False

        def run_once(self):
            return None
    monkeypatch.setattr("app.worker_runtime.worker.Worker", Stub)
    assert entry.main(["--once"]) == 0
    assert "nothing to do" in capsys.readouterr().out

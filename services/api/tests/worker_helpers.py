"""Shared pieces for the worker tests: fake model clients that go through the real spend meter."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.adapters import NonRetryableError
from app.models import Project
from app.orchestrator import Orchestrator
from app.worker_runtime import Worker, WorkerSettings, request_job
from app.worker_runtime.root_lock import RootLock

PRICED_MODEL = "claude-sonnet-5-5"  # $10 per 1M output tokens
MAX_TOKENS = 40_000  # worst-case output -> about $0.40 per call
ACTUAL_COST = 0.35  # what each fake call "really" costs


class FakeModel:
    """Behaves like the live adapters: Meter.guard() before the call, Meter.record() after it.
    Plans research -> QA review. `hooks[step_key]` can run code or raise during a step."""

    name = "fake-live"

    def __init__(self, meter, hooks: dict | None = None, cost: float = ACTUAL_COST):
        self.meter = meter
        self.hooks = hooks or {}
        self.cost = cost
        self.calls: list[str] = []

    def _call(self, what: str) -> None:
        self.meter.guard(PRICED_MODEL, 3000, MAX_TOKENS)
        self.calls.append(what)
        hook = self.hooks.get(what)
        if hook is not None:
            hook()
        self.meter.record(what, "anthropic", PRICED_MODEL, {"input_tokens": 1000, "output_tokens": 1000},
                          cost=self.cost)

    def plan(self, request, agents):
        self._call("plan")
        return [{"key": "research", "agent": "research", "title": "Research", "depends_on": []},
                {"key": "qa", "agent": "qa", "title": "Review", "depends_on": ["research"],
                 "kind": "review", "reviews": "research"}]

    def execute(self, agent, task, context):
        self._call(task["step_key"])
        return {"summary": f"done {task['step_key']}", "body": "result"}

    def review(self, agent, task, work):
        self._call(task["step_key"])
        return {"verdict": "PASS", "issues": []}


class Models:
    """adapter_factory for the worker that remembers every FakeModel it built."""

    def __init__(self, **kw):
        self.kw = kw
        self.built: list[FakeModel] = []

    def __call__(self, meter):
        m = FakeModel(meter, **self.kw)
        self.built.append(m)
        return m

    @property
    def calls(self) -> list[str]:
        return [c for m in self.built for c in m.calls]


class NoCallAdapter:
    def plan(self, *a):
        raise NonRetryableError("no model call expected here")

    execute = review = plan


def wait_for(count, target: int, timeout_s: float = 20.0) -> bool:
    """Wait (real time) until count() reaches target. For tests that move a fake clock while a
    background thread works: move the clock only after the thread has caught up, never on a timer."""
    import time
    deadline = time.monotonic() + timeout_s
    while count() < target:
        if time.monotonic() > deadline:
            return False
        time.sleep(0.005)
    return True


def sessions(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


def submit(db, text: str = "Write a short risk checklist", project_key: str = "os") -> int:
    project = db.scalar(select(Project).where(Project.key == project_key))
    root = Orchestrator(db, adapter=NoCallAdapter(), launcher=lambda _rid: None).submit_request(project, text)
    return root.id


def make_worker(engine, queue, models, wid: str = "w1", heartbeat_thread: bool = False, **cfg) -> Worker:
    settings = WorkerSettings(id=wid, poll_s=0.01, **cfg)
    return Worker(queue, sessions(engine), settings, adapter_factory=models,
                  root_lock=RootLock(sessions(engine), clock=queue.clock), heartbeat_thread=heartbeat_thread)


def enqueue(queue, root_id: int, **kw):
    return queue.enqueue(request_job(root_id, **kw))

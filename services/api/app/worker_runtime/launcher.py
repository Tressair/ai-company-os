"""Turning "run this request" into a queue job (for the integration PR to pass as Orchestrator's launcher).

    Orchestrator(db, launcher=make_launcher(queue))

Every launch gets a fresh idempotency key: a request that was already run must be able to run again
later (after an approval, a resume or unpausing). A duplicate job is harmless: the request lock
lets only one worker run a request at a time, and running a request that has nothing left to do
finishes at once without any model call.

The one exception is the founder's Start (Bridge, section C): its job is added inside the Start
transaction (`launch.enqueue_in`) with the key `request.run:{root}:start:{revision}`, so the
approval and the job are saved together and a repeated Start can never add a second job.
"""
from __future__ import annotations

import uuid
from typing import Callable

from ..job_contract import JobQueue, JobSpec
from .worker import REQUEST_RUN

DEFAULT_MAX_ATTEMPTS = 5  # crashes, pauses (policy "requeue") and "busy" retries each use one


def request_job(root_id: int, max_attempts: int = DEFAULT_MAX_ATTEMPTS, plan_revision: int | None = None,
                approval_id: int | None = None) -> JobSpec:
    payload = {"root_id": int(root_id)}
    if plan_revision is not None:
        payload["plan_revision"] = int(plan_revision)
    if approval_id is not None:
        payload["approval_id"] = int(approval_id)
    return JobSpec(kind=REQUEST_RUN, idempotency_key=f"{REQUEST_RUN}:{root_id}:{uuid.uuid4().hex}",
                   payload=payload, max_attempts=max_attempts)


def start_job(root_id: int, plan_revision: int, approval_id: int | None = None,
              max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> JobSpec:
    """The job of the founder's Start of one plan revision: one per (request, revision). It carries the
    revision and the approval it runs under; the worker checks both before it runs anything."""
    payload = {"root_id": int(root_id), "plan_revision": int(plan_revision)}
    if approval_id is not None:
        payload["approval_id"] = int(approval_id)
    return JobSpec(kind=REQUEST_RUN, idempotency_key=f"{REQUEST_RUN}:{root_id}:start:{int(plan_revision)}",
                   payload=payload, max_attempts=max_attempts)


def make_launcher(queue: JobQueue, max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> Callable[[int], None]:
    def launch(root_id: int) -> None:
        queue.enqueue(request_job(root_id, max_attempts))
    if hasattr(queue, "enqueue_in"):
        def enqueue_in(session, root_id: int, plan_revision: int, approval_id: int | None = None) -> None:
            queue.enqueue_in(session, start_job(root_id, plan_revision, approval_id, max_attempts))
        launch.enqueue_in = enqueue_in  # type: ignore[attr-defined]
    return launch

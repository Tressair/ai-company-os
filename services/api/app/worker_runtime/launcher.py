"""Turning "run this request" into a queue job (for the integration PR to pass as Orchestrator's launcher).

    Orchestrator(db, launcher=make_launcher(queue))

Every launch gets a fresh idempotency key: a request that was already run must be able to run again
later (after an approval, a resume or unpausing). A duplicate job is harmless: the request lock
lets only one worker run a request at a time, and running a request that has nothing left to do
finishes at once without any model call.
"""
from __future__ import annotations

import uuid
from typing import Callable

from ..job_contract import JobQueue, JobSpec
from .worker import REQUEST_RUN

DEFAULT_MAX_ATTEMPTS = 5  # crashes, pauses (policy "requeue") and "busy" retries each use one


def request_job(root_id: int, max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> JobSpec:
    return JobSpec(kind=REQUEST_RUN, idempotency_key=f"{REQUEST_RUN}:{root_id}:{uuid.uuid4().hex}",
                   payload={"root_id": int(root_id)}, max_attempts=max_attempts)


def make_launcher(queue: JobQueue, max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> Callable[[int], None]:
    def launch(root_id: int) -> None:
        queue.enqueue(request_job(root_id, max_attempts))
    return launch

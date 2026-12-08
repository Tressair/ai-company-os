"""Worker settings, read from environment variables starting with WORKER_ (or the project .env).

Kept separate from app/config.py so the worker lane does not change the shared settings file.
"""
import os
import socket

from pydantic_settings import BaseSettings, SettingsConfigDict

from ..config import PROJECT_ROOT

PAUSE_POLICIES = ("requeue", "cancel")


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(PROJECT_ROOT / ".env"), env_prefix="WORKER_", extra="ignore")

    # Name shown in leases and the audit log; default: host name + process id.
    id: str = ""
    # Job kinds this worker runs: request.run (agents) and the $0 maintenance jobs in system_jobs.py.
    kinds: str = ("request.run,brain.sync,report.daily,review.followup,lessons.weekly,backup.restore_test,"
                  "shopify.refresh,n8n.refresh,tressair.weekly")
    # A lease lasts this long; the worker renews it every heartbeat_s seconds (0 = a third of the lease).
    lease_seconds: int = 300
    heartbeat_s: float = 0.0
    # Seconds between queue checks when there is nothing to do (or while the system is paused).
    poll_s: float = 5.0
    # What happens to a running job when the founder switches the pause on. In every case the step
    # that is already running finishes first and no new step or model call starts (app/control.py).
    #   requeue: the job goes back to the queue and is tried again after pause_retry_s (uses one attempt)
    #   cancel:  the job is cancelled; unpausing starts the request again through a new job
    pause_policy: str = "requeue"
    pause_retry_s: int = 300
    # Another worker is already running the same request: try this job again after busy_retry_s.
    busy_retry_s: int = 30
    # Same safety limit as Orchestrator.run.
    max_steps: int = 200
    # "module:function" returning a JobQueue (the PostgreSQL queue from lane 1, wired in the
    # integration PR). Called with no arguments.
    queue_factory: str = "app.job_queue:default_queue"

    def worker_id(self) -> str:
        return self.id or f"{socket.gethostname()}-{os.getpid()}"

    def kind_list(self) -> list[str]:
        return [k.strip() for k in self.kinds.split(",") if k.strip()]

    def heartbeat_every(self) -> float:
        return self.heartbeat_s if self.heartbeat_s > 0 else max(1.0, self.lease_seconds / 3)

    def check(self) -> None:
        if self.pause_policy not in PAUSE_POLICIES:
            raise ValueError(f"WORKER_PAUSE_POLICY must be one of {PAUSE_POLICIES}, not {self.pause_policy!r}")
        if self.lease_seconds < 10:
            raise ValueError("WORKER_LEASE_SECONDS must be at least 10")
        if self.heartbeat_every() >= self.lease_seconds:
            raise ValueError("WORKER_HEARTBEAT_S must be shorter than the lease")

"""What a run does and when: load, faults, schedules and limits. `full` = the real 24 hours; `dry` = the same
script compressed into about an hour, to check the tooling before the long run."""
from __future__ import annotations

from dataclasses import dataclass, field

HOUR = 3600


@dataclass(frozen=True)
class Variant:
    name: str
    text: str
    expect_root: str        # root task status at the end
    expect_job: str         # state of the request's first job at the end
    note: str = ""


# Each variant has a known end state, so the checker can tell a wrong outcome from a right one.
VARIANTS: tuple[Variant, ...] = (
    Variant("plain", "Write a short risk checklist for the status page", "review", "succeeded"),
    Variant("strategy", "Draft a market strategy note for the status page", "review", "succeeded"),
    Variant("qa-rework", "Write a short checklist [mock:qa-fail-once]", "review", "succeeded", "one QA rework"),
    Variant("step-retry", "Write a short checklist [mock:error-once:developer]", "review", "succeeded",
            "one in-run step retry"),
    Variant("plain-2", "Write a short onboarding checklist", "review", "succeeded"),
    Variant("approval", "Build and deploy a status page", "approval", "succeeded",
            "waits for the founder; the driver approves or rejects it later"),
    Variant("permanent-error", "Write a short checklist [mock:error:research]", "blocked", "failed",
            "non-retryable: job fails with one attempt"),
    Variant("payment", "Write a short checklist [mock:payment]", "blocked", "failed", "policy refuses payment"),
)

# Submitted shortly before a worker kill, so the kill lands inside a running step.
KILL_TARGET = Variant("kill-target", "Write a short checklist [mock:slow:{slow}]", "review", "succeeded",
                      "slow steps; a worker is killed while it runs one")


@dataclass(frozen=True)
class Fault:
    at_s: int
    name: str               # kill_worker | restart_api | kill_scheduler | pause | start_extra | stop_extra |
                            # db_restart | emergency_stop | approvals
    down_s: int = 0         # how long the process stays down / the pause lasts
    target: str = ""        # worker id for kill_worker


@dataclass(frozen=True)
class TestSchedule:
    key: str
    cron: str
    policy: str
    kind: str = "report.daily"


@dataclass(frozen=True)
class Profile:
    name: str
    duration_s: int
    submit_every_s: int
    idle: tuple[int, int]                 # no submissions in [start, end)
    drain_s: int                          # after duration: no new load, faults stop, wait for the queue
    faults: tuple[Fault, ...]
    schedules: tuple[TestSchedule, ...]
    brain_sync: bool                      # switch on brain-sync-nightly in the test database
    worker_env: dict = field(default_factory=dict)
    health_args: tuple[str, ...] = ()
    health_every_s: int = 300
    sample_every_s: int = 60
    scheduler_interval_s: int = 60
    kill_slow_s: int = 60                 # per-step time of the kill-target request
    alert_clear_s: int = 600              # an alert must clear this long after its fault window ends
    pickup_p95_s: int = 15
    rss_growth_mb: int = 50
    abort_db_mb: int = 2048
    abort_crashes_10min: int = 5

    @property
    def lease_s(self) -> int:
        return int(self.worker_env.get("WORKER_LEASE_SECONDS", 300))

    @property
    def poll_s(self) -> float:
        return float(self.worker_env.get("WORKER_POLL_S", 5))

    @property
    def recovery_s(self) -> float:
        """R1: a killed worker's job must be leased again within this long after the kill."""
        return self.lease_s + 2 * self.poll_s + 60


FULL = Profile(
    name="full", duration_s=24 * HOUR, submit_every_s=900, idle=(12 * HOUR, 16 * HOUR), drain_s=1800,
    faults=(
        Fault(1 * HOUR, "kill_worker", down_s=300, target="w1"),
        Fault(3 * HOUR, "restart_api"),
        Fault(4 * HOUR, "kill_scheduler", down_s=70 * 60),
        Fault(5 * HOUR, "approvals"),
        Fault(6 * HOUR, "pause", down_s=30 * 60),
        Fault(8 * HOUR, "start_extra"),
        Fault(10 * HOUR, "stop_extra"),
        Fault(11 * HOUR, "approvals"),
        Fault(14 * HOUR, "kill_worker", down_s=300, target="w1"),   # inside the idle window
        Fault(17 * HOUR, "approvals"),
        Fault(18 * HOUR, "db_restart", down_s=30),
        Fault(20 * HOUR, "emergency_stop", down_s=600),
        Fault(23 * HOUR, "approvals"),
    ),
    schedules=(TestSchedule("rt-hourly-runonce", "5 * * * *", "run_once"),
               TestSchedule("rt-hourly-skip", "35 * * * *", "skip")),
    brain_sync=True,
    worker_env={"WORKER_LEASE_SECONDS": "300", "WORKER_POLL_S": "5"},
)

DRY = Profile(
    name="dry", duration_s=HOUR, submit_every_s=40, idle=(1800, 2400), drain_s=240,
    faults=(
        Fault(150, "kill_worker", down_s=60, target="w1"),
        Fault(450, "restart_api"),
        Fault(600, "kill_scheduler", down_s=330),
        Fault(750, "approvals"),
        Fault(1000, "pause", down_s=240),
        Fault(1200, "start_extra"),
        Fault(1500, "stop_extra"),
        Fault(1650, "approvals"),
        Fault(2100, "kill_worker", down_s=60, target="w1"),
        Fault(2550, "approvals"),
        Fault(2700, "db_restart", down_s=10),
        Fault(3000, "emergency_stop", down_s=90),
        Fault(3450, "approvals"),
    ),
    schedules=(TestSchedule("rt-minute-runonce", "* * * * *", "run_once"),
               TestSchedule("rt-minute-skip", "* * * * *", "skip")),
    brain_sync=False,
    worker_env={"WORKER_LEASE_SECONDS": "30", "WORKER_POLL_S": "2"},
    health_args=("--worker-stale-s", "45", "--worker-gone-s", "90", "--queue-max-age-s", "120"),
    health_every_s=30, sample_every_s=10, scheduler_interval_s=15, kill_slow_s=8, alert_clear_s=90,
)

PROFILES = {"full": FULL, "dry": DRY}

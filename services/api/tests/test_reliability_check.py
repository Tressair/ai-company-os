"""The 24-hour reliability test's checker: the pure evaluation functions (app/reliability/check.py)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.reliability.check import (Window, check_alerts, check_schedule, fault_windows, rss_growth,
                                   tracebacks)
from app.reliability.driver import Unsafe, check_safe, child_env
from app.reliability.profiles import DRY, FULL, VARIANTS

UTC = timezone.utc
T0 = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)   # 01:00 in Europe/Rome


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def hourly(minute: int, start_h: int, end_h: int, skip: set[int] = frozenset()):
    """Jobs for an hourly cron at `minute` past each Rome hour (Rome = UTC+1 in December)."""
    return [{"occurrence": T0.replace(hour=h, minute=minute), "catch_up": False}
            for h in range(start_h, end_h) if h not in skip]


# ---- scheduler coverage ----

def test_complete_schedule_passes():
    jobs = hourly(5, 0, 10)
    assert check_schedule("5 * * * *", "Europe/Rome", "run_once", jobs, [], [], at(0), at(600), 60) == []


def test_missing_occurrence_is_reported():
    jobs = hourly(5, 0, 10, skip={4})
    probs = check_schedule("5 * * * *", "Europe/Rome", "run_once", jobs, [], [], at(0), at(600), 60)
    assert len(probs) == 1 and "no job for" in probs[0]


def test_run_once_gap_needs_exactly_one_catch_up():
    gap = Window("kill_scheduler", at(4 * 60), at(4 * 60 + 70))      # 04:00-05:10 UTC: misses 04:05 and 05:05?
    jobs = hourly(5, 0, 10, skip={4})
    probs = check_schedule("5 * * * *", "Europe/Rome", "run_once", jobs, [], [gap], at(0), at(600), 60)
    assert any("0 catch-up jobs" in p for p in probs)
    jobs.append({"occurrence": T0.replace(hour=4, minute=5), "catch_up": True})
    assert check_schedule("5 * * * *", "Europe/Rome", "run_once", jobs, [], [gap], at(0), at(600), 60) == []
    jobs.append({"occurrence": T0.replace(hour=3, minute=5) + timedelta(minutes=1), "catch_up": True})
    assert check_schedule("5 * * * *", "Europe/Rome", "run_once", jobs, [], [gap], at(0), at(600), 60)


def test_skip_gap_needs_an_event_and_no_job():
    gap = Window("kill_scheduler", at(4 * 60), at(4 * 60 + 70))
    jobs = hourly(35, 0, 10, skip={4})
    probs = check_schedule("35 * * * *", "Europe/Rome", "skip", jobs, [], [gap], at(0), at(600), 60)
    assert any("missed_skipped" in p for p in probs)
    ok = check_schedule("35 * * * *", "Europe/Rome", "skip", jobs, [gap.end + timedelta(seconds=30)], [gap],
                        at(0), at(600), 60)
    assert ok == []
    jobs.append({"occurrence": T0.replace(hour=4, minute=35), "catch_up": False})
    bad = check_schedule("35 * * * *", "Europe/Rome", "skip", jobs, [gap.end], [gap], at(0), at(600), 60)
    assert any("ran although" in p for p in bad)


def test_short_gap_within_the_grace_period_is_on_time_not_missed():
    # Dry run 6 Dec: scheduler down 11:10:30-11:13:53. The restart tick truncates to 11:13, so 11:11 and 11:12
    # are within the 120 s grace and are enqueued as ordinary late jobs: no catch-up, no skip event expected.
    start = datetime(2026, 12, 6, 11, 0, tzinfo=UTC)
    gap = Window("kill_scheduler", datetime(2026, 12, 6, 11, 10, 30, tzinfo=UTC),
                 datetime(2026, 12, 6, 11, 13, 53, tzinfo=UTC))
    jobs = [{"occurrence": start + timedelta(minutes=m), "catch_up": False} for m in range(1, 30)]
    for policy in ("run_once", "skip"):
        assert check_schedule("* * * * *", "Europe/Rome", policy, jobs, [], [gap], start,
                              start + timedelta(minutes=30), 15) == []


def test_duplicate_and_off_grid_jobs_are_reported():
    jobs = hourly(5, 0, 4) + [{"occurrence": T0.replace(hour=1, minute=5), "catch_up": False},
                             {"occurrence": T0.replace(hour=2, minute=7), "catch_up": False}]
    probs = check_schedule("5 * * * *", "Europe/Rome", "run_once", jobs, [], [], at(0), at(240), 60)
    assert any("2 jobs" in p for p in probs) and any("not a cron time" in p for p in probs)


# ---- fault windows and alerts ----

def test_fault_windows_pair_start_and_end():
    faults = [{"fault": "start", "phase": "end", "at": at(0).isoformat()},
              {"fault": "kill_worker", "phase": "armed", "at": at(1).isoformat()},
              {"fault": "kill_worker", "phase": "start", "at": at(2).isoformat()},
              {"fault": "kill_worker", "phase": "end", "at": at(7).isoformat()},
              {"fault": "pause", "phase": "start", "at": at(10).isoformat()}]
    w = fault_windows(faults)
    assert [(x.name, x.start, x.end) for x in w] == [("kill_worker", at(2), at(7)), ("pause", at(10), at(10))]


def test_alerts_inside_windows_pass_outside_fail():
    windows = [Window("kill_worker", at(10), at(15))]
    health = [{"at": at(14).isoformat(), "alerts": [{"code": "worker.stale", "worker": "w1"}], "exit": 1},
              {"at": at(22).isoformat(), "alerts": [{"code": "worker.stale", "worker": "w1"}], "exit": 1},
              {"at": at(40).isoformat(), "alerts": [{"code": "queue.stuck"}], "exit": 1}]
    probs = check_alerts(health, windows, clear_s=600)
    assert len(probs) == 1 and "queue.stuck" in probs[0]


# ---- memory and logs ----

def test_rss_growth_per_run_resets_on_restart():
    samples = [{"type": "sample", "pids": {"w1": 1}, "rss_mb": {"w1": 70 + i}} for i in range(30)]
    samples += [{"type": "sample", "pids": {"w1": 2}, "rss_mb": {"w1": 60.0}} for _ in range(30)]
    growth, n = rss_growth(samples, "w1")
    assert 15 <= growth <= 25 and n == 30


def test_tracebacks_take_the_time_of_the_last_log_line():
    log = ("2026-12-07 02:00:00,123 ERROR aico.worker: worker loop error\n"
           "Traceback (most recent call last):\n  File x\nValueError: boom\n")
    assert tracebacks(log, utc_offset_s=3600) == [datetime(2026, 12, 7, 1, 0, tzinfo=UTC)]


# ---- safety ----

@pytest.mark.parametrize("name", ["aico", "aico_live", "postgres"])
def test_driver_refuses_non_test_databases(name):
    with pytest.raises(Unsafe):
        check_safe(f"postgresql+psycopg://u:p@127.0.0.1:5433/{name}")


def test_driver_refuses_sqlite_and_accepts_reliability_db():
    with pytest.raises(Unsafe):
        check_safe("sqlite:///./reliability_test.db")
    check_safe("postgresql+psycopg://u:p@127.0.0.1:5433/aico_reliability")


def test_children_always_run_mock_without_keys():
    env = child_env("postgresql+psycopg://u:p@h/aico_reliability")
    assert env["MODEL_MODE"] == "mock" and env["RUN_MODE"] == "queue"
    assert env["ANTHROPIC_API_KEY"] == "" and env["OPENAI_API_KEY"] == ""
    assert "BRAIN_DIR" not in env or env["BRAIN_DIR"] != ""
    env = child_env("postgresql+psycopg://u:p@h/aico_reliability", brain_dir=Path("/runs/x/brain"))
    assert env["BRAIN_DIR"] == str(Path("/runs/x/brain"))  # never the real vault


def test_profiles_are_consistent():
    for p in (FULL, DRY):
        assert sorted(f.at_s for f in p.faults) == [f.at_s for f in p.faults]
        assert all(f.at_s < p.duration_s for f in p.faults)
        kills = [f for f in p.faults if f.name == "kill_worker"]
        assert len(kills) == 2 and any(p.idle[0] <= f.at_s < p.idle[1] for f in kills)
        stale = float(p.health_args[p.health_args.index("--worker-stale-s") + 1]) if p.health_args else 180
        assert all(f.down_s > stale for f in kills)  # long enough for worker.stale to show (H1)
    assert len({v.name for v in VARIANTS}) == len(VARIANTS)

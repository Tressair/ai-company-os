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


# ---- 2026-12-06 dry run 13:56: two checker false alarms ----

def minute_jobs(minutes: range, catch_up: set[int] = frozenset(), skip: set[int] = frozenset()):
    return [{"occurrence": at(m), "catch_up": m in catch_up} for m in minutes if m not in skip]


def test_catch_up_of_the_next_gap_is_not_counted_twice():
    """Scheduler down 13:06:50-13:12:23 (missed 07-09, one catch-up for 09), paused 13:13:30-13:17:30 a minute
    later (its own catch-up for 14). Each gap owns one catch-up; the outage must not also claim 14."""
    outage = Window("kill_scheduler", at(6) + timedelta(seconds=50), at(12) + timedelta(seconds=23))
    pause = Window("pause", at(13) + timedelta(seconds=30), at(17) + timedelta(seconds=30))
    jobs = minute_jobs(range(0, 60), catch_up={9, 14}, skip={7, 8})
    assert check_schedule("* * * * *", "UTC", "run_once", jobs, [], [outage, pause], at(0), at(60), 15) == []


def test_a_second_catch_up_for_the_same_gap_is_still_reported():
    outage = Window("kill_scheduler", at(6) + timedelta(seconds=50), at(12) + timedelta(seconds=23))
    jobs = minute_jobs(range(0, 60), catch_up={8, 9}, skip={7})
    probs = check_schedule("* * * * *", "UTC", "run_once", jobs, [], [outage], at(0), at(60), 15)
    assert any("2 catch-up jobs" in p for p in probs), probs


def test_overlapping_gaps_count_as_one():
    down = Window("kill_scheduler", at(10), at(20))
    paused = Window("pause", at(15), at(25))
    jobs = minute_jobs(range(0, 60), catch_up={22}, skip=set(range(11, 22)))
    assert check_schedule("* * * * *", "UTC", "run_once", jobs, [], [down, paused], at(0), at(60), 15) == []


def worker_samples(pid: int, start_min: float, values: list[float]):
    return [{"type": "sample", "at": (at(start_min) + timedelta(seconds=10 * i)).isoformat(), "pids": {"w1": pid},
             "rss_mb": {"w1": v}} for i, v in enumerate(values)]


def test_rss_baseline_starts_after_the_first_request():
    """A worker restarted in the idle window sits at 75 MB until its first request loads the agent code
    (about 250 MB). That one-off jump is not growth."""
    samples = worker_samples(3, 0, [75.0] * 30 + [249.0] * 60 + [255.0] * 30)
    first_request = at(5)                                    # sample 30
    assert rss_growth(samples, "w1")[0] > 150                # the old reading
    assert rss_growth(samples, "w1", warm_events=[first_request])[0] == 6.0


def test_rss_growth_after_warm_up_is_still_caught():
    samples = worker_samples(4, 0, [75.0] * 10 + [250.0 + i for i in range(110)])
    assert rss_growth(samples, "w1", warm_events=[at(1)])[0] > 50


# ---- 2026-12-06/07 full run: the nightly brain sync's one-off load ----

def test_brain_sync_one_off_load_is_not_growth():
    """Worker at 257 MB; the nightly brain.sync loads its code once (-> 420 MB), then memory stays flat."""
    samples = worker_samples(5, 0, [250.0] * 60 + [257.0] * 60 + [420.4] * 120)   # sync enqueued at sample 120
    sync = at(20)
    assert rss_growth(samples, "w1", warm_events=[at(0)])[0] > 150            # the failing reading
    assert rss_growth(samples, "w1", warm_events=[at(0)], step_events=[sync])[0] == 7.0


def test_growth_after_brain_sync_is_still_caught():
    samples = worker_samples(6, 0, [250.0] * 60 + [420.0 + i for i in range(120)])
    assert rss_growth(samples, "w1", step_events=[at(10)])[0] > 50


def test_shrinking_run_still_reports_its_samples():
    samples = worker_samples(7, 0, [74.6] * 30 + [51.2] * 30)
    assert rss_growth(samples, "w1") == (0.0, 60)

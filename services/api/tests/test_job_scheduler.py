"""Milestone 5 lane 3: scheduler acceptance tests (against in-memory fakes of Lane 1's queue)."""
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app.job_contract import JobState, Schedule, occurrence_key
from app.job_scheduler import DEFAULT_SCHEDULES, Cron, CronError, Scheduler
from fakes_scheduler import FakeClock, FakeCursorStore, FakeQueue, FakeScheduleStore, Pause

UTC = timezone.utc


def nightly(**kw) -> Schedule:
    base = dict(key="brain-sync-nightly", kind="brain.sync", cron="15 3 * * *", tz="Europe/Rome", enabled=True)
    base.update(kw)
    return Schedule(**base)


def make(schedules, queue=None, cursors=None, pause=None, events=None):
    q = queue or FakeQueue()
    c = cursors or FakeCursorStore()
    p = pause or Pause()
    ev = events if events is not None else []
    s = Scheduler(q, FakeScheduleStore(schedules), c, p, lambda a, t, d: ev.append((a, t, d)))
    return s, q, c, p, ev


# 03:15 Europe/Rome in December (CET, UTC+1) is 02:15 UTC.
DEC5_0315_ROME = datetime(2026, 12, 5, 2, 15, tzinfo=UTC)


# ---- acceptance: two schedulers -> one job per occurrence ------------------------------------------

def test_two_schedulers_produce_one_job_per_occurrence():
    q, cursors = FakeQueue(), FakeCursorStore()
    store = FakeScheduleStore([nightly()])
    a = Scheduler(q, store, cursors, Pause())
    b = Scheduler(q, store, FakeCursorStore(), Pause())  # worst case: B does not even share A's cursor
    start = DEC5_0315_ROME - timedelta(minutes=5)
    a.tick(start)
    b.tick(start)
    for minute in range(10):  # both tick every minute across the firing time
        t = start + timedelta(minutes=minute + 1)
        a.tick(t)
        b.tick(t)
    assert len(q.jobs) == 1
    job = q.jobs[1]
    assert job.idempotency_key == occurrence_key("brain-sync-nightly", DEC5_0315_ROME)
    assert job.due_at == DEC5_0315_ROME
    assert job.payload["schedule_key"] == "brain-sync-nightly" and job.payload["catch_up"] is False
    assert q.enqueue_calls >= 2  # both really tried


def test_two_schedulers_in_parallel_threads_one_job():
    q, cursors = FakeQueue(), FakeCursorStore()
    store = FakeScheduleStore([nightly(cron="* * * * *")])
    scheds = [Scheduler(q, store, cursors, Pause()) for _ in range(2)]
    t0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    for s in scheds:
        s.tick(t0)
    threads = [threading.Thread(target=s.tick, args=(t0 + timedelta(minutes=1),)) for s in scheds]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert [j.idempotency_key for j in q.jobs.values()] == [occurrence_key("brain-sync-nightly",
                                                                           t0 + timedelta(minutes=1))]


def test_three_occurrences_three_jobs_and_succeeded_job_not_redone():
    s, q, _, _, _ = make([nightly()])
    t = DEC5_0315_ROME - timedelta(minutes=1)
    s.tick(t)
    for day in range(3):
        s.tick(DEC5_0315_ROME + timedelta(days=day))
    assert len(q.jobs) == 3
    lease = q.claim("w1")
    q.complete(lease)
    # a second scheduler re-evaluating the same window gets the existing (succeeded) job back
    s2 = Scheduler(q, FakeScheduleStore([nightly()]), FakeCursorStore(), Pause())
    s2.cursors.set_cursor("brain-sync-nightly", t)
    r = s2.tick(DEC5_0315_ROME)
    assert len(q.jobs) == 3
    assert q.jobs[1].state == JobState.SUCCEEDED
    assert r.enqueued[0].state == JobState.SUCCEEDED


# ---- acceptance: restart missed-run behaviour -------------------------------------------------------

def test_restart_run_once_enqueues_a_single_catch_up_job():
    s, q, cursors, _, ev = make([nightly(missed_run_policy="run_once")])
    s.tick(DEC5_0315_ROME - timedelta(hours=1))  # scheduler running on Dec 5 at 02:15 Rome
    # ... then down for 3 days; restarts on Dec 8 at 12:00 UTC (4 nightly runs missed: Dec 5, 6, 7, 8)
    restart = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    fresh = Scheduler(q, s.schedules, cursors, Pause(), lambda a, t, d: ev.append((a, t, d)))
    r = fresh.tick(restart)
    assert len(q.jobs) == 1
    job = q.jobs[1]
    latest_missed = datetime(2026, 12, 8, 2, 15, tzinfo=UTC)
    assert job.idempotency_key == occurrence_key("brain-sync-nightly", latest_missed)
    assert job.payload["catch_up"] is True and job.payload["missed_occurrences"] == 4
    assert ("schedule.catch_up", "brain-sync-nightly") in [(a, t) for a, t, _ in ev]
    # a second instance restarting at the same time does not add another catch-up job
    other = Scheduler(q, s.schedules, FakeCursorStore(), Pause())
    other.cursors.set_cursor("brain-sync-nightly", DEC5_0315_ROME - timedelta(hours=1))
    other.tick(restart + timedelta(minutes=1))
    assert len(q.jobs) == 1
    # and the next tick enqueues nothing more
    assert fresh.tick(restart + timedelta(minutes=2)).enqueued == []
    assert r.skipped_missed == {}


def test_restart_skip_enqueues_nothing_and_records_it():
    s, q, cursors, _, ev = make([nightly(missed_run_policy="skip")])
    s.tick(DEC5_0315_ROME - timedelta(hours=1))
    r = s.tick(datetime(2026, 12, 8, 12, 0, tzinfo=UTC))
    assert q.jobs == {}
    assert r.skipped_missed == {"brain-sync-nightly": 4}
    assert [a for a, _, _ in ev] == ["schedule.missed_skipped"]
    # normal operation resumes: the next occurrence runs on time
    s.tick(datetime(2026, 12, 9, 2, 14, tzinfo=UTC))
    s.tick(datetime(2026, 12, 9, 2, 15, tzinfo=UTC))
    assert len(q.jobs) == 1 and q.jobs[1].payload["catch_up"] is False


def test_short_restart_within_grace_is_on_time_not_a_catch_up():
    s, q, _, _, _ = make([nightly(missed_run_policy="skip")])
    s.tick(DEC5_0315_ROME - timedelta(minutes=3))
    s.tick(DEC5_0315_ROME + timedelta(minutes=1))  # one tick lost; still within the 120 s grace
    assert len(q.jobs) == 1 and q.jobs[1].payload["catch_up"] is False


def test_first_start_does_not_backfill():
    s, q, cursors, _, _ = make([nightly(cron="* * * * *")])
    s.tick(datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
    assert q.jobs == {} and cursors.cursors["brain-sync-nightly"] == datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


# ---- acceptance: pause blocks enqueue ---------------------------------------------------------------

def test_pause_blocks_enqueue_and_unpause_follows_missed_policy():
    pause = Pause()
    s, q, cursors, _, _ = make([nightly(cron="* * * * *", missed_run_policy="run_once")], pause=pause)
    t0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    s.tick(t0)
    pause.paused = True
    for m in range(1, 30):
        r = s.tick(t0 + timedelta(minutes=m))
        assert r.paused and r.enqueued == []
    assert q.jobs == {} and q.enqueue_calls == 0
    assert cursors.cursors["brain-sync-nightly"] == t0  # cursor frozen while paused
    pause.paused = False
    r = s.tick(t0 + timedelta(minutes=30))
    # one catch-up for the paused half hour (run_once) plus the occurrences still within the grace window
    flags = [j.payload["catch_up"] for j in r.enqueued]
    assert flags[0] is True and flags.count(True) == 1 and len(flags) == 1 + 3


def test_pause_is_read_on_every_tick():
    calls = []

    def paused():
        calls.append(1)
        return True
    s = Scheduler(FakeQueue(), FakeScheduleStore([nightly()]), FakeCursorStore(), paused)
    s.tick(DEC5_0315_ROME)
    s.tick(DEC5_0315_ROME + timedelta(minutes=1))
    assert len(calls) == 2


# ---- acceptance: disabled schedules never fire -----------------------------------------------------

def test_disabled_schedules_never_fire():
    s, q, _, _, _ = make([nightly(enabled=False, cron="* * * * *")])
    t0 = datetime(2026, 12, 5, 0, 0, tzinfo=UTC)
    for m in range(0, 60 * 24 * 3, 7):
        s.tick(t0 + timedelta(minutes=m))
    assert q.jobs == {} and q.enqueue_calls == 0


def test_enabling_later_does_not_backfill_the_disabled_time():
    store = FakeScheduleStore([nightly(enabled=False, missed_run_policy="run_once")])
    q, cursors = FakeQueue(), FakeCursorStore()
    s = Scheduler(q, store, cursors, Pause())
    s.tick(datetime(2026, 12, 1, 12, 0, tzinfo=UTC))
    s.tick(datetime(2026, 12, 5, 12, 0, tzinfo=UTC))  # 4 nights passed while disabled
    store.set_enabled("brain-sync-nightly", True)
    s.tick(datetime(2026, 12, 5, 12, 1, tzinfo=UTC))
    assert q.jobs == {}


def test_all_default_schedules_ship_disabled_and_valid():
    keys = {s.key for s in DEFAULT_SCHEDULES}
    assert {"brain-sync-nightly", "daily-report"} <= keys
    for s in DEFAULT_SCHEDULES:
        assert s.enabled is False
        assert s.missed_run_policy in ("run_once", "skip")
        Cron.parse(s.cron)
    s, q, _, _, _ = make(list(DEFAULT_SCHEDULES))
    t0 = datetime(2026, 12, 5, 0, 0, tzinfo=UTC)
    for h in range(0, 24 * 7):
        s.tick(t0 + timedelta(hours=h))
    assert q.jobs == {}


# ---- robustness -------------------------------------------------------------------------------------

def test_bad_schedule_does_not_stop_the_others():
    bad = nightly(key="bad", cron="61 * * * *")
    weird = nightly(key="weird", missed_run_policy="always")
    good = nightly(key="good", cron="* * * * *")
    s, q, _, _, ev = make([bad, weird, good])
    t0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    s.tick(t0)
    r = s.tick(t0 + timedelta(minutes=1))
    assert set(r.errors) == {"bad", "weird"}
    assert [j.payload["schedule_key"] for j in q.jobs.values()] == ["good"]
    assert ("schedule.invalid", "bad") in [(a, t) for a, t, _ in ev]


def test_schedule_payload_is_passed_on():
    s, q, _, _, _ = make([nightly(cron="* * * * *", kind="request.run", payload={"root_id": 7})])
    t0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    s.tick(t0)
    s.tick(t0 + timedelta(minutes=1))
    assert q.jobs[1].kind == "request.run" and q.jobs[1].payload["root_id"] == 7


def test_lookback_is_bounded():
    s, q, cursors, _, _ = make([nightly(cron="* * * * *", missed_run_policy="run_once")])
    s.max_lookback = timedelta(days=2)
    cursors.set_cursor("brain-sync-nightly", datetime(2025, 1, 1, tzinfo=UTC))
    r = s.tick(datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
    assert [j.payload["catch_up"] for j in r.enqueued].count(True) == 1
    assert r.enqueued[0].payload["missed_occurrences"] <= 2 * 24 * 60


def test_clock_jitter_seconds_are_ignored():
    clock = FakeClock(datetime(2026, 12, 5, 10, 0, 37, tzinfo=UTC))
    s, q, _, _, _ = make([nightly(cron="* * * * *")])
    s.tick(clock())
    s.tick(clock.advance(seconds=61))
    assert [j.due_at for j in q.jobs.values()] == [datetime(2026, 12, 5, 10, 1, tzinfo=UTC)]


# ---- cron evaluation --------------------------------------------------------------------------------

def occ(expr, tz, a, b):
    return list(Cron.parse(expr).occurrences(tz, a, b))


def test_cron_evaluated_in_the_schedule_timezone_across_dst():
    # 03:15 Rome is 01:15 UTC in summer (CEST) and 02:15 UTC in winter (CET)
    summer = occ("15 3 * * *", "Europe/Rome", datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 7, 2, tzinfo=UTC))
    winter = occ("15 3 * * *", "Europe/Rome", datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 2, tzinfo=UTC))
    assert summer == [datetime(2026, 7, 1, 1, 15, tzinfo=UTC)]
    assert winter == [datetime(2026, 12, 1, 2, 15, tzinfo=UTC)]


def test_cron_spring_forward_gap_is_skipped_and_autumn_repeat_fires_once():
    # Europe/Rome 2026: clocks jump 02:00 -> 03:00 on 29 March, and 03:00 -> 02:00 on 25 October
    spring = occ("30 2 * * *", "Europe/Rome", datetime(2026, 3, 28, tzinfo=UTC), datetime(2026, 3, 31, tzinfo=UTC))
    assert [d.day for d in spring] == [28, 30]
    autumn = occ("30 2 * * *", "Europe/Rome", datetime(2026, 10, 24, 12, tzinfo=UTC),
                 datetime(2026, 10, 25, 12, tzinfo=UTC))
    assert autumn == [datetime(2026, 10, 25, 0, 30, tzinfo=UTC)]


def test_cron_fields():
    c = Cron.parse("*/15 9-17 * jan-mar mon-fri")
    assert c.minutes == {0, 15, 30, 45} and c.hours == set(range(9, 18))
    assert c.months == {1, 2, 3} and c.weekdays == {1, 2, 3, 4, 5}
    assert Cron.parse("0 0 * * 7").weekdays == {0}
    assert Cron.parse("5/20 * * * *").minutes == {5, 25, 45}
    assert Cron.parse("0,30 * * * *").minutes == {0, 30}
    # day-of-month OR day-of-week when both are restricted (classic cron)
    both = occ("0 12 1 * mon", "UTC", datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 6, 30, tzinfo=UTC))
    assert [d.day for d in both] == [1, 8, 15, 22, 29]  # 1 June 2026 is a Monday; first-of-month 1st
    either = occ("0 12 15 * fri", "UTC", datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 6, 30, tzinfo=UTC))
    assert [d.day for d in either] == [5, 12, 15, 19, 26]
    first = occ("0 12 1 * *", "UTC", datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 8, 1, tzinfo=UTC))
    assert [d.month for d in first] == [5, 6, 7]


@pytest.mark.parametrize("expr", ["", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *", "* * 0 * *",
                                  "* * * 13 *", "* * * * 8", "*/0 * * * *", "5-1 * * * *", "a * * * *", ",1 * * * *"])
def test_cron_rejects_bad_expressions(expr):
    with pytest.raises(CronError):
        Cron.parse(expr)


def test_cron_requires_aware_datetimes():
    with pytest.raises(ValueError):
        list(Cron.parse("* * * * *").occurrences("UTC", datetime(2026, 1, 1), datetime(2026, 1, 2)))


# ---- last run: what the Operations page shows in its "Last" column ----------------------------------

class RecordingScheduleStore(FakeScheduleStore):
    def __init__(self, schedules):
        super().__init__(schedules)
        self.marked: list[tuple[str, datetime]] = []

    def mark_run(self, key: str, due_at: datetime) -> None:
        self.marked.append((key, due_at))


def test_enqueued_occurrences_are_recorded_as_last_run():
    store = RecordingScheduleStore([nightly(missed_run_policy="run_once")])
    s = Scheduler(FakeQueue(), store, FakeCursorStore(), Pause())
    s.tick(DEC5_0315_ROME - timedelta(minutes=1))
    s.tick(DEC5_0315_ROME)                                   # on time
    assert store.marked == [("brain-sync-nightly", DEC5_0315_ROME)]
    restart = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)       # down for days: one catch-up job
    s.tick(restart)
    assert store.marked[-1] == ("brain-sync-nightly", datetime(2026, 12, 8, 2, 15, tzinfo=UTC))
    assert len(store.marked) == 2


def test_skipped_missed_occurrences_are_not_recorded_as_last_run():
    store = RecordingScheduleStore([nightly(missed_run_policy="skip")])
    s = Scheduler(FakeQueue(), store, FakeCursorStore(), Pause())
    s.tick(DEC5_0315_ROME - timedelta(minutes=1))
    s.tick(datetime(2026, 12, 8, 12, 0, tzinfo=UTC))
    assert store.marked == []

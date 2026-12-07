"""Plan step C3: the watchdog repairs broken parts and escalates only when repairs do not work."""
from datetime import datetime, timedelta, timezone

import pytest

from app import watchdog
from app.watchdog import Observation, plan_repairs, run_once

HEALTHY = dict(db_ok=True, api_ok=True, running={"api": True, "worker": True, "scheduler": True})


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


class FakeActions:
    def __init__(self, observations, fail=()):
        self.observations = list(observations)
        self.fail = set(fail)
        self.repairs, self.notes = [], []

    def observe(self):
        return self.observations.pop(0) if len(self.observations) > 1 else self.observations[0]

    def repair(self, component):
        if component in self.fail:
            raise RuntimeError("schtasks: access denied")
        self.repairs.append(component)

    def notify(self, title, text):
        self.notes.append((title, text))


class MemStore:
    def __init__(self):
        self.history, self.events = {}, []

    def load(self):
        return dict(self.history)

    def save(self, history):
        self.history = history

    def audit(self, action, details):
        self.events.append((action, details["component"]))


def obs(**kw):
    base = {**HEALTHY, "running": dict(HEALTHY["running"])}
    base["running"].update(kw.pop("running", {}))
    return Observation(**{**base, **kw})


def test_healthy_stack_needs_nothing():
    a, st = FakeActions([obs()]), MemStore()
    r = run_once(a, st, now=Clock())
    assert r.ok and a.repairs == [] and a.notes == [] and st.events == []


@pytest.mark.parametrize("o, expected", [
    (obs(db_ok=False, api_ok=False), ["postgres", "api"]),
    (obs(running={"scheduler": False}), ["scheduler"]),
    (obs(running={"worker": False}), ["worker"]),
    (obs(alerts=[{"code": "worker.stale"}]), ["worker"]),
    (obs(alerts=[{"code": "job.held_too_long"}]), ["worker"]),
    (obs(alerts=[{"code": "queue.backlog"}]), []),  # not something a restart fixes
    (obs(api_ok=None, running={"api": False}), ["api"]),
])
def test_plan_repairs(o, expected):
    assert [r.component for r in plan_repairs(o)] == expected


def test_repair_is_done_audited_and_silent_when_it_works():
    a, st = FakeActions([obs(running={"worker": False}), obs()]), MemStore()
    r = run_once(a, st, now=Clock())
    assert a.repairs == ["worker"] and a.notes == []
    assert st.events == [("watchdog.repaired", "worker")]
    assert len(st.history["worker"]["repairs"]) == 1 and not r.escalated


def test_failed_repair_notifies_the_founder():
    a, st = FakeActions([obs(running={"api": False})], fail={"api"}), MemStore()
    r = run_once(a, st, now=Clock())
    assert r.escalated and "access denied" in r.escalated[0]["reason"]
    assert a.notes and "api" in a.notes[0][1]
    assert ("watchdog.escalated", "api") in st.events


def test_repair_that_does_not_take_is_escalated():
    a, st = FakeActions([obs(running={"scheduler": False})]), MemStore()  # still down after the repair
    r = run_once(a, st, now=Clock())
    assert a.repairs == ["scheduler"] and "still broken" in r.escalated[0]["reason"] and a.notes


def test_repeated_repairs_stop_and_escalate_then_hold_off():
    clock, st = Clock(), MemStore()
    broken = obs(alerts=[{"code": "worker.stale"}])
    for _ in range(watchdog.MAX_REPAIRS):
        a = FakeActions([broken, obs()])
        run_once(a, st, now=clock)
        assert a.repairs == ["worker"] and a.notes == []
        clock.now += timedelta(minutes=5)
    a = FakeActions([broken])
    r = run_once(a, st, now=clock)
    assert a.repairs == [] and "times in the last hour" in r.escalated[0]["reason"] and len(a.notes) == 1
    clock.now += timedelta(minutes=5)
    a = FakeActions([broken])
    r = run_once(a, st, now=clock)  # held off: no repair, no second pop-up
    assert a.repairs == [] and a.notes == [] and r.escalated == []
    clock.now += watchdog.WINDOW + watchdog.HOLD_OFF
    a = FakeActions([broken, obs()])
    run_once(a, st, now=clock)  # an hour later it tries again
    assert a.repairs == ["worker"]


def test_dry_run_changes_nothing():
    a, st = FakeActions([obs(running={"worker": False})]), MemStore()
    r = run_once(a, st, now=Clock(), dry_run=True)
    assert a.repairs == [] and st.history == {} and r.repaired[0]["dry_run"] == "yes"


def test_local_store_survives_a_missing_or_broken_file(tmp_path):
    s = watchdog.LocalStore(tmp_path / "logs" / "w.json", session_factory=None)
    assert s.load() == {}
    s.save({"worker": {"repairs": ["2026-12-07T18:00:00+00:00"]}})
    assert s.load()["worker"]["repairs"]
    (tmp_path / "logs" / "w.json").write_text("{not json")
    assert s.load() == {}


def test_windows_actions_use_task_scheduler_and_docker(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    (tmp_path / "scheduler.pid").write_text("4242")
    calls = []

    class P:
        def __init__(self, rc=0, out=""):
            self.returncode, self.stdout, self.stderr = rc, out, ""

    def run(cmd, **kw):
        calls.append(cmd)
        return P()

    w = watchdog.WindowsActions(session_factory=None, run=run)
    w.repair("worker")
    w.repair("postgres")
    assert calls[0][:3] == ["schtasks", "/End", "/TN"] and calls[1][:3] == ["schtasks", "/Run", "/TN"]
    assert calls[1][3] == "AI Company OS - worker" and calls[2] == ["docker", "restart", "ai-company-postgres"]
    w.notify("t", "<x> & 'y'")
    assert calls[3][0] == "powershell" and "&lt;x&gt; &amp; ''y''" in calls[3][-1]
    w.repair("scheduler")  # a recorded runner pid: its whole process tree is ended first
    assert calls[4] == ["taskkill", "/PID", "4242", "/T", "/F"] and calls[6][:2] == ["schtasks", "/Run"]


# ---- 2026-12-07 on the PC: the repair loop and the too-early re-check ----

@pytest.mark.parametrize("alerts, expected", [
    ([{"code": "worker.stale", "worker": "old-1"}], []),             # replaced worker's leftover entry
    ([{"code": "worker.stale"}, {"code": "job.held_too_long"}], ["worker"]),  # a held job still needs it
    ([{"code": "worker.none"}], ["worker"]),
])
def test_stale_entry_of_a_replaced_worker_needs_no_repair(alerts, expected):
    assert [r.component for r in plan_repairs(obs(alerts=alerts, worker_alive=True))] == expected


def test_stale_worker_with_no_live_worker_is_still_repaired():
    assert [r.component for r in plan_repairs(obs(alerts=[{"code": "worker.stale"}], worker_alive=False))] == ["worker"]


def test_ending_a_worker_does_not_start_a_repair_loop():
    """The watchdog's own repair leaves the old worker stale for 15 min; the next runs must not restart again."""
    clock, st = Clock(), MemStore()
    a = FakeActions([obs(alerts=[{"code": "worker.stale", "worker": "w-1"}], worker_alive=False), obs()])
    run_once(a, st, now=clock)
    assert a.repairs == ["worker"]
    for _ in range(4):  # the next 20 minutes: w-1 still stale, the new worker alive
        clock.now += timedelta(minutes=5)
        a = FakeActions([obs(alerts=[{"code": "worker.stale", "worker": "w-1"}], worker_alive=True)])
        r = run_once(a, st, now=clock)
        assert a.repairs == [] and r.ok and a.notes == []


def test_api_repair_waits_for_the_api_to_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    answers = iter([False] * 5 + [True])
    slept = []

    class P:
        returncode, stdout, stderr = 0, "", ""

    w = watchdog.WindowsActions(session_factory=None, run=lambda cmd, **kw: P(), api_ok=lambda: next(answers),
                                sleep=slept.append)
    w.repair("api")
    assert len(slept) == 5 and sum(slept) == 5 * watchdog.API_POLL_S


def test_api_repair_wait_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    slept = []

    class P:
        returncode, stdout, stderr = 0, "", ""

    w = watchdog.WindowsActions(session_factory=None, run=lambda cmd, **kw: P(), api_ok=lambda: False,
                                sleep=slept.append, api_wait_s=30)
    w.repair("api")  # never answers: gives up after api_wait_s; the re-check then escalates
    assert sum(slept) == 30

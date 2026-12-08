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
        clock.now += watchdog.STARTUP_GRACE  # sooner, the restarted worker counts as still starting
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

    w = watchdog.WindowsActions(session_factory=None, run=run, children=lambda pid: [], sleep=lambda s: None,
                                processes=lambda: [])
    w.repair("worker")
    w.repair("postgres")
    assert calls[0][:3] == ["schtasks", "/End", "/TN"] and calls[1][:3] == ["schtasks", "/Run", "/TN"]
    assert calls[1][3] == "AI Company OS - worker" and calls[2] == ["docker", "ps", "-q"]  # Docker is up: no start
    assert calls[3] == ["docker", "restart", "ai-company-postgres"]
    del calls[2]
    w.notify("t", "<x> & 'y'")
    assert calls[3][0] == "powershell" and "&lt;x&gt; &amp; ''y''" in calls[3][-1]
    w.repair("scheduler")  # a recorded runner pid: its whole process tree is ended first
    assert calls[4] == ["taskkill", "/PID", "4242", "/T", "/F"] and calls[6][:2] == ["schtasks", "/Run"]


# ---- slow starts: a part that is still starting is not restarted again ------------------------------

def test_api_still_starting_is_left_alone():
    clock = Clock()
    a, st = FakeActions([obs(api_ok=False, started={"api": clock.now - timedelta(minutes=4)})]), MemStore()
    r = run_once(a, st, now=clock)
    assert r.ok and a.repairs == [] and a.notes == [] and st.events == []


def test_api_that_never_answers_is_repaired_after_the_grace():
    clock = Clock()
    started = clock.now - watchdog.STARTUP_GRACE - timedelta(seconds=1)
    a, st = FakeActions([obs(api_ok=False, started={"api": started}), obs(api_ok=False)]), MemStore()
    r = run_once(a, st, now=clock)
    assert a.repairs == ["api"]
    # straight after the restart the API cannot answer yet: that is no failed repair
    assert r.escalated == [] and a.notes == []


def test_worker_restarted_by_the_watchdog_gets_the_grace_too():
    clock, st = Clock(), MemStore()
    stale = obs(alerts=[{"code": "worker.stale"}])
    run_once(FakeActions([stale]), st, now=clock)
    clock.now += timedelta(minutes=5)  # next run: the new worker has not beaten yet
    a = FakeActions([stale])
    assert run_once(a, st, now=clock).ok and a.repairs == []
    clock.now += watchdog.STARTUP_GRACE
    a = FakeActions([stale])
    run_once(a, st, now=clock)
    assert a.repairs == ["worker"]


def test_a_stopped_task_is_started_even_right_after_a_start():
    clock = Clock()
    a, st = FakeActions([obs(running={"scheduler": False}, started={"scheduler": clock.now}), obs()]), MemStore()
    run_once(a, st, now=clock)
    assert a.repairs == ["scheduler"]


def test_postgres_has_no_grace():
    clock, st = Clock(), MemStore()
    st.history = {"postgres": {"repairs": [clock.now.isoformat()]}}
    a = FakeActions([obs(db_ok=False), obs()])
    run_once(a, st, now=clock)
    assert a.repairs == ["postgres"]


def test_dry_run_respects_the_grace():
    clock = Clock()
    a = FakeActions([obs(api_ok=False, started={"api": clock.now - timedelta(minutes=1)})])
    r = run_once(a, MemStore(), now=clock, dry_run=True)
    assert r.ok and r.repaired == []


def test_start_times_come_from_the_runner_pid_files(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    (tmp_path / "api.pid").write_text("1")
    started = watchdog.WindowsActions(session_factory=None, children=lambda p: [],
                                      uptime=lambda: timedelta(days=1))._started()
    assert set(started) == {"api"}
    assert abs(datetime.now(timezone.utc) - started["api"]) < timedelta(minutes=1)


# ---- a replaced worker's stale entry: no repair loop -------------------------------------------------

@pytest.mark.parametrize("alerts, expected", [
    ([{"code": "worker.stale", "worker": "old-1"}], []),
    ([{"code": "worker.stale"}, {"code": "job.held_too_long"}], ["worker"]),
    ([{"code": "worker.none"}], ["worker"]),
])
def test_stale_entry_of_a_replaced_worker_needs_no_repair(alerts, expected):
    assert [r.component for r in plan_repairs(obs(alerts=alerts, worker_alive=True))] == expected


def test_stale_worker_with_no_live_worker_is_still_repaired():
    assert [r.component for r in plan_repairs(obs(alerts=[{"code": "worker.stale"}], worker_alive=False))] == ["worker"]


def test_ending_a_worker_does_not_start_a_repair_loop():
    # the old worker's entry stays stale for 15 min (until health lists it as gone), longer than the grace
    clock, st = Clock(), MemStore()
    a = FakeActions([obs(alerts=[{"code": "worker.stale", "worker": "w-1"}], worker_alive=False), obs()])
    run_once(a, st, now=clock)
    assert a.repairs == ["worker"]
    for _ in range(4):
        clock.now += timedelta(minutes=5)
        a = FakeActions([obs(alerts=[{"code": "worker.stale", "worker": "w-1"}], worker_alive=True)])
        r = run_once(a, st, now=clock)
        assert a.repairs == [] and r.ok and a.notes == []


# ---- boot grace and late children (first live install, 2026-12-07) --------------------------------

def test_after_a_boot_every_part_counts_as_just_started(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    (tmp_path / "api.pid").write_text("1")
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).timestamp()
    os.utime(tmp_path / "api.pid", (old, old))  # written before the boot
    w = watchdog.WindowsActions(session_factory=None, children=lambda p: [], uptime=lambda: timedelta(minutes=3))
    started = w._started()
    assert set(started) == {"api", "worker", "scheduler", "dashboard"}
    assert all(datetime.now(timezone.utc) - t < timedelta(minutes=4) for t in started.values())
    w = watchdog.WindowsActions(session_factory=None, children=lambda p: [], uptime=lambda: None)
    assert set(w._started()) == {"api"}  # no uptime: pid files only


def test_restart_also_ends_a_child_started_while_the_tree_was_ended(tmp_path, monkeypatch):
    """runner 100 -> uv 200; uv starts python 300 just as taskkill runs, so 300 is left with a dead parent."""
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    (tmp_path / "worker.pid").write_text("100")
    tree = {100: [200], 200: []}
    calls = []

    class P:
        returncode, stdout, stderr = 0, "", ""

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[:3] == ["taskkill", "/PID", "100"]:
            tree[100], tree[200], tree[300] = [], [300], []  # the late child appears under the dead uv
        if cmd[:3] == ["taskkill", "/PID", "300"]:
            tree[200] = []
        return P()

    w = watchdog.WindowsActions(None, run=run, children=lambda p: list(tree.get(p, [])), sleep=lambda s: None,
                                processes=lambda: [])
    w.repair("worker")
    assert [c[2] for c in calls if c[0] == "taskkill"] == ["100", "300"]
    assert calls[-1][:2] == ["schtasks", "/Run"]


# ---- old copies and the dashboard (Milestone 7 rollout, 2026-12-08) --------------------------------

def _proc(pid, ppid, cmd, created="2026-12-08T16:00:00+00:00"):
    return {"pid": pid, "ppid": ppid, "cmd": cmd, "created": created}


OLD_WORKER = [  # an old cmd.exe runner tree whose powershell runner was ended on its own
    _proc(500, 9, r'C:\Windows\System32\cmd.exe /d /s /c "uv.exe run python -m app.worker_runtime >> '
                  r'"C:\x\logs\worker.log" 2>&1"'),
    _proc(501, 500, "uv.exe run python -m app.worker_runtime"),
    _proc(502, 501, "python.exe -m app.worker_runtime"),
]
RELIABILITY_WORKER = [  # the reliability test's own worker: its parent is alive, so it is not ours
    _proc(700, 1, "python.exe -m app.reliability.run"),
    _proc(701, 700, "uv run python -m app.worker_runtime"),
]
CURRENT_RUNNER = [
    _proc(800, 1, 'powershell.exe -NoProfile -File "C:\\x\\infra\\milestone5\\run-service.ps1" -Name worker -Uv "uv"'),
    _proc(801, 800, "uv run python -m app.log_writer --log logs\\worker.log -- uv run python -m app.worker_runtime"),
    _proc(805, 1, 'powershell.exe -File "C:\\x\\run-service.ps1" -Name workerx'),  # another name: not ours
    _proc(806, 1, 'powershell.exe -File "C:\\x\\run-service.ps1" -Name scheduler'),
]


def test_stray_roots_finds_orphaned_old_trees_and_runners_only():
    procs = [_proc(1, 0, "wininit.exe")] + OLD_WORKER + RELIABILITY_WORKER + CURRENT_RUNNER
    assert watchdog.stray_roots(procs, "worker") == [500, 800]
    assert watchdog.stray_roots(procs, "worker", keep={800}) == [500]
    assert watchdog.stray_roots(procs, "scheduler") == [806]
    assert watchdog.stray_roots(procs, "api") == []


def test_stray_roots_sees_a_reused_parent_pid():
    """The old runner's pid now belongs to a newer, unrelated process: the child is still an orphan."""
    procs = [_proc(9, 1, "notepad.exe", created="2026-12-08T17:00:00+00:00"), _proc(1, 0, "wininit.exe")] + OLD_WORKER
    assert watchdog.stray_roots(procs, "worker") == [500]


def test_stray_roots_dashboard_matches_the_next_server_not_the_dev_server():
    procs = [_proc(1, 0, "wininit.exe"),
             _proc(600, 42, 'cmd.exe /d /s /c "next build && next start --hostname 127.0.0.1 --port 3000"'),
             _proc(601, 600, "node.exe next\\dist\\bin\\next start --hostname 127.0.0.1 --port 3000"),
             _proc(610, 43, "node.exe next\\dist\\bin\\next dev --port 3000")]
    assert watchdog.stray_roots(procs, "dashboard") == [600]


def _recording_run(calls):
    class P:
        returncode, stdout, stderr = 0, "", ""

    def run(cmd, **kw):
        calls.append(cmd)
        return P()
    return run


def test_repair_ends_an_old_copy_before_starting_the_new_one(tmp_path, monkeypatch):
    """2026-12-08: an old cmd.exe tree survived the restart, so two workers ran until taskkill by hand."""
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    alive = {p["pid"]: p for p in [_proc(1, 0, "wininit.exe")] + OLD_WORKER}
    calls = []
    run = _recording_run(calls)

    def run_and_kill(cmd, **kw):
        if cmd[0] == "taskkill":  # /T: the process and everything under it
            todo = [int(cmd[2])]
            while todo:
                pid = todo.pop()
                todo += [q for q in alive if alive[q]["ppid"] == pid]
                alive.pop(pid, None)
        return run(cmd, **kw)

    w = watchdog.WindowsActions(None, run=run_and_kill, children=lambda p: [], sleep=lambda s: None,
                                processes=lambda: list(alive.values()))
    w.repair("worker")  # no pid file: before this fix only `schtasks /End` and `/Run` ran
    names = [c[:2] for c in calls]
    assert ["taskkill", "/PID"] in names and calls[-1][:2] == ["schtasks", "/Run"]
    assert names.index(["taskkill", "/PID"]) < len(calls) - 1
    assert [c[2] for c in calls if c[0] == "taskkill"] == ["500"]
    assert 500 not in alive


def test_stray_roots_finds_the_dashboard_tree_of_the_current_runner():
    """The runner died; its log writer is the orphaned top and names only `npm.cmd run serve` (Codex, PR 89)."""
    procs = [_proc(1, 0, "wininit.exe"),
             _proc(900, 77, r'uv.exe run python -m app.log_writer --log "C:\x\logs\dashboard.log" --cwd C:\x\apps\web '
                            r'--banner "==== start dashboard ====" -- C:\npm.cmd run serve'),
             _proc(901, 900, r"python.exe -m app.log_writer --log C:\x\logs\dashboard.log -- C:\npm.cmd run serve"),
             _proc(902, 901, r'C:\Windows\system32\cmd.exe /c ""C:\npm.cmd" run serve"'),
             _proc(903, 902, r'cmd.exe /d /s /c "next build && next start --hostname 127.0.0.1 --port 3000"'),
             _proc(904, 903, r"node.exe next\dist\bin\next start --hostname 127.0.0.1 --port 3000")]
    assert watchdog.stray_roots(procs, "dashboard") == [900]
    old_cmd = [_proc(1, 0, "wininit.exe"),
               _proc(950, 78, r'cmd.exe /d /s /c "C:\npm.cmd run serve >> "C:\x\logs\dashboard.log" 2>&1"')]
    assert watchdog.stray_roots(old_cmd, "dashboard") == [950]


def test_repair_does_not_restart_when_the_process_table_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    calls = []
    w = watchdog.WindowsActions(None, run=_recording_run(calls), children=lambda p: [], sleep=lambda s: None,
                                processes=lambda: None)
    with pytest.raises(RuntimeError, match="process table"):
        w.repair("scheduler")
    assert not any(c[:2] == ["schtasks", "/Run"] for c in calls)


def test_repair_does_not_start_a_second_copy_when_the_old_one_will_not_end(tmp_path, monkeypatch):
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    calls = []
    w = watchdog.WindowsActions(None, run=_recording_run(calls), children=lambda p: [], sleep=lambda s: None,
                                processes=lambda: [_proc(1, 0, "wininit.exe")] + OLD_WORKER)
    with pytest.raises(RuntimeError, match="would not end"):
        w.repair("worker")
    assert not any(c[:2] == ["schtasks", "/Run"] for c in calls)


def test_dashboard_can_be_repaired(tmp_path, monkeypatch):
    """2026-12-08: repair('dashboard') raised KeyError, and the dashboard and phone app were down 7 minutes."""
    monkeypatch.setattr(watchdog, "LOG_DIR", tmp_path)
    (tmp_path / "dashboard.pid").write_text("4300")
    calls = []
    w = watchdog.WindowsActions(None, run=_recording_run(calls), children=lambda p: [], sleep=lambda s: None,
                                processes=lambda: [])
    w.repair("dashboard")
    assert calls[0] == ["taskkill", "/PID", "4300", "/T", "/F"]
    assert calls[-2:] == [["schtasks", "/End", "/TN", "AI Company OS - dashboard"],
                          ["schtasks", "/Run", "/TN", "AI Company OS - dashboard"]]


def test_dashboard_task_is_watched_only_when_installed():
    assert [r.component for r in plan_repairs(obs(running={"dashboard": False}))] == ["dashboard"]
    assert plan_repairs(obs()) == []  # no dashboard entry: not installed, nothing to repair

    class P:
        def __init__(self, rc, out=""):
            self.returncode, self.stdout, self.stderr = rc, out, ""

    def run(installed):
        def r(cmd, **kw):
            if cmd[:2] == ["schtasks", "/Query"]:
                if cmd[3] == "AI Company OS - dashboard" and not installed:
                    return P(1)
                return P(0, '"x","n/a","Ready"' if "dashboard" in cmd[3] else '"x","n/a","Running"')
            return P(0)
        return r
    assert watchdog.WindowsActions(None, run=run(False), children=lambda p: [])._running_parts() == \
        {"api": True, "worker": True, "scheduler": True}
    assert watchdog.WindowsActions(None, run=run(True), children=lambda p: [])._running_parts() == \
        {"api": True, "worker": True, "scheduler": True, "dashboard": False}


def test_a_restarted_dashboard_gets_the_startup_grace():
    """It builds before it serves (npm run serve): minutes on this PC."""
    c = Clock()
    st = MemStore()
    st.history = {"dashboard": {"repairs": [(c.now - timedelta(minutes=2)).isoformat()]}}
    a = FakeActions([obs()])
    assert watchdog.starting(obs(running={"dashboard": True}), st.history, "dashboard", c.now) is True
    assert watchdog.starting(obs(running={"dashboard": False}), st.history, "dashboard", c.now) is False
    assert run_once(a, st, now=c).ok and a.repairs == []


def test_list_processes_reads_one_or_many_rows():
    class P:
        def __init__(self, out, rc=0):
            self.returncode, self.stdout, self.stderr = rc, out, ""
    row = '{"pid":5,"ppid":1,"created":"2026-12-08T16:00:00.0000000Z","cmd":"x"}'
    assert watchdog.list_processes(run=lambda *a, **k: P(row), windows=True) == [
        {"pid": 5, "ppid": 1, "created": "2026-12-08T16:00:00.0000000Z", "cmd": "x"}]
    assert len(watchdog.list_processes(run=lambda *a, **k: P(f"[{row},{row}]"), windows=True)) == 2
    assert watchdog.list_processes(run=lambda *a, **k: P("", rc=1), windows=True) is None
    assert watchdog.list_processes(run=lambda *a, **k: P("not json"), windows=True) is None
    assert watchdog.list_processes(run=lambda *a, **k: P(row), windows=False) is None  # not Windows: unknown

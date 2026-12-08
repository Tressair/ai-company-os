"""Milestone 6 phase 6.4: health history, uptime, disk space, log rotation."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import ops_history as oh
from app import watchdog
from app.watchdog import Observation, run_once

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def line(minutes_ago, at=None, **down):
    ln = {"t": ((at or NOW) - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds"), "postgres": True, "api": True,
          "worker": True, "scheduler": True, "disk_free_gb": 100.0}
    ln.update({k: False for k in down})
    return ln


def test_sample_from_observation():
    o = Observation(db_ok=True, api_ok=False, running={"api": True, "worker": True, "scheduler": False},
                    worker_alive=True)
    s = oh.sample(o, NOW, 50.0)
    assert s == {"t": NOW.isoformat(timespec="seconds"), "postgres": True, "api": False, "worker": True,
                 "scheduler": False, "disk_free_gb": 50.0}
    down = oh.sample(Observation(db_ok=False, api_ok=False, running={}), NOW, None)
    assert down["postgres"] is False and down["worker"] is None  # unknown while the database is down


def test_uptime_and_summary(tmp_path):
    path = tmp_path / "h.jsonl"
    for m in range(0, 60 * 24, 5):  # one day of 5-minute looks; the API down for 6 of them
        oh.record(line(m, **({"api": 1} if m < 30 else {})), path)
    oh.record(line(60 * 24 * 3, worker=1), path)  # three days ago: counts for the week only
    with path.open("a") as f:
        f.write('{"t": "half-writ')  # a power cut mid-line is skipped
    s = oh.summary(path, NOW)
    assert s["samples_24h"] == 288 and s["samples_7d"] == 289
    assert s["uptime_24h"]["api"] == round(100 * 282 / 288, 1) and s["uptime_24h"]["postgres"] == 100.0
    assert s["uptime_7d"]["worker"] == round(100 * 288 / 289, 1)
    assert len(s["down_24h"]) == 6 and s["down_24h"][0]["down"] == ["api"]
    assert oh.summary(tmp_path / "none.jsonl", NOW)["uptime_24h"]["api"] is None


def test_history_is_pruned_to_thirty_days(tmp_path):
    path = tmp_path / "h.jsonl"
    path.write_text(json.dumps(line(60 * 24 * 40)) + "\n" + json.dumps(line(60 * 24 * 10)) + "\n")
    oh.record(line(0), path, now=NOW)
    assert len(oh.read(path)) == 2  # the 40-day-old line is gone


def test_rotate_logs(tmp_path):
    big = tmp_path / "worker.log"
    big.write_bytes(b"a" * 3000)
    (tmp_path / "worker.log.1").write_text("older")
    (tmp_path / "api.log").write_bytes(b"small")
    done = oh.rotate_logs(tmp_path, max_mb=0.002)
    assert done == {"rotated": ["worker.log"], "skipped": []}
    assert big.stat().st_size == 0 and (tmp_path / "worker.log.1").stat().st_size == 3000
    assert (tmp_path / "worker.log.2").read_text() == "older" and (tmp_path / "api.log").read_bytes() == b"small"
    logs = oh.logs(tmp_path)
    assert {x["name"] for x in logs} == {"api.log", "worker.log"}


def test_rotate_logs_skips_a_log_it_cannot_empty(tmp_path, monkeypatch):
    """A log held by cmd.exe's `>>` cannot be opened for writing: nothing is copied or shifted, run after run."""
    locked = tmp_path / "api.log"
    locked.write_bytes(b"live" * 1000)
    (tmp_path / "api.log.1").write_text("previous run")
    (tmp_path / "worker.log").write_bytes(b"w" * 3000)
    real_open = Path.open

    def open_(self, mode="r", *a, **k):
        if self.name == "api.log" and any(c in mode for c in "wa+"):
            raise PermissionError(13, "The process cannot access the file", str(self))
        return real_open(self, mode, *a, **k)

    monkeypatch.setattr(Path, "open", open_)
    assert oh.rotate_logs(tmp_path, max_mb=0.002) == {"rotated": ["worker.log"], "skipped": ["api.log"]}
    for _ in range(2):  # the next watchdog runs
        assert oh.rotate_logs(tmp_path, max_mb=0.002) == {"rotated": [], "skipped": ["api.log"]}
    assert (tmp_path / "api.log.1").read_text() == "previous run"
    assert not (tmp_path / "api.log.2").exists() and locked.stat().st_size == 4000
    assert (tmp_path / "worker.log").stat().st_size == 0 and (tmp_path / "worker.log.1").stat().st_size == 3000


@pytest.mark.skipif(sys.platform != "win32", reason="Windows share modes")
def test_rotate_logs_skips_a_really_locked_log_on_windows(tmp_path):
    """The real thing: a file opened the way cmd.exe's `>>` opens it (read sharing only, no write sharing)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    log = tmp_path / "api.log"
    log.write_bytes(b"x" * 3000)
    h = k32.CreateFileW(str(log), 0x40000000, 0x1, None, 3, 0x80, None)  # GENERIC_WRITE, FILE_SHARE_READ
    assert h != wintypes.HANDLE(-1).value
    try:
        assert oh.rotate_logs(tmp_path, max_mb=0.002) == {"rotated": [], "skipped": ["api.log"]}
        assert oh.rotate_logs(tmp_path, max_mb=0.002)["skipped"] == ["api.log"]
        assert not list(tmp_path.glob("api.log.*"))  # nothing copied, nothing shifted
    finally:
        k32.CloseHandle(h)
    assert oh.rotate_logs(tmp_path, max_mb=0.002)["rotated"] == ["api.log"]  # free again: rotated


def test_alerts_for_disk_and_huge_logs():
    assert oh.alerts({"low": False, "free_gb": 80}, [{"name": "api.log", "mb": 3.0}]) == []
    codes = [a["code"] for a in oh.alerts({"low": True, "free_gb": 2.1}, [{"name": "api.log", "mb": 250.0}])]
    assert codes == ["disk.low", "logs.large"]
    d = oh.disk()
    assert d["free_gb"] > 0 and d["low"] is False  # tests set the limit to 0


def test_low_disk_is_told_once_until_it_recovers():
    notes, hist = [], {}
    store = SimpleNamespace(load=lambda: dict(hist), save=lambda h: (hist.clear(), hist.update(h)),
                            audit=lambda *a: None)
    o = Observation(db_ok=True, api_ok=True, running={}, disk_low=True, disk_free_gb=2.0)
    a = SimpleNamespace(observe=lambda: o, repair=lambda c: None, notify=lambda t, x: notes.append(x))
    run_once(a, store, now=lambda: NOW)
    run_once(a, store, now=lambda: NOW)
    assert len(notes) == 1 and "2.0 GB" in notes[0]
    o.disk_low, o.disk_free_gb = False, 40.0
    run_once(a, store, now=lambda: NOW)
    assert "disk" not in hist
    o.disk_low = True
    run_once(a, store, now=lambda: NOW)
    assert len(notes) == 2


def test_watchdog_keeps_history_from_the_first_look(tmp_path, monkeypatch):
    monkeypatch.setattr(oh, "HISTORY", tmp_path / "h.jsonl")
    monkeypatch.setattr(oh, "LOG_DIR", tmp_path)
    first = Observation(db_ok=True, api_ok=False, running={"api": True}, disk_free_gb=70.0)
    watchdog._keep_history(SimpleNamespace(first_obs=first))
    rows = oh.read(tmp_path / "h.jsonl")
    assert len(rows) == 1 and rows[0]["api"] is False and rows[0]["disk_free_gb"] == 70.0


def test_ops_and_daily_report_show_history(client, db):
    # /ops and the daily report read the real clock, so the samples must be recent on any date.
    now = datetime.now(timezone.utc)
    oh.record(line(5, at=now, api=1))
    oh.record(line(0, at=now))
    h = client.get("/ops").json()["history"]
    assert h["samples_24h"] == 2 and h["uptime_24h"]["api"] == 50.0 and "disk" in h and h["alerts"] == []
    from app.worker_runtime.system_jobs import report_daily
    rep = report_daily(db, {}, "worker-1")
    assert rep["ops"]["uptime_24h"]["api"] is not None and rep["ops"]["disk_free_gb"] > 0

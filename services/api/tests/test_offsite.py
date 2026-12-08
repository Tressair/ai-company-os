"""Milestone 6 phase 6.2: encrypted off-site copy of the nightly backups."""
import subprocess
from datetime import timedelta

import pytest
from pydantic import SecretStr

from app import backups, offsite, watchdog
from app.config import settings
from app.watchdog import Observation, plan_repairs, run_once

KEY = offsite.make_key()


def local(tmp_path, *names, size=3000):
    d = tmp_path / "local-backups"
    d.mkdir(exist_ok=True)
    for i, n in enumerate(names):
        (d / n).write_bytes(bytes([i % 256]) * size + n.encode())
    return d


@pytest.fixture()
def drive(tmp_path):
    d = tmp_path / "GoogleDrive" / "AI Company OS backups"
    d.mkdir(parents=True)
    return d


def test_encrypt_round_trip_and_tamper_checks():
    blob = offsite.encrypt(b"secret dump", KEY, "aico_1.dump.enc")
    assert blob.startswith(offsite.MAGIC) and b"secret dump" not in blob
    assert offsite.decrypt(blob, KEY, "aico_1.dump.enc") == b"secret dump"
    with pytest.raises(offsite.OffsiteError, match="wrong key"):
        offsite.decrypt(blob, offsite.make_key(), "aico_1.dump.enc")
    with pytest.raises(offsite.OffsiteError, match="wrong key"):  # renamed: bound to the file name
        offsite.decrypt(blob, KEY, "aico_2.dump.enc")
    bad = blob[:-1] + bytes([blob[-1] ^ 1])
    with pytest.raises(offsite.OffsiteError, match="changed or damaged"):
        offsite.decrypt(bad, KEY, "aico_1.dump.enc")
    with pytest.raises(offsite.OffsiteError, match="not an AI Company OS"):
        offsite.decrypt(b"hello", KEY, "x")


@pytest.mark.parametrize("key", ["", "short", "not base64 !!"])
def test_bad_key_writes_nothing(tmp_path, drive, key):
    src = local(tmp_path, "aico_a.dump")
    with pytest.raises(offsite.OffsiteError, match="OFFSITE_KEY"):
        offsite.sync(src, drive, key)
    assert list(drive.iterdir()) == []


def test_sync_copies_missing_verifies_and_prunes(tmp_path, drive):
    src = local(tmp_path, "aico_2026-12-01.dump", "aico_2026-12-02.dump", "aico_2026-12-03.dump")
    r = offsite.sync(src, drive, KEY, keep=3)
    assert r["copied"] == ["aico_2026-12-01.dump.enc", "aico_2026-12-02.dump.enc", "aico_2026-12-03.dump.enc"]
    r = offsite.sync(src, drive, KEY, keep=2)  # older nights fall out of the off-site folder ...
    assert r["copied"] == [] and r["pruned"] == ["aico_2026-12-01.dump.enc"] and r["copies"] == 2
    assert sorted(p.name for p in drive.iterdir()) == ["aico_2026-12-02.dump.enc", "aico_2026-12-03.dump.enc"]
    newest = drive / "aico_2026-12-03.dump.enc"
    assert offsite.decrypt(newest.read_bytes(), KEY, newest.name) == (src / "aico_2026-12-03.dump").read_bytes()
    assert offsite.sync(src, drive, KEY, keep=2)["copied"] == []  # ... and are not copied again


def test_half_written_backup_is_never_copied_or_counted(tmp_path, drive):
    # backup.ps1 copies the dump as aico_<stamp>.dump.partial and renames it only when complete.
    src = local(tmp_path, "aico_2026-12-01.dump", "aico_2026-12-02.dump.partial")
    assert offsite.sync(src, drive, KEY)["copied"] == ["aico_2026-12-01.dump.enc"]
    b = backups.inspect_backups(src)
    assert b["count"] == 1 and b["newest"] == "aico_2026-12-01.dump"
    assert offsite.status(src, drive, KEY)["state"] == "ok"


def test_status_and_alerts(tmp_path, drive):
    src = local(tmp_path, "aico_a.dump")
    assert offsite.status(src, None, "") == {"state": "off"} and offsite.alerts({"state": "off"}) == []
    st = offsite.status(src, drive, KEY)
    assert st["state"] == "behind" and st["missing"] == "aico_a.dump"
    assert offsite.alerts(st)[0]["code"] == "offsite.behind"
    gone = offsite.status(src, tmp_path / "E-drive-unplugged", KEY)
    assert gone["state"] == "unreachable" and offsite.alerts(gone)[0]["code"] == "offsite.unreachable"
    with pytest.raises(offsite.OffsiteError, match="not there"):
        offsite.sync(src, tmp_path / "E-drive-unplugged", KEY)


def test_cli_decrypt_restores_the_original(tmp_path, drive, monkeypatch, capsys):
    src = local(tmp_path, "aico_a.dump")
    offsite.sync(src, drive, KEY)
    monkeypatch.setattr(settings, "offsite_key", SecretStr(KEY))
    out = tmp_path / "restored.dump"
    assert offsite.main(["decrypt", "--file", str(drive / "aico_a.dump.enc"), "--out", str(out)]) == 0
    assert out.read_bytes() == (src / "aico_a.dump").read_bytes()
    assert offsite.main(["decrypt", "--file", str(drive / "aico_a.dump.enc"), "--out", str(out)]) == 1  # no overwrite
    assert offsite.main(["make-key"]) == 0 and len(capsys.readouterr().out.strip().splitlines()[-1]) == 44


def test_ops_shows_offsite(client, drive, monkeypatch):
    monkeypatch.setattr(settings, "offsite_dir", drive)
    monkeypatch.setattr(settings, "offsite_key", SecretStr(KEY))
    body = client.get("/ops").json()
    assert body["backups"]["offsite"]["state"] == "behind"
    assert "offsite.behind" in [a["code"] for a in body["backups"]["alerts"]]
    assert KEY not in str(body)  # the key never shows
    offsite.sync(settings.backup_dir, drive, KEY)
    body = client.get("/ops").json()
    assert body["backups"]["offsite"]["state"] == "ok" and body["backups"]["alerts"] == []


def test_restore_test_uses_the_newest_offsite_copy(db, tmp_path, drive, monkeypatch):
    from tests.test_backups import FakeDocker
    src = local(tmp_path, "aico_2026-12-01.dump", "aico_2026-12-02.dump")
    offsite.sync(src, drive, KEY)
    monkeypatch.setattr(settings, "offsite_dir", drive)
    monkeypatch.setattr(settings, "offsite_key", SecretStr(KEY))
    d = FakeDocker()
    out = backups.restore_test_job(db, {}, "w", directory=src, run=d, sleep=lambda s: None)
    assert out["ok"] and out["source"] == "offsite" and out["file"] == "aico_2026-12-02.dump"
    cp = next(c for c in d.calls if c[1] == "cp")
    assert cp[2].endswith("aico_2026-12-02.dump") and "GoogleDrive" not in cp[2]  # a decrypted temp copy, not the drive
    monkeypatch.setattr(settings, "offsite_key", SecretStr(offsite.make_key()))  # key lost or changed
    from app.worker_runtime.system_jobs import SystemJobError
    with pytest.raises(SystemJobError, match="wrong key"):
        backups.restore_test_job(db, {}, "w", directory=src, run=FakeDocker(), sleep=lambda s: None)
    assert backups.restore_test_state(db)["ok"] is False


@pytest.mark.parametrize("state, expected", [("off", []), ("ok", []), ("behind", ["offsite"]),
                                             ("unreachable", ["offsite"]), (None, [])])
def test_watchdog_plans_offsite_copy(state, expected):
    o = Observation(db_ok=True, api_ok=True, running={}, backup_state="ok", restore_due=False, offsite_state=state)
    assert [r.component for r in plan_repairs(o)] == expected


def test_watchdog_copy_failure_pops_up_at_most_every_three_hours():
    from tests.test_backups import NOW, Clock, FakeActions, MemStore
    o = Observation(db_ok=True, api_ok=True, running={}, backup_state="ok", restore_due=False,
                    offsite_state="unreachable")
    clock, st, a = Clock(), MemStore(), FakeActions([o], fail={"offsite"})
    for minutes in (0, 5, 60, 175):
        clock.now = NOW + timedelta(minutes=minutes)
        run_once(a, st, now=clock)
    assert a.repairs == ["offsite"] and len(a.notes) == 1
    clock.now = NOW + timedelta(minutes=181)
    run_once(a, st, now=clock)
    assert len(a.notes) == 2


def test_windows_repair_offsite_runs_sync(tmp_path, drive, monkeypatch):
    src = local(tmp_path, "aico_a.dump")
    monkeypatch.setattr(settings, "backup_dir", src)
    monkeypatch.setattr(settings, "offsite_dir", drive)
    monkeypatch.setattr(settings, "offsite_key", SecretStr(KEY))
    w = watchdog.WindowsActions(session_factory=None, run=lambda *a, **k: subprocess.CompletedProcess(a, 0),
                                children=lambda p: [], sleep=lambda s: None)
    assert w._offsite() == "behind"
    w.repair("offsite")
    assert w._offsite() == "ok"


def test_offsite_restore_test_stays_due_until_it_runs_on_the_offsite_copy(db, tmp_path, drive, monkeypatch):
    # Codex review of #64, P2: a fallback to the local file must not count as the off-site test for a month
    from datetime import datetime, timezone
    from tests.test_backups import FakeDocker
    src = local(tmp_path, "aico_2026-12-01.dump")
    monkeypatch.setattr(settings, "offsite_dir", drive)  # set up, but still empty: the test falls back to local
    monkeypatch.setattr(settings, "offsite_key", SecretStr(KEY))
    out = backups.restore_test_job(db, {}, "w", directory=src, run=FakeDocker(), sleep=lambda s: None)
    assert out["ok"] and out["source"] == "local"
    state = backups.restore_test_state(db)
    now = datetime.now(timezone.utc)
    assert state["last_pass_at"] and state["last_offsite_pass_at"] is None
    assert backups.restore_test_due(state, now, offsite_on=True)  # the off-site copy is still untested
    assert not backups.restore_test_due(state, now, offsite_on=False)
    assert backups.summary(db, src)["restore_test_due"] is True
    offsite.sync(src, drive, KEY)
    out = backups.restore_test_job(db, {}, "w", directory=src, run=FakeDocker(), sleep=lambda s: None)
    assert out["source"] == "offsite"
    state = backups.restore_test_state(db)
    assert state["last_offsite_pass_at"] == state["at"]
    offsite_pass = state["at"]
    assert not backups.restore_test_due(state, now, offsite_on=True)
    assert backups.summary(db, src)["restore_test_due"] is False
    # a later local-only pass keeps the off-site date, and a month later the off-site test is due again
    backups.restore_test_job(db, {"file": "aico_2026-12-01.dump"}, "w", directory=src, run=FakeDocker(),
                             sleep=lambda s: None)
    state = backups.restore_test_state(db)
    assert state["source"] == "local" and state["last_offsite_pass_at"] == offsite_pass
    assert backups.restore_test_due(state, now + timedelta(days=31), offsite_on=True)


def test_watchdog_sees_the_offsite_restore_test_as_due(db, tmp_path, drive, monkeypatch):
    from datetime import datetime, timezone
    from contextlib import contextmanager
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    backups.record_restore_test(db, {"ok": True, "at": now, "file": "aico_a.dump", "source": "local"}, "w")
    monkeypatch.setattr(settings, "backup_dir", local(tmp_path, "aico_a.dump"))

    @contextmanager
    def sf():
        yield db
    w = watchdog.WindowsActions(session_factory=sf, run=None, children=lambda p: [])
    assert w._backups()[:2] == ("ok", False)  # off-site not set up: the local pass is enough
    monkeypatch.setattr(settings, "offsite_dir", drive)
    monkeypatch.setattr(settings, "offsite_key", SecretStr(KEY))
    assert w._backups()[:2] == ("ok", True)  # set up: due until a test passes on the off-site copy

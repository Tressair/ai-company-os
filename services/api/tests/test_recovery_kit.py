"""The recovery kit in infra/ reads what app.offsite writes, without the production checkout."""
import hashlib
import importlib.util
import io
import json
import os
import zipfile
from pathlib import Path, PureWindowsPath

import pytest

from app import offsite

INFRA = Path(__file__).resolve().parents[3] / "infra"
KEY = offsite.make_key()


def load(name):
    spec = importlib.util.spec_from_file_location(name, INFRA / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


recovery = load("recover_encrypted_backup")
snapshot = load("project_snapshot")


def project_zip(members):
    manifest = {name: hashlib.sha256(data).hexdigest() for name, data in members.items()}
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
        archive.writestr("manifest-sha256.json", json.dumps(manifest, sort_keys=True))
    return stream.getvalue(), manifest


def test_recover_reads_an_offsite_database_copy():
    name = "aico_2026-12-12_010000.dump.enc"
    assert recovery.recover(offsite.encrypt(b"dump bytes", KEY, name), name, KEY) == b"dump bytes"


def test_recover_checks_every_project_zip_member():
    name = "aico-project-claude-20261212-010000-abcd1234.zip.enc"
    plain, manifest = project_zip({"claude/projects/x/a.jsonl": b"{}", "project/infra/b.py": b"pass"})
    assert recovery.recover(offsite.encrypt(plain, KEY, name), name, KEY) == plain
    snapshot.verify_zip(plain, manifest)

    bad = dict(manifest, **{"project/infra/b.py": "0" * 64})
    with pytest.raises(ValueError):
        snapshot.verify_zip(plain, bad)


def test_recover_refuses_a_renamed_copy_a_wrong_key_and_a_bad_key():
    name = "aico_2026-12-12_010000.dump.enc"
    ciphertext = offsite.encrypt(b"dump bytes", KEY, name)
    with pytest.raises(Exception):
        recovery.recover(ciphertext, "aico_2026-12-11_010000.dump.enc", KEY)
    with pytest.raises(Exception):
        recovery.recover(ciphertext, name, offsite.make_key())
    with pytest.raises(ValueError):
        recovery.recover(ciphertext, name, "not-a-key")


def test_publish_writes_and_verifies(tmp_path):
    data = b"ciphertext"
    snapshot.publish(tmp_path, "a.zip.enc", data, hashlib.sha256(data).hexdigest())
    assert (tmp_path / "a.zip.enc").read_bytes() == data
    assert not (tmp_path / "a.zip.enc.partial").exists()
    with pytest.raises(ValueError):
        snapshot.publish(tmp_path, "b.zip.enc", data, "0" * 64)
    assert not (tmp_path / "b.zip.enc").exists()


def test_claude_project_name_matches_claude_code():
    path = PureWindowsPath(r"C:\Users\someone\Desktop\MY AI Company")
    assert snapshot.claude_project_name(path) == "C--Users-someone-Desktop-MY-AI-Company"


@pytest.mark.parametrize("name", [".env", ".env.local", "credentials.json", "api_token.txt", "my-secret.md"])
def test_snapshot_skips_secret_looking_files(name):
    assert not snapshot.allowed(name)


def test_machine_specific_settings_come_from_the_local_config(tmp_path):
    """The Drive folder and other projects are not in the public repository: they come from
    infra/backup.local.json, and without it the snapshot has no Drive target and only this project."""
    assert snapshot.local_config(tmp_path / "missing.json") == {}
    cfg = tmp_path / "backup.local.json"
    cfg.write_text(json.dumps({"drive_folder": "X:/backups", "extra_project_folders": ["Documents/Other"]}),
                   encoding="utf-8")
    assert snapshot.local_config(cfg)["extra_project_folders"] == ["Documents/Other"]
    assert snapshot.PROJECT_PREFIXES[0] == snapshot.claude_project_name(snapshot.ROOT)


def test_concurrent_snapshot_is_refused_and_interrupted_owner_releases_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot, "LOCAL", tmp_path)
    calls = []

    def interrupted():
        calls.append(1)
        if len(calls) > 1:
            pytest.fail("overlapping snapshot entered capture")
        assert snapshot.main() == 2
        raise RuntimeError("interrupted")

    monkeypatch.setattr(snapshot, "run_snapshot", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        snapshot.main()
    monkeypatch.setattr(snapshot, "run_snapshot", lambda: 0)
    assert snapshot.main() == 0


def test_snapshot_streams_members_and_detects_modified_content(monkeypatch):
    data = b"sample" * 100_000
    plain, manifest = project_zip({"large": data})
    original = zipfile.ZipFile.read

    def metadata_only(self, name, *args, **kwargs):
        assert name == "manifest-sha256.json"
        return original(self, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "read", metadata_only)
    snapshot.verify_zip(plain, manifest)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("large", data[:-1] + b"!")
        archive.writestr("manifest-sha256.json", json.dumps(manifest))
    with pytest.raises(ValueError, match="Snapshot member digest mismatch"):
        snapshot.verify_zip(stream.getvalue(), manifest)


probe = load("test_signed_out_backup_dependencies")


def test_signed_out_probe_finds_the_offsite_folder_from_env_and_reads_the_newest_copy(tmp_path, monkeypatch):
    drive = tmp_path / "drive"
    drive.mkdir()
    env = tmp_path / ".env"
    env.write_text(f'OFFSITE_KEY=not-read\nOFFSITE_DIR="{drive}"\n', encoding="utf-8")
    monkeypatch.delenv("OFFSITE_DIR", raising=False)
    assert probe.offsite_dir(env) == drive
    assert probe.offsite_dir(tmp_path / "missing.env") is None
    assert not probe.drive_readable(None) and not probe.drive_readable(drive)
    (drive / "aico_1.dump.enc").write_bytes(b"AICOENC1" + b"\0" * 20)
    assert probe.drive_readable(drive)
    (drive / "aico_2.dump.enc").write_bytes(b"NOTMAGIC")
    later = (drive / "aico_1.dump.enc").stat().st_mtime + 10
    os.utime(drive / "aico_2.dump.enc", (later, later))
    assert not probe.drive_readable(drive)  # only the newest copy counts
    monkeypatch.setenv("OFFSITE_DIR", str(tmp_path / "other"))
    assert probe.offsite_dir(env) == tmp_path / "other"

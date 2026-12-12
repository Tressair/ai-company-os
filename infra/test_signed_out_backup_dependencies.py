"""Read-only dependency probe for an approved Windows maintenance window.

Checks, from whatever Windows session runs it, that the newest encrypted database copy in the
off-site folder can be read and that the Docker server answers. The off-site folder is the
OFFSITE_DIR the nightly backup already uses: taken from the environment, else from the project's
.env (only that one line is read). Writes one JSON result to
%LOCALAPPDATA%\\AI Company OS Maintenance\\<probe id>.json and exits 0 only if both checks pass.
"""

import argparse
import ctypes
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAGIC = b"AICOENC1"


def offsite_dir(env_file=ROOT / ".env"):
    value = os.environ.get("OFFSITE_DIR", "").strip()
    if not value:
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                key, sep, rest = line.partition("=")
                if sep and key.strip() == "OFFSITE_DIR":
                    value = rest.strip().strip('"').strip("'")
        except OSError:
            return None
    return Path(value) if value else None


def drive_readable(folder):
    if folder is None:
        return False
    try:
        archive = max(folder.glob("aico_*.dump.enc"), key=lambda path: path.stat().st_mtime)
        with archive.open("rb") as file:
            return file.read(len(MAGIC)) == MAGIC
    except (OSError, ValueError):
        return False


def docker_responded():
    try:
        result = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Version}}"],
            capture_output=True, timeout=15, check=False,
        )
        return result.returncode == 0 and bool(result.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("probe_id")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"aico-signedout-[a-f0-9]{32}", args.probe_id):
        parser.error("Expected aico-signedout- followed by a 32-character lowercase hex ID")
    folder = Path.home() / "AppData" / "Local" / "AI Company OS Maintenance"
    folder.mkdir(exist_ok=True)
    session = ctypes.c_uint()
    kernel = ctypes.windll.kernel32
    if not kernel.ProcessIdToSessionId(kernel.GetCurrentProcessId(), ctypes.byref(session)):
        raise ctypes.WinError()
    drive = offsite_dir()
    with (folder / f"{args.probe_id}.json").open("x", encoding="utf-8") as file:
        result = {
            "at_utc": datetime.now(timezone.utc).isoformat(),
            "session_id": session.value,
            "offsite_dir_configured": drive is not None,
            "drive_archive_readable": drive_readable(drive),
            "docker_server_responded": docker_responded(),
        }
        json.dump(result, file)
    return 0 if result["drive_archive_readable"] and result["docker_server_responded"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

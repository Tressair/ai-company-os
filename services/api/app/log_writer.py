"""Log writer: runs one service and owns its log file, rotating it itself.

    python -m app.log_writer --log ..\\..\\logs\\api.log [--cwd DIR] [--banner TEXT] -- uv run uvicorn ...

Why (2026-12-08): run-service.ps1 used to send a service's output to `logs\\<name>.log` through cmd.exe's own
`>>` redirection. cmd.exe opens the file without write sharing, so while the service ran nobody else could empty
it: the watchdog's `ops_history.rotate_logs()` copied the log to `.1`, failed to truncate it, and the next run
copied it again (pushing `.1` to `.2` and `.3`) while the live log kept growing.

Now the runner starts this module instead. It starts the service with its stdout and stderr on a pipe, writes
every byte to the log, and when the log passes `--max-mb` it closes it, moves it to `<name>.log.1` (older copies
move up to `.<copies>`, the oldest goes) and opens a fresh one. Nobody has to truncate a file somebody else holds.

Rules:
- The service is never blocked by the log: the pipe is always read, also when the disk is full or the file
  cannot be opened (output is then dropped until it can be written again, and a note says so).
- The exit code is the service's own, so the scheduled task still sees a crash as a failure.
- Without a command it copies its own standard input to the log (`some-program | python -m app.log_writer ...`).
- Standard library only: it must start even when the app's dependencies are broken.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

MAX_MB = 20  # the same limit as ops_history.LOG_MAX_MB
COPIES = 3
CHUNK = 64 * 1024


class RotatingLog:
    """An append-only log file that rolls itself over at max_bytes. Never raises on write."""

    def __init__(self, path: Path, max_bytes: int, copies: int = COPIES):
        self.path = Path(path)
        self.max_bytes = max(1, int(max_bytes))
        self.copies = max(1, int(copies))
        self.f: BinaryIO | None = None
        self.size = 0
        self.limit = self.max_bytes
        self.dropped = 0  # bytes that could not be written (told once the file works again)
        self.rotations = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._open()
        if self.size >= self.max_bytes:
            self.rotate()

    def _open(self) -> None:
        try:
            self.f = open(self.path, "ab")
            self.size = self.f.tell()
        except OSError:
            self.f = None

    def _close(self) -> None:
        if self.f is not None:
            try:
                self.f.close()
            except OSError:
                pass
            self.f = None

    def write(self, data: bytes) -> None:
        if not data:
            return
        if self.f is None:
            self._open()
        if self.f is None:
            self.dropped += len(data)
            return
        try:
            if self.dropped:
                note = f"==== {_now()} log writer: {self.dropped} bytes of output were lost (log not writable) ====\n"
                self.f.write(note.encode())
                self.dropped = 0
            self.f.write(data)
            self.f.flush()
            self.size = self.f.tell()
        except OSError:
            self.dropped += len(data)
            self._close()
            return
        if self.size >= self.limit:
            self.rotate()

    def rotate(self) -> bool:
        """Move the log to .1 (older copies up one, the oldest goes) and start a new one. If the log cannot be
        moved now (another program holds it open), keep writing to it and try again a little later.

        The log goes to `<name>.log.rotating` first. If an old copy is held open, so the copies cannot move up,
        it stays there; the next rotation finishes that one first and never moves the live log over it."""
        self._close()
        moving = self.path.with_name(self.path.name + ".rotating")
        try:
            if moving.exists() and not self._finish(moving):
                raise OSError("an earlier rotation is still waiting for its copies to move")
            os.replace(self.path, moving)
        except OSError:
            self._open()
            self.limit = self.size + max(self.max_bytes // 10, 1)  # retry after a tenth more, not every line
            return False
        self._finish(moving)  # if this fails the text waits in .rotating (finished on the next rotation)
        self.rotations += 1
        self.limit = self.max_bytes
        self._open()
        return True

    def _finish(self, moving: Path) -> bool:
        """Move the copies up one (the oldest goes) and `moving` to .1. False when a copy is held open."""
        try:
            for i in range(self.copies, 1, -1):
                older = self.path.with_name(f"{self.path.name}.{i - 1}")
                if older.exists():
                    os.replace(older, self.path.with_name(f"{self.path.name}.{i}"))
            os.replace(moving, self.path.with_name(f"{self.path.name}.1"))
            return True
        except OSError:
            return False

    def close(self) -> None:
        self._close()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def pump(src: BinaryIO, log: RotatingLog) -> None:
    """Copy src to the log until it ends. Reads whatever is there (no waiting for full chunks or lines)."""
    read = getattr(src, "read1", src.read)
    while True:
        try:
            data = read(CHUNK)
        except OSError:
            break
        if not data:
            break
        log.write(data)


def run(cmd: list[str], log: RotatingLog, cwd: str | None = None) -> int:
    """Start cmd with its output on a pipe into the log; return its exit code."""
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
    except OSError as e:
        log.write(f"==== {_now()} log writer: could not start {cmd[0]!r}: {e} ====\n".encode())
        return 127
    assert proc.stdout is not None
    pump(proc.stdout, log)
    return proc.wait()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, cmd = argv[:i], argv[i + 1:]
    p = argparse.ArgumentParser(prog="python -m app.log_writer", description=__doc__.split("\n")[0])
    p.add_argument("--log", type=Path, required=True, help="the log file this process owns")
    p.add_argument("--max-mb", type=float, default=MAX_MB, help=f"roll over past this size (default {MAX_MB})")
    p.add_argument("--copies", type=int, default=COPIES, help=f"old copies kept: .1 to .N (default {COPIES})")
    p.add_argument("--cwd", help="working directory of the command")
    p.add_argument("--banner", help="a line written to the log first")
    a = p.parse_args(argv)
    log = RotatingLog(a.log, int(a.max_mb * 2**20), a.copies)
    try:
        if a.banner:
            log.write((a.banner + "\n").encode())
        if cmd:
            return run(cmd, log, a.cwd)
        pump(sys.stdin.buffer, log)
        return 0
    finally:
        log.close()


if __name__ == "__main__":
    sys.exit(main())

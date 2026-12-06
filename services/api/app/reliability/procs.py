"""Start, stop and measure the processes under test. Works on Windows (the founder's PC) and Linux."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

WINDOWS = os.name == "nt"


class Proc:
    """One process under test (API, worker, scheduler). Output goes to <out>/logs/<name>.log."""

    def __init__(self, name: str, args: list[str], env: dict[str, str], cwd: Path, logs: Path):
        self.name, self.args, self.env, self.cwd, self.logs = name, args, env, cwd, logs
        self.p: subprocess.Popen | None = None
        self.starts = 0

    @property
    def pid(self) -> int | None:
        return self.p.pid if self.p else None

    def alive(self) -> bool:
        return self.p is not None and self.p.poll() is None

    def start(self) -> None:
        if self.alive():
            return
        self.logs.mkdir(parents=True, exist_ok=True)
        log = open(self.logs / f"{self.name}.log", "ab")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0  # needed for Ctrl+Break
        self.p = subprocess.Popen(self.args, cwd=self.cwd, env=self.env, stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=flags, start_new_session=not WINDOWS)
        self.starts += 1

    def kill(self) -> None:
        """Hard kill, like a crash or a power cut: nothing gets to clean up."""
        if self.alive():
            self.p.kill()
            self.p.wait(timeout=30)

    def stop(self, timeout: float = 120) -> bool:
        """Clean stop (SIGTERM / Ctrl+Break): a worker finishes its current job first. True = stopped cleanly."""
        if not self.alive():
            return True
        if WINDOWS:
            self.p.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            self.p.send_signal(signal.SIGTERM)
        try:
            self.p.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            self.kill()
            return False

    def rss_mb(self) -> float | None:
        return rss_mb(self.pid) if self.alive() else None


def rss_mb(pid: int | None) -> float | None:
    """Resident memory of a process in MB, without extra packages."""
    if pid is None:
        return None
    try:
        if WINDOWS:
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
            h = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x0010, False, pid)  # query limited info | vm read
            if not h:
                return None
            try:
                c = PMC()
                c.cb = ctypes.sizeof(PMC)
                if not ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
                    return None
                return round(c.WorkingSetSize / 2**20, 1)
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except Exception:
        return None
    return None


def python_cmd(*module_args: str) -> list[str]:
    return [sys.executable, "-m", *module_args]


def wait_http(url: str, timeout: float = 60) -> bool:
    import urllib.request
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                if r.status < 500:
                    return True
        except Exception:
            time.sleep(0.5)
    return False

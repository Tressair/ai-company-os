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
        return tree_rss_mb(self.pid) if self.alive() else None


def child_pids(pid: int) -> list[int]:
    """Direct children of a process, without extra packages."""
    if WINDOWS:
        import ctypes
        from ctypes import wintypes

        class PE32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]
        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == wintypes.HANDLE(-1).value:
            return []
        try:
            out, e = [], PE32()
            e.dwSize = ctypes.sizeof(PE32)
            ok = k32.Process32First(snap, ctypes.byref(e))
            while ok:
                if e.th32ParentProcessID == pid and e.th32ProcessID != pid:
                    out.append(int(e.th32ProcessID))
                ok = k32.Process32Next(snap, ctypes.byref(e))
            return out
        finally:
            k32.CloseHandle(snap)
    out = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                # field 4 of /proc/<pid>/stat is the parent pid (after the ")" that ends the command name)
                if int((d / "stat").read_text().rsplit(")", 1)[1].split()[1]) == pid:
                    out.append(int(d.name))
            except (OSError, IndexError, ValueError):
                pass
    return out


def tree_rss_mb(pid: int | None) -> float | None:
    """Memory of a process and all its descendants. On Windows `sys.executable` in a uv/venv environment is a
    small launcher that runs the real interpreter as a child, so the launcher alone always reads about 5 MB."""
    if pid is None:
        return None
    own = rss_mb(pid)
    if own is None:
        return None
    total, seen, todo = own, {pid}, child_pids(pid)
    while todo:
        c = todo.pop()
        if c in seen:
            continue
        seen.add(c)
        total += rss_mb(c) or 0.0
        todo.extend(child_pids(c))
    return round(total, 1)


def rss_mb(pid: int | None) -> float | None:
    """Resident memory of one process in MB, without extra packages."""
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

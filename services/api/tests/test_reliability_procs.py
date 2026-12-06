"""Memory of a process under test includes its children (on Windows a uv/venv `python.exe` is a launcher
that runs the real interpreter as a child, so measuring the launcher alone always read about 5 MB)."""
import subprocess
import sys
import time

from app.reliability.procs import child_pids, rss_mb, tree_rss_mb

CHILD = "import time; b = bytearray(80 * 2**20); b[::4096] = b'x' * len(b[::4096]); print('ready', flush=True); time.sleep(60)"
PARENT = ("import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdout=sys.stdout); "
          "p.wait()")


def test_tree_rss_counts_the_child_process():
    parent = subprocess.Popen([sys.executable, "-c", PARENT, CHILD], stdout=subprocess.PIPE, text=True)
    try:
        assert parent.stdout.readline().strip() == "ready"
        deadline = time.monotonic() + 10
        kids: list[int] = []
        while not kids and time.monotonic() < deadline:
            kids = child_pids(parent.pid)
            time.sleep(0.1)
        assert kids, "the child process was not found"
        own, tree = rss_mb(parent.pid), tree_rss_mb(parent.pid)
        assert own is not None and tree is not None
        assert tree >= own + 60, (own, tree)
    finally:
        for k in child_pids(parent.pid):
            try:
                subprocess.run(["taskkill", "/F", "/PID", str(k)] if sys.platform == "win32" else ["kill", "-9", str(k)],
                               capture_output=True)
            except OSError:
                pass
        parent.kill()
        parent.wait(timeout=30)


def test_tree_rss_of_a_missing_process_is_none():
    assert tree_rss_mb(None) is None
    assert tree_rss_mb(2**22 + 12345) is None

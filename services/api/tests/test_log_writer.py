"""The log writer owns a service's log and rolls it over itself (no other process truncates a held file)."""
import io
import os
import sys
from pathlib import Path

from app import log_writer as lw


def test_rolls_over_at_the_limit_and_keeps_copies(tmp_path):
    path = tmp_path / "logs" / "api.log"  # its own folder: the test setup puts other things in tmp_path
    log = lw.RotatingLog(path, max_bytes=100, copies=3)
    for i in range(10):
        log.write(f"{i}".encode() * 60 + b"\n")  # 61 bytes each: a roll-over every second line
    log.close()
    assert log.rotations == 5
    d = path.parent
    assert sorted(p.name for p in d.iterdir()) == ["api.log", "api.log.1", "api.log.2", "api.log.3"]
    assert path.stat().st_size == 0  # just rolled over after line 9
    assert (d / "api.log.1").read_bytes().startswith(b"8" * 60)
    assert (d / "api.log.3").read_bytes().startswith(b"4" * 60)  # older ones are gone


def test_an_oversized_log_is_rolled_over_at_start(tmp_path):
    path = tmp_path / "worker.log"
    path.write_bytes(b"old" * 100)
    log = lw.RotatingLog(path, max_bytes=100)
    log.write(b"new\n")
    log.close()
    assert path.read_bytes() == b"new\n" and (tmp_path / "worker.log.1").read_bytes() == b"old" * 100


def test_a_log_it_cannot_move_keeps_being_written(tmp_path, monkeypatch):
    """Someone holds the log open (Windows refuses the move): nothing is lost, and it retries later, not every line."""
    path = tmp_path / "api.log"
    log = lw.RotatingLog(path, max_bytes=100)
    tries = []
    real_replace = os.replace

    def replace(src, dst):
        if str(src) == str(path):
            tries.append(dst)
            raise PermissionError(32, "being used by another process")
        return real_replace(src, dst)

    monkeypatch.setattr(lw.os, "replace", replace)
    for _ in range(10):
        log.write(b"y" * 30)
    assert path.stat().st_size == 300 and not (tmp_path / "api.log.1").exists()
    assert 1 <= len(tries) <= 10  # backs off a tenth of the limit each time
    monkeypatch.setattr(lw.os, "replace", real_replace)
    log.write(b"z" * 30)
    log.close()
    assert (tmp_path / "api.log.1").stat().st_size == 330 and path.stat().st_size == 0


def test_output_is_dropped_not_blocked_when_the_file_cannot_be_written(tmp_path):
    log = lw.RotatingLog(tmp_path / "x.log", max_bytes=10**6)
    log._close()
    log._open = lambda: None  # the file cannot be opened (disk full, folder gone)
    log.write(b"lost line\n")
    assert log.dropped == 10
    del log._open
    log.write(b"back\n")
    log.close()
    text = (tmp_path / "x.log").read_text()
    assert "10 bytes of output were lost" in text and text.endswith("back\n")


def test_pump_copies_a_stream(tmp_path):
    log = lw.RotatingLog(tmp_path / "p.log", max_bytes=10**6)
    lw.pump(io.BufferedReader(io.BytesIO(b"line one\nline two\n")), log)
    log.close()
    assert (tmp_path / "p.log").read_bytes() == b"line one\nline two\n"


def test_runs_the_service_and_returns_its_exit_code(tmp_path):
    path = tmp_path / "svc.log"
    code = lw.main(["--log", str(path), "--banner", "==== start svc ====", "--cwd", str(tmp_path), "--max-mb", "1",
                    "--", sys.executable, "-c",
                    "import os, sys; print('out', os.getcwd()); print('err', file=sys.stderr); sys.exit(3)"])
    assert code == 3
    text = path.read_text()
    assert text.startswith("==== start svc ====\n")
    assert "out " + str(tmp_path) in text and "err" in text  # stdout and stderr both reach the log


def test_a_command_that_does_not_exist_is_logged(tmp_path):
    path = tmp_path / "svc.log"
    assert lw.main(["--log", str(path), "--", str(tmp_path / "no-such-program")]) == 127
    assert "could not start" in path.read_text()


def test_the_running_log_can_be_rotated_while_the_service_writes(tmp_path):
    """The point of it all: a long-running service's log rolls over without any other process touching it."""
    path = tmp_path / "logs" / "svc.log"
    script = "import sys\nfor i in range(400): print(str(i).rjust(9, '0') * 10, flush=True)\n"
    assert lw.main(["--log", str(path), "--max-mb", str(8000 / 2**20), "--copies", "2", "--",
                    sys.executable, "-c", script]) == 0
    files = sorted(p.name for p in path.parent.iterdir())
    assert files == ["svc.log", "svc.log.1", "svc.log.2"]
    # The newest text ends the live log, or .1 when the last chunk itself filled the log and rolled it over
    # (then the live log is empty: how the output arrives in chunks decides which, so check both in order).
    newest = (path.with_name("svc.log.1").read_text() + path.read_text()).rstrip()
    assert newest.endswith("000000399" * 10)


def test_the_runner_starts_services_through_the_log_writer():
    runner = (Path(__file__).resolve().parents[3] / "infra/milestone5/run-service.ps1").read_text(encoding="utf-8")
    assert "'app.log_writer'" in runner and "'--log', $log" in runner
    assert "cmd.exe" not in runner.split("$psi = New-Object", 1)[1] and "/d /s /c" not in runner  # no cmd.exe redirection holding the log


def test_a_rotation_waiting_on_a_held_copy_is_never_overwritten(tmp_path, monkeypatch):
    """An old copy (.1) held open: the rolled-over log waits in .rotating and the next roll-over finishes it first,
    instead of moving the live log over it (Codex on #87)."""
    d = tmp_path / "logs"
    d.mkdir()
    path = d / "api.log"
    (d / "api.log.1").write_bytes(b"oldest\n")
    real_replace = os.replace
    held = {"on": True}

    def replace(src, dst):
        if held["on"] and Path(src).name == "api.log.1":
            raise PermissionError(32, "being used by another process")
        return real_replace(src, dst)

    monkeypatch.setattr(lw.os, "replace", replace)
    log = lw.RotatingLog(path, max_bytes=100)
    log.write(b"a" * 120)  # rolls over: waits in .rotating
    assert (d / "api.log.rotating").read_bytes() == b"a" * 120 and path.stat().st_size == 0
    log.write(b"b" * 120)  # would roll over again: must not replace the waiting one
    assert (d / "api.log.rotating").read_bytes() == b"a" * 120 and path.read_bytes() == b"b" * 120
    held["on"] = False
    log.write(b"c" * 20)  # the retry: the waiting one goes to .1 first, then the live log
    log.close()
    assert (d / "api.log.3").read_bytes() == b"oldest\n"
    assert (d / "api.log.2").read_bytes() == b"a" * 120
    assert (d / "api.log.1").read_bytes() == b"b" * 120 + b"c" * 20
    assert not (d / "api.log.rotating").exists() and path.stat().st_size == 0

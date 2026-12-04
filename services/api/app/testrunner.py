"""Runs the tests of code written by the Developer agent, isolated in a Docker container.

The generated code never runs directly on the founder's PC:
- no network (--network none), not root (image user `runner`), workspace mounted read-only;
- memory / CPU / process limits, writable space only in a small in-memory /tmp;
- hard timeout; the container is removed afterwards.
The result (exit code + output) goes into the developer's report, so QA judges real test output.
"""
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import settings

TEST_GLOBS = ("test_*.py", "*_test.py")
OUTPUT_CHARS = 6000


@dataclass
class TestRun:
    ran: bool
    passed: bool
    exit_code: int | None
    output: str
    reason: str = ""

    def report(self) -> str:
        if not self.ran:
            return f"\n\n## Test run (isolated container)\nNot run: {self.reason}"
        verdict = "PASSED" if self.passed else f"FAILED (exit code {self.exit_code})"
        return (f"\n\n## Test run (isolated container, no network)\nResult: **{verdict}**\n"
                f"```\n{self.output}\n```")


def has_tests(workspace: Path) -> bool:
    return any(p for g in TEST_GLOBS for p in workspace.rglob(g) if ".venv" not in p.parts)


def run_tests(workspace: Path, run=subprocess.run) -> TestRun:
    if not settings.testrunner_enabled:
        return TestRun(False, False, None, "", "the test runner is switched off (TESTRUNNER_ENABLED)")
    if not has_tests(workspace):
        return TestRun(False, False, None, "", "no test files (test_*.py) in the workspace")
    name = f"aico-test-{uuid.uuid4().hex[:12]}"
    cmd = [
        "docker", "run", "--rm", "--name", name,
        "--network", "none", "--memory", "512m", "--cpus", "1", "--pids-limit", "128",
        "--read-only", "--tmpfs", "/tmp:rw,size=64m", "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
        "-v", f"{workspace.resolve()}:/work:ro", "-w", "/work",
        settings.testrunner_image,
        "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--color=no",
    ]
    try:
        proc = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=settings.testrunner_timeout_s)
    except FileNotFoundError:
        return TestRun(False, False, None, "", "Docker is not installed or not on PATH")
    except subprocess.TimeoutExpired:
        run(["docker", "rm", "-f", name], capture_output=True, text=True, timeout=60)
        return TestRun(True, False, None, f"Timed out after {settings.testrunner_timeout_s}s; container removed.")
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode == 125 or "Cannot connect to the Docker daemon" in output or "docker daemon" in output.lower():
        return TestRun(False, False, None, "", f"Docker could not start the container: {output[-300:]}")
    if len(output) > OUTPUT_CHARS:
        output = "… (start cut)\n" + output[-OUTPUT_CHARS:]
    return TestRun(True, proc.returncode == 0, proc.returncode, output)

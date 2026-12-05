"""Cross-process worker checks on the disposable PostgreSQL test database."""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.job_contract import JobSpec, JobState, StaleLease
from app.job_queue import SqlJobQueue
from app.job_queue.models import JobRow
from app.models import AuditLog

API_DIR = Path(__file__).resolve().parents[1]
WORKER = """
import sys
from threading import Event
from types import SimpleNamespace
from app.job_queue import SqlJobQueue
from app.worker_runtime import __main__ as cli

if sys.argv[1] == 'recover':
    class StopAfterRecovery(Event):
        idle_waits = 0

        def wait(self, timeout=None):
            self.idle_waits += 1
            if self.idle_waits == 2:
                self.set()
            return self.is_set()

    cli.threading = SimpleNamespace(Event=StopAfterRecovery)
    raise SystemExit(cli.main([]))

claim = SqlJobQueue.claim

def synchronized_claim(self, *args, **kwargs):
    print('ready', flush=True)
    assert sys.stdin.readline() == 'start\\n'
    return claim(self, *args, **kwargs)

SqlJobQueue.claim = synchronized_claim
raise SystemExit(cli.main(['--once']))
"""


@pytest.fixture()
def worker_database(engine, tmp_path):
    if engine.dialect.name != "postgresql":
        pytest.skip("requires disposable PostgreSQL via TEST_DATABASE_URL")

    vault = tmp_path / "worker-vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Test note\n\nOne durable sync.\n", encoding="utf-8")
    env = {
        **os.environ,
        "DATABASE_URL": engine.url.render_as_string(hide_password=False),
        "BRAIN_DIR": str(vault),
        "EMBEDDINGS_ENABLED": "false",
        "MODEL_MODE": "mock",
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "",
        "TESTRUNNER_ENABLED": "false",
        "WORKER_KINDS": "brain.sync",
        "WORKER_QUEUE_FACTORY": "app.job_queue:default_queue",
    }
    return sessionmaker(bind=engine, expire_on_commit=False), env


def assert_durable_sync(sessions, job_id, attempts, actor):
    with sessions() as session:
        row = session.get(JobRow, job_id)
        assert row.state == JobState.SUCCEEDED.value
        assert row.attempts == attempts
        assert row.result["added"] == 1
        actors = session.scalars(select(AuditLog.actor).where(AuditLog.action == "brain.synced")).all()
        assert actors == [actor]
        return dict(row.result)


def test_expired_lease_is_reclaimed_by_another_worker_process(worker_database):
    sessions, env = worker_database
    claim_time = datetime.now(timezone.utc) - timedelta(minutes=1)
    queue_a = SqlJobQueue(sessions, now=lambda: claim_time)
    job = queue_a.enqueue(JobSpec(kind="brain.sync", idempotency_key="worker-recovery"))
    lease_a = queue_a.claim("worker-a", lease_seconds=10)
    assert lease_a is not None and lease_a.job.id == job.id

    completed = subprocess.run(
        [sys.executable, "-c", WORKER, "recover"],
        cwd=API_DIR, env={**env, "WORKER_ID": "worker-b"},
        capture_output=True, text=True, timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    result = assert_durable_sync(sessions, job.id, 2, "worker:worker-b")

    queue_a = SqlJobQueue(sessions)
    with pytest.raises(StaleLease):
        queue_a.heartbeat(lease_a)
    with pytest.raises(StaleLease):
        queue_a.complete(lease_a, {"added": 999})
    assert assert_durable_sync(sessions, job.id, 2, "worker:worker-b") == result


def test_two_worker_processes_produce_one_durable_sync(worker_database):
    sessions, env = worker_database
    job = SqlJobQueue(sessions).enqueue(JobSpec(kind="brain.sync", idempotency_key="worker-race"))
    workers = {}
    with ThreadPoolExecutor(max_workers=2) as startup:
        try:
            for worker_id in ("worker-a", "worker-b"):
                workers[worker_id] = subprocess.Popen(
                    [sys.executable, "-c", WORKER, "race"],
                    cwd=API_DIR, env={**env, "WORKER_ID": worker_id},
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
            ready = [startup.submit(worker.stdout.readline) for worker in workers.values()]
            for line in ready:
                assert line.result(timeout=60) == "ready\n"
            for worker in workers.values():
                worker.stdin.write("start\n")
                worker.stdin.flush()
            winners = []
            for worker_id, worker in workers.items():
                stdout, stderr = worker.communicate(timeout=60)
                assert worker.returncode == 0, stderr
                if stdout.strip() != "nothing to do":
                    winners.append(worker_id)
            assert len(winners) == 1
            assert_durable_sync(sessions, job.id, 1, f"worker:{winners[0]}")
        finally:
            for worker in workers.values():
                if worker.poll() is None:
                    worker.kill()
            for worker in workers.values():
                worker.wait()
                for pipe in (worker.stdin, worker.stdout, worker.stderr):
                    pipe.close()

"""Worker and scheduler wait for PostgreSQL at start instead of crashing (PC-start race, 9-12 Dec 2026)."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from app.db import wait_for_database


class FlakyEngine:
    def __init__(self, failures):
        self.failures = failures
        self.calls = 0

    def connect(self):
        self.calls += 1
        if self.calls <= self.failures:
            raise OperationalError("SELECT 1", {}, ConnectionError("starting up"))
        return create_engine("sqlite://").connect()


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_answers_at_once():
    assert wait_for_database(create_engine("sqlite://"), sleep=pytest.fail)


def test_waits_until_the_database_answers(caplog):
    import logging
    clock, flaky = Clock(), FlakyEngine(failures=3)
    log = logging.getLogger("test.wait")
    with caplog.at_level(logging.INFO, logger="test.wait"):
        assert wait_for_database(flaky, timeout_s=60, interval_s=5, log=log, sleep=clock.sleep, clock=clock)
    assert flaky.calls == 4 and clock.now == 15
    messages = [r.getMessage() for r in caplog.records]
    assert len([m for m in messages if "not answering yet" in m]) == 1 and "database answers now" in messages


def test_gives_up_after_the_timeout():
    clock, flaky = Clock(), FlakyEngine(failures=10**6)
    assert not wait_for_database(flaky, timeout_s=30, interval_s=5, sleep=clock.sleep, clock=clock)
    assert clock.now == 30


def test_other_errors_are_not_swallowed():
    class Broken:
        def connect(self):
            raise RuntimeError("bug")
    with pytest.raises(RuntimeError):
        wait_for_database(Broken(), sleep=pytest.fail)

"""Budget reservation: N workers running at once can never cross $1/request, $5/day or $40/month together."""
import threading

import pytest
from sqlalchemy import func, select

from app import budget
from app.adapters.base import BudgetExceeded
from app.budget import Meter
from app.job_contract import JobState
from app.models import ModelUsage
from app.worker_runtime.budget_guard import RESERVATION_PROVIDER, ReservingMeter

from fakes_jobqueue import FakeJobQueue
from worker_helpers import MAX_TOKENS, PRICED_MODEL, Models, enqueue, make_worker, sessions, submit

EST = Meter(None).estimate(PRICED_MODEL, 3000, MAX_TOKENS)  # about $0.40


def set_caps(db, monthly=40.0, daily=5.0, per_request=1.0):
    budget.set_caps(db, {"monthly_usd": monthly, "daily_usd": daily, "per_request_usd": per_request}, "founder")
    db.commit()


def total(db, **where):
    q = select(func.coalesce(func.sum(ModelUsage.cost_usd), 0.0))
    for k, v in where.items():
        q = q.where(getattr(ModelUsage, k) == v)
    db.expire_all()
    return float(db.scalar(q))


def test_plain_meter_lets_two_workers_pass_the_same_check(db, engine):
    """The gap this lane closes: without reservation both calls pass a check only one fits in."""
    set_caps(db, daily=EST * 1.5)
    s = sessions(engine)
    sa, sb = s(), s()
    a, b = Meter(sa), Meter(sb)
    a.guard(PRICED_MODEL, 3000, MAX_TOKENS)
    b.guard(PRICED_MODEL, 3000, MAX_TOKENS)  # passes too: nothing was recorded yet
    sa.close()
    sb.close()


def test_reservation_makes_the_second_worker_wait_for_budget(db, engine):
    set_caps(db, daily=EST * 1.5)
    s = sessions(engine)
    a, b = ReservingMeter(None, s), ReservingMeter(None, s)
    a.bind(None, 1)
    b.bind(None, 2)
    a.guard(PRICED_MODEL, 3000, MAX_TOKENS)
    with pytest.raises(BudgetExceeded, match="daily"):
        b.guard(PRICED_MODEL, 3000, MAX_TOKENS)  # a's open reservation counts
    a.record("research", "anthropic", PRICED_MODEL, {"output_tokens": 100}, cost=0.05)
    assert total(db, provider=RESERVATION_PROVIDER) == 0  # replaced by the real cost
    b.guard(PRICED_MODEL, 3000, MAX_TOKENS)  # now there is room
    b.release_pending()  # the call failed: nothing is counted
    assert total(db) == pytest.approx(0.05)


def test_failed_call_frees_its_reservation_at_the_next_guard(db, engine):
    set_caps(db, daily=EST * 1.5)
    s = sessions(engine)
    m = ReservingMeter(None, s)
    m.bind(None, 1)
    m.guard(PRICED_MODEL, 3000, MAX_TOKENS)
    m.guard(PRICED_MODEL, 3000, MAX_TOKENS)  # previous call never reported: its reservation is freed first
    assert db.scalar(select(func.count()).select_from(ModelUsage)) == 1


def test_many_threads_reserving_at_once_never_cross_the_cap(db, engine):
    set_caps(db, daily=5.0, per_request=100)
    s = sessions(engine)
    errors = []

    def spend(root_id):
        m = ReservingMeter(None, s)
        m.bind(None, root_id)
        try:
            while True:
                est = m.guard(PRICED_MODEL, 3000, MAX_TOKENS)
                m.record("research", "anthropic", PRICED_MODEL, {}, cost=est)  # worst case: real = estimate
        except BudgetExceeded:
            pass
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=spend, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors
    spent = total(db)
    assert spent <= 5.0
    assert spent > 5.0 - 2 * EST  # and the budget was really used, not refused early


@pytest.mark.parametrize("caps,limit", [
    ({"monthly": 40.0, "daily": 5.0}, 5.0),     # the daily cap binds
    ({"monthly": 2.0, "daily": 5.0}, 2.0),      # the monthly cap binds
])
def test_concurrent_workers_respect_every_cap(db, engine, caps, limit):
    set_caps(db, per_request=1.0, **caps)
    q, models = FakeJobQueue(), Models()
    roots = [submit(db, f"Request {i}") for i in range(8)]
    for rid in roots:
        enqueue(q, rid)
    errors = []

    def work(i):
        w = make_worker(engine, q, models, wid=f"w{i}")
        try:
            while w.run_once() is not None:
                pass
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors
    assert all(j.state in (JobState.SUCCEEDED, JobState.FAILED) for j in q.jobs())
    for rid in roots:
        assert total(db, root_id=rid) <= 1.0 + 1e-9  # $1 per request
    assert total(db) <= limit + 1e-9               # $5 per day / $40 (here $2) per month
    assert total(db, provider=RESERVATION_PROVIDER) == 0
    # the caps did stop work (the test would be meaningless if nothing was refused)
    assert any(j.state == JobState.FAILED for j in q.jobs())

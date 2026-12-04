"""Spend tracking and hard caps for real model calls.

Every live call goes through Meter.guard() BEFORE it is sent (worst-case cost estimate against
the monthly, daily and per-request caps) and Meter.record() AFTER (actual tokens and cost from
the provider's usage report). Caps of 0 mean no real spending at all.
"""
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import pricing
from .adapters.base import BudgetExceeded, NotConfigured
from .audit import record
from .config import settings
from .models import ModelUsage, Setting, utcnow

CAP_KEYS = ("monthly_usd", "daily_usd", "per_request_usd")
CHARS_PER_TOKEN = 3  # conservative: real text averages closer to 4 chars per token


def get_caps(db: Session) -> dict[str, float]:
    caps = {
        "monthly_usd": settings.budget_monthly_usd,
        "daily_usd": settings.budget_daily_usd,
        "per_request_usd": settings.budget_per_request_usd,
    }
    row = db.get(Setting, "budget")
    if row is not None:
        caps.update({k: float(v) for k, v in row.value.items() if k in CAP_KEYS})
    return caps


def set_caps(db: Session, caps: dict[str, float], actor: str) -> dict[str, float]:
    old = get_caps(db)
    new = {**old, **{k: float(v) for k, v in caps.items() if k in CAP_KEYS}}
    row = db.get(Setting, "budget")
    if row is None:
        db.add(Setting(key="budget", value=new))
    else:
        row.value = new
    record(db, actor, "budget.changed", "settings:budget", {"old": old, "new": new})
    return new


def _period_starts(now: datetime) -> tuple[datetime, datetime]:
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return day.replace(day=1), day


def spent(db: Session, since: datetime | None = None, root_id: int | None = None) -> float:
    q = select(func.coalesce(func.sum(ModelUsage.cost_usd), 0.0))
    if since is not None:
        q = q.where(ModelUsage.ts >= since)
    if root_id is not None:
        q = q.where(ModelUsage.root_id == root_id)
    return float(db.scalar(q) or 0.0)


def summary(db: Session) -> dict:
    now = datetime.now(timezone.utc)
    month, day = _period_starts(now)
    by_agent = db.execute(
        select(ModelUsage.agent_key, ModelUsage.provider, ModelUsage.model,
               func.count(), func.sum(ModelUsage.cost_usd))
        .where(ModelUsage.ts >= month)
        .group_by(ModelUsage.agent_key, ModelUsage.provider, ModelUsage.model)
    ).all()
    return {
        "caps": get_caps(db),
        "spent_month_usd": round(spent(db, month), 4),
        "spent_today_usd": round(spent(db, day), 4),
        "month_by_agent": [
            {"agent": a, "provider": p, "model": m, "calls": n, "cost_usd": round(float(c or 0), 4)}
            for a, p, m, n, c in by_agent
        ],
    }


class Meter:
    """Bound to one orchestrator run; the orchestrator sets task_id/root_id before each call."""

    def __init__(self, db: Session):
        self.db = db
        self.task_id: int | None = None
        self.root_id: int | None = None

    def bind(self, task_id: int | None, root_id: int | None) -> None:
        self.task_id, self.root_id = task_id, root_id

    def estimate(self, model: str, prompt_chars: int, max_output_tokens: int) -> float:
        try:
            p = pricing.price_of(model)
        except pricing.UnknownModelPrice as e:
            raise NotConfigured(str(e)) from None
        input_tokens = prompt_chars // CHARS_PER_TOKEN + 50
        return (input_tokens * p.input + max_output_tokens * p.output) / 1_000_000

    def guard(self, model: str, prompt_chars: int, max_output_tokens: int) -> float:
        """Refuse the call if its worst-case cost could cross any cap. Returns the estimate."""
        est = self.estimate(model, prompt_chars, max_output_tokens)
        caps = get_caps(self.db)
        month, day = _period_starts(datetime.now(timezone.utc))
        checks = [
            ("monthly", caps["monthly_usd"], spent(self.db, month)),
            ("daily", caps["daily_usd"], spent(self.db, day)),
        ]
        if self.root_id is not None:
            checks.append(("per-request", caps["per_request_usd"], spent(self.db, root_id=self.root_id)))
        for name, cap, used in checks:
            if cap <= 0:
                raise BudgetExceeded(f"no {name} budget is set, so real model calls are not allowed")
            if used + est > cap:
                raise BudgetExceeded(
                    f"{name} budget would be exceeded: spent ${used:.4f} + this call up to ${est:.4f} "
                    f"> cap ${cap:.2f}")
        return est

    def record(self, agent_key: str, provider: str, model: str, usage: dict,
               cost: float | None = None, note: str = "") -> float:
        if cost is None:
            cost = pricing.cost_usd(model, usage)
        self.db.add(ModelUsage(
            ts=utcnow(), task_id=self.task_id, root_id=self.root_id, agent_key=agent_key,
            provider=provider, model=model,
            input_tokens=int(usage.get("input_tokens", 0)), output_tokens=int(usage.get("output_tokens", 0)),
            cache_read_tokens=int(usage.get("cache_read_tokens", 0)),
            cache_write_tokens=int(usage.get("cache_write_tokens", 0)),
            cost_usd=cost, note=note[:200],
        ))
        self.db.flush()
        return cost

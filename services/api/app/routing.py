"""Model routing by complexity, cost and privacy (Milestone 5, phase 5.7).

Each agent keeps its own model (the *default* route, `PATCH /agents/{key}`). The founder may add two
more routes per agent (`PUT /agents/{key}/routes`):

    cheap    a cheaper model for simple steps and for when the day's budget is running low
    private  a model for private material (for example a local model, once the founder has approved
             installing one); used only for steps marked private

Before every model call the orchestrator asks `choose()` which route to use. The rules, in order:

1. privacy   the request or step is marked private (`[private]`) or mentions personal data words
             -> `private` if configured and usable; otherwise the default, and the decision says so
2. cost      today's spend is at or above COST_PRESSURE of the daily cap -> `cheap` if configured
3. complexity a review, or a short step with no code or build work -> `cheap` if configured
4. otherwise the default

No routes set means no change at all (every call uses the agent's own model, as before). A route is
used only when its provider is switched on (LIVE_PROVIDERS) and its model has a price, so the budget
caps always apply; otherwise the call keeps the default. A `local` private route can be saved but is
not used until a local model is installed (founder approval) and its adapter ships. Every choice that is not the default is
audited as `model.routed` with its reason, so the founder can see why a model was picked.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from . import pricing
from .audit import record
from .models import Setting

ROUTES_KEY = "model_routes"
ROUTE_NAMES = ("cheap", "private")
PROVIDERS = ("anthropic", "openai", "local")
ROUTABLE = ("anthropic", "openai", "mock")  # agents whose calls are plain model calls (not a tool runner)
COST_PRESSURE = 0.8
SHORT_STEP_CHARS = 1500
PRIVATE_MARK = "[private]"
_PRIVATE_WORDS = re.compile(r"\b(personal data|customer (?:list|data|emails?)|phone numbers?|home address|"
                            r"passport|medical|salary|bank details|iban)\b", re.IGNORECASE)
_HEAVY_WORDS = re.compile(r"\b(code|implement|build|refactor|migration|debug|architecture|deploy)\b",
                          re.IGNORECASE)


class RouteError(ValueError):
    pass


def _all(db: Session) -> dict[str, dict[str, dict[str, str]]]:
    row = db.get(Setting, ROUTES_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def routes(db: Session, agent_key: str) -> dict[str, dict[str, str]]:
    return dict(_all(db).get(agent_key) or {})


def set_routes(db: Session, agent_key: str, new: dict[str, Any], actor: str) -> dict[str, dict[str, str]]:
    """Replace one agent's extra routes. Each: {"provider": ..., "model_id": ...}; null/absent removes it."""
    clean: dict[str, dict[str, str]] = {}
    for name, r in (new or {}).items():
        if name not in ROUTE_NAMES:
            raise RouteError(f"unknown route {name!r} (use {', '.join(ROUTE_NAMES)})")
        if not r:
            continue
        provider, model = str(r.get("provider") or ""), str(r.get("model_id") or "")
        if provider not in PROVIDERS:
            raise RouteError(f"{name}: unknown provider {provider!r}")
        if provider == "local":
            if name != "private":
                raise RouteError("a local model can only be the private route")
        else:
            try:
                pricing.price_of(model)
            except pricing.UnknownModelPrice:
                raise RouteError(f"{name}: model {model!r} has no price, so the budget caps could not apply")
        clean[name] = {"provider": provider, "model_id": model}
    state = _all(db)
    state[agent_key] = clean
    row = db.get(Setting, ROUTES_KEY)
    if row is None:
        db.add(Setting(key=ROUTES_KEY, value=state))
    else:
        row.value = state
    record(db, actor, "agent.routes_changed", f"agent:{agent_key}", {"routes": clean})
    db.commit()
    return clean


def _pressure(db: Session) -> float:
    from .budget import _period_starts, get_caps, spent
    cap = float(get_caps(db).get("daily_usd") or 0)
    if cap <= 0:
        return 0.0
    _, day = _period_starts(datetime.now(timezone.utc))
    return spent(db, day) / cap


def is_private(*texts: str) -> bool:
    joined = "\n".join(t or "" for t in texts)
    return PRIVATE_MARK in joined.lower() or bool(_PRIVATE_WORDS.search(joined))


def is_simple(kind: str, *texts: str) -> bool:
    if kind == "plan":
        return False  # planning shapes the whole request: never the cheap model for complexity alone
    if kind == "review":
        return True
    joined = "\n".join(t or "" for t in texts)
    return len(joined) <= SHORT_STEP_CHARS and not _HEAVY_WORDS.search(joined)


def choose(db: Session, agent: dict[str, Any], *, call: str, kind: str = "work", texts: tuple[str, ...] = (),
           private_texts: tuple[str, ...] = (), live: set[str] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """-> (agent dict to call with, decision). `texts` = the step itself (privacy and complexity);
    `private_texts` = the rest of what is sent (earlier results, memory, reviewed work; privacy only).
    `live` = providers switched on; None = every provider."""
    extra = routes(db, agent.get("key", ""))
    default = {"route": "default", "provider": agent.get("model_provider"), "model_id": agent.get("model_id")}
    if not extra:
        return agent, {**default, "reason": "no routes set"}
    if agent.get("model_provider") not in ROUTABLE:
        # e.g. the Developer's Claude Code runner edits files, runs tests and opens PRs; a chat model
        # cannot, so a runner is never swapped for another provider
        return agent, {**default, "reason": "runner keeps its own tools"}

    def usable(name: str) -> bool:
        r = extra.get(name)
        if not r or r["provider"] == "local":  # no local adapter until the founder approves an install
            return False
        return live is None or r["provider"] in live

    def use(name: str, reason: str) -> tuple[dict[str, Any], dict[str, Any]]:
        r = extra[name]
        decision = {"route": name, "provider": r["provider"], "model_id": r["model_id"], "reason": reason,
                    "call": call, "default": f"{default['provider']}/{default['model_id']}"}
        record(db, "system", "model.routed", f"agent:{agent.get('key')}", decision)
        return {**agent, "model_provider": r["provider"], "model_id": r["model_id"], "route": name}, decision

    if is_private(*texts, *private_texts):
        if usable("private"):
            return use("private", "private material")
        decision = {**default, "reason": "private material, but no usable private route", "call": call}
        record(db, "system", "model.routed", f"agent:{agent.get('key')}", decision)  # visible, not silent
        return agent, decision
    pressure = _pressure(db)
    if pressure >= COST_PRESSURE and usable("cheap"):
        return use("cheap", f"today's spend at {pressure:.0%} of the daily cap")
    if is_simple(kind, *texts) and usable("cheap"):
        return use("cheap", "review" if kind == "review" else "short step without code or build work")
    return agent, {**default, "reason": "complex step" if extra else "no routes set"}

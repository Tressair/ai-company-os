"""Milestone 5, phase 5.7: model routing by complexity, cost and privacy (mock, $0)."""
import pytest

from app import routing
from app.config import settings
from app.models import ModelUsage, utcnow


def submit(client, text):
    r = client.post("/requests", json={"project_key": "os", "text": text})
    assert r.status_code == 201, r.text
    return r.json()


def routed(client):
    return [a["details"] for a in client.get("/audit", params={"action": "model.routed", "limit": 200}).json()]


def agent(key="qa"):
    return {"key": key, "model_provider": "anthropic", "model_id": "claude-sonnet-5-5"}


def test_no_routes_means_no_change(db):
    a, d = routing.choose(db, agent(), call="review", kind="review", texts=("check it",))
    assert a == agent() and d["route"] == "default" and d["reason"] == "no routes set"


def test_review_and_short_steps_go_cheap_complex_steps_stay(db):
    routing.set_routes(db, "qa", {"cheap": {"provider": "anthropic", "model_id": "claude-haiku-5-5"}}, "founder")
    a, d = routing.choose(db, agent(), call="review", kind="review", texts=("check the page",))
    assert a["model_id"] == "claude-haiku-5-5" and d["route"] == "cheap" and d["reason"] == "review"
    a, d = routing.choose(db, agent(), call="work", kind="work", texts=("Implement the login code",))
    assert a["model_id"] == "claude-sonnet-5-5" and d["reason"] == "complex step"
    a, d = routing.choose(db, agent(), call="plan", kind="plan", texts=("Write a note",))
    assert d["route"] == "default"  # planning is never cheap for being short


def test_cost_pressure_picks_cheap_even_for_complex_steps(db, monkeypatch):
    monkeypatch.setattr(settings, "budget_daily_usd", 5.0)
    routing.set_routes(db, "qa", {"cheap": {"provider": "anthropic", "model_id": "claude-haiku-5-5"}}, "founder")
    db.add(ModelUsage(ts=utcnow(), agent_key="qa", provider="anthropic", model="claude-sonnet-5-5", cost_usd=4.5))
    db.commit()
    a, d = routing.choose(db, agent(), call="work", kind="work", texts=("Implement the login code",))
    assert d["route"] == "cheap" and "90%" in d["reason"]


def test_private_material_uses_private_route_or_says_why_not(db):
    routing.set_routes(db, "qa", {"private": {"provider": "openai", "model_id": "gpt-6-luna"},
                                  "cheap": {"provider": "anthropic", "model_id": "claude-haiku-5-5"}}, "founder")
    a, d = routing.choose(db, agent(), call="review", kind="review", texts=("[private] check the customer list",))
    assert d["route"] == "private" and a["model_provider"] == "openai"
    # a local private route is saved but not used until a local model is installed
    routing.set_routes(db, "qa", {"private": {"provider": "local", "model_id": "llama"}}, "founder")
    a, d = routing.choose(db, agent(), call="review", kind="review", texts=("salary review [private]",))
    assert a == agent() and d["reason"] == "private material, but no usable private route"


def test_route_whose_provider_is_off_is_not_used(db):
    routing.set_routes(db, "qa", {"cheap": {"provider": "openai", "model_id": "gpt-6-luna"}}, "founder")
    a, d = routing.choose(db, agent(), call="review", kind="review", texts=("x",), live={"anthropic"})
    assert a == agent() and d["route"] == "default"


def test_bad_routes_are_refused(client):
    r = client.put("/agents/qa/routes", json={"cheap": {"provider": "anthropic", "model_id": "no-such-model"}})
    assert r.status_code == 422 and "no price" in r.text
    r = client.put("/agents/qa/routes", json={"cheap": {"provider": "local", "model_id": "llama"}})
    assert r.status_code == 422
    r = client.put("/agents/qa/routes", json={"cheap": {"provider": "acme", "model_id": "x"}})
    assert r.status_code == 422
    assert client.put("/agents/nobody/routes", json={}).status_code == 404
    with pytest.raises(routing.RouteError):
        routing.set_routes(None, "qa", {"fast": {"provider": "anthropic", "model_id": "claude-haiku-5-5"}}, "f")


def test_requests_log_routing_decisions_and_ops_shows_routes(client):
    r = client.put("/agents/qa/routes", json={"cheap": {"provider": "anthropic", "model_id": "claude-haiku-5-5"}})
    assert r.status_code == 200 and r.json()["routes"]["cheap"]["model_id"] == "claude-haiku-5-5"
    submit(client, "Build a landing page for the company")
    decisions = routed(client)
    assert decisions and all(d["route"] == "cheap" and d["reason"] == "review" for d in decisions)
    got = client.get("/agents/qa/routes").json()
    assert got["decisions"] and got["routes"]["cheap"]["provider"] == "anthropic"
    ops = {a["key"]: a for a in client.get("/ops").json()["agents"]}
    assert ops["qa"]["routes"]["cheap"]["model_id"] == "claude-haiku-5-5" and ops["developer"]["routes"] == {}
    audit = client.get("/audit", params={"action": "agent.routes_changed"}).json()
    assert audit


def test_private_material_in_what_is_sent_counts(db):
    routing.set_routes(db, "qa", {"private": {"provider": "openai", "model_id": "gpt-6-luna"},
                                  "cheap": {"provider": "anthropic", "model_id": "claude-haiku-5-5"}}, "founder")
    a, d = routing.choose(db, agent(), call="review", kind="review", texts=("check the page",),
                          private_texts=('{"body": "the customer list is attached [private]"}',))
    assert d["route"] == "private"


def test_missing_private_route_is_recorded(client, db):
    routing.set_routes(db, "qa", {"private": {"provider": "local", "model_id": "llama"}}, "founder")
    routing.choose(db, agent(), call="review", kind="review", texts=("[private] salary review",))
    db.commit()
    got = client.get("/agents/qa/routes").json()["decisions"]
    assert got and got[0]["reason"] == "private material, but no usable private route"


def test_tool_runner_is_never_rerouted(client, db):
    r = client.put("/agents/developer/routes", json={"cheap": {"provider": "anthropic", "model_id": "claude-haiku-5-5"}})
    assert r.status_code == 422 and "tool runner" in r.text
    routing.set_routes(db, "developer", {"cheap": {"provider": "anthropic", "model_id": "claude-haiku-5-5"}}, "x")
    dev = {"key": "developer", "model_provider": "claude-code", "model_id": "local"}
    a, d = routing.choose(db, dev, call="work", kind="work", texts=("fix typo",))
    assert a == dev and d["reason"] == "runner keeps its own tools"

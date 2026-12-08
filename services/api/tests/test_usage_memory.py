"""Milestone 5, phase 5.8: token usage per model, routing decisions and memory activity (mock, $0)."""
from app import analytics, routing
from app.audit import record
from app.models import ModelUsage, utcnow


def agent(key="qa"):
    return {"key": key, "model_provider": "anthropic", "model_id": "claude-sonnet-5-5"}


def test_usage_is_split_by_model_with_tokens_and_agents(db):
    for model, agent_key, tin, tout, cost in [("claude-sonnet-5-5", "qa", 100, 50, 0.01),
                                              ("claude-sonnet-5-5", "dev", 200, 70, 0.02),
                                              ("claude-haiku-5-5", "qa", 40, 10, 0.001)]:
        db.add(ModelUsage(ts=utcnow(), agent_key=agent_key, provider="anthropic", model=model,
                          input_tokens=tin, output_tokens=tout, cache_read_tokens=5, cost_usd=cost))
    db.commit()
    by_model = analytics.summary(db, 7)["api_usage"]["by_model"]
    sonnet = next(m for m in by_model if m["model"] == "claude-sonnet-5-5")
    assert sonnet["calls"] == 2 and sonnet["input_tokens"] == 300 and sonnet["output_tokens"] == 120
    assert sonnet["cache_read_tokens"] == 10 and sonnet["agents"] == ["dev", "qa"]
    assert by_model[0]["model"] == "claude-sonnet-5-5"  # most expensive first
    assert sum(m["calls"] for m in by_model) == 3


def test_routing_decisions_are_counted_with_reasons(db):
    routing.set_routes(db, "qa", {"cheap": {"provider": "anthropic", "model_id": "claude-haiku-5-5"}}, "founder")
    routing.choose(db, agent(), call="review", kind="review", texts=("check the page",))
    routing.choose(db, agent(), call="work", kind="work", texts=("Implement the login code",))  # default: not logged
    db.commit()
    r = analytics.summary(db, 7)["routing"]
    assert r["routed"] == 1 and r["by_route"] == {"cheap": 1} and r["by_reason"] == {"review": 1}
    assert r["recent"][0]["agent"] == "qa" and r["recent"][0]["model"] == "anthropic/claude-haiku-5-5"


def test_memory_activity_counts_buckets_and_lists_recent(db):
    record(db, "agent:dev", "brain.note_written", "knowledge:1", {"path": "Notes/a.md", "kind": "note"})
    record(db, "founder", "brain.proposal_approved", "knowledge:1", {"from": "Proposals/a.md", "to": "Notes/a.md"})
    record(db, "founder", "knowledge.status_changed", "knowledge:2", {"old": "assumption", "new": "verified"})
    record(db, "founder", "knowledge.status_changed", "knowledge:3", {"old": "verified", "new": "assumption"})
    record(db, "system", "brain.synced", "brain", {"added": 2, "updated": 1})
    record(db, "system", "brain.sync_failed", "brain", {"error": "vault missing"})
    record(db, "system", "task.completed", "task:1", {})  # not memory
    db.commit()
    m = analytics.memory_activity(db, 7)
    assert m["totals"]["written"] == 1 and m["totals"]["approved"] == 2  # proposal + upgrade to verified
    assert m["totals"]["changed"] == 1  # a downgrade is not an approval
    assert m["totals"]["synced"] == 1 and m["totals"]["failed"] == 1
    assert sum(d["written"] for d in m["daily"]) == 1 and len(m["daily"]) == 7
    assert [e["action"] for e in m["recent"]][:2] == ["brain.sync_failed", "brain.synced"]
    assert "added: 2" in m["recent"][1]["summary"] and "path: Notes/a.md" in m["recent"][5]["summary"]
    assert all(e["action"] != "task.completed" for e in m["recent"])


def test_memory_activity_endpoint(client):
    r = client.get("/analytics/memory", params={"days": 30, "limit": 5})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["window_days"] == 30 and set(body["totals"]) >= {"written", "approved", "synced", "failed"}
    assert client.get("/analytics", params={"days": 7}).json()["routing"]["routed"] >= 0

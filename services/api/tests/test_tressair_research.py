"""Milestone 7.6: TRESSAIR research requests (planned, then wait for Start) and the weekly vault note."""
from datetime import datetime, timezone

from app import shopify, tressair_research
from app.config import settings


def test_research_request_waits_for_start_and_says_proposals_only(client):
    keys = {t["key"] for t in client.get("/tressair/research").json()}
    assert {"product-research", "stock-advice", "support-drafts"} <= keys
    r = client.post("/tressair/research/stock-advice", json={"note": "focus on the new brush"})
    assert r.status_code == 201
    body = r.json()
    assert "PROPOSALS ONLY" in body["description"] and "new brush" in body["description"]
    assert body["status"] not in ("in_progress", "done")  # plan review: waits for the founder's Start
    assert client.post("/tressair/research/nope").status_code == 404


def test_weekly_note_from_the_summaries(db):
    assert tressair_research.weekly_note(db, settings) == {"skipped": "no store or n8n summary yet"}
    shopify.keep(db, {"fetched_at": "2026-12-08T10:00:00+00:00", "shop": {"currency": "EUR"},
                      "sales": {"last_24h": {"orders": 1, "total": "5.00"}, "last_7d": {"orders": 2, "total": "9.00"},
                                "last_30d": {"orders": 3, "total": "12.00"}},
                      "products": {"total": 3, "active": 2, "draft": 1, "recent": []},
                      "low_stock": {"threshold": 5, "items": [{"product": "Brush", "quantity": 1}]}})
    out = tressair_research.weekly_note(db, settings, now=datetime(2026, 12, 8, 12, tzinfo=timezone.utc))
    assert out["note"].startswith("Projects/")
    text = (settings.brain_dir / out["note"]).read_text(encoding="utf-8")
    assert "2 orders, 9.00 EUR" in text and "Brush: 1" in text and "Waiting for the founder (or being sent): 0" in text
    assert "summary of 2026-12-08 10:00 UTC" in text   # the summary's own time, not the note's


def test_weekly_note_does_not_pass_off_old_numbers_as_this_week(db):
    from app import n8n
    shopify.keep(db, {"fetched_at": "2026-12-01T10:00:00+00:00", "error": "Shopify refused the key (HTTP 401).",
                      "shop": {"currency": "EUR"}, "sales": {"last_7d": {"orders": 2, "total": "9.00"},
                                                             "last_30d": {"orders": 3, "total": "12.00"}},
                      "products": {"total": 3, "active": 2, "draft": 1}, "low_stock": {"threshold": 5, "items": []}})
    n8n.keep(db, {"generated_at": "2026-12-14T06:30:00+00:00", "counts": {"workflows": 30, "on": 2},
                  "failures_24h": [{"workflow": "x"}] * 20, "failures_24h_count": 57})
    out = tressair_research.weekly_note(db, settings, now=datetime(2026, 12, 14, 7, tzinfo=timezone.utc))
    text = (settings.brain_dir / out["note"]).read_text(encoding="utf-8")
    assert "9.00 EUR" not in text and "too old for this week" in text and "HTTP 401" in text
    assert "Failed runs in the last 24 hours: 57" in text

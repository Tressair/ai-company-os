import json
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.tressair_status import read_snapshot


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_tressair_snapshot_projects_only_founder_status_fields(client, tmp_path, monkeypatch, encoding):
    path = tmp_path / "dashboard.json"
    payload = {
        "generated_at": "2026-12-05T09:00:00Z",
        "sample": True,
        "control": {"paused": True, "dashboard_secret": "private"},
        "jobs": [
            {"id": "1", "job": "Daily report", "chief": "Operations", "workflow_id": "workflow-123",
             "enabled": False, "last_run": "2026-12-04T10:00:00Z", "last_note": "private"},
            {"id": "2", "job": "Order check", "enabled": True, "late": True},
        ],
        "orders": [{"customer": "private"}],
        "action_token": "private",
    }
    original = json.dumps(payload)
    path.write_text(original, encoding=encoding)
    monkeypatch.setattr(settings, "tressair_status_file", path)

    response = client.get("/connections/tressair", headers={"Authorization": "Bearer wrong"})
    assert response.status_code == 401

    response = client.get("/connections/tressair")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    # Age depends on the clock; the exact threshold is covered by test_tressair_snapshot_flags_stale_exports.
    assert isinstance(body.pop("age_hours"), (int, float))
    assert isinstance(body.pop("stale"), bool)
    assert body == {
        "status": "available", "generated_at": "2026-12-05T09:00:00+00:00",
        "sample": True, "paused": True,
        "jobs": [
            {"id": "1", "job": "Daily report", "chief": "Operations", "workflow_id": "workflow-123",
             "enabled": False, "last_run": "2026-12-04T10:00:00Z", "late": False},
            {"id": "2", "job": "Order check", "chief": None, "workflow_id": None,
             "enabled": True, "last_run": None, "late": True},
        ],
    }
    assert path.read_bytes() == original.encode(encoding)


def test_tressair_snapshot_reports_unavailable_without_leaking_source(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "tressair_status_file", None)
    assert client.get("/connections/tressair").json() == {"status": "unconfigured"}

    path = tmp_path / "private-dashboard.json"
    monkeypatch.setattr(settings, "tressair_status_file", path)
    assert client.get("/connections/tressair").json() == {"status": "unavailable"}

    path.write_text('{"control": {"paused":"false"}, "action_token":"secret"}', encoding="utf-8")
    assert client.get("/connections/tressair").json() == {"status": "unavailable"}


@pytest.mark.parametrize("timestamp_fields", [{}, {"generated_at": "invalid"}, {"generated_at": "2026-12-05T09:00:00"}])
def test_tressair_snapshot_rejects_missing_or_invalid_export_timestamp(client, tmp_path, monkeypatch, timestamp_fields):
    path = tmp_path / "dashboard.json"
    path.write_text(json.dumps({"control": {"paused": False}, "jobs": [], **timestamp_fields}), encoding="utf-8")
    monkeypatch.setattr(settings, "tressair_status_file", path)

    assert client.get("/connections/tressair").json() == {"status": "unavailable"}


@pytest.mark.parametrize("age, stale", [
    (timedelta(hours=23, minutes=59), False),
    (timedelta(days=1), False),
    (timedelta(days=1, minutes=1), True),
    (timedelta(days=3), True),
    (timedelta(hours=-2), False),  # clock skew: a snapshot "from the future" is not stale
])
def test_tressair_snapshot_flags_stale_exports(tmp_path, age, stale):
    generated = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
    path = tmp_path / "dashboard.json"
    path.write_text(json.dumps({"generated_at": generated.isoformat(), "sample": False,
                                "control": {"paused": False}, "jobs": []}), encoding="utf-8")
    result = read_snapshot(path, now=generated + age)
    assert result["stale"] is stale
    assert result["age_hours"] == round(max(age.total_seconds(), 0) / 3600, 1)

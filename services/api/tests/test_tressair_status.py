import json

import pytest

from app.config import settings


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
    assert response.json() == {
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

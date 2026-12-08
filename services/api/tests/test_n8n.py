"""Milestone 7.3: TRESSAIR automations on n8n, read-only (GET only, no execution data)."""
import json
from datetime import datetime, timezone

import httpx
import pytest
from pydantic import SecretStr

from app import integration_health as ih
from app import n8n
from app.config import settings

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
KEY = "n8n_api_test_key_value"

WORKFLOWS = [
    {"id": "w1", "name": "Tressair - Conductor (CTO)", "active": True},
    {"id": "w2", "name": "Tressair - Trend scout (CPO + CMO, daily)", "active": False},
    {"id": "w3", "name": "Someone else's flow", "active": True},
    {"id": "w4", "name": "Tressair - Old", "active": False, "isArchived": True},
]
EXECUTIONS = [
    {"id": "1", "workflowId": "w1", "status": "success", "startedAt": "2026-12-08T10:00:00Z"},
    {"id": "2", "workflowId": "w1", "status": "error", "startedAt": "2026-12-08T11:00:00Z"},
    {"id": "3", "workflowId": "w2", "status": "error", "startedAt": "2026-12-05T11:00:00Z"},  # older than 24 h
    # started 26 h ago, failed 1 h ago: counts as a failure in the last 24 h
    {"id": "5", "workflowId": "w2", "status": "error", "startedAt": "2026-12-07T10:00:00Z",
     "stoppedAt": "2026-12-08T11:00:00Z"},
    {"id": "4", "workflowId": "w3", "status": "error", "startedAt": "2026-12-08T11:30:00Z"},  # not TRESSAIR
]


class N8n:
    def __init__(self, status=200, paged=False, endless=False):
        self.status, self.paged, self.endless, self.requests = status, paged, endless, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.method == "GET" and request.url.host == "demo.app.n8n.cloud"
        assert request.headers["X-N8N-API-KEY"] == KEY
        if self.status != 200:
            return httpx.Response(self.status, json={"message": "unauthorized"})
        if request.url.path == "/api/v1/workflows":
            if self.paged and not request.url.params.get("cursor"):
                return httpx.Response(200, json={"data": WORKFLOWS[:2], "nextCursor": "p2"})
            return httpx.Response(200, json={"data": WORKFLOWS[2:] if self.paged else WORKFLOWS, "nextCursor": None})
        assert request.url.path == "/api/v1/executions"
        assert request.url.params["includeData"] == "false"
        wid = request.url.params["workflowId"]
        if self.endless:
            return httpx.Response(200, json={"data": [], "nextCursor": "more"})
        return httpx.Response(200, json={"data": [e for e in EXECUTIONS if e["workflowId"] == wid], "nextCursor": None})

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


@pytest.fixture()
def connected(monkeypatch):
    monkeypatch.setattr(settings, "n8n_base_url", "https://demo.app.n8n.cloud/")
    monkeypatch.setattr(settings, "n8n_api_key", SecretStr(KEY))
    monkeypatch.setattr(settings, "n8n_workflow_filter", "tressair")
    return settings


@pytest.mark.parametrize("paged", [False, True])
def test_snapshot_lists_tressair_workflows_last_runs_and_failures(connected, paged):
    snap = n8n.fetch_snapshot(n8n.Client(connected, http=N8n(paged=paged).client()), "tressair", NOW)
    jobs = {j["id"]: j for j in snap["jobs"]}
    assert set(jobs) == {"w1", "w2"}  # other and archived workflows left out
    assert jobs["w1"]["chief"] == "CTO" and jobs["w1"]["enabled"] is True and jobs["w1"]["failed"] is True
    assert jobs["w1"]["last_run"] == "2026-12-08T11:00:00+00:00"
    assert jobs["w2"]["enabled"] is False
    # w1 failed 1 h ago; w2's long run started 26 h ago but failed 1 h ago (counted by stoppedAt);
    # w2's run from 3 days ago and the non-TRESSAIR failure are left out
    assert sorted(f["workflow_id"] for f in snap["failures_24h"]) == ["w1", "w2"]
    assert all(f["at"].startswith("2026-12-08T11") for f in snap["failures_24h"])
    assert snap["counts"] == {"workflows": 2, "on": 1}


def test_only_https_base_urls(monkeypatch):
    monkeypatch.setattr(settings, "n8n_api_key", SecretStr(KEY))
    for bad in ("http://demo.app.n8n.cloud", "https://user:pw@demo.app.n8n.cloud", "demo.app.n8n.cloud"):
        monkeypatch.setattr(settings, "n8n_base_url", bad)
        with pytest.raises(n8n.N8nError):
            n8n.Client(settings)


def test_api_panel_uses_n8n_when_connected_and_hides_the_key(client, db, connected, monkeypatch):
    real = httpx.Client
    monkeypatch.setattr(n8n.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(N8n())))
    assert client.get("/connections/tressair").json()["status"] == "unavailable"  # not fetched yet
    body = client.post("/connections/tressair/refresh").json()
    assert body["status"] == "available" and body["source"] == "n8n" and body["paused"] is None
    assert len(body["jobs"]) == 2 and KEY not in json.dumps(body)


def test_without_n8n_the_file_is_still_used(client, monkeypatch):
    monkeypatch.setattr(settings, "n8n_base_url", "")
    assert client.get("/connections/tressair").json() == {"status": "unconfigured"}
    assert client.post("/connections/tressair/refresh").json() == {"status": "unconfigured"}


def test_refused_key_keeps_last_summary_and_health_says_so(db, connected):
    n8n.refresh(db, connected, http=N8n().client(), now=NOW)
    value = n8n.refresh(db, connected, http=N8n(status=401).client(), now=NOW)
    assert "refused" in value["error"] and len(value["jobs"]) == 2
    assert n8n.check(connected, http=N8n(status=401).client())[0] is False
    assert n8n.check(connected, http=N8n().client()) == (True, "ok, read-only")
    ok, detail = n8n.failures_check(db, connected, now=NOW)
    assert ok is False and "Conductor" in detail
    assert "n8n" in ih.FIX and "n8n_workflows" in ih.FIX


def test_refresh_job(db, connected, monkeypatch):
    from app.job_scheduler import DEFAULT_SCHEDULES
    from app.worker_runtime import system_jobs
    assert {s.key: s for s in DEFAULT_SCHEDULES}["n8n-refresh"].enabled is False
    real = httpx.Client
    monkeypatch.setattr(n8n.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(N8n())))
    assert system_jobs.n8n_refresh(db, {}, "worker")["workflows"] == 2
    monkeypatch.setattr(n8n.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(N8n(status=401))))
    with pytest.raises(system_jobs.SystemJobError, match="n8n refresh failed"):
        system_jobs.n8n_refresh(db, {}, "worker")
    monkeypatch.setattr(settings, "n8n_api_key", SecretStr(""))
    assert system_jobs.n8n_refresh(db, {}, "worker") == {"skipped": "n8n not connected"}


def test_cut_off_pages_fail_the_refresh_and_keep_the_last_summary(db, connected):
    n8n.refresh(db, connected, http=N8n().client(), now=NOW)
    value = n8n.refresh(db, connected, http=N8n(endless=True).client(), now=NOW)
    assert "more than" in value["error"] and len(value["jobs"]) == 2


def test_failures_check_ignores_old_summaries_and_expired_failures(db, connected):
    from datetime import timedelta
    n8n.refresh(db, connected, http=N8n().client(), now=NOW)
    assert n8n.failures_check(db, connected, now=NOW)[0] is False
    ok, detail = n8n.failures_check(db, connected, now=NOW + timedelta(hours=3))
    assert ok is None and "old" in detail
    snap = n8n.stored(db)
    snap["generated_at"] = (NOW + timedelta(hours=24)).isoformat()   # fresh summary, but the failure is now 25 h old
    n8n.keep(db, snap)
    assert n8n.failures_check(db, connected, now=NOW + timedelta(hours=24))[0] is True

"""TRESSAIR automations on n8n Cloud: the status side (Milestone 7, phase 7.3).

The n8n API key has read AND write scopes (founder rule 2026-12-08: no read-only setups; docs/SHOPIFY_N8N_KEYS.md).
This module is the part that reads the status; running a workflow is phase 7.4 (app/n8n_actions.py). Switching
TRESSAIR workflows on or off (publishing) stays the founder's call: this system never does it by itself.

Replaces the hand-exported status file (TRESSAIR_STATUS_FILE) with the n8n public API:

- GET /api/v1/workflows   which TRESSAIR workflows exist and whether each is on (published) or off
- GET /api/v1/executions  the last runs of the past 7 days: last run and last result per workflow, failures

The status is read with GET requests to one host (N8N_BASE_URL), with the key in the `X-N8N-API-KEY` header.
Execution data (the items a workflow handled, which can hold customer details) is never requested
(`includeData=false`).

The last summary is kept in the settings row `n8n.snapshot`; the Projects page reads it.

    uv run python -m app.n8n check       # is the key valid? how many TRESSAIR workflows, how many on
    uv run python -m app.n8n snapshot    # fetch the summary now, print and keep it
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

KEY = "n8n.snapshot"
TIMEOUT = 20.0
MAX_PAGES = 10
RUN_WINDOW = timedelta(days=7)
FAIL_WINDOW = timedelta(hours=24)
STALE_AFTER = timedelta(hours=2)        # the hourly refresh missed at least one run
FAILED = {"error", "crashed"}
_CHIEF = re.compile(r"\(([^)]*)\)\s*$")


class N8nError(Exception):
    """Plain-words reason; never contains the key."""


def _key(settings) -> str:
    v = getattr(settings, "n8n_api_key", None)
    return v.get_secret_value() if v is not None else ""


def configured(settings) -> bool:
    return bool(getattr(settings, "n8n_base_url", "")) and bool(_key(settings))


def base_url(settings) -> str:
    u = urlsplit(settings.n8n_base_url.strip())
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise N8nError("N8N_BASE_URL must be the https address of the n8n instance, e.g. https://name.app.n8n.cloud")
    return f"https://{u.hostname}" + (f":{u.port}" if u.port else "")


def _iso(v: str | None) -> datetime | None:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


class Client:
    def __init__(self, settings, http: httpx.Client | None = None):
        if not configured(settings):
            raise N8nError("n8n is not connected: N8N_BASE_URL and N8N_API_KEY are not set in .env.")
        self.base = base_url(settings) + "/api/v1"
        self.http = http or httpx.Client(timeout=TIMEOUT)
        self._headers = {"X-N8N-API-KEY": _key(settings), "Accept": "application/json"}

    def get(self, path: str, params: dict[str, Any]) -> dict:
        try:
            r = self.http.get(self.base + path, params=params, headers=self._headers)
        except httpx.HTTPError as e:
            raise N8nError(f"n8n did not answer ({type(e).__name__}).") from None
        if r.status_code in (401, 403):
            raise N8nError(f"n8n refused the API key (HTTP {r.status_code}).")
        if r.status_code != 200:
            raise N8nError(f"n8n answered HTTP {r.status_code}.")
        return r.json()

    def pages(self, path: str, params: dict[str, Any]) -> list[dict]:
        out: list[dict] = []
        cursor = None
        for _ in range(MAX_PAGES):
            body = self.get(path, {**params, **({"cursor": cursor} if cursor else {})})
            out += body.get("data") or []
            cursor = body.get("nextCursor")
            if not cursor:
                return out
        # Never store a cut-off list as if it were complete (it could hide failures): fail the
        # refresh instead, so the last good summary stays and the error shows.
        raise N8nError(f"n8n returned more than {MAX_PAGES} pages for {path}; summary not updated.")


def fetch_snapshot(client: Client, name_filter: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    needle = (name_filter or "").lower()
    flows = [w for w in client.pages("/workflows", {"limit": 250, "excludePinnedData": "true"})
             if needle in str(w.get("name", "")).lower() and not w.get("isArchived")]
    ids = {str(w["id"]) for w in flows}
    # Ask per workflow, so busy workflows outside TRESSAIR can't push TRESSAIR runs off the pages.
    since = (now - RUN_WINDOW).isoformat(timespec="seconds")
    runs = [e for wid in sorted(ids)
            for e in client.pages("/executions", {"limit": 250, "includeData": "false", "workflowId": wid,
                                                  "startedAfter": since})
            if str(e.get("workflowId")) in ids]
    last: dict[str, dict] = {}
    for e in runs:
        at = _iso(e.get("startedAt")) or _iso(e.get("stoppedAt"))
        if at is None:
            continue
        wid = str(e["workflowId"])
        if wid not in last or at > last[wid]["at"]:
            last[wid] = {"at": at, "status": e.get("status")}
    names = {str(w["id"]): w.get("name") for w in flows}
    # A failure counts from when it failed (stoppedAt): a long run that started yesterday and
    # failed a minute ago is a failure in the last 24 hours.
    def failed_at(e: dict) -> str | None:
        return e.get("stoppedAt") or e.get("startedAt")
    failures = sorted(({"workflow": names.get(str(e["workflowId"])), "workflow_id": str(e["workflowId"]),
                        "at": failed_at(e), "status": e.get("status")}
                       for e in runs if e.get("status") in FAILED
                       and (_iso(failed_at(e)) or now) >= now - FAIL_WINDOW),
                      key=lambda f: f["at"] or "", reverse=True)
    jobs = []

    def webhook(w: dict) -> dict | None:
        """The workflow's first POST webhook trigger (path only), so the founder can allow runs (phase 7.4)."""
        for node in w.get("nodes") or []:
            if node.get("type") == "n8n-nodes-base.webhook" and not node.get("disabled"):
                p = node.get("parameters") or {}
                method = str(p.get("httpMethod") or "GET").upper()
                if method == "POST" and p.get("path"):
                    return {"path": str(p["path"]), "method": method}
        return None

    for w in sorted(flows, key=lambda w: str(w.get("name"))):
        wid, name = str(w["id"]), str(w.get("name"))
        m = _CHIEF.search(name)
        lr = last.get(wid)
        jobs.append({"id": wid, "job": name, "chief": m.group(1) if m else None, "workflow_id": wid,
                     "enabled": bool(w.get("active")), "last_run": lr["at"].isoformat(timespec="seconds") if lr else None,
                     "last_status": lr["status"] if lr else None, "late": False,
                     "failed": bool(lr and lr["status"] in FAILED), "webhook": webhook(w)})
    return {"generated_at": now.isoformat(timespec="seconds"), "source": "n8n", "jobs": jobs,
            "counts": {"workflows": len(jobs), "on": sum(j["enabled"] for j in jobs)},
            "failures_24h": failures[:20], "failures_24h_count": len(failures)}


# ---------- kept in the database ----------
def stored(db) -> dict | None:
    from .models import Setting
    row = db.get(Setting, KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else None


def keep(db, value: dict) -> None:
    from .models import Setting
    row = db.get(Setting, KEY)
    if row is None:
        db.add(Setting(key=KEY, value=value))
    else:
        row.value = value
    db.commit()


def refresh(db, settings, http: httpx.Client | None = None, now: datetime | None = None) -> dict:
    from .audit import record
    now = now or datetime.now(timezone.utc)
    try:
        snap = fetch_snapshot(Client(settings, http=http), settings.n8n_workflow_filter, now)
    except N8nError as e:
        value = {**(stored(db) or {}), "error": str(e), "error_at": now.isoformat(timespec="seconds")}
        keep(db, value)
        record(db, "system", "n8n.refresh_failed", "n8n", {"error": str(e)})
        db.commit()
        return value
    keep(db, snap)
    record(db, "system", "n8n.refreshed", "n8n", {**snap["counts"], "failures_24h": len(snap["failures_24h"])})
    db.commit()
    return snap


def panel(db, settings, now: datetime | None = None) -> dict | None:
    """The Projects page's TRESSAIR jobs panel in the same shape as the old exported file
    (app/tressair_status.py), from the live summary. None = n8n not connected (the file is used)."""
    if not configured(settings):
        return None
    snap = stored(db)
    if not snap or not snap.get("generated_at"):
        return {"status": "unavailable", "source": "n8n", "error": (snap or {}).get("error") or "not fetched yet"}
    age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(snap["generated_at"])
    return {"status": "available", "source": "n8n", "generated_at": snap["generated_at"],
            "age_hours": round(max(age.total_seconds(), 0) / 3600, 1), "stale": age > STALE_AFTER,
            "sample": False, "paused": None, "jobs": snap["jobs"], "counts": snap.get("counts"),
            "failures_24h": snap.get("failures_24h", []), "error": snap.get("error")}


def check(settings, http: httpx.Client | None = None) -> tuple[bool | None, str]:
    """Integration health: the key works."""
    if not configured(settings):
        return None, "not connected"
    try:
        Client(settings, http=http).get("/workflows", {"limit": 1})
    except N8nError as e:
        return False, str(e)
    return True, "ok"


def failures_check(db, settings, now: datetime | None = None) -> tuple[bool | None, str]:
    """Integration health: no TRESSAIR workflow failed in the last 24 hours (from the last summary).
    A summary older than STALE_AFTER says nothing about now, so it gives no verdict either way."""
    if not configured(settings):
        return None, "not connected"
    snap = stored(db) or {}
    if not snap.get("generated_at"):
        return None, "no summary yet"
    now = now or datetime.now(timezone.utc)
    age = now - datetime.fromisoformat(snap["generated_at"])
    if age > STALE_AFTER:
        return None, (f"summary is {round(age.total_seconds() / 3600)} h old; turn on the n8n-refresh "
                      "schedule or check the n8n key")
    fails = [f for f in snap.get("failures_24h") or []
             if (_iso(f.get("at")) or now) >= now - FAIL_WINDOW]
    if not fails:
        return True, "no failed runs in 24 h"
    names = sorted({str(f.get("workflow")) for f in fails})
    return False, f"{len(fails)} failed run(s) in 24 h: " + ", ".join(names[:5])


def main(argv: list[str]) -> int:
    from .config import settings
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        ok, detail = check(settings)
        print(("ok: " if ok else "FAILED: ") + detail)
        return 0 if ok else 1
    if cmd == "snapshot":
        from .db import SessionLocal
        with SessionLocal() as db:
            value = refresh(db, settings)
        print(json.dumps(value, indent=2))
        return 0 if not value.get("error") else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Run approved TRESSAIR n8n workflows (Milestone 7, phase 7.4).

The Automation agent is no longer simulated once n8n is live, but it can do exactly one thing: call the webhook of a
workflow the founder put on the allow-list. Three gates, every time:

1. The allow-list (settings row `n8n.allowlist`): key -> {name, webhook_path}. Only the founder edits it
   (`PUT /n8n/allowlist/{key}` with the founder's sign-in). A step that names any other workflow is refused by policy
   before an approval is even asked.
2. Founder approval for the run (`trigger_workflow` is an external action: app/policy.py).
3. Only POST to `N8N_BASE_URL/webhook/<path>`. With `N8N_WEBHOOK_SECRET` set, it is sent in the `X-AICO-Secret`
   header so the n8n webhook can check it (Header Auth). The body carries the request and step titles, never a key.

Nothing here creates, edits, publishes or unpublishes a workflow.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import httpx

KEY = "n8n.allowlist"
ACTION = "trigger_workflow"
TIMEOUT = 60.0
_KEY = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-/]{0,120}$")


class AllowListError(ValueError):
    pass


def allowlist(db) -> dict[str, dict]:
    from .models import Setting
    row = db.get(Setting, KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def _save(db, value: dict) -> None:
    from .models import Setting
    row = db.get(Setting, KEY)
    if row is None:
        db.add(Setting(key=KEY, value=value))
    else:
        row.value = value
    db.commit()


def put(db, key: str, name: str, webhook_path: str, actor: str, workflow_id: str | None = None) -> dict:
    from .audit import record
    if not _KEY.match(key or ""):
        raise AllowListError("key: lowercase letters, digits and '-', up to 41 characters")
    # The webhook node's own path, as n8n shows it on the node (the URL is N8N_BASE_URL/webhook/<path>).
    # Taken as is: a node path may itself begin with "webhook/".
    path = (webhook_path or "").strip().strip("/")
    if not _PATH.match(path) or ".." in path:
        raise AllowListError("webhook_path: the webhook node's path (letters, digits, '-', '_', '/')")
    value = allowlist(db)
    old = value.get(key)
    wid = str(workflow_id or "")[:64] or None
    if old and old.get("workflow_id") and wid and old["workflow_id"] != wid:
        raise AllowListError(f"key '{key}' is already used by another workflow ({old.get('name')}); "
                             "remove that one first")
    value[key] = {"name": (name or key).strip()[:120], "webhook_path": path, "workflow_id": wid,
                  "approved_by": actor, "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    _save(db, value)
    record(db, actor, "n8n.allowlist_set", f"workflow:{key}", {"name": value[key]["name"], "path": path})
    db.commit()
    return value[key]


def remove(db, key: str, actor: str) -> bool:
    from .audit import record
    value = allowlist(db)
    if key not in value:
        return False
    del value[key]
    _save(db, value)
    record(db, actor, "n8n.allowlist_removed", f"workflow:{key}", {})
    db.commit()
    return True


def check_step(db, action: dict | None) -> str | None:
    """None = the step may ask for approval; else the reason it is refused."""
    if not action or action.get("type") != ACTION:
        return None
    key = str(action.get("workflow") or "")
    if not key:
        return "the step does not say which n8n workflow to run"
    if key not in allowlist(db):
        return f"n8n workflow '{key}' is not on the founder's allow-list"
    return None


def target(db, action: dict | None) -> dict | None:
    """What a run approval is for: the allow-list entry as it is now. An approval given for one target does not
    clear a run once the entry changed (edited, or removed and added again): the run asks again."""
    if not action or action.get("type") != ACTION:
        return None
    key = str(action.get("workflow") or "")
    entry = allowlist(db).get(key)
    if not entry:
        return None
    return {"workflow": key, "name": entry.get("name"), "webhook_path": entry.get("webhook_path"),
            "allowed_at": entry.get("approved_at")}


def for_agent(db) -> dict[str, dict]:
    """What the Director and the runner see: key -> {name, webhook_path}."""
    return {k: {"name": v.get("name"), "webhook_path": v.get("webhook_path")} for k, v in allowlist(db).items()}


def run(settings, entry: dict, payload: dict, http: httpx.Client | None = None) -> tuple[int, str]:
    """POST to the workflow's webhook. Returns (HTTP status, first 2,000 characters of the answer)."""
    from .n8n import base_url
    url = f"{base_url(settings)}/webhook/{entry['webhook_path']}"
    headers = {"Content-Type": "application/json"}
    secret = getattr(settings, "n8n_webhook_secret", None)
    if secret is not None and secret.get_secret_value():
        headers["X-AICO-Secret"] = secret.get_secret_value()
    client = http or httpx.Client(timeout=TIMEOUT)
    r = client.post(url, json=payload, headers=headers)
    return r.status_code, r.text[:2000]

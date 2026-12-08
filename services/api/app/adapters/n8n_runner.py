"""The Automation agent's runner (Milestone 7.4): runs one allow-listed n8n workflow per approved step, nothing
else. No model call, no cost. See app/n8n_actions.py for the gates."""
from __future__ import annotations

import httpx

from .base import AdapterError, NonRetryableError, NotConfigured


class N8nRunner:
    name = "n8n"

    def __init__(self, settings=None, http: httpx.Client | None = None):
        from ..config import settings as default
        self.s = settings or default
        self.http = http

    def plan(self, request, agents):  # the Director plans; this runner never does
        raise NonRetryableError("the n8n runner does not plan")

    def review(self, agent, task, work):
        raise NonRetryableError("the n8n runner does not review: QA does")

    def execute(self, agent: dict, task: dict, context: list[dict]) -> dict:
        from .. import n8n, n8n_actions
        if not n8n.configured(self.s):
            raise NotConfigured("n8n is not connected (N8N_BASE_URL / N8N_API_KEY).")
        action = task.get("action") or {}
        if action.get("type") != n8n_actions.ACTION:
            raise NonRetryableError("The Automation agent only runs approved n8n workflows (trigger_workflow); "
                                    "give other work to another agent.")
        key = str(action.get("workflow") or "")
        entry = (agent.get("workflows") or {}).get(key)
        if not entry:  # the orchestrator already refused this; checked again right before the call
            raise NonRetryableError(f"n8n workflow '{key}' is not on the allow-list.")
        payload = {"source": "ai-company-os", "request_id": task.get("root_id"), "task_id": task.get("id"),
                   "request": str(task.get("request", ""))[:2000], "step": task.get("title"),
                   "details": str(task.get("description", ""))[:2000]}
        try:
            status, body = n8n_actions.run(self.s, entry, payload, http=self.http)
        except httpx.HTTPError as e:
            raise AdapterError(f"n8n did not answer ({type(e).__name__})") from None
        if status >= 500 or status == 0:
            raise AdapterError(f"n8n answered HTTP {status}")
        if status >= 400:
            raise NonRetryableError(f"n8n refused the run of '{entry.get('name') or key}' (HTTP {status}): "
                                    "check the workflow's webhook and that it is published.")
        return {"summary": f"Ran n8n workflow '{entry.get('name') or key}' (HTTP {status}).",
                "body": f"n8n answered HTTP {status}:\n\n{body}", "simulated": False}

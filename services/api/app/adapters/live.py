"""Real model adapters: Anthropic (Claude) and OpenAI. Both return validated JSON.

Each call: budget guard (refused before sending if a cap could be crossed) -> provider call ->
usage recorded with its real cost -> refusal / truncation checks -> JSON parsed.
Keys come from .env via settings and are never logged.
"""
import json

from ..config import settings
from . import prompts
from .base import AdapterError, ModelRefusal, NotConfigured, OutputTruncated

PLAN_MAX_TOKENS = 12000  # Opus 5.5 always thinks; thinking tokens count as output
WORK_MAX_TOKENS = 16000  # includes any thinking; below the SDK's non-streaming limit
REVIEW_MAX_TOKENS = 8000


class _JSONAdapter:
    provider = ""

    def __init__(self, meter, client=None):
        self.meter = meter
        self._client = client

    def _call(self, agent_key: str, model: str, system: str, user: str, schema: dict, max_tokens: int) -> dict:
        """Send one request, record its usage, return the parsed JSON object."""
        raise NotImplementedError

    def _model(self, agent: dict) -> str:
        if not agent.get("model_id"):
            raise NotConfigured(f"agent '{agent['key']}' has no model set")
        return agent["model_id"]

    def _run(self, agent: dict, system: str, user: str, schema: dict, max_tokens: int) -> dict:
        model = self._model(agent)
        self.meter.guard(model, len(system) + len(user), max_tokens)
        try:
            return self._call(agent["key"], model, system, user, schema, max_tokens)
        except AdapterError:
            raise
        except Exception as e:  # noqa: BLE001 - classify provider errors
            raise classify_provider_error(self.provider, e) from e

    def ask(self, agent: dict, system: str, user: str, schema: dict, max_tokens: int) -> dict:
        """One free-form call with a JSON schema (used by app/conversation.py). Same budget guard,
        usage recording and error handling as plan / execute / review."""
        return self._run(agent, system, user, schema, max_tokens)

    def plan(self, request: str, agents: list[dict]) -> list[dict]:
        director = next((a for a in agents if a["key"] == "director"), None)
        if director is None:
            raise NotConfigured("no active director agent")
        data = self._run(director, prompts.plan_system(agents), prompts.plan_user(request),
                         prompts.PLAN_SCHEMA, PLAN_MAX_TOKENS)
        return prompts.to_steps(data)

    def execute(self, agent: dict, task: dict, context: list[dict]) -> dict:
        data = self._run(agent, prompts.work_system(agent, task), prompts.work_user(task, context),
                         prompts.WORK_SCHEMA, WORK_MAX_TOKENS)
        return {"summary": data["summary"], "body": data["body"], "simulated": False,
                "proposed_notes": list(data.get("proposed_notes") or [])}

    def review(self, agent: dict, task: dict, work: dict) -> dict:
        data = self._run(agent, prompts.review_system(agent), prompts.review_user(task, work),
                         prompts.REVIEW_SCHEMA, REVIEW_MAX_TOKENS)
        return {"verdict": data["verdict"], "issues": list(data["issues"])}


class AnthropicAdapter(_JSONAdapter):
    name = provider = "anthropic"

    def client(self):
        if self._client is None:
            key = settings.anthropic_api_key.get_secret_value()
            if not key:
                raise NotConfigured("ANTHROPIC_API_KEY is not set in .env")
            import anthropic
            self._client = anthropic.Anthropic(api_key=key, max_retries=2)
        return self._client

    def _call(self, agent_key, model, system, user, schema, max_tokens):
        resp = self.client().messages.create(
            model=model,
            max_tokens=max_tokens,
            # the system prompt repeats across calls: cache it (cache reads cost 10% of input)
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"format": {"type": "json_schema", "schema": schema}},
        )
        u = resp.usage
        usage = {
            "input_tokens": u.input_tokens or 0,
            "output_tokens": u.output_tokens or 0,
            "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
            "cache_write_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
        }
        self.meter.record(agent_key, self.provider, model, usage, note=f"stop={resp.stop_reason}")
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            raise ModelRefusal(f"{model} declined the task" + (f": {details.explanation}" if details else ""))
        if resp.stop_reason == "max_tokens":
            raise OutputTruncated(f"{model} output was cut off at {max_tokens} tokens")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        return _parse(text, model)


class OpenAIAdapter(_JSONAdapter):
    name = provider = "openai"

    def _model(self, agent: dict) -> str:
        return agent.get("model_id") or settings.openai_default_model

    def client(self):
        if self._client is None:
            key = settings.openai_api_key.get_secret_value()
            if not key:
                raise NotConfigured("OPENAI_API_KEY is not set in .env")
            import openai
            self._client = openai.OpenAI(api_key=key, max_retries=2)
        return self._client

    def _call(self, agent_key, model, system, user, schema, max_tokens):
        resp = self.client().responses.create(
            model=model,
            instructions=system,
            input=user,
            max_output_tokens=max_tokens,
            text={"format": {"type": "json_schema", "name": "result", "schema": schema, "strict": True}},
        )
        u = resp.usage
        cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0
        usage = {
            "input_tokens": max((u.input_tokens or 0) - cached, 0),  # OpenAI counts cached inside input
            "output_tokens": u.output_tokens or 0,
            "cache_read_tokens": cached,
        }
        self.meter.record(agent_key, self.provider, model, usage, note=f"status={resp.status}")
        for item in resp.output or []:
            for part in getattr(item, "content", None) or []:
                if getattr(part, "type", "") == "refusal":
                    raise ModelRefusal(f"{model} declined the task: {getattr(part, 'refusal', '')[:300]}")
        if resp.status == "incomplete":
            reason = getattr(getattr(resp, "incomplete_details", None), "reason", "unknown")
            raise OutputTruncated(f"{model} response incomplete ({reason})")
        return _parse(resp.output_text, model)


_ACCOUNT_PROBLEM = ("no credits", "insufficient_quota", "credit balance", "billing", "exceeded your current quota")


def classify_provider_error(provider: str, e: Exception) -> Exception:
    """Account problems (no credit, bad key, no access) stop the request at once: retrying cannot
    fix them and the founder has to act. Everything else (overload, network) stays retryable."""
    status = getattr(e, "status_code", None)
    text = str(e).lower()
    if status in (401, 403):
        return NotConfigured(f"{provider}: the API key was rejected or has no access ({status})")
    if any(s in text for s in _ACCOUNT_PROBLEM):
        return NotConfigured(f"{provider}: the account has no credit left — add credit in the provider's "
                             "billing page, then resume the request")
    return AdapterError(f"{provider} error{f' {status}' if status else ''}: {str(e)[:300]}")


def _parse(text: str, model: str) -> dict:
    try:
        data = json.loads(text)
    except (TypeError, json.JSONDecodeError) as e:
        raise AdapterError(f"{model} returned invalid JSON: {e}") from None
    if not isinstance(data, dict):
        raise AdapterError(f"{model} returned JSON that is not an object")
    return data

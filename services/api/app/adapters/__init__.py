from ..config import settings
from .base import AdapterError, BudgetExceeded, ModelAdapter, ModelRefusal, NonRetryableError, NotConfigured, UsageLimitReached
from .claude_code import ClaudeCodeRunner
from .live import AnthropicAdapter, OpenAIAdapter
from .mock import MockAdapter
from .n8n_runner import N8nRunner


class RoutedAdapter:
    """Sends each call to the agent's own provider when that provider is live, else to the mock.

    So the founder can switch providers on one at a time (LIVE_PROVIDERS in .env).
    """

    name = "live"

    def __init__(self, meter, live_providers: set[str], providers: dict | None = None):
        self.mock = MockAdapter()
        self.live = live_providers
        self.providers = providers if providers is not None else {
            "anthropic": AnthropicAdapter(meter),
            "openai": OpenAIAdapter(meter),
            "claude-code": ClaudeCodeRunner(meter),
            "n8n": N8nRunner(),  # Milestone 7.4: allow-listed, approved workflows only; no model, no cost
        }

    def _for(self, agent: dict):
        provider = agent.get("model_provider", "")
        if provider in self.live and provider in self.providers:
            return self.providers[provider]
        return self.mock

    def plan(self, request: str, agents: list[dict]) -> list[dict]:
        # The Director must know which agents only produce placeholders right now.
        agents = [{**a, "simulated": self._for(a) is self.mock} for a in agents]
        director = next((a for a in agents if a["key"] == "director"), {})
        return self._for(director).plan(request, agents)

    def execute(self, agent: dict, task: dict, context: list[dict]) -> dict:
        return self._for(agent).execute(agent, task, context)

    def review(self, agent: dict, task: dict, work: dict) -> dict:
        return self._for(agent).review(agent, task, work)


def get_adapter(meter=None) -> ModelAdapter:
    if settings.model_mode == "mock":
        return MockAdapter()
    if settings.model_mode == "live":
        if meter is None:
            raise NotConfigured("live mode needs a spend meter")
        return RoutedAdapter(meter, settings.live_provider_set())
    raise NotConfigured(f"unknown MODEL_MODE {settings.model_mode!r} (use 'mock' or 'live')")


__all__ = [
    "AdapterError", "AnthropicAdapter", "BudgetExceeded", "ClaudeCodeRunner", "MockAdapter", "ModelAdapter",
    "ModelRefusal", "N8nRunner", "NonRetryableError", "NotConfigured", "OpenAIAdapter", "RoutedAdapter", "UsageLimitReached", "get_adapter",
]

from typing import Protocol


class AdapterError(RuntimeError):
    """A model call failed; the orchestrator retries it (max_task_retries)."""


class NonRetryableError(AdapterError):
    """Retrying would not help or would waste money: the request is blocked for the founder."""


class BudgetExceeded(NonRetryableError):
    pass


class ModelRefusal(NonRetryableError):
    pass


class OutputTruncated(NonRetryableError):
    """The answer hit the output limit: an identical retry would be cut off again and cost the same."""


class UsageLimitReached(NonRetryableError):
    """The provider's usage limit is used up (e.g. Claude's 5-hour limit). Retrying before it resets
    only records more failures: the request is blocked, and the founder resumes it after the reset."""


class NotConfigured(NonRetryableError):
    """A key, model or tool needed for a live call is missing."""


class ModelAdapter(Protocol):
    """What every model provider (Anthropic, OpenAI, Claude Code runner, mock) must offer.

    plan     -> list of steps: {key, agent, title, description, depends_on[], kind?, reviews?, action?}
    execute  -> {summary, body?, artifacts?: [{kind, uri}], simulated?: bool}
    review   -> {verdict: "PASS" | "FAIL", issues: [str]}
    """

    name: str

    def plan(self, request: str, agents: list[dict]) -> list[dict]: ...

    def execute(self, agent: dict, task: dict, context: list[dict]) -> dict: ...

    def review(self, agent: dict, task: dict, work: dict) -> dict: ...

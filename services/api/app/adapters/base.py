from typing import Protocol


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

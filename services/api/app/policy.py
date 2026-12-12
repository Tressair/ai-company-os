"""Policy gate: decides whether an agent action may run, needs founder approval, or is refused."""
from dataclasses import dataclass

from .models import Agent

READ = "read"
WRITE_INTERNAL = "write_internal"
EXTERNAL = "external"
IRREVERSIBLE = "irreversible"
FORBIDDEN = "forbidden"

ACTION_RISK: dict[str, str] = {
    "read": READ,
    "create_task": WRITE_INTERNAL,
    "write_file": WRITE_INTERNAL,
    "run_tests": WRITE_INTERNAL,
    # Developer only: n8n node documentation and workflow validation (n8n-mcp, no n8n key, no instance).
    "n8n_docs": READ,
    "send_message": EXTERNAL,
    "trigger_workflow": EXTERNAL,
    "push_remote": EXTERNAL,
    "paid_api_call": EXTERNAL,
    "deploy": IRREVERSIBLE,
    "publish": IRREVERSIBLE,
    "delete_data": IRREVERSIBLE,
    "change_permissions": IRREVERSIBLE,
    # Agents never move money. The founder does it himself.
    "payment": FORBIDDEN,
}

APPROVAL_RISKS = {EXTERNAL, IRREVERSIBLE}

# Permissions that unlock tools inside an agent's own run, not a step action the Director can plan:
# a planned step with one of these as its action is refused for any agent without it (2026-12-12, run #54).
TOOL_PERMISSIONS = frozenset({"n8n_docs"})
# What the Director may put in a step's action_type.
PLANNABLE_ACTIONS = tuple(sorted(a for a in ACTION_RISK if a not in TOOL_PERMISSIONS))


@dataclass(frozen=True)
class Decision:
    outcome: str  # allow | needs_approval | deny
    risk: str
    reason: str


def risk_of(action_type: str) -> str:
    # Unknown actions are treated as the most dangerous kind that can still be approved.
    return ACTION_RISK.get(action_type, IRREVERSIBLE)


def evaluate(agent: Agent, action_type: str) -> Decision:
    risk = risk_of(action_type)
    if risk == FORBIDDEN:
        return Decision("deny", risk, "Agents never execute payments; the founder does them.")
    allowed = (agent.permissions or {}).get("actions", [])
    if action_type not in allowed:
        return Decision("deny", risk, f"Agent '{agent.key}' has no permission for '{action_type}'.")
    if risk in APPROVAL_RISKS:
        return Decision("needs_approval", risk, f"'{action_type}' is {risk}; founder approval required.")
    return Decision("allow", risk, "Within the agent's permissions.")


# Tools an agent's runner uses on its own during a step, without a planned action. The Developer
# (Claude Code runner) edits files, runs the tests and, for a project with a repository, pushes its
# agent branch and opens a draft pull request. Each needs the matching permission in
# agents.permissions["actions"]; no founder approval is asked for these (the draft PR is already the
# review point, and merging stays the founder's).
RUNNER_TOOLS: dict[str, tuple[str, ...]] = {
    "claude-code": ("write_file", "run_tests", "push_remote"),
}
# Without this one the runner cannot do its job at all, so the step is refused before any model call.
# The others are skipped with a note (tests not run, branch not pushed).
RUNNER_REQUIRED: dict[str, str] = {"claude-code": "write_file"}


def allowed_actions(agent: Agent) -> list[str]:
    return list((agent.permissions or {}).get("actions", []))


def check_runner(agent: Agent) -> Decision:
    """Permission check for the tools the agent's runner uses by itself (see RUNNER_TOOLS)."""
    need = RUNNER_REQUIRED.get(agent.model_provider)
    if need and need not in allowed_actions(agent):
        return Decision("deny", risk_of(need), f"Agent '{agent.key}' has no permission for '{need}'.")
    return Decision("allow", READ, "Runner tools within the agent's permissions.")

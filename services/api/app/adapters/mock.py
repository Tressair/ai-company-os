"""Free, deterministic stand-in for real models. Used until API keys are approved, and in tests.

Test directives that can be put in a request text:
  [mock:qa-fail-once]        QA fails the first review, passes the rework
  [mock:qa-fail-always]      QA always fails
  [mock:error:<agent>]       that agent always raises an error
  [mock:error-once:<agent>]  that agent raises on its first attempt only
  [mock:payment]             adds a payment step (must be refused by policy)
  [mock:propose-note]        the research agent proposes a note for long-term memory
  [mock:slow:<seconds>]      every agent step takes this long (at most 600 s); used by the
                             24-hour reliability test so a worker kill lands inside a running step
"""
import re
import time

MAX_SLOW_S = 600


class MockError(RuntimeError):
    pass


class MockAdapter:
    name = "mock"

    def plan(self, request: str, agents: list[dict]) -> list[dict]:
        text = request.lower()
        keys = {a["key"] for a in agents}
        steps: list[dict] = []
        if "strategy" in keys and re.search(r"\b(business|strategy|market|plan)\b", text):
            steps.append({"key": "strategy", "agent": "strategy", "title": "Draft the strategy and plan", "depends_on": []})
        steps.append({
            "key": "research", "agent": "research", "title": "Research the approach and risks",
            "depends_on": [s["key"] for s in steps],
        })
        steps.append({"key": "build", "agent": "developer", "title": "Implement the solution", "depends_on": ["research"]})
        steps.append({
            "key": "qa", "agent": "qa", "title": "Test and review the implementation",
            "depends_on": ["build"], "kind": "review", "reviews": "build",
        })
        release = re.search(r"\b(deploy|publish|launch)\b", text)
        if "[mock:payment]" in text:
            steps.append({"key": "pay", "agent": "automation", "title": "Pay the invoice",
                          "depends_on": ["qa"], "action": {"type": "payment"}})
        elif release:
            atype = "publish" if release.group(1) == "publish" else "deploy"
            steps.append({"key": "release", "agent": "automation", "title": f"{atype.capitalize()} the result",
                          "depends_on": ["qa"], "action": {"type": atype}})
        for s in steps:
            s.setdefault("description", f"Part of founder request: {request[:200]}")
        return steps

    def execute(self, agent: dict, task: dict, context: list[dict]) -> dict:
        request = task.get("request", "").lower()
        slow = re.search(r"\[mock:slow:(\d{1,4})\]", request)
        if slow:
            time.sleep(min(int(slow.group(1)), MAX_SLOW_S))
        if f"[mock:error:{agent['key']}]" in request:
            raise MockError(f"simulated failure in {agent['key']}")
        if f"[mock:error-once:{agent['key']}]" in request and task.get("attempts", 0) == 0:
            raise MockError(f"simulated one-time failure in {agent['key']}")
        summary = f"[mock] {agent['name']} completed '{task['title']}' using {len(context)} context item(s)."
        result: dict = {"summary": summary, "body": summary, "simulated": True}
        if agent["key"] == "research":  # cite like the real Research agent is asked to
            cites = [c for c in context if c.get("memory") in ("department", "long-term") and c.get("anchor")][:3]
            if cites:
                result["body"] += "\n\nSources:\n" + "\n".join(
                    f"- {c['knowledge']}{' (assumption)' if c['status'].startswith('ASSUMPTION') else ''} "
                    f"[source: {c['anchor']}]" for c in cites)
        if agent["key"] == "research" and "[mock:propose-note]" in request:
            result["proposed_notes"] = [{"title": "Lesson from the mock run", "kind": "lesson",
                                         "body": "Short requests finish faster. [verified: mock QA, 2026-12-05]"}]
        if agent["key"] == "developer":
            result["artifacts"] = [{"kind": "diff", "uri": f"mock://task/{task['id']}/changes.diff"}]
        if task.get("action"):
            result["summary"] = f"[mock] Simulated '{task['action']['type']}'. Nothing external happened."
        return result

    def review(self, agent: dict, task: dict, work: dict) -> dict:
        request = task.get("request", "").lower()
        if "[mock:qa-fail-always]" in request or ("[mock:qa-fail-once]" in request and task.get("round", 1) == 1):
            return {"verdict": "FAIL", "issues": [f"[mock] '{work['title']}' is missing input validation"]}
        return {"verdict": "PASS", "issues": []}

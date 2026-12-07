export type StepKey = "demand" | "sourcing" | "assessment" | "margin" | "claims" | "decision";

interface Step {
  key: StepKey;
  title: string;
  role: string;
  assignees: readonly [string, ...string[]];
  dependsOn: StepKey[];
  skill?: { name: string; version: string };
  expected: string;
  evidence: string;
}

export const COORDINATOR = "AI Chief of Staff";
export const ACCOUNTABLE_OWNER = "Product Lead";
export const OBJECTIVE = "Evaluate a heatless styling wrap for internal sample review.";

export const STEPS: readonly Step[] = [
  {
    key: "demand", title: "Assess demand", role: "Specialist",
    assignees: ["Demand Research Specialist", "Customer Insights Specialist"], dependsOn: [],
    skill: { name: "Demand scan", version: "0.1" },
    expected: "Summarize demand signals and their limitations.",
    evidence: "D-01 · 12 of 40 sample survey respondents expressed interest. This is directional evidence from a small sample.",
  },
  {
    key: "sourcing", title: "Verify sourcing evidence", role: "Specialist",
    assignees: ["Sourcing Specialist", "Supplier Research Specialist"], dependsOn: [],
    skill: { name: "Supplier evidence check", version: "0.1" },
    expected: "Provide a dated quote, landed cost and material specification.",
    evidence: "S-01 · A dated sample quote and material sheet support an estimated €11 landed unit cost.",
  },
  {
    key: "assessment", title: "Assess the product", role: "Accountable owner",
    assignees: [ACCOUNTABLE_OWNER], dependsOn: ["demand", "sourcing"],
    expected: "Combine evidence into pricing assumptions and proposed wording for review.",
    evidence: "P-01 · Proposed net price €29, landed cost €11, other variable costs €6. The proposed wording is ‘heatless styling wrap.’",
  },
  {
    key: "margin", title: "Review margin", role: "Independent reviewer",
    assignees: ["Finance Reviewer", "Unit Economics Reviewer"], dependsOn: ["assessment"],
    skill: { name: "Margin check", version: "0.1" },
    expected: "Recalculate contribution margin against the 35% sample threshold.",
    evidence: "F-01 · (€29 − €11 − €6) / €29 = 41.4% estimated contribution margin against a 35% sample threshold.",
  },
  {
    key: "claims", title: "Review product claims", role: "Independent reviewer",
    assignees: ["Claims Reviewer", "Product Evidence Reviewer"], dependsOn: ["assessment"],
    skill: { name: "Claims evidence review", version: "0.1" },
    expected: "Check that the material and product evidence supports every proposed claim.",
    evidence: "C-01 · Sample design evidence supports the descriptive ‘heatless styling wrap’ wording.",
  },
  {
    key: "decision", title: "Present the decision brief", role: "Coordinator",
    assignees: [COORDINATOR], dependsOn: ["margin", "claims"],
    expected: "Summarize evidence, both verdicts and the founder's decision options.",
    evidence: "B-01 · Recommend advancing to internal sample review based on F-01 and C-01. Demand remains uncertain because of the small sample.",
  },
];

type Hold = { step: StepKey; reason: "evidence" | "review" | "budget"; detail: string };
interface Scenario {
  label: string;
  hold?: Hold;
  founderAccepted?: true;
}

export const SCENARIOS = {
  pending: { label: "Evidence passes · founder decision pending" },
  missing: {
    label: "Supplier evidence incomplete",
    hold: { step: "sourcing", reason: "evidence", detail: "S-02 · The quote has no date or landed cost. Ask the assigned specialist for a complete quote." },
  },
  rejected: {
    label: "Claims review fails",
    hold: { step: "claims", reason: "review", detail: "C-02 · The sample wording claims ‘reduces breakage’ without supporting evidence. Return the wording to the Product Lead for revision and independent re-review." },
  },
  budget: {
    label: "Sample budget reached",
    hold: { step: "demand", reason: "budget", detail: "The fixture has $0 remaining on a $1 request cap. Stop before starting demand research." },
  },
  accepted: { label: "Founder accepts the brief", founderAccepted: true },
} satisfies Record<string, Scenario>;

export type ScenarioKey = keyof typeof SCENARIOS;
export type StepPhase = "planned" | "waiting" | "done" | "blocked" | "failed" | "pending";

export function outcome(key: ScenarioKey) {
  const scenario: Scenario = SCENARIOS[key];
  const { hold, founderAccepted } = scenario;
  const current = founderAccepted ? null : hold?.step ?? "decision";
  const currentIndex = STEPS.findIndex((step) => step.key === current);
  const summary = founderAccepted
    ? "The sample founder accepted the recommendation to advance to internal sample review."
    : hold?.detail ?? "Advance to internal sample review, request more evidence, or close the evaluation.";

  function phase(index: number): StepPhase {
    if (founderAccepted || index < currentIndex) return "done";
    if (index > currentIndex) return "waiting";
    if (hold?.reason === "review") return "failed";
    return hold ? "blocked" : "pending";
  }

  function evidence(step: Step) {
    if (key === "rejected" && step.key === "assessment") {
      return "P-02 · Proposed net price €29, landed cost €11, other variable costs €6. The proposed wording is ‘reduces breakage.’";
    }
    return step.evidence;
  }

  const brief = hold ? undefined : STEPS.find((step) => step.key === "decision")?.evidence;
  return { current, hold, founderAccepted, summary, brief, phase, evidence };
}

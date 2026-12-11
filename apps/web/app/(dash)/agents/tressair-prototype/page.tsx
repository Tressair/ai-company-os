"use client";

import Link from "next/link";
import { useState } from "react";
import { Button, Card, PageHeader, StatusBadge, inputCls } from "@/components/ui";
import {
  ACCOUNTABLE_OWNER, COORDINATOR, OBJECTIVE, SCENARIOS, STEPS, outcome,
  type ReviewKey, type ScenarioKey, type StepKey, type StepPhase,
} from "@/lib/tressair-prototype";

const MODES = ["Plan", "Goal", "Practice"] as const;
type Mode = typeof MODES[number];
type GoalScenario = Exclude<ScenarioKey, "accepted">;
type Assignments = Partial<Record<StepKey, string>>;

const PHASE_LABELS: Record<StepPhase, { status: string; label: string }> = {
  planned: { status: "todo", label: "Planned" },
  waiting: { status: "todo", label: "Waiting" },
  done: { status: "done", label: "Complete" },
  blocked: { status: "blocked", label: "Blocked" },
  failed: { status: "failed", label: "Fail" },
  pending: { status: "awaiting_approval", label: "Decision pending" },
  stale: { status: "todo", label: "Re-review needed" },
};

export default function TressairPrototypePage() {
  const [mode, setMode] = useState<Mode>("Plan");
  const [assignments, setAssignments] = useState<Assignments>({});
  const [goalScenario, setGoalScenario] = useState<GoalScenario>("pending");
  const [goalRun, setGoalRun] = useState<GoalScenario | null>(null);
  const [practiceScenario, setPracticeScenario] = useState<ScenarioKey>("pending");
  const result = mode === "Practice" ? outcome(practiceScenario) : mode === "Goal" && goalRun ? outcome(goalRun) : null;
  const current = STEPS.find((step) => step.key === result?.current);
  const decisionStatus = result?.founderAccepted ? "Accepted in sample" : result?.hold ? "Decision blocked"
    : result ? "Pending founder decision" : "Founder decision after reviews";

  function changeAssignment(step: StepKey, assignee: string) {
    setAssignments((previous) => ({ ...previous, [step]: assignee }));
    setGoalRun(null);
  }

  return (
    <>
      <PageHeader title="Tressair product evaluation" subtitle="Mock prototype · Synthetic evidence and simulated decisions"
        action={<Link href="/agents" className="rounded text-sm text-cyan-200 hover:underline focus-visible:outline-2 focus-visible:outline-cyan-400">Back to AI Agents</Link>} />

      <div className="space-y-4">
        <Card>
          <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2 lg:grid-cols-3">
            <div><dt className="text-slate-400">Project</dt><dd className="font-medium text-white">Tressair</dd></div>
            <div><dt className="text-slate-400">Accountable owner</dt><dd className="font-medium text-white">{ACCOUNTABLE_OWNER}</dd></div>
            <div><dt className="text-slate-400">Coordinator</dt><dd className="font-medium text-white">{COORDINATOR}</dd></div>
          </dl>
          <p className="mt-4 border-t border-white/10 pt-3 text-sm text-slate-200">{OBJECTIVE}</p>
        </Card>

        <Card>
          <div role="group" aria-label="Workflow mode" className="mb-4 flex flex-wrap gap-2">
            {MODES.map((option) => (
              <Button key={option} type="button" variant={mode === option ? "primary" : "ghost"}
                aria-pressed={mode === option} onClick={() => setMode(option)}>{option} Mode</Button>
            ))}
          </div>
          {mode === "Plan" && (
            <p className="text-sm text-slate-300">Edit the mock assignments and review the outputs and checks before work is queued. Founder sign-off to start and the founder's final decision are separate gates.</p>
          )}
          {mode === "Goal" && (
            <>
              <p className="mb-3 text-sm text-slate-300">Simulate an approved objective with the Plan Mode assignments. Run to the first evidence, review, budget or founder decision gate.</p>
              <div className="flex flex-wrap items-end gap-2">
                <label className="w-full space-y-1 text-sm text-slate-300 sm:max-w-sm">
                  <span>Goal scenario</span>
                  <select className={inputCls} value={goalScenario} onChange={(e) => {
                    setGoalScenario(e.target.value as GoalScenario);
                    setGoalRun(null);
                  }}>
                    {Object.entries(SCENARIOS).filter(([key]) => key !== "accepted").map(([key, item]) => (
                      <option key={key} value={key}>{item.label}</option>
                    ))}
                  </select>
                </label>
                <Button type="button" onClick={() => setGoalRun(goalScenario)}>Simulate approved goal</Button>
              </div>
            </>
          )}
          {mode === "Practice" && (
            <label className="block w-full space-y-1 text-sm text-slate-300 sm:max-w-sm">
              <span>Practice sample</span>
              <select className={inputCls} value={practiceScenario} onChange={(e) => setPracticeScenario(e.target.value as ScenarioKey)}>
                {Object.entries(SCENARIOS).map(([key, item]) => <option key={key} value={key}>{item.label}</option>)}
              </select>
            </label>
          )}
        </Card>

        <Card title="Founder decision">
          <div role="status" className="space-y-1 text-sm">
            {result && <p className="text-slate-400">Assessment revision {result.revision}</p>}
            <p className="text-slate-300">Current step <strong className="ml-1 font-medium text-white">{current?.title ?? (result ? "Evaluation complete" : "Plan review")}</strong></p>
            <p className={`font-medium ${result?.founderAccepted ? "text-emerald-200" : "text-amber-100"}`}>{decisionStatus}</p>
            {result?.brief && <p className="text-slate-200">{result.brief}</p>}
            <p className="text-slate-300">{result?.summary ?? "Review the plan, then decide whether to advance after both independent reviews pass."}</p>
          </div>
        </Card>

        <Card title="Workflow steps">
          <ol className="divide-y divide-white/10">
            {STEPS.map((step, index) => {
              const phase = result?.phase(index) ?? "planned";
              const assignee = (mode === "Practice" ? undefined : assignments[step.key]) ?? step.assignees[0];
              const evidence = phase === "done" && step.key !== "decision" ? result?.evidence(step) : undefined;
              const reviewed = step.key === "margin" || step.key === "claims";
              const badge = reviewed && phase === "done" ? { status: "done", label: "Pass" } : PHASE_LABELS[phase];

              return (
                <li key={step.key} aria-current={current?.key === step.key ? "step" : undefined} className="py-3 first:pt-1 last:pb-0">
                  <div className="flex flex-wrap items-baseline justify-between gap-2">
                    <h3 className="font-medium text-white">{step.title}</h3>
                    <StatusBadge {...badge} />
                  </div>
                  <p className="mt-1 text-xs text-slate-400">
                    {step.role}{step.skill && ` · ${step.skill.name} v${step.skill.version}`}
                  </p>
                  {mode === "Plan" && step.assignees.length > 1 ? (
                    <select aria-label={`Assignee for ${step.title}`} className={`${inputCls} mt-2 sm:max-w-sm`} value={assignee}
                      onChange={(e) => changeAssignment(step.key, e.target.value)}>
                      {step.assignees.map((name) => <option key={name}>{name}</option>)}
                    </select>
                  ) : <p className="mt-2 text-sm text-cyan-100">{assignee}</p>}
                  <p className="mt-2 text-sm text-slate-300">{step.expected}</p>
                  {step.dependsOn.length > 0 && (
                    <p className="mt-1 text-xs text-slate-400">After {step.dependsOn.map((key) => STEPS.find((item) => item.key === key)?.title).join(" and ")}</p>
                  )}
                  {reviewed && result?.reviews[step.key as ReviewKey] && (
                    <p className="mt-1 text-xs text-slate-400">
                      Reviewed revision {result.reviews[step.key as ReviewKey]!.revision} · {result.reviews[step.key as ReviewKey]!.verdict}
                      {result.stale.has(step.key as ReviewKey) && ` · does not count for revision ${result.revision}`}
                    </p>
                  )}
                  {evidence && <p className="mt-2 rounded-lg bg-white/5 px-3 py-2 text-sm text-slate-200">{evidence}</p>}
                </li>
              );
            })}
          </ol>
        </Card>
      </div>
    </>
  );
}

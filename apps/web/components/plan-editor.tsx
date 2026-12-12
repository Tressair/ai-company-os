"use client";

import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { Agent, AuditEvent, Plan, PlanStep } from "@/lib/types";
import { Button, Card, ErrorNote, StatusBadge, cx, inputCls, useAction } from "@/components/ui";

type Draft = Pick<PlanStep, "key" | "agent" | "title" | "description" | "depends_on" | "kind" | "reviews"> & {
  locked: boolean; locked_reason: string | null; action: PlanStep["action"]; status: string; isNew?: boolean;
};

const toDraft = (s: PlanStep): Draft => ({
  key: s.key, agent: s.agent, title: s.title, description: s.description, depends_on: [...s.depends_on],
  kind: s.kind, reviews: s.reviews, locked: s.locked, locked_reason: s.locked_reason, action: s.action, status: s.status,
});

const touches = (rootId: number) => (e: AuditEvent) =>
  e.target === `task:${rootId}` || e.action.startsWith("task.") || e.action.startsWith("plan.") || e.action.startsWith("approval.");

/** Review and edit a request's plan: only steps that have not started can change. */
export function PlanEditor({ rootId, onChanged }: { rootId: number; onChanged?: () => void }) {
  const plan = useLiveData(() => api<Plan>(`/tasks/${rootId}/plan`), touches(rootId), [rootId]);
  const agents = useLiveData(() => api<Agent[]>("/agents"), (e) => e.action.startsWith("agent."));
  const [draft, setDraft] = useState<Draft[] | null>(null);
  const [note, setNote] = useState("");
  const [saved, setSaved] = useState<string | null>(null);
  const act = useAction();
  useEffect(() => { setDraft(null); setSaved(null); }, [rootId]);

  const p = plan.data;
  const active = useMemo(() => (agents.data ?? []).filter((a) => a.status === "active"), [agents.data]);
  if (!p || p.steps.length === 0) return null;
  const waiting = p.status === "plan_review";
  if (!p.editable) return null;

  function edit(i: number, patch: Partial<Draft>) {
    setDraft((d) => d && d.map((s, j) => (j === i ? { ...s, ...patch } : s)));
  }
  function remove(i: number) {
    setDraft((d) => {
      if (!d) return d;
      const gone = d[i].key;
      return d.filter((_, j) => j !== i).map((s) => ({
        ...s, depends_on: s.depends_on.filter((k) => k !== gone), reviews: s.reviews === gone ? null : s.reviews,
      }));
    });
  }
  function add(kind: "work" | "review") {
    setDraft((d) => {
      if (!d) return d;
      let n = d.length + 1;
      while (d.some((s) => s.key === `step-${n}`)) n++;
      const last = d[d.length - 1]?.key;
      const lastWork = [...d].reverse().find((s) => s.kind === "work");
      const target = lastWork?.key ?? null;
      // the Director only plans: a new step goes to the last working agent (or Research), a review to QA
      const workers = active.filter((a) => a.key !== "director").map((a) => a.key);
      const pick = (k: string | null | undefined) => (k && workers.includes(k) ? k : null);
      const agent = kind === "review"
        ? pick("qa") ?? workers[0] ?? "qa"
        : pick(lastWork?.agent) ?? pick("research") ?? workers[0] ?? "research";
      return [...d, {
        key: `step-${n}`, agent,
        title: kind === "review" ? "Review the result" : "", description: "",
        depends_on: kind === "review" && target ? [target] : last ? [last] : [], kind,
        reviews: kind === "review" ? target : null, locked: false, locked_reason: null, action: null, status: "todo", isNew: true,
      }];
    });
  }
  function save() {
    if (!draft) return;
    act.run(async () => {
      const res = await api<Plan>(`/tasks/${rootId}/plan`, {
        method: "PUT",
        json: {
          note,
          steps: draft.map((s) => ({ key: s.key.trim(), agent: s.agent, title: s.title.trim(), description: s.description,
            depends_on: s.depends_on, kind: s.kind, reviews: s.kind === "review" ? s.reviews : null })),
        },
      });
      const c = res.changes;
      const parts = c ? [c.added.length && `${c.added.length} added`, c.changed.length && `${c.changed.length} changed`,
        c.removed.length && `${c.removed.length} removed`].filter(Boolean) : [];
      setSaved(parts.length ? `Saved: ${parts.join(", ")}.` : "No changes.");
      setDraft(null);
      setNote("");
      plan.refresh();
      onChanged?.();
    });
  }
  function start() {
    act.run(async () => {
      try {
        // Bound to the revision on screen: if the plan changed meanwhile the server says so (409) and nothing starts.
        await api(`/tasks/${rootId}/start`, { method: "POST", json: { note, plan_revision: p!.plan_revision } });
      } catch (e) {
        plan.refresh(); // show the plan as it is now, so the founder reviews what would actually run
        throw e;
      }
      setNote("");
      plan.refresh();
      onChanged?.();
    });
  }

  const steps = draft ?? p.steps.map(toDraft);
  const editing = draft !== null;

  return (
    <Card title={editing ? "Edit the plan" : waiting ? "The plan is waiting for you" : "Plan"}
      action={!editing && (
        <Button variant="ghost" className="py-1.5 text-xs" disabled={p.running_now}
          title={p.running_now ? "A step is running right now" : undefined}
          onClick={() => { setDraft(p.steps.map(toDraft)); setSaved(null); act.setError(null); }}>
          Edit plan
        </Button>
      )}>
      {waiting && !editing && (
        <p className="mb-3 text-sm text-amber-100/90">
          The Director planned this request and nothing has run yet (plan revision {p.plan_revision}). Change what
          you want, then press <b>Start</b>: it starts exactly this revision.
        </p>
      )}
      {editing && (
        <p className="mb-3 text-xs text-slate-400">
          You can change steps that have not started: what they do, which agent does them and what they wait for. Started,
          finished and approval steps are locked. Approval gates (deploy, publish, payments) come only from the Director.
        </p>
      )}
      {p.running_now && !editing && <p className="mb-3 text-xs text-slate-500">A step is running right now; editing opens again when it waits.</p>}

      <ol className="space-y-2">
        {steps.map((s, i) => {
          const others = steps.filter((o) => o.key !== s.key);
          const agentName = active.find((a) => a.key === s.agent)?.name ?? s.agent;
          const ro = !editing || s.locked;
          return (
            <li key={`${s.key}-${i}`} className={cx("rounded-xl border p-3", s.locked ? "border-white/5 bg-white/[0.015]" : "border-white/10 bg-white/[0.03]")}>
              <div className="flex flex-wrap items-center gap-2">
                {editing && s.isNew ? (
                  <input value={s.key} onChange={(e) => edit(i, { key: e.target.value.replace(/[^A-Za-z0-9_.-]/g, "") })}
                    className={cx(inputCls, "w-32 py-1 font-mono text-xs")} aria-label="Step key" />
                ) : <span className="font-mono text-xs text-slate-500">{s.key}</span>}
                <span className="text-[11px] uppercase tracking-wider text-slate-500">{s.kind === "review" ? "QA review" : "step"}</span>
                {s.action && <span className="text-[11px] text-amber-200">needs approval: {s.action.type}</span>}
                <span className="flex-1" />
                {s.locked ? <span className="text-[11px] text-slate-500">🔒 {s.locked_reason}</span> : !editing && <StatusBadge status={s.status} />}
                {editing && !s.locked && (
                  <button onClick={() => remove(i)} className="text-xs text-rose-300 hover:underline" aria-label={`Remove ${s.key}`}>Remove</button>
                )}
              </div>

              {ro ? (
                <div className="mt-1">
                  <div className="text-sm text-white">{s.title}</div>
                  <div className="text-xs text-slate-400">
                    {agentName}
                    {s.depends_on.length > 0 && <> · after {s.depends_on.join(", ")}</>}
                    {s.kind === "review" && s.reviews && <> · reviews {s.reviews}</>}
                  </div>
                </div>
              ) : (
                <div className="mt-2 grid gap-2 sm:grid-cols-3">
                  <input value={s.title} onChange={(e) => edit(i, { title: e.target.value })} placeholder="What should happen"
                    className={cx(inputCls, "sm:col-span-2")} aria-label="Step title" />
                  <select value={s.agent ?? ""} onChange={(e) => edit(i, { agent: e.target.value })} className={inputCls} aria-label="Agent">
                    {active.map((a) => <option key={a.key} value={a.key}>{a.name}</option>)}
                  </select>
                  <textarea value={s.description} onChange={(e) => edit(i, { description: e.target.value })} rows={2}
                    placeholder="Instructions for the agent (optional)" className={cx(inputCls, "sm:col-span-3")} aria-label="Instructions" />
                  {s.kind === "review" && (
                    <label className="flex items-center gap-2 text-xs text-slate-400 sm:col-span-3">
                      Reviews
                      <select value={s.reviews ?? ""} onChange={(e) => {
                        const r = e.target.value || null;
                        edit(i, { reviews: r, depends_on: r && !s.depends_on.includes(r) ? [...s.depends_on, r] : s.depends_on });
                      }} className={cx(inputCls, "w-auto py-1")}>
                        <option value="">choose a step</option>
                        {others.filter((o) => o.kind === "work").map((o) => <option key={o.key} value={o.key}>{o.key}: {o.title.slice(0, 40)}</option>)}
                      </select>
                    </label>
                  )}
                  {others.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 text-xs text-slate-400 sm:col-span-3">
                      Starts after:
                      {others.map((o) => {
                        const on = s.depends_on.includes(o.key);
                        return (
                          <button key={o.key} type="button"
                            onClick={() => edit(i, { depends_on: on ? s.depends_on.filter((k) => k !== o.key) : [...s.depends_on, o.key] })}
                            className={cx("rounded-md border px-1.5 py-0.5 font-mono", on ? "border-cyan-400/50 bg-cyan-400/10 text-cyan-200" : "border-white/10 text-slate-500 hover:text-slate-300")}>
                            {o.key}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ol>

      {editing && (
        <div className="mt-3 flex flex-wrap gap-2">
          <Button variant="ghost" className="py-1.5 text-xs" onClick={() => add("work")}>+ Add step</Button>
          <Button variant="ghost" className="py-1.5 text-xs" onClick={() => add("review")}>+ Add QA review</Button>
        </div>
      )}

      {(editing || waiting) && (
        <div className="mt-4 space-y-2 border-t border-white/5 pt-3">
          <input value={note} onChange={(e) => setNote(e.target.value)} className={inputCls}
            placeholder={editing ? "Why are you changing the plan? (optional, kept in the log)" : "Note for the record (optional)"} />
          <div className="flex flex-wrap gap-2">
            {editing ? (
              <>
                <Button busy={act.busy} onClick={save}>Save plan</Button>
                <Button variant="ghost" onClick={() => { setDraft(null); act.setError(null); }}>Cancel</Button>
              </>
            ) : (
              <Button variant="good" busy={act.busy} onClick={start}>Start</Button>
            )}
          </div>
        </div>
      )}
      <div className="mt-2"><ErrorNote error={act.error} /></div>
      {saved && <p className="mt-2 text-xs text-emerald-300">{saved}</p>}
    </Card>
  );
}

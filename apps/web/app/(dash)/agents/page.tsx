"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { api, toDate, usd } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { Agent, AgentRoutes, BudgetSummary, ModelRoute, Task } from "@/lib/types";
import { Button, Card, ErrorNote, PageHeader, StatusBadge, cx, inputCls, useAction } from "@/components/ui";

const PROVIDERS = ["mock", "anthropic", "openai", "claude-code", "n8n"];
const ROUTABLE = ["anthropic", "openai", "mock"]; // tool runners (claude-code, n8n) keep their own model
const ROUTE_PROVIDERS: Record<"cheap" | "private", string[]> = { cheap: ["anthropic", "openai"], private: ["anthropic", "openai", "local"] };
const ROUTE_HELP = {
  cheap: "used for reviews, short steps, or when today's spend passes 80% of the daily cap",
  private: "used when the material is marked [private] or mentions personal data",
};

export default function AgentsPage() {
  const agents = useLiveData(() => api<Agent[]>("/agents"), (e) => e.action === "agent.updated");
  const working = useLiveData(() => api<Task[]>("/tasks?status=in_progress&limit=50"),
    (e) => e.action.startsWith("task.") || e.action.startsWith("review."));
  const budget = useLiveData(() => api<BudgetSummary>("/budget"), (e) => e.action === "task.completed" || e.action === "review.recorded");
  const busy = useMemo(() => {
    const m = new Map<string, Task>();
    for (const t of working.data ?? []) if (t.kind !== "root" && t.assignee_key) m.set(t.assignee_key, t);
    return m;
  }, [working.data]);
  const spend = (key: string) => (budget.data?.month_by_agent ?? []).filter((r) => r.agent === key)
    .reduce((s, r) => ({ calls: s.calls + r.calls, cost: s.cost + r.cost_usd }), { calls: 0, cost: 0 });

  return (
    <>
      <PageHeader title="AI Agents" subtitle="Who is on the team, which model each one runs on, and what they are doing now."
        action={(
          <Link href="/agents/tressair-prototype" className="rounded-lg border border-cyan-400/30 bg-cyan-400/10 px-3.5 py-2 text-sm font-medium text-cyan-100 hover:bg-cyan-400/20 focus-visible:outline-2 focus-visible:outline-cyan-400">
            Tressair workflow prototype
          </Link>
        )} />
      <ErrorNote error={agents.error} />
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {(agents.data ?? []).map((a) => (
          <AgentCard key={a.key} a={a} task={busy.get(a.key)} spend={spend(a.key)} onSaved={agents.refresh} />
        ))}
      </div>
    </>
  );
}

function AgentCard({ a, task, spend, onSaved }: { a: Agent; task?: Task; spend: { calls: number; cost: number }; onSaved: () => void }) {
  const [edit, setEdit] = useState(false);
  const [provider, setProvider] = useState(a.model_provider);
  const [model, setModel] = useState(a.model_id);
  const act = useAction();

  return (
    <Card className={cx(task && "glow-ring")}>
      <div className="flex items-start gap-3">
        <div className={cx("grid h-11 w-11 shrink-0 place-items-center rounded-xl text-sm font-semibold",
          task ? "bg-gradient-to-br from-cyan-400 to-blue-600 text-navy-950" : "bg-white/5 text-slate-300")}>
          {a.name.slice(0, 2).toUpperCase()}
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-2">
            <h3 className="truncate font-medium text-white">{a.name}</h3>
            <StatusBadge status={task ? "in_progress" : a.status} label={task ? "working" : undefined} />
          </div>
          <div className="text-xs text-slate-400">{a.role} · {a.department}</div>
        </div>
      </div>
      {task && (
        <div className="mt-3 overflow-hidden rounded-lg border border-cyan-400/20 bg-cyan-400/5 px-3 py-2 text-xs text-cyan-100">
          Request #{task.root_id} · {task.title}
          <div className="mt-2 h-0.5 rounded progress-flow" />
        </div>
      )}
      <dl className="mt-3 grid grid-cols-2 gap-2 text-xs">
        <div className="rounded-lg bg-white/[0.03] p-2"><dt className="text-slate-500">Provider</dt><dd className="truncate text-slate-200">{a.model_provider}</dd></div>
        <div className="rounded-lg bg-white/[0.03] p-2"><dt className="text-slate-500">Model</dt><dd className="truncate text-slate-200">{a.model_id || "—"}</dd></div>
        <div className="rounded-lg bg-white/[0.03] p-2"><dt className="text-slate-500">Calls this month</dt><dd className="text-slate-200">{spend.calls}</dd></div>
        <div className="rounded-lg bg-white/[0.03] p-2"><dt className="text-slate-500">Spend this month</dt><dd className="text-slate-200">{usd(spend.cost, 3)}</dd></div>
      </dl>
      {ROUTABLE.includes(a.model_provider) && <Routes agentKey={a.key} />}
      {edit ? (
        <div className="mt-3 space-y-2">
          <select value={provider} onChange={(e) => setProvider(e.target.value)} className={inputCls}>
            {PROVIDERS.map((p) => <option key={p}>{p}</option>)}
          </select>
          <input value={model} onChange={(e) => setModel(e.target.value)} className={inputCls} placeholder="model id" />
          <p className="text-[11px] text-slate-500">Real providers only spend money when model mode is live and a budget cap is set.</p>
          <div className="flex gap-2">
            <Button busy={act.busy} onClick={() => act.run(async () => {
              await api(`/agents/${a.key}`, { method: "PATCH", json: { model_provider: provider, model_id: model } });
              setEdit(false); onSaved();
            })}>Save</Button>
            <Button variant="ghost" onClick={() => { setEdit(false); setProvider(a.model_provider); setModel(a.model_id); }}>Cancel</Button>
          </div>
          <ErrorNote error={act.error} />
        </div>
      ) : (
        <div className="mt-3 flex gap-2">
          <Button variant="ghost" onClick={() => setEdit(true)}>Change model</Button>
          {a.key !== "director" && (
            <Button variant="ghost" busy={act.busy} onClick={() => act.run(async () => {
              await api(`/agents/${a.key}`, { method: "PATCH", json: { status: a.status === "active" ? "inactive" : "active" } });
              onSaved();
            })}>{a.status === "active" ? "Deactivate" : "Activate"}</Button>
          )}
        </div>
      )}
    </Card>
  );
}

function Routes({ agentKey }: { agentKey: string }) {
  const data = useLiveData(() => api<AgentRoutes>(`/agents/${agentKey}/routes`),
    (e) => (e.action === "agent.routes_changed" || e.action === "model.routed") && e.target === `agent:${agentKey}`);
  const [edit, setEdit] = useState(false);
  const [draft, setDraft] = useState<Record<"cheap" | "private", ModelRoute>>({
    cheap: { provider: "", model_id: "" }, private: { provider: "", model_id: "" } });
  const act = useAction();
  const routes = data.data?.routes ?? {};
  const last = data.data?.decisions?.[0];
  const open = () => {
    setDraft({ cheap: routes.cheap ?? { provider: "", model_id: "" }, private: routes.private ?? { provider: "", model_id: "" } });
    setEdit(true);
  };
  const names = ["cheap", "private"] as const;
  return (
    <div className="mt-3 rounded-lg bg-white/[0.03] p-2 text-xs">
      <div className="flex items-center justify-between">
        <span className="text-slate-500">Model routes</span>
        {/* editing starts from the saved routes only: PUT replaces them all, so a missing load must not read as "none" */}
        {!edit && data.data && !data.error && <button onClick={open} className="text-cyan-300 hover:underline">Edit</button>}
      </div>
      <ErrorNote error={data.error} />
      {edit ? (
        <div className="mt-2 space-y-2">
          {names.map((n) => (
            <div key={n}>
              <div className="text-slate-400">{n} <span className="text-slate-500">· {ROUTE_HELP[n]}</span></div>
              <div className="mt-1 flex gap-2">
                <select value={draft[n].provider} className={inputCls}
                  onChange={(e) => setDraft({ ...draft, [n]: { ...draft[n], provider: e.target.value } })}>
                  <option value="">none</option>
                  {ROUTE_PROVIDERS[n].map((p) => <option key={p}>{p}</option>)}
                </select>
                <input value={draft[n].model_id} className={inputCls} placeholder="model id"
                  onChange={(e) => setDraft({ ...draft, [n]: { ...draft[n], model_id: e.target.value } })} />
              </div>
            </div>
          ))}
          <p className="text-[11px] text-slate-500">A route needs a priced model so the budget caps apply. A local private route is kept but not used until a local model is installed.</p>
          <div className="flex gap-2">
            <Button busy={act.busy} onClick={() => act.run(async () => {
              const body = Object.fromEntries(names.map((n) => [n, draft[n].provider ? draft[n] : null]));
              await api(`/agents/${agentKey}/routes`, { method: "PUT", json: body });
              setEdit(false); data.refresh();
            })}>Save routes</Button>
            <Button variant="ghost" onClick={() => setEdit(false)}>Cancel</Button>
          </div>
          <ErrorNote error={act.error} />
        </div>
      ) : (
        <>
          <div className="mt-1 space-y-0.5 text-slate-300">
            {names.map((n) => (
              <div key={n} title={ROUTE_HELP[n]}>{n}: {routes[n] ? `${routes[n]!.provider} ${routes[n]!.model_id}` : <span className="text-slate-500">default model</span>}</div>
            ))}
          </div>
          {last && (
            <div className="mt-1 truncate text-[11px] text-slate-500" title={last.reason}>
              Last routed {toDate(last.at).toLocaleString()}: {last.route ?? "default"} · {last.reason}
            </div>
          )}
        </>
      )}
    </div>
  );
}

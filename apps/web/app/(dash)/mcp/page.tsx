"use client";

import Link from "next/link";
import { api, timeAgo } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { ToolsView } from "@/lib/types";
import { Card, Empty, ErrorNote, PageHeader, Stat, cx } from "@/components/ui";

const configEvent = (e: { action: string }) =>
  e.action.startsWith("agent.") || e.action.startsWith("system.") || e.action.startsWith("budget.");

const STATE_TONE: Record<string, string> = {
  live: "border-emerald-400/30 text-emerald-300",
  simulated: "border-sky-400/30 text-sky-300",
  available: "border-emerald-400/30 text-emerald-300",
  planned: "border-white/10 text-slate-400",
};
const RISK_TONE: Record<string, string> = {
  read: "text-slate-400", write_internal: "text-sky-300", external: "text-amber-300", irreversible: "text-rose-300",
};
const RISK_LABEL: Record<string, string> = {
  read: "read", write_internal: "internal", external: "needs approval", irreversible: "needs approval",
};

function StateBadge({ state }: { state: string }) {
  return (
    <span className={cx("whitespace-nowrap rounded-full border px-2 py-0.5 text-xs", STATE_TONE[state] ?? "border-rose-400/30 text-rose-300")}>
      {state}
    </span>
  );
}

export default function McpPage() {
  const v = useLiveData(() => api<ToolsView>("/connections/tools"), configEvent);
  const d = v.data;
  const live = d?.agents.filter((a) => a.state === "live").length ?? 0;
  const problems = d?.agents.filter((a) => a.status === "active" && !["live", "simulated"].includes(a.state)) ?? [];

  return (
    <>
      <PageHeader title="MCP Integrations"
        subtitle="Which tools and services each agent may use, how they are connected right now, and what needs your approval." />
      <ErrorNote error={v.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Agent mode" value={d ? (d.model_mode === "live" ? "live" : "simulated") : "…"}
          tone={d?.model_mode === "live" ? "good" : "info"} hint={d ? (d.model_mode === "live" ? "real models within your spend caps" : "free simulated agents") : ""} accent="cyan" />
        <Stat label="Agents on real models" value={d ? `${live} / ${d.agents.length}` : "…"} tone="good" />
        <Stat label="Need attention" value={d ? problems.length : "…"} tone={problems.length ? "warn" : "good"}
          hint={problems.length ? problems.map((a) => a.key).join(", ") : d ? "no connection problems" : ""} />
        <Stat label="MCP servers for agents" value={d ? d.mcp_servers.length : "…"} tone="muted"
          hint={d?.mcp_servers.length ? "n8n documentation only" : "Configured per agent"} accent="violet" />
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-5">
        <div className="space-y-4 xl:col-span-3">
          <Card title="Agents and their tools" action={<Link href="/agents" className="text-xs text-cyan-300 hover:underline">AI Agents →</Link>}>
            <ul className="space-y-3">
              {d?.agents.map((a) => (
                <li key={a.key} className="rounded-xl border border-white/5 bg-white/[0.02] p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="flex-1 text-sm font-medium text-white">{a.name}</span>
                    {a.status !== "active" && <span className="text-xs text-slate-500">inactive</span>}
                    <StateBadge state={a.state} />
                  </div>
                  <div className="mt-1 text-xs text-slate-400">
                    {a.tool}{a.model && a.model !== "local" ? <span className="font-mono text-slate-500"> · {a.model}</span> : null}
                  </div>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {a.actions.map((x) => (
                      <span key={x.name} title={`risk: ${x.risk}`}
                        className={cx("rounded-md border border-white/5 bg-navy-950/60 px-1.5 py-0.5 font-mono text-[11px]", RISK_TONE[x.risk] ?? "text-rose-300")}>
                        {x.name}{RISK_LABEL[x.risk] === "needs approval" ? " ⚑" : ""}
                      </span>
                    ))}
                  </div>
                </li>
              ))}
            </ul>
            <p className="mt-3 text-[11px] text-slate-500">⚑ = the agent may ask for it, but it only happens after your approval (payments are never done by agents).</p>
          </Card>
        </div>

        <div className="space-y-4 xl:col-span-2">
          <Card title="Connections">
            <ul className="divide-y divide-white/5">
              {d?.integrations.map((i) => (
                <li key={i.name} className="flex items-center gap-3 py-2 text-sm">
                  <div className="min-w-0 flex-1">
                    <div className="text-slate-100">{i.name} <span className="text-[11px] uppercase tracking-wider text-slate-500">{i.kind}</span></div>
                    {i.secret_ref && (
                      <div className="font-mono text-[11px] text-slate-500">
                        {i.secret_ref}: {i.key_set ? <span className="text-emerald-300">set</span> : <span className="text-slate-400">not set</span>}
                      </div>
                    )}
                  </div>
                  <StateBadge state={i.state} />
                </li>
              ))}
            </ul>
            <p className="mt-2 text-[11px] text-slate-500">Keys live only in <code className="font-mono">.env</code> on this PC. This page shows whether a key is set, never its value.</p>
          </Card>

          <Card title="Checks on this PC">
            <ul className="space-y-1.5 text-sm">
              {d && ([
                ["Claude Code installed", d.checks.claude_code_installed],
                ["Isolated test runner (Docker)", d.checks.test_runner],
                ["Local search model", d.checks.embeddings],
                ["Background runs", d.checks.background_runs],
              ] as [string, boolean][]).map(([label, ok]) => (
                <li key={label} className="flex items-center gap-2">
                  <span className={cx("h-1.5 w-1.5 rounded-full", ok ? "bg-emerald-400" : "bg-slate-500")} />
                  <span className="text-slate-300">{label}</span>
                  <span className={cx("ml-auto text-xs", ok ? "text-emerald-300" : "text-slate-500")}>{ok ? "on" : "off"}</span>
                </li>
              ))}
            </ul>
            {d && <p className="mt-2 text-[11px] text-slate-500">Checked {timeAgo(d.checked_at)}.</p>}
          </Card>

          <Card title="MCP servers">
            <Empty>
              No MCP server is connected to any agent. Claude Code runs with MCP turned off on purpose, so an agent cannot reach
              tools outside its project folder. Connecting one is your decision and would be added here with its permissions.
            </Empty>
          </Card>
        </div>
      </div>
    </>
  );
}

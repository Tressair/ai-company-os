"use client";

import { useState } from "react";
import { api, duration, usd } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { Analytics, BudgetSummary } from "@/lib/types";
import { Card, Empty, ErrorNote, PageHeader, Stat, cx } from "@/components/ui";

const WINDOWS = [7, 30, 90] as const;

export default function AnalyticsPage() {
  const [days, setDays] = useState<number>(30);
  const stats = useLiveData(() => api<Analytics>(`/analytics?days=${days}`),
    (e) => !e.action.startsWith("auth."), [days]);
  const budget = useLiveData(() => api<BudgetSummary>("/budget"), (e) => e.action.startsWith("task.") || e.action === "budget.changed");
  const a = stats.data;
  const qaTotal = a ? a.qa.pass + a.qa.fail : 0;

  return (
    <>
      <PageHeader title="Analytics"
        subtitle="Counted from the database: requests, steps, QA, time, API usage and estimated costs. Nothing is invented."
        action={
          <div className="flex gap-1">
            {WINDOWS.map((w) => (
              <button key={w} onClick={() => setDays(w)}
                className={cx("rounded-full border px-3 py-1 text-xs", days === w ? "border-cyan-400/50 bg-cyan-400/10 text-cyan-200" : "border-white/10 text-slate-300 hover:bg-white/5")}>
                {w} days
              </button>
            ))}
          </div>
        } />
      <ErrorNote error={stats.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Stat label="Requests" value={a?.requests.total ?? "…"} hint={a ? `${a.requests.by_status.done ?? 0} accepted · ${a.requests.by_status.review ?? 0} in review` : ""} accent="cyan" />
        <Stat label="Steps done" value={a?.tasks.completed ?? "…"} tone="good" hint={a ? `${a.tasks.failed} failed · ${a.tasks.pending} pending` : ""} />
        <Stat label="QA pass rate" value={a ? (qaTotal ? `${Math.round((a.qa.pass / qaTotal) * 100)}%` : "—") : "…"}
          tone={a && a.qa.fail ? "warn" : "good"} hint={a ? `${a.qa.pass} pass · ${a.qa.fail} fail` : ""} accent="violet" />
        <Stat label="Avg run time" value={a ? duration(a.execution_seconds.avg) : "…"} hint={a ? `max ${duration(a.execution_seconds.max)} · ${a.execution_seconds.count} runs` : ""} />
        <Stat label="API calls" value={a?.api_usage.calls ?? "…"} hint={`last ${days} days`} accent="cyan" />
        <Stat label="Spend this month" value={a ? usd(a.costs.spent_month_usd) : "…"} hint={a ? `cap ${usd(a.costs.caps.monthly_usd)} · estimated` : ""} accent="violet" />
      </div>

      {a && (
        <div className="mt-4 grid gap-4 lg:grid-cols-2">
          <Series a={a} title="Requests and steps per day" bars={[
            { key: "requests", label: "requests", cls: "bg-violet-400/80" },
            { key: "steps_done", label: "steps done", cls: "bg-cyan-400/80" },
            { key: "steps_failed", label: "failed", cls: "bg-rose-400/80" },
          ]} />
          <Series a={a} title="Estimated API cost per day" money bars={[{ key: "cost_usd", label: "USD", cls: "bg-gradient-to-t from-blue-600 to-cyan-400" }]} />

          <Card title="API usage by provider">
            {a.api_usage.by_provider.length === 0 ? <Empty>No model calls in this period.</Empty> : (
              <table className="w-full text-sm">
                <thead className="text-left text-xs text-slate-500">
                  <tr><th className="py-1 font-normal">Provider</th><th className="font-normal">Calls</th><th className="font-normal">Tokens in / out</th><th className="text-right font-normal">Cost</th></tr>
                </thead>
                <tbody className="divide-y divide-white/5 tabular-nums text-slate-300">
                  {a.api_usage.by_provider.map((p) => (
                    <tr key={p.provider}>
                      <td className="py-1.5 text-slate-200">{p.provider}</td><td>{p.calls}</td>
                      <td>{p.input_tokens.toLocaleString()} / {p.output_tokens.toLocaleString()}</td>
                      <td className="text-right">{usd(p.cost_usd, 4)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Card>

          <Card title="Cost by agent">
            <Bars rows={(a.api_usage.by_agent ?? []).map((x) => ({ label: x.agent, value: x.cost_usd, hint: `${x.calls} calls` }))} money
              empty="No model calls in this period." />
            {budget.data && (
              <p className="mt-3 text-xs text-slate-500">
                This month: {usd(budget.data.spent_month_usd)} of {usd(budget.data.caps.monthly_usd)} · today {usd(budget.data.spent_today_usd)} of {usd(budget.data.caps.daily_usd)}.
              </p>
            )}
          </Card>

          <Card title="Steps by status">
            <Bars rows={Object.entries(a.tasks.by_status).map(([k, v]) => ({ label: k.replace(/_/g, " "), value: v }))} empty="No steps yet." />
          </Card>

          <Card title="Knowledge and memory">
            <Bars rows={Object.entries(a.knowledge.by_kind).map(([k, v]) => ({ label: k, value: v }))} empty="No knowledge yet." />
            <p className="mt-3 text-xs text-slate-400">
              {a.knowledge.by_status.verified ?? 0} verified · {a.knowledge.by_status.assumption ?? 0} assumptions ·{" "}
              {a.knowledge.updated_in_window} updated in this period · {a.knowledge.proposals_pending ?? 0} agent proposals waiting
            </p>
          </Card>

          <Card title="Failures" className="lg:col-span-2">
            {Object.keys(a.failures).length === 0 ? <Empty>No crashes, blocked requests or memory write failures in this period.</Empty> : (
              <Bars rows={Object.entries(a.failures).map(([k, v]) => ({ label: k, value: v }))} tone="bg-rose-400/80" empty="" />
            )}
          </Card>
        </div>
      )}
    </>
  );
}

function Series({ a, title, bars, money }: {
  a: Analytics; title: string; money?: boolean;
  bars: { key: "requests" | "steps_done" | "steps_failed" | "cost_usd"; label: string; cls: string }[];
}) {
  const total = (d: Analytics["daily"][number]) => bars.reduce((s, b) => s + Number(d[b.key]), 0);
  const peak = Math.max(0, ...a.daily.map(total));
  const max = Math.max(money ? 0.0001 : 1, peak);
  const H = 140;
  return (
    <Card title={title}>
      <div className="flex items-end gap-[3px]">
        {a.daily.map((d) => (
          <div key={d.day} className="flex min-w-0 flex-1 flex-col items-center gap-1"
            title={`${d.day}: ` + bars.map((b) => `${b.label} ${money ? usd(Number(d[b.key]), 4) : d[b.key]}`).join(", ")}>
            <div className="flex w-full flex-col justify-end overflow-hidden rounded-sm bg-white/[0.03]" style={{ height: H }}>
              {[...bars].reverse().map((b) => (
                <div key={b.key} className={cx(b.cls, "transition-all duration-700")} style={{ height: (Number(d[b.key]) / max) * H }} />
              ))}
            </div>
          </div>
        ))}
      </div>
      <div className="mt-2 flex justify-between text-[10px] text-slate-500">
        <span>{a.daily[0]?.day.slice(5)}</span><span>{a.daily[a.daily.length - 1]?.day.slice(5)}</span>
      </div>
      <div className="mt-2 flex flex-wrap gap-3 text-[11px] text-slate-400">
        {bars.map((b) => <span key={b.key}><i className={cx("mr-1 inline-block h-2 w-2 rounded-sm", b.cls)} />{b.label}</span>)}
        <span className="ml-auto">peak {money ? usd(peak, 4) : peak} / day</span>
      </div>
    </Card>
  );
}

function Bars({ rows, money, empty, tone = "bg-gradient-to-r from-blue-600 to-cyan-400" }: {
  rows: { label: string; value: number; hint?: string }[]; money?: boolean; empty: string; tone?: string;
}) {
  if (rows.length === 0) return empty ? <Empty>{empty}</Empty> : null;
  const max = Math.max(...rows.map((r) => r.value), money ? 0.0001 : 1);
  return (
    <ul className="space-y-2">
      {[...rows].sort((x, y) => y.value - x.value).map((r) => (
        <li key={r.label} className="text-xs">
          <div className="flex justify-between text-slate-300">
            <span>{r.label}{r.hint && <span className="ml-2 text-slate-500">{r.hint}</span>}</span>
            <span className="tabular-nums">{money ? usd(r.value, 4) : r.value}</span>
          </div>
          <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-white/5">
            <div className={cx("h-full rounded-full transition-all duration-700", tone)} style={{ width: `${(r.value / max) * 100}%` }} />
          </div>
        </li>
      ))}
    </ul>
  );
}

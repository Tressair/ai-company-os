"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { api, duration, timeAgo, usd } from "@/lib/api";
import { useLive, useLiveData } from "@/lib/live";
import type { Agent, Analytics, AuditEvent, Project, Task } from "@/lib/types";
import { EventRow } from "@/components/feed";
import { Button, Card, Empty, ErrorNote, PageHeader, Stat, StatusBadge, cx, inputCls, useAction } from "@/components/ui";

export default function CommandCenter() {
  const stats = useLiveData(() => api<Analytics>("/analytics"));
  const a = stats.data;
  return (
    <>
      <PageHeader title="Command Center" subtitle="What your AI company is doing right now. Every number and event comes from the live system." />
      <ErrorNote error={stats.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Stat label="Agents working" value={a ? `${a.agents.busy}/${a.agents.active}` : "…"} hint="busy / active" accent="cyan" />
        <Stat label="Requests running" value={a ? (a.requests.by_status.in_progress ?? 0) + (a.requests.by_status.todo ?? 0) : "…"}
          hint={a ? `${a.requests.by_status.review ?? 0} ready for review` : ""} />
        <Stat label="Approvals" value={a?.approvals_pending ?? "…"} tone={a?.approvals_pending ? "warn" : "good"} hint="waiting for you" accent="violet" />
        <Stat label="Steps completed" value={a?.tasks.completed ?? "…"} tone="good" hint={a ? `${a.tasks.pending} pending · ${a.tasks.failed} failed` : ""} />
        <Stat label="QA verdicts" value={a ? `${a.qa.pass} / ${a.qa.fail}` : "…"} hint="pass / fail" tone={a?.qa.fail ? "warn" : "good"} accent="cyan" />
        <Stat label="Spend this month" value={a ? usd(a.costs.spent_month_usd) : "…"}
          hint={a ? `cap ${usd(a.costs.caps.monthly_usd)} · today ${usd(a.costs.spent_today_usd)}` : ""} accent="violet" />
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-5">
        <div className="space-y-4 lg:col-span-3">
          <NewRequest />
          <AgentStrip />
          <RecentRequests />
        </div>
        <div className="space-y-4 lg:col-span-2">
          <LiveFeed />
          {a && <Week a={a} />}
        </div>
      </div>
    </>
  );
}

function NewRequest() {
  const projects = useLiveData(() => api<Project[]>("/projects"), (e) => e.action.startsWith("project."));
  const [text, setText] = useState("");
  const [project, setProject] = useState("os");
  const [reviewPlan, setReviewPlan] = useState(false);
  const [sent, setSent] = useState<(Task & { reviewPlan: boolean }) | null>(null);
  const { busy, error, run } = useAction();

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    await run(async () => {
      const t = await api<Task>("/requests", { method: "POST", json: { project_key: project, text, review_plan: reviewPlan } });
      setSent({ ...t, reviewPlan });
      setText("");
    });
  }

  return (
    <Card title="Give the company a task">
      <form onSubmit={submit} className="space-y-3">
        <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} className={inputCls}
          placeholder="e.g. Research three competitors and write a one-page summary" />
        <div className="flex flex-wrap items-center gap-2">
          <select value={project} onChange={(e) => setProject(e.target.value)} className={cx(inputCls, "w-auto")}>
            {(projects.data ?? []).map((p) => <option key={p.key} value={p.key}>{p.name}</option>)}
          </select>
          <label className="flex items-center gap-2 text-xs text-slate-400">
            <input type="checkbox" checked={reviewPlan} onChange={(e) => setReviewPlan(e.target.checked)} className="accent-cyan-400" />
            Let me review the plan first
          </label>
          <Button type="submit" busy={busy} disabled={text.trim().length < 3}>Send to Director</Button>
          {sent && (
            <Link href={sent.reviewPlan ? `/workflow?open=${sent.id}` : `/tasks?open=${sent.id}`} className="text-sm text-cyan-300 hover:underline">
              {sent.reviewPlan ? `Request #${sent.id}: review its plan →` : `Request #${sent.id} queued, follow it →`}
            </Link>
          )}
        </div>
        <ErrorNote error={error} />
      </form>
    </Card>
  );
}

function AgentStrip() {
  const agents = useLiveData(() => api<Agent[]>("/agents"), (e) => e.action === "agent.updated");
  const working = useLiveData(() => api<Task[]>("/tasks?status=in_progress&limit=50"),
    (e) => e.action.startsWith("task.") || e.action.startsWith("review.") || e.action.startsWith("approval."));
  const busy = useMemo(() => {
    const m = new Map<string, Task>();
    for (const t of working.data ?? []) if (t.kind !== "root" && t.assignee_key) m.set(t.assignee_key, t);
    return m;
  }, [working.data]);

  return (
    <Card title="Agents" action={<Link href="/agents" className="text-xs text-cyan-300 hover:underline">All agents →</Link>}>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {(agents.data ?? []).map((ag) => {
          const t = busy.get(ag.key);
          return (
            <div key={ag.key} className={cx("relative overflow-hidden rounded-xl border p-3 transition",
              t ? "border-cyan-400/40 bg-cyan-400/5 glow-ring" : "border-white/10 bg-white/[0.03]")}>
              {t && <div className="absolute inset-x-0 bottom-0 h-0.5 progress-flow" />}
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-sm font-medium text-white">{ag.name}</span>
                <span className={cx("h-2 w-2 shrink-0 rounded-full", ag.status !== "active" ? "bg-slate-600" : t ? "bg-cyan-400 animate-pulse-dot" : "bg-emerald-400/70")} />
              </div>
              <div className="mt-0.5 truncate text-xs text-slate-400">
                {ag.status !== "active" ? "inactive" : t ? `#${t.root_id} · ${t.title}` : "idle"}
              </div>
            </div>
          );
        })}
      </div>
    </Card>
  );
}

function RecentRequests() {
  const roots = useLiveData(() => api<Task[]>("/tasks?roots_only=true&limit=8"),
    (e) => e.action.startsWith("request.") || e.action.startsWith("task.") || e.action.startsWith("approval."));
  return (
    <Card title="Recent requests" action={<Link href="/tasks" className="text-xs text-cyan-300 hover:underline">Task Manager →</Link>}>
      {roots.data?.length === 0 && <Empty>No requests yet. Give the company its first task above.</Empty>}
      <ul className="divide-y divide-white/5">
        {(roots.data ?? []).map((t) => (
          <li key={t.id}>
            <Link href={`/tasks?open=${t.id}`} className="flex items-center gap-3 rounded-lg px-2 py-2.5 hover:bg-white/5">
              <span className="w-10 text-xs tabular-nums text-slate-500">#{t.id}</span>
              <span className="min-w-0 flex-1 truncate text-sm text-slate-200">{t.title}</span>
              <span className="hidden text-xs text-slate-500 sm:inline">{timeAgo(t.created_at)}</span>
              <StatusBadge status={t.status} />
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function LiveFeed() {
  const { events } = useLive();
  const history = useLiveData(() => api<AuditEvent[]>("/audit?limit=15"));
  const shown = useMemo(() => {
    const seen = new Set(events.map((e) => e.id));
    return [...events, ...(history.data ?? []).filter((e) => !seen.has(e.id))].slice(0, 15);
  }, [events, history.data]);
  const freshIds = new Set(events.slice(0, 5).map((e) => e.id));
  return (
    <Card title="Live activity" action={<Link href="/activity" className="text-xs text-cyan-300 hover:underline">Full feed →</Link>}>
      {shown.length === 0 && <Empty>Waiting for the first event…</Empty>}
      <div className="space-y-0.5">{shown.map((e) => <EventRow key={e.id} e={e} fresh={freshIds.has(e.id)} />)}</div>
    </Card>
  );
}

function Week({ a }: { a: Analytics }) {
  const max = Math.max(1, ...a.daily.map((d) => d.steps_done + d.steps_failed + d.requests));
  return (
    <Card title={`Last ${a.window_days} days`}>
      <div className="flex gap-2">
        {a.daily.map((d) => (
          <div key={d.day} className="flex flex-1 flex-col items-center gap-1" title={`${d.day}: ${d.requests} requests, ${d.steps_done} steps done, ${d.steps_failed} failed, ${usd(d.cost_usd, 4)}`}>
            <div className="flex h-[110px] w-full flex-col justify-end overflow-hidden rounded-md bg-white/[0.03]">
              <div className="bg-rose-400/80 transition-all duration-700" style={{ height: (d.steps_failed / max) * 110 }} />
              <div className="bg-gradient-to-t from-blue-600 to-cyan-400 transition-all duration-700" style={{ height: (d.steps_done / max) * 110 }} />
              <div className="bg-violet-400/80 transition-all duration-700" style={{ height: (d.requests / max) * 110 }} />
            </div>
            <span className="text-[10px] text-slate-500">{d.day.slice(5)}</span>
          </div>
        ))}
      </div>
      <div className="mt-3 flex flex-wrap gap-3 text-[11px] text-slate-400">
        <span><i className="mr-1 inline-block h-2 w-2 rounded-sm bg-violet-400" />requests</span>
        <span><i className="mr-1 inline-block h-2 w-2 rounded-sm bg-cyan-400" />steps done</span>
        <span><i className="mr-1 inline-block h-2 w-2 rounded-sm bg-rose-400" />failed</span>
        <span className="ml-auto">avg run {duration(a.execution_seconds.avg)}</span>
      </div>
    </Card>
  );
}

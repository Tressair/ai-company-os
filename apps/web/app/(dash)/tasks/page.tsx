"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { api, timeAgo } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { AuditEvent, Task, TaskDetail } from "@/lib/types";
import { Button, Card, Empty, ErrorNote, PageHeader, Pre, StatusBadge, cx, inputCls, useAction } from "@/components/ui";

const FILTERS = [
  ["", "All"], ["plan_review", "Plan to review"], ["in_progress", "Working"], ["review", "Ready for review"], ["blocked", "Blocked"], ["done", "Done"],
] as const;

const touches = (e: AuditEvent) =>
  e.action.startsWith("task.") || e.action.startsWith("request.") || e.action.startsWith("review.") || e.action.startsWith("approval.");

export default function TasksPage() {
  return (
    <Suspense>
      <Tasks />
    </Suspense>
  );
}

function Tasks() {
  const params = useSearchParams();
  const router = useRouter();
  const open = Number(params.get("open")) || null;
  const [filter, setFilter] = useState("");
  const roots = useLiveData(
    () => api<Task[]>(`/tasks?roots_only=true&limit=200${filter ? `&status=${filter}` : ""}`),
    touches,
    [filter],
  );

  return (
    <>
      <PageHeader title="Task Manager" subtitle="Every request, its plan, each agent's step and the handoffs between them." />
      <div className="mb-4 flex flex-wrap gap-2">
        {FILTERS.map(([v, label]) => (
          <button key={v} onClick={() => setFilter(v)}
            className={cx("rounded-full border px-3 py-1 text-xs transition", filter === v ? "border-cyan-400/50 bg-cyan-400/10 text-cyan-200" : "border-white/10 text-slate-300 hover:bg-white/5")}>
            {label}
          </button>
        ))}
      </div>
      <ErrorNote error={roots.error} />
      <div className="grid gap-4 lg:grid-cols-5">
        <Card className={cx("lg:col-span-2", open !== null && "hidden lg:block")} title={`Requests (${roots.data?.length ?? 0})`}>
          {roots.data?.length === 0 && <Empty>Nothing here.</Empty>}
          <ul className="max-h-[70vh] space-y-1 overflow-y-auto pr-1">
            {(roots.data ?? []).map((t) => (
              <li key={t.id}>
                <button onClick={() => router.replace(`/tasks?open=${t.id}`)}
                  className={cx("w-full rounded-lg border px-3 py-2.5 text-left transition", open === t.id ? "border-cyan-400/40 bg-cyan-400/5" : "border-transparent hover:bg-white/5")}>
                  <div className="flex items-center gap-2">
                    <span className="text-xs tabular-nums text-slate-500">#{t.id}</span>
                    <span className="min-w-0 flex-1 truncate text-sm text-slate-200">{t.title}</span>
                  </div>
                  <div className="mt-1 flex items-center justify-between">
                    <span className="text-[11px] text-slate-500">{timeAgo(t.created_at)}</span>
                    <StatusBadge status={t.status} />
                  </div>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <div className="lg:col-span-3">
          {open ? <Detail id={open} onClose={() => router.replace("/tasks")} /> : (
            <Card><Empty>Pick a request to see its plan, steps and messages.</Empty></Card>
          )}
        </div>
      </div>
    </>
  );
}

function Detail({ id, onClose }: { id: number; onClose: () => void }) {
  const d = useLiveData(() => api<TaskDetail>(`/tasks/${id}`), touches, [id]);
  const [step, setStep] = useState<number | null>(null);
  const [note, setNote] = useState("");
  const act = useAction();
  const t = d.data;
  if (d.error) return <ErrorNote error={d.error} />;
  if (!t || t.id !== id) return <Card><div className="text-sm text-slate-400">Loading…</div></Card>;
  const done = t.subtasks.filter((s) => s.status === "done").length;
  const pct = t.subtasks.length ? Math.round((done / t.subtasks.length) * 100) : 0;

  return (
    <div className="space-y-4">
      <Card
        title={<span>Request #{t.id}</span>}
        action={<button onClick={onClose} className="text-xs text-slate-400 hover:text-white lg:hidden">← back</button>}
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <h3 className="min-w-0 flex-1 text-base font-medium text-white">{t.title}</h3>
          <StatusBadge status={t.status} />
        </div>
        <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-white/5">
          <div className={cx("h-full rounded-full transition-all duration-700", t.status === "in_progress" ? "progress-flow" : "bg-gradient-to-r from-blue-500 to-cyan-400")} style={{ width: `${pct}%` }} />
        </div>
        <div className="mt-1 text-xs text-slate-400">{done} of {t.subtasks.length} steps done</div>

        {t.status === "plan_review" && (
          <div className="mt-4 rounded-xl border border-amber-400/30 bg-amber-400/10 p-3 text-sm text-amber-100">
            The Director&apos;s plan is waiting for you. Nothing runs until you start it.{" "}
            <Link href={`/workflow?open=${t.id}`} className="text-cyan-300 hover:underline">Review and start the plan →</Link>
          </div>
        )}
        {(t.status === "review" || t.status === "blocked") && (
          <div className="mt-4 space-y-2 rounded-xl border border-white/10 bg-white/[0.03] p-3">
            <input value={note} onChange={(e) => setNote(e.target.value)} className={inputCls}
              placeholder={t.status === "review" ? "Note for the record (optional)" : "What changed? (optional)"} />
            <div className="flex gap-2">
              {t.status === "review" && (
                <Button variant="good" busy={act.busy} onClick={() => act.run(async () => {
                  await api(`/tasks/${t.id}/accept`, { method: "POST", json: { note } }); setNote(""); d.refresh();
                })}>Accept result</Button>
              )}
              {t.status === "blocked" && (
                <Button busy={act.busy} onClick={() => act.run(async () => {
                  await api(`/tasks/${t.id}/resume`, { method: "POST", json: { note } }); setNote(""); d.refresh();
                })}>Resume request</Button>
              )}
            </div>
            <ErrorNote error={act.error} />
          </div>
        )}
      </Card>

      <Card title="Steps">
        {t.subtasks.length === 0 && <Empty>The Director has not planned this request yet.</Empty>}
        <ol className="relative space-y-2 border-l border-white/10 pl-5">
          {t.subtasks.map((s) => (
            <li key={s.id} className="relative">
              <span className={cx("absolute -left-[26px] top-3 h-3 w-3 rounded-full border-2 border-navy-950",
                s.status === "done" ? "bg-emerald-400" : s.status === "in_progress" ? "bg-cyan-400 animate-pulse-dot" : s.status === "failed" ? "bg-rose-400" : s.status === "awaiting_approval" ? "bg-amber-400" : "bg-slate-600")} />
              <button onClick={() => setStep(step === s.id ? null : s.id)} className="w-full rounded-lg px-3 py-2 text-left hover:bg-white/5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-[11px] text-slate-400">{s.step_key}</span>
                  <span className="min-w-0 flex-1 truncate text-sm text-slate-200">{s.title}</span>
                  <StatusBadge status={s.status} />
                </div>
                <div className="mt-0.5 text-xs text-slate-500">
                  {s.assignee_key}{s.depends_on.length ? ` · after ${s.depends_on.join(", ")}` : ""}{s.round > 1 ? ` · round ${s.round}` : ""}
                </div>
              </button>
              {step === s.id && <StepDetail id={s.id} />}
            </li>
          ))}
        </ol>
      </Card>

      <Card title="Conversation with the Director">
        <Messages messages={t.messages} />
      </Card>
    </div>
  );
}

function StepDetail({ id }: { id: number }) {
  const d = useLiveData(() => api<TaskDetail>(`/tasks/${id}`), touches);
  if (!d.data) return <div className="px-3 py-2 text-xs text-slate-500">Loading…</div>;
  return (
    <div className="mb-2 ml-3 space-y-3 rounded-lg border border-white/5 bg-navy-950/40 p-3">
      {d.data.result_summary && <Pre>{d.data.result_summary}</Pre>}
      <Messages messages={d.data.messages} />
    </div>
  );
}

function Messages({ messages }: { messages: TaskDetail["messages"] }) {
  if (!messages.length) return <Empty>No messages yet.</Empty>;
  return (
    <ul className="space-y-2">
      {messages.map((m) => (
        <li key={m.id} className="rounded-lg border border-white/5 bg-white/[0.02] p-3">
          <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
            <span className="font-medium text-cyan-200">{m.from_agent}</span>
            {m.to_agent && <span className="text-slate-500">→ {m.to_agent}</span>}
            <span className="rounded bg-white/5 px-1.5 text-[10px] uppercase tracking-wide text-slate-400">{m.type}</span>
            <span className="ml-auto text-slate-500">{timeAgo(m.created_at)}</span>
          </div>
          <div className="whitespace-pre-wrap break-words text-sm text-slate-300">{m.body.length > 1500 ? `${m.body.slice(0, 1500)}…` : m.body}</div>
        </li>
      ))}
    </ul>
  );
}

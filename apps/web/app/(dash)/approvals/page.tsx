"use client";

import Link from "next/link";
import { useState } from "react";
import { api, timeAgo, toDate } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { Approval, SystemEscalation } from "@/lib/types";
import { Button, Card, Empty, ErrorNote, PageHeader, Pre, StatusBadge, cx, inputCls, useAction } from "@/components/ui";

const LABEL: Record<string, string> = { memory_note: "memory note", escalation: "stuck request" };

const RISK: Record<string, string> = {
  irreversible: "border-rose-400/40 bg-rose-400/10 text-rose-200",
  high: "border-amber-400/40 bg-amber-400/10 text-amber-200",
};

export default function ApprovalsPage() {
  const [tab, setTab] = useState<"pending" | "">("pending");
  const list = useLiveData(() => api<Approval[]>(`/approvals?status=${tab}`), (e) => e.action.startsWith("approval.") || e.action === "escalation.raised" || e.action === "request.resumed", [tab]);

  return (
    <>
      <PageHeader title="Approvals" subtitle="Agents stop and wait here before anything risky (deploys, spending, publishing, deleting), when they propose a note for the company memory, and when a request is stuck and needs your decision." />
      <SystemAlerts />
      <div className="mb-4 flex gap-2">
        {([["pending", "Waiting"], ["", "History"]] as const).map(([v, label]) => (
          <button key={label} onClick={() => setTab(v)}
            className={cx("rounded-full border px-3 py-1 text-xs", tab === v ? "border-cyan-400/50 bg-cyan-400/10 text-cyan-200" : "border-white/10 text-slate-300 hover:bg-white/5")}>
            {label}
          </button>
        ))}
      </div>
      <ErrorNote error={list.error} />
      {list.data?.length === 0 && <Card><Empty>{tab ? "Nothing is waiting for you." : "No approvals yet."}</Empty></Card>}
      <div className="grid gap-4 xl:grid-cols-2">
        {(list.data ?? []).map((a) => <ApprovalCard key={a.id} a={a} onDone={list.refresh} />)}
      </div>
    </>
  );
}

function ApprovalCard({ a, onDone }: { a: Approval; onDone: () => void }) {
  const [note, setNote] = useState("");
  const act = useAction();
  const esc = a.action_type === "escalation";
  const hoursLeft = Math.max(0, (toDate(a.expires_at).getTime() - Date.now()) / 3.6e6);

  function decide(decision: "approve" | "reject") {
    act.run(async () => {
      await api(`/approvals/${a.id}/decision`, { method: "POST", json: { decision, note } });
      onDone();
    });
  }

  return (
    <Card>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-base font-medium text-white">{LABEL[a.action_type] ?? a.action_type}</span>
        <span className={cx("rounded-full border px-2 py-0.5 text-xs", RISK[a.risk] ?? "border-white/10 bg-white/5 text-slate-300")}>{a.risk}</span>
        <span className="ml-auto"><StatusBadge status={a.status} /></span>
      </div>
      <div className="mt-1 text-xs text-slate-400">
        Requested by {a.requested_by} · {timeAgo(a.created_at)} ·{" "}
        <Link href={`/tasks?open=${a.task_id}`} className="text-cyan-300 hover:underline">{esc ? "request" : "step"} #{a.task_id}</Link>
        {a.status === "pending" && <> · expires in {hoursLeft < 1 ? "under an hour" : `${Math.round(hoursLeft)} h`}</>}
      </div>
      {esc ? (
        <div className="mt-3 space-y-1 text-sm">
          <div className="text-slate-200">Stuck request: <b>{String(a.details.request ?? "")}</b></div>
          <Pre>{String(a.details.reason ?? "")}</Pre>
          <p className="text-xs text-slate-400">Retry: the failed steps run again (the same as Resume). Close request: it stops for good and is marked failed.</p>
        </div>
      ) : a.action_type === "memory_note" ? (
        <div className="mt-3 space-y-1 text-sm">
          <div className="text-slate-200">Proposed note: <b>{String(a.details.title ?? "")}</b></div>
          <div className="break-all font-mono text-[11px] text-slate-500">{String(a.details.path ?? "")}</div>
          <Pre>{String(a.details.excerpt ?? "")}</Pre>
          <p className="text-xs text-slate-400">Approve: the note becomes verified and agents can use it. Reject: it moves to Proposals/Rejected and is never used.</p>
        </div>
      ) : (
        <div className="mt-3"><Pre>{JSON.stringify(a.details, null, 2)}</Pre></div>
      )}
      {a.status === "pending" ? (
        <div className="mt-3 space-y-2">
          <input value={note} onChange={(e) => setNote(e.target.value)} className={inputCls} placeholder="Note (optional)" />
          <div className="flex gap-2">
            <Button variant="good" busy={act.busy} onClick={() => decide("approve")}>{esc ? "Retry" : "Approve"}</Button>
            <Button variant="danger" busy={act.busy} onClick={() => decide("reject")}>{esc ? "Close request" : "Reject"}</Button>
          </div>
          <ErrorNote error={act.error} />
        </div>
      ) : (
        <div className="mt-2 text-xs text-slate-400">
          {a.decided_by && <>Decided by {a.decided_by}{a.decided_at ? ` · ${timeAgo(a.decided_at)}` : ""}</>}
          {a.note && <> · “{a.note}”</>}
        </div>
      )}
    </Card>
  );
}

const SYS_LABEL: Record<string, string> = {
  "watchdog.escalated": "Self-repair needs you",
  "health.alert": "Health alert",
  "review.flagged": "Merged PR needs a step from you",
};

function SystemAlerts() {
  const list = useLiveData(() => api<SystemEscalation[]>("/escalations/system"),
    (e) => e.action in SYS_LABEL || e.action === "escalation.acknowledged", []);
  const act = useAction();
  if (!list.data?.length) return <ErrorNote error={list.error} />;

  function ack(id: number) {
    act.run(async () => {
      await api(`/escalations/system/${id}/acknowledge`, { method: "POST" });
      list.refresh();
    });
  }

  return (
    <Card className="mb-4 border-amber-400/30">
      <div className="text-base font-medium text-white">System alerts</div>
      <p className="mt-1 text-xs text-slate-400">Things the self-repair could not fix on its own, health alerts, and merged pull requests that need a step from you (a migration, new dependencies…), from the last 7 days. Acknowledge hides an alert; the activity log keeps it.</p>
      <ul className="mt-3 space-y-3">
        {list.data.map((s) => (
          <li key={s.id} className="rounded-lg border border-white/10 p-3">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <b className="text-amber-200">{SYS_LABEL[s.action] ?? s.action}</b>
              <span className="text-slate-400">{s.target} · {timeAgo(s.created_at)}</span>
              <span className="ml-auto"><Button busy={act.busy} onClick={() => ack(s.id)}>Acknowledge</Button></span>
            </div>
            <div className="mt-2"><Pre>{JSON.stringify(s.details, null, 2)}</Pre></div>
          </li>
        ))}
      </ul>
      <ErrorNote error={act.error} />
    </Card>
  );
}

"use client";

import { useMemo, useState } from "react";
import { api } from "@/lib/api";
import { useLive, useLiveData } from "@/lib/live";
import type { AuditEvent } from "@/lib/types";
import { EventRow } from "@/components/feed";
import { Card, Empty, ErrorNote, PageHeader, cx, inputCls } from "@/components/ui";

const GROUPS = [
  ["", "Everything"], ["task", "Work"], ["review", "QA"], ["approval", "Approvals"], ["brain", "Brain"],
  ["system", "System"], ["budget", "Budget"], ["auth", "Sign-ins"],
] as const;

export default function ActivityPage() {
  const [limit, setLimit] = useState(100);
  const [group, setGroup] = useState("");
  const [q, setQ] = useState("");
  const { events } = useLive();
  const history = useLiveData(() => api<AuditEvent[]>(`/audit?limit=${limit}`), undefined, [limit]);

  const rows = useMemo(() => {
    const seen = new Set<number>();
    return [...events, ...(history.data ?? [])].filter((e) => {
      if (seen.has(e.id)) return false;
      seen.add(e.id);
      if (group && !e.action.startsWith(group)) return false;
      if (q && !`${e.action} ${e.actor} ${e.target} ${JSON.stringify(e.details)}`.toLowerCase().includes(q.toLowerCase())) return false;
      return true;
    });
  }, [events, history.data, group, q]);
  const fresh = new Set(events.slice(0, 5).map((e) => e.id));

  return (
    <>
      <PageHeader title="Activity Feed" subtitle="The audit log, live. Every handoff, verdict, approval, spend and setting change, as it was recorded." />
      <div className="mb-4 flex flex-wrap items-center gap-2">
        {GROUPS.map(([v, label]) => (
          <button key={v} onClick={() => setGroup(v)}
            className={cx("rounded-full border px-3 py-1 text-xs", group === v ? "border-cyan-400/50 bg-cyan-400/10 text-cyan-200" : "border-white/10 text-slate-300 hover:bg-white/5")}>
            {label}
          </button>
        ))}
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search…" className={cx(inputCls, "ml-auto w-48")} />
      </div>
      <ErrorNote error={history.error} />
      <Card>
        {rows.length === 0 && <Empty>No matching events.</Empty>}
        <div className="space-y-0.5">{rows.map((e) => <EventRow key={e.id} e={e} fresh={fresh.has(e.id)} />)}</div>
        {(history.data?.length ?? 0) >= limit && limit < 1000 && (
          <button onClick={() => setLimit(Math.min(1000, limit + 200))} className="mt-3 w-full rounded-lg border border-white/10 py-2 text-sm text-slate-300 hover:bg-white/5">
            Load older events
          </button>
        )}
      </Card>
    </>
  );
}

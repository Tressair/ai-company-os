"use client";

import Link from "next/link";
import { api, timeAgo } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { ObsidianView } from "@/lib/types";
import { Card, Empty, ErrorNote, PageHeader, Stat, StatusBadge, cx } from "@/components/ui";
import { SyncCard } from "@/components/sync-card";

const brainEvent = (e: { action: string }) =>
  e.action.startsWith("brain.") || e.action.startsWith("knowledge.") || e.action.startsWith("approval.");

export default function ObsidianPage() {
  const v = useLiveData(() => api<ObsidianView>("/connections/obsidian"), brainEvent);
  const d = v.data;
  const waiting = d ? d.pending_sync.new_count + d.pending_sync.edited_since_sync + d.pending_sync.missing : 0;

  return (
    <>
      <PageHeader title="Obsidian Integration"
        subtitle="The Company-Brain vault: what is in it, what changed since the last sync, and what the agents can find." />
      <ErrorNote error={v.error} />
      {d && !d.vault.exists && (
        <div className="mb-4 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-sm text-rose-200">
          The vault folder <b>{d.vault.name}</b> was not found. A sync would stop and keep the last valid index.
        </div>
      )}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Notes in the vault" value={d?.vault.notes ?? "…"} hint={d ? `in ${d.vault.folders.length} folders` : ""} accent="violet" />
        <Stat label="Waiting for a sync" value={d ? waiting : "…"} tone={waiting > 0 ? "warn" : "good"}
          hint={d ? (waiting > 0 ? "press Sync now" : "everything is indexed") : ""} />
        <Stat label="Last sync" value={d?.index.last_sync ? timeAgo(d.index.last_sync.at) : d ? "never" : "…"}
          tone={d?.index.last_sync && !d.index.last_sync.ok ? "bad" : "info"}
          hint={d?.index.last_sync ? (d.index.last_sync.ok ? "complete" : "stopped: index kept") : ""} accent="cyan" />
        <Stat label="Agent proposals" value={d?.proposals_pending ?? "…"} tone={d && d.proposals_pending > 0 ? "warn" : "muted"}
          hint={d && d.proposals_pending > 0 ? <Link href="/approvals" className="text-cyan-300 hover:underline">review in Approvals →</Link> : "notes agents want to add"} />
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-5">
        <div className="space-y-4 xl:col-span-3">
          <Card title="Recently changed notes" action={<Link href="/knowledge" className="text-xs text-cyan-300 hover:underline">Knowledge Base →</Link>}>
            {d && d.recent.length === 0 && <Empty>No notes indexed yet. Write a note in Obsidian, then press Sync now.</Empty>}
            <ul className="divide-y divide-white/5">
              {d?.recent.map((n) => (
                <li key={n.id} className="flex items-center gap-3 py-2">
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm text-slate-100">{n.title}</div>
                    <div className="truncate font-mono text-[11px] text-slate-500">{n.path}</div>
                  </div>
                  <span className="hidden text-[11px] uppercase tracking-wider text-slate-500 sm:inline">{n.kind}</span>
                  <StatusBadge status={n.status} />
                  {n.updated_at && <span className="w-16 text-right text-[11px] text-slate-500">{timeAgo(n.updated_at)}</span>}
                </li>
              ))}
            </ul>
          </Card>

          <Card title="Sync history">
            {d && d.syncs.length === 0 && <Empty>No sync yet.</Empty>}
            <ol className="space-y-1.5">
              {d?.syncs.map((s) => {
                const det = s.details as Record<string, unknown>;
                const n = (k: string) => (Array.isArray(det[k]) ? (det[k] as unknown[]).length : Number(det[k] ?? 0));
                return (
                  <li key={s.id} className="flex items-center gap-2 text-xs">
                    <span className={cx("h-1.5 w-1.5 shrink-0 rounded-full", s.ok ? "bg-emerald-400" : "bg-rose-400")} />
                    <span className="w-20 shrink-0 text-slate-500">{timeAgo(s.at)}</span>
                    <span className="text-slate-300">
                      {s.ok
                        ? `${n("added")} added · ${n("updated")} updated · ${n("renamed")} moved · ${n("removed")} removed · ${n("unchanged")} unchanged`
                        : `stopped (${String(det.error ?? det.reason ?? "incomplete scan")}), index kept`}
                    </span>
                    <span className="ml-auto text-slate-500">{s.actor === "founder" ? "you" : s.actor}</span>
                  </li>
                );
              })}
            </ol>
          </Card>
        </div>

        <div className="space-y-4 xl:col-span-2">
          <SyncCard onDone={v.refresh} />

          {d && waiting > 0 && (
            <Card title="Changed since the last sync">
              <ul className="space-y-1 text-xs text-slate-300">
                {d.pending_sync.new_count > 0 && <li><b className="text-amber-300">{d.pending_sync.new_count}</b> new {d.pending_sync.new_count === 1 ? "note" : "notes"}</li>}
                {d.pending_sync.edited_since_sync > 0 && <li><b className="text-amber-300">{d.pending_sync.edited_since_sync}</b> edited in Obsidian</li>}
                {d.pending_sync.missing > 0 && <li><b className="text-amber-300">{d.pending_sync.missing}</b> deleted or moved (removed from search on the next sync)</li>}
              </ul>
              {d.pending_sync.new.length > 0 && (
                <ul className="mt-2 space-y-0.5 font-mono text-[11px] text-slate-500">
                  {d.pending_sync.new.map((p) => <li key={p} className="truncate">{p}</li>)}
                </ul>
              )}
            </Card>
          )}

          <Card title="Vault folders">
            {d && d.vault.folders.length === 0 && <Empty>The vault has no notes yet.</Empty>}
            <ul className="space-y-1.5">
              {d?.vault.folders.map((f) => (
                <li key={f.name} className="flex items-center gap-2 text-sm">
                  <span className="text-slate-200">{f.name}</span>
                  <span className="h-px flex-1 bg-white/5" />
                  <span className="tabular-nums text-slate-400">{f.notes}</span>
                </li>
              ))}
            </ul>
          </Card>

          <Card title="How it works">
            <ul className="list-disc space-y-1 pl-4 text-xs text-slate-400">
              <li>Open <code className="font-mono">Company-Brain</code> as its own vault in Obsidian. The Tressair vault is never read or changed.</li>
              <li>Notes you write are verified by you; agent proposals stay assumptions until you approve them.</li>
              <li>Search runs on this PC: note text is never sent to an outside service to be indexed.</li>
              <li>A sync is all or nothing: if one note cannot be read, nothing changes.</li>
            </ul>
          </Card>
        </div>
      </div>
    </>
  );
}

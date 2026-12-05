"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { api, ApiError, timeAgo } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { Approval, BrainStatus, Claim, KnowledgeDoc, SearchHit, SyncResult } from "@/lib/types";
import { Button, Card, Empty, ErrorNote, PageHeader, Stat, StatusBadge, cx, inputCls, useAction } from "@/components/ui";

const brainEvent = (e: { action: string }) =>
  e.action.startsWith("brain.") || e.action.startsWith("knowledge.") || e.action.startsWith("approval.");

export default function KnowledgePage() {
  return (
    <>
      <PageHeader title="Knowledge Base"
        subtitle="The company's second brain: what agents can find, where it comes from, and whether it is verified." />
      <IndexStatus />
      <div className="mt-4 grid gap-4 xl:grid-cols-5">
        <div className="space-y-4 xl:col-span-3">
          <Search />
          <Docs />
        </div>
        <div className="space-y-4 xl:col-span-2">
          <Proposals />
          <SyncCard />
        </div>
      </div>
    </>
  );
}

function IndexStatus() {
  const s = useLiveData(() => api<BrainStatus>("/brain/status"), brainEvent);
  const d = s.data;
  return (
    <>
      <ErrorNote error={s.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Docs and notes" value={d?.docs ?? "…"} hint={d ? `${d.chunks} searchable sections` : ""} accent="cyan" />
        <Stat label="Verified" value={d?.by_status.verified ?? (d ? 0 : "…")} tone="good"
          hint={d ? `${d.by_status.assumption ?? 0} assumptions` : ""} />
        <Stat label="Search" value={d ? (d.semantic ? "meaning + exact" : "keywords + exact") : "…"}
          tone={d && !d.semantic ? "warn" : "info"} hint={d?.current_model ?? "local model not loaded"} accent="violet" />
        <Stat label="Last sync" value={d?.last_sync ? timeAgo(d.last_sync.at) : d ? "never" : "…"}
          tone={d?.last_sync && !d.last_sync.ok ? "bad" : "info"}
          hint={d?.last_sync ? (d.last_sync.ok ? "complete" : "stopped: index kept") : ""} />
      </div>
      {d?.reindex_needed && (
        <div className="mt-3 rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-sm text-amber-100">
          The index was built with <b>{d.index_model}</b> but the current model is <b>{d.current_model}</b>.
          Run <code className="font-mono">uv run python -m app.cli reindex</code> on the PC.
        </div>
      )}
    </>
  );
}

function LabelBadge({ label }: { label: string }) {
  return <StatusBadge status={label.toLowerCase()} label={label.toLowerCase()} />;
}

function MatchBadge({ match, matched }: { match: string; matched: string[] }) {
  const tone = match === "exact" ? "border-cyan-400/40 text-cyan-200" : match === "semantic"
    ? "border-violet-400/40 text-violet-200" : "border-white/15 text-slate-300";
  return (
    <span className={cx("rounded-full border px-2 py-0.5 text-[11px]", tone)}>
      {match}{matched.length ? `: ${matched.join(", ")}` : ""}
    </span>
  );
}

function Claims({ claims }: { claims: Claim[] }) {
  if (!claims.length) return null;
  return (
    <ul className="mt-2 space-y-1 border-l border-white/10 pl-3">
      {claims.map((c, i) => (
        <li key={i} className="flex flex-wrap items-start gap-2 text-xs text-slate-300">
          <StatusBadge status={c.label} />
          <span className="min-w-0 flex-1">{c.text}</span>
          {c.source && <span className="text-slate-500">{c.source}{c.date ? `, ${c.date}` : ""}</span>}
          {c.note && <span className="w-full text-amber-300/80">{c.note}</span>}
        </li>
      ))}
    </ul>
  );
}

function Search() {
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const act = useAction();

  function search(e: React.FormEvent) {
    e.preventDefault();
    act.run(async () => setHits(await api<SearchHit[]>(`/brain/search?k=10&q=${encodeURIComponent(q)}`)));
  }

  return (
    <Card title="Search (exactly what the agents would find)">
      <form onSubmit={search} className="flex gap-2">
        <input value={q} onChange={(e) => setQ(e.target.value)} className={inputCls}
          placeholder="Ask a question, or look up #23, protect-main, agent/req-23-implement…" />
        <Button type="submit" busy={act.busy} disabled={q.trim().length < 2}>Search</Button>
      </form>
      <ErrorNote error={act.error} />
      {hits && hits.length === 0 && <div className="mt-3"><Empty>Nothing found.</Empty></div>}
      <ol className="mt-3 space-y-3">
        {(hits ?? []).map((h, i) => (
          <li key={`${h.doc_id}-${h.heading}-${i}`} className="rounded-xl border border-white/10 bg-white/[0.03] p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium text-white">{h.title.replace(/^doc:/, "")}</span>
              <LabelBadge label={h.label} />
              <MatchBadge match={h.match} matched={h.matched} />
              <span className="ml-auto text-[11px] tabular-nums text-slate-500">{h.score.toFixed(2)}</span>
            </div>
            <div className="mt-1 break-all font-mono text-[11px] text-cyan-300/80" title="Citation anchor">[source: {h.anchor}]</div>
            <p className="mt-2 line-clamp-4 whitespace-pre-wrap text-xs leading-relaxed text-slate-300">{h.text}</p>
            <Claims claims={h.claims} />
          </li>
        ))}
      </ol>
    </Card>
  );
}

const KINDS = ["", "decision", "lesson", "project", "note", "doc", "rule"] as const;

function Docs() {
  const docs = useLiveData(() => api<KnowledgeDoc[]>("/knowledge"), brainEvent);
  const [kind, setKind] = useState("");
  const [status, setStatus] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const act = useAction();
  const shown = useMemo(() => (docs.data ?? [])
    .filter((d) => d.kind !== "proposal" && (!kind || d.kind === kind) && (!status || d.status === status))
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at)), [docs.data, kind, status]);

  function setLabel(d: KnowledgeDoc, next: "verified" | "assumption") {
    act.run(async () => {
      await api(`/knowledge/${d.id}/status`, { method: "POST", json: { status: next } });
      docs.refresh();
    });
  }

  return (
    <Card title="Docs and notes" action={<span className="text-xs text-slate-500">{shown.length} shown</span>}>
      <div className="mb-3 flex flex-wrap gap-2">
        {KINDS.map((k) => (
          <button key={k || "all"} onClick={() => setKind(k)}
            className={cx("rounded-full border px-2.5 py-0.5 text-xs", kind === k ? "border-cyan-400/50 bg-cyan-400/10 text-cyan-200" : "border-white/10 text-slate-300 hover:bg-white/5")}>
            {k || "all"}
          </button>
        ))}
        <select value={status} onChange={(e) => setStatus(e.target.value)} className={cx(inputCls, "ml-auto w-auto py-1 text-xs")}>
          <option value="">any label</option>
          <option value="verified">verified</option>
          <option value="assumption">assumption</option>
        </select>
      </div>
      <ErrorNote error={docs.error ?? act.error} />
      {docs.data && shown.length === 0 && <Empty>No docs match.</Empty>}
      <ul className="divide-y divide-white/5">
        {shown.slice(0, 100).map((d) => (
          <li key={d.id} className="py-2">
            <div className="flex flex-wrap items-center gap-2">
              <button onClick={() => setOpen(open === d.id ? null : d.id)} className="min-w-0 flex-1 truncate text-left text-sm text-slate-200 hover:text-white">
                {d.title.replace(/^doc:/, "")}
              </button>
              <span className="text-[11px] text-slate-500">{d.kind}</span>
              <StatusBadge status={d.status} />
              {d.kind !== "doc" && d.kind !== "rule" && (
                d.status === "verified"
                  ? <Button variant="ghost" className="px-2 py-0.5 text-xs" busy={act.busy} onClick={() => setLabel(d, "assumption")}>Mark assumption</Button>
                  : <Button variant="good" className="px-2 py-0.5 text-xs" busy={act.busy} onClick={() => setLabel(d, "verified")}>Confirm</Button>
              )}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-500">
              {d.source_path ?? (d.kind === "doc" ? "project doc" : "founder rule")} · v{d.version} · {timeAgo(d.updated_at)}
              {d.verified_by && <> · verified by {d.verified_by}</>}
            </div>
            {open === d.id && <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap rounded-lg bg-navy-950/70 p-3 text-xs text-slate-300">{d.body}</pre>}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Proposals() {
  const list = useLiveData(() => api<Approval[]>("/approvals?status=pending"), (e) => e.action.startsWith("approval."));
  const proposals = (list.data ?? []).filter((a) => a.action_type === "memory_note");
  return (
    <Card title="Proposed by agents" action={<Link href="/approvals" className="text-xs text-cyan-300 hover:underline">Approvals →</Link>}>
      <p className="mb-3 text-xs text-slate-400">
        Agents can propose notes. They wait in <code className="font-mono">Proposals/</code> as assumptions and agents
        do not use them until you approve.
      </p>
      <ErrorNote error={list.error} />
      {list.data && proposals.length === 0 && <Empty>No proposals waiting.</Empty>}
      <ul className="space-y-2">
        {proposals.map((a) => (
          <li key={a.id} className="rounded-lg border border-white/10 bg-white/[0.03] p-3">
            <div className="text-sm text-white">{String(a.details.title ?? "Proposed note")}</div>
            <div className="text-[11px] text-slate-500">by {a.requested_by} · {timeAgo(a.created_at)}</div>
            <p className="mt-1 line-clamp-3 text-xs text-slate-300">{String(a.details.excerpt ?? "")}</p>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function SyncCard() {
  const [result, setResult] = useState<SyncResult | null>(null);
  const act = useAction();

  function sync() {
    act.run(async () => {
      try {
        setResult(await api<SyncResult>("/brain/sync", { method: "POST" }));
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          const r = e.body as SyncResult;
          setResult(r);
          act.setError(`Sync stopped (${r?.error ?? "incomplete scan"}). Nothing changed: the last valid index is kept.`);
          return;
        }
        throw e;
      }
    });
  }

  return (
    <Card title="Vault sync">
      <p className="text-xs text-slate-400">
        Read <code className="font-mono">Company-Brain/</code> again after editing notes in Obsidian. All or nothing: if a
        note cannot be read, nothing changes.
      </p>
      <Button className="mt-3" variant="ghost" busy={act.busy} onClick={sync}>Sync now</Button>
      <div className="mt-3"><ErrorNote error={act.error} /></div>
      {result && (
        <ul className="mt-3 space-y-1 text-xs text-slate-300">
          {!result.error && <li>{result.added.length} added · {result.updated.length} updated · {result.renamed.length} moved · {result.removed.length} removed · {result.unchanged} unchanged</li>}
          {result.errors?.map((x) => <li key={x.path} className="text-rose-300">Could not read {x.path} ({x.error})</li>)}
          {result.refused.length > 0 && <li className="text-amber-300">Refused (looks like a credential): {result.refused.join(", ")}</li>}
        </ul>
      )}
    </Card>
  );
}

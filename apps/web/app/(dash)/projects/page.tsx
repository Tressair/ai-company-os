"use client";

import Link from "next/link";
import { useState } from "react";
import { api, toDate } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { Project, Task } from "@/lib/types";
import { Button, Card, ErrorNote, PageHeader, StatusBadge, inputCls, useAction } from "@/components/ui";

export default function ProjectsPage() {
  const projects = useLiveData(() => api<Project[]>("/projects"), (e) => e.action.startsWith("project."));
  const roots = useLiveData(() => api<Task[]>("/tasks?roots_only=true&limit=500"), (e) => e.action.startsWith("request.") || e.action.startsWith("task."));
  const [adding, setAdding] = useState(false);

  return (
    <>
      <PageHeader title="Projects" subtitle="Each business or product the company works on. Connected projects are read and write; store changes go through the gates."
        action={<Button onClick={() => setAdding(!adding)}>{adding ? "Close" : "New project"}</Button>} />
      <ErrorNote error={projects.error} />
      {adding && <NewProject onDone={() => { setAdding(false); projects.refresh(); }} />}
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {(projects.data ?? []).map((p) => {
          const mine = (roots.data ?? []).filter((r) => r.project_id === p.id);
          const counts = mine.reduce<Record<string, number>>((m, r) => ({ ...m, [r.status]: (m[r.status] ?? 0) + 1 }), {});
          return <ProjectCard key={p.key} p={p} total={mine.length} counts={counts} onSaved={projects.refresh} />;
        })}
      </div>
      <TressairStore />
      <TressairResearch />
      <StoreChanges />
      {projects.data?.some((p) => p.key === "tressair" && p.kind === "connected") && <TressairStatus />}
    </>
  );
}

type Money = { orders: number; total: string; partial?: boolean };
type StoreStatus = {
  status: "not_connected" | "connected" | "error";
  access: "read_write";
  writes_enabled: boolean;
  snapshot?: {
    error?: string;
    error_at?: string;
    fetched_at?: string;
    shop?: { name: string | null; currency: string | null };
    products?: {
      total: number | null; active: number | null; draft: number | null;
      recent: { title: string; status: string; stock: number | null; price_min: string; price_max: string }[];
    };
    low_stock?: { threshold: number; partial?: boolean; items: { product: string; variant: string | null; sku: string | null; quantity: number | null }[] };
    sales?: { last_24h: Money; last_7d: Money; last_30d: Money };
  } | null;
};

// Milestone 7.1: the TRESSAIR Shopify store (read and write; changes go through the gates). Shows the last summary the API kept; "Refresh" asks Shopify now.
function TressairStore() {
  const { data, error, refresh } = useLiveData(() => api<StoreStatus>("/connections/shopify"), (e) => e.action.startsWith("shopify."));
  const act = useAction();
  const s = data?.snapshot;
  const cur = s?.shop?.currency ?? "";
  return (
    <Card title="TRESSAIR · Shopify store" className="mt-4"
      action={data?.status !== "not_connected" && (
        <Button variant="ghost" busy={act.busy} onClick={() => act.run(async () => {
          await api("/connections/shopify/refresh", { method: "POST" }); await refresh();
        })}>Refresh</Button>
      )}>
      <ErrorNote error={error ?? act.error} />
      {!error && !data && <p className="text-sm text-slate-400">Loading…</p>}
      {data?.status === "not_connected" && (
        <p className="text-sm text-slate-400">Not connected yet. One Shopify app with read and write scopes is set up on
          the PC (docs/SHOPIFY_N8N_KEYS.md). Store changes always go through the founder's gates.</p>
      )}
      {s?.error && (
        <div role="alert" className="mb-3 rounded-xl border border-amber-400/40 bg-amber-400/10 p-3 text-sm text-amber-100">
          Last refresh failed: {s.error}{s.fetched_at ? " Showing the last good summary." : ""}
        </div>
      )}
      {s?.fetched_at && s.products && s.sales && (
        <>
          <div className="mb-3 text-sm text-slate-400">{s.shop?.name} · updated {toDate(s.fetched_at).toLocaleString()}</div>
          <div className="grid gap-2 sm:grid-cols-3">
            {([["Last 24 h", s.sales.last_24h], ["Last 7 days", s.sales.last_7d], ["Last 30 days", s.sales.last_30d]] as const).map(([label, m]) => (
              <div key={label} className="rounded-xl bg-white/5 p-3">
                <div className="text-xs text-slate-400">{label}</div>
                <div className="text-lg text-white">{m.total} {cur}</div>
                <div className="text-xs text-slate-400">{m.orders} order{m.orders === 1 ? "" : "s"}{m.partial ? " (more orders than shown: incomplete)" : ""}</div>
              </div>
            ))}
          </div>
          <div className="mt-3 text-sm text-slate-300">
            Products: {s.products.active ?? 0} on sale · {s.products.draft ?? 0} draft · {s.products.total ?? 0} in total
          </div>
          {s.low_stock && s.low_stock.items.length > 0 && (
            <div className="mt-3">
              <div className="text-sm text-amber-200">Low stock (at or below {s.low_stock.threshold}){s.low_stock.partial ? ", first 1,000 only" : ""}</div>
              <ul className="mt-1 text-sm text-slate-300">
                {s.low_stock.items.map((i, n) => (
                  <li key={n}>{i.product}{i.variant && i.variant !== "Default Title" ? ` · ${i.variant}` : ""}: {i.quantity ?? 0}</li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </Card>
  );
}

type StoreChange = {
  id: number; created_at: string; source: string; kind: string; summary: string; gate: string; status: string;
  reason: string; error: string; before: Record<string, unknown> | null; target: string;
  change: Record<string, unknown>;
};

// What exactly a change would send and what it replaces, so the founder sees it before pressing Approve.
function ChangeDetail({ c }: { c: StoreChange }) {
  const show = (v: unknown) => (v === null || v === undefined ? "(empty)" : typeof v === "string" ? v : JSON.stringify(v));
  const keys = Object.keys(c.change ?? {}).filter((k) => !k.endsWith("_id"));
  return (
    <div className="mt-1 space-y-0.5 break-words rounded-lg bg-white/5 p-2 text-xs text-slate-300">
      {c.target && <div><span className="text-slate-500">Target:</span> {c.target}</div>}
      {keys.map((k) => (
        <div key={k}>
          <span className="text-slate-500">{k}:</span>{" "}
          {c.before && k in c.before && <><span className="line-through decoration-rose-400/70">{show(c.before[k]).slice(0, 300)}</span>{" → "}</>}
          <span className="text-slate-100">{show(c.change[k]).slice(0, 600)}</span>
        </div>
      ))}
    </div>
  );
}
type StoreChanges = {
  rules: { writes_enabled: boolean; auto_price_pct: number; daily_limits: Record<string, number> };
  changes: StoreChange[];
};

// Milestone 7.6: ready-made TRESSAIR research requests. Each is planned, then waits for Start in Tasks.
function TressairResearch() {
  const { data } = useLiveData(() => api<{ key: string; title: string; text: string }[]>("/tressair/research"), () => false);
  const act = useAction();
  const [filed, setFiled] = useState<string | null>(null);
  if (!data?.length) return null;
  return (
    <Card title="TRESSAIR · ask the team" className="mt-4">
      <p className="mb-2 text-sm text-slate-400">Each one is planned first and waits for your Start in Tasks. Proposals only: nothing in the store changes.</p>
      <div className="flex flex-wrap gap-2">
        {data.map((t) => (
          <Button key={t.key} variant="ghost" busy={act.busy} title={t.text} onClick={() => act.run(async () => {
            const r = await api<{ id: number }>(`/tressair/research/${t.key}`, { method: "POST", json: {} });
            setFiled(`${t.title}: request #${r.id} is planned and waits for your Start in Tasks.`);
          })}>{t.title}</Button>
        ))}
      </div>
      {filed && <p className="mt-2 text-sm text-emerald-300">{filed}</p>}
      <ErrorNote error={act.error} />
    </Card>
  );
}

const WAITING = ["pending", "held", "sending", "undoing"];

// Milestone 7.5: every proposed store change, what the gates decided, and the founder's buttons.
function StoreChanges() {
  const { data, error, refresh } = useLiveData(() => api<StoreChanges>("/store/changes"), (e) => e.action.startsWith("store."));
  const act = useAction();
  const call = (path: string, json?: object) => act.run(async () => { await api(path, { method: "POST", json }); await refresh(); });
  if (!data || data.changes.length === 0) return error ? <ErrorNote error={error} /> : null;
  return (
    <Card title="TRESSAIR · store changes" className="mt-4">
      <ErrorNote error={act.error} />
      <p className="mb-2 text-sm text-slate-400">
        {data.rules.writes_enabled ? "Store writes are ON." : "Store writes are OFF: nothing is sent to the store."}{" "}
        Text, tags, images, prices up to {data.rules.auto_price_pct}% and stock apply by themselves within daily limits;
        everything else waits for you; payments are always refused.
      </p>
      <ul className="divide-y divide-white/10">
        {/* every waiting change (never cut off), then the 30 newest finished ones */}
        {[...data.changes.filter((c) => WAITING.includes(c.status)),
          ...data.changes.filter((c) => !WAITING.includes(c.status)).slice(0, 30)].map((c) => (
          <li key={c.id} className="flex flex-wrap items-start justify-between gap-2 py-2">
            <div className="min-w-0">
              <div className="break-words text-sm text-slate-200">{c.summary}</div>
              <div className="break-words text-xs text-slate-400">
                {c.kind} · from {c.source} · {toDate(c.created_at).toLocaleString()} · {c.error || c.reason}
              </div>
              {WAITING.includes(c.status) && <ChangeDetail c={c} />}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <StatusBadge status={c.status === "applied" ? "done" : c.status === "pending" ? "pending" : c.status === "refused" || c.status === "failed" || c.status === "rejected" ? "failed" : "inactive"} label={c.status} />
              {(c.status === "pending" || c.status === "held") && (
                <>
                  <Button busy={act.busy} onClick={() => call(`/store/changes/${c.id}/decision`, { decision: "approve" })}>Approve</Button>
                  <Button variant="ghost" busy={act.busy} onClick={() => call(`/store/changes/${c.id}/decision`, { decision: "reject" })}>Reject</Button>
                </>
              )}
              {c.status === "applied" && c.before && ["text", "tags", "price", "stock"].includes(c.kind) && (
                <Button variant="ghost" busy={act.busy} onClick={() => call(`/store/changes/${c.id}/undo`)}>Undo</Button>
              )}
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

type TressairSnapshot =
  | { status: "unconfigured" }
  | { status: "unavailable"; source?: undefined }
  | {
      status: "available";
      source?: "n8n";
      generated_at: string;
      age_hours: number;
      stale: boolean;
      sample: boolean;
      paused: boolean | null;
      error?: string | null;
      failures_24h?: { workflow: string | null; at: string | null; status: string }[];
      jobs: {
        id: string;
        job: string;
        chief: string | null;
        workflow_id: string | null;
        enabled: boolean;
        last_run: string | null;
        late: boolean;
        failed?: boolean;
        webhook?: { path: string; method: string } | null;
      }[];
    }
  | { status: "unavailable"; source: "n8n"; error: string };

function TressairStatus() {
  const { data, error, refresh } = useLiveData(() => api<TressairSnapshot>("/connections/tressair"), (e) => e.action.startsWith("n8n."));
  const act = useAction();
  const live = data && "source" in data && data.source === "n8n";
  const allowed = useLiveData(() => api<Record<string, { name: string; webhook_path: string }>>("/n8n/allowlist"),
    (e) => e.action.startsWith("n8n.allowlist"));
  const allowedPaths = new Set(Object.values(allowed.data ?? {}).map((a) => a.webhook_path));
  // name slug + workflow id, so two workflows with similar names never share (and overwrite) one key
  const keyFor = (name: string, id: string) => {
    const slug = name.toLowerCase().replace(/^tressair\s*-\s*/, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 24).replace(/-$/, "") || "workflow";
    return `${slug}-${id.toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, 16)}`;
  };
  return (
    <Card title="TRESSAIR · n8n jobs" className="mt-4"
      action={<Button variant="ghost" busy={act.busy} onClick={() => act.run(async () => {
        await api("/connections/tressair/refresh", { method: "POST" }); await refresh();
      })}>{live ? "Refresh from n8n" : "Refresh snapshot"}</Button>}>
      <ErrorNote error={error ?? act.error} />
      {data?.status === "unavailable" && data.source === "n8n" && (
        <div role="alert" className="mb-3 rounded-xl border border-amber-400/40 bg-amber-400/10 p-3 text-sm text-amber-100">
          No n8n summary yet: {data.error}
        </div>
      )}
      {!error && !data && <p className="text-sm text-slate-400">Loading snapshot…</p>}
      {(data?.status === "unconfigured" || (data?.status === "unavailable" && !data.source)) && (
        <div role="alert" className="mb-3 rounded-xl border border-amber-400/40 bg-amber-400/10 p-3 text-sm text-amber-100">
          Snapshot freshness cannot be verified.{" "}
          {data.status === "unconfigured" ? "No status snapshot configured." : "The status snapshot could not be read or has a missing or invalid export timestamp."}
        </div>
      )}
      {data?.status === "available" && (
        <>
          {data.stale && (
            <div role="alert" className="mb-3 rounded-xl border border-amber-400/40 bg-amber-400/10 p-3 text-sm text-amber-100">
              This snapshot is {data.age_hours >= 48 ? `${Math.floor(data.age_hours / 24)} days` : `${Math.round(data.age_hours)} hours`} old.
              Jobs, pause state and late flags may no longer match n8n. {live ? "Refresh from n8n to update it." : "Export a fresh snapshot to update it."}
            </div>
          )}
          {data.error && (
            <div role="alert" className="mb-3 rounded-xl border border-amber-400/40 bg-amber-400/10 p-3 text-sm text-amber-100">
              Last refresh failed: {data.error} Showing the last good summary.
            </div>
          )}
          {(data.failures_24h?.length ?? 0) > 0 && (
            <div role="alert" className="mb-3 rounded-xl border border-rose-400/40 bg-rose-400/10 p-3 text-sm text-rose-100">
              {data.failures_24h!.length} failed run{data.failures_24h!.length === 1 ? "" : "s"} in the last 24 hours:{" "}
              {[...new Set(data.failures_24h!.map((f) => f.workflow ?? "?"))].join(", ")}. Open n8n, Executions, to see why.
            </div>
          )}
          <div className="mb-3 flex flex-wrap items-center gap-2 text-sm text-slate-400">
            <span>{live ? "Live from n8n," : data.sample ? "Sample snapshot" : "Snapshot"} {live ? "updated" : "from"} {toDate(data.generated_at).toLocaleString()}</span>
            {data.paused !== null && <StatusBadge status={data.paused ? "blocked" : "active"} label={data.paused ? "Paused" : "Unpaused"} />}
          </div>
          {data.jobs.length === 0 && <p className="text-sm text-slate-400">No jobs in this snapshot.</p>}
          <ul className="divide-y divide-white/10">
            {data.jobs.map((job) => (
              <li key={job.id} className="flex flex-wrap items-start justify-between gap-2 py-2">
                <div className="min-w-0">
                  <div className="break-words text-sm text-slate-200">{job.job}</div>
                  <div className="break-words text-xs text-slate-400">
                    {[job.chief, job.workflow_id, job.last_run && `Last run ${toDate(job.last_run).toLocaleString()}`]
                      .filter(Boolean).join(" · ")}
                  </div>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  <StatusBadge status={job.enabled ? "active" : "inactive"} label={job.enabled ? (live ? "On" : "Enabled") : (live ? "Off" : "Disabled")} />
                  {job.enabled && job.late && <StatusBadge status="blocked" label="Late" />}
                  {job.failed && <StatusBadge status="failed" label="Last run failed" />}
                  {live && job.webhook?.method === "POST" && job.webhook.path && (
                    allowedPaths.has(job.webhook.path.replace(/^\/+|\/+$/g, "")) ? (
                      <Button variant="ghost" busy={act.busy} onClick={() => act.run(async () => {
                        const key = Object.entries(allowed.data ?? {}).find(([, a]) => a.webhook_path === job.webhook!.path.replace(/^\/+|\/+$/g, ""))?.[0];
                        if (key) await api(`/n8n/allowlist/${key}`, { method: "DELETE" });
                        await allowed.refresh();
                      })}>Stop allowing runs</Button>
                    ) : (
                      <Button variant="ghost" busy={act.busy} onClick={() => act.run(async () => {
                        await api(`/n8n/allowlist/${keyFor(job.job, job.workflow_id ?? job.id)}`, { method: "PUT", json: { name: job.job, webhook_path: job.webhook!.path, workflow_id: job.workflow_id ?? job.id } });
                        await allowed.refresh();
                      })}>Allow runs (each one asks you first)</Button>
                    )
                  )}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}

function ProjectCard({ p, total, counts, onSaved }: { p: Project; total: number; counts: Record<string, number>; onSaved: () => void }) {
  const [edit, setEdit] = useState(false);
  const [repo, setRepo] = useState(p.repo ?? "");
  const [branch, setBranch] = useState(p.default_branch);
  const act = useAction();
  return (
    <Card>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="truncate font-medium text-white">{p.name}</h3>
          <div className="font-mono text-xs text-slate-500">{p.key}</div>
        </div>
        <StatusBadge status={p.kind === "connected" ? "assumption" : "active"} label={p.kind === "connected" ? "connected · read and write" : p.status} />
      </div>
      {p.description && <p className="mt-2 line-clamp-3 text-sm text-slate-400">{p.description}</p>}
      <div className="mt-3 flex flex-wrap gap-1.5 text-xs">
        <span className="rounded-full bg-white/5 px-2 py-0.5 text-slate-300">{total} requests</span>
        {Object.entries(counts).map(([s, n]) => <StatusBadge key={s} status={s} label={`${n} ${s.replace(/_/g, " ")}`} />)}
      </div>
      <div className="mt-3 text-xs text-slate-400">
        Repository: {p.repo ? <a className="text-cyan-300 hover:underline" href={`https://github.com/${p.repo}`} target="_blank" rel="noreferrer">{p.repo}</a> : "none"} · branch {p.default_branch}
      </div>
      {edit ? (
        <div className="mt-3 space-y-2">
          <input value={repo} onChange={(e) => setRepo(e.target.value)} className={inputCls} placeholder="owner/repo (empty removes it)" />
          <input value={branch} onChange={(e) => setBranch(e.target.value)} className={inputCls} placeholder="default branch" />
          <div className="flex gap-2">
            <Button busy={act.busy} onClick={() => act.run(async () => {
              await api(`/projects/${p.key}`, { method: "PATCH", json: { repo, default_branch: branch } }); setEdit(false); onSaved();
            })}>Save</Button>
            <Button variant="ghost" onClick={() => setEdit(false)}>Cancel</Button>
          </div>
          <ErrorNote error={act.error} />
        </div>
      ) : (
        <div className="mt-3 flex gap-2">
          <Link href={`/tasks`} className="inline-flex items-center rounded-lg border border-white/10 bg-white/5 px-3.5 py-2 text-sm text-slate-200 hover:bg-white/10">Requests</Link>
          {p.kind !== "connected" && <Button variant="ghost" onClick={() => setEdit(true)}>Edit repository</Button>}
        </div>
      )}
    </Card>
  );
}

function NewProject({ onDone }: { onDone: () => void }) {
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const act = useAction();
  return (
    <Card title="New project" className="mb-4">
      <div className="grid gap-2 sm:grid-cols-2">
        <input value={name} onChange={(e) => setName(e.target.value)} className={inputCls} placeholder="Name" />
        <input value={key} onChange={(e) => setKey(e.target.value.toLowerCase())} className={inputCls} placeholder="key (lowercase, e.g. web-shop)" />
        <textarea value={description} onChange={(e) => setDescription(e.target.value)} className={`${inputCls} sm:col-span-2`} rows={2} placeholder="What is it?" />
      </div>
      <div className="mt-3 flex gap-2">
        <Button busy={act.busy} disabled={!key || !name} onClick={() => act.run(async () => {
          await api("/projects", { method: "POST", json: { key, name, description } }); onDone();
        })}>Create</Button>
      </div>
      <div className="mt-2"><ErrorNote error={act.error} /></div>
    </Card>
  );
}

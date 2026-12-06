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
      <PageHeader title="Projects" subtitle="Each business or product the company works on. Connected projects are read-only."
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
      {projects.data?.some((p) => p.key === "tressair" && p.kind === "connected") && <TressairStatus />}
    </>
  );
}

type TressairSnapshot =
  | { status: "unconfigured" | "unavailable" }
  | {
      status: "available";
      generated_at: string;
      age_hours: number;
      stale: boolean;
      sample: boolean;
      paused: boolean;
      jobs: {
        id: string;
        job: string;
        chief: string | null;
        workflow_id: string | null;
        enabled: boolean;
        last_run: string | null;
        late: boolean;
      }[];
    };

function TressairStatus() {
  const { data, error, refresh } = useLiveData(() => api<TressairSnapshot>("/connections/tressair"), () => false);
  return (
    <Card title="Tressair · n8n jobs" className="mt-4"
      action={<Button variant="ghost" onClick={() => void refresh()}>Refresh snapshot</Button>}>
      <ErrorNote error={error} />
      {!error && !data && <p className="text-sm text-slate-400">Loading snapshot…</p>}
      {(data?.status === "unconfigured" || data?.status === "unavailable") && (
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
              Jobs, pause state and late flags may no longer match n8n. Export a fresh snapshot to update it.
            </div>
          )}
          <div className="mb-3 flex flex-wrap items-center gap-2 text-sm text-slate-400">
            <span>{data.sample ? "Sample snapshot" : "Snapshot"} from {toDate(data.generated_at).toLocaleString()}</span>
            <StatusBadge status={data.paused ? "blocked" : "active"} label={data.paused ? "Paused" : "Unpaused"} />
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
                  <StatusBadge status={job.enabled ? "active" : "inactive"} label={job.enabled ? "Enabled" : "Disabled"} />
                  {job.enabled && job.late && <StatusBadge status="blocked" label="Late" />}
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
        <StatusBadge status={p.kind === "connected" ? "assumption" : "active"} label={p.kind === "connected" ? "connected · read-only" : p.status} />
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

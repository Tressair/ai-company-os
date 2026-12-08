"use client";

import { useEffect, useState } from "react";
import { api, timeAgo, toDate } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { OpsAgent, OpsBackups, OpsHistory, OpsIntegrations, OpsJob, OpsStatus, EventRule } from "@/lib/types";
import { Button, Card, Empty, ErrorNote, PageHeader, Stat, StatusBadge, cx, inputCls, useAction } from "@/components/ui";

// Everything on this page comes from GET /ops (the jobs table, the schedules table, worker heartbeats
// and the health evaluation). Refreshed on every job, schedule, worker, health or pause event, and
// every 15 s so heartbeat ages stay current.
// Requests, approvals and task steps enqueue or move jobs without a job.* event of their own.
const OPS_EVENT = (a: string) =>
  a.startsWith("job.") || a.startsWith("schedule.") || a.startsWith("system.") || a.startsWith("health.") ||
  a.startsWith("request.") || a.startsWith("approval.") || a.startsWith("plan.") || a.startsWith("task.") ||
  a.startsWith("agent.") || a.startsWith("event.") || a === "run.crashed" || a === "report.daily" || a === "brain.synced" || a.startsWith("backup.") || a.startsWith("watchdog.");

export default function OperationsPage() {
  const ops = useLiveData(() => api<OpsStatus>("/ops"), (e) => OPS_EVENT(e.action));
  const s = ops.data;
  const { refresh } = ops;
  useEffect(() => {
    const id = setInterval(refresh, 15000);
    return () => clearInterval(id);
  }, [refresh]);
  return (
    <>
      <PageHeader title="Operations" subtitle="The 24/7 side: job queue, workers, schedules, health and the emergency stop." />
      <ErrorNote error={ops.error} />
      {s && !s.queue_installed && (
        <Card title="Job queue not installed">
          <p className="text-sm text-slate-300">{s.note}</p>
          <p className="mt-2 text-xs text-slate-400">Requests still run inside the API (run mode <b>{s.run_mode}</b>). The emergency stop below still pauses everything.</p>
        </Card>
      )}
      {s && (
        <div className="grid gap-4 lg:grid-cols-3">
          <Overview s={s} />
          <EmergencyStop s={s} onDone={ops.refresh} />
          <Agents agents={s.agents ?? []} onDone={ops.refresh} />
          {s.queue_installed && <Workers s={s} />}
          {s.backups && <Backups b={s.backups} />}
          {s.integrations && <Integrations i={s.integrations} />}
          {s.history && <History h={s.history} />}
          {s.queue_installed && <Schedules s={s} onDone={ops.refresh} />}
          {s.queue_installed && <EventRules rules={s.event_rules ?? []} onDone={ops.refresh} />}
          {s.queue_installed && <Jobs jobs={s.jobs ?? []} onDone={ops.refresh} />}
        </div>
      )}
    </>
  );
}

function Overview({ s }: { s: OpsStatus }) {
  const q = s.queue ?? {};
  const alerts = s.health?.alerts ?? [];
  return (
    <Card title="Overview" className="lg:col-span-2">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Run mode" value={s.run_mode} hint={s.run_mode === "queue" ? "durable jobs, separate worker" : "inside the API process"} />
        <Stat label="Queued" value={q.queued ?? 0} hint={q.oldest_queued_s ? `oldest ${q.oldest_queued_s}s` : undefined} tone={(q.queued ?? 0) > 0 ? "warn" : "muted"} />
        <Stat label="Running" value={q.leased ?? 0} tone={(q.oldest_leased_s ?? 0) > 2700 ? "bad" : "info"}
              hint={q.leased && q.oldest_leased_s ? `longest held ${Math.round(q.oldest_leased_s / 60)} min` : undefined} />
        <Stat label="Failed" value={q.failed ?? 0} tone={(q.failed ?? 0) > 0 ? "bad" : "muted"} hint={`${q.succeeded ?? 0} succeeded`} />
      </div>
      {s.queue_installed && (
        <div className={cx("mt-3 rounded-xl border p-3 text-sm", s.health?.ok ? "border-emerald-400/30 bg-emerald-400/5 text-emerald-200" : "border-rose-400/40 bg-rose-400/10 text-rose-200")}>
          {s.health?.ok ? "Healthy: workers alive, queue draining." : `${alerts.length} alert(s)`}
          {alerts.map((a, i) => (
            <div key={i} className="mt-1 font-mono text-xs text-rose-100/90">{String(a.code)} {JSON.stringify({ ...a, code: undefined })}</div>
          ))}
          {s.health?.paused && <div className="mt-1 text-xs text-amber-200">Paused: queue alerts are not raised while the pause is on.</div>}
        </div>
      )}
      <div className="mt-2 text-xs text-slate-500">checked {toDate(s.checked_at).toLocaleTimeString()}</div>
    </Card>
  );
}

function EmergencyStop({ s, onDone }: { s: OpsStatus; onDone: () => void }) {
  const [reason, setReason] = useState("");
  const [confirm, setConfirm] = useState(false);
  const act = useAction();
  const paused = s.pause.paused;
  return (
    <Card title="Emergency stop">
      <p className="text-xs text-slate-400">
        Switches the pause on and cancels every queued job. A running job finishes the step it is on, sends no new
        model call and then stops. Nothing is deleted.
      </p>
      {paused ? (
        <div className="mt-3 rounded-xl border border-amber-400/40 bg-amber-400/10 p-3 text-sm text-amber-100">
          Paused{s.pause.reason ? `: ${s.pause.reason}` : ""}. Resume from System Settings.
        </div>
      ) : (
        <div className="mt-3 space-y-2">
          <input value={reason} onChange={(e) => setReason(e.target.value)} className={inputCls} placeholder="Reason (optional)" />
          {!confirm ? (
            <Button variant="danger" onClick={() => setConfirm(true)}>Emergency stop…</Button>
          ) : (
            <div className="flex gap-2">
              <Button variant="danger" busy={act.busy} onClick={() => act.run(async () => {
                await api("/ops/emergency-stop", { method: "POST", json: { reason } });
                setConfirm(false); setReason(""); onDone();
              })}>Stop everything now</Button>
              <Button variant="ghost" onClick={() => setConfirm(false)}>Cancel</Button>
            </div>
          )}
        </div>
      )}
      <div className="mt-2"><ErrorNote error={act.error} /></div>
    </Card>
  );
}

// Action types an agent can be given (app/policy.py ACTION_RISK). "payment" is never grantable.
const ACTIONS = ["read", "create_task", "write_file", "run_tests", "send_message", "trigger_workflow", "push_remote",
  "paid_api_call", "deploy", "publish", "delete_data", "change_permissions"];
const NEEDS_APPROVAL = new Set(["send_message", "trigger_workflow", "push_remote", "paid_api_call", "deploy", "publish",
  "delete_data", "change_permissions"]);

function Agents({ agents, onDone }: { agents: OpsAgent[]; onDone: () => void }) {
  const act = useAction();
  const [editing, setEditing] = useState<string | null>(null);
  return (
    <Card title="Agents" className="lg:col-span-3">
      <p className="mb-2 text-xs text-slate-400">
        Pause one agent: it starts no new step (a step it is running finishes) and its steps wait, while the other
        agents keep working. Resume continues the waiting requests. Allowed actions are checked before every step;
        actions marked * also need your approval each time they are planned as a step's action.
      </p>
      <div className="overflow-x-auto">
        <table className="w-full text-sm [&_td]:pr-4 [&_th]:pr-4 [&_th]:font-normal [&_td:last-child]:pr-0">
          <thead className="text-left text-xs text-slate-500"><tr><th className="py-1">Agent</th><th>State</th><th>Allowed actions</th><th /></tr></thead>
          <tbody>
            {agents.map((a) => (
              <tr key={a.key} className="border-t border-white/5 align-top">
                <td className="py-2"><div className="text-white">{a.name}</div><div className="text-xs text-slate-500">{a.key} · {a.model_provider}{a.model_id ? ` ${a.model_id}` : ""}</div>
                  {a.routes && Object.keys(a.routes).length > 0 && (
                    <div className="text-[11px] text-cyan-200/80" title="Phase 5.7 routes: cheap for reviews, short steps or a tight daily budget; private for private material">
                      {Object.entries(a.routes).map(([n, r]) => `${n}: ${r.provider} ${r.model_id}`).join(" · ")}
                    </div>
                  )}</td>
                <td className="py-2">
                  {a.paused ? (
                    <span className="text-xs text-amber-200">Paused{a.pause?.reason ? `: ${a.pause.reason}` : ""}{a.pause?.since ? ` · ${timeAgo(a.pause.since)}` : ""}</span>
                  ) : <StatusBadge status={a.status} />}
                </td>
                <td className="py-2">
                  {editing === a.key ? (
                    <PermissionEditor a={a} onClose={() => { setEditing(null); onDone(); }} />
                  ) : (
                    <div className="flex flex-wrap gap-1">
                      {a.actions.length === 0 && <span className="text-xs text-slate-500">none</span>}
                      {a.actions.map((x) => (
                        <span key={x} className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-[11px] text-slate-300">{x}{NEEDS_APPROVAL.has(x) ? "*" : ""}</span>
                      ))}
                      <button className="ml-1 text-xs text-cyan-300 hover:underline" onClick={() => setEditing(a.key)}>edit</button>
                    </div>
                  )}
                </td>
                <td className="py-2 text-right">
                  <Button variant={a.paused ? "good" : "ghost"} busy={act.busy} onClick={() => act.run(async () => {
                    await api(`/agents/${encodeURIComponent(a.key)}/pause`, { method: "POST", json: { paused: !a.paused, reason: a.paused ? "" : "paused in Operations" } });
                    onDone();
                  })}>{a.paused ? "Resume" : "Pause"}</Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-2"><ErrorNote error={act.error} /></div>
    </Card>
  );
}

function PermissionEditor({ a, onClose }: { a: OpsAgent; onClose: () => void }) {
  const [picked, setPicked] = useState<Set<string>>(new Set(a.actions));
  const act = useAction();
  const toggle = (x: string) => setPicked((p) => { const n = new Set(p); if (n.has(x)) n.delete(x); else n.add(x); return n; });
  return (
    <div>
      <div className="flex flex-wrap gap-1">
        {ACTIONS.map((x) => (
          <button key={x} onClick={() => toggle(x)}
            className={cx("rounded px-1.5 py-0.5 font-mono text-[11px]", picked.has(x) ? "bg-cyan-400/20 text-cyan-100" : "bg-white/5 text-slate-500")}>
            {x}{NEEDS_APPROVAL.has(x) ? "*" : ""}
          </button>
        ))}
      </div>
      <div className="mt-2 flex gap-2">
        <Button variant="good" busy={act.busy} onClick={() => act.run(async () => {
          await api(`/agents/${encodeURIComponent(a.key)}/permissions`, { method: "PUT", json: { actions: ACTIONS.filter((x) => picked.has(x)) } });
          onClose();
        })}>Save</Button>
        <Button variant="ghost" onClick={onClose}>Cancel</Button>
      </div>
      <ErrorNote error={act.error} />
    </div>
  );
}

function Workers({ s }: { s: OpsStatus }) {
  const workers = s.workers ?? [];
  const gones = new Set(s.health?.gone ?? []);
  return (
    <Card title="Workers">
      {workers.length === 0 ? <Empty>No worker has reported yet. Start one with <code>python -m app.worker_runtime</code>.</Empty> : (
        <ul className="space-y-2">
          {workers.map((w) => {
            // "gone": silent for a long time while another worker is alive, so it was replaced
            // (for example killed and restarted under a new process id). Shown, but not an alert.
            const gone = gones.has(w.id);
            const stale = !gone && (w.seconds_ago ?? 0) > 180;
            return (
              <li key={w.id} className={cx("flex items-center justify-between rounded-lg bg-white/[0.03] p-3 text-sm", gone && "opacity-60")}>
                <span className="flex items-center gap-2">
                  <span className={cx("h-2 w-2 rounded-full", gone ? "bg-slate-500" : stale ? "bg-rose-400" : "bg-emerald-400 animate-pulse-dot")} />
                  {w.id}
                  {gone && <span className="rounded bg-white/5 px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-slate-400">gone: replaced</span>}
                </span>
                <span className={cx("text-xs", stale ? "text-rose-300" : "text-slate-400")}>{w.last_seen ? timeAgo(w.last_seen) : "never"}</span>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

const BACKUP_STATE: Record<string, string> = {
  ok: "Last night's backup is there.",
  stale: "The newest backup is more than a day old. The watchdog runs one now and tells you if that fails.",
  missing: "No backup found. The watchdog runs one now and tells you if that fails.",
  too_small: "The newest backup is too small to be real. The watchdog runs a new one.",
};

function Backups({ b }: { b: OpsBackups }) {
  if (b.error) return <Card title="Backups"><ErrorNote error={b.error} /></Card>;
  const k = b.backups;
  const r = b.restore_test;
  const good = k?.state === "ok";
  const mb = k?.size_bytes ? `${(k.size_bytes / 1024 / 1024).toFixed(1)} MB` : "";
  return (
    <Card title="Backups">
      <div className={cx("rounded-xl border p-3 text-sm", good ? "border-emerald-400/30 bg-emerald-400/5 text-emerald-200" : "border-rose-400/40 bg-rose-400/10 text-rose-200")}>
        {BACKUP_STATE[k?.state ?? "missing"]}
      </div>
      {k?.newest && (
        <div className="mt-2 text-xs text-slate-400">
          newest {k.newest} · {k.at ? timeAgo(k.at) : ""} · {mb} · {k.count} kept
        </div>
      )}
      <div className="mt-3 text-sm text-slate-300">Restore test (monthly, automatic)</div>
      {!r ? (
        <div className="text-xs text-slate-400">Not run yet. The watchdog queues the first one.</div>
      ) : (
        <div className={cx("text-xs", r.ok ? "text-emerald-300" : "text-rose-300")}>
          {r.ok ? `Passed ${timeAgo(r.at)}: ${r.tables_restored ?? "?"}/${r.tables ?? "?"} tables came back (${r.file}${r.source === "offsite" ? ", off-site copy" : ""}).` : `Failed ${timeAgo(r.at)}: ${(r.problems ?? []).join("; ")}`}
          {!r.ok && r.last_pass_at && <div className="text-slate-400">last pass {timeAgo(r.last_pass_at)}</div>}
        </div>
      )}
      {b.restore_test_due && r?.ok !== false && <div className="mt-1 text-xs text-amber-200">Due: the watchdog queues it for the worker.</div>}
      <div className="mt-3 text-sm text-slate-300">Off-site copy (encrypted)</div>
      <div className={cx("text-xs", (({ ok: "text-emerald-300", off: "text-slate-400" }) as Record<string, string>)[b.offsite?.state ?? "off"] ?? "text-rose-300")}>
        {{
          off: "Not set up: backups are only on this PC.",
          ok: `Up to date: ${b.offsite?.copies ?? 0} copies${b.offsite?.at ? `, newest ${timeAgo(b.offsite.at)}` : ""}.`,
          behind: `The newest backup has no copy yet. The watchdog copies it.`,
          unreachable: `The copy folder is not reachable (drive unplugged or signed out?).`,
        }[b.offsite?.state ?? "off"]}
      </div>
    </Card>
  );
}

function pct(v: number | null | undefined) {
  return v === null || v === undefined ? "n/a" : `${v}%`;
}

function History({ h }: { h: OpsHistory }) {
  if (h.error) return <Card title="Health history"><ErrorNote error={h.error} /></Card>;
  const parts = ["postgres", "api", "worker", "scheduler"];
  const repairs = h.repairs ?? [];
  return (
    <Card title="Health history" className="lg:col-span-2">
      {!h.samples_7d ? <Empty>No history yet. The watchdog adds one line every 5 minutes.</Empty> : (
        <table className="w-full text-sm [&_td]:pr-4">
          <thead className="text-left text-xs text-slate-500"><tr><th className="py-1 font-normal">Part</th><th className="font-normal">Up, last 24 h</th><th className="font-normal">Up, last 7 days</th></tr></thead>
          <tbody>
            {parts.map((p) => {
              const d = h.uptime_24h?.[p];
              return (
                <tr key={p} className="border-t border-white/5">
                  <td className="py-1.5 text-white">{p === "postgres" ? "database" : p}</td>
                  <td className={cx("text-xs", d !== null && d !== undefined && d < 99 ? "text-amber-300" : "text-slate-300")}>{pct(d)}</td>
                  <td className="text-xs text-slate-400">{pct(h.uptime_7d?.[p])}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <div className="mt-3 grid grid-cols-2 gap-3 text-xs text-slate-400">
        <div>
          Disk: <span className={cx(h.disk?.low ? "text-rose-300" : "text-slate-200")}>{h.disk?.free_gb ?? "?"} GB free</span>
          {h.disk?.total_gb ? ` of ${h.disk.total_gb} GB` : ""}
        </div>
        <div>Logs: {(h.logs ?? []).map((l) => `${l.name} ${l.mb} MB`).join(", ") || "none"}</div>
      </div>
      <div className="mt-3 text-sm text-slate-300">Self-repairs, last 7 days</div>
      {repairs.length === 0 ? <div className="text-xs text-slate-500">None needed.</div> : (
        <ul className="mt-1 space-y-1 text-xs">
          {repairs.slice(0, 10).map((r, i) => (
            <li key={i} className={cx(r.action === "watchdog.escalated" ? "text-rose-300" : "text-slate-400")}>
              {r.at ? timeAgo(r.at) : ""} · {r.component}: {r.reason}{r.action === "watchdog.escalated" ? " (told you)" : " (repaired)"}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

const CHECK_LABEL: Record<string, string> = {
  docker: "Docker", testrunner_image: "Test sandbox image", vault: "Obsidian vault", github_login: "GitHub sign-in",
  github_token: "GitHub agent token", github_token_expiry: "GitHub token expiry", shopify: "TRESSAIR store (read-only)",
  n8n: "n8n (TRESSAIR, read-only)", n8n_workflows: "TRESSAIR n8n runs",
  github_remote: "GitHub reachable", anthropic: "Anthropic key", openai: "OpenAI key", claude_code: "Claude Code", ollama: "Ollama (local model)",
};

function Integrations({ i }: { i: OpsIntegrations }) {
  if (i.error) return <Card title="Integrations"><ErrorNote error={i.error} /></Card>;
  return (
    <Card title="Integrations">
      {!i.checked_at ? <Empty>Not checked yet. The watchdog checks every 30 minutes (free, no model call).</Empty> : (
        <>
          <ul className="space-y-1 text-sm">
            {i.results.map((r) => (
              <li key={r.name} className="flex items-start justify-between gap-2">
                <span className="flex items-center gap-2">
                  <span className={cx("h-2 w-2 rounded-full", r.ok === true ? "bg-emerald-400" : r.ok === false ? "bg-rose-400" : "bg-slate-600")} />
                  {CHECK_LABEL[r.name] ?? r.name}
                </span>
                <span className={cx("text-right text-xs", r.ok === false ? "text-rose-300" : "text-slate-500")}>{r.ok === true ? "ok" : r.detail}</span>
              </li>
            ))}
          </ul>
          {i.results.filter((r) => r.ok === false).map((r) => (
            <div key={r.name} className="mt-2 rounded-lg bg-rose-400/10 p-2 text-xs text-rose-100">{i.fixes?.[r.name] ?? r.detail}</div>
          ))}
          <div className="mt-2 text-xs text-slate-500">checked {timeAgo(i.checked_at)}</div>
        </>
      )}
    </Card>
  );
}

function Schedules({ s, onDone }: { s: OpsStatus; onDone: () => void }) {
  const act = useAction();
  const schedules = s.schedules ?? [];
  return (
    <Card title="Schedules" className="lg:col-span-2">
      <p className="mb-2 text-xs text-slate-400">Every schedule starts switched off. Maintenance jobs (vault sync, daily report) send no model call and cost nothing.</p>
      {schedules.length === 0 ? <Empty>No schedules yet. The scheduler creates the defaults (switched off) when it first starts.</Empty> : (
        <table className="w-full text-sm [&_td]:pr-4 [&_th]:pr-4 [&_th]:font-normal [&_td:last-child]:pr-0">
          <thead className="text-left text-xs text-slate-500"><tr><th className="py-1">Schedule</th><th>When</th><th>Last</th><th>Next</th><th /></tr></thead>
          <tbody>
            {schedules.map((x) => (
              <tr key={x.key} className="border-t border-white/5">
                <td className="py-2"><div className="text-white">{x.key}</div><div className="text-xs text-slate-500">{x.kind} · missed: {x.missed_run_policy}</div></td>
                <td className="font-mono text-xs text-slate-300">{x.cron} <span className="text-slate-500">{x.tz}</span></td>
                <td className="text-xs text-slate-400">{x.last_run_at ? timeAgo(x.last_run_at) : "never"}</td>
                <td className="text-xs text-slate-400">{x.next_run_at ? toDate(x.next_run_at).toLocaleString() : "off"}</td>
                <td className="text-right">
                  <Button variant={x.enabled ? "ghost" : "good"} busy={act.busy} onClick={() => act.run(async () => {
                    await api(`/ops/schedules/${encodeURIComponent(x.key)}`, { method: "POST", json: { enabled: !x.enabled } });
                    onDone();
                  })}>{x.enabled ? "Switch off" : "Switch on"}</Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="mt-2"><ErrorNote error={act.error} /></div>
    </Card>
  );
}

function EventRules({ rules, onDone }: { rules: EventRule[]; onDone: () => void }) {
  const act = useAction();
  return (
    <Card title="Event rules">
      <p className="mb-2 text-xs text-slate-400">Things that happen can start a job, besides the schedules. Every rule starts switched off; the same event never starts two jobs.</p>
      <ul className="space-y-3">
        {rules.map((r) => (
          <li key={r.type} className="flex items-start gap-3 text-sm">
            <div className="flex-1">
              <div className="text-white">{r.type} <span className="text-xs text-slate-500">→ {r.job_kind}</span></div>
              <div className="text-xs text-slate-400">{r.description}</div>
            </div>
            <Button variant={r.enabled ? "ghost" : "good"} busy={act.busy} onClick={() => act.run(async () => {
              await api(`/events/rules/${encodeURIComponent(r.type)}`, { method: "PUT", json: { enabled: !r.enabled } });
              onDone();
            })}>{r.enabled ? "Switch off" : "Switch on"}</Button>
          </li>
        ))}
      </ul>
      <div className="mt-2"><ErrorNote error={act.error} /></div>
    </Card>
  );
}

function jobLabel(j: OpsJob): string {
  const p = j.payload as { root_id?: number; schedule_key?: string };
  if (j.kind === "request.run" && p.root_id) return `request #${p.root_id}`;
  return p.schedule_key ? `${j.kind} (${p.schedule_key})` : j.kind;
}

function Jobs({ jobs, onDone }: { jobs: OpsJob[]; onDone: () => void }) {
  const act = useAction();
  return (
    <Card title="Recent jobs" className="lg:col-span-3">
      {jobs.length === 0 ? <Empty>No jobs yet.</Empty> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm [&_td]:pr-4 [&_th]:pr-4 [&_th]:font-normal [&_td:last-child]:pr-0">
            <thead className="text-left text-xs text-slate-500"><tr><th className="py-1">#</th><th>Job</th><th>State</th><th>Attempts</th><th>Worker</th><th>Created</th><th>Error / result</th><th /></tr></thead>
            <tbody>
              {jobs.map((j) => (
                <tr key={j.id} className="border-t border-white/5 align-top">
                  <td className="py-2 text-slate-500">{j.id}</td>
                  <td className="text-white">{jobLabel(j)}</td>
                  <td><StatusBadge status={j.state} /></td>
                  <td className="text-slate-400">{j.attempts}/{j.max_attempts}</td>
                  <td className="text-xs text-slate-400">{j.lease_owner ?? "—"}</td>
                  <td className="text-xs text-slate-400">{j.created_at ? timeAgo(j.created_at) : ""}</td>
                  <td className="max-w-md truncate text-xs text-slate-400" title={j.last_error ?? JSON.stringify(j.result ?? {})}>
                    {j.last_error ?? (j.result ? JSON.stringify(j.result) : "")}
                  </td>
                  <td className="text-right">
                    {j.state === "queued" && (
                      <Button variant="ghost" busy={act.busy} onClick={() => act.run(async () => {
                        await api(`/ops/jobs/${j.id}/cancel`, { method: "POST", json: { reason: "cancelled in the dashboard" } });
                        onDone();
                      })}>Cancel</Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="mt-2"><ErrorNote error={act.error} /></div>
    </Card>
  );
}

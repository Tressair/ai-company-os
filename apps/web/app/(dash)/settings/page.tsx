"use client";

import { useEffect, useState } from "react";
import { api, duration, toDate, usd } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { Analytics, BudgetSummary, SystemState } from "@/lib/types";
import { Button, Card, ErrorNote, PageHeader, cx, inputCls, useAction } from "@/components/ui";

export default function SettingsPage() {
  return (
    <>
      <PageHeader title="System Settings" subtitle="The emergency stop, the spending limits and the state of the system." />
      <div className="grid gap-4 lg:grid-cols-2">
        <PauseSwitch />
        <Budget />
        <SystemInfo />
      </div>
    </>
  );
}

function PauseSwitch() {
  const sys = useLiveData(() => api<SystemState>("/system"), (e) => e.action.startsWith("system."));
  const [reason, setReason] = useState("");
  const act = useAction();
  const paused = sys.data?.pause.paused ?? false;

  return (
    <Card title="Pause switch">
      <div className={cx("flex items-center gap-4 rounded-xl border p-4", paused ? "border-amber-400/40 bg-amber-400/10" : "border-emerald-400/30 bg-emerald-400/5")}>
        <span className={cx("h-3 w-3 rounded-full", paused ? "bg-amber-400" : "bg-emerald-400 animate-pulse-dot")} />
        <div className="flex-1">
          <div className="font-medium text-white">{paused ? "Paused" : "Running"}</div>
          <div className="text-xs text-slate-400">
            {paused
              ? `No new step starts and no model call is sent.${sys.data?.pause.reason ? ` Reason: ${sys.data.pause.reason}` : ""}`
              : "Agents pick up work as it comes in."}
          </div>
        </div>
      </div>
      <div className="mt-3 space-y-2">
        {!paused && <input value={reason} onChange={(e) => setReason(e.target.value)} className={inputCls} placeholder="Reason (optional)" />}
        <Button variant={paused ? "good" : "danger"} busy={act.busy} onClick={() => act.run(async () => {
          await api("/system/pause", { method: "POST", json: { paused: !paused, reason } });
          setReason(""); sys.refresh();
        })}>{paused ? "Resume everything" : "Pause everything"}</Button>
        <ErrorNote error={act.error ?? sys.error} />
      </div>
    </Card>
  );
}

function Budget() {
  const b = useLiveData(() => api<BudgetSummary>("/budget"), (e) => e.action === "budget.changed");
  const [caps, setCaps] = useState({ monthly_usd: "", daily_usd: "", per_request_usd: "" });
  const act = useAction();
  useEffect(() => {
    if (b.data) setCaps({ monthly_usd: String(b.data.caps.monthly_usd), daily_usd: String(b.data.caps.daily_usd), per_request_usd: String(b.data.caps.per_request_usd) });
  }, [b.data]);
  const fields = [["monthly_usd", "Per month"], ["daily_usd", "Per day"], ["per_request_usd", "Per request"]] as const;

  return (
    <Card title="Spending limits (USD)">
      <p className="mb-3 text-xs text-slate-400">A model call that could cross any limit is refused before it is sent. 0 means no real spending is allowed.</p>
      {b.data && (
        <div className="mb-3 grid grid-cols-2 gap-2 text-sm">
          <Meter label="This month" used={b.data.spent_month_usd} cap={b.data.caps.monthly_usd} />
          <Meter label="Today" used={b.data.spent_today_usd} cap={b.data.caps.daily_usd} />
        </div>
      )}
      <div className="grid grid-cols-3 gap-2">
        {fields.map(([k, label]) => (
          <label key={k} className="space-y-1 text-xs text-slate-400">
            <span>{label}</span>
            <input type="number" min={0} step="0.5" value={caps[k]} onChange={(e) => setCaps({ ...caps, [k]: e.target.value })} className={inputCls} />
          </label>
        ))}
      </div>
      <div className="mt-3 flex items-center gap-2">
        <Button busy={act.busy} onClick={() => act.run(async () => {
          await api("/budget", { method: "PUT", json: Object.fromEntries(fields.map(([k]) => [k, Number(caps[k]) || 0])) });
          b.refresh();
        })}>Save limits</Button>
        {b.data && <span className="text-xs text-slate-500">model mode: {b.data.model_mode}</span>}
      </div>
      <div className="mt-2"><ErrorNote error={act.error ?? b.error} /></div>
    </Card>
  );
}

function Meter({ label, used, cap }: { label: string; used: number; cap: number }) {
  const pct = cap > 0 ? Math.min(100, (used / cap) * 100) : 0;
  return (
    <div className="rounded-lg bg-white/[0.03] p-3">
      <div className="flex justify-between text-xs text-slate-400"><span>{label}</span><span>{usd(used, 3)} / {usd(cap)}</span></div>
      <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-white/5">
        <div className={cx("h-full rounded-full", pct > 85 ? "bg-rose-400" : pct > 60 ? "bg-amber-400" : "bg-gradient-to-r from-blue-500 to-cyan-400")} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function SystemInfo() {
  const sys = useLiveData(() => api<SystemState>("/system"), (e) => e.action.startsWith("system.") || e.action.startsWith("task."));
  const a = useLiveData(() => api<Analytics>("/analytics"), (e) => e.action.startsWith("system."));
  const s = sys.data;
  const rows: [string, React.ReactNode][] = s && a.data ? [
    ["Model mode", s.model_mode],
    ["Live providers", s.live_providers.join(", ") || "none"],
    ["Database", a.data.system.database],
    ["API running since", `${toDate(a.data.system.api_started_at).toLocaleString()} (${duration(a.data.system.uptime_seconds)})`],
    ["Background runs", s.background_runs ? "on" : "off"],
    ["Running now", s.runner.running ? `request #${s.runner.running}` : "nothing"],
    ["Queued", s.runner.queued.length ? s.runner.queued.map((q) => `#${q}`).join(", ") : "none"],
  ] : [];
  return (
    <Card title="System" className="lg:col-span-2">
      <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
        {rows.map(([k, v]) => (
          <div key={k} className="rounded-lg bg-white/[0.03] p-3">
            <dt className="text-xs text-slate-500">{k}</dt>
            <dd className="mt-0.5 break-words text-sm text-slate-200">{v}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-3 text-xs text-slate-500">The dashboard runs on this PC only (localhost). Access from your phone comes in step 5, over a private network.</p>
    </Card>
  );
}

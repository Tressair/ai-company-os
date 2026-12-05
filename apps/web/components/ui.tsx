"use client";

import { useState } from "react";
import type { Tone } from "@/lib/live";

export function cx(...c: (string | false | null | undefined)[]) {
  return c.filter(Boolean).join(" ");
}

export function Card({ title, action, className, children }: {
  title?: React.ReactNode; action?: React.ReactNode; className?: string; children: React.ReactNode;
}) {
  return (
    <section className={cx("glass p-4 sm:p-5 animate-fade-in", className)}>
      {(title || action) && (
        <header className="mb-3 flex items-center justify-between gap-3">
          {title && <h2 className="text-sm font-semibold tracking-wide text-slate-200">{title}</h2>}
          {action}
        </header>
      )}
      {children}
    </section>
  );
}

const TONE_TEXT: Record<Tone, string> = {
  info: "text-sky-300", good: "text-emerald-300", warn: "text-amber-300", bad: "text-rose-300",
  muted: "text-slate-400", violet: "text-violet-300",
};
const TONE_DOT: Record<Tone, string> = {
  info: "bg-sky-400", good: "bg-emerald-400", warn: "bg-amber-400", bad: "bg-rose-400",
  muted: "bg-slate-500", violet: "bg-violet-400",
};
export const toneText = (t: Tone) => TONE_TEXT[t];
export const toneDot = (t: Tone) => TONE_DOT[t];

export function Stat({ label, value, hint, tone = "info", accent }: {
  label: string; value: React.ReactNode; hint?: React.ReactNode; tone?: Tone; accent?: "blue" | "cyan" | "violet";
}) {
  const bar = accent === "violet" ? "from-violet-500/70" : accent === "cyan" ? "from-cyan-400/70" : "from-blue-500/70";
  return (
    <div className="glass relative overflow-hidden p-4 animate-fade-in">
      <div className={cx("absolute inset-x-0 top-0 h-px bg-gradient-to-r to-transparent", bar)} />
      <div className="text-xs uppercase tracking-wider text-slate-400">{label}</div>
      <div className={cx("mt-1 text-2xl font-semibold tabular-nums", TONE_TEXT[tone])}>{value}</div>
      {hint && <div className="mt-1 text-xs text-slate-400">{hint}</div>}
    </div>
  );
}

const STATUS_TONE: Record<string, Tone> = {
  todo: "muted", in_progress: "info", awaiting_approval: "warn", review: "violet", done: "good",
  failed: "bad", blocked: "bad", pending: "warn", approved: "good", rejected: "bad", expired: "muted",
  active: "good", inactive: "muted", verified: "good", assumption: "warn", plan_review: "warn",
  queued: "muted", leased: "info", succeeded: "good", cancelled: "muted",
};
const STATUS_LABEL: Record<string, string> = {
  todo: "waiting", in_progress: "working", awaiting_approval: "needs approval", review: "ready for review",
  plan_review: "plan to review", queued: "queued", leased: "running",
};

export function StatusBadge({ status, label }: { status: string; label?: string }) {
  const tone = STATUS_TONE[status] ?? "muted";
  return (
    <span className={cx("inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/5 px-2 py-0.5 text-xs whitespace-nowrap", TONE_TEXT[tone])}>
      <span className={cx("h-1.5 w-1.5 rounded-full", TONE_DOT[tone], status === "in_progress" && "animate-pulse-dot")} />
      {label ?? STATUS_LABEL[status] ?? status.replace(/_/g, " ")}
    </span>
  );
}

export function Button({ variant = "primary", className, busy, children, ...rest }:
  React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "ghost" | "danger" | "good"; busy?: boolean }) {
  const styles = {
    primary: "bg-gradient-to-r from-blue-600 to-cyan-500 text-white shadow-lg shadow-blue-900/40 hover:brightness-110",
    good: "bg-emerald-600/90 text-white hover:bg-emerald-500",
    danger: "bg-rose-600/90 text-white hover:bg-rose-500",
    ghost: "border border-white/10 bg-white/5 text-slate-200 hover:bg-white/10",
  }[variant];
  return (
    <button
      {...rest}
      disabled={rest.disabled || busy}
      className={cx("inline-flex items-center justify-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-cyan-400", styles, className)}
    >
      {busy && <span className="h-3 w-3 animate-spin rounded-full border-2 border-white/40 border-t-white" />}
      {children}
    </button>
  );
}

export const inputCls =
  "w-full rounded-lg border border-white/10 bg-navy-900/70 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 outline-none transition focus:border-cyan-400/60 focus:ring-2 focus:ring-cyan-400/20";

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="rounded-xl border border-dashed border-white/10 p-6 text-center text-sm text-slate-400">{children}</div>;
}

export function ErrorNote({ error }: { error: string | null }) {
  if (!error) return null;
  return <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-sm text-rose-200">{error}</div>;
}

export function PageHeader({ title, subtitle, action }: { title: string; subtitle?: string; action?: React.ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="bg-gradient-to-r from-white via-sky-100 to-cyan-200 bg-clip-text text-2xl font-semibold text-transparent">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-slate-400">{subtitle}</p>}
      </div>
      {action}
    </div>
  );
}

/** Runs an async action, shows a spinner and the error if it fails. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return false;
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run, setError };
}

export function Pre({ children }: { children: React.ReactNode }) {
  return (
    <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-white/5 bg-navy-950/70 p-3 font-mono text-xs leading-relaxed text-slate-300">
      {children}
    </pre>
  );
}

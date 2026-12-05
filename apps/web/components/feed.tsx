"use client";

import Link from "next/link";
import { timeAgo } from "@/lib/api";
import { actorName, eventLabel, eventTone } from "@/lib/live";
import type { AuditEvent } from "@/lib/types";
import { cx, toneDot, toneText } from "./ui";

function taskLink(e: AuditEvent): string | null {
  const root = e.details?.root ?? e.details?.task;
  if (typeof root === "number") return `/tasks?open=${root}`;
  const m = /^task:(\d+)$/.exec(e.target);
  return m ? `/tasks?open=${m[1]}` : null;
}

function detailText(e: AuditEvent): string {
  const d = e.details ?? {};
  const parts: string[] = [];
  if (d.step) parts.push(String(d.step));
  if (d.verdict) parts.push(String(d.verdict));
  if (d.decision) parts.push(String(d.decision));
  if (d.action) parts.push(String(d.action));
  if (d.steps) parts.push(`${d.steps} steps`);
  if (d.reason) parts.push(String(d.reason));
  if (d.error) parts.push(String(d.error));
  return parts.join(" · ").slice(0, 140);
}

export function EventRow({ e, fresh }: { e: AuditEvent; fresh?: boolean }) {
  const tone = eventTone(e);
  const href = taskLink(e);
  const body = (
    <div className={cx("flex items-start gap-3 rounded-lg px-2 py-2 transition hover:bg-white/5", fresh && "animate-fade-in")}>
      <span className={cx("mt-1.5 h-2 w-2 shrink-0 rounded-full", toneDot(tone), fresh && "animate-pulse-dot")} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span className={cx("text-sm font-medium", toneText(tone))}>{eventLabel(e.action)}</span>
          <span className="text-xs text-slate-400">{actorName(e.actor)}</span>
          <span className="text-xs text-slate-500">{e.target}</span>
        </div>
        {detailText(e) && <div className="truncate text-xs text-slate-400">{detailText(e)}</div>}
      </div>
      <span className="shrink-0 text-[11px] text-slate-500" title={e.ts}>{timeAgo(e.ts)}</span>
    </div>
  );
  return href ? <Link href={href}>{body}</Link> : body;
}

"use client";

import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import type { AuditEvent } from "./types";

type Listener = (e: AuditEvent) => void;
interface Live {
  connected: boolean;
  events: AuditEvent[]; // newest first, only events received since the page opened
  subscribe: (fn: Listener) => () => void;
}

const LiveContext = createContext<Live | null>(null);

/** One connection to the API's event stream (the audit log, as it is written) for the whole dashboard. */
export function LiveProvider({ children }: { children: React.ReactNode }) {
  const [connected, setConnected] = useState(false);
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const listeners = useRef(new Set<Listener>());

  useEffect(() => {
    const es = new EventSource("/api/events");
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false); // the browser reconnects by itself, from the last event id
    es.addEventListener("audit", (m) => {
      const e = JSON.parse((m as MessageEvent).data) as AuditEvent;
      setConnected(true);
      setEvents((prev) => (prev.some((p) => p.id === e.id) ? prev : [e, ...prev].slice(0, 300)));
      listeners.current.forEach((fn) => fn(e));
    });
    return () => es.close();
  }, []);

  const subscribe = useCallback((fn: Listener) => {
    listeners.current.add(fn);
    return () => {
      listeners.current.delete(fn);
    };
  }, []);

  return <LiveContext.Provider value={{ connected, events, subscribe }}>{children}</LiveContext.Provider>;
}

export function useLive(): Live {
  const ctx = useContext(LiveContext);
  if (!ctx) throw new Error("useLive outside LiveProvider");
  return ctx;
}

/** Load data now, and again whenever a matching live event arrives (bunched: at most every 400 ms). */
export function useLiveData<T>(load: () => Promise<T>, match?: (e: AuditEvent) => boolean, deps: unknown[] = []) {
  const { subscribe } = useLive();
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loadRef = useRef(load);
  const matchRef = useRef(match);
  loadRef.current = load;
  matchRef.current = match;

  const refresh = useCallback(async () => {
    try {
      setData(await loadRef.current());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refresh, ...deps]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null;
    const off = subscribe((e) => {
      if (matchRef.current && !matchRef.current(e)) return;
      if (timer) return;
      timer = setTimeout(() => {
        timer = null;
        refresh();
      }, 400);
    });
    return () => {
      off();
      if (timer) clearTimeout(timer);
    };
  }, [refresh, subscribe]);

  return { data, error, refresh };
}

const LABELS: Record<string, string> = {
  "request.submitted": "New request",
  "task.planned": "Director planned the work",
  "task.started": "Started a step",
  "task.completed": "Finished a step",
  "review.recorded": "QA verdict",
  "task.rework": "Sent back for rework",
  "task.consolidated": "Final report ready",
  "task.blocked": "Request blocked",
  "task.error": "Step error",
  "task.stopped": "Step stopped",
  "approval.requested": "Needs your approval",
  "approval.decided": "Approval decided",
  "approval.expired": "Approval expired",
  "action.executed": "Action executed",
  "policy.denied": "Blocked by policy",
  "request.accepted": "Accepted by founder",
  "request.resumed": "Resumed by founder",
  "plan.ready_for_review": "Plan waiting for your review",
  "plan.edited": "Plan edited by founder",
  "plan.started": "Plan started by founder",
  "plan.started_unbound": "Plan started without a revision (older client)",
  "review.reset": "Reviews reopened: the work they reviewed changed",
  "request.relaunched": "Request relaunched after a lost start",
  "system.paused": "System paused",
  "system.unpaused": "System resumed",
  "budget.changed": "Budget caps changed",
  "agent.updated": "Agent settings changed",
  "project.created": "Project created",
  "project.updated": "Project updated",
  "brain.note_written": "Note written to the brain",
  "brain.synced": "Brain synced",
  "brain.write_failed": "Brain write failed",
  "brain.sync_failed": "Brain sync stopped (index kept)",
  "brain.proposal_approved": "Memory proposal approved",
  "brain.proposal_rejected": "Memory proposal rejected",
  "brain.proposal_refused": "Memory proposal refused",
  "knowledge.created": "Knowledge added",
  "knowledge.status_changed": "Knowledge label changed",
  "run.crashed": "Run crashed",
  "auth.login": "Dashboard sign-in",
  "auth.login_failed": "Failed sign-in",
};

export function eventLabel(action: string): string {
  return LABELS[action] ?? action.replace(/[._]/g, " ");
}

export type Tone = "info" | "good" | "warn" | "bad" | "muted" | "violet";

export function eventTone(e: AuditEvent): Tone {
  const a = e.action;
  if (a === "review.recorded") return String(e.details?.verdict ?? "").startsWith("PASS") ? "good" : "bad";
  if (/(crashed|failed|blocked|error|denied|expired)/.test(a)) return "bad";
  if (/(approval.requested|rework|paused)/.test(a)) return "warn";
  if (/(completed|accepted|consolidated|executed)/.test(a)) return "good";
  if (/(started|submitted|planned)/.test(a)) return "info";
  if (a.startsWith("brain") || a.startsWith("knowledge")) return "violet";
  return "muted";
}

export function actorName(actor: string): string {
  return actor.startsWith("agent:") ? actor.slice(6) : actor;
}

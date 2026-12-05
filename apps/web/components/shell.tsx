"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { LiveProvider, useLive, useLiveData } from "@/lib/live";
import type { Approval, SystemState } from "@/lib/types";
import { Icon } from "./icons";
import { cx } from "./ui";

export const NAV = [
  { href: "/", label: "Command Center", icon: "command" },
  { href: "/agents", label: "AI Agents", icon: "agents" },
  { href: "/workflow", label: "Workflow Engine", icon: "workflow", later: true },
  { href: "/projects", label: "Projects", icon: "projects" },
  { href: "/tasks", label: "Task Manager", icon: "tasks" },
  { href: "/knowledge", label: "Knowledge Base", icon: "knowledge", later: true },
  { href: "/obsidian", label: "Obsidian Integration", icon: "obsidian", later: true },
  { href: "/github", label: "GitHub Integration", icon: "github", later: true },
  { href: "/mcp", label: "MCP Integrations", icon: "mcp", later: true },
  { href: "/activity", label: "Activity Feed", icon: "activity" },
  { href: "/approvals", label: "Approvals", icon: "approvals" },
  { href: "/analytics", label: "Analytics", icon: "analytics", later: true },
  { href: "/settings", label: "System Settings", icon: "settings" },
];

export function Shell({ children }: { children: React.ReactNode }) {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    api("/auth/me").then(() => setReady(true)).catch(() => { /* api() sends us to /login on 401 */ });
  }, []);
  if (!ready) {
    return (
      <div className="flex min-h-screen items-center justify-center text-slate-400">
        <span className="mr-3 h-4 w-4 animate-spin rounded-full border-2 border-cyan-400/30 border-t-cyan-400" />
        Connecting to the Core API…
      </div>
    );
  }
  return (
    <LiveProvider>
      <Frame>{children}</Frame>
    </LiveProvider>
  );
}

function Frame({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [pathname]);

  return (
    <div className="flex min-h-screen">
      {open && <div className="fixed inset-0 z-30 bg-black/50 backdrop-blur-sm lg:hidden" onClick={() => setOpen(false)} />}
      <aside
        className={cx(
          "fixed inset-y-0 left-0 z-40 w-64 transform border-r border-white/10 bg-navy-950/85 backdrop-blur-xl transition-transform duration-300 lg:sticky lg:top-0 lg:h-screen lg:translate-x-0",
          open ? "translate-x-0" : "-translate-x-full",
        )}
      >
        <Sidebar onClose={() => setOpen(false)} />
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar onMenu={() => setOpen(true)} />
        <main className="mx-auto w-full max-w-7xl flex-1 p-4 sm:p-6">{children}</main>
      </div>
    </div>
  );
}

function Sidebar({ onClose }: { onClose: () => void }) {
  const pathname = usePathname();
  const router = useRouter();
  const pending = useLiveData(
    () => api<Approval[]>("/approvals"),
    (e) => e.action.startsWith("approval."),
  );
  const count = pending.data?.length ?? 0;

  async function signOut() {
    await api("/auth/logout", { method: "POST" }).catch(() => {});
    router.replace("/login");
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between px-5 py-5">
        <Link href="/" className="flex items-center gap-2.5">
          <span className="grid h-9 w-9 place-items-center rounded-xl bg-gradient-to-br from-blue-500 via-cyan-400 to-violet-500 text-sm font-bold text-navy-950 shadow-lg shadow-cyan-500/20">AI</span>
          <span className="leading-tight">
            <span className="block text-sm font-semibold text-white">AI Company OS</span>
            <span className="block text-[11px] text-slate-400">Command Center</span>
          </span>
        </Link>
        <button className="text-slate-400 lg:hidden" onClick={onClose} aria-label="Close menu">
          <Icon name="close" />
        </button>
      </div>
      <nav className="flex-1 space-y-0.5 overflow-y-auto px-3 pb-4">
        {NAV.map((item) => {
          const active = item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
          return (
            <Link
              key={item.href}
              href={item.href}
              className={cx(
                "group flex items-center gap-3 rounded-lg px-3 py-2 text-sm transition",
                active ? "bg-gradient-to-r from-blue-600/30 to-cyan-500/10 text-white glow-ring" : "text-slate-300 hover:bg-white/5 hover:text-white",
              )}
            >
              <Icon name={item.icon} className={cx("h-[18px] w-[18px]", active ? "text-cyan-300" : "text-slate-400 group-hover:text-cyan-300")} />
              <span className="flex-1">{item.label}</span>
              {item.href === "/approvals" && count > 0 && (
                <span className="rounded-full bg-amber-400 px-1.5 text-[11px] font-semibold text-navy-950">{count}</span>
              )}
              {item.later && <span className="text-[10px] uppercase tracking-wide text-slate-500">soon</span>}
            </Link>
          );
        })}
      </nav>
      <button onClick={signOut} className="m-3 flex items-center gap-3 rounded-lg px-3 py-2 text-sm text-slate-400 hover:bg-white/5 hover:text-white">
        <Icon name="logout" className="h-[18px] w-[18px]" /> Sign out
      </button>
    </div>
  );
}

function TopBar({ onMenu }: { onMenu: () => void }) {
  const pathname = usePathname();
  const { connected } = useLive();
  const sys = useLiveData(() => api<SystemState>("/system"), (e) => e.action.startsWith("system."));
  const title = NAV.find((n) => (n.href === "/" ? pathname === "/" : pathname.startsWith(n.href)))?.label ?? "";
  const paused = sys.data?.pause.paused;

  return (
    <header className="sticky top-0 z-20 flex items-center gap-3 border-b border-white/10 bg-navy-950/60 px-4 py-3 backdrop-blur-xl sm:px-6">
      <button className="text-slate-300 lg:hidden" onClick={onMenu} aria-label="Open menu">
        <Icon name="menu" />
      </button>
      <div className="truncate text-sm text-slate-400">{title}</div>
      <div className="ml-auto flex items-center gap-2 text-xs">
        {paused && (
          <Link href="/settings" className="rounded-full border border-amber-400/40 bg-amber-400/10 px-2.5 py-1 text-amber-200">
            Paused
          </Link>
        )}
        {sys.data && (
          <span className="hidden rounded-full border border-white/10 bg-white/5 px-2.5 py-1 text-slate-300 sm:inline">
            models: {sys.data.model_mode}
          </span>
        )}
        <span
          className={cx("flex items-center gap-1.5 rounded-full border px-2.5 py-1", connected ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-200" : "border-rose-400/30 bg-rose-400/10 text-rose-200")}
          title={connected ? "Receiving live events from the Core API" : "Live events disconnected, retrying"}
        >
          <span className={cx("h-1.5 w-1.5 rounded-full", connected ? "bg-emerald-400 animate-pulse-dot" : "bg-rose-400")} />
          {connected ? "Live" : "Offline"}
        </span>
      </div>
    </header>
  );
}

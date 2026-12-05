"use client";

import "@xyflow/react/dist/style.css";
import { Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";
import { api, duration, timeAgo, toDate } from "@/lib/api";
import { actorName, eventLabel, eventTone, useLiveData } from "@/lib/live";
import type { AuditEvent, Task, WorkflowGraph, WorkflowNode } from "@/lib/types";
import { Card, Empty, ErrorNote, PageHeader, StatusBadge, cx, inputCls, toneDot } from "@/components/ui";
import { PlanEditor } from "@/components/plan-editor";

const touches = (e: AuditEvent) =>
  e.action.startsWith("task.") || e.action.startsWith("request.") || e.action.startsWith("review.") ||
  e.action.startsWith("approval.") || e.action.startsWith("action.") || e.action.startsWith("plan.") ||
  e.action === "policy.denied";

export default function WorkflowPage() {
  return (
    <Suspense>
      <Workflow />
    </Suspense>
  );
}

function Workflow() {
  const params = useSearchParams();
  const router = useRouter();
  const roots = useLiveData(() => api<Task[]>("/tasks?roots_only=true&limit=30"), touches);
  const asked = Number(params.get("open")) || null;
  const fallback = useMemo(() => {
    const list = roots.data ?? [];
    return (list.find((t) => t.status === "in_progress") ?? list[0])?.id ?? null;
  }, [roots.data]);
  const open = asked ?? fallback;

  return (
    <>
      <PageHeader title="Workflow Engine"
        subtitle="Each request as a live graph: the Director's plan, every step, QA reviews and rework loops. Drawn only from recorded events."
        action={(roots.data?.length ?? 0) > 0 && (
          <select value={open ?? ""} onChange={(e) => router.replace(`/workflow?open=${e.target.value}`)} className={cx(inputCls, "w-auto max-w-sm")}>
            {(roots.data ?? []).map((t) => <option key={t.id} value={t.id}>#{t.id} · {t.title.slice(0, 60)}</option>)}
          </select>
        )} />
      <ErrorNote error={roots.error} />
      {roots.data?.length === 0 && <Card><Empty>No requests yet. Send one from the Command Center and watch it here.</Empty></Card>}
      {open && <Graph rootId={open} />}
      <p className="mt-4 text-xs text-slate-500">The graph shows what really happened. Steps that have not started can be changed in the plan below the graph.</p>
    </>
  );
}

const STATUS_RING: Record<string, string> = {
  done: "border-emerald-400/50", in_progress: "border-cyan-400/80 glow-ring", awaiting_approval: "border-amber-400/70",
  failed: "border-rose-400/70", blocked: "border-rose-400/70", todo: "border-white/10",
};

type FlowData = { n: WorkflowNode; selected: boolean };

function StepNode({ data }: NodeProps<Node<FlowData>>) {
  const n = data.n;
  const kind = n.type === "review" ? "QA review" : n.type === "director" ? "plans the work" : n.type === "founder" ? "accepts the result" : n.agent ?? "";
  return (
    <div className={cx("relative w-[210px] overflow-hidden rounded-xl border bg-navy-900/90 px-3 py-2 text-left shadow-lg backdrop-blur",
      STATUS_RING[n.status] ?? "border-white/10", data.selected && "ring-2 ring-cyan-300/60")}>
      <Handle type="target" position={Position.Left} className="!h-2 !w-2 !border-0 !bg-slate-500" />
      {n.status === "in_progress" && <div className="absolute inset-x-0 bottom-0 h-0.5 progress-flow" />}
      <div className="flex items-center justify-between gap-2">
        <span className="truncate text-[11px] uppercase tracking-wider text-slate-400">{kind}</span>
        {n.round && n.round > 1 ? <span className="text-[10px] text-amber-300">round {n.round}</span> : null}
      </div>
      <div className="mt-0.5 line-clamp-2 text-sm font-medium text-white">{n.label}</div>
      <div className="mt-1.5 flex items-center justify-between gap-2">
        <StatusBadge status={n.status} />
        {n.action && <span className="text-[10px] text-amber-200">{n.action}</span>}
      </div>
      <Handle type="source" position={Position.Right} className="!h-2 !w-2 !border-0 !bg-slate-500" />
    </div>
  );
}

const nodeTypes = { step: StepNode };

const PER_BAND = 4; // long chains wrap into bands of 4 columns so the graph stays readable

/** Columns by longest path from the Director; rows in plan order; wrapped into bands. */
function layout(g: WorkflowGraph): { pos: Record<string, { x: number; y: number }>; bands: number; width: number; height: number } {
  const depth: Record<string, number> = { director: 0 };
  const incoming = new Map<string, string[]>();
  for (const e of g.edges) incoming.set(e.target, [...(incoming.get(e.target) ?? []), e.source]);
  const visit = (id: string, seen: Set<string>): number => {
    if (depth[id] !== undefined) return depth[id];
    if (seen.has(id)) return 0;
    seen.add(id);
    const d = 1 + Math.max(0, ...(incoming.get(id) ?? ["director"]).map((s) => visit(s, seen)));
    depth[id] = d;
    return d;
  };
  g.nodes.forEach((n) => visit(n.id, new Set()));
  const rows: Record<number, number> = {};
  const pos: Record<string, { x: number; y: number }> = {};
  for (const n of g.nodes) {
    const col = depth[n.id] ?? 0;
    const row = rows[col] ?? 0;
    rows[col] = row + 1;
    pos[n.id] = { x: col * 260, y: row * 130 };
  }
  // centre each column vertically, then wrap columns into bands
  const tallest = Math.max(...Object.values(rows));
  const bandHeight = tallest * 130 + 90;
  for (const n of g.nodes) {
    const col = depth[n.id] ?? 0;
    pos[n.id].y += ((tallest - rows[col]) * 130) / 2 + Math.floor(col / PER_BAND) * bandHeight;
    pos[n.id].x = (col % PER_BAND) * 260;
  }
  const maxCol = Math.max(0, ...Object.values(depth));
  const bands = Math.floor(maxCol / PER_BAND) + 1;
  const width = Math.min(maxCol + 1, PER_BAND) * 260 - 50; // 210px nodes, 50px gaps
  const height = (bands - 1) * bandHeight + tallest * 130 - 20; // nodes are about 110px tall
  return { pos, bands, width, height };
}

const CANVAS_W = 900; // usual canvas width on a laptop screen; the graph never scales above 1:1

/** Canvas height that fits the drawn graph, so there is no empty band above or below it. */
function canvasHeight(width: number, height: number): number {
  const scale = Math.min(1, CANVAS_W / (width * 1.3)); // fitView padding 0.15 on each side
  return Math.round(Math.min(760, Math.max(260, height * 1.3 * scale)));
}

const EDGE_STYLE: Record<string, { stroke: string; dash?: string; label?: string }> = {
  plan: { stroke: "#64748b" }, depends: { stroke: "#38bdf8" }, reviews: { stroke: "#a78bfa", dash: "4 4", label: "reviews" },
  rework: { stroke: "#fbbf24", dash: "6 3", label: "rework" }, report: { stroke: "#34d399" },
};

function Graph({ rootId }: { rootId: number }) {
  const g = useLiveData(() => api<WorkflowGraph>(`/workflow/${rootId}`), touches, [rootId]);
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => setSelected(null), [rootId]);
  const data = g.data;

  const { nodes, edges, canvas } = useMemo(() => {
    if (!data) return { nodes: [] as Node<FlowData>[], edges: [] as Edge[], canvas: 420 };
    const { pos, width, height } = layout(data);
    const status = Object.fromEntries(data.nodes.map((n) => [n.id, n.status]));
    return {
      canvas: canvasHeight(width, height),
      nodes: data.nodes.map((n) => ({ id: n.id, type: "step", position: pos[n.id], data: { n, selected: n.id === selected } })),
      edges: data.edges.map((e, i) => {
        const st = EDGE_STYLE[e.kind] ?? EDGE_STYLE.depends;
        const live = status[e.target] === "in_progress" && status[e.source] === "done";
        const idle = status[e.source] !== "done";
        return {
          id: `${e.source}-${e.target}-${i}`, source: e.source, target: e.target, animated: live, label: st.label,
          labelStyle: { fill: "#cbd5e1", fontSize: 10 }, labelBgStyle: { fill: "#0b1630" },
          markerEnd: { type: MarkerType.ArrowClosed, color: st.stroke },
          style: { stroke: st.stroke, strokeWidth: live ? 2.5 : 1.5, strokeDasharray: st.dash, opacity: idle ? 0.35 : 1 },
        };
      }),
    };
  }, [data, selected]);

  if (g.error) return <ErrorNote error={g.error} />;
  if (!data) return <Card><div className="h-[420px] animate-pulse rounded-xl bg-white/[0.03]" /></Card>;
  const node = data.nodes.find((n) => n.id === selected);
  const events = [...data.events].reverse().filter((e) => !selected || e.step === selected);

  return (
    <div className="grid gap-4 xl:grid-cols-4">
      <div className="space-y-4 xl:col-span-3">
      <Card title={<span>#{data.root.id} · {data.root.title}</span>}
        action={<div className="flex items-center gap-2"><StatusBadge status={data.root.status} />
          <Link href={`/tasks?open=${data.root.id}`} className="text-xs text-cyan-300 hover:underline">Task Manager →</Link></div>}>
        <div className="overflow-hidden rounded-xl border border-white/5 bg-navy-950/60" style={{ height: canvas }}>
          {/* The mouse wheel scrolls the page; zoom with the +/- buttons or a pinch. */}
          <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{ padding: 0.15 }}
            nodesDraggable={false} nodesConnectable={false} elementsSelectable={false}
            zoomOnScroll={false} preventScrolling={false}
            onNodeClick={(_, n) => setSelected((s) => (s === n.id ? null : n.id))} proOptions={{ hideAttribution: true }}
            minZoom={0.3} maxZoom={1.5}>
            <Background color="#1e293b" gap={22} />
            <Controls showInteractive={false} orientation="horizontal" />
          </ReactFlow>
        </div>
        <div className="mt-2 flex flex-wrap gap-3 text-[11px] text-slate-400">
          {Object.entries(EDGE_STYLE).map(([k, s]) => (
            <span key={k}><i className="mr-1 inline-block h-0.5 w-4 align-middle" style={{ background: s.stroke }} />{k}</span>
          ))}
          <span className="ml-auto">click a step for its events</span>
        </div>
      </Card>
      <PlanEditor rootId={data.root.id} onChanged={g.refresh} />
      </div>

      <div className="space-y-4">
        {node && (
          <Card title={node.label}>
            <div className="space-y-1 text-xs text-slate-300">
              <div className="flex items-center gap-2"><StatusBadge status={node.status} /><span className="text-slate-500">{node.agent}</span></div>
              {node.started_at && <div>Started {timeAgo(node.started_at)}</div>}
              {node.started_at && node.finished_at && (
                <div>Took {duration((toDate(node.finished_at).getTime() - toDate(node.started_at).getTime()) / 1000)}</div>
              )}
              {node.attempts ? <div>Attempts: {node.attempts}</div> : null}
              {node.pending_approvals ? <Link href="/approvals" className="text-amber-300 hover:underline">Waiting for your approval →</Link> : null}
              {node.summary && <p className="mt-2 whitespace-pre-wrap text-slate-400">{node.summary}</p>}
            </div>
          </Card>
        )}
        <Card title={selected ? `Events: ${selected}` : "Events"}>
          {events.length === 0 && <Empty>No events yet.</Empty>}
          <ol className="max-h-[400px] space-y-1.5 overflow-auto pr-1">
            {events.map((e) => {
              const ev = { ...e, target: "" } as AuditEvent;
              return (
                <li key={e.id} className="flex gap-2 text-xs">
                  <span className={cx("mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full", toneDot(eventTone(ev)))} />
                  <div className="min-w-0">
                    <div className="text-slate-200">{eventLabel(e.action)}{e.step && <span className="text-slate-500"> · {e.step}</span>}</div>
                    <div className="text-[11px] text-slate-500">{actorName(e.actor)} · {timeAgo(e.ts)}</div>
                  </div>
                </li>
              );
            })}
          </ol>
        </Card>
      </div>
    </div>
  );
}

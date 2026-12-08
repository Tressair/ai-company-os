"use client";

import Link from "next/link";
import { api, timeAgo } from "@/lib/api";
import { useLiveData } from "@/lib/live";
import type { AgentPullRequest, GithubView } from "@/lib/types";
import { Card, Empty, ErrorNote, PageHeader, Stat, StatusBadge, cx } from "@/components/ui";

const runEvent = (e: { action: string }) =>
  e.action.startsWith("task.") || e.action.startsWith("review.") || e.action.startsWith("project.");

export default function GithubPage() {
  const v = useLiveData(() => api<GithubView>("/connections/github"), runEvent);
  const d = v.data;
  const withRepo = d?.projects.filter((p) => p.repo) ?? [];
  const passed = d?.pull_requests.filter((p) => p.qa?.verdict === "PASS").length ?? 0;

  return (
    <>
      <PageHeader title="GitHub Integration"
        subtitle="The Developer agent's branches and draft pull requests, with QA's verdict next to each. Merging is always yours." />
      <ErrorNote error={v.error} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Draft pull requests" value={d?.pull_requests.length ?? "…"} hint="opened by the Developer agent" accent="violet" />
        <Stat label="QA passed" value={d ? passed : "…"} tone="good"
          hint={d ? `${d.pull_requests.filter((p) => p.qa?.verdict === "FAIL").length} failed, ${d.pull_requests.filter((p) => !p.qa?.verdict).length} not reviewed` : ""} />
        <Stat label="Projects with a repository" value={d ? withRepo.length : "…"} hint={d ? `of ${d.projects.length} projects` : ""} accent="cyan" />
        <Stat label="git and gh on this PC" value={d ? (d.tools.git && d.tools.gh ? "found" : "missing") : "…"}
          tone={d && !(d.tools.git && d.tools.gh) ? "bad" : "good"}
          hint={d ? `git ${d.tools.git ? "✓" : "✗"} · gh ${d.tools.gh ? "✓" : "✗"} · ${d.tools.token ? "agent token" : "your own login"}` : ""} />
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-5">
        <Card className="xl:col-span-3" title="Agent pull requests">
          {d && d.pull_requests.length === 0 && (
            <Empty>
              No pull requests yet. When a project has a repository, the Developer agent works on an <code className="font-mono">agent/*</code> branch
              and opens a draft pull request for you to review.
            </Empty>
          )}
          <ul className="space-y-3">
            {d?.pull_requests.map((p) => <PullRequest key={p.url} p={p} />)}
          </ul>
        </Card>

        <div className="space-y-4 xl:col-span-2">
          <Card title="Projects" action={<Link href="/projects" className="text-xs text-cyan-300 hover:underline">Set a repository →</Link>}>
            <ul className="divide-y divide-white/5">
              {d?.projects.map((p) => (
                <li key={p.key} className="flex items-center gap-3 py-2 text-sm">
                  <div className="min-w-0 flex-1">
                    <div className="text-slate-100">{p.name}</div>
                    <div className="truncate font-mono text-[11px] text-slate-500">
                      {p.kind === "connected" ? "connected business (no code repository here)" : p.repo ? `${p.repo} · base ${p.default_branch}` : "no repository"}
                    </div>
                  </div>
                  {p.repo && (
                    <a href={`https://github.com/${p.repo}`} target="_blank" rel="noreferrer" className="text-xs text-cyan-300 hover:underline">open ↗</a>
                  )}
                  <span className="w-8 text-right tabular-nums text-slate-400" title="pull requests">{p.pull_requests}</span>
                </li>
              ))}
            </ul>
          </Card>

          <Card title="Rules the code enforces">
            <ul className="list-disc space-y-1 pl-4 text-xs text-slate-400">
              <li>The agent never runs git itself. The system clones, commits and pushes for it.</li>
              <li>Only <code className="font-mono">agent/req-&lt;request&gt;-&lt;step&gt;</code> branches are pushed. Nothing can push to or merge into the default branch.</li>
              <li>Pull requests are opened as <b>drafts</b>. Merging is always your decision on GitHub.</li>
              <li>A workspace with leftover changes or unknown files is refused. Pull request text goes through secret redaction.</li>
              <li>The agent&apos;s code is tested in an isolated container with no network before QA sees it.</li>
            </ul>
          </Card>
        </div>
      </div>
    </>
  );
}

function PullRequest({ p }: { p: AgentPullRequest }) {
  const qa = p.qa?.verdict;
  const href = p.url.startsWith("https://github.com/") ? p.url : undefined; // never a link to anything else
  return (
    <li className="rounded-xl border border-white/5 bg-white/[0.02] p-3">
      <div className="flex flex-wrap items-center gap-2">
        <a href={href} target="_blank" rel="noreferrer" className="min-w-0 flex-1 truncate text-sm font-medium text-white hover:text-cyan-200">
          {p.request ? `#${p.request.id} · ${p.request.title}` : p.step.title}
        </a>
        <span className={cx("rounded-full border px-2 py-0.5 text-xs",
          qa === "PASS" ? "border-emerald-400/30 text-emerald-300" : qa === "FAIL" ? "border-rose-400/30 text-rose-300" : "border-white/10 text-slate-400")}>
          QA {qa ?? (p.qa ? "pending" : "none")}{p.qa && p.qa.round > 1 ? ` · round ${p.qa.round}` : ""}
        </span>
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-500">
        <span className="font-mono">{p.branch} → {p.base ?? "?"}</span>
        <span>{p.project}</span>
        <span>step: {p.step.title}</span>
        {p.created_at && <span>{timeAgo(p.created_at)}</span>}
      </div>
      {p.qa?.summary && qa === "FAIL" && <p className="mt-1.5 line-clamp-2 text-xs text-rose-200/80">{p.qa.summary}</p>}
      <div className="mt-2 flex items-center gap-3 text-xs">
        {p.request && <StatusBadge status={p.request.status} />}
        {href ? <a href={href} target="_blank" rel="noreferrer" className="text-cyan-300 hover:underline">Review on GitHub ↗</a> : <span className="text-slate-500">{p.url}</span>}
        {p.request && <Link href={`/workflow?open=${p.request.id}`} className="text-cyan-300 hover:underline">Workflow →</Link>}
      </div>
    </li>
  );
}

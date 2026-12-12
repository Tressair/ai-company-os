export interface Agent {
  id: number;
  key: string;
  name: string;
  role: string;
  department: string;
  model_provider: string;
  model_id: string;
  permissions: Record<string, unknown>;
  status: string;
}

export interface Project {
  id: number;
  key: string;
  name: string;
  kind: string;
  status: string;
  description: string;
  repo: string | null;
  default_branch: string;
}

export interface Task {
  id: number;
  project_id: number;
  parent_id: number | null;
  root_id: number | null;
  step_key: string;
  title: string;
  description: string;
  assignee_key: string | null;
  status: string;
  kind: string;
  round: number;
  priority: number;
  depends_on: string[];
  action: Record<string, unknown> | null;
  attempts: number;
  result_summary: string;
  created_at: string;
}

export interface Message {
  id: number;
  task_id: number;
  from_agent: string;
  to_agent: string | null;
  type: string;
  body: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface Approval {
  id: number;
  task_id: number;
  requested_by: string;
  action_type: string;
  risk: string;
  details: Record<string, unknown>;
  status: string;
  decided_by: string | null;
  decided_at: string | null;
  note: string;
  created_at: string;
  expires_at: string;
}

export interface TaskDetail extends Task {
  messages: Message[];
  subtasks: Task[];
  approvals: Approval[];
}

export interface SystemEscalation {
  id: number;
  action: string;
  target: string;
  details: Record<string, unknown>;
  created_at: string;
  acknowledged: boolean;
}

export interface AuditEvent {
  id: number;
  ts: string;
  actor: string;
  action: string;
  target: string;
  details: Record<string, unknown>;
}

export interface Caps {
  monthly_usd: number;
  daily_usd: number;
  per_request_usd: number;
}

export interface BudgetSummary {
  caps: Caps;
  spent_month_usd: number;
  spent_today_usd: number;
  month_by_agent: { agent: string; provider: string; model: string; calls: number; cost_usd: number }[];
  model_mode: string;
  live_providers: string[];
}

export interface SystemState {
  pause: { paused: boolean; reason?: string; by?: string | null; since?: string | null };
  model_mode: string;
  live_providers: string[];
  background_runs: boolean;
  run_mode?: "thread" | "queue";
  runner: { running: number | null; queued: number[] };
}

export interface OpsJob {
  id: number;
  kind: string;
  state: "queued" | "leased" | "succeeded" | "failed" | "cancelled";
  payload: Record<string, unknown>;
  attempts: number;
  max_attempts: number;
  due_at: string | null;
  lease_owner: string | null;
  lease_expires_at: string | null;
  last_error: string | null;
  result: Record<string, unknown> | null;
  created_at: string | null;
  finished_at: string | null;
}

export interface OpsSchedule {
  key: string;
  kind: string;
  cron: string;
  tz: string;
  enabled: boolean;
  missed_run_policy: string;
  last_run_at: string | null;
  next_run_at: string | null;
}

export interface OpsStatus {
  run_mode: "thread" | "queue";
  pause: SystemState["pause"];
  queue_installed: boolean;
  checked_at: string;
  note?: string;
  queue?: Record<string, number>;
  health?: { ok: boolean; paused: boolean; alerts: Record<string, unknown>[]; workers: Record<string, number>; gone?: string[] };
  workers?: { id: string; last_seen: string | null; seconds_ago: number | null }[];
  schedules?: OpsSchedule[];
  jobs?: OpsJob[];
  agents?: OpsAgent[];
  event_rules?: EventRule[];
  backups?: OpsBackups;
  integrations?: OpsIntegrations;
  history?: OpsHistory;
}

// Milestone 6 phase 6.4: health history written by the watchdog every 5 minutes
export interface OpsHistory {
  error?: string;
  samples_24h?: number;
  samples_7d?: number;
  uptime_24h?: Record<string, number | null>;
  uptime_7d?: Record<string, number | null>;
  down_24h?: { t: string; down: string[] }[];
  disk?: { free_gb?: number; total_gb?: number; low?: boolean; error?: string };
  logs?: { name: string; mb: number }[];
  repairs?: { at: string | null; action: string; component: string | null; reason: string | null }[];
  alerts: Record<string, unknown>[];
}

// Milestone 6 phase 6.3: free integration checks run by the watchdog every 30 minutes
export interface OpsIntegrations {
  error?: string;
  checked_at: string | null;
  results: { name: string; ok: boolean | null; detail: string; failing_since?: string }[];
  alerts: Record<string, unknown>[];
  fixes?: Record<string, string>;
}

// Milestone 6 phase 6.1: nightly backups and the monthly restore test (GET /ops "backups")
export interface OpsBackups {
  error?: string;
  backups?: { state: "ok" | "stale" | "missing" | "too_small"; count: number; newest: string | null; at: string | null; age_hours: number | null; size_bytes: number | null };
  restore_test?: { ok: boolean; at: string; file: string; seconds?: number; problems?: string[]; tables?: number; tables_restored?: number; revision?: string; last_pass_at?: string | null; source?: string } | null;
  restore_test_due?: boolean;
  offsite?: { state: "off" | "ok" | "behind" | "unreachable"; directory?: string; copies?: number; newest?: string | null; at?: string | null; missing?: string };
  alerts: Record<string, unknown>[];
}

export interface EventRule {
  type: string;
  job_kind: string;
  description: string;
  enabled: boolean;
  changed_by: string | null;
}

export interface OpsAgent {
  key: string;
  name: string;
  status: string;
  model_provider: string;
  actions: string[];
  paused: boolean;
  pause: { reason: string; since: string; by: string } | null;
  model_id?: string;
  routes?: Record<string, { provider: string; model_id: string }>;
}

export interface Analytics {
  generated_at: string;
  window_days: number;
  agents: { total: number; active: number; busy: number };
  requests: { by_status: Record<string, number>; total: number };
  tasks: { by_status: Record<string, number>; completed: number; pending: number; failed: number };
  approvals_pending: number;
  qa: { pass: number; fail: number };
  execution_seconds: { count: number; avg: number | null; max: number | null };
  failures: Record<string, number>;
  api_usage: {
    calls: number;
    by_provider: { provider: string; calls: number; input_tokens: number; output_tokens: number; cost_usd: number }[];
    by_agent?: { agent: string; calls: number; cost_usd: number }[];
    by_model?: ModelUsageRow[];
  };
  routing?: {
    routed: number;
    by_route: Record<string, number>;
    by_reason: Record<string, number>;
    recent: { at: string; agent: string; route: string; model: string; reason: string; call?: string }[];
  };
  costs: { spent_today_usd: number; spent_month_usd: number; caps: Caps; estimated: boolean };
  knowledge: {
    by_kind: Record<string, number>;
    by_status: Record<string, number>;
    updated_in_window: number;
    proposals_pending?: number;
  };
  system: {
    api_started_at: string;
    uptime_seconds: number;
    database: string;
    paused: boolean;
    runner: { running: number | null; queued: number[] };
  };
  daily: { day: string; requests: number; steps_done: number; steps_failed: number; cost_usd: number; calls: number }[];
}

export interface Claim {
  text: string;
  label: string; // verified | assumption
  source?: string;
  date?: string;
  note?: string;
}

export interface SearchHit {
  doc_id: number;
  title: string;
  kind: string;
  status: string;
  heading: string;
  text: string;
  score: number;
  match: string; // exact | semantic | keyword
  matched: string[];
  anchor: string;
  label: string; // VERIFIED | ASSUMPTION
  source: string;
  claims: Claim[];
}

export interface KnowledgeDoc {
  id: number;
  scope: string;
  project_id: number | null;
  title: string;
  body: string;
  tags: string[];
  version: number;
  updated_at: string;
  kind: string;
  status: string;
  verified_by: string | null;
  source_path: string | null;
}

export interface BrainStatus {
  docs: number;
  chunks: number;
  embedded_chunks: number;
  by_status: Record<string, number>;
  by_kind: Record<string, number>;
  index_model: string | null;
  index_updated: string | null;
  current_model: string | null;
  semantic: boolean;
  reindex_needed: boolean;
  last_sync: { at: string; ok: boolean; details: Record<string, unknown> } | null;
}

export interface SyncResult {
  added: string[];
  updated: string[];
  renamed: [string, string][];
  removed: string[];
  unchanged: number;
  refused: string[];
  errors: { path: string; error: string }[];
  error?: string;
  index_kept?: boolean;
}

export interface WorkflowNode {
  id: string;
  type: string; // director | work | review | founder
  label: string;
  agent: string | null;
  status: string;
  round?: number;
  attempts?: number;
  summary?: string;
  task_id?: number;
  action?: string | null;
  pending_approvals?: number;
  started_at?: string | null;
  finished_at?: string | null;
  events?: number;
}

export interface WorkflowGraph {
  root: { id: number; title: string; status: string; project_id: number; created_at: string; summary: string };
  nodes: WorkflowNode[];
  edges: { source: string; target: string; kind: string }[];
  events: { id: number; ts: string; actor: string; action: string; step: string | null; details: Record<string, unknown> }[];
}

export interface ObsidianView {
  vault: { name: string; exists: boolean; notes: number; folders: { name: string; notes: number }[] };
  pending_sync: { new: string[]; new_count: number; edited_since_sync: number; missing: number };
  index: BrainStatus;
  proposals_pending: number;
  recent: { id: number; title: string; kind: string; status: string; path: string; verified_by: string | null; updated_at: string | null }[];
  syncs: { id: number; at: string; ok: boolean; actor: string; details: Record<string, unknown> }[];
}

export interface AgentPullRequest {
  url: string;
  created_at: string | null;
  branch: string;
  base: string | null;
  project: string | null;
  request: { id: number; title: string; status: string } | null;
  step: { id: number; key: string; title: string; status: string; round: number };
  qa: { task_id: number; status: string; round: number; verdict: "PASS" | "FAIL" | null; summary: string } | null;
}

export interface GithubView {
  tools: { git: boolean; gh: boolean; token?: boolean };
  projects: { key: string; name: string; kind: string; repo: string | null; default_branch: string; pull_requests: number }[];
  pull_requests: AgentPullRequest[];
}

export interface ToolsView {
  model_mode: string;
  integrations: { name: string; kind: string; status: string; secret_ref: string | null; key_set: boolean | null; config: Record<string, unknown>; state: string }[];
  agents: { key: string; name: string; status: string; provider: string; model: string; tool: string; state: string; actions: { name: string; risk: string }[] }[];
  checks: { claude_code_installed: boolean; test_runner: boolean; embeddings: boolean; background_runs: boolean };
  mcp_servers: unknown[];
  checked_at: string;
}

export interface PlanStep {
  key: string;
  agent: string | null;
  title: string;
  description: string;
  depends_on: string[];
  kind: "work" | "review" | string;
  reviews: string | null;
  action: { type: string } | null;
  status: string;
  task_id: number;
  locked: boolean;
  locked_reason: string | null;
}

export interface Plan {
  root_id: number;
  status: string;
  editable: boolean;
  running_now: boolean;
  steps: PlanStep[];
  changes: { added: string[]; removed: string[]; changed: string[] } | null;
  /** Start sends this back: a yes counts only for the revision shown (Founder-to-Execution Bridge). */
  plan_revision: number;
  plan_digest: string;
}

export interface ModelUsageRow {
  provider: string;
  model: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: number;
  agents: string[];
}

export type MemoryBucket = "written" | "proposed" | "approved" | "rejected" | "changed" | "synced" | "failed";

export interface MemoryActivity {
  generated_at: string;
  window_days: number;
  totals: Record<MemoryBucket, number>;
  by_action: Record<string, number>;
  proposals_pending: number;
  daily: ({ day: string } & Record<MemoryBucket, number>)[];
  recent: { id: number; at: string; actor: string; action: string; bucket: MemoryBucket; target: string; summary: string }[];
}

export interface ModelRoute { provider: string; model_id: string }

export interface AgentRoutes {
  routes: Partial<Record<"cheap" | "private", ModelRoute>>;
  decisions: { at: string; route?: string; provider?: string; model_id?: string; reason?: string; call?: string }[];
}

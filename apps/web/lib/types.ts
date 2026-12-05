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
  runner: { running: number | null; queued: number[] };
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
  };
  costs: { spent_today_usd: number; spent_month_usd: number; caps: Caps; estimated: boolean };
  knowledge: { by_kind: Record<string, number>; by_status: Record<string, number>; updated_in_window: number };
  system: {
    api_started_at: string;
    uptime_seconds: number;
    database: string;
    paused: boolean;
    runner: { running: number | null; queued: number[] };
  };
  daily: { day: string; requests: number; steps_done: number; steps_failed: number; cost_usd: number; calls: number }[];
}

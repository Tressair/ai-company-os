export class ApiError extends Error {
  status: number;
  body?: unknown;

  // Plain fields, not constructor parameter properties, so Node can run the tests by stripping types only.
  constructor(status: number, message: string, body?: unknown) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

type Init = Omit<RequestInit, "body"> & { json?: unknown };

/** Calls the Core API through the dashboard's /api proxy. The sign-in cookie rides along. */
export async function api<T = unknown>(path: string, init: Init = {}): Promise<T> {
  const { json, headers, ...rest } = init;
  const res = await fetch(`/api${path}`, {
    ...rest,
    credentials: "same-origin",
    cache: "no-store",
    headers: { ...(json !== undefined ? { "Content-Type": "application/json" } : {}), ...headers },
    body: json !== undefined ? JSON.stringify(json) : undefined,
  });
  if (res.status === 401 && typeof window !== "undefined" && !window.location.pathname.startsWith("/login")) {
    window.location.href = "/login";
  }
  if (!res.ok) {
    let msg = res.statusText || `HTTP ${res.status}`;
    let body: unknown;
    try {
      body = await res.json();
      const d = (body as { detail?: unknown })?.detail;
      msg = typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg ?? String(x)).join("; ") : msg;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg, body);
  }
  return (await res.json()) as T;
}

/** Backend timestamps may come without a zone (SQLite): they are UTC. */
export function toDate(ts: string): Date {
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(ts) ? ts : `${ts}Z`);
}

export function timeAgo(ts: string): string {
  const s = Math.max(0, (Date.now() - toDate(ts).getTime()) / 1000);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export function usd(n: number | null | undefined, digits = 2): string {
  return `$${(n ?? 0).toFixed(digits)}`;
}

export function duration(seconds: number | null | undefined): string {
  if (seconds == null) return "—";
  if (seconds < 90) return `${Math.round(seconds)} s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
  return `${(seconds / 3600).toFixed(1)} h`;
}

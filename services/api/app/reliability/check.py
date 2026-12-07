"""The checker: reads a finished run folder plus the test database and prints PASS or FAIL for every
criterion in docs/RELIABILITY_TEST_24H.md section 5. Writes <run folder>/report.md. Exit code 0 = all
passed, 1 = at least one FAIL, 2 = the check could not run.

The evaluation functions are pure (data in, list of problems out) so they are unit-tested on their own.
"""
from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import create_engine, text

from ..job_scheduler.cron import Cron

UTC = timezone.utc
SCHEDULER_GRACE_S = 120   # Scheduler(grace_s=120): an occurrence older than this at a tick is "missed"


@dataclass
class Result:
    id: str
    title: str
    ok: bool
    detail: str = ""
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Window:
    name: str
    start: datetime
    end: datetime

    def contains(self, t: datetime, before_s: float = 0, after_s: float = 0) -> bool:
        return self.start - timedelta(seconds=before_s) <= t <= self.end + timedelta(seconds=after_s)


def ts(s: str | datetime) -> datetime:
    d = s if isinstance(s, datetime) else datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------- fault windows ----------

def fault_windows(faults: list[dict]) -> list[Window]:
    """Pair every fault's start with its end. A fault without an end lasts until the end of the run."""
    out: list[Window] = []
    open_: dict[str, list[dict]] = {}
    last = max((ts(f["at"]) for f in faults), default=datetime.now(UTC))
    for f in faults:
        name, phase = f["fault"], f["phase"]
        if name in ("start", "drain", "approvals"):
            continue
        if phase == "start":
            open_.setdefault(name, []).append(f)
        elif phase == "end" and open_.get(name):
            s = open_[name].pop(0)
            out.append(Window(name, ts(s["at"]), ts(f["at"])))
    for name, starts in open_.items():
        for s in starts:
            out.append(Window(name, ts(s["at"]), last))
    return sorted(out, key=lambda w: w.start)


def merge_windows(windows: Iterable[Window]) -> list[Window]:
    """Overlapping windows become one (a scheduler that is down and paused at once has one gap)."""
    out: list[Window] = []
    for w in sorted(windows, key=lambda w: w.start):
        if out and w.start <= out[-1].end:
            last = out[-1]
            out[-1] = Window(f"{last.name}+{w.name}", last.start, max(last.end, w.end))
        else:
            out.append(w)
    return out


def in_any(t: datetime, windows: Iterable[Window], before_s: float = 0, after_s: float = 0) -> bool:
    return any(w.contains(t, before_s, after_s) for w in windows)


# ---------- scheduler ----------

def check_schedule(cron: str, tz: str, policy: str, jobs: list[dict], skipped_events: list[datetime],
                   gaps: list[Window], start: datetime, end: datetime, tick_s: float) -> list[str]:
    """jobs: [{"occurrence": datetime, "catch_up": bool}] for this schedule. gaps: when the scheduler was down
    or paused. Every occurrence clearly outside a gap needs exactly one job; every gap that clearly missed an
    occurrence needs one catch-up job (run_once) or a missed_skipped event and no job (skip)."""
    problems: list[str] = []
    tol = SCHEDULER_GRACE_S + tick_s + 60
    gaps = merge_windows(gaps)
    # Each catch-up job belongs to exactly one gap: the first one to end at or after its occurrence (the
    # scheduler writes a catch-up on its first tick after the gap, for an occurrence inside the gap). Matching
    # with a tolerance on both sides instead let a gap claim the catch-up of the next gap a minute later.
    owned: dict[int, list[dict]] = {}
    for j in jobs:
        if not j["catch_up"]:
            continue
        cands = [i for i, g in enumerate(gaps) if g.start - timedelta(seconds=tol) <= j["occurrence"]
                 <= g.end + timedelta(seconds=tick_s + 5)]
        if cands:
            owned.setdefault(min(cands, key=lambda i: gaps[i].end), []).append(j)
    by_occ: dict[datetime, list[dict]] = {}
    for j in jobs:
        by_occ.setdefault(j["occurrence"], []).append(j)
    occs = list(Cron.parse(cron).occurrences(tz, start, end))
    grid = set(occs)
    for o, js in by_occ.items():
        if len(js) > 1:
            problems.append(f"{len(js)} jobs for occurrence {o:%H:%M}")
        if start < o <= end and o not in grid:
            problems.append(f"job for {o:%H:%M}, which is not a cron time")
    for o in occs:
        if o < start + timedelta(seconds=tol) or o > end - timedelta(seconds=tol):
            continue  # too close to the start or end of the run to judge
        if in_any(o, gaps, before_s=tol, after_s=tol):
            continue
        if o not in by_occ:
            problems.append(f"no job for {o:%Y-%m-%d %H:%M} (scheduler was up and not paused)")
    for gi, g in enumerate(gaps):
        # The first tick after the gap runs at or after g.end - 5 s and truncates "now" to the minute; an
        # occurrence counts as missed only if it is more than the grace period older than that minute.
        # Anything less is enqueued late but on time (by design), so it must not be expected as a catch-up.
        first_tick = (g.end - timedelta(seconds=5)).replace(second=0, microsecond=0)
        clearly_missed = [o for o in occs if g.start + timedelta(seconds=tick_s) < o
                          and (first_tick - o).total_seconds() > SCHEDULER_GRACE_S]
        catch_ups = owned.get(gi, [])
        label = f"{g.name} {g.start:%H:%M}-{g.end:%H:%M}"
        if policy == "run_once":
            if clearly_missed and len(catch_ups) != 1:
                problems.append(f"{label}: {len(catch_ups)} catch-up jobs, expected exactly 1")
            if not clearly_missed and len(catch_ups) > 1:
                problems.append(f"{label}: {len(catch_ups)} catch-up jobs, expected at most 1")
        else:
            ran = [o for o in clearly_missed if o in by_occ]
            if ran:
                problems.append(f"{label}: {len(ran)} missed occurrences ran although the policy is skip")
            if clearly_missed and not any(g.end - timedelta(seconds=tick_s) <= e
                                          <= g.end + timedelta(seconds=tol + 300) for e in skipped_events):
                problems.append(f"{label}: no schedule.missed_skipped event after the gap")
    for j in jobs:
        if j["catch_up"] and not in_any(j["occurrence"], gaps, before_s=tol, after_s=tol):
            problems.append(f"catch-up job for {j['occurrence']:%H:%M} without a gap")
    return problems


# ---------- health ----------

def check_alerts(health: list[dict], windows: list[Window], clear_s: float) -> list[str]:
    """Every alert must fall inside a fault window (plus the time it may take to clear)."""
    problems = []
    for h in health:
        if h.get("final"):
            continue
        at = ts(h["at"])
        for a in h.get("alerts") or []:
            if not in_any(at, windows, after_s=clear_s):
                problems.append(f"{at:%H:%M:%S} {a.get('code')} {a.get('worker', '')} outside any fault window")
        if h.get("exit") == 2:
            if not in_any(at, windows, after_s=clear_s):
                problems.append(f"{at:%H:%M:%S} health check could not run: {h.get('error')}")
    return problems


def stale_alert_seen(health: list[dict], worker: str, start: datetime, end: datetime) -> bool:
    return any(start <= ts(h["at"]) <= end and any(a.get("code") == "worker.stale" and a.get("worker") == worker
                                                    for a in h.get("alerts") or [])
               for h in health)


# ---------- memory ----------

def rss_growth(samples: list[dict], proc: str, warmup: int = 5, warm_events: list[datetime] | None = None,
               warm_s: float = 60, step_events: list[datetime] | None = None,
               step_s: float = 300) -> tuple[float, int]:
    """Largest growth (MB) within one continuous run of the process (a restart begins a new run) and how many
    samples that run had. Runs shorter than 4 x warmup samples are not judged.

    warm_events (for workers: when requests were submitted): a worker loads the agent code with its first
    request, a one-off jump of about 200 MB. A run's baseline therefore starts warm_s after the first event
    that falls inside the run; a run with no such event is judged from its start as before.

    step_events (for workers: when brain.sync jobs were enqueued): the nightly brain sync loads its own code
    once, a one-off jump of about 160 MB (full run 2026-12-07 02:15 UTC: 257 -> 420 MB, then flat). Each such
    event splits the run: the part before it and the part from step_s after it are judged on their own."""
    runs: list[list[tuple[datetime | None, float]]] = []
    pid = None
    for s in samples:
        if s.get("type") != "sample":
            continue
        p = (s.get("pids") or {}).get(proc)
        r = (s.get("rss_mb") or {}).get(proc)
        if p is None or r is None:
            pid = None
            continue
        if p != pid:
            runs.append([])
            pid = p
        runs[-1].append((ts(s["at"]) if s.get("at") else None, r))
    segments: list[list[tuple[datetime | None, float]]] = []
    for timed in runs:
        if timed[0][0] is None:
            segments.append(timed)
            continue
        t0, t1 = timed[0][0], timed[-1][0]
        if warm_events:
            first = min((e for e in warm_events if t0 <= e <= t1), default=None)
            if first is not None:
                timed = [x for x in timed if x[0] >= first + timedelta(seconds=warm_s)]
        for step in sorted(e for e in (step_events or []) if t0 <= e <= t1):
            segments.append([x for x in timed if x[0] < step])
            timed = [x for x in timed if x[0] >= step + timedelta(seconds=step_s)]
        segments.append(timed)
    worst, n = None, 0
    for timed in segments:
        run = [r for _, r in timed]
        if len(run) < 4 * warmup:
            continue
        head = statistics.median(run[warmup:2 * warmup])
        tail = statistics.median(run[-warmup:])
        if worst is None or tail - head > worst or (tail - head == worst and len(run) > n):
            worst, n = tail - head, len(run)
    return round(max(worst or 0.0, 0.0), 1), n


# ---------- logs ----------

_LOG_TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def tracebacks(log_text: str, utc_offset_s: int) -> list[datetime]:
    """Time (UTC) of every traceback in a log; the time is taken from the last timestamped line before it."""
    out, last = [], None
    for line in log_text.splitlines():
        m = _LOG_TS.match(line)
        if m:
            last = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC) - timedelta(
                seconds=utc_offset_s)
        if line.startswith("Traceback (most recent call last)"):
            out.append(last)
    return out


# ---------- the whole check ----------

def check(out: Path, database_url: str) -> int:
    from .driver import check_safe
    check_safe(database_url)
    try:
        results = evaluate(out, database_url)
    except Exception as e:
        print(f"check could not run: {type(e).__name__}: {e}")
        return 2
    lines = [f"# Reliability test report: {out.name}", ""]
    meta = json.loads((out / "run.json").read_text())
    lines += [f"Profile **{meta['profile']['name']}**, {meta.get('start')} to {meta.get('end')}."
              + (f" **Aborted:** {meta['aborted']}." if meta.get("aborted") else ""), "",
              "| | Criterion | Result | Detail |", "|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r.id} | {r.title} | {'PASS' if r.ok else '**FAIL**'} | {r.detail} |")
    for r in results:
        if r.problems:
            lines += ["", f"## {r.id} problems", *[f"- {p}" for p in r.problems[:50]]]
            if len(r.problems) > 50:
                lines.append(f"- ... and {len(r.problems) - 50} more")
    passed = all(r.ok for r in results) and not meta.get("aborted")
    lines += ["", f"**Overall: {'PASS' if passed else 'FAIL'}** ({sum(r.ok for r in results)}/{len(results)})"]
    report = "\n".join(lines) + "\n"
    (out / "report.md").write_text(report, encoding="utf-8")
    print(report)
    return 0 if passed else 1


def evaluate(out: Path, database_url: str) -> list[Result]:
    from .profiles import PROFILES, VARIANTS
    meta = json.loads((out / "run.json").read_text())
    prof = PROFILES[meta["profile"]["name"]]
    ledger = read_jsonl(out / "ledger.jsonl")
    faults = read_jsonl(out / "faults.jsonl")
    samples = read_jsonl(out / "samples.jsonl")
    health = [s for s in samples if s.get("type") == "health"]
    plain = [s for s in samples if s.get("type") == "sample"]
    windows = fault_windows(faults)
    t0 = ts(meta["start"])
    run_end = next((ts(f["at"]) for f in faults if f["fault"] == "drain" and f["phase"] == "start"),
                   ts(meta.get("end") or datetime.now(UTC)))
    end = ts(meta.get("end") or datetime.now(UTC))
    eng = create_engine(database_url)
    R: list[Result] = []

    with eng.connect() as db:
        q = lambda sql, **kw: db.execute(text(sql), kw).mappings().all()  # noqa: E731
        jobs = q("SELECT id, kind, idempotency_key, payload, state, attempts, max_attempts, due_at, "
                 "lease_expires_at, last_error, created_at FROM jobs ORDER BY id")
        roots = {r["id"]: r for r in q("SELECT id, status, description FROM tasks WHERE kind = 'root'")}
        now = db.execute(text("SELECT now()")).scalar()

        # ---- Q1 no lost jobs
        bad = [f"job {j['id']} ({j['kind']}) still {j['state']}" for j in jobs
               if (j["state"] == "leased") or (j["state"] == "queued" and ts(j["due_at"]) <= now)]
        R.append(Result("Q1", "No lost jobs", not bad, f"{len(jobs)} jobs", bad))

        # ---- Q2 no duplicates
        dup_keys = q("SELECT idempotency_key, count(*) n FROM jobs GROUP BY 1 HAVING count(*) > 1")
        overdone = q("SELECT t.id, t.round, count(a.id) n FROM tasks t JOIN audit_log a "
                     "ON a.target = 'task:' || t.id AND a.action = 'task.completed' "
                     "GROUP BY t.id, t.round HAVING count(a.id) > t.round")
        probs = [f"key {d['idempotency_key']} has {d['n']} jobs" for d in dup_keys] + \
                [f"task {o['id']} completed {o['n']} times in {o['round']} round(s)" for o in overdone]
        R.append(Result("Q2", "No duplicate jobs or step results", not probs, "", probs))

        # ---- Q3 every request ends as expected
        reqs = [x for x in ledger if x["type"] == "request"]
        decisions = {x["root_id"]: x["decision"] for x in ledger if x["type"] == "decision"}
        pending_roots = {r["root_id"] for r in q(
            "SELECT t.root_id FROM approvals a JOIN tasks t ON t.id = a.task_id "
            "WHERE a.status = 'pending' AND a.action_type <> 'escalation'")}
        probs = []
        for x in reqs:
            rid = x["root_id"]
            root = roots.get(rid)
            if root is None:
                probs.append(f"request {rid} ({x['variant']}) missing")
                continue
            want = x["expect_root"]
            if want == "approval":
                d = decisions.get(rid)
                want = {"approve": "review", "reject": "blocked", None: "awaiting approval"}[d]
                ok = (root["status"] == want) if d else (rid in pending_roots)
            else:
                ok = root["status"] == want
            if not ok:
                probs.append(f"request {rid} ({x['variant']}): {root['status']}, expected {want}")
        fails = [x for x in ledger if x["type"] in ("submit_failed", "decision_failed")]
        probs += [f"{x['type']} at {x['at']}: {x.get('error')}" for x in fails]
        R.append(Result("Q3", "Every request ends as its variant expects", not probs,
                        f"{len(reqs)} requests, {len(decisions)} decisions", probs))

        # ---- Q4 pickup latency (outside faults and pauses)
        first_job = {}
        for j in jobs:
            rid = (j["payload"] or {}).get("root_id")
            if j["kind"] == "request.run" and rid not in first_job:
                first_job[rid] = j
        planned = {int(r["target"].split(":")[1]): ts(r["ts"]) for r in q(
            "SELECT target, min(ts) ts FROM audit_log WHERE action = 'task.planned' GROUP BY target")}
        lat = []
        for rid, j in first_job.items():
            created = ts(j["created_at"])
            if rid in planned and not in_any(created, windows, before_s=prof.poll_s, after_s=prof.alert_clear_s):
                lat.append((planned[rid] - created).total_seconds())
        p95 = sorted(lat)[max(0, int(len(lat) * 0.95) - 1)] if lat else None
        R.append(Result("Q4", f"Pickup p95 under {prof.pickup_p95_s} s", p95 is not None and p95 <= prof.pickup_p95_s,
                        f"p95 {p95:.1f} s over {len(lat)} requests" if p95 is not None else "no data"))

        # ---- S1-S3 schedules
        gaps = [w for w in windows if w.name in ("kill_scheduler", "pause", "emergency_stop", "db_restart")]
        sched_start = next((ts(f["at"]) for f in faults if f["fault"] == "start"), t0)
        skipped = q("SELECT target, ts FROM audit_log WHERE action = 'schedule.missed_skipped'")
        for sid, s in zip(("S1", "S2"), prof.schedules):
            sj = [{"occurrence": ts(j["payload"]["occurrence"]), "catch_up": bool(j["payload"].get("catch_up"))}
                  for j in jobs if (j["payload"] or {}).get("schedule_key") == s.key]
            ev = [ts(e["ts"]) for e in skipped if e["target"] == s.key]
            probs = check_schedule(s.cron, "Europe/Rome", s.policy, sj, ev, gaps, sched_start, run_end,
                                   prof.scheduler_interval_s)
            R.append(Result(sid, f"Schedule {s.key} ({s.policy})", not probs and bool(sj),
                            f"{len(sj)} jobs, {sum(j['catch_up'] for j in sj)} catch-up", probs))
        extra = [w for w in windows if w.name == "start_extra"]
        R.append(Result("S3", "Second scheduler and worker add no duplicates",
                        bool(extra) and not dup_keys, f"{len(extra)} window(s); duplicates checked in Q2/S1/S2"))
        if prof.brain_sync:
            bs = [j for j in jobs if j["kind"] == "brain.sync"]
            occ = list(Cron.parse("15 3 * * *").occurrences("Europe/Rome", sched_start, run_end))
            ok = len(bs) == len(occ) and all(j["state"] == "succeeded" for j in bs)
            R.append(Result("S4", "brain-sync-nightly ran once and succeeded", ok,
                            f"{len(bs)} jobs for {len(occ)} occurrence(s): {[j['state'] for j in bs]}"))

        # ---- R1/R2 worker kills
        kills = [f for f in faults if f["fault"] == "kill_worker" and f["phase"] == "start"]
        probs, detail = [], []
        for k in kills:
            at, rid = ts(k["at"]), k.get("root")
            restart = next((ts(f["at"]) for f in faults if f["fault"] == "kill_worker" and f["phase"] == "end"
                            and ts(f["at"]) >= at), at)
            if rid is not None and not k.get("idle"):
                starts = q("SELECT a.ts, a.target FROM audit_log a WHERE a.action = 'task.started' "
                           "AND a.details->>'root' = :r ORDER BY a.ts", r=str(rid))
                after = [ts(s["ts"]) for s in starts if ts(s["ts"]) > at]
                bound = max(prof.lease_s, (restart - at).total_seconds()) + 2 * prof.poll_s + 60
                took = (after[0] - at).total_seconds() if after else None
                detail.append(f"root {rid}: resumed after {took:.0f} s" if took is not None else f"root {rid}: never")
                if took is None or took > bound:
                    probs.append(f"R1 root {rid}: resumed after {took} s, limit {bound:.0f} s")
                done_before = q("SELECT a.target FROM audit_log a WHERE a.action = 'task.completed' "
                                "AND a.ts < :at AND a.target IN (SELECT 'task:' || id FROM tasks WHERE root_id = :r)",
                                at=at, r=rid)
                for d in done_before:
                    again = [s for s in starts if s["target"] == d["target"] and ts(s["ts"]) > at]
                    if again:
                        probs.append(f"R2 root {rid}: {d['target']} finished before the kill but ran again")
                if roots.get(rid, {}).get("status") != "review":
                    probs.append(f"R1 root {rid} ended {roots.get(rid, {}).get('status')}, expected review")
            else:
                beat_back = any(ts(s["at"]) > restart and (s.get("workers") or {}).get(k["worker"]) is not None
                                and (s["workers"][k["worker"]] or 99999) < 3 * prof.poll_s + 10 for s in plain)
                detail.append(f"idle kill: heartbeat back {'yes' if beat_back else 'no'}")
                if not beat_back:
                    probs.append(f"R1 idle kill at {at:%H:%M}: worker heartbeat never came back")
        R.append(Result("R1/R2", "Killed workers recover; finished steps never rerun",
                        bool(kills) and not probs, "; ".join(detail), probs))

        # ---- R3 retries
        by_root_variant = {x["root_id"]: x["variant"] for x in reqs}
        probs = []
        for j in jobs:
            if j["attempts"] > j["max_attempts"]:
                probs.append(f"job {j['id']}: {j['attempts']} attempts > max {j['max_attempts']}")
            rid = (j["payload"] or {}).get("root_id")
            if by_root_variant.get(rid) in ("permanent-error", "payment") and first_job.get(rid, {}).get("id") == j["id"]:
                if j["state"] != "failed" or j["attempts"] != 1:
                    if not in_any(ts(j["created_at"]), windows, after_s=prof.alert_clear_s):
                        probs.append(f"job {j['id']} ({by_root_variant[rid]}): {j['state']} after {j['attempts']} "
                                     "attempts, expected failed after 1")
        crashed = q("SELECT count(*) n FROM audit_log WHERE action = 'run.crashed'")[0]["n"]
        R.append(Result("R3", "Non-retryable failures do not retry; retries stay within limits", not probs,
                        f"{crashed} crash(es) recorded", probs))

        # ---- R4 nothing left behind
        locks = q("SELECT key FROM settings WHERE key LIKE 'worker.request_lock:%'")
        res = q("SELECT count(*) n FROM model_usage WHERE provider = 'reservation'")[0]["n"]
        stuck = q("SELECT id FROM tasks WHERE status = 'in_progress' AND kind <> 'root'")
        probs = [f"request lock {x['key']} still held" for x in locks] + \
                ([f"{res} budget reservation(s) left"] if res else []) + \
                [f"task {x['id']} stuck in_progress" for x in stuck]
        R.append(Result("R4", "No locks, reservations or half-done steps left", not probs, "", probs))

        # ---- C1 spend
        usage = q("SELECT provider, count(*) n, coalesce(sum(cost_usd), 0) c FROM model_usage GROUP BY provider")
        spend = sum(float(u["c"]) for u in usage)
        R.append(Result("C1", "$0 spend, no real provider calls", spend == 0 and not usage,
                        f"${spend:.4f}; providers {[u['provider'] for u in usage] or 'none'}"))

        # ---- C3 report.daily matches the database
        rep = q("SELECT ts, details FROM audit_log WHERE action = 'report.daily' ORDER BY ts DESC LIMIT 1")
        if rep:
            d, at = rep[0]["details"], ts(rep[0]["ts"])
            since = ts(d["since"])
            n_req = q("SELECT count(*) n FROM tasks WHERE kind = 'root' AND created_at >= :s AND created_at <= :t",
                      s=since, t=at)[0]["n"]
            n_pass = q("SELECT count(*) n FROM audit_log WHERE action = 'review.recorded' AND ts >= :s AND ts <= :t "
                       "AND details->>'verdict' = 'PASS'", s=since, t=at)[0]["n"]
            ok = d["requests"] == n_req and d["qa_passed"] == n_pass and d["spend_usd"] == 0
            R.append(Result("C3", "Last report.daily matches the database", ok,
                            f"report {d['requests']} requests / {d['qa_passed']} QA passes; "
                            f"database {n_req} / {n_pass}"))
        else:
            R.append(Result("C3", "Last report.daily matches the database", False, "no report.daily event"))

    # ---- R1 (alert part) / H1-H2 health
    probs = []
    for k in kills:
        at = ts(k["at"])
        restart = next((ts(f["at"]) for f in faults if f["fault"] == "kill_worker" and f["phase"] == "end"
                        and ts(f["at"]) >= at), at)
        if (restart - at).total_seconds() > _stale_limit(prof) and not stale_alert_seen(health, k["worker"], at, restart):
            probs.append(f"kill of {k['worker']} at {at:%H:%M}: no worker.stale alert before the restart")
    R.append(Result("H1", "Faults raise the alert they should", not probs and bool(kills), "", probs))
    probs = check_alerts(health, windows, prof.alert_clear_s)
    final = [h for h in health if h.get("final")]
    if not final or final[-1].get("exit") != 0:
        probs.append(f"final health check: exit {final[-1].get('exit') if final else 'missing'} "
                     f"{final[-1].get('alerts') if final else ''}")
    R.append(Result("H2", "No alert outside fault windows; healthy at the end", not probs,
                    f"{len(health)} health checks", probs))

    # ---- I1-I4 idle mode
    i0, i1 = t0 + timedelta(seconds=prof.idle[0]), t0 + timedelta(seconds=prof.idle[1])
    idle_s = [s for s in plain if i0 <= ts(s["at"]) < i1 and not in_any(ts(s["at"]), windows, after_s=prof.alert_clear_s)]
    ages = [v for s in idle_s for w, v in (s.get("workers") or {}).items() if w == "w1" and v is not None]
    beat_limit = max(30.0, 3 * prof.poll_s + 10)
    errs = [s for s in idle_s if s.get("error")]
    idle_h = [h for h in health if i0 <= ts(h["at"]) < i1 and not in_any(ts(h["at"]), windows, after_s=prof.alert_clear_s)]
    conns = [s["pg_connections"] for s in idle_s if s.get("pg_connections") is not None]
    probs = []
    if not ages:
        probs.append("no idle samples")
    elif max(ages) > beat_limit:
        probs.append(f"I1 worker heartbeat reached {max(ages)} s (limit {beat_limit:.0f} s)")
    probs += [f"I2 {h['at']} alerts {h.get('alerts')}" for h in idle_h if h.get("exit") != 0]
    probs += [f"I2 {s['at']} sample error {s['error']}" for s in errs]
    if conns and max(conns) - min(conns) > 3:
        probs.append(f"I3 database connections moved {min(conns)}-{max(conns)} while idle")
    R.append(Result("I1-I3", "Idle window: fresh heartbeats, no alerts, flat connections", not probs,
                    f"{len(idle_s)} samples, max heartbeat age {max(ages) if ages else '-'} s", probs))
    # I4 first request after the idle window
    with eng.connect() as db:
        after_idle = [x for x in ledger if x["type"] == "request" and ts(x["at"]) >= i1]
        if after_idle:
            rid = after_idle[0]["root_id"]
            row = db.execute(text("SELECT (SELECT min(ts) FROM audit_log WHERE action = 'task.planned' AND target = :t) "
                                  "- (SELECT min(created_at) FROM jobs WHERE payload->>'root_id' = :r)"),
                             {"t": f"task:{rid}", "r": str(rid)}).scalar()
            took = row.total_seconds() if row is not None else None
            R.append(Result("I4", f"First job after idle picked up within {prof.pickup_p95_s} s",
                            took is not None and took <= prof.pickup_p95_s, f"{took:.1f} s" if took is not None else "no data"))
        else:
            R.append(Result("I4", "First job after idle picked up quickly", False, "no request after the idle window"))
    eng.dispose()

    # ---- C2 memory and connections
    probs, det = [], []
    submitted = [ts(x["at"]) for x in ledger if x["type"] == "request"]
    brain_syncs = [ts(j["created_at"]) for j in jobs if j["kind"] == "brain.sync"]
    for proc in ("w1", "scheduler", "api"):
        w = proc.startswith("w")
        g, n = rss_growth(plain, proc, warm_events=submitted if w else None, step_events=brain_syncs if w else None)
        det.append(f"{proc} +{g} MB/{n} samples")
        if g > prof.rss_growth_mb:
            probs.append(f"{proc} memory grew {g} MB within one run (limit {prof.rss_growth_mb})")
    conns = [s["pg_connections"] for s in plain if s.get("pg_connections") is not None]
    if len(conns) > 10:
        base, last = statistics.median(conns[2:7]), statistics.median(conns[-3:])
        det.append(f"connections {base:.0f} -> {last:.0f}")
        if last - base > 3:
            probs.append(f"database connections grew from {base:.0f} to {last:.0f}")
    R.append(Result("C2", "Memory and connections stay flat", not probs, "; ".join(det), probs))

    # ---- C4 tracebacks only at deliberate faults
    off = int(meta.get("utc_offset_s", 0))
    hard = [w for w in windows if w.name in ("kill_worker", "restart_api", "kill_scheduler", "db_restart", "start_extra")]
    probs, total = [], 0
    for log in sorted((out / "logs").glob("*.log")):
        for t in tracebacks(log.read_text(encoding="utf-8", errors="replace"), off):
            total += 1
            if t is None or not in_any(t, hard, before_s=10, after_s=120):
                probs.append(f"{log.name}: traceback at {t:%H:%M:%S}" if t else f"{log.name}: traceback (no time)")
    R.append(Result("C4", "No tracebacks except at deliberate faults", not probs, f"{total} traceback(s) in logs", probs))
    return R


def _stale_limit(prof) -> float:
    args = list(prof.health_args)
    if "--worker-stale-s" in args:
        return float(args[args.index("--worker-stale-s") + 1])
    return 180.0

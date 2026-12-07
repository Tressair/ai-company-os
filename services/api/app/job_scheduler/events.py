"""Event-driven jobs (Milestone 5, phase 5.5): something happens -> one job, through the same queue.

The scheduler process runs an `EventWatcher` next to the cron schedules. Each tick it asks every
event source "what is new since you last looked?" and enqueues one job per event. The job's
idempotency key is `event:<source>:<event id>`, so two scheduler processes, or a restart in the middle
of a tick, can only ever produce one job per event (same rule as `occurrence_key` for schedules).

Sources (both ship DISABLED; the founder turns each one on, like schedules):
- `vault-changed` -> `brain.sync`: a note in the Company-Brain vault was added, changed, moved or deleted.
  It waits until the vault has been quiet for `quiet_s` seconds, so a burst of saves gives one sync.
- `pr-merged` -> `review.merged`: a new merge commit on the repository's default branch (read with
  `git fetch`, no token needed for a public repository). The review job is read-only and calls no model
  (app/worker_runtime/system_jobs.py).

Rules shared with the scheduler:
- global pause on -> nothing is enqueued and no source state moves, so the event is picked up after unpausing;
- a disabled source forgets its state; when it is turned on, its first look only takes a baseline
  (no back-fill of what happened while it was off);
- one broken source never stops the others (its error goes to the audit log as `event_source.failed`).
"""
from __future__ import annotations

import hashlib
import logging
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

from ..job_contract import Job, JobQueue, JobSpec

log = logging.getLogger("aico.events")

VAULT_CHANGED = "vault-changed"
PR_MERGED = "pr-merged"
REVIEW_MERGED = "review.merged"
MAX_EVENTS_PER_LOOK = 20   # a long outage must not flood the queue; the rest come on the next tick

EventSink = Callable[[str, str, dict[str, Any]], None]  # (action, target, details)


def event_key(source: str, event_id: str) -> str:
    """Idempotency key for one event: every scheduler that sees the same event produces the same key."""
    return f"event:{source}:{event_id}"


@dataclass(frozen=True)
class Event:
    event_id: str
    payload: dict[str, Any] = field(default_factory=dict)


class EventSource(Protocol):
    key: str    # stable name, e.g. "vault-changed"
    kind: str   # job kind it produces

    def look(self, state: dict[str, Any] | None, now: datetime) -> tuple[list[Event], dict[str, Any] | None]:
        """Return the new events and the state to keep. `state` None = first look: take a baseline only."""


class StateStore(Protocol):
    def get_state(self, source: str) -> dict[str, Any] | None: ...
    def set_state(self, source: str, state: dict[str, Any] | None) -> None: ...   # None deletes
    def enabled(self) -> dict[str, bool]: ...                                     # source -> on/off


@dataclass
class EventTickResult:
    at: datetime
    paused: bool = False
    enqueued: list[Job] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"at": self.at.isoformat(), "paused": self.paused,
                "enqueued": [{"id": j.id, "kind": j.kind, "key": j.idempotency_key} for j in self.enqueued],
                "errors": self.errors}


def _noop(action: str, target: str, details: dict[str, Any]) -> None:
    return None


class EventWatcher:
    def __init__(self, queue: JobQueue, sources: list[EventSource], store: StateStore,
                 is_paused: Callable[[], bool], events: EventSink = _noop):
        self.queue = queue
        self.sources = sources
        self.store = store
        self.is_paused = is_paused
        self.events = events

    def tick(self, now: datetime | None = None) -> EventTickResult:
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(second=0, microsecond=0)
        result = EventTickResult(at=now)
        if self.is_paused():
            result.paused = True
            return result
        enabled = self.store.enabled()
        for src in self.sources:
            if not enabled.get(src.key, False):
                if self.store.get_state(src.key) is not None:
                    self.store.set_state(src.key, None)  # turned on later -> fresh baseline, no back-fill
                continue
            try:
                self._one(src, now, result)
            except Exception as e:  # noqa: BLE001 - a broken source must not stop the others
                msg = f"{type(e).__name__}: {str(e)[:300]}"
                result.errors[src.key] = msg
                self.events("event_source.failed", f"event_source:{src.key}", {"error": msg})
                log.warning("event source %s failed: %s", src.key, msg)
        return result

    def _one(self, src: EventSource, now: datetime, result: EventTickResult) -> None:
        state = self.store.get_state(src.key)
        found, new_state = src.look(state, now)
        for ev in found[:MAX_EVENTS_PER_LOOK]:
            payload = dict(ev.payload)
            payload.update({"event_source": src.key, "event_id": ev.event_id, "seen_at": now.isoformat()})
            job = self.queue.enqueue(JobSpec(kind=src.kind, idempotency_key=event_key(src.key, ev.event_id),
                                             payload=payload, due_at=now))
            result.enqueued.append(job)
            self.events("event.enqueued", f"event_source:{src.key}",
                        {"job_id": job.id, "kind": src.kind, "event_id": ev.event_id})
        # Only move the state once every job is queued: a crash before this line means the next tick
        # looks again and enqueue returns the same jobs (same keys), never a second copy.
        self.store.set_state(src.key, new_state)


# ---------- vault changed -> brain.sync ----------

class VaultChangedSource:
    """Fingerprint of the vault's Markdown notes (path, size, modification time), the same files
    `brain.sync_vault` reads. A different fingerprint, quiet for `quiet_s` seconds, is one event."""

    key = VAULT_CHANGED
    kind = "brain.sync"

    def __init__(self, root: Callable[[], Path], quiet_s: int = 60):
        self.root = root
        self.quiet_s = quiet_s

    def fingerprint(self) -> tuple[str, int, float]:
        """(hash, number of notes, newest modification time as a UNIX timestamp)."""
        from ..brain import _skipped
        root = self.root()
        if not root.is_dir():
            raise FileNotFoundError("vault folder not found")
        h = hashlib.sha256()
        count, newest = 0, 0.0
        for path in sorted(root.rglob("*.md")):
            rel = path.relative_to(root).as_posix()
            if _skipped(rel, path.name):
                continue
            st = path.stat()
            h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8"))
            count += 1
            newest = max(newest, st.st_mtime)
        return h.hexdigest(), count, newest

    def look(self, state, now):
        fp, count, newest = self.fingerprint()
        if state is None or not state.get("fingerprint"):
            return [], {"fingerprint": fp, "notes": count}
        if fp == state["fingerprint"]:
            return [], state
        if now.timestamp() - newest < self.quiet_s:
            return [], state  # still being edited: look again next tick
        # The id includes the minute, so returning to an earlier state (a note deleted again) still syncs.
        event_id = f"{now.strftime('%Y%m%dT%H%MZ')}-{fp[:12]}"
        return ([Event(event_id, {"fingerprint": fp[:12], "notes": count, "notes_before": state.get("notes")})],
                {"fingerprint": fp, "notes": count})


# ---------- pull request merged -> review.merged ----------

MERGE_PR_RE = re.compile(r"Merge pull request #(\d+)")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def run_git(repo: Path, *args: str, timeout: int = 120) -> str:
    from ..gitflow import GIT
    proc = subprocess.run([GIT, *args], cwd=str(repo), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {(proc.stderr or proc.stdout or '').strip()[:300]}")
    return (proc.stdout or "").strip()


class MergedPrSource:
    """New merge commits on `origin/<branch>` (first-parent history), checked every `interval_s` seconds.
    Only fetches the remote branch; never checks out, pulls or changes the working tree."""

    key = PR_MERGED
    kind = REVIEW_MERGED

    def __init__(self, repo: Callable[[], Path], branch: str = "main", interval_s: int = 300,
                 git: Callable[..., str] = run_git):
        self.repo = repo
        self.branch = branch
        self.interval_s = interval_s
        self.git = git

    def look(self, state, now):
        if state is not None and state.get("checked_at"):
            last = datetime.fromisoformat(state["checked_at"])
            if (now - last).total_seconds() < self.interval_s:
                return [], state
        repo, ref = self.repo(), f"origin/{self.branch}"
        self.git(repo, "fetch", "--quiet", "origin", self.branch)
        head = self.git(repo, "rev-parse", ref)
        if not SHA_RE.match(head):
            raise RuntimeError(f"unexpected answer from git rev-parse {ref}: {head[:60]!r}")
        new_state = {"head": head, "checked_at": now.isoformat()}
        if state is None or not state.get("head"):
            return [], new_state
        if head == state["head"]:
            return [], new_state
        out = self.git(repo, "log", "--first-parent", "--merges", "--reverse", "--format=%H%x1f%s",
                       f"{state['head']}..{ref}")
        events = []
        for line in out.splitlines():
            sha, _, subject = line.partition("\x1f")
            if not SHA_RE.match(sha):
                continue
            m = MERGE_PR_RE.search(subject)
            events.append(Event(sha, {"sha": sha, "subject": subject[:200], "branch": self.branch,
                                      "pr": int(m.group(1)) if m else None}))
        if len(events) > MAX_EVENTS_PER_LOOK:
            # keep the oldest ones now; the head stays at the last one queued, so the rest follow next look
            events = events[:MAX_EVENTS_PER_LOOK]
            new_state = {"head": events[-1].event_id, "checked_at": state.get("checked_at") or now.isoformat()}
        return events, new_state


# ---------- state in the settings table (no migration) ----------

STATE_PREFIX = "events.state:"
ENABLED_KEY = "event_sources"
SOURCES = (VAULT_CHANGED, PR_MERGED)


class SettingsEventStore:
    """Source state in `settings` rows `events.state:<source>`; on/off switches in row `event_sources`."""

    def __init__(self, session_factory):
        self._sf = session_factory

    def get_state(self, source: str):
        from ..models import Setting
        with self._sf() as db:
            row = db.get(Setting, STATE_PREFIX + source)
            return dict(row.value) if row and row.value else None

    def set_state(self, source: str, state) -> None:
        from ..models import Setting
        with self._sf() as db:
            row = db.get(Setting, STATE_PREFIX + source)
            if state is None:
                if row is not None:
                    db.delete(row)
            elif row is None:
                db.add(Setting(key=STATE_PREFIX + source, value=dict(state)))
            else:
                row.value = dict(state)
            db.commit()

    def enabled(self) -> dict[str, bool]:
        from ..models import Setting
        with self._sf() as db:
            row = db.get(Setting, ENABLED_KEY)
            value = (row.value or {}) if row else {}
        return {k: bool(value.get(k, False)) for k in SOURCES}


def set_enabled(db, source: str, enabled: bool) -> dict[str, bool]:
    """Founder switch for one source (caller audits and commits)."""
    from ..models import Setting
    if source not in SOURCES:
        raise KeyError(source)
    row = db.get(Setting, ENABLED_KEY)
    value = dict((row.value or {}) if row else {})
    value[source] = bool(enabled)
    if row is None:
        db.add(Setting(key=ENABLED_KEY, value=value))
    else:
        row.value = value
    return {k: bool(value.get(k, False)) for k in SOURCES}


def default_sources() -> list[EventSource]:
    from ..config import settings
    return [VaultChangedSource(lambda: Path(settings.brain_dir).resolve(), quiet_s=settings.events_vault_quiet_s),
            MergedPrSource(lambda: Path(settings.events_repo_dir).resolve(), branch=settings.events_repo_branch,
                           interval_s=settings.events_git_interval_s)]

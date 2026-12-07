"""Event-driven jobs (Milestone 5, phase 5.5).

Until now every job came from a request or a cron schedule. Here, events produce jobs too, through the
same idempotent queue. Each event has a stable idempotency key `event:<type>:<id>`, so two scheduler
processes, or a restart part-way through a tick, can only ever produce one job per event.

Triggers (each ships SWITCHED OFF; the founder turns them on in Operations, like schedules):

| trigger         | event          | job               | what the job does                                          |
|-----------------|----------------|-------------------|------------------------------------------------------------|
| `vault-changed` | `vault.changed`| `brain.sync`      | re-reads the Company-Brain vault (same all-or-nothing sync)|
| `pr-merged`     | `pr.merged`    | `review.followup` | read-only look at a merged agent pull request ($0, no model)|

How events are found: the scheduler process polls each switched-on trigger once per tick (nothing
listens on the network). A watcher compares what it sees with the state it saved last time:

- vault-changed: a fingerprint of the vault's notes (path, size, modification time). An edit only
  becomes an event once the vault has been quiet for `settle_s` seconds, so typing in Obsidian (which
  saves every few seconds) gives one sync, not dozens.
- pr-merged: the agents' draft pull requests (artifacts of kind `pull_request`, last 30 days) are
  checked with `gh pr view` at most every `interval_s` seconds. Each merged one is an event once.

Switching a trigger on never back-fills: the first poll only records what is already there (the
vault as it is, the pull requests already merged). Switching it off forgets that state, so switching
it on again starts fresh. While the global pause is on, nothing is polled or enqueued and the state
stays where it was, so a change made during the pause is still picked up afterwards.

Triggers and their state live in the existing `settings` table: no migration.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from .job_contract import Job, JobQueue, JobSpec

log = logging.getLogger("aico.events")

VAULT_CHANGED = "vault.changed"
PR_MERGED = "pr.merged"
REVIEW_FOLLOWUP = "review.followup"

TRIGGER_PREFIX = "event.trigger:"   # settings row: {"enabled": bool, "updated_at", "last_event_at"}
STATE_PREFIX = "event.state:"       # settings row: the watcher's own state

EventSink = Callable[[str, str, dict[str, Any]], None]  # (action, target, details), as the scheduler's


def event_key(event_type: str, event_id: str) -> str:
    """Idempotency key for one event: the same event always gives the same key, so one job."""
    return f"event:{event_type}:{event_id}"


@dataclass(frozen=True)
class Trigger:
    key: str
    event: str
    kind: str          # job kind the event produces
    description: str


TRIGGERS: tuple[Trigger, ...] = (
    Trigger(key="vault-changed", event=VAULT_CHANGED, kind="brain.sync",
            description="The Company-Brain vault changed (an edit in Obsidian, a new or moved note): "
                        "re-sync the index once the vault has been quiet for 2 minutes."),
    Trigger(key="pr-merged", event=PR_MERGED, kind=REVIEW_FOLLOWUP,
            description="An agent's pull request was merged: a read-only follow-up review "
                        "(what changed, sensitive paths, tests, QA verdict). No model call, nothing posted."),
)
TRIGGERS_BY_KEY = {t.key: t for t in TRIGGERS}


@dataclass(frozen=True)
class Event:
    type: str
    id: str
    payload: dict[str, Any] = field(default_factory=dict)


class Watcher(Protocol):
    def poll(self, state: dict | None, now: datetime) -> tuple[list[Event], dict]: ...


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse(s: str | None) -> datetime | None:
    if not s:
        return None
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ---------- trigger switches and watcher state (settings table) ----------
class TriggerStore:
    def __init__(self, session_factory: Callable[[], Session]):
        self._sf = session_factory

    def _get(self, key: str) -> dict | None:
        from .models import Setting
        with self._sf() as db:
            row = db.get(Setting, key)
            return dict(row.value) if row else None

    def _put(self, key: str, value: dict | None) -> None:
        from .models import Setting
        with self._sf() as db:
            row = db.get(Setting, key)
            if value is None:
                if row is not None:
                    db.delete(row)
            elif row is None:
                db.add(Setting(key=key, value=value))
            else:
                row.value = value
            db.commit()

    def info(self, key: str) -> dict:
        return self._get(TRIGGER_PREFIX + key) or {"enabled": False}

    def enabled(self, key: str) -> bool:
        return bool(self.info(key).get("enabled"))

    def set_enabled(self, key: str, enabled: bool, now: datetime | None = None) -> dict:
        """Switch a trigger on or off. Raises KeyError for an unknown trigger. Either way the watcher's
        state is forgotten, so switching on starts from what is there now (no back-fill)."""
        if key not in TRIGGERS_BY_KEY:
            raise KeyError(f"trigger {key!r} not found")
        info = self.info(key)
        info.update(enabled=enabled, updated_at=_iso(now or datetime.now(timezone.utc)))
        self._put(TRIGGER_PREFIX + key, info)
        self._put(STATE_PREFIX + key, None)
        return info

    def mark_event(self, key: str, at: datetime) -> None:
        info = self.info(key)
        info["last_event_at"] = _iso(at)
        self._put(TRIGGER_PREFIX + key, info)

    def state(self, key: str) -> dict | None:
        return self._get(STATE_PREFIX + key)

    def set_state(self, key: str, state: dict | None) -> None:
        self._put(STATE_PREFIX + key, state)


# ---------- vault watcher ----------
def vault_fingerprint(root: Path) -> str | None:
    """Fingerprint of the notes the brain sync reads (same skip rules). None if the folder is missing."""
    from .brain import _skipped
    if not root.is_dir():
        return None
    h = hashlib.sha256()
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        if _skipped(rel, path.name):
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8"))
    return h.hexdigest()


class VaultWatcher:
    """State: {"seen": fingerprint already synced or baselined, "pending": newer fingerprint,
    "since": when it was first seen}. An event fires once `pending` has stayed the same for `settle_s`."""

    def __init__(self, root: Callable[[], Path] | None = None, settle_s: int = 120):
        if root is None:
            from .brain import vault
            root = vault
        self.root = root
        self.settle_s = settle_s

    def poll(self, state: dict | None, now: datetime) -> tuple[list[Event], dict]:
        fp = vault_fingerprint(self.root())
        if fp is None:  # vault missing: no event; the brain sync would refuse anyway
            return [], dict(state or {})
        if state is None or "seen" not in state:
            return [], {"seen": fp}                       # first poll after switching on: baseline only
        if fp == state["seen"]:
            return [], {"seen": fp}                       # back to the synced state (or never left it)
        if fp != state.get("pending"):
            return [], {"seen": state["seen"], "pending": fp, "since": _iso(now)}  # still changing
        since = _parse(state.get("since")) or now
        if (now - since).total_seconds() < self.settle_s:
            return [], dict(state)                        # quiet, but not for long enough yet
        # The id includes when the change was first seen: undoing an edit later is a new event.
        ev = Event(VAULT_CHANGED, f"{fp[:16]}-{since.strftime('%Y%m%dT%H%MZ')}",
                   {"fingerprint": fp, "changed_since": _iso(since)})
        return [ev], {"seen": fp}


# ---------- merged agent pull requests ----------
PR_URL = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(\d+)/?$")


def parse_pr_url(url: str) -> tuple[str, int] | None:
    m = PR_URL.match((url or "").strip())
    return (m.group(1), int(m.group(2))) if m else None


def gh_pr_view(url: str, fields: str, run=subprocess.run, timeout: int = 60) -> dict | None:
    """Read-only `gh pr view <url> --json <fields>`. None if gh fails (not installed, offline, no access)."""
    from .gitflow import GH, gh_env
    if parse_pr_url(url) is None:
        return None
    try:
        proc = run([GH, "pr", "view", url, "--json", fields], capture_output=True, text=True,
                   encoding="utf-8", errors="replace", timeout=timeout, env=gh_env())
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("gh pr view %s failed: %s", url, type(e).__name__)
        return None
    if proc.returncode != 0:
        log.warning("gh pr view %s failed: %s", url, (proc.stderr or proc.stdout or "").strip()[:200])
        return None
    try:
        out = json.loads(proc.stdout or "{}")
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def gh_pr_state(url: str) -> str | None:
    """'OPEN', 'MERGED' or 'CLOSED' for a pull request URL, or None if it cannot be read now."""
    info = gh_pr_view(url, "state")
    return str(info.get("state")).upper() if info and info.get("state") else None


class PrMergedWatcher:
    """State: {"done": [urls merged or closed, never checked again], "last_poll": iso}."""

    def __init__(self, session_factory: Callable[[], Session], pr_state: Callable[[str], str | None] = gh_pr_state,
                 interval_s: int = 600, max_age_days: int = 30, max_per_poll: int = 20):
        self._sf = session_factory
        self.pr_state = pr_state
        self.interval_s = interval_s
        self.max_age = timedelta(days=max_age_days)
        self.max_per_poll = max_per_poll

    def agent_prs(self, now: datetime) -> list[tuple[str, int]]:
        """(url, root request id) of the agents' pull requests from the last `max_age`, newest first."""
        from .models import Artifact, Task
        with self._sf() as db:
            rows = db.execute(select(Artifact.uri, Task.id, Task.root_id).join(Task, Task.id == Artifact.task_id)
                              .where(Artifact.kind == "pull_request", Artifact.created_at >= now - self.max_age)
                              .order_by(Artifact.id.desc())).all()
        out: dict[str, int] = {}
        for uri, task_id, root_id in rows:
            if parse_pr_url(uri) and uri not in out:  # a rework round reuses the same pull request
                out[uri] = root_id or task_id
        return list(out.items())

    def poll(self, state: dict | None, now: datetime) -> tuple[list[Event], dict]:
        baseline = state is None
        state = dict(state or {})
        last = _parse(state.get("last_poll"))
        if last is not None and (now - last).total_seconds() < self.interval_s:
            return [], state
        done = set(state.get("done", []))
        events: list[Event] = []
        todo = [(u, r) for u, r in self.agent_prs(now) if u not in done][: self.max_per_poll]
        for url, root_id in todo:
            st = self.pr_state(url)
            if st == "MERGED":
                done.add(url)
                if not baseline:  # merged before the trigger was switched on: not an event
                    repo, number = parse_pr_url(url)  # type: ignore[misc]
                    events.append(Event(PR_MERGED, f"{repo}#{number}",
                                        {"url": url, "repo": repo, "number": number, "root_id": root_id}))
            elif st == "CLOSED":
                done.add(url)
        # Keep the list bounded: anything older than max_age is no longer looked at anyway.
        return events, {"done": sorted(done)[-1000:], "last_poll": _iso(now)}


# ---------- the dispatcher (runs inside the scheduler process) ----------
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


class EventDispatcher:
    def __init__(self, queue: JobQueue, store: TriggerStore, watchers: dict[str, Watcher],
                 is_paused: Callable[[], bool], events: EventSink = _noop):
        self.queue = queue
        self.store = store
        self.watchers = watchers
        self.is_paused = is_paused
        self.events = events

    def tick(self, now: datetime | None = None) -> EventTickResult:
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        result = EventTickResult(at=now)
        if self.is_paused():
            result.paused = True
            return result
        for t in TRIGGERS:
            watcher = self.watchers.get(t.key)
            if watcher is None or not self.store.enabled(t.key):
                continue
            try:
                found, new_state = watcher.poll(self.store.state(t.key), now)
                for ev in found:  # enqueue first, save state after: a crash in between re-finds the same key
                    payload = dict(ev.payload)
                    payload.update({"event": ev.type, "event_id": ev.id, "trigger": t.key})
                    job = self.queue.enqueue(JobSpec(kind=t.kind, idempotency_key=event_key(ev.type, ev.id),
                                                     payload=payload))
                    result.enqueued.append(job)
                    self.events("event.enqueued", f"trigger:{t.key}",
                                {"job_id": job.id, "kind": t.kind, "event": ev.type, "event_id": ev.id})
                    self.store.mark_event(t.key, now)
                self.store.set_state(t.key, new_state)
            except Exception as e:  # noqa: BLE001 - one broken trigger must not stop the others
                result.errors[t.key] = f"{type(e).__name__}: {e}"[:300]
                self.events("trigger.failed", f"trigger:{t.key}", {"error": result.errors[t.key]})
                log.warning("trigger %s failed: %s", t.key, e)
        return result


def default_watchers(session_factory: Callable[[], Session]) -> dict[str, Watcher]:
    return {"vault-changed": VaultWatcher(), "pr-merged": PrMergedWatcher(session_factory)}


def triggers_status(session_factory: Callable[[], Session]) -> list[dict[str, Any]]:
    """For the Operations page."""
    store = TriggerStore(session_factory)
    out = []
    for t in TRIGGERS:
        info = store.info(t.key)
        out.append({"key": t.key, "event": t.event, "kind": t.kind, "description": t.description,
                    "enabled": bool(info.get("enabled")), "last_event_at": info.get("last_event_at"),
                    "updated_at": info.get("updated_at")})
    return out

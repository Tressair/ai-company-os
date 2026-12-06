"""One worker per request at a time.

The queue's lease protects one *job*. But two jobs can exist for the same request (for example the
founder approves a step while the request is still running, which enqueues it again). Two workers
running the same request at once could start the same step twice and spend twice, so a worker first
takes this lock for the request, stored as a row in the existing `settings` table (no migration).

- The row key is the primary key, so two workers can never both insert it.
- The lock carries an expiry, renewed with every heartbeat. A worker that was killed leaves the row
  behind; it expires at the same time as the dead worker's lease, and the next worker takes over.
- Taking over an expired row happens under a row lock (SELECT ... FOR UPDATE on PostgreSQL) plus a
  thread lock, so two workers cannot both take over the same expired row.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..models import Setting

PREFIX = "worker.request_lock:"
_thread_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class RootLock:
    def __init__(self, session_factory, clock=_now):
        self._sessions = session_factory
        self._clock = clock

    @staticmethod
    def key(root_id: int) -> str:
        return f"{PREFIX}{root_id}"

    def holder(self, root_id: int) -> dict | None:
        s = self._sessions()
        try:
            row = s.get(Setting, self.key(root_id))
            return dict(row.value) if row else None
        finally:
            s.close()

    def held_by_other(self, root_id: int, owner: str = "") -> bool:
        """Does someone other than `owner` hold a live (unexpired) lock on this request?"""
        current = self.holder(root_id)
        if not current or current.get("owner") == owner:
            return False
        expires = datetime.fromisoformat(current.get("expires_at", "1970-01-01T00:00:00+00:00"))
        return expires > self._clock()

    def acquire(self, root_id: int, owner: str, ttl_s: int) -> bool:
        """Take (or renew) the lock. False if another live owner holds it."""
        value = {"owner": owner, "expires_at": (self._clock() + timedelta(seconds=ttl_s)).isoformat()}
        with _thread_lock:
            s = self._sessions()
            try:
                row = s.scalar(select(Setting).where(Setting.key == self.key(root_id)).with_for_update())
                if row is None:
                    s.add(Setting(key=self.key(root_id), value=value))
                else:
                    current = dict(row.value or {})
                    expired = datetime.fromisoformat(current.get("expires_at", "1970-01-01T00:00:00+00:00")) \
                        <= self._clock()
                    if current.get("owner") != owner and not expired:
                        s.rollback()
                        return False
                    row.value = value
                s.commit()
                return True
            except IntegrityError:  # another worker inserted it first
                s.rollback()
                return False
            finally:
                s.close()

    def release(self, root_id: int, owner: str) -> None:
        with _thread_lock:
            s = self._sessions()
            try:
                row = s.scalar(select(Setting).where(Setting.key == self.key(root_id)).with_for_update())
                if row is not None and dict(row.value or {}).get("owner") == owner:
                    s.delete(row)
                s.commit()
            finally:
                s.close()

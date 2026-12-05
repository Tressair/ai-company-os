"""A small 5-field cron evaluator (standard library only: zoneinfo for time zones).

Fields: minute hour day-of-month month day-of-week. Each field accepts `*`, numbers, ranges (`1-5`),
lists (`1,15`), steps (`*/15`, `0-30/10`) and names (`jan`..`dec`, `sun`..`sat`; 0 and 7 are both Sunday).
Like classic cron, when both day-of-month and day-of-week are restricted a day matches if EITHER matches.

Times are wall-clock times in the schedule's time zone. Around daylight-saving changes:
- a time that does not exist (the hour skipped in spring) does not fire that day;
- a time that happens twice (the hour repeated in autumn) fires once, at the first of the two.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterator
from zoneinfo import ZoneInfo

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_DAYS = {d: i for i, d in enumerate(["sun", "mon", "tue", "wed", "thu", "fri", "sat"])}


class CronError(ValueError):
    """The cron expression is not a valid 5-field expression."""


def _value(token: str, names: dict[str, int], lo: int, hi: int) -> int:
    t = token.strip().lower()
    v = names[t] if t in names else int(t) if t.isdigit() else None
    if v is None or not lo <= v <= hi:
        raise CronError(f"bad value {token!r} (allowed {lo}-{hi})")
    return v


def _field(text: str, lo: int, hi: int, names: dict[str, int] | None = None) -> tuple[frozenset[int], bool]:
    """Parse one field. Returns (allowed values, restricted?)."""
    names = names or {}
    out: set[int] = set()
    for part in text.split(","):
        if not part:
            raise CronError(f"empty list item in {text!r}")
        rng, _, step_s = part.partition("/")
        step = 1
        if step_s:
            if not step_s.isdigit() or int(step_s) == 0:
                raise CronError(f"bad step in {part!r}")
            step = int(step_s)
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            a_s, b_s = rng.split("-", 1)
            a, b = _value(a_s, names, lo, hi), _value(b_s, names, lo, hi)
            if a > b:
                raise CronError(f"range runs backwards in {part!r}")
        else:
            a = _value(rng, names, lo, hi)
            b = hi if step_s else a  # "5/15" means 5, 20, 35, 50
        out.update(range(a, b + 1, step))
    return frozenset(out), text.strip() != "*"


@dataclass(frozen=True)
class Cron:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 = Sunday
    dom_restricted: bool
    dow_restricted: bool

    @classmethod
    def parse(cls, expr: str) -> "Cron":
        parts = expr.split()
        if len(parts) != 5:
            raise CronError(f"expected 5 fields, got {len(parts)}: {expr!r}")
        minutes, _ = _field(parts[0], 0, 59)
        hours, _ = _field(parts[1], 0, 23)
        days, dom_r = _field(parts[2], 1, 31)
        months, _ = _field(parts[3], 1, 12, _MONTHS)
        weekdays, dow_r = _field(parts[4], 0, 7, _DAYS)
        weekdays = frozenset(0 if d == 7 else d for d in weekdays)
        return cls(minutes, hours, days, months, weekdays, dom_r, dow_r)

    def day_matches(self, d: date) -> bool:
        if d.month not in self.months:
            return False
        dom = d.day in self.days
        dow = (d.isoweekday() % 7) in self.weekdays
        if self.dom_restricted and self.dow_restricted:
            return dom or dow
        return dom and dow

    def occurrences(self, tz: str, after: datetime, until: datetime) -> Iterator[datetime]:
        """Every firing time t (aware, UTC) with after < t <= until, in order."""
        zone = ZoneInfo(tz)
        after_utc, until_utc = _utc(after), _utc(until)
        day = after_utc.astimezone(zone).date() - timedelta(days=1)  # one day of slack for offsets
        last_day = until_utc.astimezone(zone).date() + timedelta(days=1)
        hm = sorted((h, m) for h in self.hours for m in self.minutes)
        while day <= last_day:
            if self.day_matches(day):
                for h, m in hm:
                    local = datetime.combine(day, time(h, m), tzinfo=zone)  # fold=0: first of a repeated hour
                    t = local.astimezone(timezone.utc)
                    if t.astimezone(zone).replace(tzinfo=None) != local.replace(tzinfo=None):
                        continue  # wall time skipped by a daylight-saving jump
                    if after_utc < t <= until_utc:
                        yield t
            day += timedelta(days=1)


def _utc(d: datetime) -> datetime:
    if d.tzinfo is None:
        raise ValueError("naive datetime: pass an aware datetime (UTC)")
    return d.astimezone(timezone.utc)

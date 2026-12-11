"""A small 5-field cron parser (minute hour day-of-month month day-of-week).

Supports *, lists (1,15), ranges (1-5), steps (*/10, 9-17/2), month and
weekday names (jan, mon) and the @hourly/@daily/@weekly/@monthly/@yearly
macros. Expressions are evaluated in the machine's local time zone.

next_after() always counts forward from "now", so a machine that was asleep
for six hours fires a missed hourly schedule once, not six times.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

MACROS = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}
MONTHS = {n: i for i, n in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}
WEEKDAYS = {n: i for i, n in enumerate("sun mon tue wed thu fri sat".split())}
RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


class CronError(ValueError):
    pass


def _value(token: str, names: dict[str, int] | None) -> int:
    token = token.strip().lower()
    if names and token[:3] in names and not token.isdigit():
        return names[token[:3]]
    try:
        return int(token)
    except ValueError as exc:
        raise CronError(f"bad cron value {token!r}") from exc


def _field(text: str, lo: int, hi: int, names: dict[str, int] | None = None) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        step = 1
        has_step = "/" in part
        if has_step:
            part, step_text = part.split("/", 1)
            step = _value(step_text, None)
            if step <= 0:
                raise CronError("cron step must be positive")
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            left, right = part.split("-", 1)
            a, b = _value(left, names), _value(right, names)
        else:
            a = _value(part, names)
            b = hi if has_step else a
        if a < lo or b > hi or a > b:
            raise CronError(f"cron field {text!r} is out of range {lo}-{hi}")
        values.update(range(a, b + 1, step))
    return frozenset(values)


@dataclass(frozen=True)
class Cron:
    expr: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    any_day: bool
    any_weekday: bool

    @classmethod
    def parse(cls, expr: str) -> "Cron":
        text = MACROS.get(expr.strip().lower(), expr.strip())
        parts = text.split()
        if len(parts) != 5:
            raise CronError(f"cron needs 5 fields (minute hour day month weekday), got {expr!r}")
        mi, ho, dom, mon, dow = parts
        weekdays = _field(dow, *RANGES[4], WEEKDAYS)
        weekdays = frozenset(0 if d == 7 else d for d in weekdays)
        return cls(
            expr=expr.strip(),
            minutes=_field(mi, *RANGES[0]),
            hours=_field(ho, *RANGES[1]),
            days=_field(dom, *RANGES[2]),
            months=_field(mon, *RANGES[3], MONTHS),
            weekdays=weekdays,
            any_day=dom == "*",
            any_weekday=dow == "*",
        )

    def _day_ok(self, t: datetime) -> bool:
        dom_ok = t.day in self.days
        dow_ok = (t.weekday() + 1) % 7 in self.weekdays  # cron: 0 = Sunday
        if self.any_day and self.any_weekday:
            return True
        if self.any_day:
            return dow_ok
        if self.any_weekday:
            return dom_ok
        return dom_ok or dow_ok  # classic cron: either restriction may match

    def matches(self, dt: datetime) -> bool:
        t = dt.astimezone() if dt.tzinfo else dt
        return (
            t.minute in self.minutes
            and t.hour in self.hours
            and t.month in self.months
            and self._day_ok(t)
        )

    def next_after(self, after: datetime) -> datetime:
        """First matching minute strictly after `after`, as an aware UTC datetime."""
        local = after.astimezone() if after.tzinfo else after
        t = local.replace(tzinfo=None, second=0, microsecond=0) + timedelta(minutes=1)
        limit = t + timedelta(days=366 * 5)
        while t < limit:
            if t.month not in self.months:
                first = t.replace(day=1, hour=0, minute=0)
                t = (first + timedelta(days=32)).replace(day=1)
                continue
            if not self._day_ok(t):
                t = (t + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if t.hour not in self.hours:
                t = (t + timedelta(hours=1)).replace(minute=0)
                continue
            if t.minute not in self.minutes:
                t += timedelta(minutes=1)
                continue
            return t.astimezone(timezone.utc)  # naive -> treated as local
        raise CronError(f"{self.expr!r} never fires within five years")


def next_run(expr: str, after: datetime) -> datetime:
    return Cron.parse(expr).next_after(after)

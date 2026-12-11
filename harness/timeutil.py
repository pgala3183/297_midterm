"""Time helpers. The database stores UTC; people see local time."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

DB_FMT = "%Y-%m-%d %H:%M:%S"


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_db(dt: datetime) -> str:
    """Aware or naive (= local) datetime -> 'YYYY-MM-DD HH:MM:SS' in UTC."""
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone(timezone.utc).strftime(DB_FMT)


def from_db(text: str) -> datetime:
    return datetime.strptime(text, DB_FMT).replace(tzinfo=timezone.utc)


def now_db() -> str:
    return to_db(utcnow())


def fmt_local(value: datetime | str | None) -> str:
    if value is None:
        return "-"
    dt = from_db(value) if isinstance(value, str) else value
    return dt.astimezone().strftime("%a %d %b %H:%M:%S")


def humanize_delta(seconds: float) -> str:
    sign = "in " if seconds >= 0 else ""
    suffix = "" if seconds >= 0 else " ago"
    s = int(abs(seconds))
    if s < 60:
        body = f"{s}s"
    elif s < 3600:
        body = f"{s // 60}m {s % 60}s"
    elif s < 86400:
        body = f"{s // 3600}h {(s % 3600) // 60}m"
    else:
        body = f"{s // 86400}d {(s % 86400) // 3600}h"
    return f"{sign}{body}{suffix}"


def parse_when(text: str, now: datetime | None = None) -> datetime:
    """Parse 'HH:MM' (next occurrence, local), 'YYYY-MM-DD HH:MM' (local) or ISO-8601.

    Returns an aware UTC datetime.
    """
    now_local = (now or utcnow()).astimezone()
    t = text.strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", t)
    if m:
        cand = now_local.replace(hour=int(m[1]), minute=int(m[2]), second=int(m[3] or 0), microsecond=0)
        if cand <= now_local:
            cand += timedelta(days=1)
        return cand.astimezone(timezone.utc)
    try:
        dt = datetime.fromisoformat(t)
    except ValueError as exc:
        raise ValueError(f"can't read the time {text!r}; use HH:MM or YYYY-MM-DD HH:MM") from exc
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive means local time
    return dt.astimezone(timezone.utc)

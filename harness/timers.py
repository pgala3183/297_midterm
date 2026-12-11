"""TIMERS: how an agent that only exists during a turn can act later.

The agent calls set_timer / create_schedule; that writes a row. A scheduler
thread wakes every tick, and for each due row it inserts an inbox event and
moves the timer on, in a single transaction, so a crash can neither lose nor
duplicate a firing. The scheduler never calls the agent: it only turns time
into inbox events, and the worker treats them like any other message.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any

from .cron import Cron
from .db import Database
from .inbox import insert_event
from .timeutil import fmt_local, from_db, now_db, to_db, utcnow

log = logging.getLogger("harness.timers")


class Timers:
    def __init__(self, db: Database, max_schedules: int = 10):
        self.db = db
        self.max_schedules = max_schedules

    def add_once(self, prompt: str, due: datetime, created_by: str = "agent") -> dict[str, Any]:
        cur = self.db.execute(
            "INSERT INTO timers(prompt, due_at, created_by, created_at) VALUES(?, ?, ?, ?)",
            (prompt, to_db(due), created_by, now_db()),
        )
        log.info("timer   #%d  once at %s: %s", cur.lastrowid, fmt_local(due), prompt[:60])
        return self.get(int(cur.lastrowid))  # type: ignore[return-value]

    def add_cron(self, expr: str, prompt: str, created_by: str = "agent") -> dict[str, Any]:
        cron = Cron.parse(expr)  # raises CronError (a ValueError) on bad input
        if created_by == "agent":
            n = self.db.one(
                "SELECT COUNT(*) AS n FROM timers WHERE status = 'pending' AND cron IS NOT NULL AND created_by = 'agent'"
            )["n"]
            if n >= self.max_schedules:
                raise ValueError(f"already {n} recurring schedules (limit {self.max_schedules}); cancel one first")
        due = cron.next_after(utcnow())
        cur = self.db.execute(
            "INSERT INTO timers(prompt, due_at, cron, created_by, created_at) VALUES(?, ?, ?, ?, ?)",
            (prompt, to_db(due), cron.expr, created_by, now_db()),
        )
        log.info("timer   #%d  cron %r: %s", cur.lastrowid, cron.expr, prompt[:60])
        return self.get(int(cur.lastrowid))  # type: ignore[return-value]

    def get(self, timer_id: int) -> dict[str, Any] | None:
        return self.db.one("SELECT * FROM timers WHERE id = ?", (timer_id,))

    def cancel(self, timer_id: int) -> bool:
        cur = self.db.execute(
            "UPDATE timers SET status = 'cancelled' WHERE id = ? AND status = 'pending'", (timer_id,)
        )
        return cur.rowcount > 0

    def active(self) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM timers WHERE status = 'pending' ORDER BY due_at")

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM timers ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, due_at LIMIT ?",
            (limit,),
        )

    def has_system(self, prompt: str) -> bool:
        return self.db.one(
            "SELECT id FROM timers WHERE status = 'pending' AND created_by = 'system' AND prompt = ?", (prompt,)
        ) is not None

    def fire_due(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Turn every due timer into an inbox event. Returns the fired timers."""
        now = now or utcnow()
        fired: list[dict[str, Any]] = []
        with self.db.tx() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM timers WHERE status = 'pending' AND due_at <= ? ORDER BY due_at",
                (to_db(now),),
            ).fetchall()]
            for t in rows:
                meta = {"timer_id": t["id"], "cron": t["cron"], "due_at": t["due_at"]}
                event_id = insert_event(c, t["prompt"], source="timer", lane="background", meta=meta)
                if t["cron"]:
                    nxt = Cron.parse(t["cron"]).next_after(now)  # from now: missed runs fire once
                    c.execute(
                        "UPDATE timers SET due_at = ?, fire_count = fire_count + 1, last_fired_at = ? WHERE id = ?",
                        (to_db(nxt), to_db(now), t["id"]),
                    )
                else:
                    c.execute(
                        "UPDATE timers SET status = 'fired', fire_count = fire_count + 1, last_fired_at = ? WHERE id = ?",
                        (to_db(now), t["id"]),
                    )
                t["event_id"] = event_id
                fired.append(t)
        for t in fired:
            late = (now - from_db(t["due_at"])).total_seconds()
            log.info("timer   #%d  fired -> inbox #%d (%.1fs after due)", t["id"], t["event_id"], late)
        return fired


class Scheduler(threading.Thread):
    """Polls the timers table and turns due timers into inbox events."""

    def __init__(self, timers: Timers, stop: threading.Event, tick: float = 0.5):
        super().__init__(name="scheduler", daemon=True)
        self.timers = timers
        self.stop = stop
        self.tick = tick

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                self.timers.fire_due()
            except Exception:  # keep the clock running whatever happens
                log.exception("scheduler tick failed")
            self.stop.wait(self.tick)


def describe(t: dict[str, Any]) -> str:
    from .timeutil import humanize_delta

    due = from_db(t["due_at"])
    when = f"{fmt_local(due)} ({humanize_delta((due - utcnow()).total_seconds())})"
    kind = f"cron '{t['cron']}'" if t["cron"] else "once"
    return f"#{t['id']} [{t['status']}] {kind}, next {when}: {t['prompt']}"

"""INBOX: one durable queue for everything that can wake the agent.

People (console, web, Telegram, CLI), timers and the harness itself all write
rows to the `events` table. Nothing calls the agent directly, which is what
makes the system restartable: if the process dies mid-turn, the row is still
there and recover() puts it back in the queue.

Two lanes:
  chat        messages from a person. Handled one turn at a time, in order,
              batched if several arrive while the agent is busy, and the
              chat session is resumed so the conversation flows.
  background  timers and maintenance. Run in parallel (capped), each in a
              fresh session, and never block the chat.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from .db import Database
from .history import History
from .timeutil import now_db

log = logging.getLogger("harness.inbox")

HUMAN_SOURCES = {"console", "web", "telegram", "cli"}
# Channels with a long-lived delivery loop. Background messages go to the last
# one of these a person used. (`cli` is one-shot, so it never becomes the default.)
LIVE_CHANNELS = {"console", "web", "telegram"}


def insert_event(
    conn: sqlite3.Connection,
    text: str,
    source: str,
    channel: str | None = None,
    lane: str | None = None,
    meta: dict | None = None,
) -> int:
    lane = lane or ("chat" if source in HUMAN_SOURCES else "background")
    cur = conn.execute(
        "INSERT INTO events(source, channel, lane, text, meta, created_at) VALUES(?, ?, ?, ?, ?, ?)",
        (source, channel, lane, text, json.dumps(meta) if meta else None, now_db()),
    )
    return int(cur.lastrowid)


class Inbox:
    def __init__(self, db: Database, history: History | None = None):
        self.db = db
        self.history = history

    def put(
        self,
        text: str,
        source: str,
        channel: str | None = None,
        lane: str | None = None,
        meta: dict | None = None,
    ) -> int:
        event_id = insert_event(self.db.conn, text, source, channel, lane, meta)
        if channel in LIVE_CHANNELS:
            self.db.kv_set("last_channel", channel)  # where background messages should go
        if self.history:
            self.history.log(f"{source} -> agent", text)
        log.info("inbox   #%d  %-8s %s", event_id, source, _short(text))
        return event_id

    def claim_chat(self, limit: int = 20) -> list[dict[str, Any]]:
        """Claim every pending chat message (oldest first) as one batch."""
        with self.db.tx() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM events WHERE status = 'pending' AND lane = 'chat' ORDER BY id LIMIT ?",
                (limit,),
            ).fetchall()]
            if rows:
                ids = [r["id"] for r in rows]
                c.execute(
                    f"UPDATE events SET status = 'processing', started_at = ? WHERE id IN ({','.join('?' * len(ids))})",
                    (now_db(), *ids),
                )
        return rows

    def claim_background(self) -> dict[str, Any] | None:
        with self.db.tx() as c:
            row = c.execute(
                "SELECT * FROM events WHERE status = 'pending' AND lane = 'background' ORDER BY id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            c.execute(
                "UPDATE events SET status = 'processing', started_at = ? WHERE id = ?",
                (now_db(), row["id"]),
            )
            return dict(row)

    def finish(self, ids: list[int], reply: str | None = None, error: str | None = None) -> None:
        status = "failed" if error else "done"
        with self.db.tx() as c:
            for event_id in ids:
                c.execute(
                    "UPDATE events SET status = ?, reply = ?, error = ?, finished_at = ? WHERE id = ?",
                    (status, reply, error, now_db(), event_id),
                )

    def recover(self) -> int:
        """Crash recovery: anything left 'processing' goes back to 'pending'."""
        cur = self.db.execute(
            "UPDATE events SET status = 'pending', started_at = NULL WHERE status = 'processing'"
        )
        return cur.rowcount

    def get(self, event_id: int) -> dict[str, Any] | None:
        return self.db.one("SELECT * FROM events WHERE id = ?", (event_id,))

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))

    def counts(self) -> dict[str, int]:
        rows = self.db.query("SELECT status, COUNT(*) AS n FROM events GROUP BY status")
        return {r["status"]: r["n"] for r in rows}


def _short(text: str, n: int = 70) -> str:
    one = " ".join(text.split())
    return one if len(one) <= n else one[: n - 1] + "…"

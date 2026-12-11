"""OUTBOX: everything the agent (or the harness) says to a person.

The agent never talks to Telegram or a terminal directly. It writes rows
here (its final chat reply, a send_message call, an approval request) and each
channel delivers the rows addressed to it, then marks them sent. A channel
that is down just leaves its rows pending until it comes back.

`in_chat = 0` marks messages sent from a background run. The next chat turn
is told about them, so the conversation knows what the agent already said
while it was "asleep".
"""

from __future__ import annotations

import json
import logging
from typing import Any

from .db import Database
from .history import History
from .timeutil import now_db

log = logging.getLogger("harness.outbox")


class Outbox:
    def __init__(self, db: Database, history: History | None = None, default_channel: str = "console"):
        self.db = db
        self.history = history
        self.default_channel = default_channel

    def last_channel(self) -> str:
        return self.db.kv_get("last_channel") or self.default_channel

    def post(
        self,
        text: str,
        channel: str | None = None,
        kind: str = "message",
        event_id: int | None = None,
        in_chat: bool = True,
        meta: dict | None = None,
    ) -> int:
        channel = channel or self.last_channel()
        cur = self.db.execute(
            "INSERT INTO outbox(channel, kind, text, event_id, in_chat, meta, created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (channel, kind, text, event_id, 1 if in_chat else 0, json.dumps(meta) if meta else None, now_db()),
        )
        if self.history:
            self.history.log(f"agent -> {channel}" if kind == "message" else f"harness -> {channel} ({kind})", text)
        log.info("outbox  #%d  %-8s %s", cur.lastrowid, channel, " ".join(text.split())[:70])
        return int(cur.lastrowid)

    def pending(self, channel: str) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM outbox WHERE status = 'pending' AND channel = ? ORDER BY id", (channel,)
        )

    def mark_sent(self, message_id: int) -> None:
        self.db.execute(
            "UPDATE outbox SET status = 'sent', sent_at = ? WHERE id = ?", (now_db(), message_id)
        )

    def take_unseen(self) -> list[dict[str, Any]]:
        """Background messages the chat session hasn't been told about (and mark them told)."""
        with self.db.tx() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM outbox WHERE in_chat = 0 AND kind = 'message' ORDER BY id"
            ).fetchall()]
            if rows:
                c.execute("UPDATE outbox SET in_chat = 1 WHERE in_chat = 0 AND kind = 'message'")
        return rows

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM outbox ORDER BY id DESC LIMIT ?", (limit,))

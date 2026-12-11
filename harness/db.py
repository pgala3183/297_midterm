"""SQLite storage shared by every process of the harness.

One file (data/harness.db) holds the inbox, outbox, timers, approvals, audit
log and sessions. WAL mode lets the daemon, the CLI and the agent's MCP
server read and write it at the same time. Each thread gets its own
connection.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (            -- the INBOX
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,                  -- console | web | telegram | cli | timer | system
    channel     TEXT,                           -- where a chat reply goes; NULL for background work
    lane        TEXT NOT NULL DEFAULT 'chat',   -- chat (serial, resumes a session) | background (parallel, fresh)
    text        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',-- pending -> processing -> done | failed
    reply       TEXT,
    error       TEXT,
    meta        TEXT,
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS events_status ON events(status, lane, id);

CREATE TABLE IF NOT EXISTS outbox (            -- the OUTBOX
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    channel     TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'message',-- message | approval | system
    text        TEXT NOT NULL,
    event_id    INTEGER,
    status      TEXT NOT NULL DEFAULT 'pending',-- pending -> sent
    in_chat     INTEGER NOT NULL DEFAULT 1,     -- 0 = sent from the background; the chat hasn't been told yet
    meta        TEXT,
    created_at  TEXT NOT NULL,
    sent_at     TEXT
);
CREATE INDEX IF NOT EXISTS outbox_status ON outbox(status, channel, id);

CREATE TABLE IF NOT EXISTS timers (            -- TIMERS
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    prompt        TEXT NOT NULL,
    due_at        TEXT NOT NULL,                -- UTC
    cron          TEXT,                         -- NULL = one-off
    status        TEXT NOT NULL DEFAULT 'pending', -- pending -> fired | cancelled
    created_by    TEXT NOT NULL DEFAULT 'agent',-- agent | user | system
    fire_count    INTEGER NOT NULL DEFAULT 0,
    last_fired_at TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS timers_due ON timers(status, due_at);

CREATE TABLE IF NOT EXISTS approvals (         -- PERMISSIONS: requests waiting for a human
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tool        TEXT NOT NULL,
    summary     TEXT NOT NULL,
    input       TEXT,
    event_id    INTEGER,
    channel     TEXT,
    status      TEXT NOT NULL DEFAULT 'pending',-- pending -> approved | denied | expired
    remember    INTEGER NOT NULL DEFAULT 0,     -- 1 = "always allow this exact call"
    decided_by  TEXT,
    created_at  TEXT NOT NULL,
    decided_at  TEXT
);

CREATE TABLE IF NOT EXISTS audit (             -- PERMISSIONS: every decision, kept
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL,
    event_id  INTEGER,
    tool      TEXT NOT NULL,
    summary   TEXT,
    verdict   TEXT NOT NULL,                    -- allow | deny | ask
    outcome   TEXT NOT NULL,                    -- allowed | denied
    reason    TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    key        TEXT PRIMARY KEY,                -- e.g. chat:claude-sdk
    session_id TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self.conn.executescript(SCHEMA)

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=15, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=15000")
            self._local.conn = c
            with self._lock:
                self._all.append(c)
        return c

    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def query(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """A write transaction. BEGIN IMMEDIATE takes the write lock up front,
        so two processes can never claim the same row."""
        c = self.conn
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise

    def kv_get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM kv WHERE key = ?", (key,))
        return row["value"] if row else default

    def kv_set(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, None if value is None else str(value)),
        )

    def kv_json(self, key: str, default: Any) -> Any:
        raw = self.kv_get(key)
        return json.loads(raw) if raw else default

    def close(self) -> None:
        with self._lock:
            for c in self._all:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._all.clear()
        self._local = threading.local()

"""The loop: claim inbox events, wake the brain, deliver what it says.

    chat lane        one turn at a time. Every pending chat message is claimed
                     as one batch, the chat session is resumed if it is fresh,
                     and the final reply goes to the outbox for that channel.
    background lane  timers and maintenance. Up to agent.max_background run
                     at once, each in a fresh session. Their final text is
                     kept in the event row, not sent: a background run talks
                     to a person only through send_message.

Slash commands (/new, /status, /dream, /help) are handled here, before any
agent is woken.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import prompts
from .app import DREAM_PROMPT, App
from .brains import Brain, Turn
from .timeutil import from_db, humanize_delta, now_db, utcnow

log = logging.getLogger("harness.worker")

COMMANDS_HELP = (
    "Commands: /new (fresh chat session), /status, /dream (tidy memory now), "
    "/approve N [always], /deny N, /help"
)


class Worker:
    def __init__(self, app: App, brain: Brain, stop: threading.Event):
        self.app = app
        self.brain = brain
        self.stop = stop
        self.tick = float(app.cfg.get("agent.tick_seconds", 0.5))
        self.idle_minutes = int(app.cfg.get("agent.idle_session_minutes", 60))
        self.max_background = int(app.cfg.get("agent.max_background", 2))
        self._pool = ThreadPoolExecutor(max_workers=self.max_background, thread_name_prefix="background")
        self._bg_running = 0
        self._bg_lock = threading.Lock()
        self.chat_busy = False
        self.started_at = utcnow()
        self._threads: list[threading.Thread] = []

    # ---- lifecycle ------------------------------------------------------
    def start(self) -> None:
        for target, name in ((self._chat_loop, "chat-lane"), (self._background_loop, "background-lane")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def join(self, timeout: float = 5) -> None:
        for t in self._threads:
            t.join(timeout)
        self._pool.shutdown(wait=False, cancel_futures=True)

    @property
    def background_running(self) -> int:
        return self._bg_running

    # ---- chat lane ------------------------------------------------------
    def _chat_loop(self) -> None:
        while not self.stop.is_set():
            rows = self.app.inbox.claim_chat()
            if not rows:
                self.stop.wait(self.tick)
                continue
            self.chat_busy = True
            try:
                self.handle_chat(rows)
            finally:
                self.chat_busy = False

    def handle_chat(self, rows: list[dict[str, Any]]) -> None:
        ids = [r["id"] for r in rows]
        channel = rows[-1]["channel"] or self.app.outbox.last_channel()
        # Slash commands are answered by the harness itself.
        if len(rows) == 1 and rows[0]["text"].strip().startswith("/"):
            reply = self.command(rows[0]["text"].strip())
            self.app.outbox.post(reply, channel=channel, kind="system", event_id=ids[-1])
            self.app.inbox.finish(ids, reply=reply)
            return
        key = f"chat:{self.brain.name}"
        session = self._get_session(key) if self.brain.supports_sessions else None
        tools = self.app.tools(event_id=ids[-1], channel=channel, lane="chat")
        turn = Turn(
            prompt=prompts.format_events(rows),
            messages=[r["text"] for r in rows],
            system=prompts.build_system(
                self.app.name, self.app.memory, "chat", channel, self.idle_minutes,
                unseen=self.app.outbox.take_unseen(), shell_tools=self.brain.shell_tools,
            ),
            lane="chat",
            session_id=session,
            event_ids=ids,
            channel=channel,
            tools=tools,
            gate=self.app.gate,
            workdir=self.app.cfg.workspace,
            home=self.app.cfg.home,
        )
        log.info("wake    chat  events %s  session %s", ids, session or "(new)")
        try:
            result = self.brain.run(turn)
        except Exception as exc:  # the harness must outlive a failing agent
            log.exception("chat turn failed")
            self.app.outbox.post(f"Sorry, something went wrong on my side: {exc}", channel=channel,
                                 kind="system", event_id=ids[-1])
            self.app.inbox.finish(ids, error=str(exc))
            return
        if result.session_id and self.brain.supports_sessions:
            self._set_session(key, result.session_id)
        if result.text:
            self.app.outbox.post(result.text, channel=channel, event_id=ids[-1])
        self.app.inbox.finish(ids, reply=result.text)
        cost = f"  ${result.cost_usd:.4f}" if result.cost_usd else ""
        log.info("sleep   chat  events %s  %d tool call(s)%s", ids, len(result.tool_calls), cost)

    # ---- background lane -------------------------------------------------
    def _background_loop(self) -> None:
        while not self.stop.is_set():
            with self._bg_lock:
                free = self._bg_running < self.max_background
            row = self.app.inbox.claim_background() if free else None
            if row is None:
                self.stop.wait(self.tick)
                continue
            with self._bg_lock:
                self._bg_running += 1
            self._pool.submit(self._run_background_safe, row)

    def _run_background_safe(self, row: dict[str, Any]) -> None:
        try:
            self.handle_background(row)
        finally:
            with self._bg_lock:
                self._bg_running -= 1

    def handle_background(self, row: dict[str, Any]) -> None:
        text = row["text"]
        if text.strip() == DREAM_PROMPT:
            text = prompts.DREAM.format(transcript=self._transcript_since_dream())
        tools = self.app.tools(event_id=row["id"], channel=None, lane="background")
        turn = Turn(
            prompt=prompts.format_events([{**row, "text": text}]),
            messages=[text],
            system=prompts.build_system(
                self.app.name, self.app.memory, "background", None, self.idle_minutes,
                shell_tools=self.brain.shell_tools,
            ),
            lane="background",
            session_id=None,
            event_ids=[row["id"]],
            channel=None,
            tools=tools,
            gate=self.app.gate,
            workdir=self.app.cfg.workspace,
            home=self.app.cfg.home,
        )
        log.info("wake    bg    event #%d  %s", row["id"], " ".join(row["text"].split())[:60])
        try:
            result = self.brain.run(turn)
        except Exception as exc:
            log.exception("background turn failed")
            self.app.inbox.finish([row["id"]], error=str(exc))
            return
        if row["text"].strip() == DREAM_PROMPT:
            self.app.db.kv_set("last_dream", now_db())
            problems = self.app.memory.over_limits()
            if problems:
                log.warning("memory still over its limits after dreaming: %s", "; ".join(problems))
        self.app.inbox.finish([row["id"]], reply=result.text)
        log.info("sleep   bg    event #%d  %d tool call(s)", row["id"], len(result.tool_calls))

    def _transcript_since_dream(self) -> str:
        text = self.app.history.read_day()
        return text[-12000:] if text else "(nothing was said today)"

    # ---- sessions ---------------------------------------------------------
    def _get_session(self, key: str) -> str | None:
        row = self.app.db.one("SELECT * FROM sessions WHERE key = ?", (key,))
        if not row:
            return None
        age_min = (utcnow() - from_db(row["updated_at"])).total_seconds() / 60
        return row["session_id"] if age_min < self.idle_minutes else None

    def _set_session(self, key: str, session_id: str) -> None:
        self.app.db.execute(
            "INSERT INTO sessions(key, session_id, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET session_id = excluded.session_id, updated_at = excluded.updated_at",
            (key, session_id, now_db()),
        )

    # ---- commands -----------------------------------------------------------
    def command(self, text: str) -> str:
        cmd = text.split()[0].lower()
        if cmd == "/new":
            self.app.db.execute("DELETE FROM sessions WHERE key LIKE 'chat:%'")
            return "Started a fresh chat session. (Memory files are untouched.)"
        if cmd == "/dream":
            event_id = self.app.inbox.put(DREAM_PROMPT, source="system", lane="background")
            return f"Dreaming in the background (event #{event_id}): reviewing today and tidying memory."
        if cmd == "/status":
            return status_text(self.app, self)
        if cmd in {"/help", "/?"}:
            return COMMANDS_HELP
        return f"Unknown command {cmd}. {COMMANDS_HELP}"


def status_text(app: App, worker: Worker | None = None) -> str:
    counts = app.inbox.counts()
    timers = app.timers.active()
    nxt = timers[0] if timers else None
    stats = app.memory.stats()
    hb = app.db.kv_get("heartbeat")
    lines = [
        f"{app.name} status",
        f"- brain: {worker.brain.describe() if worker else app.cfg.get('agent.brain')}",
        f"- daemon heartbeat: {humanize_delta((from_db(hb) - utcnow()).total_seconds()) if hb else 'never'}",
        f"- inbox: {counts.get('pending', 0)} pending, {counts.get('processing', 0)} processing, "
        f"{counts.get('done', 0)} done, {counts.get('failed', 0)} failed",
        f"- timers: {len(timers)} pending"
        + (f"; next #{nxt['id']} {humanize_delta((from_db(nxt['due_at']) - utcnow()).total_seconds())}" if nxt else ""),
        f"- memory: {stats['notes']} note(s), index {stats['index_chars']}/{app.memory.index_cap} chars",
        f"- approvals waiting: {len(app.gate.pending())}",
    ]
    if worker:
        lines.append(f"- lanes: chat {'busy' if worker.chat_busy else 'idle'}, "
                     f"background {worker.background_running}/{worker.max_background} running")
    return "\n".join(lines)

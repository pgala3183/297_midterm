"""Wiring: builds the five pieces from a Config.

Every process uses an App: the daemon, the CLI, the agent's MCP server and
the `tool` shell command. They share state only through data/harness.db and
the memory files, so any of them can be restarted on its own.
"""

from __future__ import annotations

import logging

from .config import Config
from .db import Database
from .history import History
from .inbox import Inbox
from .memory import Memory
from .outbox import Outbox
from .permissions import Gate, Policy
from .timers import Timers
from .tools import HarnessTools

log = logging.getLogger("harness")

DREAM_PROMPT = "/dream"


class App:
    def __init__(self, cfg: Config):
        cfg.ensure_dirs()
        self.cfg = cfg
        self.db = Database(cfg.db_path)
        self.history = History(cfg.history_dir)
        self.inbox = Inbox(self.db, self.history)
        self.outbox = Outbox(self.db, self.history, default_channel=cfg.get("agent.default_channel", "console"))
        self.timers = Timers(self.db, max_schedules=int(cfg.get("agent.max_schedules", 10)))
        self.memory = Memory(
            cfg.memory_dir,
            instructions_cap=int(cfg.get("memory.instructions_cap", 2000)),
            index_cap=int(cfg.get("memory.index_cap", 3000)),
        )
        self.policy = Policy.from_config(cfg.section("permissions"), workspace=cfg.workspace)
        self.gate = Gate(
            self.db,
            self.policy,
            self.outbox,
            timeout=float(cfg.get("permissions.approval_timeout_seconds", 300)),
        )

    @property
    def name(self) -> str:
        return str(self.cfg.get("agent.name", "Pilot"))

    def tools(self, event_id: int | None = None, channel: str | None = None, lane: str = "chat") -> HarnessTools:
        return HarnessTools(self, event_id=event_id, channel=channel, lane=lane)

    def seed_system_schedules(self) -> None:
        """Harness-owned schedules use the same timers table as the agent's."""
        dream = (self.cfg.get("schedules.dream") or "").strip()
        if dream and not self.timers.has_system(DREAM_PROMPT):
            self.timers.add_cron(dream, DREAM_PROMPT, created_by="system")
            log.info("seeded nightly dream schedule (%s)", dream)

    def close(self) -> None:
        self.db.close()

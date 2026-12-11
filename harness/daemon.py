"""The always-on process: scheduler + worker + channels + heartbeat.

    python -m harness run

It holds no state of its own; kill it at any point and start it again.
Unfinished events go back to the queue, timers that came due while it was
down fire once, and undelivered outbox rows are delivered.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from .app import App
from .brains import make_brain
from .channels.console import ConsoleChannel
from .config import Config
from .timeutil import from_db, now_db, utcnow
from .timers import Scheduler
from .worker import Worker

log = logging.getLogger("harness")


class Daemon:
    def __init__(self, cfg: Config, brain: str | None = None, console: bool | None = None,
                 web: bool | None = None, port: int | None = None, host: str | None = None,
                 force: bool = False):
        self.cfg = cfg
        self.app = App(cfg)
        self.stop = threading.Event()
        self._check_single_instance(force)
        self.brain = make_brain(cfg, brain)
        self.worker = Worker(self.app, self.brain, self.stop)
        self.scheduler = Scheduler(self.app.timers, self.stop, tick=float(cfg.get("agent.tick_seconds", 0.5)))
        self.channels: list[Any] = []
        self.web = None
        use_console = cfg.get("channels.console.enabled", True) if console is None else console
        use_web = cfg.get("channels.web.enabled", True) if web is None else web
        if use_console:
            self.channels.append(ConsoleChannel(self.app, self.stop))
        if use_web:
            from .channels.web import WebChannel

            opts = cfg.section("channels.web")
            opts.pop("enabled", None)
            if port is not None:
                opts["port"] = port
            if host:
                opts["host"] = host
            self.web = WebChannel(self.app, self.stop, status=self.status, **opts)
            self.channels.append(self.web)
        if cfg.get("channels.telegram.enabled", False):
            from .channels.telegram import TelegramChannel

            opts = cfg.section("channels.telegram")
            opts.pop("enabled", None)
            self.channels.append(TelegramChannel(self.app, self.stop, **opts))

    def _check_single_instance(self, force: bool) -> None:
        hb = self.app.db.kv_get("heartbeat")
        if hb and not force and (utcnow() - from_db(hb)).total_seconds() < 3:
            raise SystemExit("another harness daemon is running on this home (heartbeat is fresh); use --force to override")

    def status(self) -> dict[str, Any]:
        hb = self.app.db.kv_get("heartbeat")
        return {
            "brain": self.brain.describe(),
            "heartbeat_age": (utcnow() - from_db(hb)).total_seconds() if hb else None,
            "chat_busy": self.worker.chat_busy,
            "background_running": self.worker.background_running,
            "max_background": self.worker.max_background,
            "started_at": self.worker.started_at.isoformat(),
        }

    def start(self) -> None:
        recovered = self.app.inbox.recover()
        if recovered:
            log.info("recovered %d unfinished event(s) from the last run", recovered)
        self.app.seed_system_schedules()
        self.app.db.kv_set("heartbeat", now_db())
        self.scheduler.start()
        self.worker.start()
        for ch in self.channels:
            ch.start()
        self._beat = threading.Thread(target=self._heartbeat, name="heartbeat", daemon=True)
        self._beat.start()
        log.info("%s is awake: brain=%s, home=%s", self.app.name, self.brain.describe(), self.cfg.home)

    def _heartbeat(self) -> None:
        while not self.stop.is_set():
            self.app.db.kv_set("heartbeat", now_db())
            self.stop.wait(1.0)

    def serve_forever(self) -> None:
        self.start()
        try:
            while not self.stop.wait(0.5):
                pass
        except KeyboardInterrupt:
            log.info("stopping (Ctrl+C)")
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        self.stop.set()
        if self.web:
            self.web.shutdown()
        self.worker.join(timeout=3)
        self.app.db.kv_set("heartbeat", None)
        log.info("%s is asleep. Pending events and timers are safe in %s", self.app.name, self.cfg.db_path)

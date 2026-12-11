"""Terminal channel: type to the agent in the window running the daemon."""

from __future__ import annotations

import sys
import threading

from ..app import App
from .base import Delivery, handle_control

COLORS = {"message": "\033[96m", "approval": "\033[93m", "system": "\033[90m"}
RESET = "\033[0m"


class ConsoleChannel:
    name = "console"

    def __init__(self, app: App, stop: threading.Event, color: bool = True):
        self.app = app
        self.stop = stop
        self.color = color and sys.stdout.isatty()
        self.delivery = Delivery(app, self.name, self._print, stop)
        self.reader = threading.Thread(target=self._read, name="console-reader", daemon=True)

    def start(self) -> None:
        self.delivery.start()
        if sys.stdin and sys.stdin.isatty():
            self.reader.start()
            print(f"Type to {self.app.name}. /help for commands, Ctrl+C to stop.", flush=True)

    def _print(self, row: dict) -> None:
        label = {"message": self.app.name, "approval": "approval", "system": "harness"}.get(row["kind"], row["kind"])
        text = row["text"].replace("\n", "\n    ")
        if self.color:
            print(f"{COLORS.get(row['kind'], '')}[{label}] {text}{RESET}", flush=True)
        else:
            print(f"[{label}] {text}", flush=True)

    def _read(self) -> None:
        while not self.stop.is_set():
            line = sys.stdin.readline()
            if not line:
                return
            text = line.strip()
            if not text:
                continue
            answer = handle_control(self.app, text, who="console")
            if answer is not None:
                print(f"[harness] {answer}", flush=True)
            else:
                self.app.inbox.put(text, source="console", channel=self.name)

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

from harness.app import App
from harness.config import deep_merge, load_config

PROJECT = Path(__file__).resolve().parent.parent

FAST = {
    "agent": {"tick_seconds": 0.05},
    "permissions": {"approval_timeout_seconds": 5},
    "schedules": {"dream": ""},
    "channels": {"console": {"enabled": False}, "web": {"enabled": False}},
}


def make_app(home: str | Path, overrides: dict | None = None) -> App:
    return App(load_config(home, overrides=deep_merge(FAST, overrides or {})))


def wait_for(pred: Callable[[], Any], timeout: float = 10, interval: float = 0.05, what: str = "condition") -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = pred()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {what}")


def answer_next_approval(app: App, approve: bool = True, always: bool = False) -> threading.Thread:
    """A stand-in human: waits for the next pending approval and answers it."""

    def run() -> None:
        row = wait_for(lambda: app.gate.pending(), what="an approval request")[0]
        app.gate.decide(row["id"], approve, by="test-human", always=always)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t

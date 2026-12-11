"""What every channel shares.

A channel does two jobs: put what a person types into the inbox, and deliver
outbox rows addressed to it. Approval answers (/approve, /deny) are handled
here directly against the database and never go through the inbox, because
the agent that asked is blocked waiting for exactly that answer.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Callable

from ..app import App

log = logging.getLogger("harness.channel")

_APPROVE = re.compile(r"^/(approve|allow|yes|deny|no|reject)\s+#?(\d+)(\s+always)?\s*$", re.I)


def handle_control(app: App, text: str, who: str) -> str | None:
    """Answer approval commands immediately. Returns None for normal messages."""
    t = text.strip()
    m = _APPROVE.match(t)
    if m:
        approve = m[1].lower() in {"approve", "allow", "yes"}
        return app.gate.decide(int(m[2]), approve, by=who, always=bool(m[3]))
    if t.lower() in {"/approvals", "/pending"}:
        rows = app.gate.pending()
        if not rows:
            return "No approvals waiting."
        return "\n".join(f"#{r['id']}: {r['summary']}" for r in rows)
    return None


class Delivery(threading.Thread):
    """Delivers pending outbox rows for one channel with a send function."""

    def __init__(self, app: App, channel: str, send: Callable[[dict], None], stop: threading.Event,
                 tick: float = 0.3):
        super().__init__(name=f"deliver-{channel}", daemon=True)
        self.app, self.channel, self.send, self.stop, self.tick = app, channel, send, stop, tick

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                for row in self.app.outbox.pending(self.channel):
                    self.send(row)
                    self.app.outbox.mark_sent(row["id"])
            except Exception:
                log.exception("delivery on %s failed; will retry", self.channel)
                self.stop.wait(2)
            self.stop.wait(self.tick)

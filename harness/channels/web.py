"""Web channel + dashboard, standard library only.

    GET  /                  the dashboard (web_ui.html)
    GET  /api/state         inbox, outbox, timers, approvals, audit, memory, status
    GET  /api/memory/<t>    one memory note
    POST /api/say           {"text": ...}  -> inbox (source = web)
    POST /api/approve       {"id": N, "approve": true, "always": false}
    POST /api/timers/cancel {"id": N}

It binds to 127.0.0.1 by default. On a server, put it behind a private
network (Tailscale, an SSH tunnel) and set channels.web.token; requests must
then send it as the X-Harness-Token header or ?token=.
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..app import App
from ..timeutil import from_db, utcnow
from .base import Delivery, handle_control

log = logging.getLogger("harness.channel.web")
UI = Path(__file__).with_name("web_ui.html")


class WebChannel:
    name = "web"

    def __init__(self, app: App, stop: threading.Event, host: str = "127.0.0.1", port: int = 8765,
                 token: str = "", status=None, **_: Any):
        self.app = app
        self.stop = stop
        self.token = token
        self.status = status  # callable -> dict, supplied by the daemon
        # The dashboard reads the outbox straight from the database, so "delivering"
        # a web message only means marking it sent.
        self.delivery = Delivery(app, self.name, lambda row: None, stop, tick=0.5)
        handler = type("Handler", (_Handler,), {"channel": self})
        self.server = ThreadingHTTPServer((host, int(port)), handler)
        self.server.daemon_threads = True
        self.url = f"http://{host}:{self.server.server_address[1]}/"
        self.thread = threading.Thread(target=self.server.serve_forever, name="web", daemon=True)

    def start(self) -> None:
        self.delivery.start()
        self.thread.start()
        log.info("dashboard on %s", self.url)

    def shutdown(self) -> None:
        self.server.shutdown()
        self.server.server_close()  # release the port so a restart can bind it again

    # ---- state for the dashboard ------------------------------------------
    def state(self) -> dict[str, Any]:
        app = self.app
        now = utcnow()
        timers = app.timers.recent(40)
        for t in timers:
            t["due_in"] = (from_db(t["due_at"]) - now).total_seconds()
        mem = app.memory
        return {
            "name": app.name,
            "now": now.isoformat(),
            "status": self.status() if self.status else {},
            "events": app.inbox.recent(40),
            "outbox": app.outbox.recent(60),
            "timers": timers,
            "approvals": app.gate.recent_approvals(20),
            "audit": app.gate.recent_audit(40),
            "memory": {
                "instructions": mem.instructions(),
                "index": mem.index(),
                "notes": mem.notes(),
                "stats": mem.stats(),
            },
            "rules": {
                "allow": [r.text for r in app.policy.allow],
                "ask": [r.text for r in app.policy.ask],
                "deny": [r.text for r in app.policy.deny],
                "runtime": app.gate.runtime_rules(),
                "default": app.policy.default,
            },
        }


class _Handler(BaseHTTPRequestHandler):
    channel: WebChannel

    def log_message(self, fmt: str, *args: Any) -> None:  # keep the console quiet
        log.debug(fmt, *args)

    def _authorized(self) -> bool:
        token = self.channel.token
        if not token:
            return True
        query = parse_qs(urlparse(self.path).query)
        return self.headers.get("X-Harness-Token") == token or query.get("token", [""])[0] == token

    def _json(self, data: Any, code: int = 200) -> None:
        body = json.dumps(data, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode() or "{}") if n else {}

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            return self._json({"error": "unauthorized"}, 401)
        path = urlparse(self.path).path
        app = self.channel.app
        if path in {"/", "/index.html"}:
            body = UI.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/state":
            self._json(self.channel.state())
        elif path.startswith("/api/memory/"):
            topic = path.rsplit("/", 1)[-1]
            text = app.memory.read(topic)
            self._json({"topic": topic, "text": text} if text is not None else {"error": "no such note"},
                       200 if text is not None else 404)
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            return self._json({"error": "unauthorized"}, 401)
        path = urlparse(self.path).path
        app = self.channel.app
        try:
            data = self._body()
        except json.JSONDecodeError:
            return self._json({"error": "bad json"}, 400)
        if path == "/api/say":
            text = str(data.get("text", "")).strip()
            if not text:
                return self._json({"error": "empty message"}, 400)
            answer = handle_control(app, text, who="web")
            if answer is not None:
                app.outbox.post(answer, channel="web", kind="system")
                return self._json({"ok": True, "control": answer})
            event_id = app.inbox.put(text, source="web", channel="web")
            self._json({"ok": True, "event_id": event_id})
        elif path == "/api/approve":
            msg = app.gate.decide(int(data["id"]), bool(data.get("approve")), by="web",
                                  always=bool(data.get("always")))
            self._json({"ok": True, "message": msg})
        elif path == "/api/timers/cancel":
            ok = app.timers.cancel(int(data["id"]))
            self._json({"ok": ok})
        else:
            self._json({"error": "not found"}, 404)

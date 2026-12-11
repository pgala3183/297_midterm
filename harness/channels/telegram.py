"""Telegram channel (optional), standard library only.

Set TELEGRAM_BOT_TOKEN (from @BotFather) and TELEGRAM_CHAT_ID (your own chat
id), then enable [channels.telegram] in harness.toml. Messages from any other
chat are ignored. Approval requests arrive with Approve / Always / Deny
buttons.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.parse
import urllib.request
from typing import Any

from ..app import App
from .base import Delivery, handle_control

log = logging.getLogger("harness.channel.telegram")


class TelegramChannel:
    name = "telegram"

    def __init__(self, app: App, stop: threading.Event, token_env: str = "TELEGRAM_BOT_TOKEN",
                 chat_id_env: str = "TELEGRAM_CHAT_ID", **_: Any):
        self.app = app
        self.stop = stop
        self.token = os.environ.get(token_env, "")
        self.chat_id = os.environ.get(chat_id_env, "")
        if not self.token or not self.chat_id:
            raise RuntimeError(f"telegram channel needs ${token_env} and ${chat_id_env}")
        self.delivery = Delivery(app, self.name, self._send, stop, tick=1.0)
        self.poller = threading.Thread(target=self._poll, name="telegram-poll", daemon=True)

    def start(self) -> None:
        self.delivery.start()
        self.poller.start()
        log.info("telegram channel connected for chat %s", self.chat_id)

    def _api(self, method: str, payload: dict[str, Any], timeout: float = 35) -> Any:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = json.dumps(payload).encode()
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode())
        if not body.get("ok"):
            raise RuntimeError(f"telegram {method} failed: {body}")
        return body["result"]

    def _send(self, row: dict) -> None:
        text = row["text"]
        markup = None
        if row["kind"] == "approval" and row.get("meta"):
            aid = json.loads(row["meta"]).get("approval_id")
            markup = {"inline_keyboard": [[
                {"text": "Approve", "callback_data": f"approve:{aid}"},
                {"text": "Always", "callback_data": f"always:{aid}"},
                {"text": "Deny", "callback_data": f"deny:{aid}"},
            ]]}
        for i in range(0, len(text), 4000):
            payload: dict[str, Any] = {"chat_id": self.chat_id, "text": text[i:i + 4000]}
            if markup and i + 4000 >= len(text):
                payload["reply_markup"] = markup
            self._api("sendMessage", payload, timeout=20)

    def _poll(self) -> None:
        offset = int(self.app.db.kv_get("telegram_offset", 0) or 0)
        while not self.stop.is_set():
            try:
                updates = self._api("getUpdates", {"offset": offset, "timeout": 25})
            except Exception as exc:
                log.warning("telegram poll failed: %s", exc)
                self.stop.wait(5)
                continue
            for upd in updates:
                offset = upd["update_id"] + 1
                self.app.db.kv_set("telegram_offset", offset)
                try:
                    self._handle(upd)
                except Exception:
                    log.exception("telegram update failed")

    def _handle(self, upd: dict[str, Any]) -> None:
        if "callback_query" in upd:
            cq = upd["callback_query"]
            if str(cq["message"]["chat"]["id"]) != self.chat_id:
                return
            action, _, aid = cq.get("data", "").partition(":")
            answer = self.app.gate.decide(int(aid), action in {"approve", "always"}, by="telegram",
                                          always=action == "always")
            self._api("answerCallbackQuery", {"callback_query_id": cq["id"], "text": answer}, timeout=10)
            self._api("sendMessage", {"chat_id": self.chat_id, "text": answer}, timeout=10)
            return
        msg = upd.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != self.chat_id or not msg.get("text"):
            return
        answer = handle_control(self.app, msg["text"], who="telegram")
        if answer is not None:
            self._api("sendMessage", {"chat_id": self.chat_id, "text": answer}, timeout=10)
        else:
            self.app.inbox.put(msg["text"], source="telegram", channel=self.name)

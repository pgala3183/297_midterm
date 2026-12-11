"""The harness tools as an MCP server over stdio (JSON-RPC 2.0, one message per
line), written with the standard library only.

Any MCP-capable agent can use it: Claude Code (`--mcp-config`), the Claude
Agent SDK (as a stdio server), Gemini CLI, Codex, IDE agents. It also offers
`approve`, which answers Claude Code's --permission-prompt-tool with the
harness permission gate.

    python -m harness mcp

Context comes from the environment: HARNESS_HOME, HARNESS_EVENT_ID,
HARNESS_CHANNEL, HARNESS_LANE. stdout carries protocol messages only; logs go
to stderr.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

from . import __version__
from .app import App
from .config import load_config

log = logging.getLogger("harness.mcp")

APPROVE_SCHEMA = {
    "type": "object",
    "properties": {
        "tool_name": {"type": "string"},
        "input": {"type": "object"},
        "tool_use_id": {"type": "string"},
    },
    "required": ["tool_name", "input"],
}


class MCPServer:
    def __init__(self, app: App, event_id: int | None, channel: str | None, lane: str):
        self.tools = app.tools(event_id=event_id, channel=channel, lane=lane)

    def tool_list(self) -> list[dict[str, Any]]:
        out = [{"name": s.name, "description": s.description, "inputSchema": s.schema} for s in self.tools.specs()]
        out.append({
            "name": "approve",
            "description": "Internal: answers the host CLI's permission prompts using the harness gate. Do not call it yourself.",
            "inputSchema": APPROVE_SCHEMA,
        })
        return out

    def handle(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        mid = msg.get("id")
        params = msg.get("params") or {}
        if mid is None:  # notification (e.g. notifications/initialized): no reply
            return None
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "harness", "version": __version__},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tool_list()}
            elif method == "tools/call":
                result = self.call(params.get("name", ""), params.get("arguments") or {})
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}}
        except Exception as exc:  # report, never crash the agent's tool host
            log.exception("mcp request failed")
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(exc)}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "approve":
            answer = self.tools.approve_hook(str(args.get("tool_name", "")), dict(args.get("input") or {}))
            return {"content": [{"type": "text", "text": json.dumps(answer)}]}
        text = self.tools.call(name, args)
        is_error = text.startswith(("ERROR", "DENIED"))
        return {"content": [{"type": "text", "text": text}], "isError": is_error}


def serve(stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    app = App(load_config())
    event = os.environ.get("HARNESS_EVENT_ID") or None
    server = MCPServer(app, int(event) if event else None, os.environ.get("HARNESS_CHANNEL") or None,
                       os.environ.get("HARNESS_LANE") or "chat")
    for raw in stdin:
        line = raw.decode("utf-8").strip() if isinstance(raw, bytes) else raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply: dict[str, Any] | None = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            reply = server.handle(msg)
        if reply is not None:
            data = (json.dumps(reply) + "\n").encode("utf-8")
            stdout.write(data)
            stdout.flush()
    app.close()

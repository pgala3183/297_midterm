"""Brain backed by the Claude Code CLI in headless mode (`claude -p`).

The harness tools reach the CLI through an MCP server (`python -m harness mcp`,
standard library only), and the CLI's permission prompts are answered by that
server's `approve` tool via --permission-prompt-tool, which is the same gate
the other brains use. Sessions are resumed with --resume.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from typing import Any

from ..config import PROJECT_ROOT
from .base import Brain, Turn, TurnResult

log = logging.getLogger("harness.brain.claude-cli")


def mcp_config(turn: Turn) -> dict[str, Any]:
    return {
        "mcpServers": {
            "harness": {
                "command": sys.executable,
                "args": ["-m", "harness", "mcp"],
                "env": harness_env(turn),
            }
        }
    }


def harness_env(turn: Turn) -> dict[str, str]:
    return {
        "HARNESS_HOME": str(turn.home),
        "HARNESS_EVENT_ID": str(turn.event_ids[-1]) if turn.event_ids else "",
        "HARNESS_CHANNEL": turn.channel or "",
        "HARNESS_LANE": turn.lane,
        "PYTHONPATH": str(PROJECT_ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
    }


class ClaudeCLIBrain(Brain):
    name = "claude-cli"
    supports_sessions = True

    def __init__(self, binary: str = "claude", model: str | None = "claude-opus-5-5",
                 timeout_seconds: float = 1800, **_: Any):
        resolved = shutil.which(binary)
        if not resolved:
            raise RuntimeError(f"brain 'claude-cli' needs the Claude Code CLI on PATH (looked for {binary!r})")
        self.binary = resolved
        self.model = model or None
        self.timeout = float(timeout_seconds)

    def describe(self) -> str:
        return f"claude-cli ({self.model or 'default model'})"

    def run(self, turn: Turn) -> TurnResult:
        result = self._run(turn, turn.session_id)
        if result is None and turn.session_id:
            log.warning("could not resume session %s; starting fresh", turn.session_id)
            result = self._run(turn, None)
        if result is None:
            raise RuntimeError("claude CLI failed")
        return result

    def _run(self, turn: Turn, resume: str | None) -> TurnResult | None:
        cfg_path = turn.home / "data" / f"mcp-{turn.event_ids[-1] if turn.event_ids else 'x'}.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(mcp_config(turn)), encoding="utf-8")
        cmd = [
            self.binary, "-p",
            "--output-format", "json",
            "--append-system-prompt", turn.system,
            "--mcp-config", str(cfg_path),
            "--strict-mcp-config",
            "--permission-prompt-tool", "mcp__harness__approve",
            "--allowedTools", "mcp__harness",
        ]
        if self.model:
            cmd += ["--model", self.model]
        if resume:
            cmd += ["--resume", resume]
        try:
            proc = subprocess.run(
                cmd, input=turn.prompt, cwd=turn.workdir, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=self.timeout,
            )
        finally:
            cfg_path.unlink(missing_ok=True)
        try:
            data = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
        except json.JSONDecodeError:
            data = {}
        if proc.returncode != 0 and not data:
            log.error("claude exited %s: %s", proc.returncode, proc.stderr.strip()[:500])
            return None
        return TurnResult(
            text=str(data.get("result") or "").strip(),
            session_id=data.get("session_id"),
            cost_usd=data.get("total_cost_usd"),
            tool_calls=turn.tools.calls,
        )

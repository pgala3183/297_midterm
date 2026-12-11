"""Brain for any agent CLI: Gemini CLI, Codex, an Antigravity/other SDK script,
or your own. The harness runs one command per turn and uses its stdout as the
reply.

Configure in harness.toml:

    [brain.command]
    argv = ["gemini", "-p", "{prompt}"]     # {prompt} = system prompt + event text
    stdin = false                           # true: pipe the prompt to stdin instead
    timeout_seconds = 900

The agent reaches the harness tools in one of two ways:
  * over MCP: register `python -m harness mcp` in that CLI's MCP settings, or
  * from its shell: `python -m harness tool set_timer --json '{...}'`.
Both read HARNESS_HOME / HARNESS_EVENT_ID / HARNESS_CHANNEL from the
environment this brain sets, so calls are tied to the right event.

Built-in tools of the CLI itself (its own shell, file edits) are governed by
that CLI's sandbox and approval flags; the harness gate covers every harness
tool call. See docs/ARCHITECTURE.md, "Permissions across SDKs".
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from typing import Any

from .base import Brain, Turn, TurnResult
from .claude_cli import harness_env

log = logging.getLogger("harness.brain.command")


class CommandBrain(Brain):
    name = "command"
    shell_tools = True

    def __init__(self, argv: list[str] | None = None, stdin: bool = False, timeout_seconds: float = 900, **_: Any):
        if not argv:
            raise RuntimeError("brain 'command' needs brain.command.argv in harness.toml")
        self.argv = [sys.executable if a == "{python}" else a for a in argv]
        self.stdin = bool(stdin)
        self.timeout = float(timeout_seconds)

    def describe(self) -> str:
        return f"command ({' '.join(self.argv[:2])} ...)"

    def run(self, turn: Turn) -> TurnResult:
        full_prompt = f"{turn.system}\n\n---\n\n{turn.prompt}"
        argv = [a.replace("{prompt}", full_prompt) for a in self.argv]
        exe = shutil.which(argv[0]) or argv[0]
        env = {**os.environ, **harness_env(turn)}
        proc = subprocess.run(
            [exe, *argv[1:]],
            input=full_prompt if self.stdin else None,
            cwd=turn.workdir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"{argv[0]} exited {proc.returncode}: {proc.stderr.strip()[:400]}")
        return TurnResult(text=proc.stdout.strip(), tool_calls=turn.tools.calls)

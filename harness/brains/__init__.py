"""Brains: adapters from the harness to a specific agent SDK or CLI."""

from __future__ import annotations

from ..config import Config
from .base import Brain, Turn, TurnResult

BRAINS = ("scripted", "claude-sdk", "claude-cli", "command")


def make_brain(cfg: Config, name: str | None = None) -> Brain:
    name = name or cfg.get("agent.brain", "scripted")
    options = cfg.section(f"brain.{name}")
    if name == "scripted":
        from .scripted import ScriptedBrain

        return ScriptedBrain()
    if name == "claude-sdk":
        from .claude_sdk import ClaudeSDKBrain

        return ClaudeSDKBrain(**options)
    if name == "claude-cli":
        from .claude_cli import ClaudeCLIBrain

        return ClaudeCLIBrain(**options)
    if name == "command":
        from .command import CommandBrain

        return CommandBrain(**options)
    raise ValueError(f"unknown brain {name!r}; choose one of {', '.join(BRAINS)}")


__all__ = ["Brain", "Turn", "TurnResult", "make_brain", "BRAINS"]

"""The single boundary between the harness and an agent SDK.

A Brain takes one Turn (prompt, system prompt, session to resume, the
harness tools and the permission gate) and returns a TurnResult. Everything
SDK-specific lives in one subclass; swapping Claude for another engine means
writing one run() method.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..permissions import Gate
from ..tools import HarnessTools


@dataclass
class Turn:
    prompt: str                  # the inbox event(s), formatted
    messages: list[str]          # the raw event texts
    system: str                  # harness system prompt (memory included)
    lane: str                    # chat | background
    session_id: str | None       # chat session to resume, if any
    event_ids: list[int]
    channel: str | None
    tools: HarnessTools
    gate: Gate
    workdir: Path
    home: Path


@dataclass
class TurnResult:
    text: str
    session_id: str | None = None
    cost_usd: float | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


class Brain(ABC):
    name = "brain"
    supports_sessions = False
    shell_tools = False  # True: tell the agent to call harness tools via `python -m harness tool`

    @abstractmethod
    def run(self, turn: Turn) -> TurnResult:
        ...

    def describe(self) -> str:
        return self.name

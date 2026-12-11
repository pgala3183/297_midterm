"""The harness tools: the agent's only levers on the world outside its turn.

The same small set is offered to every SDK: in-process for the Claude Agent
SDK, over MCP (stdio) for Claude Code / Gemini / Codex style CLIs, and as a
shell command (`python -m harness tool NAME --json ...`) for anything that
can only run commands. Every call passes the permission gate first.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Callable

from .cron import Cron
from .timers import describe as describe_timer
from .timeutil import fmt_local, from_db, parse_when, utcnow

if TYPE_CHECKING:
    from .app import App

log = logging.getLogger("harness.tools")


@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]
    fn: Callable[..., str]


def _obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


class HarnessTools:
    def __init__(self, app: "App", event_id: int | None = None, channel: str | None = None, lane: str = "chat"):
        self.app = app
        self.event_id = event_id
        self.channel = channel
        self.lane = lane
        self.calls: list[dict[str, Any]] = []
        self._specs = {s.name: s for s in self._build()}

    # ------------------------------------------------------------------
    def specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def call(self, name: str, args: dict[str, Any] | None = None) -> str:
        args = dict(args or {})
        spec = self._specs.get(name)
        if spec is None:
            return f"ERROR: unknown tool {name!r}. Available: {', '.join(self._specs)}"
        missing = [k for k in spec.schema.get("required", []) if args.get(k) in (None, "")]
        if missing:
            return f"ERROR: {name} needs {', '.join(missing)}"
        decision = self.app.gate.check(name, args, event_id=self.event_id, channel=self._reply_channel())
        if not decision.allowed:
            result = f"DENIED: {decision.reason}. Do not retry; tell your person what you wanted to do."
        else:
            try:
                result = spec.fn(**args)
            except (ValueError, TypeError, KeyError) as exc:
                result = f"ERROR: {exc}"
        self.calls.append({"tool": name, "args": args, "result": result})
        log.info("tool    %s(%s) -> %s", name, _brief(args), result.splitlines()[0][:80] if result else "")
        return result

    def _reply_channel(self) -> str | None:
        return self.channel if self.lane == "chat" else None

    # ------------------------------------------------------------------
    def _build(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                "send_message",
                "Send a message to your person right now. In a background run this is the ONLY way they "
                "hear from you. In chat, use it for a heads-up before long work; your final reply is sent anyway.",
                _obj({"text": {"type": "string", "description": "Plain text, phone-sized."}}, ["text"]),
                self._send_message,
            ),
            ToolSpec(
                "set_timer",
                "Wake yourself up later, once. `prompt` is what you will be told when it fires: write it as an "
                "instruction to your future self (e.g. 'Remind the user to call the dentist'). Give exactly one "
                "of in_minutes, in_seconds or at ('HH:MM' or 'YYYY-MM-DD HH:MM', local time).",
                _obj(
                    {
                        "prompt": {"type": "string"},
                        "in_minutes": {"type": "number"},
                        "in_seconds": {"type": "number"},
                        "at": {"type": "string"},
                    },
                    ["prompt"],
                ),
                self._set_timer,
            ),
            ToolSpec(
                "create_schedule",
                "Wake yourself up on a recurring schedule. `cron` is 5-field cron in local time "
                "('0 9 * * 1-5' = weekdays 09:00). A person must approve new schedules.",
                _obj({"cron": {"type": "string"}, "prompt": {"type": "string"}}, ["cron", "prompt"]),
                self._create_schedule,
            ),
            ToolSpec("list_timers", "List your pending timers and schedules.", _obj({}, []), self._list_timers),
            ToolSpec(
                "cancel_timer",
                "Cancel a pending timer or schedule by id.",
                _obj({"timer_id": {"type": "integer"}}, ["timer_id"]),
                self._cancel_timer,
            ),
            ToolSpec(
                "memory_write",
                "Save something to long-term memory. topic='instructions' edits your standing orders; any other "
                "topic writes memory/notes/<topic>.md and updates its line in memory/index.md. mode='append' adds "
                "to the note, 'replace' (default) rewrites it. `summary` is the one-line index entry.",
                _obj(
                    {
                        "topic": {"type": "string"},
                        "content": {"type": "string"},
                        "summary": {"type": "string"},
                        "mode": {"type": "string", "enum": ["replace", "append"]},
                    },
                    ["topic", "content"],
                ),
                self._memory_write,
            ),
            ToolSpec(
                "memory_read",
                "Read one memory note (or 'instructions' / 'index').",
                _obj({"topic": {"type": "string"}}, ["topic"]),
                self._memory_read,
            ),
            ToolSpec(
                "memory_search",
                "Find lines in memory notes that mention any of the words in `query`.",
                _obj({"query": {"type": "string"}}, ["query"]),
                self._memory_search,
            ),
            ToolSpec("memory_list", "Show the memory index and the list of notes.", _obj({}, []), self._memory_list),
        ]

    # ---- implementations ----------------------------------------------
    def _send_message(self, text: str, channel: str | None = None) -> str:
        mid = self.app.outbox.post(
            text,
            channel=channel or self._reply_channel(),
            event_id=self.event_id,
            in_chat=self.lane == "chat",
        )
        return f"sent (outbox #{mid})"

    def _set_timer(self, prompt: str, in_minutes: float | None = None, in_seconds: float | None = None,
                   at: str | None = None) -> str:
        given = [x is not None and x != "" for x in (in_minutes, in_seconds, at)]
        if sum(given) != 1:
            raise ValueError("give exactly one of in_minutes, in_seconds or at")
        now = utcnow()
        if at:
            due = parse_when(str(at), now)
        else:
            seconds = float(in_seconds) if in_seconds not in (None, "") else float(in_minutes) * 60  # type: ignore[arg-type]
            if seconds <= 0:
                raise ValueError("the delay must be positive")
            due = now + timedelta(seconds=seconds)
        t = self.app.timers.add_once(prompt, due)
        return f"timer #{t['id']} set for {fmt_local(due)}"

    def _create_schedule(self, cron: str, prompt: str) -> str:
        Cron.parse(cron)
        t = self.app.timers.add_cron(cron, prompt)
        return f"schedule #{t['id']} created ('{t['cron']}'); next run {fmt_local(from_db(t['due_at']))}"

    def _list_timers(self) -> str:
        rows = self.app.timers.active()
        return "\n".join(describe_timer(t) for t in rows) if rows else "no pending timers"

    def _cancel_timer(self, timer_id: int) -> str:
        ok = self.app.timers.cancel(int(timer_id))
        return f"cancelled timer #{timer_id}" if ok else f"timer #{timer_id} is not pending"

    def _memory_write(self, topic: str, content: str, summary: str | None = None, mode: str = "replace") -> str:
        return self.app.memory.write(topic, content, summary=summary, mode=mode or "replace")

    def _memory_read(self, topic: str) -> str:
        text = self.app.memory.read(topic)
        return text if text is not None else f"no note called {topic!r}. Notes: {', '.join(self.app.memory.notes()) or 'none'}"

    def _memory_search(self, query: str) -> str:
        hits = self.app.memory.search(query)
        return "\n".join(f"[{t}] {line}" for t, line in hits) if hits else "nothing found"

    def _memory_list(self) -> str:
        notes = self.app.memory.notes()
        return self.app.memory.index().strip() + "\n\nnotes: " + (", ".join(notes) if notes else "none")

    # ---- for adapters: the permission-prompt hook ----------------------
    def approve_hook(self, tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
        """Answer an SDK's "may I run this tool?" question with the gate.

        Harness tools are gated inside call(), so they pass straight through here.
        """
        if tool_name.startswith("mcp__harness__"):
            return {"behavior": "allow", "updatedInput": tool_input}
        decision = self.app.gate.check(tool_name, tool_input, event_id=self.event_id, channel=self._reply_channel())
        if decision.allowed:
            return {"behavior": "allow", "updatedInput": tool_input}
        return {"behavior": "deny", "message": f"Permission denied by the harness: {decision.reason}. Do not retry."}


def _brief(args: dict[str, Any]) -> str:
    text = json.dumps(args, ensure_ascii=False)
    return text if len(text) < 60 else text[:59] + "…"

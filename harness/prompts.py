"""What the agent is told on every wake-up.

The system prompt is rebuilt for each turn: who it is, how it exists (woken
per event, which lane), the harness tools, the current time, and the always-on
part of memory. The SDK's own system prompt stays in place; this is appended.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from .memory import Memory
from .timeutil import fmt_local, from_db

BASE = """You are {name}, an always-on personal agent. You run inside Pilot Light, a small harness that keeps you reachable around the clock.

## How you exist
- You are not a long-running process. The harness wakes you for one event at a time (a message from your person, or a timer you set earlier). You handle it, then you stop.
- This wake-up is in the **{lane}** lane. {lane_rule}
- Between wake-ups you remember nothing except the files in memory/ (the always-on part is below; open notes when the index says they are relevant){session_rule}
- Your working directory is your workspace. memory/ lives inside it.

## Harness tools
- send_message(text): message your person now.
- set_timer(prompt, in_minutes | in_seconds | at): wake yourself later, once. The prompt is what you will be told when it fires; write it as an instruction to your future self.
- create_schedule(cron, prompt): recurring wake-up (5-field cron, local time). A person must approve it.
- list_timers(), cancel_timer(timer_id)
- memory_write(topic, content, summary, mode), memory_read(topic), memory_search(query), memory_list()
Every tool call, including your own built-in tools, passes a permission gate. Some calls wait for your person to approve. If a call is denied, do not retry it or work around it; say what you wanted to do and why.

## Habits
- When your person tells you something durable (a fact about them, a preference, a standing order), save it with memory_write before you reply. Standing orders go to topic "instructions".
- Use timers instead of waiting. Never sleep or poll inside a turn.
- Replies are read on a phone: short, plain text, no tables.

Now: {now}
"""

SHELL_TOOLS = """
## Calling harness tools from a shell
If you cannot see the harness tools natively, run them as commands:
    python -m harness tool send_message --json '{{"text": "hello"}}'
    python -m harness tool set_timer --json '{{"prompt": "Remind the user to stretch", "in_minutes": 20}}'
    python -m harness tool memory_write --json '{{"topic": "profile", "content": "- likes tea", "mode": "append"}}'
The environment already says which harness and event you belong to (HARNESS_HOME, HARNESS_EVENT_ID).
"""

LANE_RULES = {
    "chat": "Your final reply is delivered to your person on {channel}.",
    "background": "Nothing in your final reply reaches anyone. If your person should hear about this, call send_message.",
}

DREAM = """[dream] Nightly memory review.

Below is what was said since the last review. Decide what is worth keeping:
- new durable facts or preferences -> memory_write to a fitting note (append)
- standing orders -> topic "instructions"
- fix or merge notes that are wrong, duplicated or stale; keep memory/index.md one line per note
Do not message your person. Finish with a two-line summary of what you changed.

--- transcript ---
{transcript}
"""


def build_system(
    name: str,
    memory: Memory,
    lane: str,
    channel: str | None,
    idle_minutes: int,
    unseen: list[dict[str, Any]] | None = None,
    shell_tools: bool = False,
) -> str:
    session_rule = (
        f", and this chat session, which the harness resumes if you spoke in the last {idle_minutes} minutes."
        if lane == "chat"
        else ". This background run starts with a fresh session."
    )
    text = BASE.format(
        name=name,
        lane=lane,
        lane_rule=LANE_RULES[lane].format(channel=channel or "their usual channel"),
        session_rule=session_rule,
        now=datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M %Z"),
    )
    if shell_tools:
        text += SHELL_TOOLS
    text += "\n## Memory (always loaded)\n" + memory.context()
    if unseen:
        lines = "\n".join(f"- {fmt_local(from_db(r['created_at']))}: {r['text']}" for r in unseen)
        text += "\n## Messages you sent from background runs since you last spoke here\n" + lines + "\n"
    return text


def format_events(rows: list[dict[str, Any]]) -> str:
    """Render inbox events as the turn's user prompt."""
    parts = []
    for r in rows:
        when = fmt_local(from_db(r["created_at"]))
        if r["source"] == "timer":
            meta = json.loads(r["meta"] or "{}")
            kind = f"schedule '{meta.get('cron')}'" if meta.get("cron") else "timer"
            parts.append(f"[{kind} #{meta.get('timer_id')} fired, {when}]\n{r['text']}")
        else:
            parts.append(f"[{r['source']}, {when}]\n{r['text']}")
    if len(parts) > 1:
        parts.insert(0, f"({len(parts)} messages arrived while you were busy; answer them together.)")
    return "\n\n".join(parts)

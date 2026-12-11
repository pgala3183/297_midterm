"""A deterministic stand-in for an LLM, so the harness can be run, tested and
demoed with no model, key or network.

It understands a handful of phrases and answers them by calling the same
harness tools, through the same permission gate, that a real agent would.
It is not an agent: it only shows what the harness around one does.
"""

from __future__ import annotations

import re
import subprocess
import uuid
from datetime import datetime

from .base import Brain, Turn, TurnResult

UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
         "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
         "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600}

HELP = (
    "I'm the scripted demo brain: no LLM attached, so I only understand a few phrases:\n"
    "- remind me in 10 seconds to stretch\n"
    "- remind me at 18:30 to call mum\n"
    "- every day at 09:00 send me a briefing\n"
    "- remember that I prefer tea over coffee\n"
    "- what do you remember about me?\n"
    "- run python --version   (shell, through the permission gate)\n"
    "- write file notes/todo.md with buy milk\n"
    "- list timers / cancel timer 3\n"
    "Set agent.brain in harness.toml to claude-sdk, claude-cli or command for a real agent."
)


def _profile_topic(fact: str) -> tuple[str, str]:
    low = fact.lower()
    if re.search(r"\b(my name|i am|i'm|i live|i work|my birthday|my job|i study)\b", low):
        return "profile", "Who the user is: name, work, where they live"
    if re.search(r"\b(prefer|like|love|hate|favou?rite|enjoy|allergic)\b", low):
        return "preferences", "What the user likes and dislikes"
    return "facts", "Other things the user asked me to remember"


class ScriptedBrain(Brain):
    name = "scripted"
    supports_sessions = True

    def run(self, turn: Turn) -> TurnResult:
        session = turn.session_id or f"scripted-{uuid.uuid4().hex[:8]}"
        if turn.lane == "background":
            text = self._background(turn, turn.messages[-1])
        else:
            replies = [self._chat(turn, m) for m in turn.messages]
            text = "\n\n".join(r for r in replies if r)
        return TurnResult(text=text, session_id=session, tool_calls=turn.tools.calls)

    # ---- chat lane -----------------------------------------------------
    def _chat(self, turn: Turn, message: str) -> str:
        msg = message.strip()
        low = msg.lower().rstrip(" ?!.")
        tools = turn.tools

        if re.fullmatch(r"(hi|hello|hey|yo)( there)?( pilot)?", low):
            return "Hi! I'm awake and listening. Try 'remind me in 10 seconds to stretch', or say 'help'."
        if low in {"help", "what can you do"}:
            return HELP

        m = re.match(r"remind me in (\d+(?:\.\d+)?)\s*([a-z]+)\s+(?:to |that |about )?(.+)", msg, re.I)
        if m and m[2].lower() in UNITS:
            seconds = float(m[1]) * UNITS[m[2].lower()]
            what = m[3].strip().rstrip(".")
            out = tools.call("set_timer", {"prompt": f"Reminder for the user: {what}", "in_seconds": seconds})
            return f"OK, I'll remind you to {what}. ({out})"

        m = re.match(r"remind me at (\d{1,2}:\d{2})\s+(?:to |that |about )?(.+)", msg, re.I)
        if m:
            what = m[2].strip().rstrip(".")
            out = tools.call("set_timer", {"prompt": f"Reminder for the user: {what}", "at": m[1]})
            return f"OK, at {m[1]} I'll remind you to {what}. ({out})"

        m = re.match(r"every (\d+) minutes?\s+(?:to )?(.+)", msg, re.I)
        if m:
            return self._schedule(turn, f"*/{int(m[1])} * * * *", m[2])
        m = re.match(r"every (day|morning|evening|weekday)(?: at (\d{1,2}):(\d{2}))?\s+(?:to )?(.+)", msg, re.I)
        if m:
            hour, minute = (int(m[2]), int(m[3])) if m[2] else ((18, 0) if m[1].lower() == "evening" else (9, 0))
            days = "1-5" if m[1].lower() == "weekday" else "*"
            return self._schedule(turn, f"{minute} {hour} * * {days}", m[4])

        m = re.match(r"remember (?:that )?(.+)", msg, re.I)
        if m:
            fact = m[1].strip().rstrip(".")
            topic, summary = _profile_topic(fact)
            out = tools.call("memory_write", {"topic": topic, "content": f"- {fact}", "summary": summary, "mode": "append"})
            return f"Got it, I'll remember that. ({out})"

        m = re.match(r"what do you (?:know|remember)(?: about (.+))?", low)
        if m:
            about = (m[1] or "").strip()
            if about in {"", "me", "myself"}:
                notes = turn.tools.app.memory.notes()
                lines = []
                for n in notes:
                    body = tools.call("memory_read", {"topic": n})
                    lines += [ln for ln in body.splitlines() if ln.startswith("- ")]
                if not lines:
                    return "My memory is empty so far. Tell me something with 'remember that ...'."
                return "Here's what I remember:\n" + "\n".join(lines)
            hits = tools.call("memory_search", {"query": about})
            return f"About '{about}':\n{hits}"

        m = re.match(r"(?:run|execute|shell)[:\s]+`?(.+?)`?$", msg, re.I | re.S)
        if m:
            return self._shell(turn, m[1].strip())

        m = re.match(r"(?:write|create|save) (?:a )?(?:file|note) (?:called |named )?(\S+) (?:with|containing|saying) (.+)", msg, re.I | re.S)
        if m:
            return self._write_file(turn, m[1], m[2])

        if re.fullmatch(r"(list|show)( my)? (timers|reminders|schedules)", low):
            return tools.call("list_timers", {})
        m = re.fullmatch(r"cancel (?:timer|reminder|schedule) #?(\d+)", low)
        if m:
            return tools.call("cancel_timer", {"timer_id": int(m[1])})

        return f"(scripted brain) I heard: \"{msg}\"\n\n" + HELP

    def _schedule(self, turn: Turn, cron: str, what: str) -> str:
        what = what.strip().rstrip(".")
        out = turn.tools.call("create_schedule", {"cron": cron, "prompt": f"Scheduled task for the user: {what}"})
        if out.startswith("DENIED"):
            return f"I wanted to set up a recurring schedule ({cron}) to {what}, but it wasn't approved."
        return f"Recurring schedule set: {what}. ({out})"

    def _shell(self, turn: Turn, command: str) -> str:
        decision = turn.gate.check("Bash", {"command": command}, event_id=turn.event_ids[-1], channel=turn.channel)
        turn.tools.calls.append({"tool": "Bash", "args": {"command": command}, "result": decision.reason})
        if not decision.allowed:
            return f"I didn't run `{command}`: {decision.reason}."
        try:
            proc = subprocess.run(command, shell=True, cwd=turn.workdir, capture_output=True, text=True,
                                  timeout=60, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            return f"`{command}` timed out after 60s."
        out = (proc.stdout + proc.stderr).strip() or "(no output)"
        if len(out) > 1500:
            out = out[:1500] + "\n…(truncated)"
        return f"$ {command}\n{out}\n(exit code {proc.returncode})"

    def _write_file(self, turn: Turn, path: str, content: str) -> str:
        decision = turn.gate.check("Write", {"file_path": path, "content": content},
                                   event_id=turn.event_ids[-1], channel=turn.channel)
        turn.tools.calls.append({"tool": "Write", "args": {"file_path": path}, "result": decision.reason})
        if not decision.allowed:
            return f"I didn't write {path}: {decision.reason}."
        target = (turn.workdir / path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.strip() + "\n", encoding="utf-8")
        return f"Wrote {path} in my workspace."

    # ---- background lane -----------------------------------------------
    def _background(self, turn: Turn, prompt: str) -> str:
        tools = turn.tools
        if prompt.startswith("[dream]") or prompt.strip() == "/dream":
            return self._dream(turn)
        m = re.match(r"Reminder for the user:\s*(.+)", prompt, re.S)
        if m:
            tools.call("send_message", {"text": f"Reminder: {m[1].strip()}"})
            return "sent the reminder"
        m = re.match(r"Scheduled task for the user:\s*(.+)", prompt, re.S)
        what = (m[1] if m else prompt).strip()
        if "briefing" in what.lower():
            timers = tools.app.timers.active()
            stats = tools.app.memory.stats()
            text = (f"Briefing for {datetime.now():%A %d %B, %H:%M}: "
                    f"{len(timers)} timer(s) pending, {stats['notes']} memory note(s). Have a good one.")
        else:
            text = f"Scheduled: {what}"
        tools.call("send_message", {"text": text})
        return "sent the scheduled message"

    def _dream(self, turn: Turn) -> str:
        """Tidy memory: drop duplicate lines in notes, re-index notes that lost their index line."""
        mem = turn.tools.app.memory
        removed = 0
        for topic in mem.notes():
            body = mem.read(topic) or ""
            seen, kept, dropped = set(), [], 0
            for line in body.splitlines():
                key = line.strip().lower()
                if key.startswith("- ") and key in seen:
                    dropped += 1
                    continue
                seen.add(key)
                kept.append(line)
            removed += dropped
            if dropped:
                (mem.notes_dir / f"{topic}.md").write_text("\n".join(kept).rstrip() + "\n", encoding="utf-8")
        index = mem.index()
        reindexed = 0
        for topic in mem.notes():
            if f"(notes/{topic}.md)" not in index:
                mem._index_line(topic, None, fallback=(mem.read(topic) or topic).splitlines()[0].lstrip("# "))
                reindexed += 1
        return f"Dream done: removed {removed} duplicate line(s), re-indexed {reindexed} note(s), {len(mem.notes())} note(s) total."

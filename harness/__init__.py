"""Pilot Light: a minimal always-on agent harness.

The harness is the part that stays awake. The agent (any coding-agent SDK or
CLI) is woken for one event at a time, handles it, and stops. Five pieces sit
around it, and each lives in its own module:

    inbox.py        everything that can wake the agent (events table)
    timers.py       wake-ups the agent schedules for itself (timers table + scheduler thread)
    memory.py       plain markdown files the agent reads every turn and edits with tools
    permissions.py  policy rules, human approvals and an audit log
    outbox.py       everything the agent says, delivered by channels

worker.py runs the loop, brains/ adapts it to a specific SDK, and channels/
connect it to people (terminal, web dashboard, Telegram).
"""

__version__ = "0.1.0"

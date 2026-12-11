# Video script: "Building an always-on AI agent harness"

A plan for a 12–14 minute YouTube walkthrough and demo, with a shot list, narration and the exact commands. Adapt the narration to your own words. Everything shown runs offline with the scripted brain. The optional segment needs a Claude API key.

---

## Before you record

**Setup (5 minutes)**

```powershell
cd P:\Desktop\special_midterm
python -m harness reset --yes              # clean data/ and memory
python -m pytest -q                        # confirm all tests pass, to show later
```

**Screen layout (1920×1080)**

```
┌──────────────────────────────┬───────────────────────────────────────┐
│ Terminal A: the daemon       │                                       │
│ python -m harness run        │   Browser: http://127.0.0.1:8765      │
├──────────────────────────────┤   (the dashboard)                     │
│ Terminal B: "another device" │                                       │
│ say / approve / timers ...   │                                       │
└──────────────────────────────┴───────────────────────────────────────┘
```

- Terminal font at 16pt or larger, and browser zoom at 110%.
- Keep VS Code open in another virtual desktop for the code segments.
- Record with OBS: 1080p, 30 fps, and a separate microphone track. Use one scene for the layout above and one for VS Code full-screen.

---

## 0:00 – 0:30 · Hook

**Show:** the dashboard, mid-demo. A reminder bubble appears: *"Reminder: stretch (from background)"*.

> "That message wasn't a reply. Nobody asked the agent anything. It woke itself up, because fifteen seconds earlier it set a timer for itself. Coding agents like Claude Code don't do this out of the box: they answer a prompt and exit. In this video I'll build the small program that turns one into an always-on personal agent, and show exactly which five pieces that takes."

## 0:30 – 1:30 · The problem: agents are turns, not processes

**Show:** README, then the "core idea" table in `docs/ARCHITECTURE.md`.

> "An agent SDK runs a *turn*: prompt in, some tool calls, answer out, process gone. A personal agent needs things that outlive a turn: messages that arrive while it's asleep, reminders at 3 a.m., memory of last week, and someone making sure it doesn't run `rm -rf` while you're not looking. None of that is the model's job. It's the job of a small, boring program that never stops. I call it Pilot Light: the small flame that stays lit so the burner can fire at any moment."

## 1:30 – 3:30 · The five pieces

**Show:** the mermaid diagram in the README. Point at each box as you say it.

> "Everything the agent touches goes through five pieces.
> **One, the inbox**: a single durable queue for anything that can wake the agent. Messages from my phone, the web, the terminal, and also timers.
> **Two, timers**: the agent can't sleep inside a turn, so it writes a row that says 'wake me at nine'. A scheduler turns due rows back into inbox events.
> **Three, memory**: plain markdown files. A short index and standing instructions go into every prompt; details are read on demand.
> **Four, permissions**: every tool call goes through a gate. Allow, deny, or ask me.
> **Five, the outbox**: the agent never talks to Telegram or a terminal directly. It writes rows, and channels deliver them.
> And in the middle, the brain: the only part that knows which SDK we're using."

**Show:** `harness/` folder in VS Code: `inbox.py`, `timers.py`, `memory.py`, `permissions.py`, `outbox.py`.

> "One file per piece. The whole thing is standard-library Python, under three thousand lines with comments, and every piece is a table in one SQLite file."

## 3:30 – 5:00 · Start it: inbox → agent → outbox

**Terminal A:**

```powershell
python -m harness run
```

**Show:** the startup log (`seeded nightly dream schedule`, `dashboard on ...`, `Pilot is awake`). Then switch to the dashboard and point at the header: *daemon alive · chat lane idle · background 0/2*.

**Dashboard:** click **hi**.

> "My message became inbox row number one. The worker claimed it and woke the brain with one turn. The reply is outbox row number one, addressed to the web channel, and the web channel marked it sent. Every arrow in the diagram is a row you can see."

**Show:** Terminal A log lines: `inbox #1 web hi` → `wake chat` → `outbox #1` → `sleep chat`.

> "Wake, sleep. Between those two lines there is no agent process at all."

## 5:00 – 6:00 · Memory

**Dashboard:** click **remember that I prefer tea over coffee**. Then open the Memory panel and show the `index.md` and `notes/preferences` tabs.

**Show:** in VS Code, open `workspace/memory/index.md` and `notes/preferences.md`.

> "Memory is files, not a vector database. You can read them, edit them, diff them, back them up. The index is capped at three thousand characters because it goes into every prompt. Each night a background 'dream' run reads the day's transcript and tidies this up."

## 6:00 – 7:30 · Timers: the agent messages first

**Dashboard:** click **remind me in 15 seconds to stretch**. Point at the Timers panel countdown.

> "The agent set a timer and went to sleep. Watch the countdown."

**When it fires:** point at the Inbox panel. A new row appears: `timer · background`. Then the Outbox: *"Reminder: stretch, sent from background"*.

**Show:** Terminal A: `timer #2 fired -> inbox #5`, `wake bg`, `send_message`.

> "The scheduler never calls the agent. It inserts an inbox row and marks the timer fired, in one transaction, so a crash can't lose or double it. Timers run in a separate background lane with a fresh session, so a reminder never waits behind a long chat. And a background run is silent unless it calls `send_message`. That's why this one is flagged 'from background', and the next chat turn is told what it said."

**Optional (Terminal B):**

```powershell
python -m harness timers
```

## 7:30 – 9:30 · Permissions

**Dashboard:** click **run python --version**.

> "Allowed by a rule. It ran straight away."

Click **run python -c "print('hello from the agent')"**.

> "No rule matches, so the gate asks me. The agent's turn is now blocked on a row in the approvals table. The header says chat lane busy, one approval waiting."

**Terminal B**, to show that any device can answer:

```powershell
python -m harness approvals
python -m harness approve 1
```

> "I approved from a different process. It could equally be my phone over Telegram. The blocked turn picks it up and runs."

Click **run rm -rf notes**.

> "Deny rules win before anyone is asked."

Click **every day at 09:00 send me a briefing**. Approve with **Always** in the Permissions panel.

> "Harness actions are gated too. A recurring schedule is powerful, so creating one asks me."

**Show:** the audit log in the Permissions panel, then expand *Policy rules*. Briefly show `harness.toml` `[permissions]`.

> "Every decision is audited, including the ones that were allowed. The rules use the same syntax as Claude Code settings, and compound shell commands are judged piece by piece."

## 9:30 – 10:30 · Always on: kill it

**Dashboard:** click **remind me in 15 seconds to stretch** once more, and type `/new` so the next answer must come from memory, not the session.

**Terminal A:** kill the daemon (close the window, or Ctrl+C). The dashboard's flame turns grey: the page is still open, but nothing is serving it.

**Terminal B**, while it's down:

```powershell
python -m harness say "what do you remember about me?"
python -m harness inbox
python -m harness status
```

> "The harness is down. My message still went somewhere: it's inbox row twelve, pending. The status shows no heartbeat. And the reminder I set is coming due with nobody awake."

Wait for the reminder's due time to pass, then **Terminal A:**

```powershell
python -m harness run
```

**Show:** the log (`timer #.. fired ... (Ns after due)`, `wake chat`) and the dashboard coming back to life: the answer lists the remembered facts, and the late reminder arrives.

> "The process holds no state, so there was nothing to lose. The message waited in the inbox, the overdue timer fired once on restart, anything that was mid-turn would have gone back to the queue, and the answer came from the memory files in a brand-new session. That's the whole trick to always-on: make the always-on part stateless."

## 10:30 – 12:00 · Any SDK: the brain adapter

**Show (VS Code):** `harness/brains/base.py`: the `Turn` and `TurnResult` dataclasses.

> "This is the whole contract. The harness gives the brain one turn: the prompt, a system prompt with memory, the session to resume, and the tools. It gets back text and a session id."

**Show:** `harness/brains/claude_sdk.py`.

> "For the Claude Agent SDK that's about eighty lines. The harness tools become an in-process MCP server. `can_use_tool`, the SDK's 'may I run this?' hook, goes to the same gate. `resume` continues the chat."

**Show:** `harness/brains/command.py` and `tests/fake_agent.py`.

> "For any other agent CLI (Gemini, Codex, anything) the command brain runs one command per turn. The agent reaches the harness through MCP, or just from its shell with `python -m harness tool`. The test suite proves it with a fake agent that can only read stdin and run commands, and it still sets timers and sends messages."

**Show:** `harness.toml`, the `brain = "scripted"` line.

> "Switching engines is one line."

### Optional live segment (needs `pip install claude-agent-sdk` and an API key)

```powershell
python -m harness run --brain claude-sdk
```

Ask it, in your own words, to remember something and to remind you in one minute. Point out the `memory_write` and `set_timer` calls in the log and the gate's audit rows.

## 12:00 – 12:45 · Deploying it

**Show:** `docs/DEPLOY.md`, `deploy/pilot-light.service`, `deploy/docker-compose.yml`.

> "'Always on' only means something restarts it. systemd, Docker, or a Windows scheduled task, all included. Keep the dashboard on localhost and reach it over Tailscale or an SSH tunnel. Turn on Telegram, and approvals arrive on your phone with buttons."

## 12:45 – 13:30 · Tests and the narrated demo

**Terminal B:**

```powershell
python -m pytest -q
python scripts/demo.py --fast --no-web
```

> "Forty-four tests in about ten seconds, no network. And a narrated demo that goes through every piece and checks its own results, including a simulated crash."

## 13:30 – 14:00 · Wrap-up

> "So: an inbox, timers, memory, permissions and an outbox, around any agent SDK. What I left out on purpose: running the model in its own container, secrets, and steering a turn that's already running. The design follows avbiswas's neural-agent project, linked below; this is the minimal version. Code and docs are in the description."

---

## YouTube upload details

**Title:** I built an always-on AI agent harness (inbox, timers, memory, permissions, outbox)

**Description:**

```
An LLM agent is a turn, not a process. This video builds the small always-on harness that turns
any coding-agent SDK (Claude Agent SDK, Claude Code, Gemini CLI, Codex...) into a personal agent
that can wake itself up, remember, ask permission, and message you first.

Code: <your GitHub repo link>
Inspired by: https://github.com/avbiswas/neural-agent

Chapters
0:00 An agent that messages first
0:30 Agents are turns, not processes
1:30 The five pieces
3:30 Inbox → agent → outbox
5:00 Memory as markdown files
6:00 Timers and the background lane
7:30 Permissions: allow, ask, deny
9:30 Kill it: always-on means stateless
10:30 Any SDK: the brain adapter
12:00 Deploying it
12:45 Tests and demo
13:30 Wrap-up
```

**Tags:** ai agent, claude agent sdk, claude code, always-on agent, agent harness, llm agents, python, mcp, personal assistant

**Thumbnail idea:** the dashboard's five panels, blurred, with a big "1 2 3 4 5" overlay and the text "ALWAYS-ON AGENT".

## Shorter cut (about 3 minutes)

Hook (0:00) → five pieces diagram (0:20) → reminder fires (1:00) → approval from a second terminal (1:40) → kill and restart (2:20) → "switching SDKs is one line" (2:45).

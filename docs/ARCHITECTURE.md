# Architecture

This document follows one message, one timer and one approval through the system. It then covers the data model, the contract every SDK adapter implements, how permissions work across SDKs, and what happens when things fail.

## The core idea: the agent is not the always-on part

An LLM agent (Claude Code, Gemini CLI, Codex) is a **turn**: it gets a prompt, uses tools for a while, produces an answer and exits. A personal agent has to be there at 3 a.m. when a reminder is due, has to remember last week, and must not `rm -rf` your home directory while you sleep. None of that is the agent's job. It is the job of a small, boring program that never stops: the **harness**.

So the harness owns everything that outlives a turn:

| Outlives a turn | Owned by | Agent's view of it |
|---|---|---|
| Things that should wake the agent | **Inbox** (`events` table) | the turn's prompt |
| Things that should happen later | **Timers** (`timers` table) + scheduler | `set_timer`, `create_schedule` |
| What the agent knows | **Memory** (markdown files) | system prompt + `memory_*` tools + its own file tools |
| What the agent may do | **Permissions** (rules, `approvals`, `audit`) | some calls wait; some say DENIED |
| What the agent says | **Outbox** (`outbox` table) + channels | its final reply, `send_message` |

The agent is woken for one event, does one turn and stops. Between turns there is no process holding any state, only rows and files.

## 1. A message, end to end

```mermaid
sequenceDiagram
    autonumber
    actor P as Person
    participant CH as Channel (web/console/telegram)
    participant IN as Inbox (events)
    participant W as Worker (chat lane)
    participant B as Brain (SDK adapter)
    participant G as Gate
    participant M as Memory files
    participant OUT as Outbox
    P->>CH: "remember I prefer tea"
    CH->>IN: INSERT event (source=web, lane=chat, status=pending)
    W->>IN: claim all pending chat events (BEGIN IMMEDIATE → processing)
    W->>W: build Turn: system prompt + memory index + events + session id
    W->>B: run(turn)
    B->>G: memory_write(topic=preferences, ...)
    G-->>B: allow (rule memory_*) + audit row
    B->>M: write notes/preferences.md, update index.md
    B-->>W: TurnResult(text, session_id)
    W->>OUT: INSERT reply (channel=web)
    W->>IN: status=done, reply=...
    CH->>OUT: deliver pending rows for "web", mark sent
    OUT-->>P: "Got it."
```

Details that matter:

- **Batching.** The chat lane claims *every* pending chat message at once. Three messages typed while the agent was busy become one turn: "(3 messages arrived while you were busy; answer them together.)"
- **Sessions.** The chat session id is stored in `sessions`. It is resumed if the last turn was within `idle_session_minutes` (60, roughly how long a prompt cache stays warm), otherwise the turn starts fresh and relies on memory. `/new` forces a fresh session.
- **Slash commands** (`/new`, `/status`, `/dream`, `/help`) are answered by the harness without waking the agent.
- **Approval answers never enter the inbox.** `/approve 3` is handled by the channel directly against the `approvals` table, because the agent that asked is blocked waiting for exactly that row to change.

## 2. A timer, end to end

```mermaid
sequenceDiagram
    autonumber
    participant B as Brain (chat turn)
    participant TM as Timers table
    participant S as Scheduler thread
    participant IN as Inbox
    participant W as Worker (background lane)
    participant B2 as Brain (fresh session)
    participant OUT as Outbox
    B->>TM: set_timer("Reminder for the user: stretch", in 15s)
    Note over B: turn ends; agent is gone
    loop every tick (0.5s)
        S->>TM: SELECT due timers
    end
    S->>IN: one transaction: INSERT event (source=timer, lane=background) + mark timer fired / re-arm cron
    W->>IN: claim background event
    W->>B2: run(turn, lane=background, no session)
    B2->>OUT: send_message("Reminder: stretch")  (in_chat = 0)
    Note over OUT: next chat turn's system prompt lists messages sent from the background
```

- The scheduler **never calls the agent**. It only turns time into inbox rows, so timers get the same durability, ordering and logging as messages.
- Firing and enqueueing happen in **one transaction**. A crash between them is impossible, so a timer can't fire twice or vanish.
- Cron schedules compute the next run **from now**, not from the missed due time. A laptop that slept through six hourly runs fires once on wake-up instead of six times.
- **Background runs are silent by default.** Their final text is stored on the event row, not sent. To reach the person they must call `send_message`, which keeps idle check-ins from turning into spam. Those messages are flagged `in_chat = 0`, and the next chat turn is told about them, so the conversation knows what the agent already said.
- The harness's own maintenance (the nightly `/dream`) is just a `timers` row with `created_by = 'system'`, using the same path as the agent's timers.

## 3. An approval, end to end

```mermaid
sequenceDiagram
    autonumber
    participant B as Brain
    participant G as Gate
    participant A as approvals table
    participant OUT as Outbox
    actor P as Person (phone / dashboard / CLI)
    B->>G: Bash("pip install requests")
    G->>G: deny? no. always-rule? no. ask rule "Bash(pip install*)": ASK
    G->>A: INSERT approval #7 (pending)
    G->>OUT: "Approval needed (#7): Bash: pip install requests"
    OUT-->>P: delivered with Approve / Always / Deny
    loop poll until decided or timeout (300s)
        G->>A: status?
    end
    P->>A: /approve 7 always  (UPDATE status=approved, remember=1)
    G->>G: remember exact call as a runtime allow rule
    G-->>B: allow + audit row ("ask → allowed, by web")
```

- The person can answer from **any** process: a Telegram button, the dashboard, `python -m harness approve 7` in another terminal. The gate is polling a row, not waiting on a socket.
- **Timeout means no.** Nobody answered in 5 minutes, so the call is denied and the agent is told not to retry.
- **"Always" is narrow.** It allows that *exact* call again (escaped as a literal glob), not the whole rule.

## Data model

Everything is in `data/harness.db` (SQLite, WAL mode, `busy_timeout`, `BEGIN IMMEDIATE` for claims). Several processes can share it safely: the daemon, the CLI, and the agent's MCP server process.

| Table | Rows are | Life cycle |
|---|---|---|
| `events` | the inbox | `pending → processing → done \| failed`; `processing` is reset to `pending` on start-up |
| `outbox` | messages out | `pending → sent`; `in_chat` 0/1 for background sends |
| `timers` | one-off and cron wake-ups | `pending → fired \| cancelled`; cron rows stay `pending` and move `due_at` |
| `approvals` | questions to a person | `pending → approved \| denied \| expired`; `remember` for "always" |
| `audit` | every gate decision | append-only: verdict (allow/ask/deny) and outcome (allowed/denied) |
| `sessions` | chat session per brain | upserted after each chat turn |
| `kv` | small state | `last_channel`, `heartbeat`, `last_dream`, `runtime_allow`, `telegram_offset` |

Files:

```
workspace/                  the agent's working directory (cwd for every brain)
  memory/instructions.md    standing orders: in every prompt, capped at 2000 chars
  memory/index.md           one line per note: in every prompt, capped at 3000 chars
  memory/notes/*.md         details, read on demand
data/
  harness.db                the five pieces' state
  history/YYYY-MM-DD.md     append-only transcript (outside the workspace; input to /dream)
  harness.log               full log
```

## The Brain contract (where the SDK plugs in)

```python
class Brain:
    name: str
    supports_sessions: bool
    shell_tools: bool                       # tell the agent about `python -m harness tool ...`
    def run(self, turn: Turn) -> TurnResult: ...

@dataclass
class Turn:
    prompt: str          # the event(s), formatted
    messages: list[str]  # raw event texts
    system: str          # harness system prompt incl. memory (append it to the SDK's own)
    lane: str            # "chat" | "background"
    session_id: str | None
    event_ids: list[int]; channel: str | None
    tools: HarnessTools  # .specs() for schemas, .call(name, args), .approve_hook(tool, input)
    gate: Gate; workdir: Path; home: Path

@dataclass
class TurnResult:
    text: str; session_id: str | None; cost_usd: float | None; tool_calls: list
```

An adapter has three jobs:

1. **Expose `turn.tools`** to the agent, as SDK-native tools, MCP, or shell commands.
2. **Send the SDK's permission prompts to `turn.tools.approve_hook`**, which runs the gate, if the SDK has such a hook.
3. **Return the final text and the session id.**

The Claude Agent SDK adapter is about 80 lines.

## Permissions across SDKs

How strongly a rule is enforced depends on what the SDK lets the harness intercept:

| Brain | Harness tools | SDK built-in tools (shell, file edits, web) |
|---|---|---|
| `claude-sdk` | gated in `HarnessTools.call` | gated: `can_use_tool` → gate. `setting_sources=[]` keeps personal allow-rules out. Read-only tools that Claude Code never prompts for (Read, Glob, Grep) run without asking, as in Claude Code itself. |
| `claude-cli` | gated (MCP server runs the same code) | gated: `--permission-prompt-tool mcp__harness__approve` → gate |
| `command` | gated (`python -m harness tool` / MCP) | **not** intercepted: use that CLI's own sandbox/approval flags |
| `scripted` | gated | gated (the demo brain asks the gate before running a command or writing a file) |

The harness tools are the dangerous-to-the-world part (scheduling, messaging), and they are always gated. The `command` brain is honest about its limit. If you need hard guarantees there, run the CLI in its sandbox mode or in a container.

## Failure modes

| What fails | What happens |
|---|---|
| Process killed mid-turn | On start-up `processing` events go back to `pending`, and the turn reruns. |
| Machine asleep when timers were due | They fire on wake-up. Each cron schedule fires once and re-arms from now. |
| A channel is down (no network) | Its outbox rows stay `pending` and are delivered when it reconnects. |
| The agent throws, or the SDK errors | The event is marked `failed` with the error, and the person gets "Sorry, something went wrong". The loop continues. |
| The resumed session no longer exists | The adapter retries once with a fresh session. |
| Nobody answers an approval | It expires after `approval_timeout_seconds` and counts as a denial. |
| Two daemons on one home | The second refuses to start while the heartbeat is fresh (`--force` overrides). |
| Memory grows without bound | Index and instructions are capped. Writes past the cap return a warning, and `/dream` consolidates. |

## Concurrency model

- **Chat lane:** one thread, one turn at a time, strictly in order. A person's conversation never interleaves with itself.
- **Background lane:** a thread pool of `max_background` (2). Timers never wait behind a long chat turn, and a chat turn blocked on an approval doesn't stop reminders.
- **Scheduler, deliveries, heartbeat, web server:** small threads that only read and write rows.
- Any piece can also live in a separate process, because they communicate only through the database. The CLI and the MCP server already do.

## Extending it

- **New channel** (Slack, email, SMS): put incoming text into the inbox with `inbox.put(text, source=..., channel=...)`, call `handle_control()` first for `/approve`, and run a `Delivery(app, "slack", send_fn, stop)` thread. See `channels/telegram.py` (about 90 lines).
- **New brain**: subclass `Brain`, implement `run()`, register it in `brains/__init__.py`.
- **New harness tool**: add a `ToolSpec` in `tools.py`. Every brain, the MCP server and the shell command pick it up.
- **Event sources** (webhooks, file watchers, email): anything that can `INSERT` into `events` can wake the agent.

## What a production version would add

Following the reference project ([avbiswas/neural-agent](https://github.com/avbiswas/neural-agent)):

- **Process isolation.** Run the model in its own container with only its token and workspace: no database, no bot token, no secrets. It reaches the harness only through the MCP server.
- **Secrets** the agent can use through a wrapper but never read.
- **Steering.** Inject messages that arrive mid-turn into the running session, or answer from a forked side session while a long task runs.
- **Git-backed workspace**, with hourly commits of memory and work and an off-site backup of history.
- **Site events**: small web apps the agent builds that write notes into the inbox, coalesced with rate limits.

# Pilot Light

**A minimal always-on personal agent harness.** It shows how the pieces of an agent that lives on a server fit together: an **inbox**, **timers**, **memory**, **permissions** and an **outbox**, around any coding-agent SDK (Claude Agent SDK, Claude Code CLI, Gemini CLI, Codex, or your own).

A pilot light is the small flame that stays lit so the burner can fire at any moment. Here the harness is the pilot light and the agent is the burner. The harness runs all the time; the agent is woken for one event, does its work and stops.

- **Standard library only.** Python 3.11+, nothing to install for the harness itself.
- **Runs with no model.** A scripted demo brain lets you run, test and demo everything offline. Switch one line in `harness.toml` to use a real agent.
- **Restartable.** All state lives in one SQLite file and a folder of markdown files. Kill the process mid-turn, start it again, and nothing is lost.
- **Small.** Under 3,000 lines of Python with docstrings, plus a one-file web dashboard.

![dashboard](docs/dashboard.png)

---

## The idea in one picture

```mermaid
flowchart LR
    subgraph people [People]
        T[Terminal]
        W[Web dashboard]
        G[Telegram]
        C[CLI / scripts]
    end
    subgraph harness ["Pilot Light (always on)"]
        IN[("1 · Inbox<br/>events table")]
        TM[("2 · Timers<br/>timers table")]
        S[Scheduler]
        WK["Worker<br/>chat lane · background lane"]
        MEM[["3 · Memory<br/>markdown files"]]
        GATE{"4 · Permission gate<br/>allow · ask · deny"}
        OUT[("5 · Outbox<br/>outbox table")]
    end
    BR["Brain adapter<br/>Claude Agent SDK · Claude Code CLI<br/>any agent CLI · scripted demo"]

    people -- messages --> IN
    TM --> S -- "due timer becomes an event" --> IN
    IN --> WK -- "one Turn: prompt + memory + tools" --> BR
    BR -- "every tool call" --> GATE
    GATE -- set_timer / create_schedule --> TM
    GATE -- memory_write --> MEM
    GATE -- send_message --> OUT
    BR -- final reply --> WK --> OUT
    OUT -- delivered by channels --> people
    MEM -. "index + instructions loaded every turn" .-> WK
    GATE -. "approval request" .-> OUT
    people -. "/approve 3 · /deny 3" .-> GATE
```

The agent never talks to a person, a clock or a file directly. It reads **events** from the inbox and acts through **harness tools**. Every tool call goes through the **gate**, and everything it says goes to the **outbox**. That narrow waist is what makes it safe to leave running.

## The five pieces

| # | Piece | What it does | Where | Stored in |
|---|---|---|---|---|
| 1 | **Inbox** | One durable queue for everything that can wake the agent: messages from any channel, fired timers, maintenance jobs. Two lanes: **chat** (serial, batched, resumes the conversation) and **background** (parallel, fresh session each time). | [`harness/inbox.py`](harness/inbox.py) | `events` table |
| 2 | **Timers** | `set_timer` and `create_schedule` let an agent that only exists during a turn act later. A scheduler thread turns due timers into inbox events, in the same transaction as the timer update, so firings are never lost or doubled. Cron schedules re-arm from *now*, so a sleeping laptop fires a missed run once. | [`harness/timers.py`](harness/timers.py), [`harness/cron.py`](harness/cron.py) | `timers` table |
| 3 | **Memory** | Plain markdown in the agent's workspace: `instructions.md` (standing orders) and `index.md` (one line per note) go into every prompt and are size-capped; `notes/<topic>.md` are read on demand. A nightly `/dream` run reviews the day's transcript and tidies memory. | [`harness/memory.py`](harness/memory.py) | `workspace/memory/` |
| 4 | **Permissions** | Every tool call, whether an SDK built-in (Bash, Write, WebFetch) or a harness tool, is checked against `deny` / `ask` / `allow` rules. `ask` posts an approval request to the outbox and blocks until a person answers `/approve N`, `/approve N always` or `/deny N` (timeout means no). Every decision goes to an audit log. | [`harness/permissions.py`](harness/permissions.py) | `approvals`, `audit` tables |
| 5 | **Outbox** | Everything the agent says: chat replies, `send_message` calls from background runs, approval requests. Each channel delivers the rows addressed to it. Background messages are flagged so the next chat turn is told what was said while the chat was idle. | [`harness/outbox.py`](harness/outbox.py) | `outbox` table |

Around them:

- [`harness/worker.py`](harness/worker.py) is the loop: claim events, build the turn, wake the brain, deliver the reply.
- [`harness/brains/`](harness/brains) holds the adapters: the only SDK-specific code.
- [`harness/channels/`](harness/channels) connect people: terminal, web dashboard, Telegram.
- [`harness/mcp_stdio.py`](harness/mcp_stdio.py) serves the harness tools over MCP so any MCP-capable agent can use them.

---

## Quick start (no model needed)

```powershell
python -m harness run
```

Then open **http://127.0.0.1:8765** and click the example messages, or type in the terminal:

```
hi
remember that I prefer tea over coffee
remind me in 15 seconds to stretch
run python -c "print('hello from the agent')"    ← waits for your /approve
run rm -rf notes                                 ← refused by policy
every day at 09:00 send me a briefing            ← schedules need approval
/new                                             ← fresh session, memory stays
what do you remember about me?
/status
```

From another terminal, while the daemon runs:

```powershell
python -m harness say "remind me in 10 seconds to drink water" --wait 5
python -m harness timers
python -m harness approvals
python -m harness approve 1
python -m harness audit
python -m harness memory preferences
```

### The narrated demo

```powershell
python scripts/demo.py
```

This is a guided tour of all five pieces, with the dashboard live at http://127.0.0.1:8765. It covers a reminder that makes the agent message you first, an approval, a policy denial, a schedule with a fast-forwarded clock, a simulated crash and recovery, and a dream. Every step checks its own result, so a finished demo means each piece worked. Use `--fast` to skip the pauses.

### The video

[`video/pilot_light_demo.mp4`](video/pilot_light_demo.mp4) is a 4½-minute narrated walkthrough, with captions in `video/pilot_light_demo.srt`. It shows the five pieces, then the live dashboard: memory, a reminder that fires on its own, allow, ask and deny, a schedule, and the daemon being killed and restarted. `python video/make_video.py` records it again from scratch. It drives the real daemon and dashboard in headless Edge and uses offline Windows voices.

## Plugging in a real agent

The **brain** is the only part that knows about an SDK. Pick one in `harness.toml` (`[agent] brain = ...`) or per run with `python -m harness run --brain ...`.

| Brain | SDK | Harness tools reach the agent via | Permission prompts answered by |
|---|---|---|---|
| `scripted` | none (deterministic demo) | direct calls | the gate |
| `claude-sdk` | [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/python) for Python | in-process MCP server (`create_sdk_mcp_server`) | the gate, through `can_use_tool` |
| `claude-cli` | Claude Code CLI, headless (`claude -p`) | stdio MCP server (`python -m harness mcp`) | the gate, through `--permission-prompt-tool mcp__harness__approve` |
| `command` | any agent CLI: Gemini CLI, Codex, an Antigravity or other SDK script, your own | MCP (register `python -m harness mcp` in that CLI) or its shell: `python -m harness tool NAME --json '{...}'` | the gate for harness tools; the CLI's own sandbox for its built-in tools |

**Claude Agent SDK**

```powershell
pip install claude-agent-sdk
$env:ANTHROPIC_API_KEY = "..."      # or any auth method the Agent SDK supports
python -m harness run --brain claude-sdk
```

The adapter ([`harness/brains/claude_sdk.py`](harness/brains/claude_sdk.py)) appends the harness system prompt to the `claude_code` preset, registers the harness tools as an in-process MCP server, routes `can_use_tool` to the gate, resumes the chat session with `resume=`, and sets `setting_sources=[]` so your personal `~/.claude` allow-rules can't bypass the gate. The model defaults to `claude-opus-5-5` (`[brain.claude-sdk] model`).

**Claude Code CLI**: install Claude Code, log in once (or `claude setup-token` on a headless server), then `python -m harness run --brain claude-cli`.

**Any other agent CLI**: set the command in `harness.toml`:

```toml
[brain.command]
argv = ["gemini", "-p", "{prompt}"]   # or ["codex", "exec", "{prompt}"], or ["python", "my_agent.py"]
stdin = false                         # true pipes the prompt in (recommended on Windows)
```

The test suite proves this path with [`tests/fake_agent.py`](tests/fake_agent.py), an "agent" that can do nothing except read stdin and run shell commands. It still sets timers and sends messages through the harness.

## Harness tools

Every brain sees the same nine tools, and every call passes the gate:

| Tool | Purpose |
|---|---|
| `send_message(text)` | Message your person now. In the background lane it is the *only* way to be heard. |
| `set_timer(prompt, in_minutes \| in_seconds \| at)` | Wake yourself later, once. The prompt is a note to your future self. |
| `create_schedule(cron, prompt)` | Recurring wake-up (5-field cron, local time). Asks a person by default. |
| `list_timers()`, `cancel_timer(timer_id)` | Manage them. |
| `memory_write(topic, content, summary, mode)` | Write a note (or `instructions`) and keep the index line current. |
| `memory_read(topic)`, `memory_search(query)`, `memory_list()` | Read it back. |

## Permissions

Rules use the same shape as Claude Code settings: `Tool` or `Tool(glob)`, matched against the call's main argument (the command for Bash, the path for file tools, the URL for WebFetch). Paths inside the workspace are written `./path`, so `Write(./*)` means "anywhere in the workspace, nowhere else".

```toml
[permissions]
default = "ask"                                   # nothing matched: ask a person
allow = ["Read", "Write(./*)", "Bash(git status*)", "send_message", "set_timer", "memory_*", ...]
ask   = ["create_schedule", "WebFetch", "Bash(pip install*)", "Bash(git push*)"]
deny  = ["Bash(*rm -rf*)", "Read(*.env*)", "Read(*secret*)", ...]
```

Order: **deny**, then rules a person added with `/approve N always`, then **ask**, then **allow**, then `default`. Shell commands are split on `&&`, `||`, `;` and `|`, and the strictest piece wins. Command substitution and redirection always need a human.

## Running it for real (always on)

[`docs/DEPLOY.md`](docs/DEPLOY.md) covers running it as a **systemd** service, in **Docker** ([`deploy/`](deploy)), or as a **Windows scheduled task**. It also covers reaching the dashboard safely (bind to localhost, use Tailscale or an SSH tunnel, set `channels.web.token`) and connecting **Telegram** so the agent can reach your phone and you can approve requests from it.

## Tests

```powershell
python -m pytest -q        # 44 tests, about 10 seconds, no network
```

They cover cron parsing, policy evaluation, the gate (approve, deny, timeout, always), crash recovery, timers firing into the inbox, memory files, the full worker loop, an external CLI agent using shell tools, the MCP stdio protocol, and the dashboard API.

## Layout

```
harness/
  inbox.py  timers.py  cron.py  memory.py  permissions.py  outbox.py   ← the five pieces
  worker.py      the loop (chat lane + background lane, sessions, /commands)
  daemon.py      the always-on process (scheduler + worker + channels + heartbeat)
  tools.py       the harness tools, shared by every brain
  prompts.py     what the agent is told on each wake-up
  app.py db.py config.py history.py timeutil.py
  mcp_stdio.py   harness tools as an MCP server (stdlib JSON-RPC)
  brains/        scripted · claude_sdk · claude_cli · command
  channels/      console · web (+ web_ui.html dashboard) · telegram
scripts/demo.py  narrated, self-checking tour
video/           the narrated demo video, and make_video.py that records it
tests/           unittest/pytest suite + fake_agent.py
docs/            ARCHITECTURE.md · DEPLOY.md · VIDEO_SCRIPT.md
deploy/          systemd unit · Dockerfile · compose · Windows task
harness.toml     configuration
```

## What it deliberately leaves out

It is minimal on purpose, to keep the shape visible. Not included: process isolation between the agent and the harness (the reference project runs the model in its own container with no access to the database or tokens), secrets management, multi-user support, a vector store, streaming partial replies, or steering a running turn with new messages. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) explains where each would plug in.

## Credits

The design follows the ideas in [avbiswas/neural-agent](https://github.com/avbiswas/neural-agent) and its accompanying video: one SQLite queue for everything that wakes the agent, a scheduler that only writes rows, approvals as a tool call, memory as size-capped markdown with a nightly "dream", and the engine kept behind one function. Pilot Light is a smaller, standard-library re-telling of those ideas with a pluggable brain.

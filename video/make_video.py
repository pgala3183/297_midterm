"""Record the narrated demo video of Pilot Light, start to finish, unattended.

    python video/make_video.py                         # -> video/pilot_light_demo.mp4
    python video/make_video.py --voice "Microsoft Zira"

What it does:
  1. voices every narration segment with the offline Windows voices (video/tts.ps1)
  2. starts the real daemon (scripted brain) on a throwaway home in video/build/home
  3. drives the real dashboard in headless Edge with Playwright: it types, clicks
     Approve, kills and restarts the daemon, and waits for the harness to respond
  4. records the page through the DevTools screencast while it does that
  5. lays each voice clip at the moment its segment started, and muxes it all
     with ffmpeg (the one bundled with imageio-ffmpeg)

Everything on screen is the harness working live: replies, timers, approvals,
the crash and the restart. The script adds only the slides, the captions, a
visible cursor and the terminal panel (which shows commands it really runs).
Also writes video/pilot_light_demo.srt (captions) and video/youtube_chapters.txt.

Needs: Windows (for the voices), Microsoft Edge, `pip install playwright
imageio-ffmpeg numpy`.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BUILD = HERE / "build"
HOME = BUILD / "home"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
PORT = 8765
URL = f"http://127.0.0.1:{PORT}/"
FPS = 30
VIEW = {"width": 1440, "height": 810}  # x 4/3 device pixels = 1920x1080

# --------------------------------------------------------------------------
# The narration. "say" is what the voice reads when it differs from the caption.
# --------------------------------------------------------------------------
SEGMENTS: list[dict] = [
    {"id": "T1", "chapter": "Intro",
     "text": "This is Pilot Light: a minimal, always-on harness for a coding agent."},
    {"id": "T2",
     "text": "Coding agents like Claude Code work in turns. A prompt goes in, the agent uses some tools, an answer "
             "comes out, and the process ends. A personal agent has to outlive that. It should hear from you at any "
             "time, wake itself up later, remember what you told it, and ask before it does anything risky."},
    {"id": "P0", "chapter": "The five pieces",
     "text": "Pilot Light is the part that never stops. It's five small pieces around the agent, and all of their "
             "state lives in one SQLite database and a folder of markdown files.",
     "say": "Pilot Light is the part that never stops. It's five small pieces around the agent, and all of their "
            "state lives in one sequel-light database and a folder of markdown files."},
    {"id": "P1", "text": "One: the inbox. Every message and every timer becomes a row in a single queue. Chat runs one "
                         "turn at a time; background jobs run in parallel."},
    {"id": "P2", "text": "A worker claims an event, wakes the agent for exactly one turn, and goes back to waiting."},
    {"id": "P3", "text": "Two: timers. The agent can't sleep inside a turn, so it writes a wake-up into a table, and a "
                         "scheduler turns it back into an inbox event when it's due."},
    {"id": "P4", "text": "Three: memory. Plain markdown files. A short index goes into every prompt, and the agent "
                         "opens the full notes when it needs them."},
    {"id": "P5", "text": "Four: permissions. Every tool call is allowed, denied, or sent to a person for approval, and "
                         "every decision goes into an audit log."},
    {"id": "P6", "text": "Five: the outbox. The agent never talks to anyone directly. It writes messages, and channels "
                         "like this dashboard, the terminal, or Telegram deliver them."},
    {"id": "D1", "chapter": "The live dashboard",
     "text": "Here's the real daemon running, with its web dashboard: the conversation on the left, and a panel for "
             "each piece. For this recording the agent is the scripted demo brain, so it runs offline with no model. "
             "The harness around it is the same one that runs Claude."},
    {"id": "D2", "text": "The timers panel already has one row: the nightly dream job, a system schedule that tidies "
                         "memory at three in the morning."},
    {"id": "D3", "text": "I'll say hi. The message lands in the inbox, the worker wakes the agent for one turn, and the "
                         "reply goes to the outbox, which the dashboard delivers."},
    {"id": "D4", "chapter": "Memory",
     "text": "Now I'll ask it to remember something. The agent writes a note in the memory folder and adds a line to "
             "the index, so every future prompt starts with it."},
    {"id": "D5", "chapter": "Timers",
     "text": "Next, a reminder in twenty-five seconds. The agent can't wait that long inside a turn, so it calls set_timer "
             "and ends its turn. That countdown is just a row in the database. No process is sleeping.",
     "say": "Next, a reminder in twenty-five seconds. The agent can't wait that long inside a turn, so it calls set timer, "
            "and ends its turn. That countdown is just a row in the database. No process is sleeping."},
    {"id": "D6", "chapter": "Permissions",
     "text": "While that counts down: permissions. A command that matches an allow rule just runs, and the audit log "
             "records the decision and the rule behind it."},
    {"id": "D7", "chapter": "The agent speaks first",
     "text": "And there's the reminder. Nobody asked for it. The timer fired into the inbox, the agent woke up in the "
             "background lane, and messaged me first."},
    {"id": "D8", "chapter": "Approvals",
     "text": "This command isn't on the allow list, so the gate pauses the agent's turn and asks me. The tool call is "
             "waiting on a row in the approvals table."},
    {"id": "D9", "text": "I approve it, the command runs, and the agent reports the output."},
    {"id": "D10", "text": "And rm -rf matches a deny rule, so it's refused outright, without asking. Deny always wins.",
     "say": "And R M, dash R F, matches a deny rule, so it's refused outright, without asking. Deny always wins."},
    {"id": "D11", "text": "Recurring schedules need approval too. Once I approve, it becomes a cron row in the timers "
                          "panel, so it survives restarts."},
    {"id": "C1", "chapter": "Crash and restart",
     "text": "Now the real test. I'll kill the daemon process outright. The dashboard can't reach it any more."},
    {"id": "C2", "text": "While it's down, I send a message from the command line. That doesn't need the daemon: it "
                         "just adds a row to the inbox, and waits for the answer."},
    {"id": "C3", "text": "Then I start the daemon again. The worker finds the waiting message and answers it from "
                         "memory. All the state lives in the database, so nothing was lost."},
    {"id": "B1", "chapter": "Any agent SDK",
     "text": "The agent itself is a plug-in. The same harness runs the Claude Agent SDK, the Claude Code CLI, or any "
             "agent command-line tool, chosen with one line in harness.toml. The harness tools reach the agent over "
             "MCP or as plain shell commands, and its tool calls go through the same permission gate.",
     "say": "The agent itself is a plug-in. The same harness runs the Claude Agent SDK, the Claude Code CLI, or any "
            "agent command-line tool, chosen with one line in harness dot tommel. The harness tools reach the agent "
            "over M C P, or as plain shell commands, and its tool calls go through the same permission gate."},
    {"id": "O1", "chapter": "Wrap-up",
     "text": "That's Pilot Light: an inbox, timers, memory, permissions and an outbox, around any coding agent, always "
             "on. The code, the tests and the docs are on GitHub."},
]


@dataclass
class Seg:
    id: str
    text: str
    say: str
    chapter: str | None
    wav: Path | None = None
    duration: float = 0.0
    chunks: list[dict] = field(default_factory=list)


def chunk_caption(text: str, duration: float) -> list[dict]:
    """Split narration into caption lines, timed in proportion to their length."""
    parts: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        stack = [sentence]
        while stack:
            s = stack.pop(0)
            if len(s) <= 96:
                parts.append(s)
                continue
            cuts = [m.end() for m in re.finditer(r"[,;:] ", s)]
            if not cuts:
                parts.append(s)
                continue
            cut = min(cuts, key=lambda c: abs(c - len(s) / 2))
            stack[:0] = [s[:cut].strip(), s[cut:].strip()]
    weights = [len(p) + 6 for p in parts]
    total = sum(weights)
    return [{"text": p, "ms": int(duration * 1000 * w / total)} for p, w in zip(parts, weights)]


# --------------------------------------------------------------------------
# Voice
# --------------------------------------------------------------------------
def synthesize(segs: list[Seg], voice: str) -> None:
    tts_dir = BUILD / "tts"
    tts_dir.mkdir(parents=True, exist_ok=True)
    jobs = []
    for s in segs:
        digest = hashlib.sha1(f"{voice}|{s.say}".encode()).hexdigest()[:10]
        s.wav = tts_dir / f"{s.id}_{digest}.wav"
        if not s.wav.exists():
            jobs.append({"text": s.say, "out": str(s.wav)})
    if jobs:
        print(f"voicing {len(jobs)} segment(s) with {voice} ...")
        job_file = tts_dir / "jobs.json"
        job_file.write_text(json.dumps(jobs), encoding="utf-8")
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HERE / "tts.ps1"),
                        "-Jobs", str(job_file), "-Voice", voice], check=True)
    for s in segs:
        with wave.open(str(s.wav)) as w:
            s.duration = w.getnframes() / w.getframerate()
        s.chunks = chunk_caption(s.text, s.duration)
    total = sum(s.duration for s in segs)
    print(f"narration: {len(segs)} segments, {total:.0f}s of speech")


# --------------------------------------------------------------------------
# Screen recording: DevTools screencast frames -> constant 30 fps -> ffmpeg
# --------------------------------------------------------------------------
class Recorder:
    def __init__(self, path: Path):
        self.path = path
        self.q: queue.Queue = queue.Queue()
        self.t0: float | None = None
        self.written = 0
        self.last: bytes | None = None
        self.size: tuple[int, int] | None = None
        self.proc = subprocess.Popen(
            [FFMPEG, "-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(FPS),
             "-i", "-", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10", "-pix_fmt", "yuv420p", str(path)],
            stdin=subprocess.PIPE)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def frame(self, ts: float, data: bytes) -> None:
        self.q.put((ts, data))

    def _fill(self, until: float) -> None:
        target = int(round((until - self.t0) * FPS))
        while self.written < target:
            self.proc.stdin.write(self.last)
            self.written += 1

    def _run(self) -> None:
        while True:
            item = self.q.get()
            if item[0] == "end":
                if self.last is not None:
                    self._fill(item[1])
                    self.proc.stdin.write(self.last)
                    self.written += 1
                return
            ts, data = item
            if self.t0 is None:
                self.t0 = ts
            if self.last is not None and ts > self.t0:
                self._fill(ts)
            self.last = data

    def finish(self, end_ts: float) -> None:
        self.q.put(("end", end_ts))
        self.thread.join()
        self.proc.stdin.close()
        self.proc.wait()


# --------------------------------------------------------------------------
# Page helpers: captions, slides overlay, cursor, highlights, terminal panel
# --------------------------------------------------------------------------
OVERLAY_JS = r"""
(slidesHtml) => {
  const css = `
    main { height: calc(100vh - 58px - 88px) !important; }
    main .col section { flex: 1 !important; }
    #__cap { position: fixed; left: 0; right: 0; bottom: 0; height: 88px; z-index: 900; display: flex;
      align-items: center; justify-content: center; padding: 0 120px; text-align: center; background: #0c0e12;
      color: #f1f3f7; font: 500 23px/1.38 "Segoe UI", system-ui, sans-serif; border-top: 1px solid #2a303b; }
    #__slides { position: fixed; inset: 0; z-index: 700; border: 0; width: 100vw; height: 100vh; opacity: 0;
      pointer-events: none; transition: opacity .55s ease; background: #12151b; }
    #__slides.on { opacity: 1; }
    #__cursor { position: fixed; left: 0; top: 0; z-index: 1000; pointer-events: none; opacity: 0;
      transition: transform .75s cubic-bezier(.45,0,.2,1), opacity .3s; }
    #__cursor.on { opacity: 1; }
    .__ripple { position: fixed; z-index: 999; width: 36px; height: 36px; margin: -18px 0 0 -18px; border-radius: 50%;
      border: 3px solid #ff8a3d; pointer-events: none; animation: __rip .6s ease-out forwards; }
    @keyframes __rip { from { transform: scale(.3); opacity: 1; } to { transform: scale(1.5); opacity: 0; } }
    section.__hl { border-color: #ff8a3d !important; box-shadow: 0 0 0 2px #ff8a3d, 0 0 28px rgba(255,138,61,.30); }
    section { transition: box-shadow .4s, border-color .4s; }
    #__term { position: fixed; right: 22px; bottom: 104px; width: 780px; z-index: 800; background: #0b0d11;
      border: 1px solid #3a4150; border-radius: 10px; box-shadow: 0 18px 60px rgba(0,0,0,.6); overflow: hidden;
      font: 15px/1.55 Consolas, ui-monospace, monospace; color: #d7dce5; opacity: 0; transform: translateY(12px);
      transition: opacity .35s, transform .35s; }
    #__term.on { opacity: 1; transform: none; }
    #__term .bar { padding: 7px 14px; background: #1a1e26; color: #8d95a7; font: 13px "Segoe UI", sans-serif;
      border-bottom: 1px solid #2a303b; }
    #__term .body { padding: 10px 16px 12px; white-space: pre-wrap; overflow-wrap: anywhere; }
    #__term .cmd { color: #fff; } #__term .cmd::before { content: "PS> "; color: #ff8a3d; }
    #__term .out { color: #a9b1c1; } #__term .note { color: #6f7889; font-style: italic; }
  `;
  const st = document.createElement("style"); st.textContent = css; document.head.appendChild(st);
  const cap = document.createElement("div"); cap.id = "__cap"; document.body.appendChild(cap);
  const fr = document.createElement("iframe"); fr.id = "__slides"; fr.srcdoc = slidesHtml; document.body.appendChild(fr);
  const cur = document.createElement("div"); cur.id = "__cursor";
  cur.innerHTML = `<svg width="26" height="32" viewBox="0 0 26 32"><path d="M2 2 L2 26 L8.5 20 L13 30 L17 28.2 L12.6 18.6 L21.5 18.6 Z"
    fill="#fff" stroke="#111" stroke-width="1.8" stroke-linejoin="round"/></svg>`;
  cur.style.transform = "translate(720px, 520px)"; document.body.appendChild(cur);
  const term = document.createElement("div"); term.id = "__term";
  term.innerHTML = `<div class="bar">Windows PowerShell · P:\\Desktop\\special_midterm</div><div class="body"></div>`;
  document.body.appendChild(term);

  let capTimers = [];
  window.__cap = chunks => {
    capTimers.forEach(clearTimeout); capTimers = [];
    let t = 0;
    for (const c of chunks) { capTimers.push(setTimeout(() => cap.textContent = c.text, t)); t += c.ms; }
    capTimers.push(setTimeout(() => cap.textContent = "", t + 350));
  };
  window.__slide = id => { fr.classList.add("on"); cur.classList.remove("on"); fr.contentWindow.show(id); };
  window.__slideHl = id => fr.contentWindow.highlight(id);
  window.__slideOff = () => fr.classList.remove("on");
  window.__cursorOff = () => cur.classList.remove("on");
  window.__cursor = (x, y) => { cur.classList.add("on"); cur.style.transform = `translate(${x - 3}px, ${y - 2}px)`; };
  window.__ripple = (x, y) => { const r = document.createElement("div"); r.className = "__ripple";
    r.style.left = x + "px"; r.style.top = y + "px"; document.body.appendChild(r); setTimeout(() => r.remove(), 700); };
  window.__hl = names => document.querySelectorAll("main section").forEach(s => {
    const h = s.querySelector("h2")?.textContent || ""; s.classList.toggle("__hl", names.some(n => h.includes(n))); });
  window.__term = (kind, text) => {
    const body = term.querySelector(".body");
    if (kind === "clear") { body.innerHTML = ""; return; }
    if (kind === "hide") { term.classList.remove("on"); return; }
    term.classList.add("on");
    const line = document.createElement("div"); line.className = kind; line.textContent = text; body.appendChild(line);
    while (body.children.length > 14) body.firstChild.remove();
  };
  return new Promise(ok => { const wait = () => fr.contentWindow && fr.contentWindow.show ? ok(true) : setTimeout(wait, 50); wait(); });
}
"""


class Director:
    def __init__(self, page, segs: dict[str, Seg]):
        self.page = page
        self.segs = segs
        self.timeline: list[tuple[str, float]] = []
        self.ends: dict[str, float] = {}
        self.state: dict = {}
        self.end = 0.0

    # narration ------------------------------------------------------------
    async def narrate(self, seg_id: str, during=None, pre=None, pad: float = 0.75) -> None:
        seg = self.segs[seg_id]
        if pre:
            await pre()
        start = time.time()
        self.timeline.append((seg_id, start))
        await self.page.evaluate("c => window.__cap(c)", seg.chunks)
        task = asyncio.create_task(during()) if during else None
        await asyncio.sleep(seg.duration)
        self.ends[seg_id] = time.time()
        await asyncio.sleep(pad)
        if task:
            await asyncio.wait_for(task, 120)
        print(f"  {seg_id:<4} {seg.duration:5.1f}s  {seg.text[:70]}")

    # visuals ----------------------------------------------------------------
    async def slide(self, sid: str) -> None:
        await self.page.evaluate("id => window.__slide(id)", sid)
        await asyncio.sleep(0.7)

    async def slide_hl(self, card: str | None) -> None:
        await self.page.evaluate("id => window.__slideHl(id)", card)
        await asyncio.sleep(0.35)

    async def slide_off(self) -> None:
        await self.page.evaluate("window.__slideOff()")
        await asyncio.sleep(0.8)

    async def hl(self, *names: str) -> None:
        await self.page.evaluate("n => window.__hl(n)", list(names))

    async def term(self, kind: str, text: str = "") -> None:
        await self.page.evaluate("([k, t]) => window.__term(k, t)", [kind, text])

    async def click(self, locator) -> None:
        await locator.wait_for(state="visible", timeout=60_000)
        box = await locator.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        await self.page.evaluate("([x, y]) => window.__cursor(x, y)", [x, y])
        await asyncio.sleep(0.85)
        box = await locator.bounding_box() or box  # the dashboard re-renders; aim again
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        await self.page.evaluate("([x, y]) => window.__ripple(x, y)", [x, y])
        await self.page.mouse.click(x, y)

    async def messages(self) -> int:
        return await self.page.evaluate("document.querySelectorAll('#chat .msg').length")

    async def wait_messages(self, n: int, timeout: float = 60) -> None:
        await self.page.wait_for_function("n => document.querySelectorAll('#chat .msg').length >= n", arg=n,
                                          timeout=timeout * 1000)

    async def send(self, text: str, expect: int = 2) -> None:
        before = await self.messages()
        box = self.page.locator("#text")
        await self.click(box)
        await box.press_sequentially(text, delay=40)
        await asyncio.sleep(0.4)
        await self.page.keyboard.press("Enter")
        if expect:
            await self.wait_messages(before + expect)


# --------------------------------------------------------------------------
# The daemon (a real separate process, so it can really be killed)
# --------------------------------------------------------------------------
def harness_env() -> dict[str, str]:
    env = dict(os.environ, HARNESS_HOME=str(HOME), PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    env.pop("HARNESS_BRAIN", None)
    return env


def start_daemon(log) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-m", "harness", "run", "--no-console"], cwd=ROOT, env=harness_env(),
                            stdout=log, stderr=subprocess.STDOUT)


def port_busy() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


async def wait_http(timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_busy():
            return
        await asyncio.sleep(0.2)
    raise RuntimeError("dashboard did not come up; see video/build/daemon.log")


# --------------------------------------------------------------------------
# The film
# --------------------------------------------------------------------------
async def film(d: Director, log) -> None:
    page = d.page
    state = d.state  # holds the current daemon process

    await d.slide("title")
    await d.narrate("T1", pad=0.5)
    await d.narrate("T2", pad=0.9)

    await d.slide("pieces")
    await d.narrate("P0", pad=0.5)
    for seg_id, card in [("P1", "c-inbox"), ("P2", "c-brain"), ("P3", "c-timers"), ("P4", "c-memory"),
                         ("P5", "c-perms"), ("P6", "c-outbox")]:
        await d.narrate(seg_id, pre=lambda c=card: d.slide_hl(c), pad=0.45)
    await d.slide_hl(None)

    await d.slide_off()
    await d.narrate("D1", pad=0.4)
    await d.narrate("D2", pre=lambda: d.hl("Timers"))

    async def say_hi():
        await d.hl("Conversation")
        await d.send("hi")
        await d.hl("Conversation", "Inbox", "Outbox")
    await d.narrate("D3", during=say_hi)

    async def remember():
        await d.hl("Conversation")
        await d.send("remember that I prefer tea over coffee")
        await d.hl("Memory")
        await d.click(page.locator("#memtabs button", has_text="notes/"))
    await d.narrate("D4", during=remember)

    async def reminder():
        await d.hl("Conversation")
        await d.send("remind me in 25 seconds to stretch")
        await d.hl("Timers")
    await d.narrate("D5", during=reminder)

    async def allowed():
        await d.hl("Conversation")
        await d.send("run python --version")
        await d.hl("Permissions")
    await d.narrate("D6", during=allowed)

    async def wait_reminder():
        await d.hl()
        await page.locator(".msg.bot", has_text="Reminder").wait_for(timeout=90_000)
        await d.hl("Conversation", "Timers", "Inbox")
        await asyncio.sleep(0.6)
    await d.narrate("D7", pre=wait_reminder, pad=1.0)

    async def ask():
        await d.hl("Conversation")
        await d.send("run python -c \"print('hello from the agent')\"")
        await d.hl("Conversation", "Permissions")
    await d.narrate("D8", during=ask, pad=0.3)

    async def approve():
        before = await d.messages()
        await d.click(page.locator(".msg.appr button.yes").last)
        await d.wait_messages(before + 1)
    await d.narrate("D9", during=approve, pad=1.0)

    async def denied():
        await d.hl("Conversation")
        await d.send("run rm -rf notes")
        await d.hl("Conversation", "Permissions")
    await d.narrate("D10", during=denied, pad=1.0)

    async def schedule():
        await d.hl("Conversation")
        await d.send("every day at 09:00 send me a briefing")
        await asyncio.sleep(1.2)
        before = await d.messages()
        await d.click(page.locator(".msg.appr button.yes").last)
        await d.wait_messages(before + 1)
        await page.evaluate("""() => {
            const list = document.getElementById('timers');
            const row = [...list.querySelectorAll('.row')].find(r => r.textContent.includes('briefing'));
            if (row) list.scrollTop += row.getBoundingClientRect().top - list.getBoundingClientRect().top - 6;
        }""")
        await d.hl("Timers")
    await d.narrate("D11", during=schedule, pad=1.2)

    async def kill():
        await d.hl()
        await page.evaluate("window.__cursorOff()")
        pid = state["daemon"].pid
        await d.term("clear")
        await d.term("cmd", f"Stop-Process -Id {pid} -Force     # kill the daemon")
        subprocess.run(["powershell", "-NoProfile", "-Command", f"Stop-Process -Id {pid} -Force"], check=True)
        state["daemon"].wait(10)
        await asyncio.sleep(1.5)
        await d.hl("Conversation")
    await d.narrate("C1", during=kill, pad=1.0)

    async def queue_message():
        text = "what do you remember about me?"
        await d.term("cmd", f'python -m harness say "{text}" --wait 120')
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "harness", "say", text, "--wait", "120", cwd=ROOT, env=harness_env(),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        state["say"] = proc

        async def pump():
            async for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                if line:
                    await d.term("out", line)
        state["pump"] = asyncio.create_task(pump())
        await asyncio.sleep(1.5)
        await d.term("note", "(waiting: nothing is running to answer it)")
    await d.narrate("C2", during=queue_message, pad=1.2)

    async def restart():
        await d.term("cmd", "python -m harness run --no-console     # start it again")
        state["daemon"] = start_daemon(log)
        await wait_http()
        await asyncio.wait_for(state["say"].wait(), 60)
        await state["pump"]
        await d.hl("Conversation", "Inbox")
    await d.narrate("C3", during=restart, pad=2.0)

    await d.term("hide")
    await d.hl()
    await d.slide("brains")
    await d.narrate("B1", pad=0.8)
    await d.slide("outro")
    await d.narrate("O1", pad=2.5)
    d.end = time.time()


async def record(segs: list[Seg], raw: Path) -> tuple[Director, Recorder]:
    if port_busy():
        raise SystemExit(f"port {PORT} is in use: stop the other harness daemon first")
    shutil.rmtree(HOME, ignore_errors=True)
    HOME.mkdir(parents=True)
    shutil.copy(ROOT / "harness.toml", HOME / "harness.toml")
    log = open(BUILD / "daemon.log", "w", encoding="utf-8")
    daemon = start_daemon(log)
    await wait_http()

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="msedge", headless=True)
        ctx = await browser.new_context(viewport=VIEW, device_scale_factor=4 / 3, color_scheme="dark")
        page = await ctx.new_page()
        await page.goto(URL)
        await page.wait_for_selector("#chat")
        await page.evaluate(OVERLAY_JS, (HERE / "slides.html").read_text(encoding="utf-8"))
        await page.evaluate("window.__slide('title')")
        await asyncio.sleep(1.0)

        recorder = Recorder(raw)
        cdp = await ctx.new_cdp_session(page)

        def on_frame(params):
            ts = params["metadata"]["timestamp"]
            recorder.frame(ts, base64.b64decode(params["data"]))
            asyncio.create_task(cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]}))
        cdp.on("Page.screencastFrame", on_frame)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": 1920,
                                                "maxHeight": 1080, "everyNthFrame": 1})
        await asyncio.sleep(1.0)

        d = Director(page, {s.id: s for s in segs})
        d.state = {"daemon": daemon}
        try:
            await film(d, log)
        finally:
            await cdp.send("Page.stopScreencast")
            await asyncio.sleep(0.3)
            d.end = d.end or time.time()
            recorder.finish(d.end)
            await browser.close()
            for proc in (d.state.get("daemon"), daemon):
                if proc and proc.poll() is None:
                    proc.terminate()
                    proc.wait(10)
            log.close()
    return d, recorder


# --------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------
def fmt_srt(t: float) -> str:
    ms = int(round(max(t, 0) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def assemble(d: Director, rec: Recorder, segs: dict[str, Seg], raw: Path, out: Path) -> None:
    first = d.timeline[0][1]
    w0 = first - 0.5                      # wall-clock time of the video's first frame
    trim = w0 - rec.t0                    # where that is in the raw recording
    length = d.end - w0

    # narration track
    rates = set()
    clips = []
    for seg_id, start in d.timeline:
        with wave.open(str(segs[seg_id].wav)) as w:
            rates.add(w.getframerate())
            clips.append((start - w0, np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)))
    (sr,) = rates
    track = np.zeros(int((length + 1) * sr), dtype=np.int32)
    for offset, pcm in clips:
        i = int(offset * sr)
        track[i:i + len(pcm)] += pcm[: max(0, len(track) - i)]
    narration = BUILD / "narration.wav"
    with wave.open(str(narration), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.clip(track, -32768, 32767).astype(np.int16).tobytes())

    print("encoding the final video ...")
    subprocess.run([
        FFMPEG, "-y", "-loglevel", "error", "-ss", f"{trim:.3f}", "-i", str(raw), "-i", str(narration),
        "-t", f"{length:.3f}", "-map", "0:v", "-map", "1:a",
        "-vf", "scale=1920:1080:flags=lanczos:in_range=pc:out_range=tv,format=yuv420p", "-color_range", "tv",
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-tune", "stillimage",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-movflags", "+faststart", str(out)], check=True)

    # captions
    lines, n = [], 0
    for seg_id, start in d.timeline:
        t = start - w0
        for c in segs[seg_id].chunks:
            n += 1
            lines += [str(n), f"{fmt_srt(t)} --> {fmt_srt(t + c['ms'] / 1000)}", c["text"], ""]
            t += c["ms"] / 1000
    out.with_suffix(".srt").write_text("\n".join(lines), encoding="utf-8")

    # chapters for the YouTube description
    chapters = []
    for seg_id, start in d.timeline:
        if segs[seg_id].chapter:
            t = 0 if not chapters else int(start - w0)
            chapters.append(f"{t // 60}:{t % 60:02d} {segs[seg_id].chapter}")
    (HERE / "youtube_chapters.txt").write_text("\n".join(chapters) + "\n", encoding="utf-8")
    print(f"\nwrote {out.relative_to(ROOT)} ({out.stat().st_size / 1e6:.1f} MB, {length:.0f}s)")
    print(f"wrote {out.with_suffix('.srt').relative_to(ROOT)} and video/youtube_chapters.txt")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--voice", default="Microsoft Mark", help='a Windows OneCore voice, e.g. "Microsoft Zira"')
    ap.add_argument("--out", default=str(HERE / "pilot_light_demo.mp4"))
    args = ap.parse_args()

    BUILD.mkdir(exist_ok=True)
    segs = [Seg(s["id"], s["text"], s.get("say", s["text"]), s.get("chapter")) for s in SEGMENTS]
    synthesize(segs, args.voice)
    raw = BUILD / "raw.mp4"
    print("recording (real time) ...")
    d, rec = asyncio.run(record(segs, raw))
    assemble(d, rec, {s.id: s for s in segs}, raw, Path(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

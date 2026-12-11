"""A narrated, self-checking tour of the harness: the script to screen-record.

    python scripts/demo.py            # with pauses, and the dashboard on http://127.0.0.1:8765
    python scripts/demo.py --fast     # no pauses (also used as a smoke test)
    python scripts/demo.py --no-web

It uses a throwaway home (demo_home/) and the scripted brain, so it needs no
model or network. Every step asserts what it shows, so if the demo finishes,
each piece worked.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.app import App  # noqa: E402
from harness.brains.scripted import ScriptedBrain  # noqa: E402
from harness.config import load_config  # noqa: E402
from harness.timers import Scheduler, describe  # noqa: E402
from harness.timeutil import from_db  # noqa: E402
from harness.worker import Worker  # noqa: E402

B, DIM, CYAN, YEL, GRN, RED, MAG, RST = ("\033[1m", "\033[2m", "\033[96m", "\033[93m", "\033[92m", "\033[91m",
                                          "\033[95m", "\033[0m")
PAUSE = 1.0


def pause(mult: float = 1.0) -> None:
    time.sleep(PAUSE * mult)


def step(n: int, title: str, why: str) -> None:
    print(f"\n{B}{MAG}━━ {n}. {title} {'━' * max(0, 60 - len(title))}{RST}")
    print(f"{DIM}{why}{RST}")
    pause()


def show(label: str, text: str, color: str = "") -> None:
    body = str(text).rstrip().replace("\n", "\n      ")
    print(f"  {color}{label:<5}{RST} {body}")


class Demo:
    def __init__(self, home: Path, web: bool):
        shutil.rmtree(home, ignore_errors=True)
        overrides = {
            "agent": {"tick_seconds": 0.1},
            "permissions": {"approval_timeout_seconds": 30},
            "schedules": {"dream": ""},
        }
        self.cfg = load_config(home, overrides=overrides)
        self.web_enabled = web
        self.boot()

    def boot(self) -> None:
        self.app = App(self.cfg)
        self.stop = threading.Event()
        recovered = self.app.inbox.recover()
        self.worker = Worker(self.app, ScriptedBrain(), self.stop)
        self.scheduler = Scheduler(self.app.timers, self.stop, tick=0.1)
        self.scheduler.start()
        self.worker.start()
        self.beat = threading.Thread(target=self._heartbeat, daemon=True)
        self.beat.start()
        self.web = None
        if self.web_enabled:
            from harness.channels.web import WebChannel

            status = lambda: {  # noqa: E731
                "brain": "scripted", "heartbeat_age": 0, "chat_busy": self.worker.chat_busy,
                "background_running": self.worker.background_running, "max_background": self.worker.max_background,
            }
            for port in (8765, 0):
                try:
                    self.web = WebChannel(self.app, self.stop, port=port, status=status)
                    break
                except OSError:
                    continue
            self.web.start()
        if recovered:
            show("boot", f"recovered {recovered} unfinished event(s) from the crashed run", YEL)

    def _heartbeat(self) -> None:
        from harness.timeutil import now_db

        while not self.stop.is_set():
            self.app.db.kv_set("heartbeat", now_db())
            self.stop.wait(1)

    def shutdown(self) -> None:
        self.stop.set()
        if self.web:
            self.web.shutdown()
        self.worker.join(2)
        self.app.close()

    # ---- helpers -----------------------------------------------------
    def say(self, text: str) -> dict:
        show("you", text, B)
        event_id = self.app.inbox.put(text, source="web", channel="web")
        show("inbox", f"#{event_id} queued (lane=chat)", DIM)
        ev = self.wait(lambda: (e := self.app.inbox.get(event_id)) and e["status"] in {"done", "failed"} and e,
                       30, f"reply to {text!r}")
        show(self.app.name, ev["reply"] or ev["error"], CYAN)
        pause(0.6)
        return ev

    def approve_soon(self, approve: bool = True, always: bool = False, delay: float = 1.5) -> None:
        def run():
            row = self.wait(lambda: self.app.gate.pending(), 30, "an approval request")[0]
            show("gate", f"approval #{row['id']} is waiting: {row['summary']}", YEL)
            time.sleep(delay * (PAUSE > 0))
            verdict = "/approve" if approve else "/deny"
            show("human", f"{verdict} {row['id']}{' always' if always else ''}   (from the phone / dashboard)", YEL)
            self.app.gate.decide(row["id"], approve, by="human (demo)", always=always)

        threading.Thread(target=run, daemon=True).start()

    @staticmethod
    def wait(pred, timeout, what):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            v = pred()
            if v:
                return v
            time.sleep(0.05)
        raise SystemExit(f"{RED}demo failed: timed out waiting for {what}{RST}")

    def check(self, cond: bool, what: str) -> None:
        if not cond:
            raise SystemExit(f"{RED}demo failed: {what}{RST}")
        show("✓", what, GRN)

    # ---- the tour ----------------------------------------------------
    def run(self) -> None:
        app = self.app
        print(f"{B}Pilot Light: a minimal always-on agent harness{RST}")
        print(f"{DIM}home: {self.cfg.home}{RST}")
        if self.web:
            print(f"{B}Dashboard: {self.web.url}{RST}  (open it to watch the five pieces move)")
        pause(2)

        step(1, "INBOX → AGENT → OUTBOX", "A message is a row in the inbox. The worker wakes the agent for it; the reply is a row in the outbox.")
        ev = self.say("hi")
        out = app.outbox.pending("web")
        self.check(out and out[-1]["event_id"] == ev["id"], f"reply is outbox #{out[-1]['id']}, addressed to channel 'web'")

        step(2, "MEMORY", "The agent has no memory between wake-ups, except markdown files it writes with tools.")
        self.say("remember that my name is Alex")
        self.say("remember that I prefer tea over coffee")
        show("file", "workspace/memory/index.md:\n" + app.memory.index().strip(), DIM)
        show("file", "workspace/memory/notes/preferences.md:\n" + app.memory.read("preferences").strip(), DIM)
        self.check("tea over coffee" in app.memory.read("preferences"), "facts are on disk, indexed, and loaded into every future prompt")

        step(3, "TIMERS", "An agent that only exists during a turn can still act later: it sets a timer, the scheduler turns it into an inbox event.")
        self.say("remind me in 5 seconds to stretch")
        t = app.timers.active()[0]
        show("timer", describe(t), DIM)
        show("...", "the agent is asleep now. Waiting for the scheduler...", DIM)
        msg = self.wait(lambda: [m for m in app.outbox.recent(10) if "Reminder: stretch" in m["text"]], 20, "reminder")[0]
        bg = app.db.one("SELECT * FROM events WHERE source = 'timer' ORDER BY id DESC")
        show("inbox", f"#{bg['id']} from the scheduler (lane=background)", DIM)
        show(app.name, msg["text"] + "   (sent with send_message from a background run)", CYAN)
        self.check(msg["in_chat"] == 0, "the timer woke the agent, and it messaged first, without being asked")

        step(4, "PERMISSIONS", "Every tool call passes the gate: allow rules run, deny rules are refused, anything else waits for a person.")
        ev = self.say("run python --version")
        self.check("Python" in ev["reply"], "allowed by rule Bash(python --version)")
        self.approve_soon(approve=True)
        ev = self.say("run python -c \"print('hello from the agent')\"")
        self.check("hello from the agent" in ev["reply"], "no rule matched, so it waited for a person, who approved")
        ev = self.say("run rm -rf notes")
        self.check("didn't run" in ev["reply"], "refused by deny rule Bash(*rm -rf*), no human needed")
        print(f"  {DIM}audit log:{RST}")
        for a in reversed(app.gate.recent_audit(8)):
            color = GRN if a["outcome"] == "allowed" else RED
            show("", f"{color}{a['verdict']:<5} → {a['outcome']:<7}{RST} {a['summary'][:60]}", "")

        step(5, "SCHEDULES (and approvals for harness actions)", "Recurring wake-ups are powerful, so creating one asks a person first.")
        self.approve_soon(approve=True)
        self.say("every day at 09:00 send me a briefing")
        sched = [t for t in app.timers.active() if t["cron"]][0]
        show("timer", describe(sched), DIM)
        show("...", "fast-forwarding the clock to the next 09:00", DIM)
        pause()
        app.timers.fire_due(now=from_db(sched["due_at"]))
        brief = self.wait(lambda: [m for m in app.outbox.recent(5) if m["text"].startswith("Briefing")], 20, "briefing")[0]
        show(app.name, brief["text"], CYAN)
        self.check(app.timers.get(sched["id"])["status"] == "pending", "the schedule fired and re-armed itself for tomorrow")

        step(6, "ALWAYS ON: crash and restart", "The process holds no state. Kill it mid-turn, start it again, and nothing is lost.")
        self.say("/new")
        self.shutdown()
        show("crash", "harness process is down", RED)
        stale = App(self.cfg)
        lost = stale.inbox.put("what do you remember about me?", source="web", channel="web")
        stale.inbox.claim_chat()  # it was mid-turn when the process died
        stale.close()
        show("inbox", f"#{lost} arrived while down, and was left 'processing' by the crash", YEL)
        pause()
        self.boot()
        show("boot", "harness restarted" + (f", dashboard back on {self.web.url}" if self.web else ""), GRN)
        app = self.app
        ev = self.wait(lambda: (e := app.inbox.get(lost)) and e["status"] == "done" and e, 20, "recovered event")
        show(app.name, ev["reply"], CYAN)
        self.check("tea over coffee" in ev["reply"], "recovered, answered in a brand-new session, from memory files alone")

        step(7, "DREAMING", "A nightly background run reviews the day's transcript and tidies memory. Trigger it now with /dream.")
        app.memory.write("preferences", "- I prefer tea over coffee", mode="append")  # a duplicate to clean up
        self.say("/dream")
        dream = self.wait(lambda: (e := app.db.one("SELECT * FROM events WHERE text = '/dream' AND lane = 'background'"))
                          and e["status"] == "done" and e, 20, "dream")
        show(app.name, dream["reply"], CYAN)
        self.check("removed 1 duplicate" in dream["reply"], "memory consolidated in the background")

        counts = app.inbox.counts()
        print(f"\n{B}{GRN}Demo complete.{RST} inbox: {counts.get('done', 0)} done · outbox: {len(app.outbox.recent(500))} messages · "
              f"audit: {len(app.gate.recent_audit(500))} decisions · notes: {', '.join(app.memory.notes())}")
        print(f"{DIM}Everything is inspectable: {self.cfg.db_path}, {self.cfg.memory_dir}, {self.cfg.history_dir}{RST}")


def main() -> None:
    global PAUSE
    p = argparse.ArgumentParser()
    p.add_argument("--fast", action="store_true")
    p.add_argument("--no-web", action="store_true")
    p.add_argument("--home", default=str(ROOT / "demo_home"))
    p.add_argument("--hold", type=float, default=0, help="keep the dashboard up this many seconds at the end")
    args = p.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if os.name == "nt":
        os.system("")
    PAUSE = 0 if args.fast else 1.0
    demo = Demo(Path(args.home), web=not args.no_web)
    try:
        demo.run()
        if args.hold:
            print(f"{DIM}Dashboard stays up for {args.hold:.0f}s ...{RST}")
            time.sleep(args.hold)
    finally:
        demo.shutdown()


if __name__ == "__main__":
    main()

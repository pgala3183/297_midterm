"""The whole loop, in-process: inbox -> worker -> brain -> tools -> gate -> outbox,
with the scheduler turning timers back into inbox events."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request

from harness.brains import make_brain
from harness.brains.command import CommandBrain
from harness.brains.scripted import ScriptedBrain
from harness.timers import Scheduler
from harness.worker import Worker

from .util import PROJECT, answer_next_approval, make_app, wait_for


class Harness:
    """Scheduler + worker running against a temp home, like the daemon does."""

    def __init__(self, brain=None, overrides=None):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.app = make_app(self.tmp.name, overrides)
        self.stop = threading.Event()
        self.worker = Worker(self.app, brain or ScriptedBrain(), self.stop)
        self.scheduler = Scheduler(self.app.timers, self.stop, tick=0.05)
        self.scheduler.start()
        self.worker.start()

    def say(self, text, channel="web"):
        event_id = self.app.inbox.put(text, source=channel, channel=channel)
        ev = wait_for(lambda: (e := self.app.inbox.get(event_id)) and e["status"] in {"done", "failed"} and e,
                      timeout=20, what=f"reply to {text!r}")
        return ev

    def close(self):
        self.stop.set()
        self.worker.join(2)
        self.app.close()
        self.tmp.cleanup()


class ScriptedLoopTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.app = self.h.app

    def tearDown(self):
        self.h.close()

    def test_chat_reply_goes_to_the_outbox(self):
        ev = self.h.say("hi")
        self.assertIn("awake", ev["reply"])
        out = self.app.outbox.pending("web")
        self.assertEqual(out[-1]["event_id"], ev["id"])

    def test_memory_survives_a_new_session(self):
        self.h.say("remember that I prefer tea over coffee")
        self.assertIn("tea over coffee", self.app.memory.read("preferences"))
        first = self.app.db.one("SELECT session_id FROM sessions")["session_id"]
        self.h.say("hello")
        self.assertEqual(self.app.db.one("SELECT session_id FROM sessions")["session_id"], first)  # resumed
        self.h.say("/new")
        self.assertIsNone(self.app.db.one("SELECT session_id FROM sessions"))
        ev = self.h.say("what do you remember about me?")
        self.assertIn("tea over coffee", ev["reply"])

    def test_timer_wakes_the_agent_and_it_messages_from_the_background(self):
        seen_systems = []
        original = self.h.worker.brain.run

        def spy(turn):
            seen_systems.append(turn.system)
            return original(turn)

        self.h.worker.brain.run = spy
        self.h.say("remind me in 1 second to stretch")
        msg = wait_for(lambda: [m for m in self.app.outbox.pending("web") if "Reminder: stretch" in m["text"]],
                       timeout=10, what="the reminder")[0]
        self.assertEqual(msg["in_chat"], 0)  # sent from a background run
        bg = wait_for(lambda: (e := self.app.db.one("SELECT * FROM events WHERE source = 'timer'")) and
                      e["status"] == "done" and e, what="timer event done")
        self.assertEqual(bg["lane"], "background")
        # The next chat turn is told what was sent while the chat was "asleep".
        self.h.say("hello")
        self.assertIn("Reminder: stretch", seen_systems[-1].split("Messages you sent from background runs")[1])
        self.assertEqual(self.app.outbox.take_unseen(), [])

    def test_shell_allowed_asked_and_denied(self):
        ev = self.h.say("run python --version")
        self.assertIn("Python 3", ev["reply"])
        answer_next_approval(self.app, approve=True)
        ev = self.h.say("run python -c \"print(6*7)\"")
        self.assertIn("42", ev["reply"])
        ev = self.h.say("run rm -rf notes")
        self.assertIn("didn't run", ev["reply"])
        outcomes = [(a["tool"], a["verdict"], a["outcome"]) for a in reversed(self.app.gate.recent_audit())]
        self.assertEqual(outcomes, [("Bash", "allow", "allowed"), ("Bash", "ask", "allowed"), ("Bash", "deny", "denied")])

    def test_schedule_needs_approval(self):
        answer_next_approval(self.app, approve=False)
        ev = self.h.say("every day at 09:00 send me a briefing")
        self.assertIn("wasn't approved", ev["reply"])
        self.assertEqual(self.app.timers.active(), [])
        answer_next_approval(self.app, approve=True)
        self.h.say("every day at 09:00 send me a briefing")
        self.assertEqual(self.app.timers.active()[0]["cron"], "0 9 * * *")

    def test_dream_command_runs_in_the_background(self):
        self.app.memory.write("facts", "- a\n- a\n- b")
        self.h.say("/dream")
        dream = wait_for(lambda: (e := self.app.db.one("SELECT * FROM events WHERE text = '/dream' AND lane = 'background'")) and
                         e["status"] == "done" and e, what="dream")
        self.assertIn("removed 1 duplicate", dream["reply"])
        self.assertIsNotNone(self.app.db.kv_get("last_dream"))

    def test_batching_while_busy(self):
        # Two messages that arrive together are answered in one turn.
        from harness.inbox import insert_event

        with self.app.db.tx() as c:
            insert_event(c, "hi", "web", "web")
            insert_event(c, "help", "web", "web")
        wait_for(lambda: self.app.inbox.counts().get("done", 0) >= 2, what="both done")
        replies = [r["reply"] for r in self.app.db.query("SELECT reply FROM events ORDER BY id")]
        self.assertEqual(replies[0], replies[1])  # same turn, same reply


class AnySDKTests(unittest.TestCase):
    """A different "SDK": an external CLI that only talks to the harness through its shell."""

    def test_command_brain_with_shell_tools(self):
        brain = CommandBrain(argv=["{python}", str(PROJECT / "tests" / "fake_agent.py")], stdin=True, timeout_seconds=60)
        h = Harness(brain=brain)
        try:
            ev = h.say("remind me in 1 seconds to drink water")
            self.assertIn("fake-agent set a timer", ev["reply"])
            self.assertIn(f"[event {ev['id']}]", ev["reply"])  # the tool call was tied to this event
            wait_for(lambda: [m for m in h.app.outbox.pending("web") if "Reminder: drink water" in m["text"]],
                     timeout=20, what="reminder via the fake agent")
        finally:
            h.close()

    def test_unknown_brain(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app = make_app(tmp, {"agent": {"brain": "nope"}})
            with self.assertRaises(ValueError):
                make_brain(app.cfg)
            app.close()


class MCPServerTests(unittest.TestCase):
    def test_stdio_protocol(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            env = {**os.environ, "HARNESS_HOME": tmp, "HARNESS_CHANNEL": "web", "PYTHONPATH": str(PROJECT)}
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "send_message", "arguments": {"text": "hello over MCP"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "approve", "arguments": {"tool_name": "Bash", "input": {"command": "echo ok"}}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "approve", "arguments": {"tool_name": "Bash", "input": {"command": "rm -rf /"}}}},
                {"jsonrpc": "2.0", "id": 6, "method": "nope"},
            ]
            proc = subprocess.run([sys.executable, "-m", "harness", "mcp"], input="\n".join(json.dumps(r) for r in reqs) + "\n",
                                  capture_output=True, text=True, env=env, cwd=PROJECT, timeout=60)
            replies = {r["id"]: r for r in map(json.loads, proc.stdout.splitlines())}
            self.assertEqual(sorted(replies), [1, 2, 3, 4, 5, 6])  # no reply to the notification
            self.assertEqual(replies[1]["result"]["serverInfo"]["name"], "harness")
            names = [t["name"] for t in replies[2]["result"]["tools"]]
            self.assertIn("set_timer", names)
            self.assertIn("approve", names)
            self.assertIn("sent (outbox #1)", replies[3]["result"]["content"][0]["text"])
            self.assertEqual(json.loads(replies[4]["result"]["content"][0]["text"])["behavior"], "allow")
            self.assertEqual(json.loads(replies[5]["result"]["content"][0]["text"])["behavior"], "deny")
            self.assertEqual(replies[6]["error"]["code"], -32601)
            app = make_app(tmp)
            self.assertEqual(app.outbox.pending("web")[0]["text"], "hello over MCP")
            app.close()


class WebChannelTests(unittest.TestCase):
    def test_dashboard_api(self):
        from harness.channels.web import WebChannel

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app = make_app(tmp)
            stop = threading.Event()
            web = WebChannel(app, stop, host="127.0.0.1", port=0, token="s3cret", status=lambda: {"brain": "x"})
            web.start()
            try:
                def call(path, body=None, token="s3cret"):
                    req = urllib.request.Request(web.url.rstrip("/") + path, method="POST" if body else "GET",
                                                 data=json.dumps(body).encode() if body else None,
                                                 headers={"X-Harness-Token": token, "Content-Type": "application/json"})
                    try:
                        with urllib.request.urlopen(req, timeout=5) as r:
                            return r.status, r.read()
                    except urllib.error.HTTPError as e:
                        return e.code, e.read()

                self.assertEqual(call("/api/state", token="wrong")[0], 401)
                code, body = call("/")
                self.assertEqual(code, 200)
                self.assertIn(b"Pilot Light", body)
                code, body = call("/api/say", {"text": "hello from the web"})
                self.assertEqual(code, 200)
                self.assertEqual(app.inbox.recent(1)[0]["text"], "hello from the web")
                state = json.loads(call("/api/state")[1])
                self.assertEqual(state["status"]["brain"], "x")
                self.assertEqual(state["events"][0]["source"], "web")
            finally:
                stop.set()
                web.shutdown()
                app.close()


if __name__ == "__main__":
    unittest.main()

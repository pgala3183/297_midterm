import tempfile
import unittest
from datetime import timedelta

from harness.timeutil import from_db, to_db, utcnow

from .util import make_app


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.app = make_app(self.tmp.name)

    def tearDown(self):
        self.app.close()
        self.tmp.cleanup()


class InboxOutboxTests(Base):
    def test_lanes_and_batching(self):
        a = self.app.inbox.put("one", source="web", channel="web")
        b = self.app.inbox.put("two", source="web", channel="web")
        t = self.app.inbox.put("timer thing", source="timer")
        batch = self.app.inbox.claim_chat()
        self.assertEqual([r["id"] for r in batch], [a, b])
        self.assertEqual(self.app.inbox.claim_chat(), [])
        bg = self.app.inbox.claim_background()
        self.assertEqual((bg["id"], bg["lane"]), (t, "background"))
        self.assertIsNone(self.app.inbox.claim_background())

    def test_crash_recovery(self):
        e = self.app.inbox.put("hello", source="console", channel="console")
        self.app.inbox.claim_chat()
        self.assertEqual(self.app.inbox.get(e)["status"], "processing")
        self.assertEqual(self.app.inbox.recover(), 1)  # the process "died" mid-turn
        self.assertEqual([r["id"] for r in self.app.inbox.claim_chat()], [e])

    def test_last_channel_routing(self):
        self.assertEqual(self.app.outbox.last_channel(), "console")
        self.app.inbox.put("hi", source="telegram", channel="telegram")
        self.app.inbox.put("from a script", source="cli", channel="cli")  # one-shot, doesn't count
        self.assertEqual(self.app.outbox.last_channel(), "telegram")
        mid = self.app.outbox.post("ping")
        self.assertEqual(self.app.outbox.pending("telegram")[0]["id"], mid)

    def test_outbox_delivery_and_unseen(self):
        m1 = self.app.outbox.post("from background", channel="web", in_chat=False)
        self.app.outbox.post("in chat", channel="web")
        self.assertEqual(len(self.app.outbox.pending("web")), 2)
        self.app.outbox.mark_sent(m1)
        self.assertEqual(len(self.app.outbox.pending("web")), 1)
        self.assertEqual([r["text"] for r in self.app.outbox.take_unseen()], ["from background"])
        self.assertEqual(self.app.outbox.take_unseen(), [])


class TimerTests(Base):
    def test_one_off_fires_once_into_the_inbox(self):
        t = self.app.timers.add_once("Reminder for the user: stretch", utcnow() + timedelta(seconds=5))
        self.assertEqual(self.app.timers.fire_due(), [])
        fired = self.app.timers.fire_due(now=utcnow() + timedelta(seconds=6))
        self.assertEqual([f["id"] for f in fired], [t["id"]])
        ev = self.app.inbox.claim_background()
        self.assertEqual((ev["source"], ev["text"]), ("timer", "Reminder for the user: stretch"))
        self.assertEqual(self.app.timers.get(t["id"])["status"], "fired")
        self.assertEqual(self.app.timers.fire_due(now=utcnow() + timedelta(hours=1)), [])

    def test_cron_advances_and_missed_runs_fire_once(self):
        t = self.app.timers.add_cron("*/5 * * * *", "check things")
        later = utcnow() + timedelta(hours=3)  # the machine slept for three hours
        fired = self.app.timers.fire_due(now=later)
        self.assertEqual(len(fired), 1)
        row = self.app.timers.get(t["id"])
        self.assertEqual(row["status"], "pending")
        self.assertGreater(from_db(row["due_at"]), later)
        self.assertEqual(row["fire_count"], 1)

    def test_cancel_and_cap(self):
        app = self.app
        app.timers.max_schedules = 2
        a = app.timers.add_cron("0 9 * * *", "a")
        app.timers.add_cron("0 10 * * *", "b")
        with self.assertRaises(ValueError):
            app.timers.add_cron("0 11 * * *", "c")
        self.assertTrue(app.timers.cancel(a["id"]))
        self.assertFalse(app.timers.cancel(a["id"]))
        app.timers.add_cron("0 11 * * *", "c")

    def test_tool_validation(self):
        tools = self.app.tools()
        self.assertTrue(tools.call("set_timer", {"prompt": "x"}).startswith("ERROR"))
        self.assertTrue(tools.call("set_timer", {"prompt": "x", "in_seconds": -3}).startswith("ERROR"))
        self.assertTrue(tools.call("set_timer", {"prompt": "x", "at": "nonsense"}).startswith("ERROR"))
        self.assertIn("timer #", tools.call("set_timer", {"prompt": "x", "at": "23:59"}))
        self.assertIn("timer #", tools.call("set_timer", {"prompt": "x", "in_minutes": "2"}))


class MemoryTests(Base):
    def test_write_append_index_read(self):
        mem = self.app.memory
        mem.write("Preferences", "- likes tea", summary="what the user likes", mode="append")
        mem.write("preferences", "- hates mornings", mode="append")
        self.assertEqual(mem.notes(), ["preferences"])
        body = mem.read("preferences")
        self.assertIn("likes tea", body)
        self.assertIn("hates mornings", body)
        index = mem.index()
        self.assertEqual(index.count("(notes/preferences.md)"), 1)
        self.assertIn("[preferences]", mem.context())

    def test_search_and_delete(self):
        mem = self.app.memory
        mem.write("profile", "- name is Alex\n- lives in San Jose", summary="who")
        hits = mem.search("where does alex live")
        self.assertTrue(any("San Jose" in line for _, line in hits))
        self.assertTrue(mem.delete("profile"))
        self.assertNotIn("profile", mem.index())

    def test_instructions_and_caps(self):
        mem = self.app.memory
        out = mem.write("instructions", "- always reply in English", mode="append")
        self.assertIn("always reply in English", mem.instructions())
        self.assertNotIn("WARNING", out)
        out = mem.write("instructions", "x" * (mem.instructions_cap + 10))
        self.assertIn("WARNING", out)
        self.assertTrue(mem.over_limits())

    def test_memory_tools_go_through_the_gate(self):
        tools = self.app.tools()
        tools.call("memory_write", {"topic": "facts", "content": "- the sky is blue"})
        self.assertIn("sky is blue", tools.call("memory_read", {"topic": "facts"}))
        self.assertEqual(self.app.gate.recent_audit()[0]["tool"], "memory_read")


class TimeTests(unittest.TestCase):
    def test_db_round_trip(self):
        now = utcnow()
        self.assertEqual(from_db(to_db(now)), now)


if __name__ == "__main__":
    unittest.main()

import tempfile
import time
import unittest
from pathlib import Path

from harness.config import DEFAULTS
from harness.permissions import Policy

from .util import answer_next_approval, make_app


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp())
        self.p = Policy.from_config(DEFAULTS["permissions"], workspace=self.ws)

    def v(self, tool, **args):
        return self.p.evaluate(tool, args)[0]

    def test_basic_verdicts(self):
        self.assertEqual(self.v("Bash", command="python --version"), "allow")
        self.assertEqual(self.v("Bash", command="pip install requests"), "ask")
        self.assertEqual(self.v("Bash", command="rm -rf notes"), "deny")
        self.assertEqual(self.v("Bash", command="curl https://example.com"), "ask")  # default
        self.assertEqual(self.v("send_message", text="hi"), "allow")
        self.assertEqual(self.v("memory_write", topic="x", content="y"), "allow")
        self.assertEqual(self.v("create_schedule", cron="0 9 * * *", prompt="x"), "ask")

    def test_compound_commands_take_the_strictest_part(self):
        self.assertEqual(self.v("Bash", command="echo hi && curl http://x"), "ask")
        self.assertEqual(self.v("Bash", command="echo hi; rm -rf /"), "deny")
        self.assertEqual(self.v("Bash", command="git status && git diff"), "allow")

    def test_substitution_and_redirection_need_a_human(self):
        self.assertEqual(self.v("Bash", command="echo $(cat ~/.ssh/id_rsa)"), "ask")
        self.assertEqual(self.v("Bash", command="echo hi > /etc/passwd"), "ask")

    def test_paths_inside_and_outside_workspace(self):
        self.assertEqual(self.v("Write", file_path=str(self.ws / "notes" / "a.md")), "allow")
        self.assertEqual(self.v("Write", file_path="notes/a.md"), "allow")  # relative = inside
        outside = str(self.ws.parent / "elsewhere.txt")
        self.assertEqual(self.v("Write", file_path=outside), "ask")
        self.assertEqual(self.v("Write", file_path=str(self.ws / "../escape.txt")), "ask")
        self.assertEqual(self.v("Read", file_path=str(self.ws / ".env")), "deny")

    def test_runtime_rules_beat_ask_but_not_deny(self):
        rules = ["Bash(pip install requests)", "Bash(rm -rf notes)"]
        self.assertEqual(self.p.evaluate("Bash", {"command": "pip install requests"}, rules)[0], "allow")
        self.assertEqual(self.p.evaluate("Bash", {"command": "pip install numpy"}, rules)[0], "ask")
        self.assertEqual(self.p.evaluate("Bash", {"command": "rm -rf notes"}, rules)[0], "deny")


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.app = make_app(self.tmp.name, {"permissions": {"approval_timeout_seconds": 1.5}})

    def tearDown(self):
        self.app.close()
        self.tmp.cleanup()

    def test_allow_and_deny_are_immediate_and_audited(self):
        self.assertTrue(self.app.gate.check("Bash", {"command": "echo hi"}).allowed)
        d = self.app.gate.check("Bash", {"command": "rm -rf /"})
        self.assertFalse(d.allowed)
        audit = self.app.gate.recent_audit()
        self.assertEqual([a["outcome"] for a in audit], ["denied", "allowed"])

    def test_ask_waits_for_a_person(self):
        answer_next_approval(self.app, approve=True)
        d = self.app.gate.check("Bash", {"command": "pip install requests"}, channel="web")
        self.assertTrue(d.allowed)
        msgs = self.app.outbox.pending("web")
        self.assertEqual(msgs[0]["kind"], "approval")
        self.assertIn("/approve", msgs[0]["text"])

    def test_denied_by_person(self):
        answer_next_approval(self.app, approve=False)
        d = self.app.gate.check("Bash", {"command": "pip install requests"})
        self.assertFalse(d.allowed)
        self.assertIn("denied", d.reason)

    def test_timeout_means_no(self):
        t0 = time.monotonic()
        d = self.app.gate.check("Bash", {"command": "pip install requests"})
        self.assertFalse(d.allowed)
        self.assertGreaterEqual(time.monotonic() - t0, 1.4)
        self.assertEqual(self.app.gate.recent_approvals()[0]["status"], "expired")

    def test_always_is_remembered_for_that_exact_call(self):
        answer_next_approval(self.app, approve=True, always=True)
        self.assertTrue(self.app.gate.check("Bash", {"command": "pip install requests"}).allowed)
        # No human this time: the remembered rule allows it straight away.
        self.assertTrue(self.app.gate.check("Bash", {"command": "pip install requests"}).allowed)
        self.assertFalse(self.app.gate.pending())

    def test_decide_twice(self):
        answer_next_approval(self.app, approve=True)
        d = self.app.gate.check("WebFetch", {"url": "https://example.com"})
        self.assertIn("already approved", self.app.gate.decide(d.approval_id, False))


if __name__ == "__main__":
    unittest.main()

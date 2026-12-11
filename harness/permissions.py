"""PERMISSIONS: policy rules, human approvals and an audit log.

Every tool call the agent makes, whether an SDK built-in (Bash, Write,
WebFetch...) or a harness tool (send_message, create_schedule...), goes through
Gate.check() before it runs:

    deny rule matches          -> refused, logged
    "always" rule from a human -> allowed, logged
    ask rule matches           -> an approval request goes to the outbox;
    or nothing matches and        the call waits until a person answers
    default = "ask"               /approve N or /deny N (timeout = deny)
    allow rule matches         -> allowed, logged

Rules use the same shape as Claude Code settings: `Tool` or
`Tool(glob)`, where the glob is matched against the call's main argument
(Bash: the command, Read/Write/Edit: the path, WebFetch: the URL, ...).
File paths inside the agent's workspace are written `./relative/path`, so
`Write(./*)` means "anywhere in the workspace" and nothing outside it.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .db import Database
from .outbox import Outbox
from .timeutil import now_db

log = logging.getLogger("harness.gate")

SUBJECT_KEYS = {
    "Bash": "command",
    "Read": "file_path",
    "Write": "file_path",
    "Edit": "file_path",
    "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
    "WebFetch": "url",
    "WebSearch": "query",
    "Glob": "pattern",
    "Grep": "pattern",
    "LS": "path",
    "send_message": "text",
    "set_timer": "prompt",
    "create_schedule": "cron",
    "cancel_timer": "timer_id",
    "memory_write": "topic",
    "memory_read": "topic",
    "memory_search": "query",
}
PATH_TOOLS = {"Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "LS"}
SEVERITY = {"allow": 0, "ask": 1, "deny": 2}
_SHELL_SPLIT = re.compile(r"\s*(?:&&|\|\||;|\||\r?\n)\s*")
_SHELL_RISKY = re.compile(r"\$\(|`|>|<\(")


@dataclass(frozen=True)
class Rule:
    text: str
    tool: str
    pattern: str | None

    @classmethod
    def parse(cls, text: str) -> "Rule":
        m = re.fullmatch(r"\s*([^()\s]+)\s*(?:\((.*)\))?\s*", text, re.S)
        if not m:
            raise ValueError(f"bad permission rule {text!r}")
        return cls(text=text.strip(), tool=m[1], pattern=m[2])

    def matches(self, tool: str, subject: str) -> bool:
        if not fnmatch.fnmatchcase(tool, self.tool):
            return False
        return self.pattern is None or fnmatch.fnmatchcase(subject, self.pattern)


@dataclass
class Decision:
    allowed: bool
    verdict: str  # what the policy said: allow | ask | deny
    reason: str
    approval_id: int | None = None


@dataclass
class Policy:
    allow: list[Rule] = field(default_factory=list)
    ask: list[Rule] = field(default_factory=list)
    deny: list[Rule] = field(default_factory=list)
    default: str = "ask"
    workspace: Path | None = None

    @classmethod
    def from_config(cls, section: dict[str, Any], workspace: Path | None = None) -> "Policy":
        default = section.get("default", "ask")
        if default not in SEVERITY:
            raise ValueError("permissions.default must be allow, ask or deny")
        return cls(
            allow=[Rule.parse(r) for r in section.get("allow", [])],
            ask=[Rule.parse(r) for r in section.get("ask", [])],
            deny=[Rule.parse(r) for r in section.get("deny", [])],
            default=default,
            workspace=workspace,
        )

    def subject(self, tool: str, args: dict[str, Any]) -> str:
        key = SUBJECT_KEYS.get(tool)
        value = args.get(key) if key else None
        if value is None:
            strings = [v for v in args.values() if isinstance(v, str)]
            value = strings[0] if len(args) == 1 and strings else (json.dumps(args, sort_keys=True) if args else "")
        value = str(value)
        if tool in PATH_TOOLS and value:
            value = self._norm_path(value)
        return value

    def _norm_path(self, raw: str) -> str:
        p = Path(raw)
        if self.workspace is not None:
            ws = self.workspace.resolve()
            full = (p if p.is_absolute() else ws / p).resolve()
            try:
                return "./" + full.relative_to(ws).as_posix()
            except ValueError:
                return full.as_posix()
        return p.as_posix()

    def _one(self, tool: str, subject: str, runtime: list[Rule]) -> tuple[str, str]:
        for r in self.deny:
            if r.matches(tool, subject):
                return "deny", r.text
        for r in runtime:
            if r.matches(tool, subject):
                return "allow", f"{r.text} (always-allowed by a person)"
        for r in self.ask:
            if r.matches(tool, subject):
                return "ask", r.text
        for r in self.allow:
            if r.matches(tool, subject):
                return "allow", r.text
        return self.default, f"no rule matched (default: {self.default})"

    def evaluate(self, tool: str, args: dict[str, Any], runtime: list[str] | None = None) -> tuple[str, str]:
        """Return (verdict, reason) for one tool call."""
        rt = [Rule.parse(r) for r in (runtime or [])]
        subject = self.subject(tool, args)
        if tool != "Bash":
            return self._one(tool, subject, rt)
        # Shell commands: judge every piece of a compound command, keep the strictest.
        whole = self._one(tool, subject, rt)
        if whole[0] == "deny" or "always-allowed" in whole[1]:
            return whole
        verdicts = [whole] + [self._one(tool, seg, rt) for seg in _SHELL_SPLIT.split(subject.strip()) if seg]
        worst = max(verdicts, key=lambda v: SEVERITY[v[0]])
        if worst[0] == "allow" and _SHELL_RISKY.search(subject):
            return "ask", "command substitution or redirection needs a human look"
        return worst


def describe(tool: str, args: dict[str, Any], policy: Policy) -> str:
    subject = policy.subject(tool, args)
    return f"{tool}: {subject}" if subject else tool


class Gate:
    def __init__(self, db: Database, policy: Policy, outbox: Outbox, timeout: float = 300, poll: float = 0.25):
        self.db = db
        self.policy = policy
        self.outbox = outbox
        self.timeout = timeout
        self.poll = poll

    # ---- runtime "always allow" rules, added from approvals -------------
    def runtime_rules(self) -> list[str]:
        return self.db.kv_json("runtime_allow", [])

    def add_runtime_rule(self, rule: str) -> None:
        rules = self.runtime_rules()
        if rule not in rules:
            rules.append(rule)
            self.db.kv_set("runtime_allow", json.dumps(rules))

    # ---- the check -----------------------------------------------------
    def check(
        self,
        tool: str,
        args: dict[str, Any],
        event_id: int | None = None,
        channel: str | None = None,
    ) -> Decision:
        verdict, reason = self.policy.evaluate(tool, args, self.runtime_rules())
        summary = describe(tool, args, self.policy)
        if verdict == "allow":
            self._audit(event_id, tool, summary, verdict, "allowed", reason)
            return Decision(True, verdict, reason)
        if verdict == "deny":
            self._audit(event_id, tool, summary, verdict, "denied", reason)
            log.info("gate    DENY  %s  (%s)", summary[:70], reason)
            return Decision(False, verdict, f"blocked by policy rule {reason}")
        return self._ask(tool, args, summary, reason, event_id, channel)

    def _ask(self, tool, args, summary, reason, event_id, channel) -> Decision:
        cur = self.db.execute(
            "INSERT INTO approvals(tool, summary, input, event_id, channel, created_at) VALUES(?, ?, ?, ?, ?, ?)",
            (tool, summary, json.dumps(args, default=str), event_id, channel, now_db()),
        )
        aid = int(cur.lastrowid)
        log.info("gate    ASK   #%d %s", aid, summary[:70])
        self.outbox.post(
            f"Approval needed (#{aid}): {summary}\n"
            f"Reply /approve {aid}, /approve {aid} always, or /deny {aid}.",
            channel=channel,
            kind="approval",
            event_id=event_id,
            meta={"approval_id": aid},
        )
        deadline = time.monotonic() + self.timeout
        row = None
        while time.monotonic() < deadline:
            row = self.db.one("SELECT * FROM approvals WHERE id = ?", (aid,))
            if row and row["status"] != "pending":
                break
            time.sleep(self.poll)
        else:
            self.db.execute(
                "UPDATE approvals SET status = 'expired', decided_by = 'timeout', decided_at = ? "
                "WHERE id = ? AND status = 'pending'",
                (now_db(), aid),
            )
            row = self.db.one("SELECT * FROM approvals WHERE id = ?", (aid,))
        status = row["status"] if row else "expired"
        allowed = status == "approved"
        if allowed and row and row["remember"]:
            self.add_runtime_rule(f"{tool}({glob.escape(self.policy.subject(tool, args))})")
        why = f"{status} by {row['decided_by'] if row else 'timeout'} (approval #{aid}; rule: {reason})"
        self._audit(event_id, tool, summary, "ask", "allowed" if allowed else "denied", why)
        if not allowed:
            return Decision(False, "ask", f"a person did not approve it ({status})", aid)
        return Decision(True, "ask", why, aid)

    def decide(self, approval_id: int, approve: bool, by: str = "human", always: bool = False) -> str:
        cur = self.db.execute(
            "UPDATE approvals SET status = ?, remember = ?, decided_by = ?, decided_at = ? "
            "WHERE id = ? AND status = 'pending'",
            ("approved" if approve else "denied", 1 if (approve and always) else 0, by, now_db(), approval_id),
        )
        if cur.rowcount == 0:
            row = self.db.one("SELECT status FROM approvals WHERE id = ?", (approval_id,))
            return f"Approval #{approval_id} " + (f"was already {row['status']}." if row else "doesn't exist.")
        verb = "Approved" if approve else "Denied"
        extra = " and remembered: this exact call won't ask again" if (approve and always) else ""
        log.info("gate    %s #%d by %s", verb.upper(), approval_id, by)
        return f"{verb} #{approval_id}{extra}."

    def pending(self) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM approvals WHERE status = 'pending' ORDER BY id")

    def recent_approvals(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM approvals ORDER BY id DESC LIMIT ?", (limit,))

    def recent_audit(self, limit: int = 40) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))

    def _audit(self, event_id, tool, summary, verdict, outcome, reason) -> None:
        self.db.execute(
            "INSERT INTO audit(ts, event_id, tool, summary, verdict, outcome, reason) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (now_db(), event_id, tool, summary[:500], verdict, outcome, reason),
        )

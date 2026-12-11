"""Command line.

    python -m harness run                 start the always-on daemon (console + dashboard)
    python -m harness say "hi" --wait     put a message in the inbox and print the reply
    python -m harness status | inbox | outbox | timers | approvals | audit | memory [topic]
    python -m harness approve 3 [--always] / deny 3
    python -m harness tool NAME --json '{...}'   call a harness tool (used by shell-only agents)
    python -m harness mcp                 serve the harness tools over MCP (stdio)
    python -m harness reset --yes         wipe data/ and memory (fresh demo)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import time

from .config import load_config
from .timeutil import fmt_local, from_db


def _setup_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    if os.name == "nt":
        os.system("")  # turn on ANSI colours in the Windows console


def _logging(cfg, quiet: bool) -> None:
    fmt = logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(fmt)
    console.setLevel(logging.WARNING if quiet else logging.INFO)
    root.addHandler(console)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    file = logging.FileHandler(cfg.data_dir / "harness.log", encoding="utf-8")
    file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(file)


def main(argv: list[str] | None = None) -> int:
    _setup_output()
    p = argparse.ArgumentParser(prog="python -m harness", description="Pilot Light: a minimal always-on agent harness")
    p.add_argument("--home", help="harness home (default: $HARNESS_HOME or the current folder)")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="start the always-on daemon")
    run.add_argument("--brain", help="scripted | claude-sdk | claude-cli | command")
    run.add_argument("--no-console", action="store_true", help="don't read the terminal (for services)")
    run.add_argument("--no-web", action="store_true", help="don't start the dashboard")
    run.add_argument("--port", type=int, help="dashboard port")
    run.add_argument("--host", help="dashboard bind address (default 127.0.0.1; 0.0.0.0 in containers)")
    run.add_argument("--quiet", action="store_true", help="only warnings in the terminal log")
    run.add_argument("--force", action="store_true", help="start even if another daemon looks alive")

    say = sub.add_parser("say", help="send a message to the agent")
    say.add_argument("text")
    say.add_argument("--wait", type=float, default=0, help="seconds to wait for the reply")

    for name in ("status", "inbox", "outbox", "timers", "approvals", "audit"):
        s = sub.add_parser(name)
        s.add_argument("-n", type=int, default=15)
    mem = sub.add_parser("memory", help="show the memory index or one note")
    mem.add_argument("topic", nargs="?")

    ap = sub.add_parser("approve")
    ap.add_argument("id", type=int)
    ap.add_argument("--always", action="store_true")
    de = sub.add_parser("deny")
    de.add_argument("id", type=int)

    tool = sub.add_parser("tool", help="call a harness tool")
    tool.add_argument("name")
    tool.add_argument("--json", default="{}", help="arguments as a JSON object")
    sub.add_parser("tools", help="list the harness tools and their schemas")

    sub.add_parser("mcp", help="serve harness tools over MCP stdio")
    reset = sub.add_parser("reset", help="delete data/ and the workspace memory")
    reset.add_argument("--yes", action="store_true")

    args = p.parse_args(argv)
    cfg = load_config(args.home)

    if args.cmd == "mcp":
        logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
        from .mcp_stdio import serve

        serve()
        return 0

    if args.cmd == "run":
        _logging(cfg, args.quiet)
        from .daemon import Daemon

        d = Daemon(cfg, brain=args.brain, console=False if args.no_console else None,
                   web=False if args.no_web else None, port=args.port, host=args.host, force=args.force)
        print(f"Pilot Light: {d.app.name} is starting with brain '{d.brain.describe()}'.", flush=True)
        if d.web:
            print(f"Dashboard: {d.web.url}", flush=True)
        d.serve_forever()
        return 0

    if args.cmd == "reset":
        if not args.yes:
            print("This deletes data/ (inbox, outbox, timers, audit, history) and workspace/memory. Add --yes.")
            return 1
        for path in (cfg.data_dir, cfg.memory_dir):
            shutil.rmtree(path, ignore_errors=True)
        print("Reset done.")
        return 0

    from .app import App

    app = App(cfg)
    try:
        return _command(app, args)
    finally:
        app.close()


def _command(app, args) -> int:
    from .channels.base import handle_control
    from .timers import describe as describe_timer
    from .worker import status_text

    if args.cmd == "say":
        answer = handle_control(app, args.text, who="cli")
        if answer is not None:
            print(answer)
            return 0
        event_id = app.inbox.put(args.text, source="cli", channel="cli")
        print(f"queued as inbox #{event_id}")
        deadline = time.monotonic() + args.wait
        while time.monotonic() < deadline:
            for row in app.outbox.pending("cli"):
                print(f"[{row['kind']}] {row['text']}")
                app.outbox.mark_sent(row["id"])
            ev = app.inbox.get(event_id)
            if ev and ev["status"] in {"done", "failed"} and not app.outbox.pending("cli"):
                if ev["status"] == "failed":
                    print(f"failed: {ev['error']}")
                return 0
            time.sleep(0.3)
        if args.wait:
            print("(no reply yet: is the daemon running? `python -m harness run`)")
        return 0

    if args.cmd == "status":
        print(status_text(app))
    elif args.cmd == "inbox":
        for e in reversed(app.inbox.recent(args.n)):
            print(f"#{e['id']:<4} {e['status']:<10} {e['lane']:<10} {e['source']:<8} {fmt_local(e['created_at'])}  {e['text'][:80]}")
    elif args.cmd == "outbox":
        for m in reversed(app.outbox.recent(args.n)):
            print(f"#{m['id']:<4} {m['status']:<7} {m['channel']:<8} {m['kind']:<8} {m['text'][:90]!r}")
    elif args.cmd == "timers":
        rows = app.timers.recent(args.n)
        print("\n".join(describe_timer(t) for t in rows) or "no timers")
    elif args.cmd == "approvals":
        for a in app.gate.recent_approvals(args.n):
            print(f"#{a['id']:<4} {a['status']:<9} {a['summary'][:90]}  {('by ' + a['decided_by']) if a['decided_by'] else ''}")
    elif args.cmd == "audit":
        for a in reversed(app.gate.recent_audit(args.n)):
            print(f"{fmt_local(from_db(a['ts']))}  {a['verdict']:<5} -> {a['outcome']:<7} {a['summary'][:70]}  ({a['reason']})")
    elif args.cmd == "memory":
        if args.topic:
            print(app.memory.read(args.topic) or f"no note {args.topic!r}")
        else:
            print(app.memory.context())
            print("notes:", ", ".join(app.memory.notes()) or "none")
    elif args.cmd in {"approve", "deny"}:
        print(app.gate.decide(args.id, args.cmd == "approve", by="cli", always=getattr(args, "always", False)))
    elif args.cmd == "tool":
        event = os.environ.get("HARNESS_EVENT_ID") or None
        tools = app.tools(event_id=int(event) if event else None,
                          channel=os.environ.get("HARNESS_CHANNEL") or None,
                          lane=os.environ.get("HARNESS_LANE") or "chat")
        try:
            tool_args = json.loads(args.json)
        except json.JSONDecodeError as exc:
            print(f"ERROR: --json is not valid JSON: {exc}")
            return 2
        result = tools.call(args.name, tool_args)
        print(result)
        return 1 if result.startswith(("ERROR", "DENIED")) else 0
    elif args.cmd == "tools":
        for s in app.tools().specs():
            print(f"{s.name}: {s.description}\n  {json.dumps(s.schema['properties'])}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

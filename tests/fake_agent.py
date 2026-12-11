"""A stand-in "any SDK" agent CLI for tests.

It reads its prompt from stdin, like `gemini -p` or `codex exec` would get it,
and reaches the harness the only way a shell-only agent can: by running
`python -m harness tool ...`. If the harness can drive this, it can drive any
agent that can run a command.
"""

import json
import os
import re
import subprocess
import sys


def tool(name: str, args: dict) -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "harness", "tool", name, "--json", json.dumps(args)],
        capture_output=True, text=True, env=os.environ,
    )
    return (proc.stdout or proc.stderr).strip()


prompt = sys.stdin.read()
event = prompt.rsplit("\n---\n", 1)[-1]

m = re.search(r"remind me in (\d+) seconds? to (.+)", event, re.I)
r = re.search(r"Reminder for the user: (.+)", event)
if m:
    out = tool("set_timer", {"prompt": f"Reminder for the user: {m[2].strip()}", "in_seconds": int(m[1])})
    print(f"fake-agent set a timer ({out}) [event {os.environ.get('HARNESS_EVENT_ID')}]")
elif r:
    print(tool("send_message", {"text": f"Reminder: {r[1].strip()}"}))
else:
    print("fake-agent heard: " + event.strip().splitlines()[-1])

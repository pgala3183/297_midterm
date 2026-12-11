"""Configuration: harness.toml on top of built-in defaults.

The harness home is the folder that holds harness.toml, data/ (database,
history, logs) and workspace/ (the agent's working directory, with memory/
inside it). It is found from, in order: an explicit argument, $HARNESS_HOME,
the current directory if it has a harness.toml, and the project folder.
"""

from __future__ import annotations

import copy
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict[str, Any] = {
    "agent": {
        "name": "Pilot",
        "brain": "scripted",
        "workspace": "workspace",
        "data_dir": "data",
        "idle_session_minutes": 60,
        "max_background": 2,
        "tick_seconds": 0.5,
        "max_schedules": 10,
        "default_channel": "console",
    },
    "brain": {
        "scripted": {},
        "claude-sdk": {"model": "claude-opus-5-5", "max_turns": 40},
        "claude-cli": {"binary": "claude", "model": "claude-opus-5-5", "timeout_seconds": 1800},
        "command": {"argv": ["gemini", "-p", "{prompt}"], "stdin": False, "timeout_seconds": 900},
    },
    "permissions": {
        "default": "ask",
        "approval_timeout_seconds": 300,
        "allow": [
            "Read", "Glob", "Grep", "LS", "TodoWrite", "Task", "WebSearch",
            "Write(./*)", "Edit(./*)", "MultiEdit(./*)",
            "Bash(echo *)", "Bash(pwd)", "Bash(ls*)", "Bash(dir*)", "Bash(date*)",
            "Bash(python --version)", "Bash(git status*)", "Bash(git log*)", "Bash(git diff*)",
            "send_message", "set_timer", "list_timers", "cancel_timer", "memory_*",
        ],
        "ask": [
            "create_schedule", "WebFetch",
            "Bash(pip install*)", "Bash(npm install*)", "Bash(git push*)",
        ],
        "deny": [
            "Bash(*rm -rf*)", "Bash(*rm -fr*)", "Bash(*del /s*)", "Bash(*format *)", "Bash(*shutdown*)",
            "Read(*.env*)", "Write(*.env*)", "Edit(*.env*)", "Read(*secret*)",
        ],
    },
    "memory": {"instructions_cap": 2000, "index_cap": 3000},
    "schedules": {"dream": "0 3 * * *"},
    "channels": {
        "console": {"enabled": True},
        "web": {"enabled": True, "host": "127.0.0.1", "port": 8765, "token": ""},
        "telegram": {"enabled": False, "token_env": "TELEGRAM_BOT_TOKEN", "chat_id_env": "TELEGRAM_CHAT_ID"},
    },
}


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


@dataclass
class Config:
    raw: dict[str, Any]
    home: Path
    path: Path | None = None

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def section(self, dotted: str) -> dict[str, Any]:
        value = self.get(dotted, {})
        return dict(value) if isinstance(value, dict) else {}

    def _dir(self, key: str) -> Path:
        p = Path(self.get(key))
        return p if p.is_absolute() else self.home / p

    @property
    def data_dir(self) -> Path:
        return self._dir("agent.data_dir")

    @property
    def workspace(self) -> Path:
        return self._dir("agent.workspace")

    @property
    def memory_dir(self) -> Path:
        return self.workspace / "memory"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "harness.db"

    @property
    def history_dir(self) -> Path:
        return self.data_dir / "history"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.workspace, self.memory_dir, self.history_dir):
            d.mkdir(parents=True, exist_ok=True)


def find_home(home: str | os.PathLike | None = None) -> Path:
    if home:
        return Path(home).resolve()
    env = os.environ.get("HARNESS_HOME")
    if env:
        return Path(env).resolve()
    cwd = Path.cwd()
    if (cwd / "harness.toml").exists():
        return cwd.resolve()
    return PROJECT_ROOT


def load_config(home: str | os.PathLike | None = None, overrides: dict | None = None) -> Config:
    root = find_home(home)
    path = root / "harness.toml"
    raw = copy.deepcopy(DEFAULTS)
    if path.exists():
        with path.open("rb") as fh:
            raw = deep_merge(raw, tomllib.load(fh))
    if overrides:
        raw = deep_merge(raw, overrides)
    if os.environ.get("HARNESS_BRAIN"):
        raw["agent"]["brain"] = os.environ["HARNESS_BRAIN"]
    return Config(raw=raw, home=root, path=path if path.exists() else None)

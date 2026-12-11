"""Daily transcript: data/history/YYYY-MM-DD.md.

Append-only and outside the agent's workspace. The nightly "dream" reads it
to decide what is worth keeping in memory.
"""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path


class History:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def path_for(self, day: datetime | None = None) -> Path:
        day = day or datetime.now()
        return self.root / f"{day:%Y-%m-%d}.md"

    def log(self, who: str, text: str) -> None:
        now = datetime.now()
        body = text.strip().replace("\n", "\n    ")
        line = f"- {now:%H:%M:%S} **{who}**: {body}\n"
        with self._lock:
            path = self.path_for(now)
            new = not path.exists()
            with path.open("a", encoding="utf-8") as fh:
                if new:
                    fh.write(f"# {now:%A %d %B %Y}\n\n")
                fh.write(line)

    def read_day(self, day: datetime | None = None) -> str:
        path = self.path_for(day)
        return path.read_text(encoding="utf-8") if path.exists() else ""

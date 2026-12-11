"""MEMORY: plain markdown files in the agent's workspace.

    workspace/memory/instructions.md   standing orders ("always...", "never...")
    workspace/memory/index.md          one line per note: what it holds
    workspace/memory/notes/<topic>.md  the details, read on demand

instructions.md and index.md are pasted into every turn's system prompt, so
they are capped in size. Notes are not; the agent opens them when the index
says they're relevant. Files (rather than a vector store) mean a person can
read, diff, edit and back up what their agent knows, and any SDK whose agent
can read files can use them.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

SEED_INSTRUCTIONS = """# Standing instructions

<!-- Things your person asked you to always or never do. Keep this file under {cap} characters. -->
"""

SEED_INDEX = """# Memory index

<!-- One line per note: - [topic](notes/topic.md): what is in it. Keep this file under {cap} characters. -->
"""


def slugify(topic: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", topic.strip().lower()).strip("-")
    return slug[:60] or "note"


class Memory:
    def __init__(self, root: Path, instructions_cap: int = 2000, index_cap: int = 3000):
        self.root = Path(root)
        self.instructions_cap = instructions_cap
        self.index_cap = index_cap
        self._lock = threading.RLock()
        self.ensure()

    @property
    def instructions_path(self) -> Path:
        return self.root / "instructions.md"

    @property
    def index_path(self) -> Path:
        return self.root / "index.md"

    @property
    def notes_dir(self) -> Path:
        return self.root / "notes"

    def ensure(self) -> None:
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        if not self.instructions_path.exists():
            self.instructions_path.write_text(SEED_INSTRUCTIONS.format(cap=self.instructions_cap), encoding="utf-8")
        if not self.index_path.exists():
            self.index_path.write_text(SEED_INDEX.format(cap=self.index_cap), encoding="utf-8")

    # ---- reading -------------------------------------------------------
    def instructions(self) -> str:
        return self.instructions_path.read_text(encoding="utf-8")

    def index(self) -> str:
        return self.index_path.read_text(encoding="utf-8")

    def context(self) -> str:
        """The part of memory that goes into every system prompt."""
        return (
            "### memory/instructions.md\n" + self.instructions().strip() + "\n\n"
            "### memory/index.md\n" + self.index().strip() + "\n"
        )

    def notes(self) -> list[str]:
        return sorted(p.stem for p in self.notes_dir.glob("*.md"))

    def read(self, topic: str) -> str | None:
        slug = slugify(topic)
        if slug == "instructions":
            return self.instructions()
        if slug == "index":
            return self.index()
        path = self.notes_dir / f"{slug}.md"
        return path.read_text(encoding="utf-8") if path.exists() else None

    def search(self, query: str, limit: int = 20) -> list[tuple[str, str]]:
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2] or [query.lower().strip()]
        hits: list[tuple[str, str]] = []
        sources = [("instructions", self.instructions_path)] + [
            (p.stem, p) for p in sorted(self.notes_dir.glob("*.md"))
        ]
        for topic, path in sources:
            for line in path.read_text(encoding="utf-8").splitlines():
                text = line.strip()
                if not text or text.startswith(("#", "<!--")):
                    continue
                low = text.lower()
                if any(w in low for w in words) or (topic.lower() in words):
                    hits.append((topic, text))
        return hits[:limit]

    # ---- writing -------------------------------------------------------
    def write(self, topic: str, content: str, summary: str | None = None, mode: str = "replace") -> str:
        slug = slugify(topic)
        with self._lock:
            if slug == "instructions":
                path = self.instructions_path
                if mode == "append":
                    old = path.read_text(encoding="utf-8").rstrip()
                    path.write_text(old + "\n" + content.strip() + "\n", encoding="utf-8")
                else:
                    path.write_text(content.strip() + "\n", encoding="utf-8")
                return "saved standing instructions" + self._cap_warning()
            path = self.notes_dir / f"{slug}.md"
            if mode == "append" and path.exists():
                old = path.read_text(encoding="utf-8").rstrip()
                path.write_text(old + "\n" + content.strip() + "\n", encoding="utf-8")
            else:
                body = content.strip()
                if not body.startswith("#"):
                    body = f"# {topic.strip()}\n\n{body}"
                path.write_text(body + "\n", encoding="utf-8")
            self._index_line(slug, summary, fallback=_first_line(content))
            return f"saved memory/notes/{slug}.md" + self._cap_warning()

    def delete(self, topic: str) -> bool:
        slug = slugify(topic)
        with self._lock:
            path = self.notes_dir / f"{slug}.md"
            existed = path.exists()
            if existed:
                path.unlink()
            lines = [l for l in self.index().splitlines() if f"(notes/{slug}.md)" not in l]
            self.index_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
            return existed

    def _index_line(self, slug: str, summary: str | None, fallback: str = "") -> None:
        """Add or update the note's line in index.md. Without a new summary an
        existing line is kept as it is."""
        lines = self.index().rstrip().splitlines()
        existing = next((i for i, line in enumerate(lines) if f"(notes/{slug}.md)" in line), None)
        if existing is not None and not summary:
            return
        text = " ".join((summary or fallback or slug).split())[:140]
        entry = f"- [{slug}](notes/{slug}.md): {text}"
        if existing is not None:
            lines[existing] = entry
        else:
            lines.append(entry)
        self.index_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def over_limits(self) -> list[str]:
        problems = []
        n = len(self.instructions())
        if n > self.instructions_cap:
            problems.append(f"memory/instructions.md is {n} characters (cap {self.instructions_cap})")
        n = len(self.index())
        if n > self.index_cap:
            problems.append(f"memory/index.md is {n} characters (cap {self.index_cap})")
        return problems

    def _cap_warning(self) -> str:
        problems = self.over_limits()
        return (" WARNING: " + "; ".join(problems) + ". Consolidate it.") if problems else ""

    def stats(self) -> dict[str, int]:
        return {
            "notes": len(self.notes()),
            "instructions_chars": len(self.instructions()),
            "index_chars": len(self.index()),
        }


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip(" #-*\t")
        if line:
            return line
    return "(empty)"

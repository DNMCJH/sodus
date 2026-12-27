"""One session, whichever vendor wrote it.

A session is the unit a person means when they say "the conversation where we
decided X". Every agent CLI keeps its own store in its own format; this is the
shape the rest of Sodus reads, so `sodus sessions` is one list and not three.
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatch
import json
import os
from pathlib import Path


@dataclass
class ScanStats:
    roots: int = 0
    errors: int = 0
    cwd: Path | None = None
    alias: Path | None = None

    def accepts(self, path):
        return self.cwd is None or (isinstance(path, str) and Path(path).is_absolute()
                                    and Path(os.path.normpath(path)) in (self.cwd, self.alias))

    def error(self, _exc=None):
        self.errors += 1

    def files(self, root: Path, pattern: str):
        """Unlike Path.rglob, retain a signal when the filesystem denies a subtree."""
        try:
            root.stat()
        except FileNotFoundError:
            return
        except OSError:
            self.error()
            return
        self.roots += 1
        for directory, _, files in os.walk(root, onerror=self.error):
            for name in files:
                if fnmatch(name, pattern):
                    yield Path(directory) / name

    def summary(self, visible):
        if self.errors:
            state = "partial" if visible else "unavailable"
        elif not self.roots:
            state = "missing"
        else:
            state = "ok" if visible else "empty"
        return {"state": state, "errors": self.errors}


def jsonl_rows(path, limit=0, stats=None, directory_of=None):
    """Retain good records and report at most one parse problem per file."""
    rows = []
    damaged = False
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            check_directory = bool(stats and stats.cwd and directory_of)
            for index, line in enumerate(stream):
                if limit and index >= limit:
                    break
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    damaged = True
                    continue
                if isinstance(row, dict):
                    if check_directory:
                        cwd = directory_of(row)
                        if cwd:
                            # Each adapter uses the first directory, even if a
                            # later turn references a different workspace.
                            if not stats.accepts(cwd):
                                rows.clear()
                                break
                            check_directory = False
                    rows.append(row)
                else:
                    damaged = True
    except OSError as exc:
        if stats is None:
            raise ValueError("session file unreadable") from exc
        damaged = True
    if stats is not None and damaged:
        stats.error()
    return rows


# Tool messages are evidence and are omitted from normal conversations.
USER = "user"
ASSISTANT = "assistant"
REASONING = "reasoning"
TOOL = "tool"


@dataclass(frozen=True)
class Session:
    vendor: str
    id: str
    cwd: str
    title: str
    created_at: float
    updated_at: float
    path: Path
    events: int = 0
    #: which configured endpoint it was written through ("" when it predates
    #: profiles or came from the user's own CLI config)
    profile: str = ""
    provider: str = ""
    #: the Sodus run that produced it, when there is one
    run_id: str = ""

    @property
    def source(self) -> str:
        return "run" if self.run_id else "user"

    @property
    def origin(self) -> str:
        if self.provider:
            return f"{self.vendor}@{self.provider}"
        return f"{self.vendor}?"

    def as_row(self) -> dict:
        return {
            "id": self.id,
            "vendor": self.vendor,
            "cwd": self.cwd,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "path": str(self.path),
            "events": self.events,
            "profile": self.profile,
            "provider": self.provider,
            "run_id": self.run_id,
            "source": self.source,
        }


def first_line(text: str, limit: int = 80) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        return line[:limit]
    return ""


#: Lines a session's first user turn often starts with, which say nothing
#: about what the conversation was for.
NOISE_PREFIXES = (
    "你是 Sodus 里负责执行任务的 agent",
    # Prompts written before the 0.5.0 rename. Old sessions still open with it;
    # their titles must not turn into the template line either.
    "你是 Sodus 里负责执行任务的 agent",
    "<environment_context>",
    "<user_instructions>",
    "# AGENTS.md",
)


def title_of(text: str, limit: int = 80) -> str:
    """A label that describes the conversation, not the harness around it.

    A Sodus run's first user turn is a template whose first line is identical
    in every run; the task itself is under `## 任务`. Showing the template line
    makes every row look the same, which is worse than no title at all.
    """
    body = text or ""
    for marker in ("## 任务", "## Task"):
        if marker in body:
            tail = body.split(marker, 1)[1]
            line = first_line(tail, limit)
            if line and not line.startswith("#"):
                return line
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if any(line.startswith(prefix) for prefix in NOISE_PREFIXES):
            continue
        return line[:limit]
    return ""

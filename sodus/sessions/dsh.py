"""DSH sessions: an append-only zstd JSONL stream per conversation.

    <DSH_HOME>/sessions/<project-slug>/<session-id>/session.v4.jsonl.zstd

Read-only, deliberately: DSH has no cross-session API, and injecting events
into an append-only store would corrupt the GUI's live state. Handing work over
is done by emitting a brief the next session can consume.
"""

from __future__ import annotations

import io
import json
import os
import re
from pathlib import Path

import zstandard

from .. import config
from . import model

FILENAME = "session.v4.jsonl.zstd"


def default_root() -> Path:
    env = os.environ.get("DSH_SESSIONS")
    if env:
        return Path(env).expanduser()
    return config.harness_home("dsh") / "sessions"


ROOT: Path | None = None


def _load(path: Path) -> list[dict]:
    with path.open("rb") as f:
        raw = zstandard.ZstdDecompressor().stream_reader(f).read()
    rows = []
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _text_of(content) -> str:
    parts = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "\n".join(parts).strip()


def _meta(rows: list[dict]) -> dict:
    head = next((r for r in rows if r.get("type") == "session"), {})
    title = ""
    for row in reversed(rows):
        if row.get("type") == "session/title":
            title = (row.get("data") or {}).get("title", "")
            break
    times = [r.get("time") for r in rows if isinstance(r.get("time"), (int, float))]
    return {
        "id": head.get("id", ""),
        "cwd": head.get("cwd", ""),
        "created_at": (head.get("createdAt") or 0) / 1000,
        "updated_at": (max(times) if times else 0) / 1000,
        "title": title,
        "rows": len(rows),
    }


def messages(rows: list[dict], include_reasoning: bool = False) -> list[dict]:
    """User and assistant prose, in order. Tool traffic and reminders dropped."""
    out: list[dict] = []
    for row in rows:
        kind = row.get("type")
        data = row.get("data") or {}
        ts = (row.get("time") or 0) / 1000
        if kind == "user/message":
            if (data.get("source") or {}).get("kind") != "user":
                continue
            text = _text_of(data.get("content"))
            if text:
                out.append({"role": model.USER, "ts": ts, "text": text})
        elif kind == "assistant/message":
            content = (data.get("message") or {}).get("content") or []
            text = _text_of(content)
            if text:
                out.append({"role": model.ASSISTANT, "ts": ts, "text": text})
            if include_reasoning:
                reasoning = "\n".join(
                    b.get("text", "")
                    for b in content
                    if isinstance(b, dict) and b.get("type") == "reasoning"
                ).strip()
                if reasoning:
                    out.append({"role": model.REASONING, "ts": ts, "text": reasoning})
    return out


def files(stats=None) -> list[tuple[Path, float]]:
    root = ROOT or default_root()
    stats = stats or model.ScanStats()
    out = []
    for path in stats.files(root, FILENAME):
        try:
            out.append((path, path.stat().st_mtime))
        except OSError:
            stats.error()
            continue
    out.sort(key=lambda item: item[1], reverse=True)
    return out


def managed_home():
    # The managed launcher strips DSH_HOME; native interactive profiles may
    # point elsewhere. Never read every conversation from the second store.
    return Path.home() / ".dsh"


def _managed_files(stats):
    from .. import capabilities, db
    home = managed_home()
    root = home / "sessions"
    if ((ROOT or default_root()).resolve() == root.resolve()
            or not (config.HOME / "sodus.sqlite3").is_file()):
        return
    from . import _allowed
    wanted = {}
    identity = capabilities.home_id(home)
    for run in db.list_runs(limit=10000):
        if run.get("agent") != "dsh" or not run.get("cwd") or not stats.accepts(run["cwd"]):
            continue
        try:
            ref = json.loads(run.get("session_ref_json") or "{}")
        except ValueError:
            continue
        if not isinstance(ref, dict) or ref.get("home_id") != identity or ref.get("provider") != "dsh":
            continue
        sid = ref.get("session_id")
        if (isinstance(sid, str) and re.fullmatch(r"session-[A-Za-z0-9-]+", sid)
                and _allowed(run["cwd"]) and Path(ref.get("cwd") or "") == Path(run["cwd"])):
            wanted.setdefault(sid, Path(run["cwd"]))
    if not wanted:
        return
    for path in stats.files(root, FILENAME):
        sid = path.parent.name
        if sid not in wanted:
            continue
        try:
            if path.resolve() != path or not path.is_file():
                stats.error()
                continue
            yield path, path.stat().st_mtime, wanted[sid]
        except OSError:
            stats.error()


def _header(path):
    with path.open("rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as stream:
        first = json.loads(io.BufferedReader(stream).readline(262144))
    if first.get("type") != "session" or not first.get("cwd"):
        raise ValueError("missing DSH header")
    return first


def scan(stats=None) -> list[model.Session]:
    stats = stats or model.ScanStats()
    found: list[model.Session] = []
    sources = [(path, mtime, None) for path, mtime in files(stats)]
    primary_missing = not stats.roots and not stats.errors
    sources.extend(_managed_files(stats))
    if primary_missing and stats.roots:
        stats.error()
    for path, mtime, expected in sources:
        try:
            if stats.cwd or expected:
                header = _header(path)
                if not stats.accepts(header["cwd"]):
                    continue
                if expected and (header.get("id") != path.parent.name or Path(header["cwd"]) != expected):
                    stats.error()
                    continue
            rows = _load(path)
            meta = _meta(rows)
            if not rows or (expected and (meta["id"] != path.parent.name or Path(meta["cwd"]) != expected)):
                stats.error()
                continue
            title = meta["title"]
            if not title:
                first = next(
                    (m["text"] for m in messages(rows) if m["role"] == model.USER), ""
                )
                title = model.title_of(first)
        except Exception:  # noqa: BLE001 - one corrupt session must not hide the rest
            stats.error()
            continue
        found.append(
            model.Session(
                vendor="dsh",
                id=meta["id"] or path.parent.name,
                cwd=meta["cwd"],
                title=title,
                created_at=meta["created_at"],
                updated_at=meta["updated_at"] or mtime,
                path=path,
                events=meta["rows"],
            )
        )
    return found


def messages_of(session: model.Session, include_reasoning: bool = False) -> list[dict]:
    return messages(_load(session.path), include_reasoning)

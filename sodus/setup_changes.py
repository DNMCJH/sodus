"""File changes for operator-initiated setup. Receipts never expose file contents."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time

from . import config, handoff


def guard():
    if (os.environ.get("SODUS_ROLE") == "worker" or os.environ.get("SODUS_RUN") == "1"
            or os.environ.get("SODUS_DEPTH", "0") != "0"):
        raise ValueError("workers cannot configure hosts")


def read(path):
    if not path.is_absolute() or path.is_symlink() or not path.name:
        raise ValueError("unsafe setup path")
    if not path.exists():
        return None
    stat = path.stat()
    if not path.is_file() or stat.st_nlink != 1 or stat.st_size > 4*1024*1024:
        raise ValueError("unsafe or oversized settings file")
    return path.read_bytes().decode("utf-8")


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text is not None else ""


def _signature(items, binding):
    return _hash(json.dumps([binding, [
        [str(p.resolve()), _hash(before), _hash(after)] for p, before, after in items
    ]], sort_keys=True))[:24]


def _store(path, expected, text):
    if read(path) != expected:
        raise ValueError("settings changed, preview again")
    if text is None:
        path.unlink()
    else:
        handoff.atomic_write(path, text, expected_hash=_hash(expected))


def _write(changes):
    completed = []
    try:
        for path, before, after in changes:
            _store(path, before, after)
            completed.append((path, before, after))
    except Exception:
        for path, before, after in reversed(completed):
            _store(path, after, before)
        raise


def _history():
    directory = config.HOME / "setup-history"
    if directory.is_symlink() or directory.resolve().parent != config.HOME.resolve():
        raise ValueError("unsafe history location")
    return directory


def apply(host, items, binding, token):
    """Save the preimage before either write. Undo also handles an interrupted pair."""
    guard()
    key = _signature(items, binding)
    changes = [(p, a, b) for p, a, b in items if a != b]
    summary = dict(action="preview", host=host, token=key, changes=[p.name for p, _, _ in changes])
    if token is None:
        return summary
    if not secrets.compare_digest(str(token).encode(), key.encode()):
        raise ValueError("settings changed, preview again")
    if not changes:
        return {**summary, "action":"unchanged"}
    directory = _history()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with handoff._file_lock(directory / "changes"):
        if any(read(p) != before for p, before, _ in items):
            raise ValueError("settings changed, preview again")
        records = [dict(target=_hash(str(p.resolve())), before=before, after=_hash(after))
                   for p, before, after in changes]
        entry = directory / f"{time.time_ns():020d}-{secrets.token_hex(8)}.json"
        handoff.atomic_write(entry, json.dumps(dict(host=host, records=records), ensure_ascii=False), expected_hash="")
        try:
            _write(changes)
        except Exception:
            if all(read(p) == before for p, before, _ in changes):
                entry.unlink()
            raise
        return {**summary, "action":"connected"}


def undo(token, connection_path):
    guard()
    directory = _history()
    if not directory.is_dir():
        raise ValueError("no saved connection to restore")
    with handoff._file_lock(directory / "changes"):
        files = [p for p in directory.glob("*.json") if re.fullmatch(r"\d{20}-[0-9a-f]{16}\.json", p.name)]
        if not files:
            raise ValueError("no saved connection to restore")
        entry = max(files)
        try:
            if entry.is_symlink() or not entry.is_file():
                raise ValueError
            receipt = json.loads(entry.read_text(encoding="utf8"))
            host = receipt["host"]
            if host not in config.HARNESS_VENDORS:
                raise ValueError
            targets = { _hash(str(p.resolve())): p for p in (config.config_path(), connection_path(host)) }
            changes = []
            for row in reversed(receipt["records"]):
                path = targets[row["target"]]
                current = read(path)
                if current != row["before"]:
                    if _hash(current) != row["after"]:
                        raise ValueError
                    changes.append((path, current, row["before"]))
        except (ValueError, TypeError, KeyError, OSError):
            raise ValueError("settings or backup changed, cannot restore safely") from None
        key = _signature(changes, entry.name)
        result = dict(host=host, action="preview", token=key, changes=[p.name for p, _, _ in changes])
        if token is None:
            return result
        if not secrets.compare_digest(str(token).encode(), key.encode()):
            raise ValueError("settings changed, preview again")
        _write(changes)
        entry.unlink()
        return {**result, "action":"restored"}

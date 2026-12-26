"""Opt-in file grants for managed Claude workers. Never read rules from task text."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile

from . import config


def selection(providers, cwd=None):
    entries = config.harness_options("claude").get("file_access", [])
    if not isinstance(entries, list):
        raise ValueError("claude.file_access must be a list")
    selected = []
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - {"provider", "cwd", "read", "edit"}
                or not entry.get("provider") or not entry.get("cwd")):
            raise ValueError("invalid claude.file_access entry")
        if entry["provider"] in providers and (cwd is None or _literal(entry["cwd"], absolute=True) == Path(cwd)):
            selected.append(entry)
    return selected


def _literal(value, *, absolute):
    if (not isinstance(value, str) or not value or value != value.strip()
            or re.search(r'[\x00-\x1f*?{}\[\]()!|<>"~]', value)):
        raise ValueError("file_access requires a literal file path")
    path = Path(value)
    if (path.is_absolute() != absolute or ".." in path.parts or not path.name
            or (not absolute and path.anchor) or value.startswith(("//", "\\\\"))
            or ":" in value[len(path.drive):] or (os.name != "nt" and "\\" in value)):
        raise ValueError("invalid file_access path")
    return path


def rules(cwd, provider):
    root = Path(cwd)
    allowed = []
    for entry in selection((provider,), root):
        if root.resolve(strict=True) != root or root == Path(root.anchor):
            raise ValueError("file_access requires an exact workspace")
        for mode in ("read", "edit"):
            values = entry.get(mode, [])
            if not isinstance(values, list):
                raise ValueError("file_access requires lists of files")
            for value in values:
                path = _literal(value, absolute=mode == "read")
                target = root / path
                if (target.resolve() != target or target.is_symlink()
                        or any(part.casefold() in (".git", ".claude", ".sodus")
                               or part.casefold().startswith(".env") for part in target.parts)
                        or not target.parent.is_dir() or (target.exists() and not target.is_file())):
                    raise ValueError("file_access requires an ordinary file without redirects")
                if mode == "read":
                    if not target.is_file():
                        raise ValueError("file_access input missing")
                    pattern = ("/" + path.as_posix() if not path.drive else
                               "//" + path.drive[0].lower() + path.as_posix()[len(path.drive):])
                    allowed.append(f"Read({pattern})")
                else:
                    allowed.append(f"Edit(./{path.as_posix()})")
    return allowed


def settings(spec, provider, cwd, run_dir, *, readonly, kind):
    if spec.vendor != "claude" or spec.native or readonly or kind != "work":
        return None
    allow = rules(cwd, provider)
    if not allow:
        return None
    if os.name == "nt" and re.search(r'[&|<>^%!\r\n]', str(run_dir)):
        raise ValueError("unsupported settings path for Windows command launcher")
    with tempfile.NamedTemporaryFile(mode="w", dir=run_dir, prefix="file-access-",
                                     suffix=".json", encoding="utf8", delete=False) as f:
        json.dump({"permissions": {"allow": allow}}, f, ensure_ascii=False)
    return Path(f.name)

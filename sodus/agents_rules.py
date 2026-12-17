"""Local host instructions. Only replace explicitly delimited, unmodified Sodus text."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re

from . import config, handoff
from .mcp_catalog import GUIDANCE

RULE_TEXT = """- **新会话首轮**：先查未决决策：`sodus handoff decisions --all --json`；`count > 0` 时主动列出编号、项目、标题和推荐，请用户优先处理或明确跳过，再继续当前任务。"""
START_MARKER = "<!-- sodus-decisions:start -->"
END_MARKER = "<!-- sodus-decisions:end -->"

_GUIDE_START = "<!-- sodus-guide:start -->"
_GUIDE_END = "<!-- sodus-guide:end -->"


def host_paths() -> dict[str, Path]:
    return {name: _path(name) for name in ("claude", "codex", "dsh")}


def _path(host: str) -> Path:
    return config.harness_home(host) / ("CLAUDE.md" if host == "claude" else "AGENTS.md")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _guard_write():
    if (os.environ.get("SODUS_ROLE") == "worker" or os.environ.get("SODUS_RUN") == "1"
            or os.environ.get("SODUS_DEPTH", "0") != "0"):
        raise ValueError("recursion_denied")


def _save(path, before, after):
    if before == after:
        return
    _guard_write()
    with handoff._file_lock(path):
        if path.is_symlink() or not path.is_file():
            raise ValueError("unsafe instruction file")
        handoff.atomic_write(path, after, expected_hash=_hash(before))


def _block(text: str, start: str, end: str, rule: str, remove: bool):
    """Keep surrounding bytes, including BOM, original line endings and missing final newline."""
    newline = "\r\n" if "\r\n" in text else "\n"
    generated = newline.join(("", start + " <!-- sha256:" + _hash(rule) + " -->", rule, end, ""))
    if start not in text and end not in text:
        return ("absent", text) if remove else ("available", text + generated)
    if text.count(start) != 1 or text.count(end) != 1:
        raise ValueError("invalid_block")
    # The extra separator preceding a checksummed block belongs to the installer.
    pattern = (r"(\r?\n)" + re.escape(start) + r" <!-- sha256:([a-f0-9]{64}) -->\1"
               + r"([^\r\n]*)\1" + re.escape(end) + r"\1")
    match = re.search(pattern, text)
    if match:
        if match[2] != _hash(match[3]):
            raise ValueError("modified")
        if not remove and match[3] == rule:
            return "current", text
        left, right = text[:match.start()], text[match.end():]
        if remove:
            # Personal lines may have been appended after installation.
            join = match[1] if left and right and not left.endswith(("\r", "\n")) else ""
            return "remove", left + join + right
        return "outdated", left + generated + right
    # Recognize only the exact three-line legacy decision block.
    if start == START_MARKER:
        legacy = re.search(r"(?m)^" + re.escape(start) + r"\r?\n" + re.escape(rule)
                           + r"\r?\n" + re.escape(end) + r"(?:\r?\n|$)", text)
        if legacy:
            if remove:
                return "remove", text[:legacy.start()] + text[legacy.end():]
            return "current", text
    raise ValueError("invalid_block")


def install(host: str | None = None, uninstall: bool = False) -> dict:
    """Compatibility command for the older, opt-in decision rule."""
    _guard_write()
    paths = host_paths()
    installed, failed = [], []
    for name in [host] if host else paths:
        path = paths.get(name)
        if not path or not path.is_file() or path.is_symlink():
            failed.append(dict(host=name, reason="missing or unsafe instruction file"))
            continue
        try:
            before = path.read_bytes().decode("utf-8")
            state, after = _block(before, START_MARKER, END_MARKER, RULE_TEXT, uninstall)
            if state == "available" and RULE_TEXT in before:
                raise ValueError("unmanaged decision rule already present")
            _save(path, before, after)
            installed.append(dict(host=name, path=str(path), action="uninstalled" if uninstall else "installed"))
        except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
            failed.append(dict(host=name, path=str(path), reason=str(exc)))
    return dict(installed=installed, failed=failed)


def check() -> dict:
    result = []
    for name, path in host_paths().items():
        exists = path.is_file()
        row = dict(host=name, path=str(path), exists=exists, installed=False)
        if exists and not path.is_symlink():
            try:
                text = path.read_bytes().decode("utf-8")
                row["installed"] = _block(text, START_MARKER, END_MARKER, RULE_TEXT, False)[0] == "current"
            except (OSError, ValueError):
                row["invalid"] = True
        result.append(row)
    return dict(hosts=result)


def _signals(text):
    flags = []
    if "<!-- sodus-entry:" in text:
        flags.append("legacy_entry")
    if re.search(r"\bsodus\s+v?\d+\.\d+", text, re.I):
        flags.append("pinned_version")
    if re.search(r"\bsodus\b[^\r\n]*--route\s+[\w-]", text, re.I):
        flags.append("fixed_route")
    if text.count(RULE_TEXT) > 1:
        flags.append("duplicate_decisions")
    return flags


_ENTRY = "<!-- sodus-entry: updated 2026-11-11; remove this whole block to uninstall -->"


def _legacy(text):
    """Recognize only technical fragments, not the entire unbounded legacy section."""
    lines = text.splitlines(keepends=True)
    indices = [i for i, line in enumerate(lines) if line.strip().lstrip("\ufeff") == _ENTRY]
    changes = []
    if len(indices) != 1 or text.count("<!-- sodus-entry:") != 1:
        return text, changes
    first = indices[0] + 1
    if first >= len(lines) or not re.fullmatch(r"## sodus(?:（本机任务路由器 / 执行器）)?", lines[first].strip()):
        return text, changes
    for i in range(first + 1, len(lines)):
        line = lines[i]
        if line.lstrip().startswith(("#", "<!-- sodus-guide:", "~~~", "```")):
            break
        if line.startswith("- sodus 0.9.0（2026-11-11 从 nodus 全面改名）"):
            kind = "version"
            lines[i] = line.replace("0.9.0", "版本见 `sodus --version`", 1)
        elif line.startswith("- 派活（推荐 CLI）：") and "sodus run <task-id> --route sol --cwd" in line:
            kind = "route_example"
            lines[i] = line.replace("sodus run <task-id> --route sol --cwd",
                                    "sodus run <task-id> --route <confirmed-route> --cwd", 1)
            lines[i] = lines[i].replace("难任务可 --route opus --allow-expensive", "其他通道需另行核对授权与费用")
        elif (line.strip() == START_MARKER and i + 2 < len(lines)
              and lines[i + 1].strip() == RULE_TEXT and lines[i + 2].strip() == END_MARKER
              and any(x.strip() == RULE_TEXT for x in lines[first:i])):
            kind = "duplicate"
            lines[i:i+3] = ["", "", ""]
        elif line.strip() and line.strip() not in (START_MARKER, END_MARKER):
            kind = "keep_policy"
        else:
            continue
        changes.append(dict(line=i + 1, kind=kind))
    return "".join(lines), changes


def _legacy_edit(path, name, before, row, remove, apply):
    _block(before, START_MARKER, END_MARKER, RULE_TEXT, False)
    _block(before, _GUIDE_START, _GUIDE_END, GUIDANCE, False)
    backup_dir = config.HOME / "guidance-undo"
    if remove:
        backup = backup_dir / (name + "-" + _hash(before) + ".txt")
        if not backup.is_file() or backup.is_symlink():
            row["state"] = "no_matching_backup"
            return
        after = backup.read_bytes().decode("utf-8")
        if _legacy(after)[0] != before:
            raise ValueError("backup_mismatch")
        row["state"] = "restore"
    else:
        after, row["changes"] = _legacy(before)
        if after == before:
            row["state"] = "no_safe_change"
            return
        backup = backup_dir / (name + "-" + _hash(after) + ".txt")
        row["state"] = "migrate"
    digest = _hash("\0".join(("legacy", name, str(path), _hash(before), _hash(after))))
    if apply is None:
        row["preview"] = digest
    elif apply == digest:
        if not remove:
            backup_dir.mkdir(parents=True, exist_ok=True)
            if backup.is_symlink():
                raise ValueError("unsafe_backup")
            if not backup.exists():
                handoff.atomic_write(backup, before, expected_hash="")
            if backup.read_bytes() != before.encode("utf-8"):
                raise ValueError("backup_mismatch")
        _save(path, before, after)
        row["applied"] = True


def guidance(host=None, *, remove=False, apply=None, legacy=False):
    """Read-only by default. No host file contents are returned to callers."""
    if host is not None and host not in config.HARNESS_VENDORS:
        raise ValueError("unknown host")
    if apply is not None:
        _guard_write()
        if not host:
            raise ValueError("select exactly one --host")
    rows = []
    for name in (host,) if host else config.HARNESS_VENDORS:
        row = dict(host=name, applied=False, signals=[])
        rows.append(row)
        if name == "agy":
            row["state"] = "unverified_location"
            continue
        path = _path(name)
        if path.is_symlink() or not path.is_file():
            row["state"] = "unsafe_path" if path.is_symlink() else "missing_file"
            continue
        try:
            before = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeError):
            row["state"] = "unreadable"
            continue
        row["signals"] = _signals(before)
        if legacy:
            try:
                _legacy_edit(path, name, before, row, remove, apply)
            except (OSError, UnicodeError, ValueError):
                row["state"] = "unsafe_legacy"
            continue
        try:
            _block(before, START_MARKER, END_MARKER, RULE_TEXT, False)
            state, after = _block(before, _GUIDE_START, _GUIDE_END, GUIDANCE, remove)
        except ValueError as exc:
            row["state"] = str(exc)
            continue
        if not remove and row["signals"]:
            row["state"] = "legacy_conflict"
            continue
        row["state"] = state
        if before == after:
            continue
        preview = _hash("\0".join((name, str(path), _hash(before), _hash(after))))
        if apply is None:
            row["preview"] = preview
        elif apply == preview:
            _save(path, before, after)
            row["applied"] = True
    if apply is not None and not rows[0]["applied"]:
        raise ValueError("guidance preview unavailable or changed; inspect again")
    return dict(hosts=rows, guidance=None if remove or legacy else GUIDANCE)

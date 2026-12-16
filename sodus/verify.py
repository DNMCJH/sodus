"""Deterministic verification.

The point of this module is to be the one acceptance signal that does not depend
on what an agent says about its own work. It detects a test runner, runs it, and
returns the exit code.

`persist()` turns a verification result into evidence: the full output becomes an
artifact on disk, and a `verify.<phase>` event lands in the run's stream. Without
that, "red then green" is a claim in a terminal scrollback; with it, the next
session can re-read what actually failed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import config, db

MAX_TAIL = 4000
MAX_OUTPUT = 200_000


def detect(cwd: Path) -> dict | None:
    """Find a test command for this project, or None."""
    for marker in ("pyproject.toml", "pytest.ini", "tox.ini", "setup.cfg"):
        if (cwd / marker).exists():
            return {
                "kind": "pytest",
                "cmd": [sys.executable, "-m", "pytest", "-q"],
                "reason": f"{marker} present",
            }
    pkg = cwd / "package.json"
    if pkg.exists():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {}
        if (data.get("scripts") or {}).get("test"):
            runner = "pnpm" if (cwd / "pnpm-lock.yaml").exists() else "npm"
            return {
                "kind": "node",
                "cmd": [runner, "test", "--silent"],
                "reason": "package.json scripts.test",
            }
    if (cwd / "Cargo.toml").exists():
        return {"kind": "cargo", "cmd": ["cargo", "test", "-q"], "reason": "Cargo.toml"}
    if (cwd / "go.mod").exists():
        return {"kind": "go", "cmd": ["go", "test", "./..."], "reason": "go.mod"}
    return None


def run(cmd: list[str], cwd: Path, timeout: int = 600) -> dict:
    started = time.time()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=config.NO_WINDOW,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        return {
            "ok": proc.returncode == 0,
            "exit": proc.returncode,
            "output": output[-MAX_OUTPUT:],
            "tail": output[-MAX_TAIL:],
            "duration_ms": int((time.time() - started) * 1000),
            "cmd": cmd,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "exit": -1,
            "output": f"timeout after {timeout}s",
            "tail": f"timeout after {timeout}s",
            "duration_ms": int((time.time() - started) * 1000),
            "cmd": cmd,
        }
    except OSError as exc:
        return {
            "ok": False,
            "exit": -2,
            "output": f"cannot execute: {exc}",
            "tail": f"cannot execute: {exc}",
            "duration_ms": int((time.time() - started) * 1000),
            "cmd": cmd,
        }


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def subject(rid: str) -> str | None:
    """Bind the requirement and the recorded file set, not an entire checkout."""
    row = db.get_run(rid)
    if not row:
        return None
    task = db.get_task(row["task_id"])
    if not task or row.get("task_revision", 0) != task.get("revision", 0):
        return None
    root = Path(row["cwd"]).resolve()
    items = []
    for item in db.artifacts_for(rid):
        if item["kind"] != "file":
            continue
        path = Path(item["path"]).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return None
        digest = _digest(path)
        if not digest:
            return None
        items.append((str(path.relative_to(root)), digest))
    value = [row["task_id"], task.get("goal"), task.get("acceptance"), sorted(items)]
    if task.get("revision"):
        value.append([(r["revision"], r["correction"]) for r in db.task_revisions(task)])
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def measured(rid: str, cmd: list[str], cwd: Path, *, emit=None, **options) -> dict:
    """Order attempts by when they start, not when a slow process finishes."""
    check_id = db.new_id("check")
    payload = {"check_id": check_id, "cmd": cmd}
    if emit:
        emit(rid, "verify.started", payload)
    else:
        db.append_event(rid, db.next_seq(rid), "verify.started", payload)
    before = subject(rid)
    result = dict(run(cmd, cwd, **options), check_id=check_id, cmd=cmd, subject=before)
    if before != subject(rid):
        result.update(stale=True, ok=False, tail="verification inputs changed while checking")
    return result


def persist(run_id: str, task_id: str, phase: str, result: dict, note: str = "") -> dict:
    """Attach a verification result to a run: file on disk, event in the stream."""
    if not run_id:
        return {}
    out_dir = config.HOME / "runs" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"verify-{phase}.txt"
    cmd = result.get("cmd") or []
    body = result.get("output") or result.get("tail") or ""
    header = (
        f"# verify {phase}\n"
        f"# ok={result.get('ok')} exit={result.get('exit')} "
        f"duration_ms={result.get('duration_ms')}\n"
        f"# cmd: {' '.join(str(c) for c in cmd)}\n"
        + (f"# note: {note}\n" if note else "")
        + "\n"
    )
    while True:
        try:
            stream = path.open("x", encoding="utf-8")
        except FileExistsError:
            path = out_dir / f"verify-{phase}-{db.new_id('check')}.txt"
            continue
        with stream:
            stream.write(header + body)
        break

    digest = _digest(path)
    db.add_artifact(
        run_id, task_id, "verify", str(path), digest, summary=phase
    )
    payload = {
        "phase": phase,
        "check_id": result.get("check_id"),
        "formal": True,
        "expected_failure": result.get("expected_failure", False),
        "infra": infra_failure(result),
        "sha256": digest,
        "subject": result["subject"] if "subject" in result else subject(run_id),
        "stale": bool(result.get("stale")),
        "ok": bool(result.get("ok")),
        "exit": result.get("exit"),
        "duration_ms": result.get("duration_ms"),
        "cmd": cmd,
        "path": str(path),
        "tail": (result.get("tail") or "")[-1500:],
        "note": note,
    }
    db.append_event(run_id, db.next_seq(run_id), f"verify.{phase}", payload)
    return payload


def test_file_hashes(cwd: Path, limit: int | None = None) -> dict[str, str]:
    """Track conventional test suites, including additions and deletions."""
    out = {}
    skip = {".git", "node_modules", "target", "dist", ".venv", "venv", "__pycache__", ".tox"}
    for root, dirs, names in os.walk(cwd):
        dirs[:] = sorted(d for d in dirs if d not in skip)
        folder = Path(root).relative_to(cwd)
        suite = bool({"tests", "test", "__tests__"} & set(folder.parts))
        for name in sorted(names):
            rel = folder / name
            if not (suite or name.startswith("test_") or name.endswith(("_test.py", "_test.go"))
                    or ".test." in name or ".spec." in name or name in ("pytest.ini", "conftest.py")):
                continue
            if rel.suffix not in {".py", ".rs", ".go", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".ini"}:
                continue
            if limit is not None and len(out) >= limit:
                return out
            out[rel.as_posix()] = _digest(cwd / rel)
    return out


def changed_tests(before: dict, cwd: Path) -> list[str]:
    after = test_file_hashes(cwd)
    return sorted(p for p in before.keys() | after.keys()
                  if not before.get(p) or before.get(p) != after.get(p))


def expected_red(result: dict, kind: str, changed: list[str] | None = None) -> bool:
    output = (result.get("output") or result.get("tail") or "").lower()
    code = result.get("exit")
    if result.get("ok") or infra_failure(result) or code in (0, 126, 127):
        return False
    if any(s in output for s in ("modulenotfounderror:", "importerror:", "syntaxerror:",
                                  "cannot find module", "no tests ran", "error collecting")):
        return False
    if kind == "pytest":
        failed = [line[7:].split("::", 1)[0].replace("\\", "/").removeprefix("./")
                  for line in output.splitlines() if line.startswith("failed ")]
        return code == 1 and any(name.lower() in failed for name in changed or [])
    return isinstance(code, int) and 0 < code < 126


def infra_failure(result):
    code = result.get('exit')
    return code in (-1, -2) or (isinstance(code, int) and (code & 0xffffffff) in (0xC000013A, 0xC0000142, 0xC0000005))

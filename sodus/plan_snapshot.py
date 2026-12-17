"""Read-only plan input snapshots. No command is run to stage or validate files."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path, PureWindowsPath
import os
import re
import secrets
import shutil
import tempfile

from . import config


def staging(prefix, source):
    """Private workspace, separate from the source and readable by the host sandbox."""
    original = Path(source).resolve()
    if os.name != "nt":
        parent = Path(tempfile.gettempdir()).resolve()
        if parent.is_relative_to(original):
            raise ValueError("temporary directory overlaps project")
        return Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    # Python 3.13 mkdtemp applies a Windows owner-only ACL which excludes
    # restricted sandbox tokens. Inherit the user's existing Sodus ACL instead.
    parent = config.HOME.resolve() / "staging"
    if parent.resolve() != parent or parent.is_relative_to(original):
        raise ValueError("staging directory overlaps project or is redirected")
    folder = parent / (prefix + secrets.token_hex(16))
    folder.mkdir(parents=True)
    return folder


def _read(root, relative, expected):
    raw = Path(relative)
    if (not raw.parts or raw.is_absolute() or PureWindowsPath(relative).anchor
            or any(v.lower() in ("..", ".git", ".codex", ".agents", ".claude") for v in raw.parts)
            or ":" in relative or "\\" in relative or raw.as_posix() != relative):
        raise ValueError("unsafe snapshot input path")
    source = root / raw
    if (not source.is_file() or source.is_symlink() or source.resolve() != source
            or not source.resolve().is_relative_to(root)):
        raise ValueError("snapshot needs a regular project file")
    content = source.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected:
        raise ValueError("snapshot input changed")
    return content


def validate(root, node):
    files = node.get("readonly_inputs")
    if (not isinstance(files, dict) or not files or set(files) != set(node.get("file_scope", []))
            or not all(isinstance(k, str) and isinstance(v,str) and re.fullmatch("[0-9a-f]{64}",v)
                       for k,v in files.items())):
        raise ValueError("snapshot must pin every file in scope by SHA-256")
    root = Path(root).resolve()
    for k,v in files.items():
        _read(root,k,v)


@contextmanager
def workspace(root, node):
    """A private copy for the native read-only sandbox, never the shared project tree."""
    if not node.get("readonly_inputs"):
        yield str(root)
        return
    source = Path(root).resolve()
    target = staging("review-input-", source)
    try:
        files = node["readonly_inputs"]
        for path,digest in files.items():
            data = _read(source,path,digest)
            dest = target / path
            dest.parent.mkdir(parents=True,exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(data)
        yield str(target)
        actual = {p.relative_to(target).as_posix() for p in target.rglob("*") if not p.is_dir() or p.is_symlink()}
        if actual != set(files):
            raise ValueError("snapshot file set changed")
        for path,digest in files.items():
            _read(target,path,digest)
            _read(source,path,digest)
    finally:
        shutil.rmtree(target)

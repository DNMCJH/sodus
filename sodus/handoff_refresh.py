"""Optional, nonblocking refresh of an existing machine block after local work."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import threading

from . import config, db, handoff


def binding(root):
    if os.environ.get("SODUS_ROLE") == "worker" or os.environ.get("SODUS_RUN") == "1" or os.environ.get("SODUS_DEPTH","0") != "0":
        raise ValueError("a worker cannot enable handoff refresh")
    path = handoff.console_path(root)
    if not path.is_relative_to(root) or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("refresh requires an existing project handoff")
    info = root.stat()
    key = [config.workspace_id(), str(root), info.st_dev, info.st_ino, str(path)]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def enable(root):
    key = binding(root)
    text = handoff.console_path(root).read_text(encoding="utf8")
    if (text.count(handoff.START) != 1 or text.count(handoff.END) != 1
            or text.index(handoff.START) > text.index(handoff.END)):
        raise ValueError("create or repair the machine block before enabling refresh")
    return key


def _grant(root):
    return next((p.get("auto_sync") for p in handoff.registered_projects()
                 if p["resolved_root"] == root), None)


def update(rid):
    from . import project_context
    run = db.get_run(rid)
    if (not run or run["status"] not in ("completed", "failed")
            or (run["kind"] or "work") != "work" or not run["cwd"]):
        return False
    catalog = project_context._catalog()
    rows, links = project_context._facts(0, float("inf"), subject=rid)
    if len(rows) != 1:
        return False
    key, _ = project_context._attribution(rows[0], links, catalog, {})
    if key not in catalog or key != project_context._match(catalog, run["cwd"]):
        return False
    root = catalog[key]["primary"]
    grant = _grant(root)
    if not grant or binding(root) != grant:
        return False
    path = handoff.console_path(root)
    if any(a["kind"] == "file" and Path(a["path"]).resolve() == path for a in db.artifacts_for(rid)):
        return False  # Never invalidate the run's own delivery.
    if db.write_holder(root):
        return False

    @contextmanager
    def write_guard():
        if _grant(root) != grant or binding(root) != grant or handoff.console_path(root) != path:
            raise ValueError("handoff refresh authorization changed")
        # Admission and the short final replace must not overlap. SQLite releases this
        # guard on process death, so a crash cannot strand a synthetic writer.
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if db.overlapping_writer(conn, str(root)):
                raise ValueError("project acquired another writer")
            yield

    handoff.sync(root, automatic=write_guard)
    return True


def after_run(rid):
    """No polling. If the registry has no opt-in, skip before querying any project."""
    reg = handoff.projects_registry_path()
    if not reg.is_file():
        return None
    data = json.loads(reg.read_text(encoding="utf8"))
    rows = data.get("projects",[]) if isinstance(data,dict) else data
    if not isinstance(rows,list) or not any(isinstance(p,dict) and p.get("auto_sync") for p in rows):
        return None
    home, ws = config.HOME, config.workspace_id()

    def collect():
        if (config.HOME, config.workspace_id()) != (home, ws):
            return
        try:
            if update(rid):
                db.append_event(rid, None, "handoff.refreshed", {})
        except Exception as exc:
            db.append_event(rid, None, "handoff.refresh_failed", {"reason":type(exc).__name__})

    thread = threading.Thread(target=collect, name="sodus-handoff", daemon=True)
    thread.start()
    return thread

"""Keep harness observations current without a person running --import.

observe.py only reads DSH's session files when someone types
`sodus debug observe dsh --import`. That is a gap in the
ledger: the board can show money it knew about days ago while today's
conversation sits unread on disk. The daemon already owns a clock for recovery
and reaping, so it sweeps the same store on a timer; the per-file cursor in
observe.scan() makes a sweep cheap once a file has been seen.

Two knobs, both environment variables:

    SODUS_OBSERVE_SYNC=0             turn the sweep off
    SODUS_OBSERVE_SYNC_SECONDS=300   how often to look (default 300)
"""

from __future__ import annotations

from contextlib import closing
import os
import sqlite3
import threading
import time

from . import config, db, observe

DEFAULT_SECONDS = 300.0


def enabled() -> bool:
    override = os.environ.get("SODUS_OBSERVE_SYNC")
    if override is not None:
        return override == "1"
    settings = config.load_config()
    service = settings.get("daemon", {})
    if not isinstance(service, dict):
        return False
    if "observe_dsh" in service:
        return service["observe_dsh"] is True
    # Preserve previously populated legacy workspaces. A new home or setup
    # must not turn on an unrelated session importer just by starting the app.
    path = config.HOME / "sodus.sqlite3"
    if not settings or "automation" in settings or not path.is_file():
        return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as c:
            return c.execute("SELECT 1 FROM observation WHERE workspace_id=? AND harness=? LIMIT 1",
                             (config.workspace_id(), observe.HARNESS)).fetchone() is not None
    except sqlite3.Error:
        return False


def interval() -> float:
    raw = os.environ.get("SODUS_OBSERVE_SYNC_SECONDS", "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SECONDS
    return value if value > 0 else DEFAULT_SECONDS


@db.connection_scope()
def sync_once() -> dict:
    """One import pass. Same call the CLI makes with --import."""
    return observe.scan(dry_run=False)


def _loop(log) -> None:
    while True:
        try:
            result = sync_once()
            inserted = int(result.get("inserted") or 0)
            if inserted:
                log(
                    f"observe sync: imported {inserted} row(s) from "
                    f"{result.get('files', '?')} session file(s)"
                )
        except Exception as exc:  # noqa: BLE001 - a bad sweep must not kill the daemon
            log(f"observe sync failed: {type(exc).__name__}: {exc}")
        time.sleep(interval())


def start(log=lambda _msg: None) -> threading.Thread | None:
    """Start the sweep thread; returns None when it is switched off."""
    if not enabled():
        log("observation import is off for this workspace")
        return None
    log(f"observe sync: every {interval():.0f}s")
    thread = threading.Thread(
        target=_loop, args=(log,), name="observe-sync", daemon=True
    )
    thread.start()
    return thread

"""SQLite admission for model attempts and durable, explicitly queued runs.

A queued run holds neither a model slot nor a write lock. Exactly one
transaction can admit it. After admission we never infer that replay is safe.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import time

from . import config, db


class Full(RuntimeError):
    pass


def available_commit_mib():
    """Windows process commit headroom, distinct from free physical RAM."""
    if os.name != "nt":
        return None
    import ctypes
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
            (name, ctypes.c_uint64) for name in ("physical", "available", "limit", "commit_left",
                                                "virtual", "virtual_left", "extended")]
    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return status.commit_left // (1024 * 1024)
    return None


def limits() -> dict:
    raw = config.load_config().get("concurrency", {})
    if not isinstance(raw, dict) or raw.keys() - {"total", "providers", "harnesses", "groups", "windows_min_commit_mib"}:
        raise ValueError("invalid concurrency settings")
    out = {}
    if "total" in raw:
        out["total"] = raw["total"]
    if "windows_min_commit_mib" in raw:
        out["windows_min_commit_mib"] = raw["windows_min_commit_mib"]
    for group, prefix in (("providers","provider"), ("harnesses","harness")):
        values = raw.get(group, {})
        if not isinstance(values, dict):
            raise ValueError(f"concurrency.{group} must be a mapping")
        for key, value in values.items():
            out[f"{prefix}:{key}"] = value
    if any(type(v) is not int or v < 1 for v in out.values()):
        raise ValueError("concurrency limits must be positive integers")
    groups = raw.get("groups", {})
    if not isinstance(groups,dict):
        raise ValueError("concurrency.groups must be a mapping")
    for name, rule in groups.items():
        if (not name or not isinstance(rule,dict) or set(rule) != {"limit","providers"}
                or type(rule["limit"]) is not int or rule["limit"] <= 0
                or not isinstance(rule["providers"],list) or not rule["providers"]
                or not all(isinstance(p,str) and p for p in rule["providers"])):
            raise ValueError(f"invalid concurrency group: {name}")
        out[f"group:{name}"] = rule
    return out


def _blocker(conn, rid, harness, provider, caps):
    # Endpoints may be shared by several workspaces under one SODUS_HOME.
    # Only counts cross workspace boundaries, never the workload or paths.
    if not caps:
        return ""
    if "windows_min_commit_mib" in caps:
        available = available_commit_mib()
        if available is not None and available < caps["windows_min_commit_mib"]:
            return "memory"
    counts = conn.execute(
        "SELECT COUNT(*),SUM(harness=?),SUM(provider=?) FROM run_schedule"
        " WHERE phase='active' AND run_id<>?", (harness,provider,rid)).fetchone()
    keys = ("total", f"harness:{harness}", f"provider:{provider}")
    for key, used in zip(keys, counts):
        if key in caps and (used or 0) >= caps[key]:
            return key
    for key, group in caps.items():
        if not key.startswith("group:") or provider not in group["providers"]:
            continue
        names = group["providers"]
        marks = ",".join("?" for _ in names)
        n = conn.execute("SELECT COUNT(*) FROM run_schedule WHERE phase='active' AND run_id<>?"
                         f" AND provider IN ({marks})", (rid, *names)).fetchone()[0]
        if n >= group["limit"]:
            return key
    return ""


def blocker(harness, provider):
    caps = limits()
    if not caps:
        return ""
    with db.connect() as conn:
        return _blocker(conn, "", harness, provider, caps)


def _release_finished(conn):
    """Repair interrupted cleanup. A merge lock has no run and must survive."""
    ws = config.workspace_id()
    conn.execute(
        "UPDATE run_schedule SET phase='released',released_at=? WHERE workspace_id=?"
        " AND phase='active' AND worker_pid IS NULL AND EXISTS"
        " (SELECT 1 FROM run r WHERE r.id=run_schedule.run_id AND r.status IN ('completed','failed'))",
        (db.now(), ws))
    conn.execute(
        "UPDATE write_lock SET released_at=? WHERE workspace_id=? AND released_at IS NULL"
        " AND EXISTS (SELECT 1 FROM run r WHERE r.id=write_lock.run_id AND r.status IN ('completed','failed'))"
        " AND NOT EXISTS (SELECT 1 FROM run_schedule s WHERE s.run_id=write_lock.run_id AND s.worker_pid IS NOT NULL)",
        (db.now(), ws))


def _directory_id(cwd):
    stat = Path(cwd).stat()
    if not stat.st_ino:
        raise ValueError("cannot verify queued directory identity")
    return [stat.st_dev, stat.st_ino]


def matches_directory(cwd, ticket):
    """A queued path may have been reused for another directory since submission."""
    try:
        return ticket.get("directory_id") == _directory_id(cwd)
    except (OSError, ValueError):
        return False


def register(conn, rid, data):
    """Called in the transaction that creates the execution and optional lock."""
    row = conn.execute("SELECT id,workspace_id,task_id,parent_run_id,task_revision,cwd FROM run"
                       " WHERE id=? AND workspace_id=?", (rid,config.workspace_id())).fetchone()
    if row["parent_run_id"]:
        from . import recover
        recover.guard_retry_claim(conn, row)
    ticket = data.get("ticket")
    waiting = ticket is not None
    vendor, provider = data["harness"], data["provider"]
    caps = limits()
    if not waiting:
        _release_finished(conn)
        reason = _blocker(conn,rid,vendor,provider,caps)
        if reason:
            raise Full(f"capacity exhausted: {reason}; submit with queue=true to wait")
    now = db.now()
    if waiting:
        ticket = dict(ticket, directory_id=_directory_id(row["cwd"]))
        if "submitted_clock" in ticket:
            # A monotonic clock cannot be carried across boots. Only persist elapsed work.
            ticket["intake_s"] = time.monotonic() - ticket.pop("submitted_clock")
    conn.execute("INSERT INTO run_schedule(run_id,workspace_id,harness,provider,phase,"
                 "queued_at,admitted_at,ticket_json) VALUES (?,?,?,?,?,?,?,?)",
                 (rid,config.workspace_id(),vendor,provider,"preparing" if waiting else "active",
                  now,None if waiting else now,json.dumps(ticket) if waiting else None))


def publish(rid):
    with db.connect() as conn:
        updated = conn.execute("UPDATE run_schedule SET phase='waiting' WHERE run_id=?"
                               " AND workspace_id=? AND phase='preparing'", (rid,config.workspace_id()))
        if updated.rowcount != 1:
            raise RuntimeError("queue registration lost")


def _public(row):
    item = dict(row)
    for k in ("ticket_json","workspace_id","worker_pid"):
        item.pop(k,None)
    end = item.get("admitted_at") or item.get("released_at") or db.now()
    item["wait_seconds"] = round(max(0,end-item["queued_at"]),3)
    return item


def get(rid):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM run_schedule WHERE run_id=? AND workspace_id=?",
                           (rid,config.workspace_id())).fetchone()
    return _public(row) if row else {}


def snapshot():
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT s.*, r.task_id, r.route, r.status FROM run_schedule s JOIN run r ON s.run_id=r.id"
            " WHERE s.workspace_id=? AND s.phase IN ('waiting','preparing','active')"
            " ORDER BY s.queued_at, s.rowid", (config.workspace_id(),)).fetchall()
    return dict(limits=limits(), items=[_public(row) for row in rows])


def waiting():
    with db.connect() as conn:
        return conn.execute(
            "SELECT 1 FROM run_schedule WHERE workspace_id=? AND phase='waiting' LIMIT 1",
            (config.workspace_id(),)).fetchone() is not None


def claim():
    """FIFO among runnable jobs. A busy provider must not stall its peers."""
    ws, caps = config.workspace_id(), limits()
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _release_finished(conn)
        rows = conn.execute(
            "SELECT s.*,r.cwd,r.owner_host FROM run_schedule s JOIN run r ON r.id=s.run_id"
            " WHERE s.workspace_id=? AND s.phase='waiting' AND r.status='queued'"
            " ORDER BY s.queued_at, s.rowid", (ws,)).fetchall()
        for row in rows:
            rid = row["run_id"]
            if row["owner_host"] and row["owner_host"] != socket.gethostname():
                continue
            holder = db.overlapping_writer(conn,row["cwd"])
            reason = "directory" if holder else _blocker(conn,rid,row["harness"],row["provider"],caps)
            if reason:
                if reason != row["reason"]:
                    conn.execute("UPDATE run_schedule SET reason=? WHERE run_id=?", (reason,rid))
                continue
            now = db.now()
            conn.execute("INSERT INTO write_lock(id,workspace_id,cwd,run_id,acquired_at)"
                         " VALUES(?,?,?,?,?)",(db.new_id("lock"), ws,row["cwd"],rid,now))
            conn.execute("UPDATE run_schedule SET phase='active',admitted_at=? WHERE run_id=?",(now,rid))
            conn.execute("UPDATE run SET owner_pid=?,owner_host=?,started_at=? WHERE id=?",
                         (os.getpid(),socket.gethostname(),now,rid))
            # An unreadable ticket must fail individually in _launch_waiter.
            # Rolling this transaction back would put it first in line forever.
            try:
                ticket = json.loads(row["ticket_json"])
                if not isinstance(ticket, dict):
                    ticket = {}
                if "intake_s" in ticket:
                    ticket["submitted_clock"] = time.monotonic() - ticket["intake_s"] - (now - row["queued_at"])
            except (TypeError, ValueError, OverflowError, RecursionError):
                ticket = {}
            return rid, ticket
    return None


def use_provider(rid, provider):
    """Recheck an actual fallback against the destination's capacity."""
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT harness,provider FROM run_schedule WHERE run_id=?"
                           " AND workspace_id=? AND phase='active'",
                           (rid,config.workspace_id())).fetchone()
        if not row or row["provider"] == provider:
            return
        reason = _blocker(conn,rid,row["harness"],provider,limits())
        if reason:
            raise Full(f"capacity exhausted: {reason}")
        conn.execute("UPDATE run_schedule SET provider=? WHERE run_id=?",(provider,rid))


def _lease(rid):
    return config.HOME / "runs" / rid / "worker.lease"


@contextmanager
def launch_lease(rid):
    """The kernel retains a marker across spawn even if the parent dies before saving the PID."""
    path = _lease(rid)
    if os.name == "nt":
        import msvcrt
        import subprocess

        # Delete-on-last-close follows the inherited handle, including after a crash.
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_TEMPORARY, 0o600)
        try:
            os.set_inheritable(fd, True)
            startup = subprocess.STARTUPINFO()
            startup.lpAttributeList = {"handle_list": [msvcrt.get_osfhandle(fd)]}
            yield {"startupinfo": startup, "close_fds": True}
        finally:
            os.close(fd)
    else:
        import fcntl

        with path.open("a+b") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield {"pass_fds": (lease.fileno(),)}


def lease_active(rid):
    """Probe a dead owner or a late exit. Uncertain leases retain exclusion."""
    path = _lease(rid)
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            import stat

            # A reboot may leave a zero-byte marker without its inherited handle.
            # An exclusive OPEN_EXISTING probe cannot succeed while the writer
            # or its child still holds the read/write, delete-on-close handle.
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_size
                    or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return True
            kernel = ctypes.WinDLL("kernel32")
            open_file = kernel.CreateFileW
            open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
            open_file.restype = wintypes.HANDLE
            generic_read, open_existing = 0x80000000, 3
            handle = open_file(str(path), generic_read, 0, None, open_existing, 0, None)
            if handle == wintypes.HANDLE(-1).value:
                return True
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            if not kernel.CloseHandle(handle):
                return True  # A leaked handle must not be mistaken for a free slot.
            return False
        import fcntl

        with path.open("rb") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def child(rid, pid):
    with db.connect() as conn:
        conn.execute("UPDATE run_schedule SET worker_pid=? WHERE run_id=? AND workspace_id=? AND phase='active'",
                     (pid,rid,config.workspace_id()))


def release(rid):
    # Release before dependent reviews need a slot, including a global limit of one.
    with db.connect() as conn:
        conn.execute("UPDATE run_schedule SET phase='released',released_at=?,worker_pid=NULL"
                     " WHERE run_id=? AND workspace_id=? AND phase IN ('active','preparing')",
                     (db.now(),rid,config.workspace_id()))


def cancel(rid):
    with db.connect() as conn:
        now = db.now()
        updated = conn.execute(
            "UPDATE run_schedule SET phase='cancelled',released_at=? WHERE run_id=?"
            " AND workspace_id=? AND phase='waiting'", (now,rid,config.workspace_id()))
        if not updated.rowcount:
            return False
        conn.execute("UPDATE run SET status='failed',ended_at=?,error='cancelled before dispatch'"
                     " WHERE id=? AND status='queued'", (now,rid))
    return True


def orphan_candidates():
    # A stalled run can retain a capacity slot even after its write lock is gone.
    with db.connect() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT r.*,s.phase AS admission_phase,s.worker_pid FROM run r"
            " LEFT JOIN run_schedule s ON r.id=s.run_id WHERE r.workspace_id=?"
            " AND (r.status IN ('queued','running') OR (r.status='stalled' AND"
            " (s.phase='active' OR EXISTS(SELECT 1 FROM write_lock w"
            " WHERE w.run_id=r.id AND w.released_at IS NULL))))"
            " AND COALESCE(s.phase,'')!='waiting'",(config.workspace_id(),))]

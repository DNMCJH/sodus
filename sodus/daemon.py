"""Detached lifecycle for the HTTP daemon: `sodus up` / `sodus down`.

Why this exists: `serve` runs in the foreground, which means the board dies the
moment the terminal, the editor, or the agent session that launched it goes
away. That failure is silent — the page keeps loading from cache, the widget
shows "Sodus 没在跑", and nothing says who killed it. Every serious daemon has
an `up` that detaches; ours did not.

The state is a small JSON file next to the token, so a later invocation (or a
different shell) can find the process it started.
"""

from __future__ import annotations

import csv
import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import config

#: The child must outlive us: no console window, its own process group.
_DETACH = 0
if os.name == "nt":  # pragma: no cover - platform constants
    _DETACH = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP

DEFAULT_PORT = 4199


def state_path() -> Path:
    return config.HOME / "daemon.json"


def log_path() -> Path:
    return config.HOME / "daemon.log"


def read_state() -> dict:
    """What we recorded last time we started a daemon. `{}` when unknown."""
    try:
        return json.loads(state_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(pid: int, port: int) -> dict:
    state = {"pid": int(pid), "port": int(port), "started": time.time()}
    state_path().write_text(json.dumps(state, ensure_ascii=False), "utf-8")
    return state


def clear_state() -> None:
    try:
        state_path().unlink()
    except OSError:
        pass


def _local_health(port, timeout):
    """Local HTTP only. Bound the Windows closed-port delay separately from reads."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=min(.1, timeout))
    try:
        conn.connect()
        conn.sock.settimeout(timeout)
        conn.request("GET", "/health")
        with conn.getresponse() as resp:
            if resp.status == 200:
                return resp.read(65537)
    except (OSError, http.client.HTTPException, ValueError, OverflowError):
        return None
    finally:
        conn.close()


def health(port: int, timeout: float = 1.0) -> bool:
    """Is a Sodus daemon answering on this port right now?"""
    return _local_health(port, timeout) is not None


def health_info(port: int, timeout: float = 1.0) -> dict:
    """What the daemon on this port says about itself ({} when unreachable).

    The important field is `home`: a daemon serving a *different* state
    directory answers /health just fine, and every number on its board belongs
    to somebody else's work.
    """
    body = _local_health(port, timeout)
    if not body or len(body) > 65536:
        return {}
    try:
        data = json.loads(body)
        return data if isinstance(data, dict) else {}
    except (ValueError, RecursionError):
        return {}


def same_home(info: dict) -> bool:
    """Is this daemon reading the same state directory as us?

    Older builds did not report `home`; treat that as "cannot prove it is a
    different one" so an upgrade does not lock the operator out.
    """
    remote = str((info or {}).get("home") or "")
    return (not remote) or remote == config.home_id()


def alive(pid: int) -> bool:
    """Is this pid a live process? (Cheap; does not prove it is *our* daemon.)"""
    if not pid:
        return False
    if os.name == "nt":  # pragma: no cover - platform branch
        try:
            # Localized tasklist output may use the OEM code page even under -X utf8.
            proc = subprocess.run(
                ["tasklist", "/FI", f"PID eq {int(pid)}", "/NH", "/FO", "CSV"],
                capture_output=True, timeout=5, check=False, creationflags=config.NO_WINDOW,
            )
            if proc.returncode or not proc.stdout:
                return True  # Failed probe: keep the owner's lock.
            rows = csv.reader(proc.stdout.decode("ascii", errors="replace").splitlines())
            return any(len(row) > 1 and row[1] == str(int(pid)) for row in rows)
        except (OSError, subprocess.SubprocessError, csv.Error):
            return True
    try:  # pragma: no cover - posix branch
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True  # Permission or probe failure is not proof of process exit.


def status(port: int = DEFAULT_PORT) -> dict:
    """What a human wants to know: is it up, on which port, since when."""
    state = read_state()
    port = int(state.get("port") or port)
    up = health(port)
    info = health_info(port) if up else {}
    return {
        "up": up,
        "version": info.get("version"),
        "home_mismatch": bool(up) and not same_home(info),
        "remote_home": info.get("home") or "",
        "port": port,
        "pid": state.get("pid") if up else None,
        "started": state.get("started") if up else None,
        "url": f"http://127.0.0.1:{port}/" if up else "",
    }


def start(port: int = DEFAULT_PORT, wait: float = 20.0) -> dict:
    """Start the daemon detached and wait until it answers (or fail loudly).

    Returns status-shaped dicts with an `ok` key so the CLI can print one line
    either way. Never raises for the ordinary "already running" case.
    """
    current = status(port)
    if current["up"]:
        if current.get("home_mismatch"):
            return {
                **current,
                "ok": False,
                "error": (
                    f"port {port} is serving a different state directory "
                    f"(home {current.get('remote_home') or '?'} vs ours); refusing to "
                    "report it as ours - stop that daemon or pick another --port"
                ),
            }
        return {**current, "ok": True, "already": True}

    config.ensure_dirs()
    log = log_path()
    with open(log, "ab") as sink:
        proc = subprocess.Popen(
            [sys.executable, "-m", "sodus", "serve", "--port", str(int(port))],
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
            creationflags=_DETACH,
            start_new_session=os.name != "nt",
            close_fds=True,
            cwd=str(config.HOME),
        )
    write_state(proc.pid, port)

    deadline = time.time() + wait
    while time.time() < deadline:
        if health(port):
            return {**status(port), "ok": True, "already": False}
        if proc.poll() is not None:
            clear_state()
            return {"ok": False, "error": f"daemon exited immediately (code {proc.returncode})",
                    "log": str(log)}
        time.sleep(0.25)
    return {"ok": False, "error": f"daemon did not answer within {wait:.0f}s", "log": str(log)}


def stop(port: int = DEFAULT_PORT) -> dict:
    """Stop whatever we started. Safe to call when nothing is running."""
    state = read_state()
    pid = int(state.get("pid") or 0)
    port = int(state.get("port") or port)
    if not pid:
        # No record, but something may still answer (started by hand / old
        # version): say so instead of pretending we stopped it.
        return {"ok": not health(port), "stopped": False,
                "note": "no pid recorded" + ("; something still listens" if health(port) else "")}
    info = health_info(port)
    if not info and not alive(pid) and not health(port):
        clear_state()
        return {"ok": True, "stopped": False, "pid": pid, "note": "already offline"}
    if info.get("pid") != pid or info.get("home") != config.home_id():
        return {"ok": False, "stopped": False, "pid": pid,
                "note": "daemon identity not confirmed; no process was stopped"}
    if os.name == "nt":  # pragma: no cover - platform branch
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, check=False,
                       creationflags=config.NO_WINDOW)
    else:  # pragma: no cover - posix branch
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    deadline = time.time() + 10
    while time.time() < deadline and health(port):
        time.sleep(0.2)
    if health(port):
        return {"ok": False, "stopped": False, "pid": pid, "note": "daemon still answering"}
    if read_state().get("pid") == pid:
        clear_state()
    return {"ok": True, "stopped": True, "pid": pid}


from contextlib import contextmanager


@contextmanager
def instance_lock(filename="daemon.lock"):
    """Kernel-owned lock: released on crash, shared by every daemon port."""
    config.HOME.mkdir(parents=True, exist_ok=True)
    with (config.HOME / filename).open('a+b') as lock:
        lock.seek(0)
        if not lock.read(1):
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == 'nt':
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def recover_for_mcp(port: int = DEFAULT_PORT) -> None:
    """Opt in to restoring a daemon recorded before an unexpected shutdown.

    Check before the HTTP request. Replaying a failed write can duplicate work.
    An explicit stop clears the record, so it cannot trigger a restart here.
    """
    settings = config.load_config().get("daemon")
    if not isinstance(settings, dict) or settings.get("restart_on_mcp") is not True:
        return
    if (os.environ.get("SODUS_ROLE") == "worker" or os.environ.get("SODUS_RUN") == "1"
            or os.environ.get("SODUS_DEPTH","0") != "0"):
        return

    def serving():
        info = health_info(port)
        if not info:
            return False
        if info.get("home") != config.home_id():
            raise RuntimeError("daemon uses a different state directory")
        return True

    if serving():
        return
    state = read_state()
    if (not isinstance(state, dict) or state.get("port") != port
            or type(state.get("pid")) is not int or state["pid"] <= 0):
        return
    deadline = time.monotonic() + 20
    while True:
        try:
            with instance_lock("mcp-start.lock"):
                if serving() or read_state() != state or alive(state["pid"]):
                    return
                result = start(port=port)
                if not result.get("ok") or not serving():
                    raise RuntimeError("daemon recovery failed; inspect sodus up")
                return
        except (PermissionError, BlockingIOError):
            # Another MCP bridge may already be starting the same service.
            if serving():
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("timed out waiting for daemon recovery") from None
            time.sleep(0.1)

"""Read-back contracts for older homes, independent checks and late results."""
import hashlib

import pytest

from sodus import config, db, runner, verify
from sodus.cli import client


@pytest.fixture
def task(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "current")
    monkeypatch.setenv("SODUS_WORKSPACE", "one")
    return db.create_task("review history")["id"]


def make_run(tid):
    rid = db.create_run(tid, "codex", str(config.HOME))["id"]
    db.update_run(rid, status="completed")
    return rid


def put(tid, rid, text, legacy=False):
    f = config.HOME / "runs" / rid / "handoff.md"
    f.parent.mkdir(parents=True)
    f.write_text(text, encoding="utf-8")
    digest = hashlib.sha256(f.read_bytes()).hexdigest()
    path = str(f).replace("current", ".nodus") if legacy else str(f)
    db.add_handoff(tid, rid, path, digest[:16] if legacy else digest)
    return f


def test_handoff_scope_and_migration(task, mcp_http, monkeypatch):
    a, b = make_run(task), make_run(task)
    f = put(task, a, "old", True)
    assert runner.recent_handoff(task) == "old"
    put(task, b, "new")
    url = f"/runs/{a}/handoff"
    assert client.call("GET", url)["text"] == "new"
    exact = client.call("GET", url + "?scope=run")
    assert exact["text"] == "old" and exact["from_run_id"] == a
    f.write_text("rewritten", encoding="utf-8")
    changed = client.call("GET", url + "?scope=run")
    assert changed["integrity"] == "mismatch" and not changed["text"]
    assert not changed["path"]
    f.unlink()
    assert client.call("GET", url + "?scope=run")["integrity"] == "missing"
    monkeypatch.setenv("SODUS_WORKSPACE", "two")
    assert not client.call("GET", url)["text"]


def test_most_recent_per_command_and_late_results(task):
    rid = make_run(task)

    def emit(event, cmd, attempt):
        db.append_event(rid, db.next_seq(rid), "verify." + event,
                        {"cmd": [cmd], "check_id": attempt, "ok": event == "green"})

    emit("started", "pytest", "one")
    emit("started", "pytest", "two")
    emit("red", "pytest", "two")
    emit("green", "pytest", "one")
    assert db.verify_states([rid])[rid] == "red"
    emit("green", "smoke", "three")
    assert db.verify_states([rid])[rid] == "red"
    emit("green", "pytest", "four")
    assert db.verify_states([rid])[rid] == "ok"
    emit("started", "smoke", "five")
    assert db.verify_states([rid]).get(rid, "none") == "none"


def test_current_recheck_blocks_older_green(task):
    rid = make_run(task)
    for ok in (True, False):
        verify.persist(rid, task, "green" if ok else "red",
                       {"ok": ok, "cmd": ["pytest"], "exit": int(not ok)})
    assert db.verify_states([rid])[rid] == "red"


def test_rewrite_during_test_blocks_success(task, monkeypatch):
    rid = make_run(task)
    source = config.HOME / "example.py"
    source.write_bytes(b"original")
    db.add_artifact(rid, task, "file", str(source), hashlib.sha256(b"original").hexdigest())
    def changed(*a, **kw):
        source.write_bytes(b"edited while testing")
        return dict(exit=0, ok=True)
    monkeypatch.setattr(verify, "run", changed)
    result = verify.measured(rid, ["pytest"], config.HOME)
    assert result["ok"] is False
    assert result["stale"] is True

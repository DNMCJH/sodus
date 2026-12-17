"""Timing boundaries, lossless progress and bounded wait regressions."""

from concurrent.futures import ThreadPoolExecutor
import json
import sys
import threading

import pytest

from sodus import agents, config, db, mcp, meter, providers, routes, runner
from sodus.cli import client


@pytest.fixture
def job(tmp_path, monkeypatch, mcp_http):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    monkeypatch.setenv("SODUS_WORKSPACE", "bench")
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    config.token()
    work = tmp_path / "work"
    work.mkdir()
    return db.create_task("fixture")["id"], work


def test_atomic_stream_sequence_and_visibility(job):
    tid, root = job
    rid = db.create_run(tid, "test", str(root))["id"]
    def writer(i):
        with db.connection_scope():
            for n in range(12):
                db.append_event(rid, None, "message", {"worker": i, "n": n})
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(writer, range(4)))
    rows = db.events_after(rid)
    assert [r["seq"] for r in rows] == list(range(1, 49))
    assert {(e["payload"]["worker"], e["payload"]["n"]) for e in rows} == {
        (i, n) for i in range(4) for n in range(12)
    }


def test_follow_returns_tool_error_before_exit_and_keeps_cursor(job, monkeypatch):
    tid, root = job
    rid = db.create_run(tid, "test", str(root))["id"]
    db.update_run(rid, status="running")
    ready = threading.Event()
    subscribe = runner.BUS.subscribe
    def hooked():
        q = subscribe()
        ready.set()
        return q
    monkeypatch.setattr(runner.BUS, "subscribe", hooked)
    path = f"/runs/{rid}?after=0&wait_ms=5000"
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.call, "GET", path)
        assert ready.wait(2)
        runner.RUNNER._emit(rid, "tool_result", {"ok": False, "text": "blocked"})
        data = pending.result(timeout=2)
    assert data["status"] == "running"
    assert [e["payload"]["text"] for e in data["events"]] == ["blocked"]
    assert not runner.BUS._subs
    db.update_run(rid, status="completed")
    assert client.call("GET", f"/runs/{rid}?after=1&wait_ms=1000")["events"] == []
    for query in ("wait_ms=-1", "wait_ms=10001", "wait_ms=bad", "after=-2&wait_ms=1"):
        with pytest.raises(RuntimeError, match="400"):
            client.call("GET", f"/runs/{rid}?{query}")


def test_watch_drains_large_completed_backlog_once(job, capsys):
    tid, root = job
    rid = db.create_run(tid, "test", str(root))["id"]
    with db.connect() as c:
        c.executemany("INSERT INTO event(run_id,seq,type,payload_json,ts) VALUES(?,?,?,?,?)",
                      [(rid, n, "message", json.dumps({"text": str(n)}), 100)
                       for n in range(1, 506)])
    db.update_run(rid, status="completed")
    assert client.watch(rid) == 0
    assert capsys.readouterr().out.splitlines() == [str(n) for n in range(1, 506)]


def test_gateway_unavailable_does_not_sleep_or_invent_free_usage(monkeypatch):
    def down(*args, **kwargs):
        raise ConnectionRefusedError("offline")
    monkeypatch.setattr(meter, "_get_json", down)
    monkeypatch.setattr(meter.time, "sleep", lambda *_: pytest.fail("retrying an offline gateway"))
    assert meter.request_cost("session", settle=6) is None


def test_gateway_can_still_settle_when_reachable(monkeypatch):
    calls = iter([{"rows": []}, {"rows": [{"session":"s", "cost": 0.125, "priced": True}]}])
    monkeypatch.setattr(meter, "_get_json", lambda *a, **kw: next(calls))
    monkeypatch.setattr(meter.time, "sleep", lambda *_: None)
    assert meter.request_cost("s", settle=6) == (0.125, 1)


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize("jump", [False, True])
def test_measured_task_has_disjoint_phases_and_no_early_pass(job, monkeypatch, queued, jump):
    tid, root = job
    if jump:
        # Move only the system wall clock backwards while the actual child runs.
        import time
        import types
        original = runner.Runner._pump
        offset = [0]
        def pump(*a, **kw):
            offset[0] = -120
            return original(*a, **kw)
        clock = types.SimpleNamespace(**vars(time))
        clock.time = lambda: time.time() + offset[0]
        monkeypatch.setattr(runner, "time", clock)
        monkeypatch.setattr(runner.Runner, "_pump", pump)
    worker = root / "worker.py"
    worker.write_text("import sys,json\nsys.stdin.read()\nprint(json.dumps(dict(type='result', result='OK')))\n")
    monkeypatch.setitem(agents.SPECS, "fixture", agents.AgentSpec(
        name="fixture", vendor="claude", command=(sys.executable, "-I", str(worker)),
        accepts=(providers.ANTHROPIC,)))
    monkeypatch.setattr(config, "load_secrets", lambda ws=None: {"K": "dummy"})
    providers.upsert(providers.Provider(name="sample", protocol=providers.ANTHROPIC,
                                       base_url="https://example.invalid", key_secret="K"))
    routes.upsert(routes.Route(name="fixture", agent="fixture", providers=("sample",)))
    reply = mcp.call_tool("sodus_run", dict(task_id=tid, cwd=str(root), route="fixture",
                                           wait=True, queue=queued, request_id="same"))
    assert not reply["isError"], reply
    payload = json.loads(reply["content"][0]["text"])
    assert payload["status"] == "completed" and payload["delivery"] == "unverified"
    timing = payload["timing"]
    assert timing["harness_s"] > 0 and timing["verify_s"] == timing["review_s"] == 0
    assert (timing["queue_s"] > 0) == queued
    assert sum(timing[k] for k in ("queue_s","harness_s","verify_s","review_s","meter_s","other_s")) == pytest.approx(
        timing["total_s"], abs=0.00001)
    assert timing["control_pct"] == pytest.approx(
        100 * (timing["meter_s"] + timing["other_s"]) / timing["total_s"], abs=.01)
    assert client.call("GET", f"/tasks/{tid}/context")["timing"] == timing
    assert db.get_run(payload["run_id"])["status"] == "completed"
    assert not db.write_holder(str(root))


def test_mcp_progress_cursor_signals_issue_without_exposing_content_or_retry(job):
    tid, root = job
    rid = db.create_run(tid, "test", str(root))["id"]
    db.update_run(rid, status="running")
    runner.RUNNER._emit(rid, "message", {"text": "sensitive-message-0293"})
    runner.RUNNER._emit(rid, "tool_result", {"ok": False, "text": "sensitive-error-3128"})

    def progress(after):
        reply = mcp.call_tool("sodus_run_status", {"run_id": rid, "after": after, "wait_ms": 0})
        assert not reply["isError"], reply
        assert "sensitive-" not in str(reply)
        return json.loads(reply["content"][0]["text"])

    first = progress(0)
    assert first["status"] == "running"
    assert first["progress"]["signals"] == [{"seq": 2, "type": "tool_result"}]
    assert progress(first["progress"]["cursor"])["progress"]["signals"] == []
    assert db.count_runs() == 1 and db.get_run(rid)["status"] == "running"
    for cursor in (-1, 0.5, True):
        assert mcp.call_tool("sodus_run_status", {"run_id": rid, "after": cursor})["isError"]
    db.update_run(rid, status="completed")
    assert progress(2)["delivery"] == "unverified"


def test_connection_scope_does_not_steal_transaction_or_cross_threads(job):
    tid, root = job
    with db.connection_scope():
        with db.connect() as a:
            a.execute("BEGIN IMMEDIATE")
            a.execute("UPDATE task SET title='private' WHERE id=?", (tid,))
            assert db.get_task(tid)["title"] != "private"
            assert a.in_transaction
            a.rollback()
        assert db.get_task(tid)["title"] != "private"
        with db.connect() as b:
            assert b is a
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(lambda: db.get_task(tid)["id"]).result() == tid
    import sqlite3
    with pytest.raises(sqlite3.ProgrammingError):
        a.execute("SELECT 1")


def test_timing_separates_retry_metering_and_nested_review():
    from sodus.telemetry import run_timing
    schedule = {"queued_at": 2, "admitted_at": 5}
    attempts = [dict(meter_s=.5, harness_s=1), dict(meter_s=.5, harness_s=4)]
    timing = run_timing(1, 16, schedule, attempts, 2, 3)
    assert timing == dict(total_s=15, queue_s=3, harness_s=5, meter_s=1, verify_s=2,
                          review_s=3, other_s=1, control_pct=pytest.approx(200 / 15))
    assert run_timing(1, 3, schedule, attempts, 2, 3) is None
    assert run_timing(None, 16, schedule, attempts, 2, 3) is None


def test_gateway_first_receipt_can_arrive_after_connect_timeout():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import time

    class Gateway(BaseHTTPRequestHandler):
        def do_GET(self):
            time.sleep(.35)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"rows":[{"session":"test","priced":true,"cost":0.4}]}')

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            assert meter.request_cost("test", f"http://127.0.0.1:{server.server_port}") == (.4, 1)
        finally:
            server.shutdown()
            thread.join()


def test_no_fake_timing_on_historical_completion(job):
    tid, root = job
    rid = db.create_run(tid, "test", str(root))["id"]
    db.update_run(rid, status="completed")
    assert client.call("GET", f"/runs/{rid}")["mcp"]["timing"] is None
    assert client.call("GET", f"/tasks/{tid}/context")["timing"] is None


def test_mcp_wait_on_old_daemon_is_bounded_and_read_only(job, monkeypatch):
    tid, root = job
    calls = []
    answers = iter(["running", "completed"])

    def old(method, path, body=None):
        calls.append((method, path))
        if method == "POST":
            return {"id": "run-test"}
        return {"mcp": {"status": next(answers)}}

    monkeypatch.setattr(client, "call", old)
    result = mcp.call_tool("sodus_run", {"task_id": tid, "cwd": str(root), "wait": True})
    assert not result["isError"]
    assert json.loads(result["content"][0]["text"])["status"] == "completed"
    assert [m for m, _ in calls] == ["POST", "GET", "GET"]
    assert "wait_ms=" in calls[1][1]

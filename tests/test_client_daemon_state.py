"""A daemon started from the CLI client must be stoppable by `sodus down`.

`ensure_daemon` starts the daemon as a side effect of any command that needs
it. That path used to skip the state file `daemon.start` writes, so
`daemon.json` kept pointing at a dead pid while another process was serving:
`sodus down` killed nothing, and `sodus up` reported a pid that no longer
existed. The rule is one state file and one fact in it -- whoever spawns the
daemon records the pid.
"""

from __future__ import annotations

from sodus.cli import client


class _FakeProc:
    pid = 4321


def test_ensure_daemon_records_the_pid_it_spawned(tmp_path, monkeypatch):
    recorded = {}

    calls = {"n": 0}

    def fake_alive(port=4199):
        # First call is the pre-spawn check (down); the loop then sees the
        # daemon answering.
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(client.config, "HOME", tmp_path)
    monkeypatch.setattr(client, "alive", fake_alive)
    monkeypatch.setattr(client.subprocess, "Popen", lambda *args, **kwargs: _FakeProc())
    monkeypatch.setattr(
        client, "write_state", lambda pid, port: recorded.update(pid=pid, port=port)
    )

    client.ensure_daemon()

    assert recorded == {"pid": 4321, "port": 4199}


def test_uses_only_a_valid_recorded_port(monkeypatch):
    for value in (None, -1, 0, 65536, True, "4242", []):
        monkeypatch.setattr(client.daemon,"read_state",lambda:{"port":value})
        assert client._instance_port() == 4199
    monkeypatch.setattr(client.daemon,"read_state",lambda:{"port":5183})
    assert client._instance_port() == 5183


def test_wrong_instance_never_receives_token_or_work(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(client.config, "HOME", tmp_path)
    monkeypatch.setattr(client.config, "token", lambda:pytest.fail("credential read"))
    monkeypatch.setattr(client._LOCAL,"open",lambda *a,**kw:pytest.fail("work sent"))
    monkeypatch.setattr(client.daemon, "health_info", lambda *a:{"ok":True, "home":"different"})
    with pytest.raises(RuntimeError,match="different state"):
        client.call("POST","/tasks",{"goal":"local only"})


def test_dropped_first_health_response_does_not_lose_or_repeat_a_write(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    import threading

    calls = []
    monkeypatch.setattr(client.config, "HOME", tmp_path)
    monkeypatch.setattr(client.config, "token", lambda: "fixture")

    class Local(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append((self.path, self.headers.get("Authorization")))
            if len(calls) == 1:
                self.close_connection = True
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True, "home": client.config.home_id()}).encode())

        def do_POST(self):
            calls.append((self.path, self.headers.get("Authorization")))
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"id":"saved"}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Local) as service:
        monkeypatch.setattr(client, "BASE", f"http://127.0.0.1:{service.server_port}")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            assert client.call("POST", "/tasks", {"goal": "local only"}) == {"id": "saved"}
            assert calls == [("/health", None), ("/health", None), ("/tasks", "Bearer fixture")]
        finally:
            service.shutdown()
            thread.join(2)


def test_empty_health_then_foreign_or_unreachable_never_sends_work(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(client.config, "HOME", tmp_path)
    monkeypatch.setattr(client.config, "token", lambda: pytest.fail("credential read"))
    for last, message in [({}, "unreachable"), ({"ok": True, "home": "foreign"}, "different state")]:
        results = iter([{}, last])
        monkeypatch.setattr(client.daemon, "health_info", lambda port: next(results))
        with pytest.raises(RuntimeError, match=message):
            client.call("POST", "/tasks", {"goal": "local only"})
        assert list(results) == []

"""`sodus up` / `sodus down` must be honest about what is running.

No real processes are spawned here: `start`/`stop` are exercised through the
state file and the health probe, which is where the interesting decisions live.
"""

from __future__ import annotations

from sodus import daemon


def test_state_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon, "state_path", lambda: tmp_path / "daemon.json")
    assert daemon.read_state() == {}
    daemon.write_state(4321, 4199)
    assert daemon.read_state()["pid"] == 4321
    daemon.clear_state()
    assert daemon.read_state() == {}


def test_status_reports_down_when_nothing_answers(monkeypatch):
    monkeypatch.setattr(daemon, "read_state", lambda: {"pid": 1, "port": 59999})
    monkeypatch.setattr(daemon, "health", lambda port, timeout=1.0: False)
    st = daemon.status()
    assert st["up"] is False
    assert st["pid"] is None       # a dead pid must not be reported as ours
    assert st["url"] == ""


def test_status_reports_up_with_recorded_pid(monkeypatch):
    monkeypatch.setattr(daemon, "read_state", lambda: {"pid": 77, "port": 4199, "started": 1.0})
    monkeypatch.setattr(daemon, "health", lambda port, timeout=1.0: True)
    st = daemon.status()
    assert st["up"] and st["pid"] == 77 and st["url"].endswith(":4199/")


def test_start_is_idempotent_when_already_up(monkeypatch):
    monkeypatch.setattr(daemon, "read_state", lambda: {"pid": 77, "port": 4199})
    monkeypatch.setattr(daemon, "health", lambda port, timeout=1.0: True)
    # /health of whatever really listens on 4199 is not this test's business:
    # without the stub it fails on a machine whose live daemon uses a different
    # SODUS_HOME (a test run under a temp home, for one).
    monkeypatch.setattr(
        daemon, "health_info", lambda port, timeout=1.0: {"home": daemon.config.home_id()}
    )
    result = daemon.start()
    assert result["ok"] and result["already"] is True


def test_version_drift_is_visible_without_stopping_a_daemon(monkeypatch, capsys):
    from sodus.cli import build_parser
    from sodus.cli.commands import system

    monkeypatch.setattr(daemon, 'read_state', lambda: {'pid': 77, 'port': 4199})
    monkeypatch.setattr(daemon, 'health', lambda port: True)
    monkeypatch.setattr(daemon, 'health_info', lambda port: {'version': '0.0.1'})
    args = build_parser().parse_args(['up'])
    assert args.func(args) == 0
    output = capsys.readouterr().out
    assert '0.0.1' in output and daemon.config.VERSION in output and 'sodus down' in output
    assert system._daemon_version()[0] is False
    monkeypatch.setattr(daemon, 'health_info', lambda port: {'version': daemon.config.VERSION})
    assert system._daemon_version()[0] is True
    monkeypatch.setattr(daemon, 'health', lambda port: False)
    assert system._daemon_version()[0] is True


def test_stop_without_a_record_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon, "state_path", lambda: tmp_path / "daemon.json")
    monkeypatch.setattr(daemon, "health", lambda port, timeout=1.0: True)
    result = daemon.stop()
    # Something still answers but we never recorded a pid: refusing to claim we
    # stopped it is the whole point.
    assert result["ok"] is False
    assert "no pid recorded" in result["note"]


def test_same_home_accepts_its_own_fingerprint(monkeypatch):
    monkeypatch.setattr(daemon.config, "home_id", lambda: "abc123")
    assert daemon.same_home({"home": "abc123"}) is True


def test_same_home_rejects_another_state_directory(monkeypatch):
    monkeypatch.setattr(daemon.config, "home_id", lambda: "abc123")
    assert daemon.same_home({"home": "def456"}) is False


def test_same_home_tolerates_an_older_daemon(monkeypatch):
    # A daemon started before this field existed must not lock the operator out
    # of their own board.
    monkeypatch.setattr(daemon.config, "home_id", lambda: "abc123")
    assert daemon.same_home({"ok": True, "version": "0.4.0"}) is True


def test_status_flags_a_foreign_daemon(monkeypatch):
    monkeypatch.setattr(daemon, "read_state", lambda: {"pid": 1, "port": 4199})
    monkeypatch.setattr(daemon, "health", lambda port, timeout=1.0: True)
    monkeypatch.setattr(daemon, "health_info", lambda port, timeout=1.0: {"home": "other"})
    monkeypatch.setattr(daemon.config, "home_id", lambda: "mine")
    st = daemon.status()
    assert st["up"] is True and st["home_mismatch"] is True
    assert st["remote_home"] == "other"


def test_up_refuses_a_foreign_daemon(monkeypatch):
    monkeypatch.setattr(daemon, "status", lambda port=4199: {
        "up": True, "home_mismatch": True, "remote_home": "other", "port": port,
    })
    result = daemon.start()
    assert result["ok"] is False
    assert "different state directory" in result["error"]


def test_windows_pid_comparison_survives_localized_output(monkeypatch):
    import os
    import subprocess
    import pytest

    if os.name != "nt":
        pytest.skip("Windows tasklist")
    proc = subprocess.CompletedProcess([], 0, stdout="信息: 没有运行的任务".encode("gbk"))
    monkeypatch.setattr(daemon.subprocess, "run", lambda *a, **k: proc)
    assert not daemon.alive(122)
    proc.stdout = b'"name122","123","Console","1","122 K"'
    assert not daemon.alive(122)
    assert daemon.alive(123)
    proc.returncode = 1
    assert daemon.alive(122)


def test_stop_never_signals_a_reused_pid_or_foreign_daemon(monkeypatch):
    import pytest
    monkeypatch.setattr(daemon,"read_state",lambda:dict(pid=7777,port=9999))
    monkeypatch.setattr(daemon,"alive",lambda pid:True)
    monkeypatch.setattr(daemon,"health",lambda port:False)
    monkeypatch.setattr(daemon,"clear_state",lambda:pytest.fail("lost unresolved state"))
    monkeypatch.setattr(daemon.subprocess,"run",lambda *a,**kw:pytest.fail("unverified signal"))
    monkeypatch.setattr(daemon.os,"kill",lambda *a,**kw:pytest.fail("unverified signal"))
    for info in ({},{"pid":7778,"home":daemon.config.home_id()},{"pid":7777,"home":"elsewhere"}):
        monkeypatch.setattr(daemon,"health_info",lambda port:info)
        result=daemon.stop(port=9999)
        assert not result["ok"] and not result["stopped"]

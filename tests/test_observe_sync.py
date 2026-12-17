"""The daemon's observation sweep: cheap, quiet, and never fatal."""

from __future__ import annotations

from sodus import observe, observe_sync


def test_sync_once_uses_the_import_path(monkeypatch):
    calls = []
    monkeypatch.setattr(
        observe, "scan", lambda dry_run=True: calls.append(dry_run) or {"inserted": 7}
    )
    assert observe_sync.sync_once()["inserted"] == 7
    assert calls == [False]


def test_disabled_means_no_thread(monkeypatch):
    monkeypatch.setenv("SODUS_OBSERVE_SYNC", "0")
    assert observe_sync.enabled() is False
    assert observe_sync.start() is None


def test_interval_reads_the_environment(monkeypatch):
    monkeypatch.delenv("SODUS_OBSERVE_SYNC_SECONDS", raising=False)
    assert observe_sync.interval() == 300.0
    monkeypatch.setenv("SODUS_OBSERVE_SYNC_SECONDS", "45")
    assert observe_sync.interval() == 45.0
    monkeypatch.setenv("SODUS_OBSERVE_SYNC_SECONDS", "later")
    assert observe_sync.interval() == 300.0
    monkeypatch.setenv("SODUS_OBSERVE_SYNC_SECONDS", "0")
    assert observe_sync.interval() == 300.0


def test_a_failed_sweep_is_logged_and_survived(monkeypatch):
    def boom(dry_run=True):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(observe, "scan", boom)
    logged = []
    seen = {"sleeps": 0}

    def stop_after_one_sleep(_seconds):
        seen["sleeps"] += 1
        raise StopIteration

    monkeypatch.setattr(observe_sync.time, "sleep", stop_after_one_sleep)
    try:
        observe_sync._loop(logged.append)
    except StopIteration:
        pass
    assert seen["sleeps"] == 1
    assert any("database is locked" in line for line in logged)


def test_no_discovery_or_new_connection_imports_external_history(tmp_path,monkeypatch):
    import json
    from sodus import config
    monkeypatch.delenv("SODUS_OBSERVE_SYNC",raising=False)
    monkeypatch.setattr(config,"HOME",tmp_path/"new")
    assert not observe_sync.enabled()
    assert not config.HOME.exists()
    config.ensure_dirs()
    config.config_path().write_text(json.dumps({"automation":{"level":1}}))
    assert not observe_sync.enabled()
    config.config_path().write_text(json.dumps({"daemon":{"observe_dsh":True}}))
    assert observe_sync.enabled()
    monkeypatch.setenv("SODUS_OBSERVE_SYNC","0")
    assert not observe_sync.enabled()


def test_legacy_import_requires_existing_workspace_history(tmp_path,monkeypatch):
    from sodus import config,db
    monkeypatch.setattr(config,"HOME",tmp_path/"state")
    monkeypatch.setenv("SODUS_WORKSPACE","original")
    monkeypatch.delenv("SODUS_OBSERVE_SYNC",raising=False)
    config.ensure_dirs()
    config.config_path().write_text('{"routing":{"default":"native-codex"}}')
    assert not observe_sync.enabled()
    with db.connect() as c:
        c.execute("INSERT INTO observation(id,workspace_id,harness,project,session_id,seq,at,tokens_json)"
                  " VALUES('sample','original',?,'project','s',1,1,'{}')",(observe.HARNESS,))
    assert observe_sync.enabled()
    monkeypatch.setenv("SODUS_WORKSPACE","fresh")
    assert not observe_sync.enabled()

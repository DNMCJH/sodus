"""Repeated idle work must not depend on cyclic garbage collection to release SQLite."""
import sqlite3

import pytest
from sodus import config, db, watchdog, recover, state, dream, observe_sync


@pytest.fixture
def opened(tmp_path,monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setenv("SODUS_WORKSPACE", "resource-test")
    monkeypatch.setenv("DSH_HOME", str(tmp_path/"empty"))
    monkeypatch.setenv("DSH_SESSIONS", str(tmp_path/"empty"))
    monkeypatch.setattr(config,"load_secrets",lambda *a:{})
    db.connect().close()
    opened=[]
    original=db._connect
    def traced():
        connection=original()
        opened.append(connection)
        return connection
    monkeypatch.setattr(db,"_connect",traced)
    yield opened
    for c in opened:
        c.close()


@pytest.mark.parametrize("action",[watchdog.sweep,lambda:recover.auto_retry(dry_run=True),
                                    state.snapshot,observe_sync.sync_once,dream.daily_once])
def test_periodic_operations_close_new_connections(opened,action):
    action()
    for c in opened:
        with pytest.raises(sqlite3.ProgrammingError,match="closed"):
            c.execute("SELECT 1")


def test_status_and_watchdog_do_not_close_the_callers_handle(opened):
    with db.connection_scope():
        first=db.connect()
        state.snapshot()
        watchdog.sweep()
        assert first.execute("SELECT 1").fetchone()[0]==1
        assert db.connect() is first
    with pytest.raises(sqlite3.ProgrammingError):
        first.execute("SELECT 1")

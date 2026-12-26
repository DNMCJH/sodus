"""SQLite state. Every connection is short-lived; WAL keeps readers unblocked."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import sqlite3
import time
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import config

MEMORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_episode (
  id TEXT PRIMARY KEY, task_id TEXT, run_id TEXT, workspace TEXT, route TEXT,
  verdict TEXT, cause TEXT, cost REAL, tokens INTEGER, started_at REAL,
  ended_at REAL, summary TEXT, lessons_json TEXT, evidence_json TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS memory_candidate (
  id TEXT PRIMARY KEY, workspace TEXT, kind TEXT, key TEXT, text TEXT,
  sources_json TEXT, hash TEXT, status TEXT, version INTEGER, supersedes TEXT,
  expires_at REAL, hits INTEGER, last_seen REAL, created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS memory_exposure (
  id TEXT PRIMARY KEY, candidate_id TEXT, task_id TEXT, run_id TEXT, channel TEXT, at REAL
);
CREATE TABLE IF NOT EXISTS dream_batch (
  id TEXT PRIMARY KEY, status TEXT, cursor TEXT, started_at REAL,
  finished_at REAL, stats_json TEXT
);
CREATE TABLE IF NOT EXISTS memory_fts_map (
  candidate_id TEXT PRIMARY KEY, rowid INTEGER NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_memory_episode_run ON memory_episode(run_id);
CREATE INDEX IF NOT EXISTS idx_memory_candidate_scope ON memory_candidate(workspace, status);
CREATE INDEX IF NOT EXISTS idx_memory_candidate_hash ON memory_candidate(hash);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_candidate_dedupe ON memory_candidate(workspace, hash);
CREATE INDEX IF NOT EXISTS idx_memory_exposure_candidate ON memory_exposure(candidate_id);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS session (
  id TEXT PRIMARY KEY,
  workspace_id TEXT,
  workspace TEXT,
  title TEXT,
  status TEXT DEFAULT 'open',
  parent_session_id TEXT,
  origin_run_id TEXT,
  relation TEXT DEFAULT 'fresh',
  created_at REAL
);
CREATE TABLE IF NOT EXISTS task (
  id TEXT PRIMARY KEY,
  workspace_id TEXT,
  session_id TEXT,
  title TEXT,
  goal TEXT,
  acceptance TEXT,
  status TEXT DEFAULT 'open',
  budget_json TEXT,
  created_at REAL
);
CREATE TABLE IF NOT EXISTS run (
  id TEXT PRIMARY KEY,
  workspace_id TEXT,
  task_id TEXT,
  agent TEXT,
  status TEXT DEFAULT 'queued',
  parent_run_id TEXT,
  cwd TEXT,
  note TEXT,
  kind TEXT DEFAULT 'work',
  effort TEXT,
  session_ref_json TEXT,
  usage_json TEXT,
  started_at REAL,
  ended_at REAL,
  error TEXT
);
CREATE TABLE IF NOT EXISTS event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  version INTEGER DEFAULT 1,
  run_id TEXT,
  seq INTEGER,
  type TEXT,
  payload_json TEXT,
  ts REAL
);
CREATE INDEX IF NOT EXISTS idx_event_run ON event(run_id, seq);
-- A harness's own session log, read as a tributary. Nothing here was dispatched
-- by Sodus: no retry, no verification, no write lock. It is a billing fact, not
-- a run, so it lives in its own table and never pollutes run history.
CREATE TABLE IF NOT EXISTS observation (
  id TEXT PRIMARY KEY,
  workspace_id TEXT,
  harness TEXT,
  project TEXT,
  session_id TEXT,
  seq INTEGER,
  at REAL,
  model TEXT,
  provider TEXT,
  tokens_json TEXT,
  cost REAL,
  currency TEXT,
  cost_basis TEXT,
  imported_at REAL,
  UNIQUE(harness, session_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_observation_at ON observation(workspace_id, at);
CREATE TABLE IF NOT EXISTS artifact (
  id TEXT PRIMARY KEY,
  workspace_id TEXT,
  run_id TEXT,
  task_id TEXT,
  kind TEXT,
  path TEXT,
  rel_path TEXT,
  hash TEXT,
  summary TEXT,
  created_at REAL
);
CREATE TABLE IF NOT EXISTS handoff (
  id TEXT PRIMARY KEY,
  workspace_id TEXT,
  task_id TEXT,
  from_run_id TEXT,
  path TEXT,
  hash TEXT,
  created_at REAL
);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);
-- One row per run that owns a working directory. A partial unique index makes
-- "two runs writing the same tree" impossible rather than unlikely: the second
-- INSERT fails instead of the two workers silently overwriting each other.
CREATE TABLE IF NOT EXISTS write_lock (
  id TEXT PRIMARY KEY,
  workspace_id TEXT,
  cwd TEXT NOT NULL,
  run_id TEXT,
  acquired_at REAL,
  released_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_write_lock_active
  ON write_lock(cwd) WHERE released_at IS NULL;
-- A proposal is work that exists on a branch, not in the main tree. The row
-- is what `sodus proposals` lists and what `sodus merge` consumes.
CREATE TABLE IF NOT EXISTS proposal (
  id TEXT PRIMARY KEY,
  workspace_id TEXT,
  run_id TEXT,
  task_id TEXT,
  repo TEXT,
  branch TEXT,
  worktree TEXT,
  base TEXT,
  patch_path TEXT,
  files_json TEXT,
  stat TEXT,
  status TEXT DEFAULT 'open',
  created_at REAL,
  closed_at REAL
);
-- A pipeline is a sequence of runs plus verification, owned by the daemon
-- rather than by whichever terminal happened to start it.
CREATE TABLE IF NOT EXISTS pipeline (
  id TEXT PRIMARY KEY,
  workspace_id TEXT,
  kind TEXT,
  label TEXT,
  status TEXT DEFAULT 'queued',
  params_json TEXT,
  result_json TEXT,
  error TEXT,
  created_at REAL,
  started_at REAL,
  ended_at REAL
);
-- Confirmed facts are appended to the project's
-- AGENTS.md, where a human can read them, diff them and revert them
-- (`memory.py`); `connect()` drops the old rows this table used to hold.
""" + MEMORY_SCHEMA


def _migrate_v2(conn: sqlite3.Connection) -> None:
    # execute(), unlike executescript(), preserves the migration transaction.
    for statement in MEMORY_SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    for tokenizer in ("trigram", "unicode61"):
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5("
                f"text, key, kind, workspace, tokenize='{tokenizer}')"
            )
            break
        except sqlite3.OperationalError as exc:
            logging.getLogger(__name__).warning("Memory FTS %s unavailable: %s", tokenizer, exc)


def _migrate_v3(conn: sqlite3.Connection) -> None:
    if "accepted_by" not in {row[1] for row in conn.execute("PRAGMA table_info(task)")}:
        conn.execute("ALTER TABLE task ADD COLUMN accepted_by TEXT CHECK (accepted_by IS NULL OR accepted_by='human')")


def _migrate_v4(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS ask (
      id TEXT PRIMARY KEY, request_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
      payload_hash TEXT NOT NULL, text TEXT NOT NULL, cwd TEXT, route TEXT,
      origin TEXT, client TEXT, session_ref TEXT, follow_up_of TEXT, depth INTEGER DEFAULT 0,
      status TEXT DEFAULT 'queued', answer TEXT, run_id TEXT, promoted_task_id TEXT,
      wrote_files INTEGER DEFAULT 0, cost REAL, error TEXT, created_at REAL NOT NULL,
      expires_at REAL NOT NULL, updated_at REAL NOT NULL)""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_ask_request ON ask(workspace_id, request_id)")
    conn.execute("CREATE TABLE IF NOT EXISTS ask_expired (id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL)")


def _migrate_v5(conn: sqlite3.Connection) -> None:
    columns = {r[1] for r in conn.execute("PRAGMA table_info(dream_batch)")}
    additions = {"workspace_id": "TEXT", "cursor_from": "INTEGER", "cursor_to": "INTEGER",
                 "output_json": "TEXT", "ops_json": "TEXT", "memory_version": "INTEGER",
                 "run_id": "TEXT", "target_path": "TEXT", "hash_before": "TEXT",
                 "hash_after": "TEXT", "error": "TEXT", "started_at": "REAL", "ended_at": "REAL"}
    for name, kind in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE dream_batch ADD COLUMN {name} {kind}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_dream_range ON dream_batch(workspace_id,cursor_from,cursor_to)")
    conn.execute("""CREATE TABLE IF NOT EXISTS candidate_evidence (
      candidate_id TEXT NOT NULL REFERENCES memory_candidate(id),
      episode_id TEXT NOT NULL REFERENCES memory_episode(id), lineage_root TEXT NOT NULL,
      exposed INTEGER DEFAULT 0, created_at REAL, PRIMARY KEY(candidate_id,episode_id))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_candidate_evidence_candidate ON candidate_evidence(candidate_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_candidate_evidence_episode ON candidate_evidence(episode_id)")
    conn.execute("INSERT OR IGNORE INTO meta VALUES('memory_version','0')")
    conn.execute("INSERT OR IGNORE INTO meta VALUES(?, '0')", ('dream_cursor:' + config.workspace_id(),))

def _migrate_v6(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS plan (
      id TEXT PRIMARY KEY, workspace_id TEXT, task_id TEXT, version INTEGER,
      parent_id TEXT, status TEXT, base_sha TEXT, plan_json TEXT, hash TEXT,
      errors_json TEXT, created_at REAL, validated_at REAL, approved_by TEXT,
      approved_at REAL, warnings_json TEXT NOT NULL DEFAULT '[]')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS plan_node (
      plan_id TEXT NOT NULL REFERENCES plan(id), node_id TEXT NOT NULL,
      title TEXT, status TEXT, task_id TEXT,
      PRIMARY KEY(plan_id, node_id))""")


def _migrate_v7(conn: sqlite3.Connection) -> None:
    if 'warnings_json' not in {r[1] for r in conn.execute('PRAGMA table_info(plan)')}:
        conn.execute("ALTER TABLE plan ADD COLUMN warnings_json TEXT NOT NULL DEFAULT '[]'")
    conn.execute("""CREATE TABLE IF NOT EXISTS plan_execution (plan_id TEXT PRIMARY KEY REFERENCES plan(id), cwd TEXT NOT NULL, run_id TEXT, review_run_id TEXT, review_json TEXT)""")


def _migrate_v8(conn: sqlite3.Connection) -> None:
    if 'run_id' not in {r[1] for r in conn.execute('PRAGMA table_info(plan_node)')}:
        conn.execute("ALTER TABLE plan_node ADD COLUMN run_id TEXT")

    if "feedback" not in {r[1] for r in conn.execute("PRAGMA table_info(plan_execution)")}:
        conn.execute("ALTER TABLE plan_execution ADD COLUMN feedback TEXT")


def _migrate_v9(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS operation_request (
        workspace_id TEXT NOT NULL, action TEXT NOT NULL, request_id TEXT NOT NULL,
        digest TEXT NOT NULL, target_id TEXT NOT NULL, created_at REAL NOT NULL, failed INTEGER DEFAULT 0,
        PRIMARY KEY(workspace_id,action,request_id))""")


def _migrate_v10(conn: sqlite3.Connection) -> None:
    for table, column in (("task", "revision"), ("run", "task_revision")):
        if column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
    conn.execute("""CREATE TABLE IF NOT EXISTS task_revision (
        id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, task_id TEXT NOT NULL REFERENCES task(id),
        revision INTEGER NOT NULL, correction TEXT NOT NULL, previous_acceptance TEXT,
        acceptance TEXT, created_at REAL NOT NULL, UNIQUE(workspace_id,task_id,revision))""")


def _migrate_v11(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS run_schedule (
        run_id TEXT PRIMARY KEY REFERENCES run(id), workspace_id TEXT NOT NULL,
        harness TEXT NOT NULL, provider TEXT NOT NULL, phase TEXT NOT NULL,
        queued_at REAL NOT NULL, admitted_at REAL, released_at REAL,
        reason TEXT NOT NULL DEFAULT '', worker_pid INTEGER, ticket_json TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_run_schedule_state ON run_schedule(phase,workspace_id,queued_at)")


def _migrate_v12(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS project_link (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL,
        subject TEXT NOT NULL, target TEXT NOT NULL, created_at REAL NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_project_link ON project_link(workspace_id,subject,seq)")


def _migrate_v13(conn: sqlite3.Connection) -> None:
    # Filing is an append-only visibility choice, independent of acceptance.
    conn.execute("""CREATE TABLE IF NOT EXISTS task_filing (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT NOT NULL,
        task_id TEXT NOT NULL, run_id TEXT, revision INTEGER NOT NULL,
        subject TEXT NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL,
        next_step TEXT NOT NULL, due_at REAL, created_at REAL NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_task_filing ON task_filing(workspace_id,task_id,seq)")


_MIGRATIONS = ((2, _migrate_v2), (3, _migrate_v3), (4, _migrate_v4), (5, _migrate_v5), (6, _migrate_v6), (7, _migrate_v7), (8, _migrate_v8), (9, _migrate_v9), (10, _migrate_v10), (11, _migrate_v11), (12, _migrate_v12), (13, _migrate_v13))


SCHEMA_VERSION = max(version for version, _ in _MIGRATIONS)


class Busy(RuntimeError):
    """A working directory already has a writer."""

    def __init__(self, cwd: str, holder: dict) -> None:
        self.cwd = cwd
        self.holder = holder
        super().__init__(describe_busy(cwd, holder))


def describe_busy(cwd: str, holder: dict) -> str:
    if not holder:
        return f"{cwd} is already being written by another run"
    age = time.time() - float(holder.get("acquired_at") or 0)
    who = holder.get("run_id") or "?"
    return (
        f"{cwd} is already being written by {who}"
        f" (agent={holder.get('agent') or '?'}, {int(age)}s);"
        " wait for it, or use a different --cwd"
    )


#: Databases this process has already opened and migrated. Schema repair is
#: idempotent but expensive (executescript + a PRAGMA table_info per table);
#: a board render opens dozens of connections, so paying it each time was the
#: single biggest cost of the page (board ~10s -> measured 2026-10-25). One
#: entry per database path keeps tests that build a fresh database safe.
_SCHEMA_READY: set[str] = set()


_CONNECT_LOCK = threading.RLock()


_LOCAL = threading.local()


@contextmanager
def connection_scope():
    """Reuse one idle handle per request or worker, without sharing a transaction."""
    if hasattr(_LOCAL, "handle"):
        yield
        return
    _LOCAL.handle = None
    try:
        yield
    finally:
        handle = _LOCAL.handle
        del _LOCAL.handle
        if handle:
            handle[1].close()


def connect() -> sqlite3.Connection:
    cached = getattr(_LOCAL, "handle", None)
    if cached and cached[0] == config.HOME and not cached[1].in_transaction:
        return cached[1]
    # Never let an inner 'with connect()' commit a caller's active transaction.
    with _CONNECT_LOCK:
        conn = _connect()
    if cached is None and hasattr(_LOCAL, "handle"):
        _LOCAL.handle = (config.HOME, conn)
    return conn


def _connect() -> sqlite3.Connection:
    path = config.HOME / "sodus.sqlite3"
    key = str(path)
    ready = key in _SCHEMA_READY
    if not ready:
        config.ensure_dirs()
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    if ready:
        return conn
    conn.executescript(SCHEMA)
    for table in ("session", "task", "run", "artifact", "handoff"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "workspace_id" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN workspace_id TEXT")
    cols = {row[1] for row in conn.execute("PRAGMA table_info(event)")}
    if "version" not in cols:
        conn.execute("ALTER TABLE event ADD COLUMN version INTEGER DEFAULT 1")
    cols = {row[1] for row in conn.execute("PRAGMA table_info(run)")}
    if "note" not in cols:
        conn.execute("ALTER TABLE run ADD COLUMN note TEXT")
    if "effort" not in cols:
        conn.execute("ALTER TABLE run ADD COLUMN effort TEXT")
    if "model" not in cols:
        conn.execute("ALTER TABLE run ADD COLUMN model TEXT")
    for column in ("route", "provider", "profile"):
        if column not in cols:
            conn.execute(f"ALTER TABLE run ADD COLUMN {column} TEXT")
    # Who started this run. A daemon that starts later must not adopt (or kill)
    # a run a live MCP process owns — that is the whole point of recording it.
    if "owner_pid" not in cols:
        conn.execute("ALTER TABLE run ADD COLUMN owner_pid INTEGER")
    if "owner_host" not in cols:
        conn.execute("ALTER TABLE run ADD COLUMN owner_host TEXT")
    # A pet utterance is a token bill, not work. "kind" separates the two so the
    # board and the route history stop reading chat as attempts. Old rows carry
    # the note llm._record writes ("桌宠...") or the ledger source it stamps
    # ("llm/chat"); those are the only signals that already exist.
    if "kind" not in cols:
        conn.execute("ALTER TABLE run ADD COLUMN kind TEXT DEFAULT 'work'")
        # Two signals, both already in the old rows: the note the pet writes
        # ("桌宠" with or without a route name after it) and the ledger source
        # llm._record stamps on every call it makes ("source": "llm/chat").
        # Matching the note from its first character is deliberate: the pet's
        # rows in the live database say exactly "桌宠" (no route suffix), so
        # the narrower "桌宠 %" would have migrated almost none of them.
        conn.execute(
            "UPDATE run SET kind='chat' WHERE (kind IS NULL OR kind='work')"
            " AND (note LIKE '桌宠%' OR usage_json LIKE '%llm/chat%')"
        )
    conn.execute("UPDATE run SET kind='work' WHERE kind IS NULL OR kind=''")
    # Lineage: where this session was continued or forked from, and which run
    # brought it into existence. Old rows have no parent by definition, and
    # 'fresh' is what "no parent" is called, so the backfill states the truth
    # rather than inventing a chain.
    cols = {row[1] for row in conn.execute("PRAGMA table_info(session)")}
    for column in ("parent_session_id", "origin_run_id"):
        if column not in cols:
            conn.execute(f"ALTER TABLE session ADD COLUMN {column} TEXT")
    if "relation" not in cols:
        conn.execute("ALTER TABLE session ADD COLUMN relation TEXT DEFAULT 'fresh'")
        conn.execute("UPDATE session SET relation='fresh' WHERE relation IS NULL OR relation=''")
    cols = {row[1] for row in conn.execute("PRAGMA table_info(artifact)")}
    if "rel_path" not in cols:
        conn.execute("ALTER TABLE artifact ADD COLUMN rel_path TEXT")
    # The SQLite memory store is gone: a fact belongs in AGENTS.md now, where
    # `memory.adopt` can date it and a human can revert it. Rows an older build
    # wrote are copied out before the table is dropped, so an upgrade never
    # silently deletes somebody's notes.
    legacy = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='memory'"
    ).fetchone()
    if legacy:
        rows = [dict(row) for row in conn.execute("SELECT * FROM memory").fetchall()]
        if rows:
            (config.HOME / "memory-legacy.json").write_text(
                json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        conn.execute("DROP TABLE memory")
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', '1')"
    )
    # Legacy rows predate workspace scoping; adopt them into the current one.
    for table in ("session", "task", "run", "artifact", "handoff"):
        conn.execute(
            f"UPDATE {table} SET workspace_id=? WHERE workspace_id IS NULL OR workspace_id=''",
            (config.workspace_id(),),
        )
    conn.commit()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            version = int(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
            for target, migrate in _MIGRATIONS:
                if version < target:
                    migrate(conn)
                    conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(target),))
                    version = target
    except Exception:
        conn.close()
        raise
    _SCHEMA_READY.add(key)
    return conn


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def now() -> float:
    return time.time()


# ---- observed usage (a harness's own log) ------------------------------
#
# observe.py reads DSH session files; these helpers are the only writer and
# reader. They are separate from run because the semantics differ: an
# observation is one assistant message, a run is an execution with an owner.


def insert_observations(rows: list[dict]) -> int:
    """Insert observed messages, ignoring ones already imported.

    Returns how many rows were new. The UNIQUE(harness, session_id, seq) key is
    what makes a re-import a no-op rather than a double bill.
    """
    if not rows:
        return 0
    inserted = 0
    with connect() as c:
        for row in rows:
            cur = c.execute(
                "INSERT OR IGNORE INTO observation(id, workspace_id, harness, project,"
                " session_id, seq, at, model, provider, tokens_json, cost, currency,"
                " cost_basis, imported_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    row["id"],
                    config.workspace_id(),
                    row["harness"],
                    row["project"],
                    row["session_id"],
                    row["seq"],
                    row["at"],
                    row["model"],
                    row["provider"],
                    row["tokens_json"],
                    row.get("cost"),
                    row.get("currency"),
                    row.get("cost_basis"),
                    now(),
                ),
            )
            inserted += cur.rowcount
    return inserted


def observations(start: float | None = None, end: float | None = None) -> list[dict]:
    """Observed messages in a [start, end) window, oldest first."""
    sql = "SELECT * FROM observation WHERE workspace_id=?"
    args: list[Any] = [config.workspace_id()]
    if start is not None:
        sql += " AND at>=?"
        args.append(start)
    if end is not None:
        sql += " AND at<?"
        args.append(end)
    sql += " ORDER BY at"
    with connect() as c:
        return [dict(row) for row in c.execute(sql, args)]


def dsh_windows(start: float, end: float) -> dict[str, list[tuple[float, float]]]:
    """Bound overlap to this workspace's recorded, metered turns, not entire sessions."""
    with connect() as c:
        runs = c.execute(
            "SELECT started_at,ended_at,session_ref_json,usage_json FROM run WHERE workspace_id=?"
            " AND agent IN ('dsh','native-dsh') AND started_at<=? AND ended_at>=?"
            " AND session_ref_json IS NOT NULL AND usage_json IS NOT NULL",
            (config.workspace_id(), end + 0.001, start),
        ).fetchall()
    result = {}
    for row in runs:
        try:
            ref = json.loads(row["session_ref_json"])
            usage = json.loads(row["usage_json"])
            sid = ref["session_id"].removeprefix("session-")
            if not sid or not any(usage.get(k) for k in ("input_tokens","output_tokens","cache_read","cache_write")):
                continue
            attempt = (usage.get("attempts") or [{}])[-1]
            left, right = (attempt.get(k) or row[k] for k in ("started_at", "ended_at"))
            result.setdefault(sid, []).append((int(left * 1000) / 1000, float(right)))
        except (KeyError, ValueError, TypeError, AttributeError, IndexError):
            continue
    return result


def observation_cursor(key: str) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    try:
        return json.loads(row[0]) if row else None
    except (TypeError, ValueError):
        return None


def set_observation_cursor(key: str, value: dict) -> None:
    with connect() as c:
        c.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, ensure_ascii=False, sort_keys=True)),
        )


def create_session(
    workspace: str,
    title: str = "",
    parent_session_id: str = "",
    origin_run_id: str = "",
    relation: str = "fresh",
) -> dict:
    sid = new_id("ses")
    with connect() as c:
        c.execute(
            "INSERT INTO session(id, workspace_id, workspace, title, parent_session_id,"
            " origin_run_id, relation, created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                sid,
                config.workspace_id(),
                workspace,
                title,
                parent_session_id or None,
                origin_run_id or None,
                relation or "fresh",
                now(),
            ),
        )
    return get_session(sid)


def get_session(sid: str) -> dict:
    with connect() as c:
        row = c.execute("SELECT * FROM session WHERE id=?", (sid,)).fetchone()
    return dict(row) if row else {}


def set_session_lineage(sid: str, **fields: Any) -> None:
    """Write only the lineage fields, and only the ones the caller decided on.

    Kept narrow on purpose: the rest of the session row belongs to whoever
    created it, and a run finishing must never rewrite a title or a status.
    """
    allowed = {"parent_session_id", "origin_run_id", "relation"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE session SET {cols} WHERE id=?", (*fields.values(), sid))


def child_sessions(sid: str) -> list[dict]:
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM session WHERE parent_session_id=? AND workspace_id=?"
            " ORDER BY created_at",
            (sid, config.workspace_id()),
        ).fetchall()
    return [dict(r) for r in rows]


def runs_for_session(sid: str) -> list[dict]:
    """Runs that executed inside one session row (newest first)."""
    if not sid:
        return []
    with connect() as c:
        rows = c.execute(
            "SELECT r.* FROM run r JOIN task t ON t.id = r.task_id"
            " WHERE t.session_id=? AND r.workspace_id=? ORDER BY r.started_at DESC",
            (sid, config.workspace_id()),
        ).fetchall()
    return [dict(r) for r in rows]


class RequestConflict(ValueError):
    pass


def claim_request(conn, action: str, body: dict) -> tuple[str, bool]:
    """Reserve a resource ID before dispatch. Unresolved claims must never be replayed."""
    key = body.get("request_id")
    if not isinstance(key, str) or not key.strip() or len(key) > 160:
        raise ValueError("request_id must be a non-empty string up to 160 characters")
    args = {k: v for k, v in body.items() if k != "request_id"}
    digest = hashlib.sha256(json.dumps(args, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    ident = new_id(action)
    ws = config.workspace_id()
    inserted = conn.execute(
        "INSERT INTO operation_request(workspace_id,action,request_id,digest,target_id,created_at)"
        " VALUES (?,?,?,?,?,?) ON CONFLICT(workspace_id,action,request_id) DO NOTHING",
        (ws, action, key, digest, ident, now()),
    ).rowcount
    if inserted:
        return ident, True
    row = conn.execute(
        "SELECT digest,target_id,failed FROM operation_request WHERE workspace_id=? AND action=? AND request_id=?",
        (ws, action, key),
    ).fetchone()
    if row["digest"] != digest:
        raise RequestConflict("request_id_conflict")
    if row["failed"]:
        raise RequestConflict(f"request_failed: {row['target_id']}")
    return row["target_id"], False


def create_task_once(body: dict) -> tuple[dict, bool]:
    """Insert the task, its session and the replay mapping in one transaction."""
    with connect() as conn:
        tid, first = (claim_request(conn, "task", body)
                      if "request_id" in body else (new_id("task"), True))
        if first:
            project=None
            if "project" in body:
                from . import project_context
                project=project_context.resolve(body["project"])
            goal = body.get("goal", "")
            session = body.get("session_id")
            cwd, root = body.get("cwd"), body.get("directory_root")
            if "cwd" in body and (not isinstance(cwd, str) or not os.path.isabs(cwd) or session or project):
                raise ValueError("cwd must be absolute and cannot override a session or project")
            if "directory_root" in body and (not cwd or not isinstance(root,str) or not os.path.isabs(root)
                    or not Path(os.path.normpath(cwd)).is_relative_to(Path(os.path.normpath(root)))):
                raise ValueError("directory_root must contain the task directory")
            if not session:
                session = new_id("ses")
                conn.execute(
                    "INSERT INTO session(id, workspace_id, workspace, title, created_at)"
                    " VALUES(?,?,?,?,?)",
                    (session, config.workspace_id(), cwd or str(Path.cwd()), "", now()),
                )
            conn.execute(
                "INSERT INTO task(id, workspace_id, session_id, title, goal, acceptance, created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (tid, config.workspace_id(), session, body.get("title") or goal[:60],
                 goal, body.get("acceptance", ""), now()),
            )
            if cwd:
                # Keep caller-provided origins separate from historical daemon working directories.
                conn.execute("INSERT INTO event(run_id,seq,type,payload_json,ts) VALUES (?,1,'task.origin',?,?)",
                             (tid, json.dumps(dict(root=root or cwd)), now()))
            if project:
                conn.execute("INSERT INTO project_link(workspace_id,subject,target,created_at) VALUES(?,?,?,?)",
                             (config.workspace_id(),tid,project,now()))
    result = get_task(tid)
    if not result:
        raise RequestConflict("request_target_missing")
    return result, first


def reserve_run(body: dict) -> tuple[str, dict | None]:
    with connect() as conn:
        rid, first = claim_request(conn, "run", body)
        if first:
            from . import project_context
            project_context.guard_task_project(body.get("task_id"), body.get("cwd"), connection=conn)
    if first:
        return rid, None
    run = get_run(rid)
    if not run:
        raise RequestConflict(f"request_pending: {rid}; check previous attempt before resubmitting")
    return rid, run


def create_task(
    goal: str, acceptance: str = "", session_id: str | None = None, title: str = ""
) -> dict:
    return create_task_once(dict(goal=goal, acceptance=acceptance, session_id=session_id, title=title))[0]


def reject_request(rid: str) -> None:
    """A rejected claim without a run must not look like a live dispatch."""
    with connect() as c:
        c.execute("UPDATE operation_request SET failed=1 WHERE workspace_id=? AND action='run'"
                  " AND target_id=? AND NOT EXISTS (SELECT 1 FROM run WHERE id=?)",
                  (config.workspace_id(), rid, rid))


def get_task(tid: str) -> dict:
    with connect() as c:
        row = c.execute(
            "SELECT * FROM task WHERE id=? AND workspace_id=?",
            (tid, config.workspace_id()),
        ).fetchone()
    return dict(row) if row else {}


def task_revisions(task: dict) -> list[dict]:
    """Return the history as of the supplied snapshot, never a later correction."""
    if not task.get("revision"):
        return []
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM task_revision WHERE workspace_id=? AND task_id=? AND revision<=? ORDER BY revision",
            (config.workspace_id(), task["id"], task["revision"]),
        ).fetchall()
    if len(rows) != task["revision"]:
        raise RequestConflict("incomplete task revision history")
    return [dict(row) for row in rows]


def task_busy(c, tid: str, ws: str) -> bool:
    busy = c.execute(
        "SELECT 1 FROM run r LEFT JOIN write_lock w ON w.run_id=r.id AND w.released_at IS NULL"
        " WHERE r.task_id=? AND r.workspace_id=? AND"
        " (r.status IN ('queued','running','stalled') OR w.run_id IS NOT NULL) LIMIT 1",
        (tid, ws),
    ).fetchone()
    pipeline = c.execute(
        "SELECT 1 FROM pipeline WHERE workspace_id=? AND status IN ('queued','running')"
        " AND instr(params_json,?)>0 LIMIT 1", (ws, tid),
    ).fetchone()
    executing = c.execute(
        "SELECT 1 FROM plan_node n JOIN plan p ON n.plan_id=p.id WHERE n.task_id=?"
        " AND p.workspace_id=? AND p.status IN ('executing','materializing','cancelling') LIMIT 1", (tid, ws),
    ).fetchone()
    return bool(busy or pipeline or executing)


def revise_task(tid: str, body: dict) -> tuple[dict, bool]:
    if not isinstance(body, dict) or body.keys() - {"correction", "expected_revision", "request_id", "acceptance"}:
        raise ValueError("invalid revision fields")
    expected = body.get("expected_revision")
    if type(expected) is not int or expected < 0:
        raise ValueError("expected_revision must be a non-negative integer")
    for key in ("correction", "acceptance"):
        if key == "acceptance" and key not in body:
            continue
        if not isinstance(body.get(key), str) or not body[key].strip():
            raise ValueError(f"{key} must be non-empty")
    ws = config.workspace_id()
    with connect() as c:
        # This first write serializes competing corrections and run reservations.
        ident, first = claim_request(c, "revision", {**body, "task_id": tid})
        if first:
            task = c.execute("SELECT * FROM task WHERE id=? AND workspace_id=?", (tid, ws)).fetchone()
            if not task:
                raise KeyError(tid)
            if task["revision"] != expected:
                raise RequestConflict("task_revision_changed")
            if task_busy(c, tid, ws):
                raise RequestConflict("task_busy")
            acceptance = body.get("acceptance", task["acceptance"])
            c.execute("INSERT INTO task_revision(id,workspace_id,task_id,revision,correction,"
                      "previous_acceptance,acceptance,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (ident, ws, tid, expected + 1, body["correction"], task["acceptance"], acceptance, now()))
            c.execute("UPDATE task SET revision=?, acceptance=?, status='open' WHERE id=? AND workspace_id=?",
                      (expected + 1, acceptance, tid, ws))
        row = c.execute("SELECT * FROM task_revision WHERE id=? AND workspace_id=?", (ident, ws)).fetchone()
        if not row:
            raise RequestConflict("request_target_missing")
        return dict(row), first


def set_run_session_ref(run_id: str, session_ref: dict) -> bool:
    """Persist the vendor session id while the run is still in flight.

    A run that is killed or orphaned never reaches finalisation, and the row
    it would have written is the only thing a retry needs to continue the
    conversation instead of redoing it (the 2026-10-25 3.5h opus run lost
    exactly that). Only fills an empty slot; finalisation keeps the last word.
    """
    if not run_id or not session_ref.get("session_id"):
        return False
    payload = json.dumps(session_ref, ensure_ascii=False)
    with connect() as c:
        cur = c.execute(
            "UPDATE run SET session_ref_json=?"
            " WHERE id=? AND (session_ref_json IS NULL OR session_ref_json IN ('', '{}'))",
            (payload, run_id),
        )
        return cur.rowcount > 0


def update_task(tid: str, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE task SET {cols} WHERE id=?", (*fields.values(), tid))


def list_tasks(limit: int = 50) -> list[dict]:
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM task WHERE workspace_id=? ORDER BY created_at DESC LIMIT ?",
            (config.workspace_id(), limit),
        ).fetchall()
    return [dict(r) for r in rows]


def create_run(
    task_id: str,
    agent: str,
    cwd: str,
    parent_run_id: str | None = None,
    note: str = "",
    effort: str = "",
    model: str = "",
    route: str = "",
    provider: str = "",
    profile: str = "",
    lock: bool = False,
    rid: str = "",
    owner_pid: int | None = None,
    owner_host: str = "",
    kind: str = "work",
    expected_revision: int | None = None,
    admission: dict | None = None,
) -> dict:
    """Create a run, optionally taking the write lock on its directory.

    The row and the lock are inserted in one transaction. Doing them
    separately leaves a window where a lock exists with no run behind it, and
    a second process would reasonably conclude the holder was dead.

    A lock whose run has already finished is debris, and this retries once
    after clearing it: the alternative is every caller implementing the same
    two lines and one of them forgetting.
    """
    key = str(Path(cwd).resolve())
    for attempt in (0, 1):
        rid = rid or new_id("run")
        try:
            _insert_run(rid, task_id, agent, cwd, parent_run_id, note, effort, model,
                        route, provider, profile, key if lock else "",
                        owner_pid=owner_pid, owner_host=owner_host, kind=kind,
                        expected_revision=expected_revision, admission=admission)
            return get_run(rid)
        except Busy as busy:
            if attempt == 0 and release_if_finished(busy.holder):
                continue
            raise
    raise Busy(key, {})  # pragma: no cover - the loop either returns or raises


def _insert_run(
    rid: str,
    task_id: str,
    agent: str,
    cwd: str,
    parent_run_id: str | None,
    note: str,
    effort: str,
    model: str,
    route: str,
    provider: str,
    profile: str,
    lock_key: str,
    owner_pid: int | None = None,
    owner_host: str = "",
    kind: str = "work",
    expected_revision: int | None = None,
    admission: dict | None = None,
) -> None:
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        snapshot = c.execute("SELECT revision FROM task WHERE id=? AND workspace_id=?",
                             (task_id, config.workspace_id())).fetchone()
        revision = snapshot["revision"] if snapshot else 0
        if expected_revision is not None and (not snapshot or revision != expected_revision):
            raise RequestConflict("task_revision_changed")
        if admission:
            from . import project_context
            project_context.guard_task_project(task_id, cwd, connection=c)
            first = admission.get("first_revision")
            if first is not None and (first != revision or c.execute(
                    "SELECT 1 FROM run WHERE task_id=? AND workspace_id=? LIMIT 1",
                    (task_id, config.workspace_id())).fetchone()):
                raise RequestConflict("first run already claimed or task changed")
        c.execute(
            "INSERT INTO run(id, workspace_id, task_id, agent, cwd, parent_run_id, note,"
            " kind, effort, model, route, provider, profile, owner_pid, owner_host, started_at, task_revision)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                config.workspace_id(),
                task_id,
                agent,
                cwd,
                parent_run_id,
                note,
                kind or "work",
                effort,
                model,
                route,
                provider,
                profile,
                os.getpid() if owner_pid is None else owner_pid,
                owner_host or socket.gethostname(),
                now(), revision,
            ),
        )
        if lock_key:
            conflict = overlapping_writer(c, lock_key)
            if conflict:
                raise Busy(lock_key, conflict)
        if admission:
            from . import scheduler
            scheduler.register(c,rid,admission)
        if not lock_key:
            return
        try:
            c.execute(
                "INSERT INTO write_lock(id, workspace_id, cwd, run_id, acquired_at)"
                " VALUES(?,?,?,?,?)",
                (new_id("lock"), config.workspace_id(), lock_key, rid, now()),
            )
        except sqlite3.IntegrityError:
            c.rollback()
            raise Busy(lock_key, holder_of(c, lock_key)) from None


def holder_of(conn: sqlite3.Connection, key: str) -> dict:
    row = conn.execute(
        "SELECT l.*, r.agent, r.route, r.status AS run_status"
        " FROM write_lock l LEFT JOIN run r ON r.id = l.run_id"
        " WHERE l.cwd = ? AND l.released_at IS NULL",
        (key,),
    ).fetchone()
    return dict(row) if row else {}


def overlapping_writer(conn, key: str) -> dict:
    target = Path(key)
    for row in conn.execute("SELECT l.*, r.agent, r.route, r.status AS run_status"
                            " FROM write_lock l LEFT JOIN run r ON r.id=l.run_id"
                            " WHERE l.released_at IS NULL ORDER BY l.acquired_at"):
        root = Path(row["cwd"])
        if target.is_relative_to(root) or root.is_relative_to(target):
            return dict(row)
    # Manual unlock cannot establish process exit. The slot remains authoritative
    # until the runner releases it. This check shares the admission transaction.
    for row in conn.execute(
        "SELECT r.id AS run_id,r.cwd,r.workspace_id,s.admitted_at AS acquired_at,"
        " r.agent,r.route,r.status AS run_status FROM run_schedule s JOIN run r ON r.id=s.run_id"
        " WHERE s.phase='active' AND r.status IN ('queued','running','stalled')"
    ):
        root = Path(row["cwd"])
        if target.is_relative_to(root) or root.is_relative_to(target):
            return dict(row)
    return {}


def write_holder(cwd: str) -> dict:
    with connect() as c:
        return overlapping_writer(c, str(Path(cwd).resolve()))


def release_write(run_id: str) -> None:
    if not run_id:
        return
    with connect() as c:
        c.execute(
            "UPDATE write_lock SET released_at=? WHERE run_id=? AND released_at IS NULL",
            (now(), run_id),
        )


def release_if_finished(holder: dict) -> bool:
    """Drop a lock whose run is over. Returns True when it was stale.

    A run that finished always released its own lock; this only catches the
    paths that skip it (an exception between the last event and the status
    write, or a hand edit).
    """
    run_id = holder.get("run_id") or ""
    if not run_id:
        return False
    with connect() as c:
        row = c.execute("SELECT status FROM run WHERE id=?", (run_id,)).fetchone()
    status = row["status"] if row else None
    # Merge locks are intentionally not backed by run rows.
    if status in ("completed", "failed"):
        release_write(run_id)
        return True
    return False


def active_locks() -> list[dict]:
    with connect() as c:
        rows = c.execute(
            "SELECT l.*, r.agent, r.route, r.status AS run_status FROM write_lock l"
            " LEFT JOIN run r ON r.id = l.run_id"
            " WHERE l.released_at IS NULL ORDER BY l.acquired_at"
        ).fetchall()
    return [dict(r) for r in rows]


def lock_path(path: str, owner: str) -> tuple[bool, dict]:
    """Take the write lock on a directory without creating a run.

    A merge is not a run: it happens in the main tree, it is short, and the only
    thing it needs from the run machinery is the same exclusion the runs have.
    """
    key = str(Path(path).resolve())
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        conflict = overlapping_writer(c,key)
        if conflict:
            return False, conflict
        try:
            c.execute(
                "INSERT INTO write_lock(id, workspace_id, cwd, run_id, acquired_at)"
                " VALUES(?,?,?,?,?)",
                (new_id("lock"), config.workspace_id(), key, owner, now()),
            )
        except sqlite3.IntegrityError:
            return False, holder_of(c, key)
    return True, {}


def release_lock_for_cwd(cwd: str) -> bool:
    """Force-release whatever holds this directory. For `sodus unlock`."""
    with connect() as c:
        holder = holder_of(c, str(Path(cwd).resolve()))
        if not holder:
            return False
        c.execute(
            "UPDATE write_lock SET released_at=? WHERE cwd=? AND released_at IS NULL",
            (now(), str(Path(cwd).resolve())),
        )
    return True


def get_run(rid: str) -> dict:
    with connect() as c:
        row = c.execute(
            "SELECT * FROM run WHERE id=? AND workspace_id=?",
            (rid, config.workspace_id()),
        ).fetchone()
    return dict(row) if row else {}


def list_runs(
    task_id: str | None = None, limit: int = 50, kind: str | None = None
) -> list[dict]:
    """Newest runs first, optionally of one kind.

    "kind" filters *before* the limit, which is the point: the pet's utterances
    are newer than every real run and must not push all the work out of a
    50-row window.
    Rows written before the column existed read as 'work' (see connect()).
    """
    where = ["workspace_id=?"]
    args: list[Any] = [config.workspace_id()]
    if task_id:
        where.append("task_id=?")
        args.append(task_id)
    if kind:
        where.append("COALESCE(NULLIF(kind, ''), 'work')=?")
        args.append(kind)
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM run WHERE " + " AND ".join(where) +
            " ORDER BY started_at DESC LIMIT ?",
            (*args, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def runs_in_window(
    start: float | None = None,
    end: float | None = None,
    *,
    live: bool = False,
    conn: sqlite3.Connection | None = None,
) -> list[dict]:
    """Run rows whose start falls inside a window, for every "today" panel.

    This is the only SQL that decides which rows "today" contains. Before it,
    the board's money, its usage snapshot, the CLI's stats and the daily budget
    gate each wrote their own WHERE clause: same word, four row sets, and the
    unnamed-currency row counted differently on two of them. Consumers keep
    their own reading on top (the ceiling treats an unnamed amount as CNY, the
    board does not), but they no longer disagree about which runs happened.

    `live=True` also returns queued/running rows started before the window: a
    run in flight is still something the page has to show. `conn` lets a
    caller pass its own connection so the board reads one transaction.

    Harness sessions a person drove are not run rows; callers that count them
    (see `observe.observed_runs`) add those themselves.
    """
    where = ["workspace_id=?"]
    args: list[Any] = [config.workspace_id()]
    if start is not None:
        if live:
            where.append("(started_at>=? OR status IN ('queued','running'))")
        else:
            where.append("started_at IS NOT NULL AND started_at>=?")
        args.append(start)
    if end is not None:
        where.append("started_at IS NOT NULL AND started_at<?")
        args.append(end)
    sql = "SELECT * FROM run WHERE " + " AND ".join(where)
    if conn is not None:
        return [dict(row) for row in conn.execute(sql, args).fetchall()]
    with connect() as c:
        return [dict(row) for row in c.execute(sql, args).fetchall()]


def verification_checks(run_ids: list[str]) -> dict[str, list[dict]]:
    """Latest attempt per command within each run, in start order."""
    if not run_ids:
        return {}
    marks = ",".join("?" * len(run_ids))
    with connect() as c:
        rows = c.execute(
            f"SELECT e.run_id,e.type,e.payload_json,e.seq FROM event e JOIN run r ON r.id=e.run_id"
            f" WHERE r.workspace_id=? AND e.run_id IN ({marks}) AND e.type LIKE 'verify.%'"
            " ORDER BY e.run_id,e.seq,e.id",
            (config.workspace_id(), *run_ids),
        ).fetchall()
    grouped = {}
    started = set()
    for row in rows:
        rid, phase = row["run_id"], row["type"][7:]
        data = json.loads(row["payload_json"])
        if data.get("expected_failure") or phase == "retry":
            continue
        cmd = data.get("cmd") or []
        key = json.dumps(cmd)
        attempt = data.get("check_id")
        bucket = grouped.setdefault(rid, {})
        if phase == "tests_changed":
            bucket["baseline"] = {"state": "changed", "files": data.get("files", [])}
            continue
        if phase == "started":
            if attempt:
                started.add((rid, attempt))
            state = "pending"
        else:
            if phase not in ("green", "red", "infra", "invalid_red") and not data.get("formal"):
                continue
            if (rid, attempt) in started and bucket.get(key, {}).get("check_id") != attempt:
                continue
            if data.get("stale"):
                state = "stale"
            elif phase in ("invalid_red", "infra") or data.get("infra"):
                state = "error"
            elif phase == "red" or data.get("ok") is False:
                state = "red"
            else:
                state = "ok" if phase == "green" or data.get("ok") is True else "unknown"
        bucket[key] = dict(cmd=cmd, check_id=attempt, state=state, seq=row["seq"],
                           path=data.get("path"), sha256=data.get("sha256"), exit=data.get("exit"),
                           subject=data.get("subject"))
    return {rid: list(items.values()) for rid, items in grouped.items() if items}


def check_mark(checks: list[dict]) -> str:
    """Keep legacy ok/red/none spelling. Never let one success hide an open check."""
    states = {check["state"] for check in checks}
    if states & {"red", "error", "changed", "stale"}:
        return "red"
    return "ok" if states == {"ok"} else "none"


def verify_states(run_ids: list[str]) -> dict[str, str]:
    return {rid: check_mark(items) for rid, items in verification_checks(run_ids).items()}


def count_runs(kind: str | None = None) -> int:
    """How many runs this workspace has, optionally of one kind.

    `harness-stats` prints the window it looked at next to the whole history:
    a table over "the last 200" that does not say so reads like the total.
    """
    where = ["workspace_id=?"]
    args: list[Any] = [config.workspace_id()]
    if kind:
        where.append("COALESCE(NULLIF(kind, ''), 'work')=?")
        args.append(kind)
    with connect() as c:
        row = c.execute("SELECT COUNT(*) FROM run WHERE " + " AND ".join(where), args).fetchone()
    return int(row[0] if row else 0)


def event_payloads(etype: str, run_ids: list[str]) -> dict[str, dict]:
    """The first payload of one event type, per run, in one query.

    `harness-stats` needs one recorded fact per run (the brief version). Calling
    `events_filtered` per run would be N connections for one column, and a
    report that is slow enough to skip is a report that does not get read.
    """
    if not run_ids:
        return {}
    marks = ",".join("?" * len(run_ids))
    with connect() as c:
        rows = c.execute(
            f"SELECT run_id, payload_json FROM event"
            f" WHERE type=? AND run_id IN ({marks}) ORDER BY seq",
            (etype, *run_ids),
        ).fetchall()
    out: dict[str, dict] = {}
    for row in rows:
        rid = str(row["run_id"] or "")
        if rid in out:
            continue
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            payload = {}
        out[rid] = payload if isinstance(payload, dict) else {}
    return out


def update_run(rid: str, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE run SET {cols} WHERE id=?", (*fields.values(), rid))


def live_runs() -> list[dict]:
    """Every run still marked queued/running in this workspace.

    A fresh daemon owns none of them, so they are all orphans by definition.
    """
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM run WHERE status IN ('queued','running') AND workspace_id=?"
            " ORDER BY started_at",
            (config.workspace_id(),),
        ).fetchall()
    return [dict(r) for r in rows]


def stale_runs(seconds: int) -> list[dict]:
    """Running, queued or stalled runs with no activity for `seconds`.

    Used when the process that owned the run died (crash, kill, job runner),
    leaving a row that will otherwise say "running" forever.
    """
    cutoff = now() - seconds
    with connect() as c:
        rows = c.execute(
            "SELECT r.*, (SELECT MAX(ts) FROM event e WHERE e.run_id = r.id) AS last_event"
            " FROM run r WHERE r.status IN ('queued','running','stalled') AND r.workspace_id=?",
            (config.workspace_id(),),
        ).fetchall()
    out = []
    for row in rows:
        last = row["last_event"] or row["started_at"] or 0
        if last >= cutoff:
            continue
        item = dict(row)
        item.pop("last_event", None)
        item["last_ts"] = last
        out.append(item)
    return out


def next_seq(rid: str) -> int:
    with connect() as c:
        row = c.execute("SELECT MAX(seq) AS m FROM event WHERE run_id=?", (rid,)).fetchone()
    return (row["m"] or 0) + 1


def append_event(rid: str, seq: int | None, etype: str, payload: dict, version: int = 1) -> dict:
    encoded = json.dumps(payload, ensure_ascii=False)
    with connect() as c:
        if seq is None:
            # Allocate and commit on one connection. No writer lock while awaiting stdout.
            c.execute("BEGIN IMMEDIATE")
            seq = c.execute("SELECT COALESCE(MAX(seq),0)+1 FROM event WHERE run_id=?", (rid,)).fetchone()[0]
        ts = now()
        c.execute(
            "INSERT INTO event(version, run_id, seq, type, payload_json, ts) VALUES(?,?,?,?,?,?)",
            (version, rid, seq, etype, encoded, ts),
        )
    return {"run_id": rid, "seq": seq, "type": etype, "payload": payload, "ts": ts}


def events_after(rid: str, after: int = 0, limit: int = 500) -> list[dict]:
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM event WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
            (rid, after, limit),
        ).fetchall()
    out = []
    for r in rows:
        out.append(
            {
                "run_id": r["run_id"],
                "seq": r["seq"],
                "type": r["type"],
                "payload": json.loads(r["payload_json"]),
                "ts": r["ts"],
            }
        )
    return out


def events_filtered(run_id: str, prefixes: tuple[str, ...] = ()) -> list[dict]:
    """All matching events for a run, regardless of how noisy the stream was.

    Report-style consumers care about a handful of event types, and those are
    appended last; paging with a limit would silently drop them on long runs.
    """
    sql = "SELECT * FROM event WHERE run_id=?"
    params: list[Any] = [run_id]
    if prefixes:
        sql += " AND (" + " OR ".join("type LIKE ?" for _ in prefixes) + ")"
        params.extend(f"{p}%" for p in prefixes)
    sql += " ORDER BY seq"
    with connect() as c:
        rows = c.execute(sql, params).fetchall()
    return [
        {
            "run_id": r["run_id"],
            "seq": r["seq"],
            "type": r["type"],
            "payload": json.loads(r["payload_json"]),
            "ts": r["ts"],
        }
        for r in rows
    ]


def add_artifact(
    run_id: str,
    task_id: str,
    kind: str,
    path: str,
    digest: str,
    summary: str = "",
    rel_path: str = "",
) -> None:
    with connect() as c:
        c.execute(
            "INSERT INTO artifact(id, workspace_id, run_id, task_id, kind, path, rel_path, hash, summary, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (new_id("art"), config.workspace_id(), run_id, task_id, kind, path, rel_path, digest, summary, now()),
        )


def artifacts_for(run_id: str) -> list[dict]:
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM artifact WHERE run_id=? AND workspace_id=?",
            (run_id, config.workspace_id()),
        ).fetchall()
    return [dict(r) for r in rows]


def artifacts_for_task(task_id: str) -> list[dict]:
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM artifact WHERE task_id=? AND workspace_id=? ORDER BY created_at",
            (task_id, config.workspace_id()),
        ).fetchall()
    return [dict(r) for r in rows]


def add_handoff(task_id: str, from_run_id: str, path: str, digest: str) -> None:
    with connect() as c:
        c.execute(
            "INSERT INTO handoff(id, workspace_id, task_id, from_run_id, path, hash, created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (new_id("hof"), config.workspace_id(), task_id, from_run_id, path, digest, now()),
        )


def latest_handoff(task_id: str, run_id: str | None = None) -> dict:
    with connect() as c:
        row = c.execute(
            "SELECT * FROM handoff WHERE task_id=? AND workspace_id=?"
            " AND (? IS NULL OR from_run_id=?) ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id, config.workspace_id(), run_id, run_id),
        ).fetchone()
    return dict(row) if row else {}


# ---- proposals ---------------------------------------------------------


def create_proposal(
    run_id: str,
    task_id: str,
    repo: str,
    branch: str,
    worktree: str,
    base: str,
    patch_path: str,
    files: list[dict],
    stat: str,
) -> dict:
    pid = new_id("prop")
    with connect() as c:
        c.execute(
            "INSERT INTO proposal(id, workspace_id, run_id, task_id, repo, branch, worktree,"
            " base, patch_path, files_json, stat, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                pid,
                config.workspace_id(),
                run_id,
                task_id,
                repo,
                branch,
                worktree,
                base,
                patch_path,
                json.dumps(files, ensure_ascii=False),
                stat,
                now(),
            ),
        )
    return get_proposal(pid)


def get_proposal(pid: str) -> dict:
    with connect() as c:
        row = c.execute(
            "SELECT * FROM proposal WHERE id=? AND workspace_id=?",
            (pid, config.workspace_id()),
        ).fetchone()
    if not row:
        return {}
    out = dict(row)
    try:
        out["files"] = json.loads(out.get("files_json") or "[]")
    except json.JSONDecodeError:
        out["files"] = []
    return out


def list_proposals(status: str = "open", limit: int = 50) -> list[dict]:
    with connect() as c:
        if status:
            rows = c.execute(
                "SELECT * FROM proposal WHERE status=? AND workspace_id=?"
                " ORDER BY created_at DESC LIMIT ?",
                (status, config.workspace_id(), limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM proposal WHERE workspace_id=? ORDER BY created_at DESC LIMIT ?",
                (config.workspace_id(), limit),
            ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        try:
            item["files"] = json.loads(item.get("files_json") or "[]")
        except json.JSONDecodeError:
            item["files"] = []
        out.append(item)
    return out


def proposals_for_run(run_id: str) -> list[dict]:
    """What a run put on a branch. Usually zero or one, but the query says what
    the data says instead of assuming."""
    if not run_id:
        return []
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM proposal WHERE run_id=? AND workspace_id=? ORDER BY created_at",
            (run_id, config.workspace_id()),
        ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        try:
            item["files"] = json.loads(item.get("files_json") or "[]")
        except json.JSONDecodeError:
            item["files"] = []
        out.append(item)
    return out


def close_proposal(pid: str, status: str) -> None:
    with connect() as c:
        c.execute(
            "UPDATE proposal SET status=?, closed_at=? WHERE id=?",
            (status, now(), pid),
        )


# ---- pipelines ---------------------------------------------------------


def create_pipeline(kind: str, params: dict, label: str = "") -> dict:
    pid = new_id("pipe")
    with connect() as c:
        c.execute(
            "INSERT INTO pipeline(id, workspace_id, kind, label, params_json, created_at)"
            " VALUES(?,?,?,?,?,?)",
            (pid, config.workspace_id(), kind, label, json.dumps(params, default=str), now()),
        )
    return get_pipeline(pid)


def get_pipeline(pid: str) -> dict:
    with connect() as c:
        row = c.execute(
            "SELECT * FROM pipeline WHERE id=? AND workspace_id=?",
            (pid, config.workspace_id()),
        ).fetchone()
    return dict(row) if row else {}


def list_pipelines(status: str = "", limit: int = 20) -> list[dict]:
    with connect() as c:
        if status:
            rows = c.execute(
                "SELECT * FROM pipeline WHERE status=? AND workspace_id=?"
                " ORDER BY created_at DESC LIMIT ?",
                (status, config.workspace_id(), limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM pipeline WHERE workspace_id=? ORDER BY created_at DESC LIMIT ?",
                (config.workspace_id(), limit),
            ).fetchall()
    return [dict(r) for r in rows]


def update_pipeline(pid: str, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE pipeline SET {cols} WHERE id=?", (*fields.values(), pid))


# ---- rebuildable memory staging (AGENTS.md remains the fact source) ----

_EPISODE_FIELDS = set("task_id run_id workspace route verdict cause cost tokens started_at ended_at summary lessons_json evidence_json created_at".split())
_CANDIDATE_FIELDS = set("workspace kind key text sources_json hash status supersedes expires_at hits last_seen created_at updated_at".split())


def _memory_insert(c, table, fields):
    columns = ", ".join(fields)
    c.execute(f"INSERT INTO {table} ({columns}) VALUES ({', '.join('?' for _ in fields)})", tuple(fields.values()))


def memory_add_episode(**fields) -> str:
    """Append an episode; JSON fields accept serialized JSON strings."""
    if fields.keys() - _EPISODE_FIELDS - {"id"}:
        raise ValueError("Unknown episode fields")
    row = {"id": new_id("episode"), "workspace": config.workspace_id(), "created_at": now(), **fields}
    with connect() as c:
        _memory_insert(c, "memory_episode", row)
    return row["id"]


def memory_episodes_after(seq: int, limit: int = 50) -> list[dict]:
    """Return append-order episodes; `seq` is an exclusive rowid watermark."""
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT rowid AS seq, * FROM memory_episode WHERE rowid>? ORDER BY rowid LIMIT ?", (seq, max(0, limit)))]


def _memory_index(c, cid):
    exists = c.execute("SELECT 1 FROM sqlite_master WHERE name='memory_fts'").fetchone()
    if not exists:
        return
    old = c.execute("SELECT rowid FROM memory_fts_map WHERE candidate_id=?", (cid,)).fetchone()
    if old:
        c.execute("DELETE FROM memory_fts WHERE rowid=?", (old[0],))
        c.execute("DELETE FROM memory_fts_map WHERE candidate_id=?", (cid,))
    row = c.execute("SELECT text, key, kind, workspace FROM memory_candidate WHERE id=?", (cid,)).fetchone()
    cursor = c.execute("INSERT INTO memory_fts(text, key, kind, workspace) VALUES(?,?,?,?)", tuple(row))
    c.execute("INSERT INTO memory_fts_map(candidate_id, rowid) VALUES(?,?)", (cid, cursor.lastrowid))


def memory_add_candidate(text: str, workspace: str | None = None, **fields) -> str:
    """Insert once per workspace/hash, including concurrent callers."""
    if fields.keys() - _CANDIDATE_FIELDS - {"id"}:
        raise ValueError("Unknown candidate fields")
    stamp = now()
    row = {"id": new_id("candidate"), "workspace": workspace if workspace is not None else config.workspace_id(),
           "kind": "lesson", "text": text, "hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
           "status": "proposed", "version": 1, "hits": 0, "created_at": stamp, "updated_at": stamp, **fields}
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        old = c.execute("SELECT id FROM memory_candidate WHERE workspace=? AND hash=?", (row["workspace"], row["hash"])).fetchone()
        if old:
            return old[0]
        _memory_insert(c, "memory_candidate", row)
        _memory_index(c, row["id"])
    return row["id"]


def memory_get_candidate(cid: str) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM memory_candidate WHERE id=?", (cid,)).fetchone()
        return dict(row) if row else None


def memory_update_candidate(cid: str, expected_version: int, **fields) -> dict:
    """Atomic compare-and-swap; missing or stale candidates raise ValueError."""
    if fields.keys() - (_CANDIDATE_FIELDS - {"created_at"}):
        raise ValueError("Unknown or immutable candidate fields")
    if "text" in fields and "hash" not in fields:
        fields["hash"] = hashlib.sha256(fields["text"].encode("utf-8")).hexdigest()
    fields["updated_at"] = now()
    with connect() as c:
        assignments = ", ".join(f"{key}=?" for key in fields)
        result = c.execute(f"UPDATE memory_candidate SET {assignments}, version=version+1 WHERE id=? AND version=?", (*fields.values(), cid, expected_version))
        if result.rowcount != 1:
            raise ValueError(f"Candidate version conflict: {cid}")
        _memory_index(c, cid)
        return dict(c.execute("SELECT * FROM memory_candidate WHERE id=?", (cid,)).fetchone())


def memory_record_exposure(candidate_id: str, task_id: str | None, run_id: str | None, channel: str) -> str:
    eid = new_id("exposure")
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM memory_candidate WHERE id=?", (candidate_id,)).fetchone():
            raise ValueError(f"Unknown candidate: {candidate_id}")
        _memory_insert(c, "memory_exposure", dict(id=eid, candidate_id=candidate_id, task_id=task_id, run_id=run_id, channel=channel, at=now()))
    return eid


def memory_search_candidates(query: str, workspace: str | None = None, limit: int = 20) -> list[dict]:
    """Literal phrase search; short CJK and tokenizer misses use substring LIKE."""
    if not query.strip() or limit <= 0:
        return []
    scope = " AND c.workspace=?" if workspace is not None else ""
    params = (workspace,) if workspace is not None else ()
    with connect() as c:
        if len(query) >= 3:
            try:
                rows = c.execute("SELECT c.* FROM memory_fts JOIN memory_fts_map m ON m.rowid=memory_fts.rowid JOIN memory_candidate c ON c.id=m.candidate_id WHERE memory_fts MATCH ?" + scope + " ORDER BY memory_fts.rank, c.id LIMIT ?", ('"' + query.replace('"', '""') + '"', *params, limit)).fetchall()
                if rows:
                    return [dict(r) for r in rows]
            except sqlite3.OperationalError:
                pass
        literal = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        return [dict(r) for r in c.execute("SELECT c.* FROM memory_candidate c WHERE (c.text LIKE ? ESCAPE '!' OR c.key LIKE ? ESCAPE '!')" + scope + " ORDER BY c.id LIMIT ?", (f"%{literal}%", f"%{literal}%", *params, limit))]


def ask_get(aid: str) -> dict:
    with connect() as c:
        row = c.execute("SELECT * FROM ask WHERE id=? AND workspace_id=?", (aid, config.workspace_id())).fetchone()
    return dict(row) if row else {}


def ask_get_by_request(request_id: str) -> dict:
    with connect() as c:
        row = c.execute("SELECT * FROM ask WHERE workspace_id=? AND request_id=?", (config.workspace_id(), request_id)).fetchone()
    return dict(row) if row else {}


def ask_create(request_id: str, text: str, payload_hash: str, **fields) -> tuple[dict, bool]:
    stamp = now()
    row = dict(id=new_id("ask"), request_id=request_id, workspace_id=config.workspace_id(),
               text=text, payload_hash=payload_hash, created_at=stamp, expires_at=stamp+86400,
               updated_at=stamp, status="queued", **fields)
    try:
        with connect() as c:
            old = c.execute("SELECT id FROM ask WHERE workspace_id=? AND request_id=? AND expires_at<?",
                            (config.workspace_id(), request_id, stamp)).fetchone()
            if old:
                c.execute("INSERT OR IGNORE INTO ask_expired VALUES(?,?)", (old[0], config.workspace_id()))
                c.execute("DELETE FROM ask WHERE id=?", (old[0],))
            c.execute(f"INSERT INTO ask ({','.join(row)}) VALUES ({','.join('?' for _ in row)})", tuple(row.values()))
    except sqlite3.IntegrityError:
        existing = ask_get_by_request(request_id)
        if not existing:
            raise
        return existing, False
    return ask_get(row['id']), True


def ask_update(aid: str, **fields) -> None:
    allowed = {'status','answer','run_id','promoted_task_id','wrote_files','cost','error','expires_at'}
    if not fields.keys() <= allowed:
        raise ValueError("invalid ask fields")
    fields['updated_at'] = now()
    with connect() as c:
        c.execute(f"UPDATE ask SET {','.join(k+'=?' for k in fields)} WHERE id=? AND workspace_id=?",
                  (*fields.values(), aid, config.workspace_id()))


def ask_promote(aid: str, acceptance: str, route: str | None = None) -> str:
    if not isinstance(acceptance, str) or not acceptance.strip():
        raise ValueError("acceptance required")
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM ask WHERE id=? AND workspace_id=?", (aid, config.workspace_id())).fetchone()
        if not row:
            raise KeyError(aid)
        if row['expires_at'] < now():
            raise TimeoutError(aid)
        if row['promoted_task_id']:
            return row['promoted_task_id']
        tid = new_id('task')
        goal = row['text'] + "\n\nAnswer:\n" + (row['answer'] or '')
        if route:
            goal += "\nRequested route: " + route
        c.execute("INSERT INTO task(id,workspace_id,title,goal,acceptance,created_at) VALUES(?,?,?,?,?,?)",
                  (tid, config.workspace_id(), row['text'][:60], goal, acceptance, now()))
        c.execute("UPDATE ask SET promoted_task_id=?,updated_at=? WHERE id=?", (tid, now(), aid))
    return tid


def ask_is_expired(aid: str) -> bool:
    with connect() as c:
        return c.execute("SELECT 1 FROM ask_expired WHERE id=? AND workspace_id=?", (aid, config.workspace_id())).fetchone() is not None


def ask_sweep() -> int:
    with connect() as c:
        c.execute("INSERT OR IGNORE INTO ask_expired SELECT id,workspace_id FROM ask WHERE expires_at<?", (now(),))
        return c.execute("DELETE FROM ask WHERE expires_at<?", (now(),)).rowcount

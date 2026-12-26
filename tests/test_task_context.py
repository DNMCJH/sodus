"""Client-independent task context and request identity at the HTTP boundary."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import threading

import pytest

from sodus import config, db, mcp, runner, verify
from sodus.cli import build_parser, client


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch, mcp_http):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    monkeypatch.setenv("SODUS_WORKSPACE", "alice")
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    config.token()
    return tmp_path


def tool(name, **kw):
    r = mcp.call_tool("sodus_" + name, kw)
    assert not r["isError"], r
    return json.loads(r["content"][0]["text"])


def test_create_from_mcp_read_from_cli_without_running(home, capsys):
    fields = dict(title="restore", description="Corrected: keep archives",
                  acceptance="old file opens", request_id="one")
    tid = tool("task_create", **fields)["task_id"]
    db._SCHEMA_READY.clear()
    assert tool("task_create", **fields)["task_id"] == tid
    assert len(db.list_tasks()) == 1
    args = build_parser().parse_args(["show", tid])
    assert args.func(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == tool("task_context", task_id=tid)
    assert result["task"]["goal"] == fields["description"]
    assert result["task"]["acceptance"] == fields["acceptance"]
    assert result["run"] is None and result["delivery"] == "open"
    assert db.count_runs() == 0
    assert not list(config.HOME.rglob("report.md"))


def test_idempotent_replay_and_conflict(home, monkeypatch):
    body = {"goal": "demo", "request_id": "duplicate"}
    def submit(_):
        return client.call("POST", "/tasks", body)["id"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(submit, range(6)))
    assert len(set(ids)) == 1 and len(db.list_tasks()) == 1
    with pytest.raises(RuntimeError, match="409.*request_id_conflict"):
        client.call("POST", "/tasks", dict(body, goal="changed"))
    monkeypatch.setenv("SODUS_WORKSPACE", "bob")
    assert submit(0) != ids[0]
    with pytest.raises(RuntimeError, match="404"):
        client.call("GET", f"/tasks/{ids[0]}/context")


def test_duplicate_run_never_dispatched_twice(home, monkeypatch):
    tid = db.create_task("run once")["id"]
    seen = []
    started, resume = threading.Event(), threading.Event()
    def fake(**kw):
        seen.append(kw["task_id"])
        started.set()
        resume.wait(3)
        return db.create_run(tid, "stub", str(home), rid=kw.get("reserved_id", ""))
    monkeypatch.setattr(runner.RUNNER, "start", fake)
    args = dict(task_id=tid, cwd=str(home), route="codex", request_id="retry")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.call, "POST", "/runs", args)
        assert started.wait(2)
        try:
            with pytest.raises(RuntimeError, match="409.*request_pending"):
                client.call("POST", "/runs", args)
        finally:
            resume.set()
        rid = first.result()["id"]
    db._SCHEMA_READY.clear()
    assert tool("run", **args)["run_id"] == rid
    with pytest.raises(RuntimeError, match="409"):
        client.call("POST", "/runs", dict(args, route="claude"))
    assert seen == [tid] and len(db.list_runs(tid)) == 1


def test_context_rejects_legacy_response(monkeypatch):
    monkeypatch.setattr(mcp.client, "call", lambda *a: {"id": "task-old"})
    r = mcp.call_tool("sodus_task_context", {"task_id": "task-old"})
    assert r["isError"] and "context_version" in r["content"][0]["text"]


def test_context_preserves_run_and_rejects_stale_evidence(home):
    tid = db.create_task("code", acceptance="pytest")["id"]
    first = db.create_run(tid, "codex", str(home))["id"]
    db.update_run(first, status="completed")
    f = home / "code.py"
    f.write_text("1")
    db.add_artifact(first, tid, "file", str(f), hashlib.sha256(b"1").hexdigest(), "code.py")
    receipt = verify.persist(first, tid, "green", dict(ok=True, cmd=["pytest"], exit=0))
    child = db.create_run(tid, "judge", str(home), parent_run_id=first, kind="review")["id"]
    db.update_run(child, status="completed")
    db.append_event(child, 1, "review.done", dict(ok=True, verdict="accept", target_run=first, subject=receipt["subject"]))
    data = tool("task_context", task_id=tid)
    assert data["run"]["id"] == first
    assert data["reviews"][0]["verdict"] == "accept"
    assert data["delivery"] == "verified"
    f.write_text("2")
    assert tool("task_context", task_id=tid)["delivery"] == "stale"
    f.write_text("1")
    Path(receipt["path"]).write_text("different")
    assert tool("task_context", task_id=tid)["delivery"] == "stale"
    b = db.create_run(tid, "dsh", str(home), lock=True)["id"]
    db.update_run(b, status="running")
    data = tool("task_context", task_id=tid)
    assert data["run"]["id"] == b and data["active_writer"] == b
    assert data["checks"] == [] and data["reviews"] == []
    assert tool("task_context", task_id=tid, run_id=first)["run"]["id"] == first
    other = db.create_task("other")["id"]
    with pytest.raises(RuntimeError, match="404"):
        client.call("GET", f"/tasks/{other}/context?run_id={first}")


def test_changed_requirements_invalidate_prior_check(home):
    tid = db.create_task("old", "pytest")["id"]
    rid = db.create_run(tid, "stub", str(home))["id"]
    db.update_run(rid, status="completed")
    source = home / "app.py"
    source.write_bytes(b"ok")
    db.add_artifact(rid, tid, "file", str(source), hashlib.sha256(b"ok").hexdigest())
    verify.persist(rid, tid, "green", {"ok": True, "exit": 0, "cmd": ["pytest"]})
    db.update_task(tid, goal="support archives too")
    assert tool("task_context", task_id=tid)["delivery"] == "stale"


def test_run_id_from_another_task_is_not_valid(home):
    tid = db.create_task("one")["id"]
    rid = db.create_run(db.create_task("two")["id"], "fake", str(home))["id"]
    result = mcp.call_tool("sodus_task_context", {"task_id": tid, "run_id": rid})
    assert result["isError"] and "404" in result["content"][0]["text"]


def test_report_and_task_read_agree_when_a_check_fails(home):
    from sodus import report
    tid = db.create_task("demo", "pytest")["id"]
    rid = db.create_run(tid, "fake", str(home))["id"]
    db.update_run(rid, status="completed")
    verify.persist(rid, tid, "red", {"cmd":["pytest"],"ok":False,"exit":1})
    ctx = tool("task_context", task_id=tid)
    assert ctx["delivery"] == "failed"
    data = report.collect(tid)
    assert data["delivery"] == "failed"
    assert "FAIL（预期）" not in report.render_md(data)


def test_old_server_must_not_silently_drop_deduplication(home, monkeypatch):
    from sodus import server
    received = []
    def old(self):
        return server._json(self, 200, {"version": "0.12.0"})
    monkeypatch.setattr(server.Handler, "_get", old)
    monkeypatch.setattr(server.Handler, "_post", lambda self: received.append(True))
    with pytest.raises(RuntimeError, match="request_id"):
        client.call("POST", "/tasks", {"request_id": "important", "goal": "demo"})
    assert received == []


def test_duplicate_failed_start_is_not_falsely_pending(home, monkeypatch):
    seen = []
    def denied(**kw):
        seen.append(True)
        raise RuntimeError("policy denied")
    monkeypatch.setattr(runner.RUNNER, "start", denied)
    body = {"task_id": db.create_task("preflight")["id"], "request_id": "one", "route": "codex"}
    with pytest.raises(RuntimeError, match="400.*denied"):
        client.call("POST", "/runs", body)
    with pytest.raises(RuntimeError, match="409.*request_failed"):
        client.call("POST", "/runs", body)
    assert seen == [True] and db.count_runs() == 0


def test_read_does_not_rely_on_stale_cache_or_a_foreign_writer(home, monkeypatch):
    tid = db.create_task("verify code", "pytest")["id"]
    rid = db.create_run(tid, "fake", str(home))["id"]
    db.update_run(rid, status="completed")
    source = home / "code.py"
    source.write_bytes(b"demo")
    db.add_artifact(rid, tid, "file", str(source), hashlib.sha256(b"demo").hexdigest())
    verify.persist(rid, tid, "green", dict(ok=True, exit=0, cmd=["pytest"]))
    assert tool("task_context", task_id=tid)["delivery"] == "verified"
    monkeypatch.setenv("SODUS_WORKSPACE", "bob")
    writer = db.create_run(db.create_task("other")["id"], "other", str(home), lock=True)
    monkeypatch.setenv("SODUS_WORKSPACE", "alice")
    result = tool("task_context", task_id=tid)
    assert result["delivery"] == "unverified"
    assert result["active_writer"] is None and writer["id"] not in json.dumps(result)


def test_two_corrections_survive_replay_and_retire_old_work(home):
    from sodus import lifecycle
    task = db.create_task("convert photos", acceptance="open result")
    tid = task["id"]
    run = db.create_run(tid, "codex", str(home))
    db.update_run(run["id"], status="completed")
    body = dict(task_id=tid, expected_revision=0, request_id="once", correction="preserve EXIF")
    first = tool("task_revise", **body)
    second = tool("task_revise", task_id=tid, expected_revision=1, request_id="twice",
                  correction="keep original files", acceptance="check originals and EXIF")
    db._SCHEMA_READY.clear()
    assert first == tool("task_revise", **body)
    assert [first["revision"], second["revision"]] == [1, 2]
    context = tool("task_context", task_id=tid)
    assert context["task"]["revision"] == 2
    assert context["task"]["goal"] == "convert photos"
    assert context["task"]["acceptance"] == "check originals and EXIF"
    assert [r["correction"] for r in context["revisions"]] == ["preserve EXIF","keep original files"]
    assert context["revisions"][-1]["previous_acceptance"] == "open result"
    assert context["delivery"] == "stale" and context["run"]["task_revision"] == 0
    assert context["run"]["status"] == "completed" and not verify.subject(run["id"])
    assert lifecycle.task_state(context["task"], [db.get_run(run["id"])], verify="pass") == "open"
    with pytest.raises(db.RequestConflict):
        db.create_run(tid, "codex", str(home), expected_revision=1)
    assert len(db.list_runs(tid)) == 1
    latest = db.create_run(tid, "codex", str(home))
    assert latest["task_revision"] == 2 and verify.subject(latest["id"])


def test_revision_race_is_atomic_and_scoped(home, monkeypatch):
    tid = db.create_task("keep")["id"]
    url = f"/tasks/{tid}/revisions"
    def revise(key):
        try:
            return client.call("POST", url, dict(expected_revision=0, correction=key, request_id=key))
        except RuntimeError as exc:
            assert "409" in str(exc), exc
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(revise, ["one", "two"]))
    assert len([v for v in results if v]) == 1
    assert len(tool("task_context", task_id=tid)["revisions"]) == 1
    payload = dict(expected_revision=1, correction="other", request_id="other")
    with pytest.raises(RuntimeError,match="403"):
        client.call("POST", url, payload, headers={"X-Sodus-Depth":"1"})
    monkeypatch.setenv("SODUS_ROLE","worker")
    outcome = mcp.call_tool("sodus_task_revise", dict(task_id=tid, **payload))
    assert outcome["isError"] and "recursion_denied" in str(outcome)
    monkeypatch.delenv("SODUS_ROLE")
    monkeypatch.setenv("SODUS_WORKSPACE","bob")
    with pytest.raises(RuntimeError,match="404"):
        client.call("POST", url, payload)


def test_busy_revision_rolls_back_request_and_rejects_bad_inputs(home):
    tid = db.create_task("keep")["id"]
    url = f"/tasks/{tid}/revisions"
    payload = dict(expected_revision=0, correction="sort", request_id="same")
    for invalid in (dict(expected_revision=False), dict(correction="  "), dict(acceptance=""), dict(extra=True)):
        with pytest.raises(RuntimeError,match="400"):
            client.call("POST", url, {**payload, **invalid})
    row = db.create_run(tid, "codex", str(home))
    with pytest.raises(RuntimeError, match="409"):
        client.call("POST", url, payload)
    db.update_run(row["id"],status="failed")
    assert client.call("POST", url, payload)["revision"] == 1
    with pytest.raises(RuntimeError, match="409.*request_id_conflict"):
        client.call("POST", url, dict(payload,correction="different"))


def test_v9_history_upgrades_without_rewriting_old_subjects(home, monkeypatch):
    path = str(config.HOME / "sodus.sqlite3")
    with monkeypatch.context() as patch:
        patch.setattr(db, "_MIGRATIONS", tuple(pair for pair in db._MIGRATIONS if pair[0] <= 9))
        patch.setattr(db, "SCHEMA_VERSION", 9)
        with db.connect() as conn:
            conn.execute("INSERT INTO task(id,workspace_id,goal) VALUES('old',?,'goal')", (config.workspace_id(),))
            conn.execute("INSERT INTO run(id,workspace_id,task_id,agent,cwd) VALUES('one',?,'old','codex',?)",
                         (config.workspace_id(),str(home)))
            assert "revision" not in {r[1] for r in conn.execute("PRAGMA table_info(task)")}
    db._SCHEMA_READY.discard(path)
    assert db.get_task("old")["revision"] == 0
    assert db.get_run("one")["task_revision"] == 0
    assert verify.subject("one") == hashlib.sha256(json.dumps(["old","goal",None,[]]).encode()).hexdigest()


def test_cli_revision_reads_back_via_mcp(home, capsys):
    tid = db.create_task("transform")["id"]
    args = build_parser().parse_args(["debug", "revise", tid, "preserve tags", "--expected-revision",
                                      "0", "--request-id", "tags"])
    assert args.func(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first == tool("task_context", task_id=tid)["revisions"][0]
    assert first["correction"] == "preserve tags"


def test_revision_possible_after_real_writer_released(home):
    tid = db.create_task("keep original files")["id"]
    run = db.create_run(tid, "codex", str(home), lock=True)
    db.release_write(run["id"])
    db.update_run(run["id"], status="completed")
    assert db.write_holder(str(home)) == {}
    assert tool("task_revise", task_id=tid, request_id="after", expected_revision=0,
                correction="keep the names too")["revision"] == 1


def test_denied_optional_tool_requires_independent_evidence_for_closure(home):
    tid = db.create_task("calculate", "paid total equals 45")["id"]
    rid = db.create_run(tid, "claude", str(home))["id"]
    db.update_run(rid, status="completed", usage_json=json.dumps({"tool_permission_denials": 1}))
    artifact = home/"report.txt"
    artifact.write_bytes(b"45")
    db.add_artifact(rid, tid, "file", str(artifact), hashlib.sha256(b"45").hexdigest(), "report.txt")
    before = tool("task_context", task_id=tid)
    assert before["delivery"] == "needs_review"
    assert before["next_actions"] == ["inspect_tool_permissions"]
    body = dict(subject=before["assessment_subject"], source="external", verdict="accepted",
                reason="independent replay of the blocked check", request_id="replay",
                evidence_sha256=hashlib.sha256(b"verified on fresh input").hexdigest())
    client.call("POST", f"/runs/{rid}/assessments", body)
    after = tool("task_context", task_id=tid)
    assert after["delivery"] == "unverified" and after["assessments"][0]["current"]
    artifact.write_bytes(b"125")
    assert tool("task_context", task_id=tid)["delivery"] == "stale"


def test_external_assessment_is_bound_to_evidence_and_never_grants_machine_pass(home, capsys):
    tid = db.create_task("inspect", "text looks right")["id"]
    rid = db.create_run(tid, "codex", str(home))["id"]
    db.update_run(rid, status="completed")
    artifact = home/"output.txt"
    artifact.write_bytes(b"output")
    db.add_artifact(rid,tid,"file",str(artifact),hashlib.sha256(b"output").hexdigest(),"output.txt")
    note = home/"external.txt"
    note.write_bytes(b"private original evidence")
    args = build_parser().parse_args(["debug","assess",rid,"--source","external","--verdict","accepted",
                                     "--reason","visual sample passed","--evidence",str(note),"--request-id","check"])
    for _ in range(2):
        assert args.func(args) == 0
    assert "private original evidence" not in capsys.readouterr().out
    context = tool("task_context",task_id=tid)
    result, = context["assessments"]
    assert result["current"] and result["verdict"] == "accepted" and result["source"]=="external"
    assert result["evidence_sha256"] == hashlib.sha256(note.read_bytes()).hexdigest()
    assert str(note.parent) not in str(result)
    assert context["delivery"] == "unverified" and context["unmet"] == ["text looks right"]
    artifact.write_bytes(b"changed")
    changed = tool("task_context",task_id=tid)
    assert not changed["assessments"][0]["current"] and changed["delivery"] == "stale"
    with pytest.raises((RuntimeError,ValueError)):
        args.func(args)
    artifact.write_bytes(b"output")
    tool("task_revise",task_id=tid,expected_revision=0,correction="inspect layout",request_id="layout")
    assert not tool("task_context",task_id=tid)["assessments"][0]["current"]


def test_rejection_keeps_machine_checks_and_flags_review(home):
    tid = db.create_task("inspect","pytest")["id"]
    rid = db.create_run(tid,"codex",str(home))["id"]
    db.update_run(rid,status="completed")
    p = home/"file"
    p.write_bytes(b"check")
    db.add_artifact(rid,tid,"file",str(p),hashlib.sha256(p.read_bytes()).hexdigest(),"file")
    verify.persist(rid,tid,"check",dict(ok=True,cmd=["pytest"],exit=0))
    view = tool("task_context",task_id=tid)
    assert view["delivery"] == "verified"
    body = dict(subject=view["assessment_subject"], source="manual",verdict="rejected",reason="too slow",
                request_id="reject",evidence_sha256="a"*64)
    url = f"/runs/{rid}/assessments"
    with pytest.raises(RuntimeError,match="403"):
        client.call("POST",url,body,headers={"X-Sodus-Depth":"1"})
    with pytest.raises(RuntimeError,match="409"):
        client.call("POST",url,dict(body,subject="b"*64))
    with pytest.raises(RuntimeError,match="400"):
        client.call("POST",url,dict(body,evidence_sha256="invalid"))
    client.call("POST",url,body)
    result = tool("task_context",task_id=tid)
    assert result["delivery"]=="needs_review" and result["checks"][0]["state"]=="ok"
    assert result["next_actions"] == ["inspect_assessment"]

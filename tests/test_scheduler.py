"""Cross-harness scheduling, process boundaries and durable waiting work."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from sodus import agents, config, db, providers, routes, runner, watchdog


def test_memory_backpressure_keeps_queue_unclaimed_and_does_not_write(farm, monkeypatch):
    from sodus import scheduler
    farm.settings(windows_min_commit_mib=1536)
    monkeypatch.setattr(scheduler, "available_commit_mib", lambda: 500, raising=False)
    monkeypatch.setattr(farm.worker, "kick_queue", lambda: None)
    a,b = farm.dirs[:2]
    assert scheduler.blocker("claude","one") == "memory"
    with pytest.raises(scheduler.Full, match="memory"):
        farm.worker.start(farm.tid,"left",str(a))
    assert db.count_runs()==0 and not db.write_holder(a)
    waiting = farm.worker.start(farm.tid,"left",str(b),queue=True)
    assert scheduler.claim() is None
    assert scheduler.get(waiting["id"])["reason"]=="memory"
    assert not db.write_holder(b) and not (b/"launches").exists()
    monkeypatch.setattr(scheduler, "available_commit_mib", lambda: 3072)
    rid, _ = scheduler.claim()
    assert rid == waiting["id"]
    farm.worker._fail(rid,"test complete")


@pytest.fixture
def farm(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path/"home")
    monkeypatch.setenv("SODUS_WORKSPACE", "lab")
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    config.ensure_dirs()
    script = tmp_path/"worker.py"
    script.write_text(
        "from pathlib import Path\nimport time,json,sys\nsys.stdin.read()\n"
        "with Path('launches').open('a') as f: f.write('started\\n')\n"
        "print(json.dumps(dict(type='system',subtype='init',session_id='probe')),flush=True)\n"
        "until=time.monotonic()+12\n"
        "while not Path('go').exists() and time.monotonic()<until: time.sleep(.025)\n"
        "print(json.dumps(dict(type='result',result='done')))\n", encoding="utf8")
    for name,provider in (("left","one"),("alias","one"),("right","two")):
        monkeypatch.setitem(agents.SPECS,name,agents.AgentSpec(name,"claude",(sys.executable,str(script)),
                                                             (providers.ANTHROPIC,)))
        providers.upsert(providers.Provider(provider,providers.ANTHROPIC))
        routes.upsert(routes.Route(name,name,(provider,)))
    monkeypatch.setattr(config,"load_secrets",lambda *a: {})
    def settings(**opts):
        config.config_path().write_text(json.dumps({"concurrency":opts}))
    settings(providers={"one":1})
    dirs=[tmp_path/name for name in ("a","b","c","ab")]
    for p in dirs: p.mkdir()
    task=db.create_task("probe")
    clock=runner.Runner()
    from types import SimpleNamespace
    try:
        yield SimpleNamespace(dirs=dirs,worker=clock,settings=settings,tid=task["id"])
    finally:
        for p in dirs: (p/"go").touch()
        for r in db.live_runs():
            if r["status"]=="running" and r["owner_pid"]==os.getpid():
                clock.wait(r["id"],timeout=5,poll=.03)


def until(check, seconds=10):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        value=check()
        if value:
            return value
        time.sleep(.04)
    raise AssertionError("timed out waiting for scheduled work")


def launch(farm,idx,route="left",**options):
    return farm.worker.start(farm.tid,route,cwd=str(farm.dirs[idx]),verify_run=False,**options)["id"]


def test_a_single_inconclusive_process_probe_does_not_strand_the_queue(farm, monkeypatch):
    from sodus import daemon, scheduler
    root = farm.dirs[0]
    row = db.create_run(farm.tid, "left", str(root), route="left", provider="one", lock=True,
                        admission=dict(harness="claude",provider="one"))
    rid=row["id"]
    db.update_run(rid,status="running",owner_pid=9184152)
    scheduler.child(rid,9184153)
    live = {9184152:False,9184153:True}
    monkeypatch.setattr(daemon,"alive",lambda pid:live.get(pid,True))
    assert not farm.worker.reap_orphans()
    assert db.write_holder(root)["run_id"] == rid
    # During memory pressure a failed process check conservatively says alive.
    live[9184152]=True
    assert not farm.worker.reap_orphans()
    assert db.write_holder(root)["run_id"] == rid
    waiting=launch(farm,0,queue=True)
    until(lambda:scheduler.get(waiting)["reason"]=="directory")
    assert not (root/"launches").exists()
    live[9184152]=live[9184153]=False
    (root/"go").touch()
    try:
        until(lambda:db.get_run(waiting)["status"]=="completed",seconds=6)
        assert db.get_run(rid)["status"]=="failed"
        assert (root/"launches").read_text().splitlines()==["started"]
        assert not db.write_holder(root)
    finally:
        farm.worker.reap_orphans()
        scheduler.cancel(waiting)


def test_aliases_share_provider_other_provider_runs_and_waiter_holds_no_lock(farm):
    a,b,c,_=farm.dirs
    first=launch(farm,0)
    until(lambda:(a/"launches").exists())
    with pytest.raises(RuntimeError,match="provider"):
        launch(farm,1,"alias")
    waiting=launch(farm,1,"alias",queue=True)
    other=launch(farm,2,"right",queue=True)
    from sodus import scheduler
    until(lambda:(c/"launches").exists())
    assert db.get_run(waiting)["status"]=="queued"
    assert scheduler.get(waiting)["reason"]=="provider:one"
    assert not db.write_holder(str(b)) and not (b/"launches").exists()
    assert {x["run_id"] for x in db.active_locks()}=={first,other}
    (a/"go").touch()
    until(lambda:(b/"launches").exists())
    (b/"go").touch()
    (c/"go").touch()
    for rid in [first,waiting,other]:
        assert farm.worker.wait(rid,timeout=10,poll=.04)["status"]=="completed"
    assert scheduler.get(waiting)["wait_seconds"]>0
    assert not db.active_locks()


def test_parent_child_mutex_is_bidirectional_but_siblings_are_independent(farm):
    a,b,c,ab=farm.dirs
    child=a/"sub"
    child.mkdir()
    for first,second in ((a,child),(child,a)):
        r=db.create_run(farm.tid,"fake",str(first),lock=True)
        with pytest.raises(db.Busy):
            db.create_run(farm.tid,"fake",str(second),lock=True)
        sibling=db.create_run(farm.tid,"fake",str(ab),lock=True)
        assert not db.lock_path(str(second),"merge-test")[0]
        assert db.write_holder(str(second))["run_id"]==r["id"]
        assert not db.release_lock_for_cwd(str(second))
        db.release_write(r["id"])
        db.release_write(sibling["id"])
    assert db.lock_path(str(a),"merge-owner")[0]
    with pytest.raises(db.Busy):
        db.create_run(farm.tid,"fake",str(a),lock=True)


def test_watchdog_keeps_lock_when_writer_can_still_run(farm,monkeypatch):
    a=farm.dirs[0]
    row=db.create_run(farm.tid,"fake",str(a),lock=True)
    db.update_run(row["id"],status="running",started_at=time.time()-1500)
    monkeypatch.setitem(runner.RUNNER.procs,row["id"],object())
    result=watchdog.sweep()
    assert result["stalled"][0]["worker"]=="keep-no-tool-call"
    assert db.write_holder(str(a)).get("run_id")==row["id"]
    with pytest.raises(db.Busy):
        db.create_run(farm.tid,"fake",str(a),lock=True)


def test_reconcile_does_not_kill_quiet_live_owner(farm,monkeypatch):
    a=farm.dirs[0]
    row=db.create_run(farm.tid,"fake",str(a),lock=True)
    db.update_run(row["id"],status="running",started_at=time.time()-1500)
    assert farm.worker.reconcile(1)==[]
    assert db.get_run(row["id"])["status"]=="running"
    assert db.write_holder(str(a))["run_id"]==row["id"]


def test_queued_stop_never_retries_or_acquires_a_write_lock(farm):
    a,b,*_=farm.dirs
    first=launch(farm,0)
    waiting=launch(farm,1,queue=True)
    assert farm.worker.stop(waiting)
    assert not farm.worker.stop(waiting)
    assert db.get_run(waiting)["status"]=="failed"
    assert not db.write_holder(str(b))
    from sodus import scheduler,recover
    assert scheduler.get(waiting)["phase"]=="cancelled"
    assert not recover.retry_plan(db.get_run(waiting))["retry"]
    (a/"go").touch()
    farm.worker.wait(first,timeout=10,poll=.03)
    assert not (b/"launches").exists()


@pytest.mark.parametrize("opts,reason", [({"total":1},"total"),({"harnesses":{"claude":1}},"harness:claude")])
def test_capacity_check_is_atomic_across_contenders(farm,opts,reason):
    farm.settings(**opts)
    fence=threading.Barrier(4)
    def submit(i):
        fence.wait(5)
        try:
            return launch(farm,i,"right" if i%2 else "left")
        except RuntimeError as exc:
            assert reason in str(exc)
    with ThreadPoolExecutor(max_workers=4) as pool:
        winners=[x for x in pool.map(submit,range(4)) if x]
    assert len(winners)==len(db.live_runs())==1
    assert len(db.active_locks())==1


def test_stale_queue_revalidates_and_never_launches_after_route_switch(farm):
    a,b,*_=farm.dirs
    first=launch(farm,0)
    waiting=launch(farm,1,"alias",queue=True)
    until(lambda:(a/"launches").exists())
    routes.upsert(routes.Route("alias","alias",("two",)))
    (a/"go").touch()
    assert farm.worker.wait(first,timeout=10,poll=.03)["status"]=="completed"
    result=farm.worker.wait(waiting,timeout=10,poll=.03)
    assert result["status"]=="failed" and "dispatch_changed" in result["error"]
    assert not (b/"launches").exists() and not db.active_locks()


def test_waiting_work_survives_restart_once_but_active_work_is_not_replayed(farm,monkeypatch):
    a,b,*_=farm.dirs
    monkeypatch.setattr(farm.worker,"kick_queue",lambda:None,raising=False)
    rid=launch(farm,0,queue=True)
    db.update_run(rid,owner_pid=999999)
    db._SCHEMA_READY.clear()
    other=runner.Runner()
    assert other.reap_orphans()==[]
    (a/"go").touch()
    other.kick_queue()
    runner.Runner().kick_queue()
    assert other.wait(rid,timeout=10,poll=.03)["status"]=="completed"
    assert (a/"launches").read_text().splitlines()==["started"]
    assert len(db.list_runs(farm.tid))==1
    assert not db.active_locks()


def test_mcp_round_trip_queue_cancel_and_replay(farm,monkeypatch,mcp_http):
    from sodus import mcp
    from sodus.cli import client,build_parser
    def call(name,**kwargs):
        result=mcp.call_tool("sodus_"+name,kwargs)
        assert not result["isError"],result
        return json.loads(result["content"][0]["text"])
    config.token()
    a,b,*_=farm.dirs
    first=launch(farm,0)
    try:
        assert build_parser().parse_args(["run",farm.tid,"--queue"]).queue
        request=dict(queue=True,request_id="one",task_id=farm.tid,cwd=str(b),route="alias")
        queued=call("run",**request)
        rid=queued["run_id"]
        assert call("run",**request)["run_id"]==rid
        assert queued["status"]=="queued"
        until(lambda:call("run_status",run_id=rid)["scheduling"]["reason"]=="provider:one")
        snapshot=call("queue")
        assert {j["run_id"] for j in snapshot["items"]}=={rid,first}
        assert not any("ticket_json" in j or "worker_pid" in j for j in snapshot["items"])
        assert call("task_context",task_id=farm.tid,run_id=rid)["scheduling"]["phase"]=="waiting"
        assert not call("queue",action="cancel",run_id=first)["cancelled"]
        with monkeypatch.context() as changed:
            changed.setenv("SODUS_ROLE","worker")
            assert mcp.call_tool("sodus_queue",dict(action="cancel",run_id=rid))["isError"]
        assert call("queue",action="cancel",run_id=rid)["cancelled"]
        assert not call("queue",action="cancel",run_id=rid)["cancelled"]
        assert call("run",**request)["status"]=="failed"
        assert call("run_status",run_id=rid)["scheduling"]["phase"]=="cancelled"
        with pytest.raises(RuntimeError,match="400"):
            client.call("POST","/runs",dict(task_id=farm.tid,route="left",queue="false",cwd=str(b)))
    finally:
        (a/"go").touch()
        farm.worker.wait(first,timeout=10,poll=.05)
    assert not (b/"launches").exists()


@pytest.mark.parametrize("case", ["missing_write", "existing_edit", "existing_write", "no_access",
                                  "alternate", "different_output", "irrelevant_shell", "quoted_error"])
def test_permission_outcomes_survive_successful_process_exit(farm, case, mcp_http, capsys):
    from sodus import mcp, recover
    from sodus.cli import client
    work = farm.dirs[0]
    if case.startswith("existing"):
        (work / "result.txt").write_text("stale")
    script = Path(agents.SPECS["left"].command[1])
    script.write_text("""
import json, sys
from pathlib import Path
sys.stdin.read()
def event(**obj):
    print(json.dumps(obj))
event(type="system",subtype="init",session_id="fixture")
def tool(name, ok, number):
    call = dict(type="tool_use",id=str(number),name=name,input={"file_path":"result.txt"})
    event(type="assistant",message={"content":[call]})
    text = f"Permission to use {name} has been denied because Claude Code is running in don't ask mode."
    result = dict(type="tool_result",tool_use_id=str(number),is_error=not ok,content=text)
    event(type="user",message={"content":[result]})
case = """ + repr(case) + """
if case == "no_access":
    tool("ToolSearch", True, 1)
    tool("Read", False, 2)
else:
    tool("Read", True, 1)
    tool("Edit" if case == "existing_edit" else "Write", case == "quoted_error", 2)
    if case in ("alternate", "different_output", "irrelevant_shell"):
        tool("Bash", True, 3)
    if case == "different_output":
        Path("actual.txt").write_text("42")
    elif case in ("quoted_error", "alternate"):
        Path("result.txt").write_text("42")
event(type="result",result="Done")
""", encoding="utf8")
    rid = launch(farm, 0)
    run = farm.worker.wait(rid, timeout=10)
    response = mcp.call_tool("sodus_run_status", {"run_id": rid})
    assert not response["isError"]
    receipt = json.loads(response["content"][0]["text"])
    assert receipt["run_id"] == rid
    assert receipt.get("tool_permission_denials", 0) == (0 if case == "quoted_error" else 1)
    exit_code = client.watch(rid)
    console = capsys.readouterr().out
    if case != "quoted_error":
        assert "宿主拒绝工具权限" in console
        assert "工具权限被拒" in Path(receipt["handoff"]).read_text(encoding="utf8")
    if case in ("missing_write", "no_access", "existing_edit", "existing_write", "irrelevant_shell"):
        assert run["status"] == "failed"
        assert exit_code != 0
        assert "permission" in receipt["error"]
        assert receipt["delivery"] == "failed"
        assert not recover.retry_plan(run)["retry"]
        if case.startswith("existing"):
            assert (work / "result.txt").read_text() == "stale"
        else:
            assert not (work / "result.txt").exists()
    else:
        assert run["status"] == "completed"
        assert exit_code == 0
        output = "actual.txt" if case == "different_output" else "result.txt"
        assert (work / output).read_text() == "42"
        if case != "quoted_error":
            assert receipt["delivery"] == "needs_review"
    warnings = [e for e in db.events_filtered(rid, ("run.warning",))
                if e["payload"].get("reason") == "tool_permission_denied"]
    assert len(warnings) == (0 if case == "quoted_error" else 1)


def test_queue_legacy_daemon_wont_drop_wait_semantics(farm,monkeypatch):
    from sodus.cli import client
    actual=client.call
    def old(method,path,*a,**kw):
        assert path=="/health"
        return dict(capabilities=["request_id"])
    monkeypatch.setattr(client,"call",old)
    with pytest.raises(RuntimeError,match="lacks queue"):
        actual("POST","/runs",dict(queue=True,task_id=farm.tid))


def test_alias_of_same_worker_cannot_self_review(farm, monkeypatch):
    from sodus import policy, coordinator, review
    routes.upsert(routes.Route("left", "left", ("one",), "gpt-example"))
    routes.upsert(routes.Route("alias", "left", ("one",), "claude-example"))
    monkeypatch.setattr(policy, "present_routes", lambda: ["alias"])
    assert coordinator._pick_reviewer("left", 3) is None
    with pytest.raises(ValueError, match="must differ"):
        review.pick_reviewer("left", "alias")


def test_explicit_review_also_gates_immediate_work(farm, monkeypatch):
    from sodus import policy, review
    routes.upsert(routes.Route("left", "left", ("one",), "gpt-test"))
    routes.upsert(routes.Route("right", "right", ("two",), "claude-test"))
    config.config_path().write_text(json.dumps({"routing":{"default":"left"}}))
    monkeypatch.setattr(policy, "present_routes", lambda: ["left", "right"])
    monkeypatch.setattr(review, "run_review",
                        lambda *a, **kw: dict(status="completed", ok=True, verdict="reject"))
    (farm.dirs[0] / "go").touch()
    rid = launch(farm, 0, "left", force_review=True)
    result = farm.worker.wait(rid, timeout=10)
    assert result["status"] == "failed" and "blocking review" in result["error"]


@pytest.mark.parametrize("change", ["none", "before_start", "while_working", "reject"])
def test_restart_restores_pinned_required_review(farm, monkeypatch, change):
    from sodus import policy, review, scheduler
    routes.upsert(routes.Route("left", "left", ("one",), "gpt-test"))
    routes.upsert(routes.Route("right", "right", ("two",), "claude-test"))
    config.config_path().write_text(json.dumps({"routing": {"default": "left"},
                                                "concurrency": {"total": 1}}))
    monkeypatch.setattr(policy, "present_routes", lambda: ["left", "right"])
    monkeypatch.setattr(farm.worker, "kick_queue", lambda: None)
    seen = []
    def review_once(rid, by, **kw):
        seen.append(by)
        assert db.get_run(rid)["status"] == "running"
        assert not db.write_holder(farm.dirs[0])
        return dict(status="completed", ok=True, verdict="reject" if change=="reject" else "accept")
    monkeypatch.setattr(review, "run_review", review_once)
    rid = launch(farm, 0, "left", queue=True, force_review=True)
    assert rid not in farm.worker._plans
    fresh = runner.Runner()
    if change == "before_start":
        routes.upsert(routes.Route("right", "right", ("two",), "claude-different"))
    fresh.kick_queue()
    if change == "while_working":
        until(lambda: (farm.dirs[0] / "launches").exists())
        routes.upsert(routes.Route("right", "right", ("two",), "claude-different"))
    (farm.dirs[0] / "go").touch()
    result = fresh.wait(rid, timeout=12, poll=.03)
    assert result["status"] == ("completed" if change == "none" else "failed")
    assert seen == (["right"] if change in ("none", "reject") else [])
    assert (farm.dirs[0] / "launches").exists() == (change != "before_start")
    assert scheduler.get(rid)["phase"] == "released"
    assert rid not in fresh._plans


def test_auto_queue_uses_original_selection_after_restart(farm, monkeypatch):
    from sodus import coordinator
    monkeypatch.setattr(farm.worker, "kick_queue", lambda: None)
    monkeypatch.setattr(config, "role_defaults", lambda: {"executor": ("left", "test")})
    monkeypatch.setattr(coordinator, "plan", lambda *a, **kw: coordinator.CoordinatorPlan(
        "left", "default", None, "none", 1, "code", assessment={"kind":"code"}))
    rid = launch(farm, 0, "auto", queue=True)
    assert db.get_run(rid)["route"] == "left"
    monkeypatch.setattr(coordinator, "plan", lambda *a, **kw: pytest.fail("re-selected on admission"))
    (farm.dirs[0] / "go").touch()
    fresh = runner.Runner()
    fresh.kick_queue()
    assert fresh.wait(rid, timeout=10, poll=.03)["status"] == "completed"
    assert db.get_run(rid)["provider"] == "one"
    assert (farm.dirs[0] / "launches").read_text().splitlines() == ["started"]


def test_live_slot_blocks_overlapping_writer_even_if_unlocked(farm, monkeypatch):
    from sodus import scheduler
    farm.settings(total=2)
    a, b = farm.dirs[:2]
    monkeypatch.setattr(farm.worker, "kick_queue", lambda: None)
    rid = db.create_run(farm.tid, "left", str(a), lock=True, owner_pid=77777,
                        admission={"harness": "claude", "provider": "one"})["id"]
    scheduler.child(rid, 88888)
    db.update_run(rid, status="stalled")
    db.release_write(rid)
    nested = a / "child"
    nested.mkdir()
    with pytest.raises(db.Busy):
        db.create_run(farm.tid, "right", str(nested), lock=True)
    pending = launch(farm, 0, "right", queue=True)
    assert scheduler.claim() is None
    assert not (a / "launches").exists()
    (b / "go").touch()
    assert farm.worker.wait(launch(farm, 1, "right"), timeout=10)["status"] == "completed"
    monkeypatch.setattr(runner.daemon, "alive", lambda pid: False)
    assert [r["id"] for r in farm.worker.reap_orphans()] == [rid]
    assert scheduler.claim()[0] == pending
    farm.worker._fail(pending, "fixture")


@pytest.mark.skipif(os.name != "nt", reason="Windows inherited lease and stale marker")
def test_windows_lease_distinguishes_unowned_marker_from_live_handle(farm):
    import subprocess
    from sodus import scheduler
    rid = "run-lease-test"
    path = config.HOME / "runs" / rid / "worker.lease"
    path.parent.mkdir(parents=True)
    assert not scheduler.lease_active(rid)
    with scheduler.launch_lease(rid) as inherited:
        assert scheduler.lease_active(rid)
        child = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"],
                                 stdin=subprocess.PIPE, **inherited)
    try:
        # Only the child owns the handle at this point.
        assert child.poll() is None
        assert scheduler.lease_active(rid)
    finally:
        child.stdin.close()
        child.wait(timeout=10)
    assert not scheduler.lease_active(rid)
    path.touch()
    with path.open("rb"):
        assert scheduler.lease_active(rid)
    assert not scheduler.lease_active(rid)
    assert path.is_file()
    path.write_bytes(b"unexpected metadata")
    assert scheduler.lease_active(rid)


def test_owner_recovers_when_killed_child_exits_late(farm, monkeypatch):
    import subprocess
    from sodus import scheduler
    farm.settings(total=1)
    rid = db.create_run(farm.tid, "left", str(farm.dirs[0]), lock=True, owner_pid=os.getpid(),
                        admission={"harness": "claude", "provider": "one"})["id"]
    db.update_run(rid, status="running")
    exited = threading.Event()
    class Late:
        def poll(self):
            return 1 if exited.is_set() else None

        def wait(self, timeout=None):
            if timeout and not exited.is_set():
                raise subprocess.TimeoutExpired("worker", timeout)
            assert exited.wait(5)
            return 1

    farm.worker.procs[rid] = Late()
    monkeypatch.setattr(farm.worker, "_kill_tree", lambda _: None)
    monkeypatch.setattr(scheduler, "lease_active", lambda _: True)
    thread = threading.Thread(target=farm.worker._fail, args=(rid, "test failure"))
    thread.start()
    try:
        until(lambda: db.get_run(rid)["status"] == "stalled")
        assert scheduler.blocker("claude", "two") == "total"
        assert db.write_holder(farm.dirs[0])["run_id"] == rid
    finally:
        exited.set()
        thread.join(5)
    assert not thread.is_alive()
    farm.worker.reap_orphans()
    assert db.get_run(rid)["status"] == "stalled"
    assert db.write_holder(farm.dirs[0])["run_id"] == rid
    monkeypatch.setattr(scheduler, "lease_active", lambda _: False)
    until(lambda: db.get_run(rid)["status"] == "failed")
    assert not db.write_holder(farm.dirs[0]) and not scheduler.blocker("claude", "two")
    assert rid not in farm.worker.procs


@pytest.mark.parametrize("status", ["running", "stalled"])
@pytest.mark.parametrize("sweep", ["reap_orphans", "reconcile"])
def test_stalled_slot_survives_only_while_worker_lives(farm, monkeypatch, sweep, status):
    from sodus import scheduler
    farm.settings(total=1)
    a, b = farm.dirs[:2]
    rid = db.create_run(farm.tid, "left", str(a), lock=True, owner_pid=77777,
                        admission={"harness": "claude", "provider": "one"})["id"]
    scheduler.child(rid, 88888)
    db.update_run(rid, status=status, started_at=time.time() - 5000)
    db.release_write(rid)
    (a / "unrelated.txt").write_text("written after unlock")
    os.utime(a / "unrelated.txt", (time.time()+1, time.time()+1))
    recover = getattr(farm.worker, sweep)
    monkeypatch.setattr(runner.daemon, "alive", lambda pid: pid == 88888)
    assert recover() == []
    assert scheduler.blocker("claude", "two") == "total"
    monkeypatch.setattr(runner.daemon, "alive", lambda pid: False)
    assert [r["id"] for r in recover()] == [rid]
    assert db.get_run(rid)["status"] == "failed"
    assert scheduler.get(rid)["phase"] == "released"
    assert not db.artifacts_for(rid)
    assert not recover()
    (b / "go").touch()
    new_id = launch(farm, 1, route="right")
    assert farm.worker.wait(new_id, timeout=10)["status"] == "completed"
    assert (b / "launches").read_text().splitlines() == ["started"]


def test_interrupted_process_outlives_owner_then_reaps_without_auto_retry(farm,monkeypatch):
    from sodus import scheduler,recover
    a=farm.dirs[0]
    orphan=db.create_run(farm.tid,"left",str(a),lock=True,owner_pid=77777,
                         admission={"harness":"claude","provider":"one"})
    rid=orphan["id"]
    db.update_run(rid,status="running")
    scheduler.child(rid,88888)
    monkeypatch.setattr(runner.daemon,"alive",lambda pid:pid==88888)
    assert not farm.worker.reap_orphans()
    assert db.write_holder(a)["run_id"]==rid and scheduler.get(rid)["phase"]=="active"
    monkeypatch.setattr(runner.daemon,"alive",lambda pid:False)
    assert [r["id"] for r in farm.worker.reap_orphans()]==[rid]
    assert not db.write_holder(a) and scheduler.get(rid)["phase"]=="released"
    assert not recover.retry_plan(db.get_run(rid))["retry"]
    assert not farm.worker.reap_orphans()


@pytest.mark.skipif(os.name != "nt", reason="Windows extended path resolution")
def test_first_worker_creating_profile_parents_keeps_queued_route_identity(farm, monkeypatch):
    import ntpath
    from sodus import capabilities, dispatch

    folder = capabilities.effective_home(agents.get("left"), "one")
    assert not folder.parent.exists()
    initial = dispatch.route_id("left")
    resolve = ntpath._getfinalpathname

    def during_creation(path):
        try:
            return resolve(path)
        except FileNotFoundError:
            if Path(path) == folder and not folder.parent.exists():
                folder.parent.mkdir(parents=True)
            raise

    # Interleave the first worker's mkdir with a second request's path lookup.
    with monkeypatch.context() as patch:
        patch.setattr(ntpath, "_getfinalpathname", during_creation)
        pending = dispatch.route_id("left")
    assert folder.parent.is_dir()
    folder.mkdir()
    assert pending == initial == dispatch.route_id("left")
    assert capabilities.home_id(folder) != capabilities.home_id(folder.with_name("another"))


def test_stale_route_inside_wait_rechecks_budget_and_never_launches(farm,monkeypatch):
    from sodus import budget
    a,b,*_=farm.dirs
    first=launch(farm,0)
    waiting=launch(farm,1,queue=True)
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=True,gated=False))
    monkeypatch.setattr(budget,"blocked_message",lambda info:"daily ceiling")
    (a/"go").touch()
    farm.worker.wait(first,timeout=10,poll=.05)
    row=farm.worker.wait(waiting,timeout=10,poll=.05)
    assert row["status"]=="failed" and "daily ceiling" in row["error"]
    assert not (b/"launches").exists() and not db.active_locks()


def test_switching_provider_cannot_bypass_existing_capacity(farm):
    from sodus import scheduler
    a=launch(farm,0)
    c=launch(farm,2,"right")
    with pytest.raises(scheduler.Full,match="provider:one"):
        scheduler.use_provider(c,"one")
    assert scheduler.get(c)["provider"]=="two"
    assert scheduler.get(a)["provider"]=="one"


def test_scope_isolation_shared_slots_no_foreign_cancellation(farm,monkeypatch):
    from sodus import scheduler
    monkeypatch.setattr(farm.worker,"kick_queue",lambda:None)
    waiting=launch(farm,0,queue=True)
    with monkeypatch.context() as changed:
        changed.setenv("SODUS_WORKSPACE","other")
        assert not scheduler.get(waiting)
        assert not scheduler.cancel(waiting)
        assert scheduler.claim() is None
        assert not scheduler.snapshot()["items"]
    assert scheduler.cancel(waiting)


def test_shared_account_limits_across_harnesses_and_preview_is_stable(farm,monkeypatch):
    from sodus import dispatch,scheduler
    # Two endpoints expose different protocols on the same metered account.
    spec=agents.AgentSpec("sibling","codex",(sys.executable,),(providers.OPENAI,))
    monkeypatch.setitem(agents.SPECS,"sibling",spec)
    providers.upsert(providers.Provider("other-api",providers.OPENAI))
    routes.upsert(routes.Route("sibling","sibling",("other-api",)))
    farm.settings(groups={"shared":{"providers":["one","other-api"],"limit":1}})
    req=dict(candidates=["sibling"])
    before=dispatch.preview(req)["selected"]
    assert not before["capacity_blocker"]
    a=launch(farm,0)
    during=dispatch.preview(req)["selected"]
    assert during["capacity_blocker"]=="group:shared"
    assert before["fingerprint"]==during["fingerprint"]
    with pytest.raises(scheduler.Full,match="group:shared"):
        launch(farm,1,"sibling")
    assert len(db.list_runs())==1


def test_queue_only_accepts_the_same_endpoint_contract(farm,monkeypatch):
    from sodus import scheduler
    monkeypatch.setattr(farm.worker,"kick_queue",lambda:None)
    rid=launch(farm,0,queue=True)
    with db.connect() as c:
        item=c.execute("SELECT ticket_json FROM run_schedule WHERE run_id=?",(rid,)).fetchone()
        c.execute("UPDATE run_schedule SET ticket_json=? WHERE run_id=?",
                  (json.dumps({**json.loads(item[0]),"version":"previous"}),rid))
    other=runner.Runner()
    other.kick_queue()
    row=other.wait(rid,timeout=5,poll=.03)
    assert row["status"]=="failed" and "version" in row["error"]
    assert not (farm.dirs[0]/"launches").exists()
    assert not db.active_locks() and not scheduler.snapshot()["items"]


def test_runtime_failure_before_thread_start_does_not_leak_admission(farm,monkeypatch):
    from sodus import scheduler,lineage
    def refuse(*a,**kw):
        raise RuntimeError("injected lineage failure")
    monkeypatch.setattr(lineage,"attach",refuse)
    with pytest.raises(RuntimeError,match="injected"):
        launch(farm,0)
    assert not db.active_locks()
    assert not scheduler.snapshot()["items"]
    assert not db.live_runs()


def test_stop_active_attempt_never_falls_through_or_retries(farm):
    from sodus import recover
    routes.upsert(routes.Route("two-choices","left",("one","two")))
    a=farm.dirs[0]
    rid=launch(farm,0,"two-choices")
    until(lambda:(a/"launches").exists())
    assert farm.worker.stop(rid)
    (a/"go").touch()
    result=farm.worker.wait(rid,timeout=10,poll=.05)
    assert result["status"]=="failed" and "cancel" in result["error"]
    assert (a/"launches").read_text().splitlines()==["started"]
    assert not recover.retry_plan(result)["retry"]


def test_queued_admission_recovers_finished_writer_debris(farm,monkeypatch):
    from sodus import scheduler
    monkeypatch.setattr(farm.worker,"kick_queue",lambda:None)
    a=farm.dirs[0]
    old=db.create_run(farm.tid,"left",str(a),lock=True,
                      admission={"harness":"claude","provider":"one"})
    db.update_run(old["id"],status="completed",ended_at=time.time())
    rid=launch(farm,0,queue=True)
    admitted=scheduler.claim()
    assert admitted and admitted[0]==rid
    assert db.write_holder(a)["run_id"]==rid
    assert scheduler.get(old["id"])["phase"]=="released"
    db.release_write(rid)
    scheduler.release(rid)
    db.update_run(rid,status="completed",ended_at=time.time())


def test_owner_dies_after_spawn_before_worker_pid_commit(farm):
    """The worker starts via argv. Neither a dead parent nor an empty PID proves exit."""
    import subprocess
    from sodus import scheduler, recover

    root = farm.dirs[0]
    child = root.parent / "unreported.py"
    child.write_text(
        "from pathlib import Path\nimport time,os\n"
        "Path('effect').write_text(str(os.getpid()))\n"
        "limit=time.time()+20\n"
        "while not Path('go').exists() and time.time()<limit: time.sleep(.03)\n",
        encoding="utf8")
    script = """
import os,sys
sys.path.insert(0,sys.argv[1])
from sodus import config,agents,providers,runner,scheduler
from pathlib import Path
config.HOME=Path(sys.argv[2])
config.load_secrets=lambda *a:{}
agents.SPECS['left']=agents.AgentSpec('left','claude',(sys.executable,sys.argv[3]),(providers.ANTHROPIC,))
scheduler.child=lambda rid,pid:os._exit(79)
r=runner.Runner()
row=r.start(sys.argv[4], 'left', cwd=sys.argv[5],verify_run=False)
r.wait(row['id'],timeout=10)
"""
    owner = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(Path(runner.__file__).parents[1]),
                            str(config.HOME), str(child), farm.tid, str(root)],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
                           env=dict(os.environ, SODUS_HOME=str(config.HOME)))
    assert owner.returncode == 79, owner.stderr
    until(lambda:(root/"effect").exists())
    rid = db.write_holder(root)["run_id"]
    try:
        assert not farm.worker.reap_orphans()
        assert not farm.worker.reconcile(0)
        assert db.write_holder(root)["run_id"] == rid
        assert scheduler.get(rid)["phase"] == "active"
        assert scheduler.blocker("claude", "one") == "provider:one"
    finally:
        (root/"go").touch()
    assert until(farm.worker.reap_orphans)[0]["id"] == rid
    assert not db.write_holder(root)
    assert scheduler.get(rid)["phase"] == "released"
    assert not recover.retry_plan(db.get_run(rid))["retry"]
    assert any(a["path"] == str(root/"effect") for a in db.artifacts_for(rid))
    assert not farm.worker.reap_orphans()


@pytest.mark.skipif(os.name == "nt", reason="POSIX process group signal contract")
def test_stop_reaches_the_command_launched_by_a_worker(farm):
    root = farm.dirs[0]
    helper = root.parent / "grandchild.py"
    helper.write_text(
        "from pathlib import Path\nimport time,signal,sys\n"
        "def end(*a):\n    Path('stopped').touch()\n    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM,end)\n"
        "Path('ready').touch()\n"
        "time.sleep(15)\n")
    (root.parent / "worker.py").write_text(
        "import sys,subprocess\nsys.stdin.read()\n"
        f"subprocess.run([sys.executable,{str(helper)!r}],timeout=20)\n")
    rid = launch(farm,0)
    until(lambda:(root/"ready").exists())
    assert farm.worker.stop(rid)
    until(lambda:(root/"stopped").exists(), seconds=5)
    assert farm.worker.wait(rid,timeout=10)["status"] == "failed"
    assert not db.write_holder(root)

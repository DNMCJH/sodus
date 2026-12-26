"""Scheduling is deterministic and explicit. No chargeable fallback is implicit."""
import json
from pathlib import Path

import pytest

from sodus import agents, budget, config, db, mcp, providers, routes, runner
from sodus.cli import client


@pytest.fixture
def ready(tmp_path,monkeypatch,mcp_http):
    monkeypatch.setattr(config,"HOME",tmp_path/"state")
    monkeypatch.setenv("SODUS_WORKSPACE","dispatch-test")
    for name in ("SODUS_DEPTH","SODUS_ROLE","CODEX_HOME"):
        monkeypatch.delenv(name,raising=False)
    config.token()
    monkeypatch.setattr(config,"load_secrets",lambda:{"DEEPSEEK_API_KEY":"placeholder",
                                                     "RELAY_API_KEY":"placeholder","MINIMAX_API_KEY":"placeholder"})
    monkeypatch.setattr(agents,"unavailable",lambda spec:[])
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=False,gated=False))
    def write(**options):
        policy=dict(billing={"native-codex":"subscription","deepseek":"api","relay":"relay","minimax":"api"},
                    included_available=["native-codex"], usage={"native-codex":"background"})
        config.config_path().write_text(json.dumps(dict(harnesses={"codex":{"native":True}},
                                                       routing={**policy,**options})))
    write()
    return write


def call(name, **params):
    r=mcp.call_tool("sodus_"+name,params)
    assert not r["isError"],r
    return json.loads(r["content"][0]["text"])


def test_preview_tracks_confirmed_subscription_and_eligibility_without_spend(ready,monkeypatch):
    monkeypatch.setattr(runner.RUNNER,"start",lambda **kw:pytest.fail("preview dispatched"))
    candidates=["dsh","claude","native-codex"]
    result=call("dispatch_preview",candidates=candidates)
    assert result["selected"]["route"]=="native-codex"
    assert result["selected"]["harness"]=="codex"
    assert result["selected"]["included"] is True
    assert result["selected"]["billing"]=="subscription"
    assert "placeholder" not in str(result)
    ready(included_available=[])
    assert call("dispatch_preview",candidates=candidates)["selected"]["route"]=="dsh"
    ready(included_available=[],included_only=True)
    denied=call("dispatch_preview",candidates=candidates)
    assert denied["selected"] is None
    assert all("billing_policy" in x["reasons"] for x in denied["options"])
    assert not db.list_tasks() and not db.list_runs()


def test_model_and_harness_can_narrow_candidates_without_guessing(ready,monkeypatch):
    names=["missing","dsh","claude","codex","native-codex"]
    model=providers.get("minimax").model
    result=call("dispatch_preview",candidates=names,harness="claude",model=model)
    assert result["selected"]["provider"]=="minimax"
    assert result["selected"]["model"]==model
    assert result["options"][0]["reasons"]==["unknown_route"]
    assert call("dispatch_preview",candidates=["dsh"],model="deepseek-flash")["selected"] is None
    monkeypatch.setattr(budget,"check",lambda **kw:dict(over=True,gated=True))
    assert call("dispatch_preview",candidates=names)["selected"] is None


def test_run_pins_preview_rejects_drift_and_replays_without_second_start(ready,monkeypatch,tmp_path):
    seen=[]
    tid=db.create_task("review")["id"]
    real = runner.RUNNER.start
    monkeypatch.setattr(runner.RUNNER,"_execute",lambda *args:None)
    def start(**kw):
        seen.append(kw)
        return real(**kw)
    monkeypatch.setattr(runner.RUNNER,"start",start)
    req=dict(candidates=["dsh","native-codex"])
    choice=call("dispatch_preview",**req)["selected"]
    fields=dict(task_id=tid,cwd=str(tmp_path),dispatch={**req,"expected":choice["fingerprint"]},request_id="run-once")
    row=call("run",**fields)
    assert seen[0]["route_name"]==seen[0]["provider"]=="native-codex"
    ready(allowed_providers=["deepseek"])
    assert call("run",**fields)["run_id"]==row["run_id"]
    with pytest.raises(RuntimeError,match="dispatch_changed"):
        client.call("POST","/runs",dict(fields,request_id="drift"))
    assert len(seen)==1
    assert call("task_context",task_id=tid)["dispatch"]["selected"]["fingerprint"]==choice["fingerprint"]


@pytest.mark.parametrize("case", [{"candidates":[]},{"candidates":["auto"]},{"candidates":["dsh"],"typo":True},
    {"candidates":["not-installed"]},{"candidates":["dsh"],"billing":["subscription"]}])
def test_invalid_or_blocked_dispatch_never_uses_default(ready, case, monkeypatch):
    seen=[]
    monkeypatch.setattr(runner.RUNNER,"start",lambda **kw:seen.append(kw) or {"id":"unexpected"})
    tid=db.create_task("test")["id"]
    with pytest.raises(RuntimeError,match="400"):
        client.call("POST","/runs",dict(task_id=tid,dispatch=case))
    assert not seen


def test_required_review_keeps_pinned_dispatch(ready):
    from sodus import dispatch
    body, selection = dispatch.bind({"dispatch":{"candidates":["dsh"]}, "force_review": True})
    assert body["route"] == selection["selected"]["route"] == "dsh"
    assert body["force_review"] is True


def test_mixed_route_and_dispatch_refused(ready):
    for field in ("route","agent","provider","continue_run","session_id","profile","model"):
        with pytest.raises(RuntimeError,match="400.*dispatch"):
            client.call("POST","/runs",dict(dispatch={"candidates":["dsh"]},**{field:"other"}))


def test_dispatch_on_legacy_daemon_fails_closed(ready,monkeypatch):
    sent=[]
    actual=client.call
    def guarded(method,path,*a,**kw):
        sent.append(path)
        return {"capabilities":[]} if path=="/health" else actual(method,path,*a,**kw)
    monkeypatch.setattr(client,"call",guarded)
    with pytest.raises(RuntimeError,match="daemon lacks dispatch"):
        actual("POST","/runs",dict(dispatch={"candidates":["dsh"]}))
    assert sent==["/health"]


def test_cli_preview_and_run_share_the_same_dispatch_request(ready, tmp_path, monkeypatch, capsys):
    from sodus.cli import build_parser
    from sodus.cli.commands import tasks
    parser=build_parser()
    args=parser.parse_args(["debug","dispatch","dsh","native-codex","--harness","codex"])
    assert args.func(args)==0
    selected=json.loads(capsys.readouterr().out)["selected"]
    sent=[]
    monkeypatch.setattr(tasks,"call",lambda method,path,data:sent.append(data) or {"id":"one"})
    monkeypatch.setattr(tasks,"watch",lambda rid:0)
    args=parser.parse_args(["run","task-1","--candidate","dsh","--candidate","native-codex",
                            "--harness","codex","--expect-dispatch",selected["fingerprint"]])
    assert args.func(args)==0
    assert sent[0]["dispatch"]==dict(candidates=["dsh","native-codex"],harness="codex",
                                    expected=selected["fingerprint"])
    args=parser.parse_args(["run","task-1","--harness","codex"])
    with pytest.raises(ValueError):
        args.func(args)
    assert len(sent)==1


def test_provider_edit_between_preview_and_launch_blocks_execution(ready,monkeypatch,tmp_path):
    from dataclasses import replace
    import sys
    providers.path().write_text("{}")  # existing managed provider table
    real = agents.get("codex")
    script = tmp_path/"echo.py"
    script.write_text("from pathlib import Path\nPath('unexpected').touch()\n")
    monkeypatch.setitem(agents.SPECS,"codex", replace(real,command=(sys.executable,str(script))))
    task=db.create_task("run")
    previous=runner.RUNNER._execute_inner
    def swap(*a,**kw):
        providers.upsert(replace(providers.get("relay-openai"),base_url="https://different.invalid"))
        return previous(*a,**kw)
    monkeypatch.setattr(runner.RUNNER,"_execute_inner",swap)
    data=call("run",task_id=task["id"],cwd=str(tmp_path),request_id="guard",
              dispatch={"candidates":["codex"]})
    row=runner.RUNNER.wait(data["run_id"],timeout=8,poll=.05)
    assert row["status"]=="failed" and "dispatch_changed" in row["error"]
    assert not (tmp_path/"unexpected").exists()
    assert call("task_context",task_id=task["id"])["dispatch"]["selected"]["provider"]=="relay-openai"



def set_access(level, root, routes=("native-codex",), billing=("subscription",)):
    data = config.load_config()
    if level is None:
        data.pop("automation", None)
    else:
        data["automation"] = dict(level=level, roots=[str(root)], routes=list(routes), billing=list(billing))
    config.config_path().write_text(json.dumps(data))


def test_authorized_level_replay_and_denials_share_one_scope(ready, tmp_path, monkeypatch):
    job = tmp_path/"approved"
    job.mkdir()
    tid = db.create_task("check one thing")["id"]
    chosen = call("dispatch_preview", candidates=["native-codex"])["selected"]
    body = dict(task_id=tid,cwd=str(job),request_id="once",
                dispatch={"candidates":["native-codex"],"expected":chosen["fingerprint"]})
    starts = []
    def start(**kw):
        starts.append(kw)
        return db.create_run(kw["task_id"], "native-codex", str(job), rid=kw["reserved_id"])
    monkeypatch.setattr(runner.RUNNER,"start",start)
    for level in (0,1):
        set_access(level, job)
        assert call("task_context",task_id=tid)["delivery"]=="open"
        assert mcp.call_tool("sodus_run",body)["isError"]
        with pytest.raises(RuntimeError,match="automation"):
            client.call("POST","/runs",body)
    set_access(2,job)
    for extra in (dict(cwd=str(tmp_path)),dict(dispatch={"candidates":["native-codex"]}),
                  dict(request_id=""),dict(route="auto",dispatch=None),dict(allow_expensive=True)):
        with pytest.raises(RuntimeError):
            client.call("POST","/runs",{**body,**extra})
    assert not starts
    for key in ("SODUS_ROLE","SODUS_DEPTH"):
        with monkeypatch.context() as patch:
            patch.setenv(key,"worker" if key=="SODUS_ROLE" else "1")
            assert mcp.call_tool("sodus_run",body)["isError"]
    assert call("run",**body)["run_id"]==call("run",**body)["run_id"]
    assert len(starts)==1 and db.count_runs()==1


def test_automation_never_falls_back_to_unapproved_billing(ready,tmp_path,monkeypatch):
    ready(included_available=[])
    tid=db.create_task("no surprise")["id"]
    seen = []
    monkeypatch.setattr(runner.RUNNER,"start",lambda **kw: seen.append(kw) or {"id":"unexpected"})
    for route,billing in (("dsh",["subscription"]),("native-codex",["subscription"])):
        set_access(2,tmp_path,[route],billing)
        selection=call("dispatch_preview",candidates=[route])["selected"]
        assert mcp.call_tool("sodus_run",dict(task_id=tid,cwd=str(tmp_path),request_id=route,
            dispatch=dict(candidates=[route],expected=selection["fingerprint"])))["isError"]
    assert not seen and db.count_runs()==0


def test_live_tool_change_and_rollback_do_not_repeat_notifications(ready,tmp_path):
    import io
    def messages():
        for i, (level,method) in enumerate([(1,"initialize"), (1,"notifications/initialized"),
                (1,"tools/list"),(2,"ping"),(2,"ping"),(2,"tools/list"),(1,"ping"),(1,"tools/list")]):
            set_access(level,tmp_path)
            msg=dict(jsonrpc="2.0",method=method,params={})
            if method!="notifications/initialized":
                msg["id"]=i
            yield (json.dumps(msg)+"\n").encode()
    output=io.BytesIO()
    mcp.serve(stdin=messages(),stdout=output)
    frames=[json.loads(line) for line in output.getvalue().splitlines()]
    assert frames[0]["result"]["capabilities"]["tools"]["listChanged"] is True
    assert len([item for item in frames if item.get("method")=="notifications/tools/list_changed"])==2
    visible=[{t["name"] for t in frame["result"]["tools"]} for frame in frames if "tools" in frame.get("result",{})]
    assert ["sodus_run" in names for names in visible]==[False, True, False]
    assert all("sodus_context" in names for names in visible)
    assert not db.count_runs()



def test_connection_receipts_expire_and_never_assume_host_consent(ready,tmp_path):
    import io,time
    def packets():
        for i,text in enumerate([None,None,"changed","changed","reverted",None]):
            data=config.load_config()
            data["notices"]=[
                dict(id="release",message=text,expires_at=time.time()+100) if text else {},
                dict(id="old",message="do-not-send",expires_at=1)]
            config.config_path().write_text(json.dumps(data))
            method=["initialize","tools/list"][i] if i<2 else "tools/call"
            args={} if i<2 else dict(name="sodus_context",arguments={"all":True})
            yield (json.dumps(dict(jsonrpc="2.0",id=i,method=method,params=args))+"\n").encode()
    stdout=io.BytesIO()
    mcp.serve(stdin=packets(),stdout=stdout)
    rows=[json.loads(line)["result"] for line in stdout.getvalue().splitlines()][2:]
    payloads=[json.loads(r["content"][0]["text"]) for r in rows]
    assert [[i["message"] for i in r["connection"]["notices"]] for r in payloads]==[
        ["changed"],[],["reverted"],[]]
    assert payloads[0]["connection"]["list_sent"] and not payloads[0]["client"]["host_tools_observed"]
    assert "sodus_context" in payloads[1]["connection"]["used"]
    assert "do-not-send" not in str(payloads)



def test_compare_routes_is_read_only_and_preserves_exact_selection(ready,monkeypatch):
    from sodus import decision
    monkeypatch.setattr(decision,"available",lambda: pytest.fail("preview must use rules only"))
    req=dict(candidates=["dsh","native-codex"],compare="fix one spelling error")
    view=call("dispatch_preview",**req)
    assert view["selected"]["route"]=="native-codex"
    ready(priority={"dsh":1})
    assert call("dispatch_preview", **req)["selected"]["route"]=="dsh"
    assert view["comparison"]["explicit"]["route"]=="dsh"
    assert view["comparison"]["candidates"]["route"]=="native-codex"
    assert not (view["comparison"]["auto"].get("route") or "").startswith("native-")
    assert "credential" not in str(view) and db.count_runs()==0
    assert mcp.call_tool("sodus_run",{"task_id":"missing","dispatch":req})["isError"]



def test_auto_never_substitutes_unapproved_metered_route_for_native_default(ready, monkeypatch):
    from sodus import routing
    ready(default="native-codex")
    monkeypatch.setattr(routes,"ready",lambda name:name in ("dsh","native-codex"))
    assert routing.ready_route({"route":"dsh"}) == ""
    result=call("dispatch_preview",candidates=["native-codex"],compare="examine file")
    assert result["comparison"]["auto"]["route"] is None
    with pytest.raises(ValueError, match="authorized"):
        routing.decide({"goal":"test"},"auto")
    ready(default="native-codex",allowed_providers=["deepseek"])
    assert routing.ready_route({"route":"dsh"}) == "dsh"


def test_l2_grant_revoked_before_admission_blocks_queued_dispatch(ready, tmp_path, monkeypatch):
    from sodus import scheduler
    set_access(2,tmp_path)
    monkeypatch.setattr(runner.RUNNER, "kick_queue", lambda: None)
    tid=db.create_task("queued")["id"]
    choice=call("dispatch_preview",candidates=["native-codex"])["selected"]
    reply=call("run",task_id=tid,cwd=str(tmp_path),queue=True,request_id="queue",
               dispatch=dict(candidates=["native-codex"], expected=choice["fingerprint"]))
    set_access(1,tmp_path)
    monkeypatch.setattr(runner.RUNNER, "_execute", lambda *args: None)
    rid,ticket=scheduler.claim()
    assert rid==reply['run_id']
    with pytest.raises(ValueError,match="automation"):
        runner.RUNNER._launch_waiter(rid,ticket)


def test_l2_legacy_clients_cannot_dispatch_via_an_unpinned_request(ready,tmp_path):
    set_access(2,tmp_path)
    with pytest.raises(RuntimeError,match="automation"):
        client.call("POST","/ask",{"text":"stop","request_id":"xx"})
    with pytest.raises(RuntimeError,match="recursion_denied"):
        client.call("POST","/runs",{},headers={"X-Sodus-Depth":"1"})
    for level in [0,1,2,3,None]:
        set_access(level,tmp_path)
        view=call("context",all=True)
        assert view['runtime']['automation']['level']==level
    assert db.count_runs()==0

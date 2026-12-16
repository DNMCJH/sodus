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
                    included_available=["native-codex"])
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

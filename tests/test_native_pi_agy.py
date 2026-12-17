"""Native Pi and Antigravity contracts. No credentials, live endpoints or installed CLIs required."""
import json
import os
from pathlib import Path
import sys
import threading
from dataclasses import replace

import pytest

from sodus import adapters, agents, capabilities, config, db, dispatch, providers, routes, runner
from sodus.cli import main
from sodus.cli import client


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path/"state")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("SODUS_WORKSPACE","test-native")
    for k in ("PI_CODING_AGENT_DIR","SODUS_DEPTH","SODUS_ROLE","GOOGLE_API_KEY","GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    config.HOME.mkdir()
    def save(pi=None, agy=None, **routing):
        data = dict(harnesses={
            "pi": dict(native=True, model=pi), "agy": dict(native=True, model=agy)
        }, routing=routing)
        config.config_path().write_text(json.dumps(data))
    return save


def parse(vendor, **event):
    return adapters.parse(vendor,json.dumps(event))


@pytest.mark.parametrize("vendor",["pi","agy"])
def test_unselected_model_is_not_an_implicit_paid_default(local,vendor,monkeypatch,tmp_path):
    name = "native-"+vendor
    assert routes.resolve(name) is None
    local()
    monkeypatch.setattr(agents, "unavailable", lambda spec: [])
    assert name not in routes.load()
    row=capabilities.describe(name)["routes"][0]
    assert row["installed"] and row["model"] is None and row["model_required"]
    assert row["capabilities"]["input_kinds"]==["text"]
    assert row["capabilities"]["resume"] and not row["capabilities"]["fork"]
    decision=dispatch.preview(dict(candidates=[name]))
    assert decision["selected"] is None
    assert "model_not_selected" in decision["options"][0]["reasons"]
    assert not routes.ready(name)
    task=db.create_task("standby")
    with pytest.raises((ValueError,RuntimeError),match="model"):
        runner.RUNNER.start(task["id"],name,cwd=str(tmp_path))
    assert not db.list_runs()


@pytest.mark.parametrize("vendor,model,session_flag,effort_flag",[
    ("pi","fixture/private-sim","--session","--thinking"),
    ("agy","test-model","--conversation","--effort")])
def test_explicit_model_session_and_permissions(local,vendor,model,session_flag,effort_flag,monkeypatch):
    local("fixture/private-sim","test-model",billing={"native-pi":"local","native-agy":"subscription"})
    monkeypatch.setattr(agents.shutil,"which",lambda path:None)
    name="native-"+vendor
    spec=agents.get(name)
    provider=providers.get(name)
    assert routes.resolve(name).model==model
    env=agents.build_env(spec,provider,{"OPENAI_API_KEY":"unsafe","RELAY_API_KEY":"unsafe","GEMINI_API_KEY":"unsafe"})
    assert "unsafe" not in env.values() and env["SODUS_ROLE"]=="worker"
    sid="12345678-aaaa-bbbb-cccc-0123456789ab"
    cmd=agents.argv(spec,provider,model=model,session_id=sid,effort="high",prompt="secret",readonly=True)
    assert cmd[cmd.index("--model")+1]==model and cmd[cmd.index(session_flag)+1]==sid
    assert cmd[cmd.index(effort_flag)+1]=="high" and "secret" not in cmd
    assert "--continue" not in cmd and "--session-id" not in cmd and "--dangerously-skip-permissions" not in cmd
    if vendor=="pi":
        assert "--no-mcp" in cmd and "--no-extensions" in cmd
        assert env["PI_CODING_AGENT_DIR"]==str(Path.home()/".pi/agent")
    else:
        assert "--sandbox" in cmd and "plan" in cmd and "--input-format" in cmd
    with pytest.raises(ValueError):
        agents.argv(spec,provider,model=model,session_id="../unsafe")
    with pytest.raises(ValueError):
        agents.argv(spec,provider,model=model,session_id=sid,session_mode="fork")


def test_unsupported_attachments_are_rejected_before_dispatch(local,monkeypatch,mcp_http):
    local("fixture/private-sim","test-model",billing={"native-pi":"local","native-agy":"relay"})
    monkeypatch.setattr(agents,"unavailable",lambda spec:[])
    req=dict(candidates=["native-agy","native-pi"],billing=["local"])
    assert dispatch.preview(req)["selected"]["route"]=="native-pi"
    preview=dispatch.preview(dict(req,input_kinds=["text","video"]))
    assert not preview["selected"]
    assert all("unsupported_input" in x["reasons"] for x in preview["options"])
    monkeypatch.setattr(runner.RUNNER,"start",lambda **kw:pytest.fail("lost attachment"))
    config.token()
    for key in ("attachments","media","files","input_kinds"):
        with pytest.raises(RuntimeError,match="400.*unsupported"):
            client.call("POST","/runs",{"task_id":"t","route":"native-pi",key:["test.mp4"]})


@pytest.mark.parametrize("host,relative", [("pi",".pi/agent/mcp.json"),("agy",".gemini/config/mcp_config.json")])
def test_mcp_add_check_remove_preserve_peer(local,host,relative,tmp_path):
    path=tmp_path/relative
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"mcpServers":{"existing":{"command":"untouched"}}}))
    cmd=["mcp","install","--host",host]
    assert main(cmd)==0
    first=path.read_bytes()
    assert main(cmd+["--check"])==0 and main(cmd)==0 and first==path.read_bytes()
    entry=json.loads(first)["mcpServers"]["sodus"]
    assert entry["args"]==["-m","sodus","mcp"] and entry["command"]
    assert main(cmd+["--uninstall"])==0
    assert json.loads(path.read_bytes())["mcpServers"]=={"existing":{"command":"untouched"}}


def test_pi_events_count_only_final_assistant_response():
    assert parse("pi",type="message_update",usage={"input":500})==[]
    assert parse("pi",type="agent_end",messages=[{"content":"duplicate"}])==[]
    assert parse("pi",type="message_end",message=dict(role="user",content="private"))==[]
    events=parse("pi",type="message_end",message=dict(role="assistant",model="m",provider="p",stopReason="stop",
        content=[dict(type="text",text="answer"),dict(type="thinking",thinking="private")],
        usage=dict(input=53,output=3,cacheRead=22,cacheWrite=4,reasoning=2,cost=dict(total=0))))
    usage,=[e for e in events if e["type"]=="usage"]
    assert (usage["input_tokens"],usage["output_tokens"],usage["cache_read"],usage["cache_write"])==(53,3,22,4)
    assert not usage.get("cost") and "private" not in str(events)
    assert [e["text"] for e in events if e["type"]=="message"]==["answer"]
    assert parse("pi",type="tool_execution_start",toolName="read",toolCallId="t")[0]["name"]=="read"
    assert parse("pi",type="tool_execution_end",toolCallId="t",isError=True)[0]["ok"] is False


def test_agy_cumulative_usage_and_tool_evidence():
    assert parse("agy",event="step_update",step_update=dict(step_type="checkpoint",usage={"input_tokens":99}))==[]
    tool=parse("agy",event="step_update",step_update=dict(step_type="tool",state="DONE",tool_name="read",
        step_index=2,tool_info={"parameters":{"key":"private"},"output":"private"}))
    assert [e["type"] for e in tool]==["tool_call","tool_result"] and "private" not in str(tool)
    result=parse("agy",event="result",result=dict(status="SUCCESS",response="answer",conversation_id="sid",
        usage=dict(input_tokens=10415,output_tokens=657,thinking_tokens=616,cache_read_tokens=8113)))
    usage,=[e for e in result if e["type"]=="usage"]
    assert (usage["input_tokens"],usage["cache_read"],usage["output_tokens"])==(2302,8113,657)
    assert not any(e["type"]=="error" for e in result)
    fail=parse("agy",event="result",result=dict(status="ERROR",error="auth required"))
    assert any(e["type"]=="error" for e in fail)


@pytest.mark.parametrize("vendor",["pi","agy"])
@pytest.mark.parametrize("case",["ok","no_final","no_session","wrong_session","error","missing_auth"])
def test_subprocess_protocol(local,monkeypatch,tmp_path,vendor,case):
    local("fixture/model","example")
    sid="00000000-1111-2222-3333-444444444444"
    name="native-"+vendor
    work=tmp_path/"project"
    work.mkdir()
    script=tmp_path/"adapter.py"
    script.write_text(
        "import sys,json\n"
        f"vendor={vendor!r};case={case!r};sid={sid!r}\n"
        "if 'login' in sys.argv: sys.exit(1 if case=='missing_auth' else 0)\n"
        "if case=='missing_auth': open('wrong-launch','w').close();sys.exit(0)\n"
        "text=sys.stdin.read()\n"
        "assert sid in sys.argv\n"
        "if vendor=='agy':\n"
        "    assert len(text.splitlines())==1\n"
        "    text=json.loads(text)['message']['content']\n"
        "assert text.strip()=='sample\\nsecond line'\n"
        "if case=='wrong_session':sid='99999999-1111-2222-3333-444444444444'\n"
        "if case=='no_session':sid=''\n"
        "def emit(**kw): print(json.dumps(kw))\n"
        "if vendor=='pi':\n"
        "    emit(type='session',id=sid)\n"
        "    emit(type='message_end',message=dict(role='assistant',model='model',provider='fixture',"
        "stopReason='error' if case=='error' else 'stop',content=[dict(type='text',text='done')],"
        "usage=dict(input=53,cacheRead=22,output=3)))\n"
        "    if case!='no_final':emit(type='agent_settled',aborted=False)\n"
        "else:\n"
        "    emit(event='init',conversation_id=sid,init=dict(tools=['abc']))\n"
        "    if case!='no_final':emit(event='result',result=dict(conversation_id=sid,response='done',"
        "status='ERROR' if case=='error' else 'SUCCESS',usage=dict(input_tokens=75,cache_read_tokens=22,output_tokens=3)))\n",
        encoding="utf8")
    get=agents.get
    spec=get(name)
    fake=replace(spec,command=(sys.executable,str(script),*spec.command[1:]))
    monkeypatch.setattr(agents,"get",lambda n:fake if n==name else get(n))
    task=db.create_task("test")
    run=runner.Runner()
    # wait() observes the terminal run before the episode and event writes finish.
    # Keep this fixture's HOME in place through the last background write.
    finished = threading.Event()
    execute = run._execute

    def tracked(*args, **kwargs):
        try:
            return execute(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(run, "_execute", tracked)
    row=run.start(task["id"],name,cwd=str(work),session_id=sid,note="sample\nsecond line",verify_run=False)
    try:
        out=run.wait(row["id"],timeout=15,poll=.04)
    finally:
        assert finished.wait(timeout=10), "native worker did not finish cleanup"
    assert out["status"]==("completed" if case=="ok" else "failed"),out.get("error")
    if case=="missing_auth" and vendor=="agy":
        assert not (work/"wrong-launch").exists()
    if case=="ok":
        usage=json.loads(out["usage_json"])
        assert (usage["input_tokens"],usage["output_tokens"],usage["cache_read"])==(53,3,22)
        attempt=usage["attempts"][0]
        assert attempt["continuation"]=="resumed"
        if vendor=="pi":
            assert attempt["reported_model"]=="fixture/model" and attempt["model_status"]=="matched"
        else:
            assert attempt["receipt"]["tools"]==1 and not attempt["reported_model"]
        assert usage.get("cost") is None
    assert not db.write_holder(str(work))


@pytest.mark.parametrize("vendor,model,relative", [
    ("pi","my-local/demo",".pi/agent/models.json"),
    ("agy","my-model",".gemini/antigravity-cli/settings.json")])
def test_profile_switch_invalidates_preview_without_exporting_secrets(local,monkeypatch,tmp_path,vendor,model,relative):
    name="native-"+vendor
    local(**{vendor:model},billing={name:"local"})
    monkeypatch.setattr(agents,"unavailable",lambda spec:[])
    path=tmp_path/relative
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text('{"provider":"private-one","apiKey":"never-export"}')
    req=dict(candidates=[name],billing=["local"])
    preview=dispatch.preview(req)
    key=preview["selected"]["fingerprint"]
    assert "never-export" not in str(preview) and "private-one" not in str(preview)
    path.write_text('{"provider":"remote-switch","apiKey":"different"}')
    with pytest.raises(ValueError,match="dispatch_changed"):
        dispatch.bind(dict(dispatch={**req,"expected":key}))


def test_unsupported_input_not_silently_dropped_by_task_api(local,mcp_http):
    local()
    config.token()
    with pytest.raises(RuntimeError,match="400.*unsupported"):
        client.call("POST","/tasks",dict(request_id="one",goal="review",attachments=["file.png"]))
    assert not db.list_tasks()


def test_nested_mcp_host_keeps_other_environment_private(local,monkeypatch):
    local("my-cache/local","demo")
    for key in ("OPENAI_API_KEY","ANTHROPIC_API_KEY","GEMINI_API_KEY","DEEPSEEK_API_KEY","GOOGLE_API_KEY"):
        monkeypatch.setenv(key,"never-forward")
    for vendor in ("pi","agy"):
        name="native-"+vendor
        env=agents.build_env(agents.get(name),providers.get(name),{})
        assert "never-forward" not in env.values()
        assert env["SODUS_DEPTH"]=="1"


def test_plan_mode_does_not_enable_native_pi_or_agy_from_alias(local,monkeypatch):
    local("fixture/only","demo")
    monkeypatch.setattr(agents,"unavailable",lambda spec:[])
    for vendor in ("pi","agy"):
        name="native-"+vendor
        with pytest.raises(ValueError,match="model"):
            agents.argv(agents.get(name),providers.get(name),model="different/model")
    with pytest.raises(ValueError):
        agents.argv(agents.get("native-pi"),providers.get("native-pi"),effort="high & echo")

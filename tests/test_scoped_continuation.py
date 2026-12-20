"""A user who enabled scoped work should be able to continue the same task."""
import json
from dataclasses import replace
import sys

import pytest

from sodus import agents, config, db, mcp, onboarding, providers, routes, runner
from sodus.cli import client


@pytest.fixture
def project(tmp_path, monkeypatch, mcp_http):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    monkeypatch.setenv("SODUS_WORKSPACE","scoped")
    monkeypatch.setenv("CODEX_HOME",str(tmp_path/"client"))
    monkeypatch.setenv("DSH_HOME",str(tmp_path/"dsh"))
    monkeypatch.setattr(config,"load_secrets", lambda *a: {})
    monkeypatch.setattr(onboarding,"detected",lambda name: True)
    for key in ("SODUS_ROLE","SODUS_DEPTH"):
        monkeypatch.delenv(key, raising=False)
    repo = tmp_path / "demo"
    repo.mkdir()
    return repo


@pytest.mark.parametrize("billing", ["local","subscription"])
def test_api_key_worker_cannot_be_enabled_as_included(project,billing):
    assert "DEEPSEEK_API_KEY" == providers._builtin()["deepseek"].key_secret
    with pytest.raises(ValueError,match="API"):
        onboarding.configure("dsh",workspace=str(project),billing=billing,
                             background=True,included=billing=="subscription")


def test_only_pinned_continuation_reuses_original_identity_under_l2(project, monkeypatch):
    opts = dict(workspace=str(project),billing="subscription",background=True,included=True)
    preview = onboarding.configure("codex",**opts)
    onboarding.configure("codex",apply=preview["token"],**opts)
    script = project.parent / "local.py"
    script.write_text(
        "import sys,json\nfrom pathlib import Path\n"
        "if '--version' in sys.argv: print('1.0');sys.exit()\n"
        "text=sys.stdin.read()\n"
        "with Path('called').open('a') as f:f.write('R' if 'resume' in sys.argv and 's-test' in sys.argv else 'N')\n"
        "print(json.dumps({'type':'thread.started','thread_id':'s-test'}))\n"
        "print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'ok'}}))\n"
        "print(json.dumps({'type':'turn.completed','usage':{'input_tokens':7,'output_tokens':2}}))\n")
    name="native-codex"
    monkeypatch.setitem(agents.SPECS,name,replace(agents.get(name),command=(sys.executable,str(script),"exec","--json")))
    monkeypatch.setattr(agents,"check_chatgpt",lambda env:None)
    tid = db.create_task("Verify fixture")["id"]
    def request(key, **extra):
        spec={"candidates":[name]}
        pin = client.call("POST","/dispatch/preview",spec)["selected"]
        return dict(task_id=tid, request_id=key, cwd=str(project),dispatch={**spec,"expected":pin["fingerprint"]},**extra)
    first=client.call("POST","/runs", request("first"))
    assert runner.RUNNER.wait(first["id"],timeout=15,poll=.04)["status"]=="completed"
    follow=request("second",continue_run=first["id"],session_mode="resume",note="Check again")
    reply=mcp.call_tool("sodus_run", dict(follow))
    assert not reply["isError"], reply
    rid=json.loads(reply["content"][0]["text"])["run_id"]
    done=runner.RUNNER.wait(rid,timeout=15,poll=.04)
    assert done["status"]=="completed", done["error"]
    assert json.loads(done["session_ref_json"])["continuation"]=="resumed"
    assert client.call("POST","/runs",dict(follow,route=""))["id"]==rid
    assert (project/"called").read_text()=="NR"
    with pytest.raises(RuntimeError):
        client.call("POST","/runs",dict(follow,request_id="bad",session_id="other"))
    config_data=config.load_config()
    config_data["routing"]["usage"][name]="manual"
    config.config_path().write_text(json.dumps(config_data))
    with pytest.raises(RuntimeError):
        client.call("POST","/runs",request("revoked",continue_run=rid))
    assert db.count_runs()==2

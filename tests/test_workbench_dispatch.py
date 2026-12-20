"""End-to-end scoped first run from the private operator window."""
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from sodus import agents, config, db, handoff, onboarding, runner, workbench


@pytest.fixture
def example(tmp_path, monkeypatch, mcp_http):
    home=tmp_path/"settings"
    host=tmp_path/"host"
    repo=tmp_path/"project"
    repo.mkdir()
    host.mkdir()
    monkeypatch.setattr(config,"HOME",home)
    monkeypatch.setenv("SODUS_WORKSPACE","window")
    monkeypatch.setenv("CODEX_HOME",str(host))
    monkeypatch.delenv("SODUS_ROLE",raising=False)
    monkeypatch.delenv("SODUS_DEPTH",raising=False)
    monkeypatch.setattr(config,"load_secrets",lambda *a:{})
    monkeypatch.setattr(onboarding,"detected",lambda name:name=="codex")
    monkeypatch.setattr(workbench,"_service",lambda:"on")
    monkeypatch.setattr(agents,"check_chatgpt",lambda env:None)
    script=tmp_path/"offline.py"
    script.write_text(
        "import sys,json\nfrom pathlib import Path\n"
        "if '--version' in sys.argv:print('local');sys.exit()\n"
        "sys.stdin.read()\n"
        "with Path('started').open('a') as f:f.write('1')\n"
        "print(json.dumps(dict(type='thread.started',thread_id='native-demo')))\n"
        "print(json.dumps(dict(type='item.completed',item=dict(type='agent_message',text='done'))))\n"
        "print(json.dumps(dict(type='turn.completed',usage=dict(input_tokens=1,output_tokens=3))))\n")
    preview=onboarding.configure("codex")
    onboarding.configure("codex",apply=preview["token"])
    handoff.register_project(repo)
    pid=handoff.project_id(repo)
    tid=workbench.action(dict(action="record",project=pid,title="sample",goal="do work",request="one"))["id"]
    def allow():
        result=workbench.action(dict(action="grant",project=pid))
        assert db.count_runs()==0 and config.load_config()["automation"]["level"]==1
        workbench.action(dict(action="grant",project=pid,apply=result["token"],confirmed=True))
        assert config.load_config()["automation"]["level"]==2
        spec=agents.get("native-codex")
        monkeypatch.setitem(agents.SPECS,spec.name,replace(spec,command=(sys.executable,str(script),"exec","--json")))
    return dict(action="launch",project=pid,task=tid,revision=0),allow,repo


def test_user_must_review_both_project_and_task_before_first_run(example):
    req,allow,root=example
    with pytest.raises(ValueError):
        workbench.action(req)
    grant=workbench.action(dict(action="grant",project=req["project"]))
    with pytest.raises(ValueError):
        workbench.action(dict(action="grant",project=req["project"],apply=grant["token"]))
    allow()
    preview=workbench.action(req)
    assert preview["folder"]==str(root.resolve()) and db.count_runs()==0
    rid=workbench.action(dict(req,apply=preview["token"]))["id"]
    row=runner.RUNNER.wait(rid,timeout=15,poll=.05)
    assert row["status"]=="completed",row.get("error")
    assert row["route"]=="native-codex" and (root/"started").read_text()=="1"
    with pytest.raises(ValueError):
        workbench.action(dict(req,apply=preview["token"]))
    assert db.count_runs()==1


@pytest.mark.parametrize("change",["correction","approval","directory","revision_race"])
def test_stale_window_confirmation_cannot_launch(example,change,monkeypatch):
    req,allow,root=example
    allow()
    preview=workbench.action(req)
    def edit():
        db.revise_task(req["task"],dict(correction="new requirement",expected_revision=0,request_id="revision1"))
    if change=="correction":
        edit()
    elif change=="approval":
        data=config.load_config()
        data["automation"]={"level":1}
        config.config_path().write_text(json.dumps(data))
    elif change=="directory":
        root.rename(root.with_name("saved"))
        root.mkdir()
    else:
        original=runner.RUNNER.start
        def concurrent(**kw):
            edit()
            return original(**kw)
        monkeypatch.setattr(runner.RUNNER,"start",concurrent)
    with pytest.raises((ValueError,RuntimeError)):
        workbench.action(dict(req,apply=preview["token"]))
    assert db.count_runs()==0 and not (root/"started").exists()

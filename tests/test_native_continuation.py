"""A requested native continuation must not silently become a fresh dispatch."""
from pathlib import Path
import hashlib
import json
import sys

import pytest

from sodus import agents, config, db, mcp, providers, routes, runner
from sodus.cli import client


@pytest.fixture
def home(tmp_path, monkeypatch, mcp_http):
    monkeypatch.setattr(config, "HOME", tmp_path / "local")
    monkeypatch.setenv("SODUS_WORKSPACE", "continuation")
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    config.token()
    return tmp_path


def tool(name, **params):
    r = mcp.call_tool("sodus_" + name, params)
    assert not r["isError"], r
    return json.loads(r["content"][0]["text"])


def seed(home, status="completed"):
    tid = db.create_task("keep archive")["id"]
    rid = db.create_run(tid, "codex", str(home), route="codex", provider="relay-openai", profile="previous")["id"]
    db.update_run(rid, status=status, session_ref_json=json.dumps({"session_id":"native-one","provider":"codex"}))
    return tid, rid


def test_native_resume_pins_provider_directory_and_profile(home, monkeypatch):
    tid, rid = seed(home)
    starts = []
    def start(**kw):
        starts.append(kw)
        return db.create_run(tid, "codex", str(home), rid=kw["reserved_id"])
    monkeypatch.setattr(runner.RUNNER, "start", start)
    request = dict(task_id=tid, continue_run=rid, request_id="next", note="new fact")
    row = tool("run", **request)
    assert tool("run", **request)["run_id"] == row["run_id"]
    kw, = starts
    assert (kw["parent_run_id"],kw["session_id"],kw["session_mode"]) == (rid,"native-one","resume")
    assert (kw["provider"],kw["profile"],kw["cwd"]) == ("relay-openai","previous",str(home))
    assert kw["route_name"]=="codex" and kw["note"]=="new fact"


@pytest.mark.parametrize("case", ["other_task","missing","busy","other_route","other_cwd","provider_changed","moved_home","ref_cwd","review"])
def test_invalid_continuation_never_runs(home, monkeypatch, case):
    tid, rid = seed(home)
    body = dict(task_id=tid, continue_run=rid, note="continue")
    if case == "other_task":
        body["task_id"] = db.create_task("another")["id"]
    if case == "missing":
        db.update_run(rid,session_ref_json=None)
    if case == "busy":
        db.update_run(rid,status="running")
    if case == "other_route":
        body["route"]="dsh"
    if case == "other_cwd":
        body["cwd"]=str(home.parent)
    if case == "provider_changed":
        db.update_run(rid,provider="other")
    if case == "moved_home":
        db.update_run(rid,session_ref_json=json.dumps({"session_id":"native-one","home_id":"elsewhere"}))
    if case == "ref_cwd":
        db.update_run(rid,session_ref_json=json.dumps({"session_id":"native-one","cwd":str(home.parent)}))
    if case == "review":
        db.update_run(rid,kind="review")
    seen=[]
    def start(**kw):
        seen.append(kw)
        return {"id":"unexpected"}
    monkeypatch.setattr(runner.RUNNER,"start",start)
    with pytest.raises(RuntimeError, match="400"):
        client.call("POST","/runs",body)
    assert not seen and len(db.list_runs(tid))==1


def test_handoff_tail_in_mcp(home):
    tid, rid = seed(home)
    p = config.HOME/"runs"/rid/"handoff.md"
    p.parent.mkdir(parents=True)
    text = "a"*4300 + "next: restore archive"
    p.write_bytes(text.encode())
    db.add_handoff(tid,rid,str(p),hashlib.sha256(text.encode()).hexdigest())
    short=tool("task_context",task_id=tid)
    assert short["handoff"]["truncated"]
    long=tool("task_context",task_id=tid,run_id=rid,full_handoff=True)
    assert long["handoff"]["text"]==text and not long["handoff"]["truncated"]
    assert long["delivery"]==short["delivery"]=="unverified"


@pytest.mark.parametrize("returned,expected", [("native-one","completed"), ("wrong","failed"), ("","failed")])
def test_real_process_receipt(home, monkeypatch, returned, expected):
    script=home/"worker.py"
    script.write_text(
        "import json,sys\n"
        "assert sys.argv[sys.argv.index('--resume')+1]=='native-one'\n"
        "assert sys.stdin.read().strip()=='new fact'\n"
        f"sid={returned!r}\n"
        "if sid:print(json.dumps({'type':'system','subtype':'init','session_id':sid,'model':'stub'}))\n"
        "print(json.dumps({'type':'result','result':'done'}))\n"
    )
    monkeypatch.setitem(agents.SPECS, "fake", agents.AgentSpec(
        "fake","claude",(sys.executable,str(script)),(providers.ANTHROPIC,),resume_mode="flag"))
    providers.upsert(providers.Provider("fixture",providers.ANTHROPIC))
    routes.upsert(routes.Route("fake","fake",("fixture",)))
    tid=db.create_task("original")["id"]
    rid=db.create_run(tid,"fake",str(home),route="fake",provider="fixture",profile="default")["id"]
    db.update_run(rid,status="completed",session_ref_json=json.dumps({"session_id":"native-one","provider":"claude"}))
    row=tool("run",task_id=tid,continue_run=rid,note="new fact")
    done=runner.RUNNER.wait(row["run_id"],timeout=12,poll=.05)
    assert done["status"]==expected,done.get("error")
    info=tool("task_context",task_id=tid)["attempts"][0]
    assert info["continuation"]==("resumed" if returned=="native-one" else "unconfirmed")


@pytest.mark.parametrize("resume", [True, False])
def test_worker_receives_revised_constraints_even_after_native_resume(home, monkeypatch, resume):
    script = home/"read_brief.py"
    script.write_text("import sys,json\ntext=sys.stdin.read()\n"
                      "assert all(v in text for v in ['keep names','keep files','check both','test note'])\n"
                      "print(json.dumps({'type':'system','subtype':'init','session_id':'native-one'}))\n"
                      "print(json.dumps({'type':'result','result':'done'}))\n")
    monkeypatch.setitem(agents.SPECS, "stub", agents.AgentSpec(
        "stub","claude",(sys.executable,str(script)),(providers.ANTHROPIC,), resume_mode="flag"))
    providers.upsert(providers.Provider("fixture",providers.ANTHROPIC))
    routes.upsert(routes.Route("stub","stub",("fixture",)))
    tid = db.create_task("transfer")["id"]
    rid = db.create_run(tid,"stub",str(home),route="stub",provider="fixture",profile="default")["id"]
    db.update_run(rid,status="completed",session_ref_json=json.dumps({"session_id":"native-one","provider":"claude"}))
    tool("task_revise",task_id=tid,expected_revision=0,correction="keep names",request_id="req-a")
    tool("task_revise",task_id=tid,expected_revision=1,correction="keep files",acceptance="check both",request_id="req-b")
    target = dict(continue_run=rid) if resume else dict(route="stub",cwd=str(home))
    row = tool("run",task_id=tid,note="test note",**target)
    done = runner.RUNNER.wait(row["run_id"],timeout=12,poll=.05)
    assert done["status"] == "completed", done.get("error")
    assert done["task_revision"] == 2


def test_native_model_identity_does_not_conflate_unknown_with_another_family(tmp_path,monkeypatch):
    from sodus import coordinator
    monkeypatch.setattr(config,"HOME",tmp_path/"state")
    config.HOME.mkdir()
    home=tmp_path/"profile"
    home.mkdir()
    config.config_path().write_text(json.dumps({"harnesses":{"codex":{"native":True,"home":str(home)}}}))
    (home/"config.toml").write_text('model="gpt-example"\n')
    managed={"same":routes.Route("same","codex",("relay-openai",),model="gpt-other"),
             "different":routes.Route("different","codex",("relay-openai",),model="deepseek-flash")}
    real=routes.resolve
    monkeypatch.setattr(routes,"resolve",lambda name: managed.get(name) or real(name))
    monkeypatch.setattr(coordinator,"_routes_by_agent_preference",lambda *a:["same","different"])
    assert coordinator._family("native-codex")=="openai"
    assert coordinator._pick_reviewer("native-codex",4)=="different"
    (home/"config.toml").write_text('model="unfamiliar"\n')
    assert coordinator._family("native-codex")=="unknown"
    assert coordinator._pick_reviewer("native-codex",4) is None


def test_chatgpt_auto_model_has_known_family_but_no_claimed_model(tmp_path, monkeypatch):
    from sodus import coordinator
    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setattr(config, "HOME", tmp_path)
    settings = {"harnesses":{"codex":{"native":True,"home":str(home)}},
                "routing":{"billing":{"native-codex":"subscription"}}}
    config.config_path().write_text(json.dumps(settings))
    (home / "config.toml").write_text('model_provider="openai"\n')
    assert coordinator._family("native-codex") == "openai"
    assert not routes.resolve("native-codex").model
    (home / "config.toml").write_text('model_provider="relay"\n')
    assert coordinator._family("native-codex") == "unknown"
    (home / "config.toml").write_text('model="unfamiliar"\n')
    assert coordinator._family("native-codex") == "unknown"
    (home/"config.toml").write_text('model="gpt-example"\n')
    monkeypatch.setattr(coordinator,"_routes_by_agent_preference",lambda *a:["same"])
    assert coordinator._pick_reviewer("native-codex",4) is None



def test_missing_profile_cannot_fall_back_to_current_identity(home):
    tid,rid=seed(home)
    db.update_run(rid,profile=None)
    with pytest.raises(ValueError,match="identity"):
        runner.continuation(dict(task_id=tid,continue_run=rid))


def test_same_named_endpoint_and_replaced_directory_invalidate_resume(home):
    from sodus import dispatch, capabilities
    directory = home / "work"
    directory.mkdir()
    tid,rid=seed(home)
    spec=agents.get("codex")
    provider=providers.get("relay-openai")
    stamp=dispatch.session_identity(spec,provider,"previous",directory)
    ref=dict(session_id="native-one",provider="codex",cwd=str(directory),identity=stamp,
             home_id=capabilities.home_id(capabilities.effective_home(spec,provider.name,"previous")))
    db.update_run(rid,cwd=str(directory),session_ref_json=json.dumps(ref))
    params=dict(task_id=tid,continue_run=rid)
    assert runner.continuation(params)["session_id"]=="native-one"
    from dataclasses import replace
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(providers,"get",lambda name:replace(provider,base_url="https://example.invalid/new"))
        with pytest.raises(ValueError,match="identity"):
            runner.continuation(params)
    directory.rename(home/"original")
    directory.mkdir()
    with pytest.raises(ValueError,match="identity"):
        runner.continuation(params)
    assert len(db.list_runs(tid))==1



def test_handoff_selects_one_material_without_implicitly_resuming(home, monkeypatch):
    import threading

    # This run belongs to a pre-upgrade user with managed Codex configured.
    providers.path().write_text("{}")
    tid, rid = seed(home)
    p=config.HOME/"runs"/rid/"handoff.md"
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(b"original evidence")
    db.add_handoff(tid,rid,str(p),hashlib.sha256(p.read_bytes()).hexdigest())
    observed = []
    received = threading.Event()

    def fake(self, *args, **kwargs):
        observed.append((args[7], args[9]))
        received.set()
    # A previous instance-level patch can leave a bound method shadowing the class.
    # Own a fresh runner so this test never reaches an installed CLI.
    monkeypatch.setattr(runner, "RUNNER", runner.Runner())
    monkeypatch.setattr(runner.Runner, "_execute", fake)
    other=db.create_task("different")["id"]
    with pytest.raises(RuntimeError,match="handoff"):
        client.call("POST","/runs",dict(task_id=other,handoff_run=rid,route="codex",cwd=str(home)))
    p.write_bytes(b"changed")
    with pytest.raises(RuntimeError,match="handoff"):
        client.call("POST","/runs",dict(task_id=tid,handoff_run=rid,route="codex",cwd=str(home)))
    assert not observed and len(db.list_runs(tid))==1
    p.write_bytes(b"original evidence")
    monkeypatch.setattr(agents,"missing",lambda *a:[])
    monkeypatch.setattr(runner.routes,"problems",lambda *a:[])
    monkeypatch.setattr(runner.budget,"check",lambda **kw:dict(over=False,gated=False))
    row=client.call("POST","/runs",dict(task_id=tid,handoff_run=rid,route="codex",cwd=str(home)))
    assert "original evidence" in row["note"]
    assert db.events_filtered(row["id"], ("handoff.selected",))[0]["payload"]["source"]==rid
    assert received.wait(5), "worker never received the handoff"
    assert observed == [(False, "")]

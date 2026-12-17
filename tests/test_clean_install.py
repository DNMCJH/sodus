"""Empty-home safety and explicit consent. These tests never contact a provider."""
from __future__ import annotations

import json

import pytest

from sodus import agents, automation, config, db, dispatch, plan_goal, providers, routes, routing, runner
from sodus.cli import client


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "profile")
    monkeypatch.setenv("SODUS_WORKSPACE", "fresh")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    config.ensure_dirs()
    return tmp_path


def test_empty_home_cannot_dispatch_to_a_builtin(fresh, monkeypatch, mcp_http):
    from sodus import project_context
    roles = project_context.runtime()["roles"]
    assert all(not value["route"] for value in roles.values())
    assert not config.config_path().exists()
    tid = db.create_task("no implicit selection")["id"]
    def unexpected(*args, **kw):
        pytest.fail("no model, routing model or new running thread allowed")
    monkeypatch.setattr(routing.coordinator, "plan", unexpected)
    monkeypatch.setattr(runner.Runner, "_execute", unexpected)
    for extra in ({}, {"route": "auto"}):
        with pytest.raises(RuntimeError, match="sodus setup"):
            client.call("POST", "/runs", dict(task_id=tid, cwd=str(fresh), **extra))
    with pytest.raises(ValueError, match="sodus setup"):
        config.planner_route()
    assert not db.list_runs(tid) and not db.write_holder(fresh)


def test_inherit_only_a_concrete_user_selected_planner(fresh):
    config.config_path().write_text('{"routing":{"default":"native-codex"}}')
    assert config.planner_route() == "native-codex"
    assert config.role_defaults()["planner"] == ("native-codex","routing.default")
    for planner in (None, "", 123, "auto"):
        config.config_path().write_text(json.dumps({"routing":{"planner":planner,"default":"native-codex"}}))
        with pytest.raises(ValueError):
            config.planner_route()


@pytest.mark.parametrize("mode", ["fresh", "resume", "fork"])
def test_managed_readonly_never_degrades_to_full_access(fresh, monkeypatch, mode):
    monkeypatch.setattr(agents.shutil,"which",lambda name: None)
    session = "" if mode == "fresh" else "one"
    for name in ("codex", "claude", "opencode-glm"):
        spec = agents.get(name)
        provider = providers.get(routes.resolve(name).primary)
        command = agents.argv(spec, provider, session_id=session, session_mode=mode)
        assert not {"--auto","bypassPermissions","--dangerously-bypass-approvals-and-sandbox"} & set(command)
        if name == "codex":
            assert command[command.index("--sandbox")+1] == "workspace-write"
            ro = agents.argv(spec, provider, session_id=session, session_mode=mode, readonly=True)
            assert ro[ro.index("--sandbox")+1] == "read-only"
            assert "--dangerously-bypass-approvals-and-sandbox" not in ro
            if session:
                assert ro.index("--sandbox") < ro.index(mode)
    for name in ("dsh", "opencode-glm"):
        with pytest.raises(ValueError, match="read-only"):
            agents.argv(agents.get(name), providers.get(routes.resolve(name).primary), readonly=True)


def test_remaining_included_quota_is_not_background_consent(fresh, monkeypatch):
    monkeypatch.setattr(agents,"unavailable",lambda spec:[])
    monkeypatch.setattr(config,"load_secrets",lambda *a:{})
    endpoint = "native-codex"
    policy = dict(level=3, roots=[str(fresh)], routes=[endpoint], billing=["subscription"])
    data = dict(automation=policy, harnesses={"codex":{"native":True}},
                routing=dict(billing={endpoint:"subscription"}, included_available=[endpoint]))
    def write():
        config.config_path().write_text(json.dumps(data))
    write()
    choice = dispatch.preview({"candidates":[endpoint]})["selected"]
    assert choice["included"]
    with pytest.raises(ValueError,match="background"):
        automation.authorize(fresh,choice)
    with pytest.raises(ValueError,match="background"):
        plan_goal.binding(fresh,endpoint)
    data["routing"]["usage"] = {endpoint:"background"}
    write()
    binding = plan_goal.binding(fresh, endpoint)
    new = binding["dispatch_selection"]["selected"]
    assert new["fingerprint"] != choice["fingerprint"]
    assert binding["dispatch_selection"]["grant"]
    data["routing"]["usage"][endpoint] = "interactive"
    write()
    assert not routes.permitted(endpoint)
    assert not dispatch.preview({"candidates":[endpoint]})["selected"]
    with pytest.raises(ValueError):
        automation.authorize(fresh,new)
    assert db.count_runs() == 0


def test_discovery_has_no_daemon_auth_or_model_side_effects(fresh, monkeypatch, capsys):
    from sodus import onboarding
    from sodus.cli import main
    from sodus.cli.commands import mcp
    import subprocess
    def deny(*a, **kw):
        pytest.fail("discovery attempted to launch or authenticate")
    monkeypatch.setattr(subprocess,"Popen",deny)
    monkeypatch.setattr(config,"load_secrets",deny)
    monkeypatch.setattr(onboarding,"connection_path",lambda host:fresh / (host+".toml"))
    codex = fresh / "codex.toml"
    codex.write_text('note = "do-not-log"\n[mcp_servers.sodus]\nurl="https://example.invalid"')
    before = codex.read_bytes()
    assert main(["setup","--json"]) == 0
    raw = capsys.readouterr().out
    info = json.loads(raw)
    connection = next(h for h in info["hosts"] if h["id"]=="codex")
    assert len(info["hosts"]) == len(config.HARNESS_VENDORS)
    assert connection["connection"] == "remote" and connection["authentication"] == "unchecked"
    assert "do-not-log" not in raw and "example.invalid" not in raw
    assert codex.read_bytes()==before and not config.config_path().exists()
    assert not (config.HOME/"sodus.sqlite3").exists()


def test_unavailable_readonly_stops_before_creating_any_run(fresh,monkeypatch):
    from sodus import budget
    monkeypatch.setattr(budget,"check",lambda **k: dict(over=False,gated=False))
    monkeypatch.setattr(agents,"missing",lambda *a:[])
    task = db.create_task("do not launch")
    for name in ("dsh","opencode-glm"):
        with pytest.raises(ValueError,match="read-only"):
            runner.Runner().start(task["id"],name,str(fresh),readonly=True)
    assert db.count_runs()==0 and not db.write_holder(fresh)


def test_unchanged_native_choices_but_revoked_background_permission(fresh,monkeypatch):
    from sodus import budget, scheduler
    monkeypatch.setattr(budget, "check", lambda **k:dict(over=False,gated=False))
    monkeypatch.setattr(agents, "missing", lambda *a: [])
    data = {"harnesses":{"codex":{"native":True}},
            "routing":{"default":"native-codex","billing":{"native-codex":"subscription"},
                       "included_available":["native-codex"], "usage":{"native-codex":"background"}}}
    config.config_path().write_text(json.dumps(data))
    tid = db.create_task("check revocation")["id"]
    service = runner.Runner()
    monkeypatch.setattr(service, "kick_queue", lambda: None)
    job = service.start(tid, cwd=str(fresh), queue=True)
    rid, ticket = scheduler.claim()
    assert rid == job["id"]
    data["routing"]["usage"]["native-codex"] = "manual"
    config.config_path().write_text(json.dumps(data))
    with pytest.raises(ValueError, match="dispatch_changed"):
        service._launch_waiter(rid, ticket)
    service._fail(rid, "revoked before execution")
    assert not db.write_holder(fresh)
    assert not db.events_filtered(rid, ("run.attempt",))


def test_setup_speaks_to_people_without_losing_route_details(fresh, monkeypatch, capsys):
    from sodus import onboarding
    from sodus.cli import main
    monkeypatch.setattr(onboarding, "connection_path", lambda host: fresh / "empty" / host)
    config.config_path().write_text(json.dumps(dict(
        harnesses={"codex":{"native":True}},
        routing={"default":"native-codex","planner":"native-codex","billing":{"native-codex":"subscription"}})))
    assert main(["setup"]) == 0
    normal = capsys.readouterr().out
    for term in ("native-codex", "routing.", "MCP", "configured", "missing", "CLI", "legacy", "unknown", "L2"):
        assert term not in normal
    assert "这台电脑上的 Codex" in normal
    assert "规划" in normal and "执行" in normal and "复核" in normal
    assert "已登录" not in normal and "免费" not in normal
    assert main(["setup","--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["roles"]["executor"]["route"] == "native-codex"
    assert data["roles"]["plan_review"]["source"] == "routing.planner"


@pytest.mark.parametrize("events,expected", [
    (["metadata","answer","done"],"completed"),
    (["metadata","answer"],"failed"),
    (["metadata","answer","failed","done"],"failed"),
    (["error","answer","done"],"failed"),
    (["done"],"failed"),
])
def test_codex_terminal_receipt_not_decided_by_metadata_warning(fresh, monkeypatch, events, expected):
    from dataclasses import replace
    import sys

    items = {
        "metadata":{"type":"item.completed","item":{"type":"error","message":
            "Model metadata for `fixture` not found. Defaulting to fallback metadata; this can degrade performance and cause issues."}},
        "answer":{"type":"item.completed","item":{"type":"agent_message","text":"receipt-018"}},
        "error":{"type":"item.completed","item":{"type":"error","message":"model unavailable"}},
        "failed":{"type":"turn.failed","error":{"message":"worker failed"}},
        "done":{"type":"turn.completed","usage":{"input_tokens":27,"output_tokens":4}},
    }
    payload = [{"type":"thread.started","thread_id":"local"}]+[items[n] for n in events]
    worker = fresh / "fixture.py"
    worker.write_text("import sys\nsys.stdin.read()\nprint("+repr("\n".join(map(json.dumps,payload)))+")\n")
    spec = replace(agents.get("codex"),command=(sys.executable,"-I","-B",str(worker)))
    monkeypatch.setitem(agents.SPECS,"codex",spec)
    providers.upsert(providers.Provider("offline",providers.OPENAI,base_url="http://127.0.0.1:1/v1"))
    routes.upsert(routes.Route("fixture","codex",("offline",)))
    job = fresh / "work"
    job.mkdir()
    task = db.create_task("offline receipt")
    service = runner.Runner()
    started = service.start(task["id"], "fixture", str(job), verify_run=False)
    row = service.wait(started["id"], timeout=12, poll=.05)
    assert row["status"] == expected, row.get("error")
    if "metadata" in events:
        notices = db.events_filtered(row["id"], ("run.warning",))
        assert any("metadata" in e["payload"]["message"] for e in notices)
    if expected == "completed":
        assert json.loads(row["usage_json"])["output_tokens"] == 4
        assert not row.get("error") and not db.events_filtered(row["id"], ("run.receipt_uncertain",))
    else:
        assert db.events_filtered(row["id"], ("run.receipt_uncertain",))

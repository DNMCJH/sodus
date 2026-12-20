"""The requested subscription may work now without granting unattended spend."""
import json
import time

import pytest

from sodus import agents, config, db, dispatch, policy, routes, routing, runner


NATIVE = "native-codex"


@pytest.fixture
def personal(tmp_path, monkeypatch):
    home = tmp_path / "state"
    home.mkdir()
    monkeypatch.setattr(config, "HOME", home)
    monkeypatch.setenv("SODUS_WORKSPACE", "isolated")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(agents, "unavailable", lambda spec: [])
    monkeypatch.setattr(config, "load_secrets", lambda *a: {"RELAY_API_KEY": "test"})
    monkeypatch.setattr(policy, "REPORTS", tmp_path / "empty")

    def write(**overrides):
        settings = dict(default=NATIVE, billing={NATIVE: "subscription"},
                        usage={NATIVE: "on_request"})
        settings.update(overrides)
        config.config_path().write_text(json.dumps(dict(
            harnesses={"codex": {"native": True}}, routing=settings)))
    write()
    return write


def test_subscription_only_auto_is_eligible_but_never_a_quota_confirmation(personal):
    view = dispatch.compare(dict(candidates=[NATIVE], compare="fix README spelling"))
    selected = view["comparison"]["auto"]
    assert selected["route"] == NATIVE
    assert not selected["included"] and not selected["background_allowed"]
    assert policy.present_routes() == [NATIVE]
    assert not routing.auto_authorized("codex")
    assert not routes.background_allowed(NATIVE)
    assert db.count_runs() == 0


@pytest.mark.parametrize("overrides", [
    dict(usage={}), dict(usage={NATIVE: "manual"}), dict(included_only=True),
    dict(allowed_providers=[]), dict(billing={NATIVE: "api"}),
])
def test_restricted_auto_never_substitutes_relay(personal, overrides):
    personal(**overrides)
    assert routing.ready_route({"route":"codex"}) == ""
    assert routing.decide({"goal":"check"}, "auto", preview=True)["route"] is None


def test_background_setup_can_recommend_approved_native(personal):
    personal(usage={NATIVE:"background"}, included_available=[NATIVE], allowed_providers=[NATIVE])
    assert routing.ready_route({"route":"dsh"}) == NATIVE
    assert routes.background_allowed(NATIVE)


def test_no_paid_review_or_queue_and_single_native_attempt(personal, tmp_path, monkeypatch):
    seen = []
    def attempt(self, rid, index, spec, provider, *args, **kwargs):
        seen.append((spec.name,provider.name))
        return dict(ok=True, provider=provider.name, ended_at=time.time(), started_at=time.time(),
                    usage={}, texts=["done"], session_ref={}, errors=[], error="", exit_code=0)
    monkeypatch.setattr(runner.Runner, "_attempt", attempt)
    monkeypatch.setattr(runner.Runner, "_finalize",
                        lambda self,rid,*a,**kw: db.update_run(rid,status="completed",ended_at=time.time()))
    service = runner.Runner()
    tid = db.create_task("fix README spelling")["id"]
    r = service.start(tid,"auto",str(tmp_path),verify_run=False)
    assert service.wait(r["id"],timeout=8)["status"] == "completed"
    assert seen == [(NATIVE,NATIVE)]
    with pytest.raises(ValueError,match="background"):
        service.start(tid,NATIVE,str(tmp_path),queue=True)
    assert db.count_runs() == 1
    plan = routing.decide({"goal":"跨模块重构数据库和鉴权，涉及多个组件"},"auto",preview=True)
    assert plan["coordinator_plan"]["reviewer_route"] is None


def test_priority_and_capability_still_matter(personal):
    personal(allowed_providers=[NATIVE, "relay-openai"], priority={"codex": 3})
    assert routing.decide({"goal":"fix a typo"}, "auto", preview=True)["route"] == "codex"
    personal(allowed_providers=[NATIVE, "relay-openai"], priority={NATIVE: 3})
    assert routing.decide({"goal":"fix a typo"}, "auto", preview=True)["route"] == NATIVE


def test_native_subscription_uses_chatgpt_only_and_rejects_custom_hosts(personal, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from sodus import providers
    spec = agents.get(NATIVE)
    provider = providers.get(NATIVE)
    argv = agents.argv(spec, provider)
    assert "forced_login_method=chatgpt" in argv and "model_provider=openai" in argv
    env = agents.build_env(spec,provider,{})
    monkeypatch.setattr(agents.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=0, stdout=b"Logged in using ChatGPT\n"))
    agents.check_chatgpt(env)
    cfg = tmp_path / "config.toml"
    cfg.write_text('model_provider="other"\n')
    with pytest.raises(ValueError, match="custom"):
        agents.check_chatgpt(env)
    cfg.write_text("")
    monkeypatch.setattr(agents.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=0, stdout=b"Logged in using an API key\n"))
    with pytest.raises(ValueError, match="ChatGPT"):
        agents.check_chatgpt(env)


def test_codex_worker_can_omit_named_mcp_servers_without_editing_session(personal):
    from sodus import providers
    from sodus.dispatch import route_id
    initial=route_id(NATIVE)
    settings=config.load_config()
    options=settings["harnesses"]["codex"]
    options["worker_disabled_mcp"]=["example","work-tracker"]
    config.config_path().write_text(json.dumps(settings))
    command=agents.get(NATIVE).command
    assert "mcp_servers.example.enabled=false" in command
    assert "mcp_servers.work-tracker.enabled=false" in command
    assert route_id(NATIVE)!=initial
    assert not any("mcp_servers" in arg for arg in agents.get("codex").command)
    assert providers.get(NATIVE).key_secret is None
    options["worker_disabled_mcp"]=["bad.key"]
    config.config_path().write_text(json.dumps(settings))
    with pytest.raises(ValueError,match="worker_disabled_mcp"):
        agents.get(NATIVE)


def test_codex_oom_is_visible_and_cannot_fall_back(personal,tmp_path,monkeypatch):
    from dataclasses import replace
    import sys
    script = tmp_path / "oom.py"
    script.write_text('import sys\nsys.stdin.read()\nprint("memory allocation of 14811136 bytes failed")\nsys.exit(1)')
    monkeypatch.setattr(agents,"check_chatgpt",lambda env:None)
    monkeypatch.setitem(agents.SPECS,NATIVE,replace(agents.get(NATIVE),command=(sys.executable,str(script))))
    t = db.create_task("small test")
    service = runner.Runner()
    run = service.start(t["id"],"auto",str(tmp_path),verify_run=False,skip_review=True)
    row = service.wait(run["id"],timeout=15,poll=.05)
    assert row["status"]=="failed" and "memory allocation failed" in row["error"]
    assert len(json.loads(row["usage_json"])["attempts"]) == 1

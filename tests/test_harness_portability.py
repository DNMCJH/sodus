"""Portable lookup, explicit use of vendor homes and redacted discovery."""
import json
from pathlib import Path

import pytest

from sodus import agents, config, observe, policy, providers, routes, runner


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    config.HOME.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    for key in ("DSH_HOME", "SODUS_DSH_BIN", "SODUS_DSH_HOME", "SODUS_NODE",
                "CODEX_HOME", "CLAUDE_CONFIG_DIR", "OPENCODE_CONFIG_DIR","XDG_CONFIG_HOME"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def enable(vendor, **options):
    (config.HOME/"config.json").write_text(json.dumps(
        {"harnesses": {vendor: {"native": True, **options}}}))


def test_discovery_on_fresh_home(local, monkeypatch):
    exe = local / "User Space" / "dsh.exe"
    exe.parent.mkdir()
    exe.touch()
    monkeypatch.setattr(agents.shutil, "which", lambda name: str(exe) if name == "dsh" else None)
    spec = agents._specs()["dsh"]
    assert not agents.unavailable(spec)
    assert agents.argv(spec, providers.load()["deepseek"]) == [str(exe), "headless", "--json", "-"]
    assert observe.root() == local / ".dsh"
    monkeypatch.setenv("DSH_HOME", str(local/"my dsh"))
    assert observe.root() == local/"my dsh"


def test_explicit_js_entry_is_respected(local, monkeypatch):
    entry = local/"bin.js"
    entry.touch()
    monkeypatch.setenv("SODUS_DSH_BIN", str(entry))
    monkeypatch.setenv("SODUS_NODE", "test-node")
    spec = agents._specs()["dsh"]
    assert spec.command[:2] == ("test-node", str(entry))


@pytest.mark.parametrize("vendor", ["codex","claude","opencode","dsh"])
def test_native_is_opt_in_and_excluded_from_automatic_ranking(local, vendor, monkeypatch):
    name = "native-" + vendor
    assert routes.resolve(name) is None
    isolated = local / "explicit home"
    isolated.mkdir()
    enable(vendor, home=str(isolated))
    route = routes.resolve(name)
    assert route and route.providers == (name,) and route.agent == name
    spec = agents.get(name)
    provider = providers.load()[name]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "user-private")
    env = agents.build_env(spec, provider, {"RELAY_API_KEY":"relay-private"}, home=local/"generated")
    key = dict(dsh="DSH_HOME",codex="CODEX_HOME",claude="CLAUDE_CONFIG_DIR",
               opencode="OPENCODE_CONFIG_DIR")[vendor]
    assert env[key] == str(isolated)
    assert env["SODUS_ROLE"] == "worker"
    # macOS places temp directories under /private. Check the planted values.
    assert all(secret not in value for value in env.values() for secret in ("relay-private", "user-private"))
    assert not set(spec.command) & {"bypassPermissions", "--dangerously-bypass-approvals-and-sandbox", "--auto"}
    assert name not in policy.present_routes()
    assert not list(isolated.iterdir())


def test_dsh_override_does_not_modify_default(local, monkeypatch):
    monkeypatch.setenv("DSH_HOME", str(local/"direct"))
    managed = agents.build_env(agents.get("dsh"), providers.load()["deepseek"], {})
    assert managed.get("DSH_HOME",str(local/".dsh")) == str(local/".dsh")
    enable("dsh")
    assert agents.build_env(agents.get("native-dsh"), providers.load()["native-dsh"], {})["DSH_HOME"] == str(local/"direct")


def test_native_launch_never_materializes_managed_files(local, monkeypatch):
    import sys
    from dataclasses import replace
    from sodus import db
    home = local/"user-home"
    home.mkdir()
    original = 'model = "unchanged"\n'
    (home/"config.toml").write_text(original)
    enable("codex", home=str(home))
    spec = agents.get("native-codex")
    assert spec is not None
    worker = local/"probe.py"
    worker.write_text("import os, json\nassert os.environ['CODEX_HOME'].endswith('user-home')\n"
                      "print(json.dumps({'type':'thread.started','thread_id':'sample'}))\n"
                      "print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'OK'}}))\n"
                      "print(json.dumps({'type':'turn.completed'}))\n")
    fake = replace(spec, command=(sys.executable, str(worker)))
    real = agents.get
    monkeypatch.setattr(agents, "get", lambda name: fake if name=="native-codex" else real(name))
    monkeypatch.setattr(runner.profiles, "materialize", lambda *a: pytest.fail("managed config written"))
    run = runner.Runner()
    task = db.create_task("read only")
    row = run.start(task["id"], "native-codex", cwd=str(local), verify_run=False)
    finished = run.wait(row["id"],timeout=15,poll=.05)
    assert finished["status"]=="completed", finished.get("error")
    assert (home/"config.toml").read_text()==original
    assert json.loads(finished["usage_json"])["attempts"][0]["config_mode"]=="native"


def test_no_native_path_can_be_silently_used_by_auto(local, monkeypatch):
    enable("codex")
    monkeypatch.setattr(routes, "ready",lambda name:name=="native-codex")
    assert runner.Runner._ready_route({"route":"missing"}) == ""


def test_native_provider_custom_endpoint_cannot_override_profile(local):
    enable("codex")
    name = "native-codex"
    providers.upsert(providers.Provider(name,providers.OPENAI,base_url="https://example.invalid",key_secret="OTHER"))
    assert routes.problems(routes.resolve(name))
    assert not routes.ready(name, {"OTHER":"a"})


def test_missing_explicit_home_cannot_silently_start_empty(local):
    enable("codex",home=str(local/"typo"))
    assert any("home" in issue for issue in agents.unavailable(agents.get("native-codex")))
    assert not (local/"typo").exists()


@pytest.mark.parametrize("options", [{"model":"version-1214"},{"effort":"high"}])
def test_unsupported_dsh_pins_rejected_before_launch(local, monkeypatch, options):
    from sodus import db
    tid = db.create_task("no model calls")["id"]
    monkeypatch.setattr(agents,"missing",lambda *a: [])
    monkeypatch.setattr(runner.Runner,"_claim",lambda *a, **k: pytest.fail("run reserved"))
    with pytest.raises(ValueError,match="cannot pin"):
        runner.Runner().start(tid, "dsh", **options)
    assert db.list_runs(tid) == []


def test_discovery_rules_and_installer_use_same_custom_homes(local, monkeypatch):
    from sodus import agents_rules, memory
    from sodus.sessions import codex, claude, dsh
    from sodus.cli import main
    monkeypatch.delenv("DSH_SESSIONS", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG", raising=False)
    homes = {v:local/("my "+v) for v in ("codex","claude","dsh","opencode")}
    (config.HOME/"config.json").write_text(json.dumps({"harnesses":{
        v:dict(native=True,home=str(p)) for v,p in homes.items()}}))
    for v,p in homes.items():
        p.mkdir()
        (p/("projects" if v=="claude" else "sessions")).mkdir()
        (p/("CLAUDE.md" if v=="claude" else "AGENTS.md")).write_text("local")
    assert (homes["codex"]/"sessions", "", "") in codex.roots()
    assert (homes["claude"]/"projects", "", "") in claude.roots()
    assert dsh.default_root()==homes["dsh"]/"sessions"
    assert agents_rules.host_paths()["dsh"]==homes["dsh"]/"AGENTS.md"
    assert homes["dsh"]/"AGENTS.md" in memory._global_files()
    assert main(["mcp","install"])==0
    assert main(["mcp","install","--check"])==0
    for v, file in dict(codex="config.toml",claude=".claude.json",dsh="cordis.patch.yml",opencode="opencode.json").items():
        assert (homes[v]/file).is_file()
    assert not (local/".codex").exists() and not (local/".claude.json").exists()


def test_child_mcp_inherits_explicit_sodus_workspace_not_ambient_secrets(local, monkeypatch):
    enable("codex")
    monkeypatch.setenv("SODUS_WORKSPACE","trial")
    monkeypatch.setenv("OTHER_SECRET","private")
    env = agents.build_env(agents.get("native-codex"),providers.load()["native-codex"],{})
    assert env["SODUS_WORKSPACE"] == "trial"
    assert Path(env["SODUS_HOME"]) == config.HOME.resolve()
    assert "OTHER_SECRET" not in env

"""Capabilities are evidence, not promises about an authenticated session."""
import json

import pytest

from sodus import agents, config, mcp
from sodus.cli import build_parser, client


@pytest.fixture
def home(tmp_path, monkeypatch, mcp_http):
    monkeypatch.setattr(config, "HOME", tmp_path/"state")
    config.HOME.mkdir()
    # Test filesystem effects of discovery independently of first-use auth setup.
    monkeypatch.setattr(config, "token", lambda: "local-test")
    monkeypatch.setattr(agents.shutil, "which", lambda name: None)
    return tmp_path


def test_cli_and_mcp_describe_without_spawning_or_writing(home, capsys):
    original = home/"My Codex"
    (original/"skills"/"test").mkdir(parents=True)
    (original/"skills"/"test"/"SKILL.md").write_text("private user instructions")
    (original/"config.toml").write_text('[mcp_servers.example]\ncommand="example"\n'
                                       '[plugins.private]\nenabled=true\nsecret="must-not-leak"')
    (config.HOME/"config.json").write_text(json.dumps({"harnesses":{
        "codex":{"native":True,"home":str(original)}}}))
    args=build_parser().parse_args(["debug","capabilities","--route","native-codex"])
    assert args.func(args)==0
    output=capsys.readouterr().out
    local=json.loads(output)
    assert "must-not-leak" not in output and "private" not in output
    row=local["routes"][0]
    assert row["route"]=="native-codex" and not row["installed"]
    assert row["configuration"]["mcp_servers"]==1
    assert row["configuration"]["skills"]==1
    assert row["configuration"]["plugins"]==1
    assert row["configuration"]["mode"]=="native"
    assert row["capabilities"]["resume"] and row["capabilities"]["fork"]
    assert row["observed"] is None
    assert [p.name for p in config.HOME.iterdir()]==["config.json"]
    api=client.call("GET","/capabilities?route=native-codex")
    result=mcp.call_tool("sodus_capabilities",{"route":"native-codex"})
    assert not result["isError"] and api==json.loads(result["content"][0]["text"])==local
    assert not (config.HOME/"profiles").exists()


def test_managed_profile_does_not_claim_user_skills(home):
    selected=client.call("GET","/capabilities?route=codex")["routes"][0]
    assert selected["configuration"]["mode"]=="managed"
    assert not selected["configuration"]["same_as_user"]
    assert selected["configuration"]["mcp_servers"] is None
    assert selected["billing"]=="unknown"
    assert not (config.HOME/"profiles").exists()


def test_invalid_route_is_not_a_file_lookup(home):
    with pytest.raises(RuntimeError, match="404"):
        client.call("GET","/capabilities?route=unknown-route")


def test_legacy_capability_lookup_advertises_read_only_fallbacks(home):
    # An old bridge can forward /capabilities without understanding new tools.
    reply = client.call("GET", "/capabilities?route=codex")
    advertised = reply["sodus"]
    assert advertised["version"] == config.VERSION
    assert advertised["fallbacks"] == {
        "sodus_context": "sodus context", "sodus_work": "sodus work", "sodus_queue": "sodus debug queue"
    }
    assert not set(advertised["fallbacks"]) - {t["name"] for t in mcp.TOOLS}
    assert advertised["tool_catalog"] == client.call("GET", "/context?all=1")["runtime"]["tool_catalog"]
    assert "host_tools" not in advertised
    assert not client.call("GET", "/queue")["items"]

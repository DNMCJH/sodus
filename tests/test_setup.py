"""First connection should be reversible without touching accounts or other tools."""
import json
from pathlib import Path
import subprocess

import pytest

from sodus import config, onboarding, routes
from sodus.cli import main


@pytest.fixture
def first(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "person"))
    for name in ("DSH_HOME","CODEX_HOME","OPENCODE_CONFIG","OPENCODE_CONFIG_DIR",
                 "XDG_CONFIG_HOME","PI_CODING_AGENT_DIR","CLAUDE_CONFIG_DIR",
                 "SODUS_RUN","SODUS_ROLE","SODUS_DEPTH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "load_secrets", lambda *a: pytest.fail("read credentials"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a,**kw: pytest.fail("launched program"))
    return tmp_path


@pytest.mark.parametrize("host", config.HARNESS_VENDORS)
def test_each_host_connects_and_restores_the_exact_original(first, host):
    file = onboarding.connection_path(host)
    file.parent.mkdir(parents=True)
    original = {"codex":b'# start\r\nmodel = "fixture"\r\n',
                "dsh":b'# comment\r\n- insert: []\r\n'}.get(host,b'{ "preexisting": "fixture" }\r\n')
    file.write_bytes(original)
    before = onboarding.configure(host)
    assert before["changes"] and before["action"] == "preview"
    assert file.read_bytes() == original and not config.HOME.exists()
    assert "fixture" not in json.dumps(before)
    done = onboarding.configure(host, apply=before["token"])
    assert done["action"] == "connected" and onboarding.host_info(host)["connection"] == "configured"
    assert config.load_config()["automation"] == {"level":1}
    assert not config.native_vendors()
    assert not onboarding.configure(host)["changes"]
    back = onboarding.undo()
    assert back["host"] == host and back["action"]=="preview"
    assert onboarding.undo(apply=back["token"])["action"]=="restored"
    assert file.read_bytes() == original and not config.config_path().exists()


def test_legacy_settings_and_manual_edits_are_never_silently_overwritten(first):
    config.ensure_dirs()
    settings=b'{"custom":11, "routing":{"default":"mine"}, "harnesses":{"pi":{"native":true}}}\n'
    config.config_path().write_bytes(settings)
    target = onboarding.connection_path("codex")
    target.parent.mkdir(parents=True)
    target.write_text('# 1\n')
    preview = onboarding.configure("codex")
    target.write_text('# 2\n')
    with pytest.raises(ValueError,match="changed"):
        onboarding.configure("codex",apply=preview["token"])
    assert target.read_text() == "# 2\n"
    with pytest.raises(ValueError):
        onboarding.configure("codex",workspace=str(first),billing="local",background=True)
    onboarding.configure("codex",apply=onboarding.configure("codex")["token"])
    assert config.config_path().read_bytes()==settings
    token = onboarding.undo()["token"]
    changed = target.read_bytes()+b'# mine\n'
    target.write_bytes(changed)
    with pytest.raises(ValueError,match="changed"):
        onboarding.undo(apply=token)
    assert target.read_bytes()==changed and config.config_path().read_bytes()==settings


@pytest.mark.parametrize("raw", [
    '[mcp_servers.sodus]\nenabled=false\n',
    '[mcp_servers.sodus]\nurl="https://example.invalid"\n',
    'sensitive="never print me\n',
])
def test_protected_or_unreadable_host_is_preserved(first,raw):
    target = onboarding.connection_path("codex")
    target.parent.mkdir(parents=True)
    target.write_text(raw)
    with pytest.raises(ValueError) as failure:
        onboarding.configure("codex")
    assert "never print" not in str(failure.value) and target.read_text()==raw
    assert not config.HOME.exists()


def test_workspace_requires_explicit_entitlement_and_can_be_undone_in_order(first,monkeypatch):
    monkeypatch.setattr(onboarding,"detected",lambda host:True)
    source=first/"my code"
    source.mkdir()
    base=onboarding.configure("codex")
    onboarding.configure("codex",apply=base["token"])
    opts = dict(workspace=str(source),billing="subscription")
    for more in ({},{"background":True},{"included":True}):
        with pytest.raises(ValueError):
            onboarding.configure("codex",**opts,**more)
    opts.update(background=True,included=True)
    ready=onboarding.configure("codex",**opts)
    onboarding.configure("codex",**opts,apply=ready["token"])
    now=config.load_config()
    assert now["automation"]==dict(level=2, roots=[str(source.resolve())],routes=["native-codex"], billing=["subscription"])
    assert config.default_route()==config.planner_route()=="native-codex"
    assert routes.background_allowed("native-codex")
    assert not routes.permitted("relay")
    onboarding.undo(apply=onboarding.undo()["token"])
    assert config.load_config()=={"automation":{"level":1}}
    assert onboarding.host_info("codex")["connection"]=="configured"
    onboarding.undo(apply=onboarding.undo()["token"])
    assert not onboarding.connection_path("codex").exists()
    assert not config.config_path().exists()


def test_setup_cli_rejects_worker_and_never_prints_credentials(first,monkeypatch,capsys):
    file=onboarding.connection_path("claude")
    file.parent.mkdir(parents=True)
    file.write_text('{"secret": "do-not-publish"}')
    assert main(["setup","--host","claude","--json"])==0
    out=capsys.readouterr()
    assert "do-not-publish" not in out.out
    token=json.loads(out.out)["token"]
    monkeypatch.setenv("SODUS_ROLE","worker")
    assert main(["setup","--host","claude","--apply",token])==1
    assert file.read_text()=='{"secret": "do-not-publish"}'


def test_setup_rolls_back_a_half_completed_pair(first,monkeypatch):
    from sodus import setup_changes

    host = onboarding.connection_path("codex")
    host.parent.mkdir(parents=True)
    host.write_bytes(b"# previous\r\n")
    key = onboarding.configure("codex")["token"]
    save = setup_changes._store
    def fault(path, expected, text):
        if path == host:
            raise OSError("injected second write failure")
        return save(path, expected, text)
    monkeypatch.setattr(setup_changes, "_store", fault)
    with pytest.raises(OSError,match="injected"):
        onboarding.configure("codex",apply=key)
    assert host.read_bytes()==b"# previous\r\n" and not config.config_path().exists()
    assert not list((config.HOME/"setup-history").glob("*.json"))


def test_previews_never_apply_in_another_folder_or_to_a_symlink(first,monkeypatch):
    monkeypatch.setattr(onboarding, "detected",lambda host:True)
    path=first/"scope"
    path.mkdir()
    kw=dict(workspace=str(path),billing="local",background=True)
    before=onboarding.configure("codex",**kw)
    path.rename(first/"old")
    path.mkdir()
    with pytest.raises(ValueError,match="changed"):
        onboarding.configure("codex",apply=before["token"],**kw)
    assert not config.config_path().exists()
    target=onboarding.connection_path("codex")
    target.parent.mkdir(parents=True,exist_ok=True)
    private=first/"do-not-touch"
    private.write_text("untouched")
    # A hard link shares the same inode, even on Windows without symlink privileges.
    target.hardlink_to(private)
    with pytest.raises(ValueError):
        onboarding.configure("codex")
    assert private.read_text()=="untouched"


def test_corrupt_policy_is_not_treated_as_an_empty_home(first):
    config.ensure_dirs()
    config.config_path().write_text("[]")
    with pytest.raises(ValueError):
        onboarding.configure("codex")
    assert not onboarding.connection_path("codex").exists()
    assert config.config_path().read_text()=="[]"

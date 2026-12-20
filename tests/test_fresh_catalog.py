"""Clean CLI and daemon startup must not activate a developer's relay presets."""
import json

import pytest

from sodus import config, profiles, providers, routes
from sodus.cli import main


@pytest.fixture
def fresh(tmp_path,monkeypatch):
    from sodus.cli import client
    monkeypatch.setattr(client, "ensure_daemon", lambda: None)
    monkeypatch.setattr(config,"HOME",tmp_path)
    monkeypatch.setenv("SODUS_WORKSPACE","fresh")
    monkeypatch.setattr(config,"load_secrets",lambda *a:{})
    monkeypatch.setattr(providers.urllib.request, "build_opener",lambda *a:pytest.fail("external probe"))
    return tmp_path


def test_bootstrap_new_user_no_personal_routes_or_probes(fresh,capsys):
    assert main(["providers","list"])==0
    assert not providers.load()
    assert not routes.load()
    assert main(["providers","probe"])==0
    assert main(["routes","list"])==0
    assert "9527" not in capsys.readouterr().out
    assert not (fresh / "secrets.json").exists()


def test_subscription_setup_does_not_enable_extra_accounts(fresh):
    native="native-codex"
    config.config_path().write_text(json.dumps({
        "harnesses":{"codex":{"native":True}},
        "routing":{"default":native,"billing":{native:"subscription"},"usage":{native:"on_request"}}
    }))
    profiles.ensure_ready()
    assert set(providers.load())=={native}
    assert list(routes.automatic_candidates())==[native]
    assert main(["probe"])==0


def test_custom_route_can_be_added_after_clean_setup(fresh):
    profiles.ensure_ready()
    providers.upsert(providers.Provider("lab","openai","http://127.0.0.1:1/v1"))
    routes.upsert(routes.Route("demo","codex",("lab",),model="test"))
    profiles.ensure_ready()
    assert set(routes.load())=={"demo"} and set(providers.load())=={"lab"}
    assert not routes.problems(routes.resolve("demo"))


def test_preserve_preexisting_route_table_and_credential_names(fresh):
    routes.path().write_text(json.dumps({"mine":{"agent":"codex","providers":["relay-openai"],"model":"existing"}}))
    original = routes.path().read_bytes()
    profiles.ensure_ready()
    assert routes.path().read_bytes()==original
    assert routes.resolve("mine").model=="existing"
    assert providers.get("relay-openai").key_secret=="RELAY_API_KEY"

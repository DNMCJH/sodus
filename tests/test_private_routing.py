"""A key inherited by the host is not consent to transmit a user's project."""
import json

import pytest

from sodus import config, cortex, decision, policy, providers, routes, telemetry


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(config,"HOME",tmp_path)
    monkeypatch.setenv("SODUS_WORKSPACE","test-only")
    monkeypatch.setenv("TYPESAFE_API_KEY","fixture")
    monkeypatch.setattr(config,"load_secrets",lambda *a: {"RELAY_API_KEY":"other","TYPESAFE_API_KEY":"fixture"})
    config.config_path().write_text(json.dumps({"routing":{"allowed_providers":["private"],
        "included_only":True,"billing":{"private":"local"}}}))
    providers.upsert(providers.Provider("private","openai","http://127.0.0.1:1/v1"))
    routes.upsert(routes.Route("mine","codex",("private",),model="local"))
    return tmp_path


def test_advice_is_offline_by_default_even_with_an_ambient_key(local, monkeypatch):
    monkeypatch.setattr(decision,"_opener",lambda *a:pytest.fail("project sent for evaluation"))
    assert policy.assess("SYNTHETIC_PROJECT plan an update")["basis"] == "rules-only"
    assert not decision.decide("SYNTHETIC_PROJECT",{"score": {}})["ok"]
    config.config_path().write_text("{}")
    assert not decision.available()[0]
    config.config_path().write_text('{"routing":{"external_advisor":true}}')
    assert decision.available()[0]
    config.config_path().write_text('{"routing":{"external_advisor":true,"included_only":true}}')
    assert not decision.available()[0]


def test_clarification_balance_and_probes_respect_scope(local, monkeypatch):
    monkeypatch.setattr(providers.urllib.request, "urlopen", lambda *a,**kw:pytest.fail("external request"))
    monkeypatch.setattr(providers.urllib.request,"build_opener",lambda *a,**kw:pytest.fail("probe"))
    assert cortex._resolve("claude") is None
    assert telemetry.balance() is None
    assert not providers.probe(providers.get("relay"),config.load_secrets())["ok"]

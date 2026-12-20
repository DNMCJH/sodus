"""The account in the receipt has to be the one selected by the harness."""
import json
import pytest
from sodus import agents, providers


def test_gemini_native_stream_uses_the_google_adapter_and_no_key_on_argv():
    spec=agents.get("opencode-gemini")
    model="sodus-formal/gemini-helium"
    p=providers.Provider("formal","gemini","https://relay.test","slot",model,wire_api="gemini")
    assert spec.accepts_protocol(p.protocol)
    env=agents.build_env(spec,p,{"slot":"private-marker"})
    argv=agents.argv(spec,p,model=model,prompt="review")
    assert "private-marker" not in str(argv)+env["OPENCODE_CONFIG_CONTENT"]
    assert env["SODUS_OPENCODE_KEY"]=="private-marker"
    entry=json.loads(env["OPENCODE_CONFIG_CONTENT"])["provider"]["sodus-formal"]
    assert entry["npm"]=="@ai-sdk/google"
    assert entry["options"]["baseURL"]=="https://relay.test/v1beta"
    assert "--standalone" in argv and argv[argv.index("-m")+1]==model


def test_legacy_managed_worker_does_not_use_global_alias():
    spec=agents.get("opencode-glm")
    p=providers.Provider("approved","openai","https://approved.invalid/v1","slot","other-model")
    bound=agents.worker_endpoint(spec,p,"global-account/model-one")
    env=agents.build_env(spec,bound,{"slot":"account-A"})
    argv=agents.argv(spec,bound,model=bound.model,prompt="review")
    assert "--standalone" in argv
    assert argv[argv.index("-m")+1]=="sodus-approved/model-one"
    entry=json.loads(env["OPENCODE_CONFIG_CONTENT"])["provider"]["sodus-approved"]
    assert entry["options"]["baseURL"]==p.base_url
    assert env["SODUS_OPENCODE_KEY"]=="account-A"
    assert "global-account" not in str(argv)
    with pytest.raises(ValueError,match="model"):
        agents.worker_endpoint(spec,p,"")
    with pytest.raises(ValueError,match="model"):
        agents.worker_endpoint(spec,p,"sodus-other/anything")
    assert agents.worker_endpoint(spec,p,"one").model=="sodus-approved/one"


def test_keyless_local_opencode_never_inherits_an_account(tmp_path,monkeypatch):
    from sodus import config
    from dataclasses import replace
    monkeypatch.setattr(config,"HOME",tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY","other-account")
    config.config_path().write_text(json.dumps({"routing":{"billing":{"lab":"local"}}}))
    spec=agents.get("opencode-glm")
    endpoint=providers.Provider("lab","openai","http://127.0.0.1:11434/v1")
    p=agents.worker_endpoint(spec,endpoint,"custom/lab-name")
    env=agents.build_env(spec,p,{})
    assert "other-account" not in str(env)
    assert env["SODUS_OPENCODE_KEY"]=="sodus-local"
    with pytest.raises(ValueError,match="credential"):
        agents.build_env(spec,replace(p,base_url="https://external.invalid"),{})


def test_context_window_is_scoped_to_configured_model():
    spec=agents.get("opencode-gemini")
    raw=dict(protocol="gemini",base_url="https://relay.invalid", key_secret="LAB",
             model="sodus-test/gemini-4-neon",limits={"context":1048576,"output":65536})
    p=providers.Provider.from_json("test",raw)
    env=agents.build_env(spec,p,{"LAB":"fixture"})
    models=json.loads(env["OPENCODE_CONFIG_CONTENT"])["provider"]["sodus-test"]["models"]
    assert models["gemini-4-neon"]["limit"]==raw["limits"]
    assert p.to_json()["limits"]==raw["limits"]
    for bad in ([],{"context":-1},{"context":True},{"context":100,"output":200}):
        with pytest.raises(ValueError,match="limits"):
            agents.build_env(spec,providers.Provider.from_json("test",dict(raw,limits=bad)),{"LAB":"fixture"})

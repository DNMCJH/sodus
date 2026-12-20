"""Discover candidate IDs without buying inference or changing user routes."""
import json
import time

import pytest

from sodus import config, providers, routes


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setenv("SODUS_WORKSPACE", "lab")
    for name, key in (("codex", "CODEX_HOME"), ("dsh","DSH_HOME"), ("opencode","OPENCODE_CONFIG_DIR")):
        (tmp_path/name).mkdir()
        monkeypatch.setenv(key, str(tmp_path/name))
    return tmp_path


def test_new_home_no_discovery_or_secrets(home, monkeypatch):
    from sodus import discovery
    monkeypatch.setattr(config,"load_secrets",lambda: pytest.fail("no credentials needed"))
    assert discovery.refresh() == {}
    assert not config.state_dir().exists()


def test_inventory_changes_stale_and_source_isolation(home, monkeypatch):
    from sodus import discovery
    config.config_path().write_text(json.dumps(dict(harnesses={"codex":{"native":True}})))
    before = routes.load()
    path = home / "codex" / "models_cache.json"
    def save(slug, limit):
        path.write_text(json.dumps({"identity":"private-account", "models":[
            {"slug":slug, "context_window":limit, "visibility":"list", "model_messages":"private-message"},
            {"slug":"private-hidden", "visibility":"hide"}]}))
    save("model-v1", 10000)
    data = discovery.refresh()["codex"]
    assert list(data["models"]) == ["model-v1"]
    assert "private" not in json.dumps(data)
    save("model-v1", 20000)
    assert discovery.refresh()["codex"]["changed"] == ["model-v1"]
    save("model-v2", 20000)
    data = discovery.refresh()["codex"]
    assert data["added"] == ["model-v2"] and data["missing"] == ["model-v1"]
    assert discovery.refresh()["codex"]["added"] == ["model-v2"]
    path.write_text("{bad")
    fail = discovery.refresh()["codex"]
    assert fail["models"] == data["models"] and fail["error"]
    assert discovery.view(now=time.time()+8*86400)["codex"]["stale"]
    assert routes.load() == before
    monkeypatch.setenv("SODUS_WORKSPACE","different")
    assert not discovery.view()


def test_local_config_sources_are_declarations_only(home):
    from sodus import discovery
    config.config_path().write_text(json.dumps(dict(model_discovery={"harnesses":["dsh","opencode"]})))
    (home/"opencode"/"opencode.json").write_text(json.dumps({"provider":{
        "example":{"options":{"apiKey":"secret"},"models":{"abc":{"limit":{"context":1234}}}}}}))
    (home/"dsh"/"cordis.patch.yml").write_text("- id: x\n  config:\n    models:\n      - id: ds-1\n")
    rows = discovery.refresh()
    assert rows["dsh"]["kind"] == rows["opencode"]["kind"] == "configuration"
    assert "ds-1" in rows["dsh"]["models"] and "example/abc" in rows["opencode"]["models"]
    assert "secret" not in json.dumps(rows)


def test_explicit_endpoint_only_keeps_previous_on_403_and_no_switch(home, monkeypatch):
    from sodus import discovery
    providers.upsert(providers.Provider("test","openai","https://models.invalid/v1","LAB_KEY"))
    config.config_path().write_text(json.dumps(dict(model_discovery={"providers":["test"]})))
    calls=[]
    monkeypatch.setattr(config,"load_secrets",lambda: {"LAB_KEY":"fake-test-token"})
    def receive(p, key):
        calls.append(p.name)
        assert key == "fake-test-token"
        if len(calls)>1:
            raise PermissionError("secret")
        return [{"id":"v1"},{"id":"v1"},{"id":"-bad"},{"id":"bad\nname"},{"id":"sk-do-not-record"}]
    monkeypatch.setattr(discovery,"fetch",receive)
    row=discovery.refresh()["provider:test"]
    assert list(row["models"])==["v1"]
    discovery.refresh()
    assert calls==["test"]
    failed=discovery.refresh(force=True)["provider:test"]
    assert failed["models"]==row["models"] and failed["error"] and "secret" not in str(failed)
    assert "v1" not in routes.load()
    config.config_path().write_text(json.dumps(dict(model_discovery={"providers":["test"]},
                                                    routing={"allowed_providers":["other"]})))
    assert not discovery.refresh(force=True)
    assert calls==["test","test"]


def test_same_endpoint_and_slot_do_not_transfer_models_to_another_account(home, monkeypatch):
    from sodus import discovery
    providers.upsert(providers.Provider("relay", "openai", "https://models.invalid/v1", "ACCOUNT"))
    config.config_path().write_text(json.dumps({"model_discovery": {"providers": ["relay"]}}))
    secrets = {"ACCOUNT": "first-credential"}
    monkeypatch.setattr(config, "load_secrets", lambda: secrets.copy())
    calls = []

    def fetch(p, key):
        calls.append(key)
        if key == "second-credential":
            raise PermissionError("rejected")
        return [{"id": "first-model" if key == "first-credential" else "other-model"}]

    monkeypatch.setattr(discovery, "fetch", fetch)
    assert "first-model" in discovery.refresh()["provider:relay"]["models"]
    secrets["OTHER"] = "unrelated"
    discovery.refresh()
    assert calls == ["first-credential"]
    secrets["ACCOUNT"] = "second-credential"
    assert "provider:relay" not in discovery.view()
    failed = discovery.refresh()["provider:relay"]
    assert failed["error"] and not failed["models"]
    secrets["ACCOUNT"] = "third-credential"
    fresh = discovery.refresh()["provider:relay"]
    assert list(fresh["models"]) == ["other-model"] and not fresh["missing"]
    assert calls == ["first-credential", "second-credential", "third-credential"]
    assert all(value not in discovery._path().read_text("utf8") for value in calls)
    secrets.clear()
    assert "provider:relay" not in discovery.view()
    assert discovery.refresh()["provider:relay"]["error"] == "PermissionError"
    assert len(calls) == 3


def test_rotation_during_catalog_request_cannot_relabel_its_response(home, monkeypatch):
    from sodus import discovery
    providers.upsert(providers.Provider("relay", "catalog", "https://models.invalid", "ACCOUNT"))
    config.config_path().write_text(json.dumps({"model_discovery": {"providers": ["relay"]}}))
    secrets = {"ACCOUNT": "first-credential"}
    monkeypatch.setattr(config, "load_secrets", lambda: secrets.copy())

    def rotate(p, key):
        secrets["ACCOUNT"] = "replacement-credential"
        return [{"id": "previous"}]

    monkeypatch.setattr(discovery, "fetch", rotate)
    assert "provider:relay" not in discovery.refresh()
    assert "provider:relay" not in discovery.summary()
    monkeypatch.setattr(discovery, "fetch", lambda p, k: [{"id": "replacement"}])
    assert list(discovery.refresh()["provider:relay"]["models"]) == ["replacement"]


def test_unreadable_account_does_not_break_local_lookup_or_reuse_a_response(home, monkeypatch):
    from sodus import discovery
    providers.upsert(providers.Provider("relay", "catalog", "https://models.invalid", "ACCOUNT"))
    settings = {"harnesses": ["codex"], "providers": ["relay"]}
    config.config_path().write_text(json.dumps({"model_discovery": settings}))
    (home / "codex/models_cache.json").write_text('{"models":[{"slug":"host-model"}]}')
    monkeypatch.setattr(config, "load_secrets", lambda: {"ACCOUNT": "previous-credential"})
    monkeypatch.setattr(discovery, "fetch", lambda p, k: [{"id": "previous-model"}])
    assert "previous-model" in discovery.refresh()["provider:relay"]["models"]

    def unreadable():
        raise PermissionError("credentials unavailable")

    monkeypatch.setattr(config, "load_secrets", unreadable)
    monkeypatch.setattr(discovery, "fetch", lambda *a: pytest.fail("unexpected request"))
    assert list(discovery.view()) == ["codex"]
    assert "host-model" in discovery.refresh()["codex"]["models"]
    assert "previous-model" not in str(discovery.summary())


def test_provider_lists_use_get_and_never_forward_tokens_on_redirect(home):
    import threading
    import urllib.error
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from sodus import discovery

    calls = []
    class Server(BaseHTTPRequestHandler):
        def log_message(self,*a):
            pass

        def do_GET(self):
            calls.append((self.path, self.headers.get("Authorization")))
            if len(calls) == 1:
                self.send_response(302)
                self.send_header("Location", "/other")
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"test-model"}]}')

    with ThreadingHTTPServer(("127.0.0.1",0),Server) as server:
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        provider = providers.Provider("lab","openai",f"http://127.0.0.1:{server.server_port}/v1")
        try:
            with pytest.raises(urllib.error.HTTPError):
                discovery.fetch(provider,"fixture")
            assert calls == [("/v1/models","Bearer fixture")]
            assert discovery.fetch(provider,"fixture")==[{"id":"test-model"}]
            assert len(calls)==2
        finally:
            server.shutdown()
            thread.join(2)


def test_model_catalog_available_in_cli_and_runtime_without_credentials(home, capsys):
    from sodus import project_context
    from sodus.cli import main
    config.config_path().write_text(json.dumps(dict(model_discovery=dict(harnesses=["codex"]))))
    path = home / "codex" / "models_cache.json"
    path.write_text('{"models":[{"slug":"first"}]}')
    assert main(["models","--refresh","--json"]) == 0
    assert "first" in json.loads(capsys.readouterr().out)["codex"]["models"]
    path.write_text('{"models":[{"slug":"second"}]}')
    assert main(["models","--refresh","--json"]) == 0
    assert project_context.runtime()["model_catalog"]["codex"]["added"] == ["second"]


def test_refresh_uses_no_network_for_undeclared_credentials_or_plain_http(home, monkeypatch):
    from sodus import discovery
    monkeypatch.setattr(discovery.urllib.request,"build_opener",lambda *a:pytest.fail("network"))
    with pytest.raises(ValueError):
        discovery.fetch(providers.Provider("test","openai","http://insecure.invalid/v1"),"secret")
    config.config_path().write_text(json.dumps(dict(model_discovery=dict(providers=["deepseek"]))))
    monkeypatch.setattr(config,"load_secrets",lambda:{})
    assert discovery.refresh()["provider:deepseek"]["error"]=="PermissionError"


def test_media_inventory_is_not_generation_authority(home,monkeypatch):
    from sodus import discovery, agents
    providers.upsert(providers.Provider("media","catalog","https://example.invalid","MEDIA"))
    config.config_path().write_text(json.dumps({"model_discovery":{"providers":["media"]}}))
    monkeypatch.setattr(config,"load_secrets",lambda:{"MEDIA":"fixture-media-key"})
    monkeypatch.setattr(discovery,"fetch",lambda p,k: [{"id":"new-video"}])
    assert discovery.refresh()["provider:media"]["kind"]=="catalog"
    assert "new-video" in discovery.view()["provider:media"]["models"]
    assert all(not spec.accepts_protocol("catalog") for spec in agents.SPECS.values())
    assert routes.problems(routes.Route("wrong","codex",("media",),"new-video"))

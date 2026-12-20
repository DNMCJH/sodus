"""Pre-provider upgrades must never move a credential to a different service."""
import json
from pathlib import Path

import pytest

from sodus import config, meter, profiles, providers


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / "sodus"
    root.mkdir()
    monkeypatch.setattr(config, "HOME", root)
    monkeypatch.setattr(config, "LEGACY_AGENTS_DIR", root / "agents")
    monkeypatch.setenv("SODUS_WORKSPACE", "boundary")
    return root


def claude(folder, url, key):
    folder.mkdir(parents=True, exist_ok=True)
    env = {"ANTHROPIC_BASE_URL": url, "ANTHROPIC_AUTH_TOKEN": key}
    (folder / "settings.json").write_text(json.dumps({"env": env}), encoding="utf-8")


def codex(folder, url, key):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.toml").write_text(
        'model = "lab"\nmodel_provider = "test"\n[model_providers.test]\n'
        f'base_url = "{url}"\nexperimental_bearer_token = "{key}"\n', encoding="utf-8"
    )


def test_fresh_setup_never_reads_host_homes_or_previous_sodus_home(home, monkeypatch):
    # Both SDKs already have credentials. Neither is a Sodus migration source.
    other = home.parent / "different"
    claude(other / ".claude", "https://claude.invalid", "host-claude")
    codex(other / ".codex", "https://codex.invalid/v1", "host-codex")
    claude(other / "agents" / "claude", "https://old.invalid", "old-token")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: other))
    monkeypatch.setattr(config, "LEGACY_AGENTS_DIR", other / "agents")
    read = Path.read_text

    def checked_read(path, *args, **kwargs):
        assert not path.is_relative_to(other), f"unrelated config read: {path.name}"
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", checked_read)
    profiles.ensure_ready()
    assert not (home / "secrets.json").exists()
    assert all(".invalid" not in (p.base_url or "") for p in providers.load().values())


@pytest.mark.parametrize("legacy", ["claude", "codex"])
def test_single_protocol_never_enables_another_endpoint(home, legacy):
    url = "https://private.invalid/" + legacy
    folder = home / "agents" / legacy
    (claude if legacy == "claude" else codex)(folder, url, "only-one")
    providers.bootstrap()
    secrets = config.load_secrets()
    destinations = [p.base_url for p in providers.load().values()
                    if providers.secret_value(p, secrets) == "only-one"]
    assert destinations == [url]


@pytest.mark.parametrize("codex_url, other_key", [
    ("https://second.invalid/v1", "other"),
    ("https://first.invalid/second/v1", "other"),
    ("https://first.invalid/v1", "other"),
    ("https://second.invalid/v1", ""),
])
def test_upgrade_binds_each_protocol_to_its_own_credential(home, codex_url, other_key):
    claude(home / "agents" / "claude", "https://first.invalid", "first")
    codex(home / "agents" / "codex", codex_url, other_key)
    profiles.ensure_ready()
    secrets = config.load_secrets()
    table = providers.load()
    assert providers.secret_value(table["relay"], secrets) == "first"
    assert providers.secret_value(table["relay-openai"], secrets) == other_key
    assert table["relay"].key_secret != table["relay-openai"].key_secret
    assert bool(providers.missing(table["relay-openai"], secrets)) == (not other_key)


def test_explicit_same_service_can_still_share_one_credential(home):
    claude(home / "agents" / "claude", "https://same.invalid/", "shared")
    codex(home / "agents" / "codex", "https://same.invalid/v1", "")
    providers.bootstrap()
    secrets = config.load_secrets()
    for name in ("relay", "relay-openai"):
        assert providers.secret_value(providers.get(name), secrets) == "shared"
    assert "shared" not in providers.path().read_text(encoding="utf-8")


def test_existing_secret_does_not_override_or_leak_into_legacy_endpoint(home):
    (home / "secrets.json").write_text(json.dumps({"RELAY_API_KEY":"unrelated"}))
    claude(home / "agents" / "claude", "https://custom.invalid", "selected")
    providers.bootstrap()
    keys = config.load_secrets()
    assert keys["RELAY_API_KEY"] == "unrelated"
    assert providers.secret_value(providers.get("relay"), keys) == "selected"


def test_existing_catalog_is_left_untouched(home):
    # A partial providers.json must continue inheriting its existing routes.
    catalog = '{"example":{"protocol":"openai","key_secret":"RELAY_API_KEY"}}'
    providers.path().write_text(catalog)
    old = '{"RELAY_API_KEY":"keep"}'
    (home / "secrets.json").write_text(old)
    codex(home / "agents" / "codex", "https://new.invalid", "ignore")
    providers.bootstrap()
    assert providers.path().read_text() == catalog
    assert (home / "secrets.json").read_text() == old


def test_linked_legacy_file_is_never_treated_as_internal(home):
    external = home.parent / "another-profile"
    claude(external, "https://elsewhere.invalid", "not-sodus")
    legacy = home / "agents" / "claude"
    legacy.mkdir(parents=True)
    (legacy / "settings.json").hardlink_to(external / "settings.json")
    with pytest.raises(ValueError, match="linked legacy"):
        profiles.ensure_ready()
    assert not providers.path().exists()
    assert not (home / "secrets.json").exists()
    assert (external / "settings.json").read_bytes() == (legacy / "settings.json").read_bytes()


def test_upgrade_does_not_commit_partial_provider_pair_when_secret_write_fails(home, monkeypatch):
    from sodus import handoff
    claude(home / "agents" / "claude", "https://custom.invalid", "new-key")
    secret_path = home / "secrets.json"
    secret_path.write_bytes(b'{"OTHER":"keep"}')
    original = handoff.atomic_write

    def fail_secret(path, *args, **kwargs):
        if path == secret_path:
            raise OSError("simulated disk failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(handoff, "atomic_write", fail_secret)
    with pytest.raises(OSError, match="simulated disk failure"):
        profiles.ensure_ready()
    assert not providers.path().exists()
    assert secret_path.read_bytes() == b'{"OTHER":"keep"}'
    assert (home / "agents" / "claude" / "settings.json").is_file()
    monkeypatch.setattr(handoff, "atomic_write", original)
    profiles.ensure_ready()
    assert providers.secret_value(providers.get("relay"), config.load_secrets()) == "new-key"


@pytest.mark.parametrize("base", [
    None, "http://127.0.0.1:8080/v1", "https://private.invalid/v1",
    "https://api.deepseek.com:444/v1", "http://api.deepseek.com",
])
def test_deepseek_meter_never_sends_a_custom_endpoint_key_to_the_official_api(home, monkeypatch, base):
    provider = providers.Provider("lab", "deepseek", base, "LAB_KEY", meter="deepseek")
    monkeypatch.setattr(meter, "_get_json", lambda *a: pytest.fail("wrong credential destination"))
    assert meter.read(provider, {"LAB_KEY": "test-only"}) is None


@pytest.mark.parametrize("reader", ["relay", "deepseek"])
def test_no_remote_meter_for_local_or_disallowed_provider(home, monkeypatch, reader):
    provider = providers.Provider("lab", "deepseek", "https://api.deepseek.com/v1", "LAB_KEY", meter=reader)
    monkeypatch.setattr(meter, "_get_json", lambda *a: pytest.fail("unexpected remote meter"))
    for policy in [
        {"billing":{"lab":"local"}, "allowed_providers":["lab"], "included_only": True},
        {"allowed_providers":["other"]},
    ]:
        config.config_path().write_text(json.dumps({"routing":policy}))
        assert meter.read(provider, {"LAB_KEY":"test-only"}) is None


@pytest.mark.parametrize("base", [None, "https://api.deepseek.com/v1", "https://api.deepseek.com:443/"])
def test_authorized_deepseek_account_still_reports_balance(home, monkeypatch, base):
    provider = providers.Provider("deepseek", "deepseek", base, "DEEPSEEK_API_KEY", meter="deepseek")
    seen = []

    def capture(url, token):
        seen.append((url, token))
        return {"balance_infos": [{"currency":"CNY", "total_balance":"12.34"}]}

    monkeypatch.setattr(meter, "_get_json", capture)
    assert meter.read(provider, {"DEEPSEEK_API_KEY": "fixture"}).value == pytest.approx(12.34)
    assert seen == [("https://api.deepseek.com/user/balance", "fixture")]

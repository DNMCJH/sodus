"""Workspace-specific Claude rules must not become shared profile defaults."""
import json
from pathlib import Path

import pytest

from sodus import agents, config, dispatch, providers, routes


@pytest.fixture
def scope(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(config, "HOME", home)
    config.ensure_dirs()
    root = tmp_path / "work"
    root.mkdir()
    source = tmp_path / "input sheet.txt"
    source.write_text("source")
    rule = {"cwd": str(root), "provider": "p", "read": [str(source)], "edit": ["output.txt"]}
    settings = {"harnesses": {"claude": {"file_access": [rule]}}}
    monkeypatch.setattr(config, "load_config", lambda: settings)
    providers.upsert(providers.Provider("p", providers.ANTHROPIC))
    routes.upsert(routes.Route("write-one", "claude", ("p",)))
    return root, source, rule


def test_grant_is_bound_to_one_directory_and_provider(scope):
    from sodus import file_access
    root, source, rule = scope
    assert file_access.rules(root.parent, "p") == []
    assert file_access.rules(root, "other") == []
    expected = "//" + source.drive[:1].lower() + source.as_posix()[len(source.drive):] if source.drive else "/" + source.as_posix()
    assert file_access.rules(root, "p") == [f"Read({expected})", "Edit(./output.txt)"]
    assert not (root / "output.txt").exists()


@pytest.mark.parametrize("bad", ["../other.txt", "wild*", ".git/config", ".claude/settings.json",
                                 "tmp?x", "file) Bash(*)", "", "/absolute", "a\nb", ".env"])
def test_invalid_grants_fail_closed(scope, bad):
    from sodus import file_access
    root, _, rule = scope
    rule["edit"] = [bad]
    with pytest.raises(ValueError):
        file_access.rules(root, "p")


def test_grant_change_invalidates_dispatch_and_resume(scope, monkeypatch):
    root, _, rule = scope
    spec = agents.get("claude")
    provider = providers.get("p")
    monkeypatch.setattr(dispatch.capabilities, "local_version", lambda _: "test")
    a = dispatch.route_id("write-one")
    b = dispatch.session_identity(spec, provider, "default", root)
    rule["edit"] = []
    assert a != dispatch.route_id("write-one")
    assert b != dispatch.session_identity(spec, provider, "default", root)


def test_temporary_settings_only_apply_to_managed_work(scope, tmp_path):
    from sodus import file_access
    from dataclasses import replace
    root, _, _ = scope
    spec = agents.get("claude")
    native = replace(spec, native=True)
    for agent, readonly, kind in [(spec, True, "work"), (spec, False, "review"),
                                  (native, False, "work"), (agents.get("codex"), False, "work")]:
        assert file_access.settings(agent, "p", root, tmp_path, readonly=readonly, kind=kind) is None
    path = file_access.settings(spec, "p", root, tmp_path, readonly=False, kind="work")
    data = json.loads(path.read_text(encoding="utf8"))
    assert data == {"permissions": {"allow": file_access.rules(root, "p")}}
    assert path.parent == tmp_path
    assert not (root / ".claude").exists()


def test_malformed_input_never_generates_partial_allowlist(scope, tmp_path):
    from sodus import file_access
    root, source, row = scope
    row["read"].append(str(source.parent / "missing.txt"))
    with pytest.raises(ValueError, match="input missing"):
        file_access.settings(agents.get("claude"), "p", root, tmp_path, readonly=False, kind="work")
    assert not list(tmp_path.glob("file-access*.json"))


def test_unrelated_workspace_does_not_break_session_identity(scope):
    root, _, rule = scope
    spec = agents.get("claude")
    provider = providers.get("p")
    original = dispatch.session_identity(spec, provider, "default", root.parent)
    queue = dispatch.route_id("write-one", cwd=root.parent)
    rule["edit"] = ["other.txt"]
    assert dispatch.session_identity(spec, provider, "default", root.parent) == original
    config.load_config()["harnesses"]["claude"]["file_access"].clear()
    assert dispatch.route_id("write-one", cwd=root.parent) == queue
    assert dispatch.session_identity(spec, provider, "default", root.parent) == original


def test_unavailable_reference_does_not_break_review_identity(scope):
    root, source, rule = scope
    source.unlink()
    assert dispatch.session_identity(agents.get("claude"), providers.get("p"), "default", root)


def test_fallback_does_not_reuse_first_provider_settings(scope, tmp_path):
    from sodus import file_access
    root, _, rule = scope
    config.load_config()["harnesses"]["claude"]["file_access"].append(
        {**rule, "provider":"other", "edit":["second.txt"]})
    paths = [file_access.settings(agents.get("claude"), name, root, tmp_path,
                                  readonly=False, kind="work") for name in ("p", "other")]
    assert paths[0] != paths[1]
    assert "second.txt" not in paths[0].read_text(encoding="utf8")
    assert "output.txt" not in paths[1].read_text(encoding="utf8")

"""A bare `sodus run` uses the configured default route."""

from __future__ import annotations

import json

import pytest

from sodus import config


def test_default_route_requires_an_explicit_choice(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="unset.*sodus setup"):
        config.default_route()


def test_default_route_reads_routing_default(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    (tmp_path / "config.json").write_text(
        json.dumps({"routing": {"default": "sol"}}), encoding="utf-8"
    )
    assert config.default_route() == "sol"


def test_default_route_rejects_junk_values(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    (tmp_path / "config.json").write_text(
        json.dumps({"routing": {"default": 123}}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="invalid.*sodus setup"):
        config.default_route()

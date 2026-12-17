"""Use isolated host homes. Never grant additional rights or replace personal guidance."""

import json
from pathlib import Path

import pytest

from sodus import agents_rules, config, handoff
from sodus.cli import main


@pytest.fixture
def guide(tmp_path, monkeypatch, capsys):
    state = tmp_path / "sodus"
    monkeypatch.setattr(config, "HOME", state)
    for key in ("SODUS_ROLE", "SODUS_DEPTH", "SODUS_RUN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "harness_home", lambda vendor: tmp_path / vendor)
    for host in config.HARNESS_VENDORS:
        (tmp_path / host).mkdir()
    def invoke(*options, ok=True):
        rc = main(["mcp", "guidance", *options])
        capture = capsys.readouterr()
        assert rc == (0 if ok else 1), capture.err
        assert "PERSONAL" not in capture.out + capture.err
        return json.loads(capture.out) if capture.out.strip() else None
    return invoke


@pytest.mark.parametrize("uninstall", [False, True])
@pytest.mark.parametrize("damage", ["missing", "reversed", "repeated", "custom"])
def test_existing_rule_rejects_ambiguous_markers_without_truncating(guide, tmp_path, uninstall, damage):
    p = tmp_path / "codex" / "AGENTS.md"
    start, end = agents_rules.START_MARKER, agents_rules.END_MARKER
    block = {"missing": start, "reversed": end+"\n"+start,
             "repeated": start+"\n"+start+"\n"+end, "custom": start+"\nPERSONAL\n"+end}[damage]
    original = ("first\r\n"+block+"\r\nPERSONAL suffix\r\n").encode()
    p.write_bytes(original)
    result = agents_rules.install("codex", uninstall=uninstall)
    assert p.read_bytes() == original
    assert result["failed"] and not result["installed"]


def test_existing_rule_retains_bom_crlf_and_no_final_newline(guide, tmp_path):
    p = tmp_path / "claude" / "CLAUDE.md"
    original = "\ufeff## Sodus\r\nPERSONAL".encode()
    p.write_bytes(original)
    assert not agents_rules.install("claude")["failed"]
    first = p.read_bytes()
    assert first.startswith(original) and b"\n" not in first.replace(b"\r\n", b"")
    assert not agents_rules.install("claude")["failed"] and p.read_bytes() == first
    assert not agents_rules.install("claude", uninstall=True)["failed"]
    assert p.read_bytes() == original


def test_preview_reads_host_flags_without_creating_files(guide, tmp_path):
    old = tmp_path / "dsh" / "AGENTS.md"
    old.write_text("<!-- sodus-entry: old -->\nsodus 0.9.0\nsodus run t --route sol\nPERSONAL")
    before = old.read_bytes()
    data = guide()
    by_name = {x["host"]: x for x in data["hosts"]}
    assert set(by_name) == set(config.HARNESS_VENDORS)
    assert by_name["agy"]["state"] == "unverified_location"
    assert by_name["pi"]["state"] == "missing_file"
    assert by_name["dsh"]["state"] == "legacy_conflict"
    assert set(by_name["dsh"]["signals"]) >= {"legacy_entry", "pinned_version", "fixed_route"}
    assert "preview" not in by_name["dsh"]
    guide("--host", "dsh", "--apply", "wrong", ok=False)
    assert old.read_bytes() == before and not (tmp_path / "sodus").exists()


@pytest.mark.parametrize("original", ["PERSONAL", "\ufeff# 我的规则\r\nPERSONAL\r\n", "PERSONAL\n"])
def test_guidance_roundtrip_and_idempotence(guide, tmp_path, original, monkeypatch):
    p = tmp_path / "opencode" / "AGENTS.md"
    p.write_bytes(original.encode())
    args = ["--host", "opencode"]
    first = guide(*args)["hosts"][0]
    assert first["state"] == "available" and p.read_bytes() == original.encode()
    assert guide(*args, "--apply", first["preview"])["hosts"][0]["applied"]
    saved = p.read_bytes()
    assert saved.startswith(original.encode()) and b"sodus_context" in saved
    assert b"--route" not in saved and b"0.20" not in saved
    if "\r" in original:
        assert b"\n" not in saved.replace(b"\r\n", b"")
    assert guide(*args)["hosts"][0]["state"] == "current"
    monkeypatch.setattr(agents_rules, "GUIDANCE", agents_rules.GUIDANCE + " Test change.")
    update = guide(*args)["hosts"][0]
    assert update["state"] == "outdated"
    guide(*args, "--apply", update["preview"])
    assert p.read_bytes().count(b"Test change.") == 1
    undo = guide(*args, "--remove")["hosts"][0]
    guide(*args, "--remove", "--apply", undo["preview"])
    assert p.read_bytes() == original.encode() and list(p.parent.iterdir()) == [p]


def test_stale_preview_role_and_user_edits_block_writes(guide, tmp_path, monkeypatch):
    args = ["--host", "codex"]
    p = tmp_path / "codex" / "AGENTS.md"
    p.write_text("PERSONAL")
    key = guide(*args)["hosts"][0]["preview"]
    with monkeypatch.context() as patch:
        patch.setenv("SODUS_DEPTH", "1")
        guide(*args, "--apply", key, ok=False)
    p.write_text("PERSONAL edited")
    guide(*args, "--apply", key, ok=False)
    assert p.read_bytes() == b"PERSONAL edited"
    key = guide(*args)["hosts"][0]["preview"]
    guide(*args, "--apply", key)
    damaged = p.read_bytes().replace(b"sodus_context", b"PERSONAL custom")
    p.write_bytes(damaged)
    for suffix in ([], ["--remove"]):
        state = guide(*args, *suffix)["hosts"][0]
        assert state["state"] == "modified" and "preview" not in state
        guide(*args, *suffix, "--apply", key, ok=False)
    assert p.read_bytes() == damaged


def test_failed_replace_keeps_original(guide, tmp_path, monkeypatch):
    p = tmp_path / "pi" / "AGENTS.md"
    p.write_text("PERSONAL")
    key = guide("--host", "pi")["hosts"][0]["preview"]
    def fail(*args):
        raise OSError("simulated")
    monkeypatch.setattr(handoff.os, "replace", fail)
    guide("--host", "pi", "--apply", key, ok=False)
    assert p.read_bytes() == b"PERSONAL" and list(p.parent.iterdir()) == [p]


def test_new_guidance_and_handshake_share_the_same_rule(guide):
    from sodus import mcp

    reply = mcp.handle_message({"jsonrpc": "2.0", "method": "initialize", "params": {}, "id": 1})
    assert guide()["guidance"] in reply["result"]["instructions"]


def test_removing_block_does_not_merge_personal_lines(guide, tmp_path):
    path = tmp_path / "codex" / "AGENTS.md"
    path.write_bytes(b"PERSONAL one")
    args = ["--host", "codex"]
    key = guide(*args)["hosts"][0]["preview"]
    guide(*args, "--apply", key)
    path.write_bytes(path.read_bytes() + b"PERSONAL two\n")
    undo = guide(*args, "--remove")["hosts"][0]["preview"]
    guide(*args, "--remove", "--apply", undo)
    assert path.read_bytes() == b"PERSONAL one\nPERSONAL two\n"


def test_malformed_decision_block_also_blocks_new_guidance(guide, tmp_path):
    path = tmp_path / "dsh" / "AGENTS.md"
    before = (agents_rules.START_MARKER + "\nPERSONAL suffix").encode()
    path.write_bytes(before)
    assert guide("--host", "dsh")["hosts"][0]["state"] == "invalid_block"
    assert main(["handoff", "install-rules", "--host", "dsh"]) == 1
    assert path.read_bytes() == before


def test_apply_target_is_bound_to_host_and_operation(guide, tmp_path):
    for name in ("codex", "pi"):
        (tmp_path / name / "AGENTS.md").write_bytes(b"PERSONAL")
    digest = guide("--host", "codex")["hosts"][0]["preview"]
    guide("--host", "pi", "--apply", digest, ok=False)
    guide("--apply", digest, ok=False)
    guide("--host", "codex", "--remove", "--apply", digest, ok=False)
    for name in ("codex", "pi"):
        assert (tmp_path / name / "AGENTS.md").read_bytes() == b"PERSONAL"



def test_legacy_bounded_migration_never_touches_user_decisions(guide, tmp_path):
    file = tmp_path / "dsh" / "AGENTS.md"
    original = ("\ufeffPERSONAL top\r\n<!-- sodus-entry: updated 2026-11-11; remove this whole block to uninstall -->\r\n"
                "## sodus\r\n- sodus 0.9.0（2026-11-11 从 nodus 全面改名）\r\n"
                "- 派活（推荐 CLI）：sodus run <task-id> --route sol --cwd here\r\n"
                "- 约束：PERSONAL 必须确认\r\n" + agents_rules.RULE_TEXT + "\r\n"
                + agents_rules.START_MARKER + "\r\n" + agents_rules.RULE_TEXT + "\r\n"
                + agents_rules.END_MARKER + "\r\n## PERSONAL\r\n- sodus 0.9.0\r\n").encode()
    file.write_bytes(original)
    args = ["--host","dsh","--legacy"]
    proposal = guide(*args)["hosts"][0]
    assert file.read_bytes() == original
    assert {x["kind"] for x in proposal["changes"]} >= {"version","route_example","duplicate","keep_policy"}
    guide(*args, "--apply",proposal["preview"])
    data = file.read_bytes()
    assert data.count(b"0.9.0")==1 and b"--route sol" not in data
    assert data.count(agents_rules.RULE_TEXT.encode())==1 and "PERSONAL 必须确认".encode() in data
    assert not data.replace(b"\r\n", b"").count(b"\n")
    assert "preview" not in guide(*args)["hosts"][0]
    undo = guide(*args,"--remove")["hosts"][0]
    file.write_bytes(data+b"PERSONAL")
    guide(*args,"--remove","--apply",undo["preview"],ok=False)
    assert file.read_bytes()==data+b"PERSONAL"
    file.write_bytes(data)
    guide(*args,"--remove","--apply",undo["preview"])
    assert file.read_bytes()==original


def test_mixed_legacy_without_recognized_marker_never_rewrites(guide,tmp_path):
    file = tmp_path / "opencode" / "AGENTS.md"
    file.write_text("sodus 0.9.0 PERSONAL\nsodus run --route sol")
    item = guide("--host","opencode","--legacy")["hosts"][0]
    assert "preview" not in item
    assert "PERSONAL" in file.read_text()

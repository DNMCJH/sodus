"""A new local session can resume from the project name without importing a transcript."""
import json
import subprocess
from pathlib import Path

import pytest

from sodus import config, handoff
from sodus.cli import main


SID = "310a9ef8-47de-4c76-a832-a1337186babb"
QUOTE = "Only count the last paid state"


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "state"
    home.mkdir()
    monkeypatch.setattr(config, "HOME", home)
    monkeypatch.setenv("SODUS_WORKSPACE", "clean")
    for key in ("SODUS_RUN", "SODUS_DEPTH", "SODUS_ROLE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    root = tmp_path / "Projects" / "Orders"
    root.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "HANDOFF.md").write_text("---\nhead: 0000000\n---\n# Orders\nKeep originals.\n" + "x"*4000)
    handoff.register_project(root, name="Orders")
    source = tmp_path / "codex" / "sessions" / "2030" / "01" / "01" / f"rollout-sample-{SID}.jsonl"
    source.parent.mkdir(parents=True)
    source.write_bytes((
        json.dumps({"type":"session_meta","payload":{"id":SID,"cwd":str(root.parent)}}) + "\n" +
        json.dumps({"type":"response_item","payload":{"type":"message","role":"user",
            "content":[{"type":"input_text","text":"unrelated details\n"+QUOTE+"\nprivate material"}]}}) + "\n" +
        json.dumps({"type":"response_item","payload":{"type":"message","role":"assistant",
            "content":[{"type":"output_text","text":"invented claim"}]}}) + "\n"
    ).encode())
    return root, source


def pin(*extra):
    return main(["handoff","pin","Orders","--session",SID,"--quote",QUOTE,*extra])


def take(capsys, *extra):
    capsys.readouterr()
    assert main(["handoff","take","orders","--json",*extra]) == 0
    data = capsys.readouterr().out
    assert "unrelated details" not in data and "private material" not in data
    return json.loads(data)


def test_find_from_parent_and_bound_user_quote(project, capsys):
    root, source = project
    assert pin() == 1
    assert pin("--shared-parent") == 0
    assert pin("--shared-parent") == 0
    assert QUOTE not in str(take(capsys))
    result = take(capsys, "--quotes")
    assert result["root"] == str(root.resolve())
    assert "Do not search host storage" in result["guidance"]
    assert "Stop when answered" in result["guidance"]
    assert result["handoff"]["truncated"] and "Keep originals" in result["handoff"]["preview"]
    assert result["handoff"]["head_check"] == "unknown"
    item, = result["sources"]
    assert item["text"] == QUOTE and item["session"] == SID and item["state"] == "verified"
    with source.open("ab") as f:
        f.write(b'{"type":"unrelated"}\n')
    assert take(capsys, "--quotes")["sources"] == [item]
    assert QUOTE not in "".join(p.read_text() for p in config.state_dir().rglob("*.json"))
    assert main(["handoff","unpin","Orders","--session",SID]) == 0
    assert take(capsys, "--quotes")["sources"] == []


def test_project_resolution_precedes_read_and_source_is_not_a_command(project, capsys):
    root, source = project
    assert main(["handoff","pin","Orders","--session",SID,"--quote","invented claim","--shared-parent"]) == 1
    assert pin("--shared-parent") == 0
    other = root.parent / "second"
    other.mkdir()
    handoff.register_project(other, name="orders")
    capsys.readouterr()
    assert main(["handoff","take","Orders","--quotes"]) == 1
    out, err = capsys.readouterr()
    assert "ambiguous" in err and QUOTE not in out


def test_changed_source_and_missing_handoff_do_not_claim_success(project, capsys):
    root, source = project
    assert pin("--shared-parent") == 0
    source.write_bytes(source.read_bytes().replace(b"paid", b"VOID"))
    changed = take(capsys,"--quotes")
    assert changed["sources"][0]["state"] == "unavailable"
    assert not changed["sources"][0].get("text") and "VOID" not in str(changed)
    source.unlink()
    assert take(capsys,"--quotes")["sources"][0]["state"] == "unavailable"
    (root / "HANDOFF.md").unlink()
    assert take(capsys)["handoff"]["state"] == "missing"


def test_worker_and_whitelist_boundaries(project, capsys, monkeypatch):
    root, _ = project
    assert pin("--shared-parent") == 0
    monkeypatch.setattr(config, "session_roots", lambda: [root])
    assert take(capsys, "--quotes")["sources"][0]["state"] == "unavailable"
    monkeypatch.setenv("SODUS_ROLE","worker")
    assert pin("--shared-parent") == 1
    assert main(["handoff","take","Orders","--quotes"]) == 1


def test_resumed_copy_preserves_pins_and_reports_excerpt_scope(project, capsys):
    root, source = project
    assert pin("--shared-parent") == 0
    copy = source.with_name(f"rollout-new-{SID}.jsonl")
    copy.write_bytes(source.read_bytes() + b'{"type":"appended"}\n')
    item, = take(capsys, "--quotes")["sources"]
    assert item["state"] == "verified" and item["text"] == QUOTE
    assert item["scope"] == "shared_parent" and item["partial"] is True
    assert pin("--shared-parent") == 0
    assert take(capsys)["source_count"] == 1


def test_parent_repository_must_not_take_over_a_registered_folder(tmp_path, project, capsys):
    root, source = project
    standalone = tmp_path / "standalone" / "work"
    standalone.mkdir(parents=True)
    handoff.register_project(standalone, name="other")
    subprocess.run(["git", "init", "-q", str(standalone.parent)], check=True)
    (standalone.parent / "HANDOFF.md").write_text("PRIVATE SIBLING")
    capsys.readouterr()
    assert main(["handoff","take","other"]) == 1
    assert "PRIVATE SIBLING" not in str(capsys.readouterr())


def test_compare_head_only_with_front_matter_and_machine_block(project, capsys, monkeypatch):
    root, _ = project
    active = "1"*40
    monkeypatch.setattr(handoff, "git", lambda *a:active)
    doc = root / "HANDOFF.md"
    doc.write_text("# Example\nhead: " + active + "\n")
    assert take(capsys)["handoff"]["head_check"] == "unknown"
    doc.write_text("---\nhead: " + active + "\n---\n" + handoff.START + "\nhead: " + "2"*40 + "\n" + handoff.END)
    assert take(capsys)["handoff"]["head_check"] == "conflict"


def test_check_requires_current_git_head_and_verifies_privately(project, capsys):
    root, source = project
    doc = root / "HANDOFF.md"
    cmd = ["handoff", "take", "Orders", "--check"]
    assert pin("--shared-parent") == 0
    capsys.readouterr()
    assert main(cmd + ["--json"]) == 1
    assert json.loads(capsys.readouterr().out)["handoff"]["head_check"] == "unknown"
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.org",
                    "commit", "--allow-empty", "--no-gpg-sign", "-qm", "Initial"], check=True)
    head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    for content, expected in [
        ("# Orders", "unknown"),
        ("---\nhead: 0000000\n---\n", "changed"),
        (f"---\nhead: {head}\nhead: 0000000\n---\n", "conflict"),
    ]:
        doc.write_text(content)
        assert main(cmd + ["--json"]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["handoff"]["head_check"] == expected and result["ok"] is False

    doc.write_text(f"---\nhead: {head[:12]}\n---\n# Orders")
    result = take(capsys, "--check")
    assert result["ok"] and result["verified_count"] == 1 and result["sources"] == []
    assert QUOTE not in str(result) and SID not in str(result)
    assert main(cmd) == 0
    output = capsys.readouterr().out
    assert "1/1" in output and QUOTE not in output and SID not in output
    assert take(capsys, "--check", "--quotes")["sources"][0]["text"] == QUOTE

    source.write_bytes(source.read_bytes().replace(QUOTE.encode(), b"changed"))
    assert main(cmd + ["--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["verified_count"] == 0 and result["source_count"] == 1
    assert main(cmd + ["--quotes"]) == 1
    assert "0/1" in capsys.readouterr().out
    assert take(capsys, "--quotes")["sources"] == [{"state": "unavailable"}]


def test_check_plain_directory_requires_nonblank_handoff(tmp_path, project, capsys):
    root = tmp_path / "plain"
    root.mkdir()
    handoff.register_project(root, name="plain")
    cmd = ["handoff", "take", "plain", "--json"]
    capsys.readouterr()
    doc = root / "HANDOFF.md"
    for content in (None, " \n\t"):
        if content is not None:
            doc.write_text(content)
        assert main(cmd) == 0
        assert "ok" not in json.loads(capsys.readouterr().out)
        assert main(cmd + ["--check"]) == 1
        assert json.loads(capsys.readouterr().out)["handoff"]["state"] == "missing"
    doc.write_text("Continue Orders")
    assert main(cmd + ["--check"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

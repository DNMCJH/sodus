"""Sessions across vendors: read any of the three, continue or branch any of them."""

from __future__ import annotations

import json

import pytest
import zstandard

from sodus import agents, config, db, providers, sessions
from sodus.sessions import claude, codex, dsh, model

NOW = 1_791_000_000_000


# ---- fixtures ----------------------------------------------------------


def make_dsh(root, project: str, sid: str, cwd: str, title: str = "标题") -> None:
    rows = [
        {"type": "session", "version": 4, "id": sid, "createdAt": NOW, "cwd": cwd},
        {"type": "session/title", "seq": 1, "time": NOW, "data": {"title": title}},
        {
            "type": "user/message",
            "seq": 2,
            "time": NOW + 1000,
            "data": {
                "content": [{"type": "text", "text": "看看 https://example.com/x"}],
                "source": {"kind": "user"},
            },
        },
        {
            "type": "user/message",
            "seq": 3,
            "time": NOW + 2000,
            "data": {
                "content": [{"type": "text", "text": "系统提醒噪音"}],
                "source": {"kind": "system-reminder"},
            },
        },
        {
            "type": "assistant/message",
            "seq": 4,
            "time": NOW + 3000,
            "data": {
                "message": {
                    "content": [
                        {"type": "reasoning", "text": "内部推理"},
                        {"type": "text", "text": "好了。"},
                    ]
                }
            },
        },
    ]
    folder = root / project / sid
    folder.mkdir(parents=True, exist_ok=True)
    payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
    with (folder / dsh.FILENAME).open("wb") as f:
        with zstandard.ZstdCompressor().stream_writer(f) as writer:
            writer.write(payload.encode("utf-8"))


def make_claude(projects, slug: str, sid: str, cwd: str, text: str = "写个文件") -> None:
    folder = projects / slug
    folder.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "type": "user",
            "timestamp": "2026-10-20T10:00:00.000Z",
            "cwd": cwd,
            "sessionId": sid,
            "message": {"role": "user", "content": text},
        },
        {
            "type": "assistant",
            "timestamp": "2026-10-20T10:00:05.000Z",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "想一下"},
                    {"type": "text", "text": "好了。"},
                ],
            },
        },
        {
            "type": "user",
            "timestamp": "2026-10-20T10:00:06.000Z",
            "isSidechain": True,
            "message": {"role": "user", "content": "子代理的悄悄话"},
        },
    ]
    (folder / f"{sid}.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
    )


def make_codex(sessions_root, sid: str, cwd: str, text: str = "写个文件") -> None:
    folder = sessions_root / "2026" / "10" / "20"
    folder.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "timestamp": "2026-10-20T10:00:00.000Z",
            "type": "session_meta",
            "payload": {"session_id": sid, "cwd": cwd},
        },
        {
            "timestamp": "2026-10-20T10:00:01.000Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": "系统指令"}],
            },
        },
        {
            "timestamp": "2026-10-20T10:00:02.000Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": text}],
            },
        },
        {
            "timestamp": "2026-10-20T10:00:03.000Z",
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "好了。"}],
            },
        },
    ]
    (folder / f"rollout-2026-10-20T10-00-00-{sid}.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
    )


@pytest.fixture()
def world(tmp_path, monkeypatch):
    home = tmp_path / "sodus"
    home.mkdir()
    monkeypatch.setattr(config, "HOME", home)
    dsh_root = tmp_path / "dshsessions"
    dsh_root.mkdir()
    monkeypatch.setattr(dsh, "ROOT", dsh_root)
    monkeypatch.setattr(config, "session_roots", lambda: [])

    claude_projects = home / "profiles" / "default" / "claude" / "relay" / "projects"
    codex_sessions = home / "profiles" / "default" / "codex" / "relay-openai" / "sessions"
    # only the fixture's stores: the real ones on this machine must not leak in
    monkeypatch.setattr(claude, "roots", lambda: [(claude_projects, "default", "relay")])
    monkeypatch.setattr(codex, "roots", lambda: [(codex_sessions, "default", "relay-openai")])

    make_claude(claude_projects, "D--work-demo", "aaaa1111-0000-7000-8000-000000000001",
                "D:\\work\\demo")
    make_codex(codex_sessions, "bbbb2222-0000-7000-8000-000000000002", "D:\\work\\demo")
    make_dsh(dsh_root, "--D-work-demo--", "session-cccc3333", "D:\\work\\demo")
    return type("World", (), {"home": home, "dsh": dsh_root, "claude": claude_projects})


# ---- read --------------------------------------------------------------


def test_every_vendor_shows_up_in_one_list(world):
    rows = sessions.list_all()
    assert {s.vendor for s in rows} == {"claude", "codex", "dsh"}
    assert len(rows) == 3


def test_search_reports_unavailable_source_without_private_errors(world, monkeypatch, capsys):
    from sodus.cli import build_parser
    def denied(*a, **kw):
        raise PermissionError("private folder")
    monkeypatch.setattr(claude, "scan", denied)
    args = build_parser().parse_args(["debug", "sessions", "--query", "nothing123"])
    assert args.func(args) == 0
    captured = capsys.readouterr()
    assert "claude" in captured.err and "unavailable" in captured.err
    assert "private folder" not in captured.err
    assert "(no sessions match)" not in captured.out
    with pytest.raises(ValueError, match="unavailable"):
        sessions.find("claude:aaaa1111")


def test_native_session_has_latest_run_and_deleted_history_is_not_duplicated(world):
    for stamp in [1, 2]:
        task = db.create_task("task", title=f"version-{stamp}")
        for sid in ["session-cccc3333", "session-dead9999"]:
            r = db.create_run(task["id"], "dsh", "D:\\work\\demo")
            db.update_run(r["id"], status="completed", started_at=stamp,
                          session_ref_json=json.dumps({"provider": "dsh", "session_id": sid}))
    assert sessions.find("dsh:cccc3333").title == "version-2"
    assert sessions.find("dsh:dead9999").run_id == r["id"]


def test_orphan_obeys_vendor_and_directory_scope(world, tmp_path, monkeypatch):
    task = db.create_task("task")
    r = db.create_run(task["id"], "codex", str(tmp_path / "unrelated"))
    db.update_run(r["id"], session_ref_json=json.dumps({"provider":"codex", "session_id":"only-codex"}))
    with pytest.raises(ValueError, match="not found"):
        sessions.find("claude:only-codex")
    monkeypatch.setattr(config, "session_roots", lambda: [(tmp_path / "allowed").resolve()])
    assert not sessions.list_all()
    with pytest.raises(ValueError, match="not found"):
        sessions.find("codex:only-codex")


def test_corrupt_dsh_file_does_not_hide_healthy_results(world, capsys):
    from sodus.cli import build_parser
    bad = world.dsh / "bad"
    bad.mkdir()
    (bad / dsh.FILENAME).write_bytes(b"broken")
    args = build_parser().parse_args(["debug", "sessions", "--vendor", "dsh", "--json"])
    assert args.func(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["coverage"]["dsh"]["state"] == "partial"
    assert data["coverage"]["dsh"]["errors"] == 1
    assert [s["id"] for s in data["items"]] == ["session-cccc3333"]
    assert "path" not in data["items"][0]


def test_mcp_native_lookup_only_returns_this_directory_and_no_transcript(world, tmp_path, monkeypatch):
    from sodus import mcp
    monkeypatch.chdir(tmp_path)
    make_dsh(world.dsh, "one", "session-allowed", str(tmp_path), title="orders-test")
    make_dsh(world.dsh, "two", "session-elsewhere", str(tmp_path / "other"), title="orders-test")
    query = {"native_history": True, "query": "orders-test", "vendor": "dsh"}
    response = mcp.call_tool("sodus_work", query.copy())
    assert not response["isError"]
    info = json.loads(response["content"][0]["text"])
    assert [item["id"] for item in info["items"]] == ["session-allowed"]
    assert set(info["items"][0]) == {"vendor", "id", "title", "source", "run_id", "updated_at"}
    assert info["coverage"]["dsh"]["state"] == "ok"
    assert mcp.call_tool("sodus_work", {**query, "cwd":str(tmp_path / "other")})["isError"]
    assert mcp.call_tool("sodus_work", {**query, "query":" "})["isError"]
    monkeypatch.setenv("SODUS_ROLE","worker")
    assert mcp.call_tool("sodus_work", query.copy())["isError"]


def test_corrupt_jsonl_keeps_siblings_but_discloses_gap(world):
    (world.claude / "bad.jsonl").write_text("not json\n[]\n", encoding="utf8")
    view = {}
    rows = sessions.list_all(vendor="claude", coverage=view)
    assert len(rows) == 1
    assert view["claude"]["state"] == "partial"


def test_same_vendor_and_id_cannot_attach_a_different_workspaces_title(world, tmp_path):
    original = tmp_path / "project-a"
    original.mkdir()
    make_dsh(world.dsh, "a", "session-shared", str(original), title="original title")
    task = db.create_task("other", title="unrelated private title")
    run = db.create_run(task["id"], "dsh", str(tmp_path / "project-b"))
    db.update_run(run["id"], session_ref_json=json.dumps(
        {"provider":"dsh","session_id":"session-shared","cwd":str(tmp_path / "project-b")}))
    item, = sessions.list_all(cwd=original, vendor="dsh", include_orphans=False)
    assert item.title == "original title" and not item.run_id


def test_lookup_stays_in_its_folder_before_picking_newest_thread(world, tmp_path):
    import os
    here = tmp_path / "a"
    here.mkdir()
    for directory in ("a", "b"):
        make_dsh(world.dsh, directory, "session-same", str(tmp_path / directory), title=directory)
    os.utime(world.dsh / "a" / "session-same" / dsh.FILENAME, (100, 100))
    item, = sessions.list_all(cwd=here, vendor="dsh", include_orphans=False)
    assert item.title == "a"


def test_scoped_dsh_lookup_does_not_decompress_unrelated_bodies(world, tmp_path, monkeypatch):
    make_dsh(world.dsh, "here", "session-target", str(tmp_path))
    calls = []
    actual = dsh._load
    def trace(path):
        calls.append(path.parent.name)
        return actual(path)
    monkeypatch.setattr(dsh, "_load", trace)
    item, = sessions.list_all(cwd=tmp_path, vendor="dsh", include_orphans=False)
    assert calls == [item.id] == ["session-target"]


@pytest.mark.parametrize("vendor", ["codex", "claude"])
def test_scoped_search_stops_at_first_conclusive_directory(world, tmp_path, monkeypatch, vendor):
    root, _, _ = sessions.SOURCES[vendor].roots()[0]
    path = root / "rollout-extra.jsonl"
    here = str(tmp_path)
    def header(cwd):
        if vendor == "codex":
            return {"type":"session_meta", "payload":{"id":"test", "cwd":cwd}}
        return {"type":"attachment", "attachment":{"snapshot":{"workingDirectory":cwd}}}
    marker = "must-not-decode-other-body"
    def save(first, second):
        rows = [{"type":"preamble"}, header(first), {"type":"note","text":marker}, header(second)]
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
    calls = []
    original = json.loads
    def track(s, *args, **kw):
        if isinstance(s, str) and marker in s:
            calls.append(True)
        return original(s, *args, **kw)
    monkeypatch.setattr(json, "loads", track)
    save(str(tmp_path / "other"), here)
    assert not sessions.list_all(cwd=tmp_path, vendor=vendor, include_orphans=False)
    assert calls == []
    save(here, str(tmp_path / "other"))
    item, = sessions.list_all(cwd=tmp_path, vendor=vendor, include_orphans=False)
    assert item.cwd == here and calls == [True]
    # Damage beyond another workspace's header cannot invalidate this search.
    coverage = {}
    for folder, state in [(tmp_path / "other", "empty"), (tmp_path, "partial")]:
        path.write_text(json.dumps(header(str(folder))) + "\nbroken\n", encoding="utf8")
        sessions.list_all(cwd=tmp_path, vendor=vendor, coverage=coverage, include_orphans=False)
        assert coverage[vendor]["state"] == state


def test_native_search_never_falls_through_to_body_or_cross_directory(world, tmp_path, monkeypatch):
    from sodus import mcp
    monkeypatch.chdir(tmp_path)
    make_dsh(world.dsh, "one", "session-a", str(tmp_path), title="orders")
    monkeypatch.setattr(sessions, "messages_of", lambda *a: pytest.fail("unexpected transcript load"))
    reply = mcp.call_tool("sodus_work", {"native_history":True, "query":"not in title", "vendor":"dsh"})
    assert not reply["isError"]
    assert json.loads(reply["content"][0]["text"])["items"] == []


def test_directory_alias_matches_recorded_lexical_location(world, tmp_path, monkeypatch):
    root = tmp_path / "root"
    alias = tmp_path / "via-alias"
    root.mkdir()
    alias.mkdir()
    resolve = type(alias).resolve
    monkeypatch.setattr(type(alias), "resolve", lambda p, **kw: root if p == alias else resolve(p, **kw))
    make_dsh(world.dsh, "one", "session-via-alias", str(alias), title="orders")
    item, = sessions.list_all(cwd=alias, vendor="dsh")
    assert item.id == "session-via-alias"


def test_missing_store_and_empty_directory_are_distinct(world, monkeypatch):
    result = {}
    monkeypatch.setattr(dsh, "ROOT", world.dsh / "not-yet")
    assert not sessions.list_all(vendor="dsh", coverage=result)
    assert result["dsh"]["state"] == "missing"
    dsh.ROOT.mkdir()
    assert not sessions.list_all(vendor="dsh", coverage=result)
    assert result["dsh"]["state"] == "empty"


def test_managed_dsh_store_only_reads_receipts_in_this_workspace(world, tmp_path, monkeypatch):
    from sodus import capabilities
    managed = tmp_path / "managed"
    root = managed / "sessions"
    folder = tmp_path / "project"
    folder.mkdir()
    monkeypatch.setattr(dsh, "managed_home", lambda: managed)
    for sid in ["session-registered", "session-private", "session-other"]:
        make_dsh(root, "demo", sid, str(folder))
    for sid in ["session-registered", "session-other"]:
        cwd = str(folder if sid == "session-registered" else tmp_path / "other")
        r = db.create_run(db.create_task("job")["id"], "dsh", cwd)
        ref = dict(provider="dsh", session_id=sid, cwd=cwd, home_id=capabilities.home_id(managed))
        db.update_run(r["id"], status="completed", session_ref_json=json.dumps(ref))
    calls = []
    actual = dsh._load
    def trace(path):
        calls.append(path.parent.name)
        return actual(path)
    monkeypatch.setattr(dsh, "_load", trace)
    sessions_found = sessions.list_all(vendor="dsh", include_orphans=False)
    ids = {s.id for s in sessions_found}
    assert "session-registered" in ids and "session-cccc3333" in ids
    assert "session-private" not in calls
    assert "session-other" not in ids
    assert sessions.find("dsh:registered").source == "run"
    # With only valid managed data, an absent interactive store is still a gap.
    monkeypatch.setattr(dsh, "ROOT", tmp_path / "missing")
    view = {}
    rows = sessions.list_all(vendor="dsh", include_orphans=False, coverage=view, cwd=folder)
    assert len(rows) == 1 and view["dsh"]["state"] == "partial"


def test_a_transcript_is_normalised_across_vendors(world):
    for vendor in ("claude", "codex", "dsh"):
        found = sessions.list_all(vendor=vendor)
        assert found, vendor
        msgs = sessions.messages_of(found[0])
        assert [m["role"] for m in msgs] == [model.USER, model.ASSISTANT], vendor
        assert "好了" in msgs[-1]["text"]


def test_reasoning_is_opt_in(world):
    for vendor in ("claude", "dsh"):
        session = sessions.list_all(vendor=vendor)[0]
        with_reasoning = sessions.messages_of(session, include_reasoning=True)
        assert any(m["role"] == model.REASONING for m in with_reasoning), vendor


def test_system_noise_never_reaches_the_reader(world):
    for vendor in ("claude", "codex", "dsh"):
        session = sessions.list_all(vendor=vendor)[0]
        text = "\n".join(m["text"] for m in sessions.messages_of(session))
        assert "噪音" not in text and "子代理" not in text and "系统指令" not in text


def test_prefix_find_works_and_ambiguity_is_named(world):
    make_dsh(world.dsh, "--other--", "session-cccc4444", "D:\\work\\demo")
    assert sessions.find("cccc3333").vendor == "dsh"
    assert sessions.find("session-cccc3333").vendor == "dsh"
    assert sessions.find("dsh:session-cccc3333").vendor == "dsh"
    with pytest.raises(ValueError, match="ambiguous"):
        sessions.find("cccc")


def test_vendor_prefix_disambiguates(world):
    assert sessions.find("claude:aaaa1111").vendor == "claude"
    assert sessions.find("codex:bbbb2222").vendor == "codex"


def test_transcript_says_where_a_session_came_from(world):
    text = sessions.transcript("dsh:cccc3333")
    # DSH has no per-endpoint config home, so its origin is just the vendor
    assert "端点：dsh?" in text
    assert "dsh:session-cccc3333" in text


def test_brief_keeps_the_source_words_and_links(world):
    text = sessions.brief("dsh:cccc3333", "把这件事接着做")
    assert "把这件事接着做" in text
    assert "来源会话：dsh:session-cccc3333" in text
    assert "https://example.com/x" in text
    assert "未改写" in text


# ---- run linkage -------------------------------------------------------


def test_a_session_from_a_run_says_so(world):
    task = db.create_task("t")
    run = db.create_run(task["id"], "dsh", "D:\\work\\demo")
    db.update_run(
        run["id"],
        session_ref_json=json.dumps(
            {"provider": "dsh", "session_id": "session-cccc3333", "cwd": "D:\\work\\demo"}
        ),
    )
    found = sessions.find("cccc3333")
    assert found.run_id == run["id"]
    assert found.source == "run"


def test_a_run_whose_session_file_is_gone_still_appears(world):
    task = db.create_task("t")
    run = db.create_run(task["id"], "claude", "D:\\gone")
    db.update_run(
        run["id"],
        session_ref_json=json.dumps({"provider": "claude", "session_id": "dead-9999"}),
    )
    rows = sessions.list_all()
    orphans = [s for s in rows if s.vendor == "claude" and s.id == "dead-9999"]
    assert orphans and orphans[0].run_id == run["id"]
    assert "已经不在了" in sessions.transcript("dead-9999")


def test_orphans_obey_the_vendor_filter(world):
    """`--vendor dsh` is a promise about every row, including reconstructed runs."""
    task = db.create_task("t")
    run = db.create_run(task["id"], "claude", "D:\\gone")
    db.update_run(
        run["id"],
        session_ref_json=json.dumps({"provider": "claude", "session_id": "dead-9999"}),
    )
    rows = sessions.list_all(vendor="dsh")
    assert rows and {s.vendor for s in rows} == {"dsh"}
    assert "dead-9999" not in {s.id for s in rows}


# ---- the read whitelist ------------------------------------------------


def test_session_roots_restrict_what_can_be_read(world, tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    make_dsh(world.dsh, "--other--", "session-dddd4444", str(tmp_path / "elsewhere"))
    make_dsh(world.dsh, "--in--", "session-eeee5555", str(allowed / "proj"))
    monkeypatch.setattr(config, "session_roots", lambda: [allowed.resolve()])
    ids = {s.id for s in sessions.list_all()}
    assert "session-eeee5555" in ids
    assert "session-dddd4444" not in ids


# ---- continue / branch -------------------------------------------------


def test_continue_plans_the_endpoint_that_wrote_the_session(world):
    # the fixture session has no run behind it, so it counts as the user's own:
    # branch by default, but the endpoint is still recovered from its path
    branched = sessions.plan("claude:aaaa1111")
    assert branched["mode"] == "fork"
    assert branched["provider"] == "relay"
    assert branched["profile"] == "default"
    assert branched["agent"] == "claude"

    inplace = sessions.plan("claude:aaaa1111", in_place=True)
    assert inplace["mode"] == "resume"
    assert inplace["provider"] == "relay"


def test_continue_refuses_a_session_outside_our_profiles(tmp_path, monkeypatch):
    home = tmp_path / "sodus"
    home.mkdir()
    monkeypatch.setattr(config, "HOME", home)
    monkeypatch.setattr(config, "session_roots", lambda: [])
    user_projects = home / "user-projects"
    monkeypatch.setattr(claude, "roots", lambda: [(user_projects, "", "")])
    make_claude(user_projects, "x", "ffff6666-0000-7000-8000-000000000006", "D:\\mine")
    with pytest.raises(ValueError, match="不是 Sodus 建的"):
        sessions.plan("claude:ffff6666")


def test_your_own_session_is_branched_by_default(world):
    """Resuming it would append a turn to a conversation you are still having."""
    plan = sessions.plan("dsh:cccc3333")
    assert plan["mode"] == "seed"
    assert "--in-place" in plan["note"]


def test_your_own_session_can_still_be_continued_explicitly(world):
    plan = sessions.plan("dsh:cccc3333", in_place=True)
    assert plan["mode"] == "resume"
    assert plan["session_id"] == "session-cccc3333"


def test_a_run_owned_session_is_continued_in_place(world):
    task = db.create_task("t")
    run = db.create_run(task["id"], "dsh", "D:\\work\\demo")
    db.update_run(
        run["id"],
        session_ref_json=json.dumps({"provider": "dsh", "session_id": "session-cccc3333"}),
    )
    plan = sessions.plan("dsh:cccc3333")
    assert plan["mode"] == "resume"
    assert plan["session"].run_id == run["id"]


def test_handing_a_conversation_to_another_vendor_is_a_seed(world):
    """No CLI can resume another's session: the id is resolved out of its own store."""
    plan = sessions.plan("claude:aaaa1111", fork=True, into="dsh")
    assert plan["mode"] == "seed"
    assert plan["agent"] == "dsh"
    assert plan["session_id"] == ""
    assert plan["cross"] is True
    assert "不是接续" in plan["note"]


def test_a_seed_needs_no_endpoint_for_the_source(world, monkeypatch, tmp_path):
    """A claude session outside our profiles can still be read and handed over."""
    from sodus.sessions import claude

    home = tmp_path / "other"
    monkeypatch.setattr(claude, "roots", lambda: [(home, "", "")])
    make_claude(home, "x", "ffff7777-0000-7000-8000-000000000007", "D:\\mine")
    plan = sessions.plan("claude:ffff7777", fork=True, into="dsh")
    assert plan["mode"] == "seed"
    with pytest.raises(ValueError, match="不是 Sodus 建的"):
        sessions.plan("claude:ffff7777")


def test_into_the_same_vendor_is_just_a_fork(world):
    plan = sessions.plan("claude:aaaa1111", fork=True, into="claude")
    assert plan["mode"] == "fork"
    assert "cross" not in plan


def test_a_dsh_branch_is_seeded_not_forked(world):
    plan = sessions.plan("dsh:cccc3333", fork=True)
    assert plan["mode"] == "seed"
    assert plan["session_id"] == ""
    assert "brief 播种" in plan["note"]


# ---- argv --------------------------------------------------------------


def _provider() -> providers.Provider:
    return providers.Provider(name="relay", protocol=providers.ANTHROPIC, model="m")


def test_claude_continue_and_branch_argv():
    resume = agents.argv(agents.SPECS["claude"], _provider(), session_id="abc")
    assert resume[-2:] == ["--resume", "abc"]
    fork = agents.argv(agents.SPECS["claude"], _provider(), session_id="abc", session_mode="fork")
    assert fork[-1] == "--fork-session"
    assert fork[-3:-1] == ["--resume", "abc"]


def test_codex_continue_and_branch_use_a_subcommand():
    openai = providers.Provider(name="relay-openai", protocol=providers.OPENAI, model="m")
    resume = agents.argv(agents.SPECS["codex"], openai, session_id="abc")
    at = resume.index("exec")
    assert resume[at : at + 5] == ["exec", "--sandbox", "workspace-write", "resume", "abc"]
    assert "--json" in resume
    fork = agents.argv(agents.SPECS["codex"], openai, session_id="abc", session_mode="fork")
    at = fork.index("exec")
    assert fork[at : at + 5] == ["exec", "--sandbox", "workspace-write", "fork", "abc"]


def test_dsh_continue_keeps_the_stdin_marker_last():
    deepseek = providers.Provider(name="deepseek", protocol=providers.DEEPSEEK)
    argv = agents.argv(agents.SPECS["dsh"], deepseek, session_id="session-x")
    assert argv[-1] == "-"
    assert argv[-3:-1] == ["--session-id", "session-x"]


def test_dsh_refuses_a_native_fork():
    deepseek = providers.Provider(name="deepseek", protocol=providers.DEEPSEEK)
    with pytest.raises(ValueError, match="no native fork"):
        agents.argv(agents.SPECS["dsh"], deepseek, session_id="s", session_mode="fork")


def test_personal_codex_native_branch_requires_opt_in_and_matching_origin(tmp_path,monkeypatch):
    from sodus.sessions import codex
    state = tmp_path/"state"
    state.mkdir()
    monkeypatch.setattr(config,"HOME",state)
    monkeypatch.setattr(config,"session_roots",lambda:[])
    home = tmp_path/"my codex"
    folder = home/"sessions"
    monkeypatch.setattr(codex,"roots",lambda:[(folder,"","")])
    make_codex(folder,"aaaa2222-0000-7000-8000-000000000002",str(tmp_path))
    ref = "codex:aaaa2222"
    with pytest.raises(ValueError):
        sessions.plan(ref,route="native-codex")
    (state/"config.json").write_text(json.dumps({"harnesses":{"codex":{"native":True,"home":str(home)}}}))
    with pytest.raises(ValueError):
        sessions.plan(ref)
    branch = sessions.plan(ref,route="native-codex")
    assert branch["agent"]=="native-codex" and branch["mode"]=="fork"
    continued = sessions.plan(ref,route="native-codex",in_place=True)
    assert continued["mode"]=="resume" and continued["session_id"].startswith("aaaa2222")
    (state/"config.json").write_text(json.dumps({"harnesses":{"codex":{"native":True,"home":str(state)}}}))
    with pytest.raises(ValueError):
        sessions.plan(ref,route="native-codex")

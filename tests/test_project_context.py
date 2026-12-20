"""Project accounting: infer from evidence, keep corrections separate and reversible."""

import json
import time

import pytest

from sodus import config, db, handoff, mcp
from sodus.cli import build_parser, client


@pytest.fixture
def home(tmp_path, monkeypatch, mcp_http):
    monkeypatch.setattr(config, "HOME", tmp_path / "db")
    monkeypatch.setenv("SODUS_WORKSPACE", "alice")
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    for d in ("a", "b", "notes", "shared", "ad", "sandbox", "a/sub"):
        (tmp_path / d).mkdir()
    for d in ("a", "b"):
        handoff.register_project(tmp_path / d, name=d)
    config.token()
    return tmp_path


def context(**kwargs):
    result = mcp.call_tool("sodus_context", kwargs)
    assert not result["isError"], result
    return json.loads(result["content"][0]["text"])


def run(
    home,
    where="a",
    name="codex",
    session="solo",
    tid=None,
    age=0,
    status="completed",
    tokens=20,
    cost=0.01,
):
    tid = tid or db.create_task("private prompt", acceptance="keep original")["id"]
    r = db.create_run(tid, name, str(home / where), route=name, provider="test")
    when = time.time() - age * 86400
    db.update_run(
        r["id"],
        status=status,
        started_at=when - 1,
        ended_at=when,
        session_ref_json=json.dumps(dict(provider=name, session_id=session, home_id="home1")),
        usage_json=json.dumps(
            dict(
                input_tokens=tokens,
                cache_read=7,
                output_tokens=3,
                cost=cost,
                currency="CNY",
                cost_basis="list_price",
            )
        ),
    )
    return db.get_run(r["id"])


def test_unregistered_context_never_creates_a_project_or_shows_other_work(home):
    run(home)
    before = handoff.projects_registry_path().read_bytes()
    view = context(cwd=str(home / "ad"))
    assert view["project"] is None and view["match"] == "unassigned"
    assert "private prompt" not in str(view) and str(home / "a") not in str(view)
    assert view["context_version"] == 1 and view["runtime"]["version"] == config.VERSION
    assert "sodus_queue" in view["runtime"]["tools"]
    assert handoff.projects_registry_path().read_bytes() == before
    assert not list(home.rglob("HANDOFF.md"))


def test_multi_root_is_not_a_read_grant_or_duplicate_and_most_specific_wins(home):
    args = build_parser().parse_args(
        [
            "handoff",
            "register",
            str(home / "a"),
            "--name",
            "a",
            "--extra-root",
            str(home / "notes"),
            "--extra-root",
            str(home / "shared"),
        ]
    )
    assert args.func(args) == 0
    handoff.register_project(home / "b", name="b", extra_roots=[home / "shared", home / "a/sub"])
    assert home / "notes" not in handoff.known_roots(rows=[])
    run(home, "a")
    run(home, "notes", session="more")
    run(home, "shared")
    run(home, "a/sub")
    run(home, "ad")
    a = context(cwd=str(home / "notes"))
    assert a["project"]["name"] == "a" and a["project"]["root_count"] == 3
    assert a["activity"]["runs"] == 2 and a["activity"]["sessions"] == 2
    assert context(cwd=str(home / "a/sub"))["project"]["name"] == "b"
    assert context(cwd=str(home / "shared"))["match"] == "shared"
    overview = context(all=True)
    assert overview["coverage"]["runs"] == 5
    assert overview["coverage"]["tokens"] == 150
    assert overview["coverage"]["buckets"] == {"assigned": 3, "shared": 1, "unassigned": 1}
    assert (
        sum(v["tokens"] for v in overview["projects"]) + overview["coverage"]["unattributed_tokens"]
        == 150
    )
    assert not any("private" in str(v) for v in overview["projects"])


def test_durable_correctable_task_and_run_links_are_workspace_scoped(home):
    original = run(home, "sandbox")
    more = run(home, "b", name="dsh", tid=original["task_id"])
    p = context(cwd=str(home / "a"))["project"]["id"]

    def link(target, project):
        args = build_parser().parse_args(["debug", "project-link", target, project])
        assert args.func(args) == 0

    link(original["task_id"], p)
    assert context(project=p)["activity"]["attribution"] == {"task": 2}
    link(more["id"], "shared")
    assert context(project=p)["activity"]["runs"] == 1
    assert context(all=True)["coverage"]["buckets"]["shared"] == 1
    db._SCHEMA_READY.clear()
    link(more["id"], "auto")
    assert context(project=p)["activity"]["runs"] == 2
    assert db.get_run(original["id"]) == original and db.get_run(more["id"]) == more
    link(original["task_id"], "auto")
    assert context(project=p)["activity"]["runs"] == 0
    with pytest.raises((KeyError, ValueError)):
        link("run-missing", p)


def test_handoff_advice_depends_on_repeated_work_not_one_large_run(home):
    row = run(home, tokens=999999)
    assert context(project="a")["handoff"]["action"] == "skip"
    run(home, age=2, session="second", name="dsh", tid=row["task_id"])
    state = context(project="a")
    assert state["handoff"]["action"] == "suggest_create"
    assert not (home / "a" / "HANDOFF.md").exists()
    (home / "a" / "handoff").mkdir()
    assert context(project="a")["handoff"]["action"] == "inspect_existing"
    (home / "a" / "HANDOFF.md").write_text(
        "---\nsnapshot_at: 2020-01-01T00:00:00+00:00\n---\nPrivate decisions"
    )
    data = context(project="a")
    assert data["handoff"]["action"] == "check_freshness"
    assert "Private decisions" not in str(data)
    assert not list((home / "a").glob("*.bak*"))


def test_time_window_missing_cost_repeat_failure_and_no_mind_reading(home):
    x = run(home, age=2, status="failed", cost=None)
    run(home, age=1, status="failed", tid=x["task_id"], cost=0)
    run(home, age=60, session="unrelated", tokens=999)
    run(home, age=0, cost=0.025)
    before = db.count_runs()
    current = context(project="a", days=7)
    stats = current["activity"]
    assert stats["tokens"] == 90 and stats["runs"] == 3
    assert stats["costs"]["CNY"]["list_price"] == 0.025 and stats["unpriced"] == 1
    assert stats["failed"] == 2 and stats["sessions"] == 1
    items = {item["kind"]: item for item in current["insights"]}
    assert items["repeated_failure"]["examples"] == [x["task_id"]]
    assert "no_recorded_check" in items
    assert all(i["caveat"] and i["next"] and i["count"] > 0 for i in items.values())
    assert "private prompt" not in json.dumps(current)
    assert context(project="a", days=0)["activity"]["runs"] == 4
    assert before == db.count_runs()


def test_context_read_does_not_promote_stale_success_or_bury_human_evidence(home):
    old = run(home, age=1, status="failed")
    fixed = run(home, tid=old["task_id"])
    db.append_event(
        fixed["id"],
        1,
        "assessment.recorded",
        {"source": "external", "verdict": "accepted", "subject": "old"},
    )
    data = context(project="a")
    assert data["activity"]["assessment_records"] == 1
    assert data["activity"]["completed"] == 1
    assert not any(i["kind"] == "repeated_failure" for i in data["insights"])
    assert data["activity"]["without_evidence"] == 0
    assert "verified" not in data["activity"]
    assert db.get_task(old["task_id"])["status"] == "open"


def test_ambiguous_names_do_not_pick_first_and_workspace_history_isolated(home, monkeypatch):
    run(home)
    handoff.register_project(home / "b", name="a")
    with pytest.raises(RuntimeError, match="400"):
        client.call("GET", "/context?project=a")
    with pytest.raises(RuntimeError, match="400"):
        client.call("GET", "/context?days=-2")
    with pytest.raises(RuntimeError, match="400"):
        client.call("GET", "/context?project=a&all=1")
    monkeypatch.setenv("SODUS_WORKSPACE", "bob")
    assert context(cwd=str(home / "a"))["activity"]["runs"] == 0
    assert not context(all=True)["coverage"]["runs"]


def test_old_client_does_not_treat_other_json_as_context(home, monkeypatch):
    monkeypatch.setattr(client, "call", lambda *a, **kw: {"version": 1})
    result = mcp.call_tool("sodus_context", {})
    assert result["isError"] and "context" in result["content"][0]["text"]


def test_project_assignment_on_creation_is_atomic_and_survives_temp_folder(home):
    args = dict(title="demo", description="work", project="a", request_id="create")
    result = mcp.call_tool("sodus_task_create", args)
    assert not result["isError"], result
    tid = json.loads(result["content"][0]["text"])["task_id"]
    repeated = mcp.call_tool("sodus_task_create", args)
    assert json.loads(repeated["content"][0]["text"])["task_id"] == tid
    assert mcp.call_tool("sodus_task_create", dict(args, project="b"))["isError"]
    run(home, "sandbox", tid=tid)
    assert context(project="a")["activity"]["attribution"] == {"task": 1}
    assert mcp.call_tool("sodus_task_create", dict(args, request_id="bad", project="not-found"))[
        "isError"
    ]
    assert len(db.list_tasks()) == 1
    with db.connect() as c:
        assert c.execute("SELECT count(*) FROM project_link WHERE subject=?", (tid,)).fetchone()[0] == 1
        assert not c.execute("SELECT * FROM operation_request WHERE request_id='bad'").fetchall()


def test_recent_handoff_without_matching_activity_is_coverage_warning_not_abandonment(home):
    from datetime import datetime, timezone

    run(home, age=22)
    (home / "a" / "HANDOFF.md").write_text("snapshot_at: " + datetime.now(timezone.utc).isoformat())
    result = context(project="a")
    assert result["activity"]["runs"] == 0
    assert [i["kind"] for i in result["insights"]] == ["activity_gap"]
    assert "inactive" not in str(result)
    assert not context(project="b")["insights"]


def test_handoff_advice_does_not_register_or_create_files(home, capsys):
    import subprocess

    root = home / "sandbox"
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    run(home, "sandbox", age=3)
    run(home, "sandbox", session="more")
    before = handoff.projects_registry_path().read_bytes()
    args = build_parser().parse_args(["handoff", "advise", "--cwd", str(root), "--json"])
    assert args.func(args) == 0
    advice = json.loads(capsys.readouterr().out)
    assert advice["handoff"]["action"] == "suggest_create"
    assert handoff.projects_registry_path().read_bytes() == before
    assert not (root / "HANDOFF.md").exists()


def test_unreviewed_changes_and_stale_revisions_are_separate_findings(home):
    row = run(home)
    db.revise_task(
        row["task_id"], dict(correction="test new condition", expected_revision=0, request_id="more")
    )
    view = context(project="a")
    (stale,) = [f for f in view["insights"] if f["kind"] == "newer_requirements"]
    assert stale["examples"] == [row["task_id"]]
    assert not any(f["kind"] == "no_recorded_check" for f in view["insights"])


def test_context_cannot_read_arbitrary_headers_or_count_twice(home):
    outside = home / "sandbox"
    (outside / "HANDOFF.md").write_text("secret outside")
    before = context(cwd=str(outside))
    assert "handoff" not in before and "secret" not in str(before)
    run(home)
    handoff.register_project(home / "a", extra_roots=[home / "a", home / "a/sub"])
    assert context(project="a")["activity"]["runs"] == 1


def test_malformed_registry_is_never_erased_on_registration(home):
    path = handoff.projects_registry_path()
    path.write_text("{broken")
    with pytest.raises(ValueError):
        handoff.register_project(home / "a", extra_roots=[home / "notes"])
    assert path.read_text() == "{broken"


def test_recent_git_work_is_a_second_local_signal_without_any_sodus_actions(home):
    import os
    import subprocess

    root = home / "sandbox"

    def git(*args, env=None):
        subprocess.run(
            ["git", "-C", str(root), "-c", "user.name=test", "-c", "user.email=test@example.org", *args],
            env=env,
            check=True,
            capture_output=True,
        )

    git("init")
    for age in (4, 1):
        stamp = str(int(time.time() - age * 86400)) + " +0000"
        git(
            "commit",
            "--allow-empty",
            "-m",
            "fixture",
            env=dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp),
        )
    from sodus import project_context

    local = project_context.read(local_root=root, days=14)
    assert local["handoff"]["action"] == "suggest_create"
    assert local["git"]["active_days"] == 2
    assert not local["activity"]["runs"]
    assert any(i["kind"] == "activity_gap" for i in local["insights"])
    assert not (root / "HANDOFF.md").exists()


def test_project_focus_distinguishes_observed_files_from_semantic_work(home):
    x = run(home)
    y = run(home, session="second")
    for name in ("src/private.py", "src/also.py", "tests/checkout.py"):
        db.add_artifact(x["id"], x["task_id"], "file", str(home / name), "abcdef", rel_path=name)
    db.add_artifact(y["id"], y["task_id"], "file", str(home / "main.py"), "abcdef", rel_path="main.py")
    db.append_event(y["id"], 1, "verify.red", dict(cmd=["pytest"], ok=False))
    view = context(project="a")
    assert view["activity"]["file_signals"] == {"code": 2, "test": 1}
    assert "private.py" not in json.dumps(view)
    (failed,) = [i for i in view["insights"] if i["kind"] == "check_failed"]
    assert failed["examples"] == [y["task_id"]]
    assert view["activity"]["recent_tasks"][0]["run_id"] == y["id"]


def test_unregistered_context_explains_folder_scope_only_at_the_callers_directory(home, monkeypatch):
    monkeypatch.chdir(home / "sandbox")
    local = context()
    assert local["match"] == "unassigned"
    hint = local["directory_hint"]
    assert "sodus_work" in hint and "sodus_task_create" in hint
    assert str(home) not in hint
    assert context(cwd=str(home / "sandbox"))["directory_hint"] == hint
    assert "directory_hint" not in context(cwd=str(home / "notes"))
    assert "directory_hint" not in context(project="a")
    assert "directory_hint" not in context(all=True)
    monkeypatch.setenv("SODUS_DEPTH", "1")
    assert "directory_hint" not in context()


def test_client_and_daemon_catalogs_can_be_compared_without_model_call(home, monkeypatch):
    view = context(project="a")
    assert view["runtime"]["tool_catalog"] == view["client"]["tool_catalog"]
    assert view["client"]["refresh_recommended"] is False
    previous = view["runtime"]["tool_catalog"]
    monkeypatch.setattr(
        client,
        "call",
        lambda *a, **k: dict(context_version=1, runtime=dict(tool_catalog=previous + "x")),
    )
    assert context(project="a")["client"]["refresh_recommended"] is True


def test_unknown_or_malformed_accounting_does_not_become_zero_cost(home):
    x = run(home)
    db.update_run(x["id"], usage_json='{"cost":1,"attempts":1,"input_tokens":999}')
    a = context(project="a")["activity"]
    assert a["unpriced"] == 1 and a["costs"] == {}


def test_all_totals_never_assign_one_request_to_both_projects(home):
    row = run(home, "a", tokens=100)
    y = run(home, "b", tid=row["task_id"], tokens=120, session="other")
    run(home, "ad", tokens=60)
    from sodus import project_context

    project_context.link(y["id"], "shared")
    total = context(all=True)
    assert total["coverage"]["tokens"] == 310
    assert total["coverage"]["unattributed_tokens"] == 200
    assert context(project="a")["activity"]["tokens"] == 110
    assert context(project="b")["activity"]["tokens"] == 0


def test_task_context_names_why_the_run_was_assigned_without_disclosing_paths(home):
    from sodus import project_context, task_context

    tid = db.create_task_once({"goal": "check", "project": "a"})[0]["id"]
    result = task_context.read(tid)
    assert result["project_link"]["project"]["name"] == "a"
    assert result["project_link"]["source"] == "task"
    r = run(home, "sandbox", tid=tid)
    project_context.link(r["id"], "b")
    assert task_context.read(tid)["project_link"]["source"] == "run"
    assert task_context.read(tid)["project_link"]["project"]["name"] == "b"
    project_context.link(r["id"], "auto")
    assert task_context.read(tid)["project_link"]["project"]["name"] == "a"
    handoff.unregister_project(home / "a")
    view = task_context.read(tid)["project_link"]
    assert view["source"] == "missing_project" and view["project"] is None
    assert str(home) not in str(view)


def test_project_summaries_are_only_hints_and_do_not_block_recovery(home):
    from sodus import task_context

    r = run(home)
    path = handoff.projects_registry_path()
    registry = json.loads(path.read_bytes())
    registry["projects"][1]["project_id"] = registry["projects"][0]["project_id"]
    path.write_text(json.dumps(registry))
    data = task_context.read(r["task_id"])
    assert data["run"]["id"] == r["id"] and data["project_link"]["source"] == "registry_unavailable"


def test_in_progress_work_does_not_trigger_price_or_usage_gap(home):
    x = run(home)
    db.update_run(x["id"], status="running", usage_json=None, ended_at=None)
    view = context(project="a")
    assert view["activity"]["in_progress"] == 1
    assert view["activity"]["unpriced"] == 0
    assert not view["insights"]


def test_unregister_keeps_unrelated_registry_metadata(home):
    path = handoff.projects_registry_path()
    raw = json.loads(path.read_bytes())
    raw["extra_setting"] = "unrelated"
    path.write_text(json.dumps(raw))
    handoff.unregister_project(home / "b")
    assert json.loads(path.read_bytes())["extra_setting"] == "unrelated"


def test_same_version_catalog_mismatch_reports_missing_tools_on_the_correct_side(home, monkeypatch):
    original = mcp.TOOLS
    initial = context(project="a")
    assert initial["client"]["host_tools_observed"] is False
    # Simulate a client built without work, talking to the same server.
    monkeypatch.setattr(mcp, "TOOLS", [t for t in original if t["name"] != "sodus_work"])
    view = context(project="a")
    assert view["client"]["refresh_recommended"]
    assert view["client"]["missing_on_bridge"] == ["sodus_work"]
    assert view["client"]["missing_on_daemon"] == []
    assert view["client"]["host_tools_observed"] is False


def test_role_sources_distinguish_unset_configured_and_inherited(home):
    roles = context(project="a")["runtime"]["roles"]
    assert roles["executor"]["source"] == roles["planner"]["source"] == "unset"
    assert roles["planner"]["route"] is roles["executor"]["route"] is None
    assert roles["plan_review"]["source"] == "unset"
    config.config_path().write_text(json.dumps({"routing": {"default": "codex", "planner": "dsh"}}))
    roles = context(project="a")["runtime"]["roles"]
    assert roles["executor"]["source"] == "routing.default"
    assert roles["planner"]["source"] == "routing.planner"
    assert roles["plan_review"]["source"] == "routing.planner"
    assert roles["plan_review"]["route"] == "dsh"
    config.config_path().write_text(json.dumps({"routing": {"default": "codex", "plan_review": "auto"}}))
    role = context(project="a")["runtime"]["roles"]["plan_review"]
    assert role["route"] is None and role["source"] == "invalid"
    assert db.count_runs() == 0



def test_context_reports_parameter_drift_without_sending_schema_to_the_model(home, monkeypatch):
    from copy import deepcopy
    before = db.count_runs()
    old = deepcopy(mcp.TOOLS)
    status = next(t for t in old if t["name"] == "sodus_run_status")["inputSchema"]
    for key in ("after", "wait_ms"):
        status["properties"].pop(key)
    monkeypatch.setattr(mcp, "TOOLS", old)
    result = context(project="a")
    client_view = result["client"]
    assert not client_view["missing_on_bridge"] and not client_view["missing_on_daemon"]
    assert client_view["refresh_recommended"] and not client_view["host_tools_observed"]
    changes = client_view["changed_inputs"]
    assert list(changes) == ["sodus_run_status"]
    assert changes["sodus_run_status"] == {
        "only_on_daemon": ["after", "wait_ms"], "only_on_bridge": [], "modified": [],
        "fallback": "sodus debug watch <run-id> --after <seq>",
    }
    assert "input_schemas" not in result["runtime"]
    assert db.count_runs() == before


def test_context_matching_catalog_has_no_schema_payload_or_false_warning(home):
    result = context(project="a")
    assert not result["client"]["refresh_recommended"]
    assert result["client"]["changed_inputs"] == {}
    assert "input_schemas" not in result["runtime"]
    assert "compatibility" not in result["runtime"]
    # Old clients omit the handshake header. They still get an actionable hint.
    view = client.call("GET", "/context?project=a")["runtime"]
    assert "input_schemas" not in view
    status = view["compatibility"]["sodus_run_status"]
    assert status["optional"] == ["after", "wait_ms"]
    assert status["fallback"] == "sodus debug watch <run-id> --after <seq>"


def test_context_distinguishes_unknown_schema_from_no_changes(home, monkeypatch):
    before = context(project="a")["runtime"]
    for schemas in (None, {}, {"unsafe": "ignore me"}):
        remote = dict(before, tool_catalog="1234567890abcdef", input_schemas=schemas)
        monkeypatch.setattr(client, "call", lambda *a, **k: dict(context_version=1, runtime=remote))
        data = context(project="a")
        assert data["client"]["refresh_recommended"]
        assert data["client"]["changed_inputs"] is None
        assert "input_schemas" not in data["runtime"]


def test_context_reports_changed_required_and_removed_fields_without_values(home, monkeypatch):
    from copy import deepcopy
    local = deepcopy(mcp.TOOLS)
    schema = next(t for t in local if t["name"] == "sodus_work")["inputSchema"]
    schema["properties"]["private_arg"] = {"type": "string", "default": "never-echo"}
    schema["properties"]["offset"]["minimum"] = 7
    schema["required"] = ["project"]
    monkeypatch.setattr(mcp, "TOOLS", local)
    data = context(project="a")
    change = data["client"]["changed_inputs"]["sodus_work"]
    assert change["only_on_bridge"] == ["private_arg"] and change["only_on_daemon"] == []
    assert change["modified"] == ["offset", "project"]
    assert "never-echo" not in str(data)

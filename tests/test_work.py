"""Regression cases for project recovery, private scope and reversible filing."""

import hashlib
import json
import time

import pytest

from sodus import config, db, handoff, mcp, project_context, task_context
from sodus.cli import build_parser


@pytest.fixture
def home(tmp_path, monkeypatch, mcp_http):
    monkeypatch.setattr(config, "HOME", tmp_path / "db")
    monkeypatch.setenv("SODUS_WORKSPACE", "own")
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    for d in ("a", "b", "temp"):
        (tmp_path / d).mkdir()
    for d in ("a", "b"):
        handoff.register_project(tmp_path / d, name=d)
    config.token()
    return tmp_path


def sample(home, root="a", tid=None, host="one", status="completed"):
    tid = tid or db.create_task("private request", "check layout", title="Release notes")["id"]
    rid = db.create_run(tid, "codex", str(home / root))["id"]
    ref = dict(provider="codex", session_id="native-secret", home_id=host)
    db.update_run(rid, status=status, session_ref_json=json.dumps(ref))
    return tid, rid


def assess(home, tid, rid, verdict="accepted"):
    path = home / "a" / "out.txt"
    if not path.exists():
        path.write_bytes(b"out")
        db.add_artifact(rid, tid, "file", str(path), hashlib.sha256(b"out").hexdigest(), "out.txt")
    ctx = task_context.read(tid)
    task_context.assess(
        rid,
        dict(
            subject=ctx["assessment_subject"],
            source="external",
            verdict=verdict,
            request_id=verdict,
            reason="private review",
            evidence_sha256="a" * 64,
        ),
    )
    return path


def search(**args):
    res = mcp.call_tool("sodus_work", args)
    assert not res["isError"], res
    return json.loads(res["content"][0]["text"])


def cli(capsys, *params):
    args = build_parser().parse_args(list(params))
    assert args.func(args) == 0
    return json.loads(capsys.readouterr().out)


def apply(capsys, tid, action="--archive", *params):
    args = ("work", tid, action, *params, "--reason", "filed here", "--json")
    result = cli(capsys, *args)
    assert not result["applied"]
    return cli(capsys, *args, "--apply", result["preview"])


def test_recover_scope_and_session_without_merging_accounts(home, monkeypatch):
    tid, one = sample(home)
    _, two = sample(home, tid=tid)
    other, _ = sample(home, host="two")
    _, outside = sample(home, "b", tid=tid)
    data = search(project="a", query="releASE")
    assert len(data["items"]) == 2
    assert not any(s in str(data) for s in ("private request", "native-secret", outside, str(home)))
    row = next(i for i in data["items"] if i["task_id"] == tid)
    assert row["run_id"] == two and row["runs"] == 2 and row["historical"]
    assert row["next"] == "inspect_history"
    (ref,) = row["sessions"]
    assert ref["runs"] == 2 and ref["harness"] == "codex"
    (back,) = search(project="a", session=ref["key"])["items"]
    assert back["task_id"] == tid and other not in str(back)
    assert search(project="a", query=one)["items"][0]["run_id"] == one
    assert search(cwd=str(home / "temp"))["items"] == []
    monkeypatch.setenv("SODUS_WORKSPACE", "bob")
    assert not search(project="a")["items"]
    assert not search(task_id=tid)["items"]


def test_project_preview_respects_run_override_and_never_changes_task(home, capsys):
    tid, one = sample(home, "temp")
    _, two = sample(home, "temp", tid=tid)
    project_context.link(two, "b")
    args = ("debug", "project-link", tid, "a")
    preview = cli(capsys, *args, "--dry-run")
    assert preview["affected_runs"] == [one] and not preview["applied"]
    assert not search(project="a")["items"]
    assert search(project="b")["items"][0]["run_id"] == two
    assert cli(capsys, *args)["applied"]
    assert search(project="a")["items"][0]["run_id"] == one
    assert cli(capsys, "debug", "project-link", tid, preview["previous"])["applied"]
    assert not search(project="a")["items"]
    assert db.get_task(tid)["status"] == "open"


def test_external_acceptance_and_reversible_archive_keep_facts_and_totals(home, capsys):
    tid, rid = sample(home)
    assess(home, tid, rid)
    before = db.get_task(tid), db.get_run(rid)
    (card,) = search(project="a")["items"]
    assert card["delivery"] == "unverified" and card["next"] == "review_closure"
    assert card["assessment"]["verdict"] == "accepted" and card["assessment"]["current"]
    assert "private review" not in str(card) and card["evidence"]["files"] == 1
    assert apply(capsys, tid)["applied"]
    assert search(project="a")["items"] == []
    assert search(project="a", view="archived")["items"][0]["delivery"] == "unverified"
    context = project_context.read(project="a")
    assert context["activity"]["runs"] == 1 and context["activity"]["archived"] == 1
    assert "open_after_completion" not in str(context["insights"])
    assert apply(capsys, tid, "--restore")["applied"]
    assert search(project="a")["items"][0]["state"] == "active"
    assert before == (db.get_task(tid), db.get_run(rid))
    view = task_context.read(tid)
    assert view["delivery"] == "unverified" and view["assessments"][0]["current"]
    assert [h["action"] for h in view["filing"]["history"]] == ["archive", "restore"]


@pytest.mark.parametrize("change", ["artifact", "assessment", "run", "revision", "busy"])
def test_new_facts_resurface_and_old_preview_is_rejected(home, capsys, change):
    tid, rid = sample(home)
    path = assess(home, tid, rid)
    args = ("work", tid, "--archive", "--reason", "resolved elsewhere", "--json")
    key = cli(capsys, *args)["preview"]
    assert cli(capsys, *args, "--apply", key)["applied"]
    if change == "artifact":
        path.write_bytes(b"modified")
    elif change == "assessment":
        assess(home, tid, rid, "rejected")
    elif change == "revision":
        db.revise_task(
            tid, dict(expected_revision=0, request_id="new", correction="new constraint")
        )
    else:
        sample(home, tid=tid, status="queued" if change == "busy" else "completed")
    (item,) = search(project="a")["items"]
    assert item["state"] == "active" and item["resurfaced"]
    assert not search(project="a", view="archived")["items"]
    with pytest.raises(ValueError):
        cli(capsys, *args, "--apply", key)
    if change == "artifact":
        assert item["delivery"] == "stale" and not item["assessment"]["current"]
    if change == "assessment":
        assert item["delivery"] == "needs_review"


def test_deferral_expires_without_worker_or_timer(home, monkeypatch, capsys):
    tid, rid = sample(home)
    deadline = int(time.time()) + 3600
    apply(capsys, tid, "--defer-until", str(deadline), "--next-step", "inspect output")
    (item,) = search(project="a", view="deferred")["items"]
    assert item["next_step"] == "inspect output"
    assert not search(project="a")["items"]
    monkeypatch.setattr(db, "now", lambda: deadline)
    (item,) = search(project="a")["items"]
    assert item["resurfaced"] == "due" and item["next_step"] == "inspect output"
    assert db.get_run(rid)["status"] == "completed"


def test_busy_worker_replay_and_foreign_workspace_cannot_hide_work(home, monkeypatch, capsys):
    tid, rid = sample(home, status="running")
    args = ("work", tid, "--archive", "--reason", "pilot", "--json")
    with pytest.raises(ValueError, match="busy"):
        cli(capsys, *args)
    db.update_run(rid, status="completed")
    key = cli(capsys, *args)["preview"]
    with pytest.raises(ValueError):
        cli(capsys, *args, "--apply", "wrong")
    monkeypatch.setenv("SODUS_DEPTH", "1")
    with pytest.raises(ValueError, match="recursion"):
        cli(capsys, *args, "--apply", key)
    monkeypatch.setenv("SODUS_DEPTH", "0")
    monkeypatch.setenv("SODUS_WORKSPACE", "foreign")
    with pytest.raises(ValueError):
        cli(capsys, *args, "--apply", key)
    monkeypatch.setenv("SODUS_WORKSPACE", "own")
    assert cli(capsys, *args, "--apply", key)["applied"]
    with pytest.raises(ValueError):
        cli(capsys, *args, "--apply", key)
    assert len(task_context.read(tid)["filing"]["history"]) == 1


def test_unstarted_tasks_are_findable_and_scoped_queries_fail_closed(home):
    task, _ = db.create_task_once(dict(goal="hidden goal", title="Brief", project="a"))
    (item,) = search(project="a")["items"]
    assert item["run_id"] is None and item["task_id"] == task["id"]
    assert item["next"] == "inspect_requirements"
    for kw in (
        dict(limit=True),
        dict(limit=0),
        dict(project="a", cwd=str(home)),
        dict(action="archive"),
        dict(view="none"),
        dict(offset=-1),
    ):
        assert mcp.call_tool("sodus_work", kw)["isError"]


def test_find_unassigned_by_label_locally_without_leaking_contents(home, capsys):
    tid, rid = sample(home, "temp")
    sample(home)
    args = ("work", "--unassigned", "--query", "release", "--json")
    result = cli(capsys, *args)
    (row,) = result["items"]
    assert row["run_id"] == rid and row["task_id"] == tid
    assert "Release notes" not in str(result) and str(home) not in str(result)
    assert mcp.call_tool("sodus_work", {"unassigned": True})["isError"]
    project_context.link(tid, "a")
    assert not cli(capsys, *args)["items"]


def test_filed_item_does_not_mask_activity_after_correction(home, capsys):
    tid, rid = sample(home)
    assess(home, tid, rid)
    before = project_context.read(project="a")
    assert before["activity"]["current_acceptances"] == 1
    assert "open_after_completion" not in str(before["insights"])
    apply(capsys, tid)
    db.revise_task(tid, dict(expected_revision=0, request_id="r", correction="keep names"))
    after = project_context.read(project="a")
    assert after["activity"]["archived"] == 0
    assert after["activity"]["current_acceptances"] == 0
    assert "newer_requirements" in str(after["insights"])


def test_stale_preview_must_not_apply_to_newer_task(home, capsys):
    tid, rid = sample(home)
    args = ("work", tid, "--archive", "--reason", "sorted", "--json")
    preview = cli(capsys, *args)["preview"]
    db.revise_task(tid, dict(expected_revision=0, request_id="r", correction="keep names"))
    with pytest.raises(ValueError, match="preview changed"):
        cli(capsys, *args, "--apply", preview)
    assert not task_context.read(tid)["filing"]["history"]
    assert search(project="a")["items"][0]["delivery"] == "stale"


def test_missing_snapshot_does_not_turn_auto_title_into_disclosed_prompt(home):
    tid = db.create_task("private goal")["id"]
    sample(home, tid=tid)
    assert "private goal" not in str(search(project="a"))
    assert not search(project="a", query="private")["items"]
    assert not search(project="a", session="native-secret")["items"]


def test_project_link_can_be_bound_to_exact_preview(home, capsys):
    tid, _ = sample(home, "temp")
    args = ("debug", "project-link", tid, "a")
    preview = cli(capsys, *args, "--dry-run")["preview"]
    sample(home, "temp", tid=tid)
    with pytest.raises(ValueError, match="preview changed"):
        cli(capsys, *args, "--expect", preview)
    assert not search(project="a")["items"]
    preview = cli(capsys, *args, "--dry-run")["preview"]
    assert cli(capsys, *args, "--expect", preview)["applied"]
    assert len(search(project="a")["items"]) == 1


def test_task_filing_survives_restart_and_parallel_requests_are_serialized(home):
    from concurrent.futures import ThreadPoolExecutor
    from sodus import work

    tid, _ = sample(home)
    digest = work.change(tid, "archive", reason="completed elsewhere")["preview"]

    def try_file(_):
        try:
            return work.change(tid, "archive", reason="completed elsewhere", apply=digest)[
                "applied"
            ]
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(try_file, range(2))) == [False, True]
    db._SCHEMA_READY.discard(str(config.HOME / "sodus.sqlite3"))
    assert search(task_id=tid)["items"][0]["state"] == "archived"
    assert len(task_context.read(tid)["filing"]["history"]) == 1


def test_work_cli_shows_current_action_and_next_page(home, capsys):
    sample(home)
    tid, rid = sample(home)
    assess(home, tid, rid)
    args = build_parser().parse_args(["work", "--project", "a", "--limit", "1"])
    assert args.func(args) == 0
    output = capsys.readouterr().out
    assert f"sodus show {tid} --run-id {rid}" in output and "--offset 1" in output
    assert "核对收尾" in output and "尚未通过自动验收" in output
    assert "unverified" not in output and "accepted" not in output
    assert "private request" not in output
    assert search(project="a", limit=1, offset=1)["items"][0]["task_id"] != tid


def test_v12_migration_preserves_attribution_and_evidence(home, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(db, "_MIGRATIONS", tuple(pair for pair in db._MIGRATIONS if pair[0] <= 12))
        patch.setattr(db, "SCHEMA_VERSION", 12)
        tid, rid = sample(home, "temp")
        project_context.link(tid, "a")
        before = db.get_task(tid), db.get_run(rid)
        with db.connect() as c:
            assert not c.execute("PRAGMA table_info(task_filing)").fetchall()
    db._SCHEMA_READY.discard(str(config.HOME / "sodus.sqlite3"))
    assert search(project="a")["items"][0]["run_id"] == rid
    assert before == (db.get_task(tid), db.get_run(rid))
    assert task_context.read(tid)["filing"]["history"] == []


def test_fresh_workspace_recovers_new_task_and_isolated_history(home, monkeypatch, capsys):
    target=home/"temp"
    (target/".git").mkdir()
    (target/"sub").mkdir()
    other=home/"other"/"temp"
    other.mkdir(parents=True)
    before=handoff.projects_registry_path().read_bytes()
    monkeypatch.chdir(target)
    params={"request_id":"fresh","title":"Ship cards","description":"never print this full user prompt"}
    def create():
        result=mcp.call_tool("sodus_task_create",params)
        assert not result["isError"],result
        return json.loads(result["content"][0]["text"])["task_id"]
    tid=create()
    assert create()==tid
    assert db.get_session(db.get_task(tid)["session_id"])["workspace"]==str(target.resolve())
    pair, rid=sample(home,"temp")
    sample(home,"other/temp")
    _, late=sample(home,"b",tid=pair)
    monkeypatch.chdir(target/"sub")
    for data in (search(),cli(capsys,"work","--json")):
        assert data["project"] is None and data["match"]=="directory"
        assert not any(k in str(data) for k in (str(target),"never print",late,"native-secret"))
        by_id={it["task_id"]:it for it in data["items"]}
        assert set(by_id)=={tid,pair}
        assert by_id[tid]["delivery"]=="open" and by_id[tid]["attribution"]=="created_here"
        assert by_id[pair]["run_id"]==rid and by_id[pair]["historical"]
    assert not (target/"HANDOFF.md").exists() and handoff.projects_registry_path().read_bytes()==before
    monkeypatch.chdir(other)
    assert tid not in str(search()) and pair not in str(search())
    monkeypatch.chdir(target/"sub")
    (target/"sub"/".git").mkdir()
    assert not search()["items"]
    monkeypatch.chdir(target)
    project_context.link(tid,"unassigned")
    assert tid not in str(search())
    assert rid in str(search())
    monkeypatch.setenv("SODUS_ROLE","worker")
    assert not search()["items"]


def test_never_broaden_unregistered_access_from_remote_lookup(home,monkeypatch):
    from sodus.cli import client
    from urllib.parse import urlencode
    tid,rid=sample(home,"temp")
    monkeypatch.chdir(home/"a")
    assert not search(cwd=str(home/"temp"))["items"]
    data=client.call("GET","/work?"+urlencode({"cwd":str(home/"temp")}))
    assert not data["items"] and tid not in str(data)
    excluded = home / "no-grant"
    excluded.mkdir()
    (excluded / "HANDOFF.md").write_text("do not load")
    before = set(handoff.known_roots())
    assert excluded not in before
    data = client.call("POST","/tasks", {"goal":"new","title":"Demo","cwd":str(excluded)})
    reply = client.call("GET","/work?"+urlencode({"cwd":str(excluded),"directory_root":str(excluded)}))
    assert reply["items"][0]["task_id"] == data["id"] and "do not load" not in str(reply)
    assert set(handoff.known_roots()) == before
    assert mcp.call_tool("sodus_handoff_show",{"cwd":str(excluded)})["isError"]
    # An existing execution already belongs to the historical read scope.
    assert home/"temp" in before
    monkeypatch.chdir(home/"temp")
    assert search()["items"][0]["run_id"]==rid
    assert mcp.call_tool("sodus_work",{"directory_root":str(home)})["isError"]


def test_new_task_follows_multiple_registered_roots_and_workspace_boundary(home,monkeypatch):
    handoff.register_project(home/"a",name="a",extra_roots=[home/"temp"])
    monkeypatch.chdir(home/"temp")
    task=mcp.call_tool("sodus_task_create",{"title":"Only a title","description":"not the public label"})
    tid=json.loads(task["content"][0]["text"])["task_id"]
    assert search(project="a")["items"][0]["task_id"]==tid
    assert not search(project="b")["items"]
    assert not search(session="unknown")["items"]
    monkeypatch.setenv("SODUS_WORKSPACE","different")
    assert not search()["items"]


def test_finished_elsewhere_drops_reminder_but_not_cost_or_failure(home,capsys):
    tid, rid = sample(home,status="failed")
    sample(home,tid=tid,status="failed")
    db.update_run(rid,usage_json=json.dumps({"cost":1.75,"currency":"CNY"}))
    before=project_context.read(project="a")
    assert "repeated_failure" in {v["kind"] for v in before["insights"]}
    opts = ("work",tid,"--elsewhere","--reason","delivered in other workspace","--json")
    preview = cli(capsys,*opts)
    assert not preview["applied"] and preview["delivery"] == "failed"
    cli(capsys,*opts,"--apply",preview["preview"])
    assert search(project="a")["items"]==[]
    archived,=search(project="a",view="archived")["items"]
    assert archived["feedback"]=="elsewhere" and archived["delivery"]=="failed"
    assert "other workspace" not in str(archived)
    after=project_context.read(project="a")
    assert "repeated_failure" not in {v["kind"] for v in after["insights"]}
    assert not after["activity"]["recent_tasks"]
    assert before["activity"]["costs"]==after["activity"]["costs"]
    assert after["activity"]["feedback"]["elsewhere"]==1
    db.revise_task(tid,dict(request_id="new",expected_revision=0,correction="new condition"))
    again,=search(project="a")["items"]
    assert again["resurfaced"]=="changed" and again["reopened_because"]=="requirements"
    assert again["delivery"]=="stale"
    assert project_context.read(project="a")["activity"]["feedback"]["reopened"]==1
    assert not project_context.read(project="b")["activity"]["feedback"]["reopened"]


def test_correction_cannot_be_replayed_over_a_new_revision(home,capsys):
    tid, rid=sample(home)
    opts = ("work",tid,"--belongs-to","b","--reason","operator correction","--json")
    first = cli(capsys,*opts)
    assert not first["applied"] and first["affected_runs"]==[rid]
    db.revise_task(tid,dict(request_id="r",expected_revision=0,correction="change"))
    with pytest.raises(ValueError,match="preview changed"):
        cli(capsys,*opts,"--apply",first["preview"])
    current = cli(capsys,*opts)
    with pytest.raises(ValueError,match="preview changed"):
        cli(capsys,*opts,"--reason","different","--apply",current["preview"])
    cli(capsys,*opts,"--apply",current["preview"])
    assert not search(project="a")["items"]
    row,=search(project="b")["items"]
    assert row["task_id"]==tid and row["attribution"]=="task"
    assert "operator correction" not in str(row)
    history=db.events_filtered(tid,("work.corrected",))
    assert history[-1]["payload"]["reason"]=="operator correction"
    assert db.get_run(rid)["cwd"]==str(home/"a")
    revert=("work",tid,"--belongs-to","auto","--reason","restore folder match","--json")
    cli(capsys,*revert,"--apply",cli(capsys,*revert)["preview"])
    assert search(project="a")["items"][0]["task_id"]==tid


def test_recovery_brief_needs_one_current_match_and_does_not_dispatch(home, monkeypatch):
    from sodus.cli import client
    tid,rid=sample(home)
    assess(home,tid,rid)
    before=task_context.read(tid)
    calls=[]
    api=client.call
    def trace(method,path,*a,**kw):
        calls.append((method,path.split("?")[0]))
        return api(method,path,*a,**kw)
    monkeypatch.setattr(client,"call",trace)
    data=search(project="a",query="Release notes",brief=True)
    summary=data["brief"]
    assert calls==[("GET","/work")]
    assert summary["match"]=="unique" and summary["next"]=="review_closure"
    assert summary["verified"] is False and summary["external"]=="accepted"
    assert summary["inspect"]=={"task_id":tid,"run_id":rid}
    assert summary["delivery"]==before["delivery"]=="unverified"
    assert summary["revision"]==before["task"]["revision"] and db.count_runs()==1
    assert not any(s in str(summary) for s in ("private request","private review","native-secret",str(home)))
    db.revise_task(tid,dict(request_id="new-requirement",expected_revision=0,correction="retain data"))
    stale=search(project="a",query="Release notes",brief=True)["brief"]
    assert stale["next"]=="apply_revisions" and not stale["external"] and not stale["verified"]
    sample(home)
    ambiguous=search(project="a",query="Release notes",brief=True,limit=1)["brief"]
    assert ambiguous=={"match":"ambiguous","next":"choose_task"}
    assert search(project="a",query="not present",brief=True)["brief"]["match"]=="missing"
    assert mcp.call_tool("sodus_work",dict(project="a",query="Release",brief=True,offset=1))["isError"]
    assert db.count_runs()==2


def test_recovery_brief_never_picks_last_of_two_projects_or_treats_archived_as_fresh(home,capsys):
    tid,rid=sample(home)
    archive=apply(capsys,tid,"--archive")
    raw=cli(capsys,"work","--project","a","--query","Release","--brief","--json")
    assert raw["brief"]["next"]=="archived"
    sample(home,"b",tid=tid)
    earlier=search(project="a",query=rid,brief=True)["brief"]
    assert earlier==dict(match="historical",next="inspect_history")
    assert db.count_runs()==2 and archive["applied"]

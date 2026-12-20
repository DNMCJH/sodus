"""The window must use the same task and permission boundaries as a connected host."""
import json

import pytest

from sodus import config, db, handoff, workbench


@pytest.fixture
def view(tmp_path, monkeypatch, mcp_http):
    monkeypatch.setattr(config,"HOME",tmp_path/"state")
    monkeypatch.setenv("SODUS_WORKSPACE","window")
    monkeypatch.setenv("CODEX_HOME",str(tmp_path/"codex"))
    monkeypatch.delenv("SODUS_ROLE",raising=False)
    monkeypatch.delenv("SODUS_DEPTH",raising=False)
    monkeypatch.setattr(workbench,"_service",lambda:"on")
    config.ensure_dirs()
    root = tmp_path/"sample"
    root.mkdir()
    handoff.register_project(root)
    return handoff.project_id(root)


def test_record_and_correct_across_window_and_daemon(view):
    def action(name, **fields):
        return workbench.action(dict(action=name,project=view,**fields))
    req = dict(title="Report",goal="export",acceptance="two rows",request="abc")
    tid = action("record", **req)["id"]
    assert db.get_task(tid)["acceptance"] == "two rows"
    change = dict(task=tid, revision=0, run=None, request="next", correction="also export JSON")
    assert action("revise", **change)["revision"] == 1
    assert action("revise", **change)["revision"] == 1
    with pytest.raises((ValueError,RuntimeError)):
        action("revise", **{**change, "request":"conflict"})
    latest = action("detail",task=tid,run=None,revision=1)
    assert latest["acceptance"]=="two rows" and latest["latest"]=="also export JSON"
    assert db.count_runs()==0


def test_model_screen_exposes_no_keys_and_refreshes_without_dispatch(view, monkeypatch):
    from sodus import discovery
    monkeypatch.setattr(discovery, "fetch", lambda *args:pytest.fail("outbound"))
    config.config_path().write_text(json.dumps({"model_discovery":{"harnesses":["codex"]}}))
    codex = config.harness_home("codex")
    codex.mkdir()
    (codex/"models_cache.json").write_text(json.dumps({"models":[
        {"slug":"unit-test","context_window":12000,"instructions":"not-for-the-window"}]}))
    page = workbench.action({"action":"models","refresh":True})
    assert page["sources"]["codex"]["models"]["unit-test"]["context"]==12000
    assert "not-for-the-window" not in json.dumps(page)
    assert db.count_runs()==0


def test_list_uses_one_registry_per_request_and_sees_the_next_change(view,monkeypatch):
    from sodus import project_context, work
    for i in range(27):
        db.create_task_once({"project":view,"title":f"Entry {i}","goal":f"goal {i}"})
    calls = []
    original = project_context._catalog
    def traced():
        calls.append(1)
        return original()
    monkeypatch.setattr(project_context,"_catalog",traced)
    page = work.read(project=view,limit=24)
    assert len(page["items"])==24 and page["next_offset"]==24
    assert len(calls)==1
    registry=handoff.projects_registry_path()
    data=json.loads(registry.read_text("utf8"))
    data["projects"][0]["name"]="renamed"
    registry.write_text(json.dumps(data))
    assert work.read(project=view,limit=1)["items"][0]["project"]["name"]=="renamed"
    assert len(calls)==2

"""Restricted dispatch must not carry a task into another project's working tree."""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from sodus import agents, config, db, dispatch, handoff, project_context, providers, routes, runner, scheduler
from sodus.cli import client


@pytest.fixture
def lab(tmp_path, monkeypatch, mcp_http):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    monkeypatch.setenv("SODUS_WORKSPACE", "project-scope")
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    monkeypatch.setattr(config, "load_secrets", lambda *a: {})
    config.token()
    a, b, notes, temporary = [tmp_path / name for name in ("a", "b", "notes", "temporary")]
    for folder in (a, b, notes, temporary):
        folder.mkdir()
    handoff.register_project(a, name="alpha")
    handoff.register_project(b, name="beta", extra_roots=[notes])
    script = tmp_path / "probe.py"
    script.write_text(
        "import sys, json\nfrom pathlib import Path\n"
        "if '--version' in sys.argv: print('probe'); sys.exit()\n"
        "delivery = 'received' if 'synthetic-task' in sys.stdin.read() else 'empty'\n"
        "Path('output').write_text(delivery)\n"
        "print(json.dumps(dict(type='result',result='done')))\n",
        encoding="utf8",
    )
    monkeypatch.setitem(agents.SPECS, "probe", agents.AgentSpec(
        "probe", "claude", (sys.executable, "-I", "-B", str(script)), (providers.ANTHROPIC,)))
    providers.upsert(providers.Provider("offline", providers.ANTHROPIC))
    routes.upsert(routes.Route("probe", "probe", ("offline",)))

    def grant(*folders):
        config.config_path().write_text(json.dumps(dict(
            routing={"billing": {"offline": "local"}},
            automation=dict(level=2, roots=list(map(str, folders)), routes=["probe"], billing=["local"]),
        )))

    grant(b)
    selected = client.call("POST", "/dispatch/preview", {"candidates": ["probe"]})["selected"]
    assert selected["billing"] == "local" and selected["background_allowed"]

    def send(tid, cwd=b, request="first", queue=False):
        body = dict(task_id=tid, cwd=str(cwd), request_id=request, queue=queue,
                    dispatch=dict(candidates=["probe"], expected=selected["fingerprint"]))
        result = client.call("POST", "/runs", body)
        return result if queue else runner.RUNNER.wait(result["id"], timeout=10, poll=.03)

    return SimpleNamespace(a=a, b=b, notes=notes, temporary=temporary, send=send, grant=grant)


def task(**fields):
    return db.create_task_once({"goal": "synthetic-task", **fields})[0]["id"]


@pytest.mark.parametrize("origin", ["explicit", "created", "history", "missing", "unregistered"])
def test_an_authorized_directory_is_not_a_grant_to_run_a_different_project(lab, origin):
    if origin == "history":
        tid = task()
        old = db.create_run(tid, "probe", str(lab.a))
        db.update_run(old["id"], status="completed")
    elif origin == "created":
        tid = task(cwd=str(lab.a))
    elif origin == "unregistered":
        tid = task(cwd=str(lab.temporary))
    else:
        tid = task(project="alpha")
        if origin == "missing":
            handoff.unregister_project(lab.a)
    count = db.count_runs()
    with pytest.raises(RuntimeError, match="task_project_mismatch") as failure:
        lab.send(tid)
    assert "synthetic-task" not in str(failure.value) and str(lab.a) not in str(failure.value)
    assert db.count_runs() == count
    assert not (lab.b / "output").exists()
    assert not list((config.HOME / "runs").glob("*/prompt.md"))
    assert not db.active_locks() and not scheduler.snapshot()["items"]


def test_extra_root_requires_its_own_grant_and_preserves_replay_after_migration(lab):
    tid = task(project="beta")
    with pytest.raises(RuntimeError, match="workspace denied"):
        lab.send(tid, lab.notes)
    lab.grant(lab.b, lab.notes)
    first = lab.send(tid, lab.notes)
    assert first["status"] == "completed" and (lab.notes / "output").read_text() == "received"
    project_context.link(tid, "alpha")
    assert lab.send(tid, lab.notes)["id"] == first["id"]
    with pytest.raises(RuntimeError, match="task_project_mismatch"):
        lab.send(tid, lab.notes, request="after-move")
    assert db.count_runs() == 1


def test_explicit_migration_can_correct_prior_directory_attribution(lab):
    tid = task(cwd=str(lab.a))
    project_context.link(tid, "beta")
    assert lab.send(tid)["status"] == "completed"
    assert (lab.b / "output").read_text() == "received"


def test_unregistered_task_may_run_in_sibling_inside_its_original_root(lab):
    source = lab.temporary / "src"
    work = lab.temporary / "test"
    source.mkdir()
    work.mkdir()
    tid = task(cwd=str(source), directory_root=str(lab.temporary))
    lab.grant(lab.temporary)
    assert lab.send(tid, work)["status"] == "completed"
    assert (work / "output").read_text() == "received"


def test_inflight_correction_blocks_the_queued_prompt(lab, monkeypatch):
    tid = task(project="beta")
    monkeypatch.setattr(runner.RUNNER, "kick_queue", lambda: None)
    queued = lab.send(tid, queue=True)
    assert scheduler.get(queued["id"])["phase"] == "waiting"
    project_context.link(tid, "alpha")
    restarted = runner.Runner()
    restarted.kick_queue()
    row = restarted.wait(queued["id"], timeout=10, poll=.03)
    assert not (lab.b / "output").exists()
    assert row["status"] == "failed" and "task_project_mismatch" in row["error"]
    assert not (config.HOME / "runs" / row["id"] / "prompt.md").exists()
    assert not db.active_locks() and not scheduler.snapshot()["items"]


def test_correction_after_reservation_rolls_back_run_and_lock(lab, monkeypatch):
    tid = task(project="beta")
    bind = dispatch.bind

    def move_after_reservation(body):
        bound = bind(body)
        project_context.link(tid, "alpha")
        return bound

    monkeypatch.setattr(dispatch, "bind", move_after_reservation)
    with pytest.raises(RuntimeError, match="task_project_mismatch"):
        lab.send(tid)
    assert not db.count_runs() and not db.active_locks() and not scheduler.snapshot()["items"]


def test_shared_and_more_specific_roots_are_not_interchangeable(lab):
    nested = lab.b / "nested"
    nested.mkdir()
    handoff.register_project(lab.a, name="alpha", extra_roots=[lab.notes, nested])
    lab.grant(lab.notes, lab.b)
    tid = task(project="beta")
    for folder in (nested, lab.notes):
        with pytest.raises(RuntimeError, match="task_project_mismatch"):
            lab.send(tid, folder, request=folder.name)
    assert not db.count_runs()


def test_an_unassigned_legacy_task_can_still_start_from_its_first_granted_directory(lab):
    tid = task()
    row = lab.send(tid)
    assert row["status"] == "completed" and (lab.b / "output").read_text() == "received"
    lab.grant(lab.a, lab.b)
    with pytest.raises(RuntimeError, match="task_project_mismatch"):
        lab.send(tid, lab.a, request="different")
    assert db.count_runs() == 1

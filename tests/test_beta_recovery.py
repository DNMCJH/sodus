"""Exercise the boundary between an old request and its current project."""
from concurrent.futures import ThreadPoolExecutor
import json
import sys
import threading
import time

import pytest

from sodus import agents, config, db, dispatch, providers, recover, routes, runner, scheduler


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    monkeypatch.setenv("SODUS_WORKSPACE", "beta-lab")
    monkeypatch.setattr(config, "load_secrets", lambda *a: {})
    config.ensure_dirs()
    worker = tmp_path / "write.py"
    worker.write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "if '--version' in sys.argv: print('probe'); sys.exit()\n"
        "sys.stdin.read()\nPath('effect').write_text('written')\n"
        "print(json.dumps(dict(type='result',result='done')))\n",
        encoding="utf8",
    )
    monkeypatch.setitem(agents.SPECS, "local-probe", agents.AgentSpec(
        "local-probe", "claude", (sys.executable, "-I", "-B", str(worker)), (providers.ANTHROPIC,)))
    providers.upsert(providers.Provider("offline", providers.ANTHROPIC))
    routes.upsert(routes.Route("probe", "local-probe", ("offline",)))
    work = tmp_path / "project"
    work.mkdir()
    return work


def test_queued_work_must_not_enter_a_replacement_at_the_same_path(project, monkeypatch):
    original = runner.Runner()
    monkeypatch.setattr(original, "kick_queue", lambda: None)
    task = db.create_task("Write one marker in this project.")
    run = original.start(task["id"], "probe", cwd=str(project), queue=True, verify_run=False)
    assert scheduler.get(run["id"])["phase"] == "waiting"
    previous = project.with_name("original")
    project.rename(previous)
    project.mkdir()
    assert not project.samefile(previous)
    restarted = runner.Runner()
    restarted.kick_queue()
    row = restarted.wait(run["id"], timeout=10, poll=.03)
    assert not (project / "effect").exists(), "stale ticket wrote to a different project"
    assert row["status"] == "failed" and "directory" in row["error"]
    assert not scheduler.snapshot()["items"]
    assert not db.write_holder(project)


def failed_attempt(project):
    task = db.create_task("Original request")
    row = db.create_run(task["id"], "local-probe", str(project), route="probe", provider="offline")
    db.update_run(row["id"], status="failed", error="timeout", started_at=time.time()-700,
                  ended_at=time.time()-600)
    return db.get_run(row["id"])


@pytest.mark.parametrize("change", ["closed", "revised", "succeeded", "foreign", "rerouted"])
def test_auto_retry_rejects_superseded_requests(project, change):
    row = failed_attempt(project)
    tid = row["task_id"]
    assert recover.retry_plan(row)["retry"]
    if change == "closed":
        db.update_task(tid, status="done")
    elif change == "revised":
        db.revise_task(tid, dict(expected_revision=0, correction="Do not change files", request_id="revise"))
    elif change == "succeeded":
        newer = db.create_run(tid, "local-probe", str(project), route="probe", provider="offline")
        db.update_run(newer["id"], status="completed", ended_at=time.time())
    elif change == "foreign":
        db.update_run(row["id"], owner_host="elsewhere.example.invalid")
    elif change == "rerouted":
        providers.upsert(providers.Provider("different", providers.ANTHROPIC))
        routes.upsert(routes.Route("probe", "local-probe", ("different",)))
    result = recover.auto_retry(dry_run=True)
    assert not result["retried"], f"would replay {change} request"
    assert not result["errors"] and result["skipped"][0]["reason"]


def test_retry_binds_the_original_directory_even_after_same_path_reuse(project):
    row = failed_attempt(project)
    identity = dispatch.session_identity(agents.get("local-probe"), providers.get("offline"),
                                         "default", project)
    db.update_run(row["id"], profile="default", session_ref_json=json.dumps(dict(identity=identity)))
    row = db.get_run(row["id"])
    assert recover.retry_plan(row)["retry"]
    project.rename(project.with_name("moved"))
    project.mkdir()
    assert not recover.retry_plan(row)["retry"]


def test_recovery_keeps_the_callers_connection_alive(project):
    row = failed_attempt(project)
    with db.connection_scope():
        assert recover.auto_retry(dry_run=True)["retried"][0]["run_id"] == row["id"]
        assert db.get_run(row["id"])["status"] == "failed"


def test_normal_retry_runs_one_local_process_and_cannot_replay(project):
    parent = failed_attempt(project)
    [started] = recover.auto_retry()["retried"]
    child = runner.RUNNER.wait(started["child_run_id"], timeout=10, poll=.03)
    assert child["status"] == "completed" and child["parent_run_id"] == parent["id"]
    assert (project / "effect").read_text() == "written"
    assert not recover.auto_retry()["retried"]
    assert db.count_runs() == 2


def test_revoked_background_access_applies_to_dry_run_and_start(project):
    failed_attempt(project)
    config.config_path().write_text(json.dumps({"routing": {"usage": {"offline": "manual"}}}))
    for dry_run in (True, False):
        result = recover.auto_retry(dry_run=dry_run)
        assert not result["retried"] and not result["errors"]
        assert result["skipped"][0]["reason"] == "managed-step"
    assert db.count_runs() == 1


@pytest.mark.parametrize("change", ["revised", "succeeded"])
def test_change_between_retry_decision_and_run_claim_stops_worker(project, monkeypatch, change):
    parent = failed_attempt(project)
    start = runner.RUNNER.start

    def racing_start(**kwargs):
        tid = parent["task_id"]
        if change == "revised":
            db.revise_task(tid, dict(expected_revision=0, correction="Stop", request_id="revision"))
        else:
            manual = db.create_run(tid, "local-probe", str(project), route="probe", provider="offline")
            db.update_run(manual["id"], status="completed", ended_at=time.time())
        return start(**kwargs)

    monkeypatch.setattr(runner.RUNNER, "start", racing_start)
    result = recover.auto_retry()
    for item in result["retried"]:
        runner.RUNNER.wait(item["child_run_id"], timeout=10, poll=.03)
    assert not (project / "effect").exists()
    assert not result["retried"]
    assert not db.active_locks() and not scheduler.snapshot()["items"]


def test_two_simultaneous_scans_only_launch_one_child(project, monkeypatch):
    parent = failed_attempt(project)
    original = recover.retry_plan
    barrier = threading.Barrier(2)

    def both_decide(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result["retry"]
        barrier.wait(10)
        return result

    def launch(**options):
        child = db.create_run(parent["task_id"], "local-probe", str(project),
                              rid=options.get("reserved_id", ""), parent_run_id=parent["id"])
        with (project / "count").open("a") as log:
            log.write("1")
        db.update_run(child["id"], status="completed", ended_at=time.time())
        return child

    monkeypatch.setattr(recover, "retry_plan", both_decide)
    monkeypatch.setattr(runner.RUNNER, "start", launch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: recover.auto_retry(), range(2)))
    assert (project / "count").read_text() == "1"
    assert len(db.list_runs(parent["task_id"])) == 2
    assert sum(len(result["retried"]) for result in results) == 1


def test_malformed_ticket_does_not_block_next_directory(project, monkeypatch):
    original = runner.Runner()
    monkeypatch.setattr(original, "kick_queue", lambda: None)
    task = db.create_task("Two independent requests")
    first = original.start(task["id"], "probe", cwd=str(project), queue=True, verify_run=False)
    other = project.with_name("other")
    other.mkdir()
    second = original.start(task["id"], "probe", cwd=str(other), queue=True, verify_run=False)
    with db.connect() as conn:
        conn.execute("UPDATE run_schedule SET ticket_json='{' WHERE run_id=?", (first["id"],))
    restarted = runner.Runner()
    restarted.kick_queue()
    assert restarted.wait(first["id"], timeout=10, poll=.03)["status"] == "failed"
    assert restarted.wait(second["id"], timeout=10, poll=.03)["status"] == "completed"
    assert not (project / "effect").exists()
    assert (other / "effect").read_text() == "written"
    assert not db.active_locks() and not scheduler.snapshot()["items"]


def test_foreign_workspace_cannot_mutate_active_slot(project, monkeypatch):
    task = db.create_task("Leave active slot alone")
    row = db.create_run(task["id"], "local-probe", str(project), lock=True,
                        admission={"harness": "claude", "provider": "offline"})
    rid = row["id"]
    scheduler.child(rid, 111)
    with monkeypatch.context() as changed:
        changed.setenv("SODUS_WORKSPACE", "unrelated")
        scheduler.use_provider(rid, "other")
        scheduler.child(rid, 222)
        scheduler.release(rid)
    assert scheduler.get(rid)["provider"] == "offline"
    assert scheduler.get(rid)["phase"] == "active"
    with db.connect() as conn:
        assert conn.execute("SELECT worker_pid FROM run_schedule WHERE run_id=?", (rid,)).fetchone()[0] == 111

"""Check the TDD pipeline through a real test subprocess and a temporary database."""
import json
import sys

import pytest

from sodus import config, db, jobs, tdd


@pytest.mark.parametrize("case,expected", [
    ("normal", "done"), ("failed", "failed"), ("running", "running"),
    ("stalled", "stalled"), ("tamper", "needs_review"), ("review", "needs_review"),
    ("writer_failed", "failed"), ("missing_dep", "failed"),
])
def test_tdd_execution_contract(tmp_path, monkeypatch, case, expected):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    repo = tmp_path / "repo"
    repo.mkdir()
    test = repo / "test_calc.py"
    source = repo / "calc.py"
    source.write_text("answer=1\n")
    tid = db.create_task("Make answer equal two")["id"]
    calls = []

    def start(task_id, agent, cwd, **kwargs):
        calls.append(agent)
        rid = db.create_run(task_id, agent, cwd)["id"]
        state = "completed"
        if agent == "writer":
            test.write_text("import missing_lib_98edf\n" if case == "missing_dep"
                            else "import calc\nassert calc.answer == 2\n")
            if case == "writer_failed":
                state = "failed"
        elif case == "tamper":
            test.write_text("assert True\n")
        else:
            source.write_text("answer=2\n")
            if case in ("failed", "running", "stalled"):
                state = case
        db.update_run(rid, status=state)
        return db.get_run(rid)

    def review(rid, **kwargs):
        calls.append("judge")
        return dict(status="completed", ok=True, verdict="revise" if case == "review" else "accept")

    monkeypatch.setattr(tdd, "plan", lambda *a: dict(cmd=[sys.executable, "-B", test.name], kind="custom"))
    monkeypatch.setattr(tdd.RUNNER, "start", start)
    monkeypatch.setattr(tdd.RUNNER, "wait", db.get_run)
    monkeypatch.setattr(tdd.review_mod, "run_review", review)
    params = dict(task_id=tid, cwd=str(repo), writer="writer", impl="impl", retries=1, review=True)
    pid = db.create_pipeline("tdd", params)["id"]
    jobs.Jobs()._run(pid, "tdd", params)
    row = db.get_pipeline(pid)
    result = json.loads(row["result_json"])
    assert result["ok"] is (case == "normal")
    assert (row["status"] == "completed") is (case == "normal")
    assert db.get_task(tid)["status"] == expected
    if case in ("writer_failed", "missing_dep"):
        assert calls == ["writer"]
    elif case in ("normal", "review"):
        assert calls == ["writer", "impl", "judge"]
    else:
        assert calls == ["writer", "impl"]
        if case == "tamper":
            assert result["tests_changed"] == ["test_calc.py"]
        else:
            assert not db.artifacts_for(result["runs"][-1])

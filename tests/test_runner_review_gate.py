from __future__ import annotations

import time

import pytest

from sodus import agents, config, coordinator, db, review, routes, runner


@pytest.fixture()
def home(tmp_path, monkeypatch):
    root = tmp_path / "sodus-home"
    root.mkdir()
    monkeypatch.setattr(config, "HOME", root)
    monkeypatch.setenv("SODUS_WORKSPACE", "ws-review-gate")
    return root


def _finalize_with_review(
    home,
    monkeypatch,
    review_result,
    *,
    review_kind="blocking",
    reviewer_route="dsh",
    parent_error=None,
):
    workdir = home / "work"
    workdir.mkdir()
    task = db.create_task(
        goal="Implement a change",
        acceptance="The independent review accepts it",
        title="Review-gated task",
    )
    run = db.create_run(task["id"], "codex", str(workdir), lock=True)
    run_id = run["id"]
    db.update_run(run_id, status="running", error=parent_error)
    run_dir = home / "runs" / run_id
    run_dir.mkdir(parents=True)

    plan = coordinator.CoordinatorPlan(
        executor_route="codex",
        effort="medium",
        reviewer_route=reviewer_route,
        review_kind=review_kind,
        difficulty=4,
        kind="code",
    )
    runner.RUNNER._plans[run_id] = plan
    monkeypatch.setattr(runner, "touched_files", lambda *_: [])
    monkeypatch.setattr(runner.handoff, "decide_draft", lambda **_: {"id": "D-test"})

    observed_statuses = []

    def fake_run_review(target_run_id, **kwargs):
        observed_statuses.append(db.get_run(target_run_id)["status"])
        if isinstance(review_result, BaseException):
            raise review_result
        return review_result

    monkeypatch.setattr(review, "run_review", fake_run_review)

    route = routes.Route(name="codex", agent="codex", providers=("relay-openai",))
    spec = agents.AgentSpec(
        name="codex",
        vendor="codex",
        command=(),
        accepts=(),
    )
    chosen = {
        "texts": ["Implementation finished."],
        "ok": True,
        "error": "",
        "exit_code": 0,
        "usage": {},
        "provider": "relay-openai",
        "session_ref": {},
    }
    attempts = [{
        "provider": "relay-openai",
        "model": "test-model",
        "ok": True,
        "tool_calls": 1,
        "usage": {},
    }]

    try:
        runner.RUNNER._finalize(
            run_id,
            route,
            spec,
            task,
            workdir,
            run_dir,
            attempts,
            chosen,
            time.time() - 1,
            "",
            verify_after=False,
        )
    finally:
        runner.RUNNER._plans.pop(run_id, None)
    return run_id, task["id"], observed_statuses


def test_blocking_review_holds_terminal_state_and_updates_handoff(home, monkeypatch):
    run_id, task_id, observed_statuses = _finalize_with_review(
        home,
        monkeypatch,
        {
            "ok": True,
            "status": "completed",
            "verdict": "revise",
            "review_run": "review-test",
            "summary": "The change needs revision.",
        },
    )

    run = db.get_run(run_id)
    assert observed_statuses == ["running"]
    assert run["status"] == "failed"
    assert "blocking review" in run["error"].lower()
    assert db.get_task(task_id)["status"] == "needs_review"
    handoff = (home / "runs" / run_id / "handoff.md").read_text(encoding="utf-8")
    assert "状态：failed" in handoff

    event_types = [event["type"] for event in db.events_after(run_id)]
    assert "coordinator.review_blocking_failed" in event_types
    assert "run.failed" in event_types
    assert "run.completed" not in event_types



def test_only_completed_successful_accept_passes_a_blocking_gate(home, monkeypatch):
    run_id, task_id, observed_statuses = _finalize_with_review(
        home,
        monkeypatch,
        {
            "ok": True,
            "status": "completed",
            "verdict": "accept",
            "review_run": "review-test",
            "summary": "The change meets the acceptance criteria.",
        },
        parent_error="an earlier attempt failed before fallback succeeded",
    )

    assert observed_statuses == ["running"]
    assert db.get_run(run_id)["status"] == "completed"
    assert db.get_run(run_id)["error"] is None
    assert "run.completed" in [event["type"] for event in db.events_after(run_id)]
    assert db.get_task(task_id)["status"] != "needs_review"


@pytest.mark.parametrize(
    "review_result",
    [
        {"ok": True, "status": "failed", "verdict": "accept"},
        {"ok": True, "status": "running", "verdict": "accept"},
        {"ok": False, "status": "completed", "verdict": "accept"},
        {"ok": True, "status": "completed", "verdict": "unknown"},
        {"ok": True, "status": "completed", "verdict": "reject"},
        {"ok": True, "status": "completed", "verdict": ""},
        None,
    ],
)
def test_incomplete_or_ambiguous_review_fails_closed(home, monkeypatch, review_result):
    run_id, task_id, observed_statuses = _finalize_with_review(
        home, monkeypatch, review_result
    )

    assert observed_statuses == ["running"]
    assert db.get_run(run_id)["status"] == "failed"
    assert db.get_task(task_id)["status"] == "needs_review"
    handoff = (home / "runs" / run_id / "handoff.md").read_text(encoding="utf-8")
    assert "状态：failed" in handoff


def test_review_exception_fails_closed(home, monkeypatch):
    run_id, task_id, observed_statuses = _finalize_with_review(
        home, monkeypatch, RuntimeError("review process crashed")
    )

    assert observed_statuses == ["running"]
    assert db.get_run(run_id)["status"] == "failed"
    assert "review process crashed" in db.get_run(run_id)["error"]
    assert db.get_task(task_id)["status"] == "needs_review"


def test_missing_reviewer_route_fails_closed(home, monkeypatch):
    run_id, task_id, observed_statuses = _finalize_with_review(
        home, monkeypatch, None, reviewer_route=None
    )

    assert observed_statuses == []
    assert db.get_run(run_id)["status"] == "failed"
    assert "no reviewer route" in db.get_run(run_id)["error"]
    assert db.get_task(task_id)["status"] == "needs_review"


def test_advisory_review_does_not_delay_run_completion(home, monkeypatch):
    run_id, task_id, observed_statuses = _finalize_with_review(
        home,
        monkeypatch,
        RuntimeError("advisory reviewer unavailable"),
        review_kind="advisory",
    )

    assert observed_statuses == ["completed"]
    assert db.get_run(run_id)["status"] == "completed"
    assert db.get_task(task_id)["status"] != "needs_review"

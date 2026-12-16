"""Repair loop helpers: findings rendering and review bookkeeping."""

from __future__ import annotations

import json
import time

import pytest

from sodus import config, db, fix, jobs


FINDINGS = [
    {
        "severity": "high",
        "file": "slugify.py",
        "line": 9,
        "issue": "只处理半角空格",
        "evidence": "re.sub(r\" +\", \"-\", text)",
        "suggestion": "用 \\s+",
    },
    {
        "severity": "low",
        "file": "slugify.py",
        "line": 12,
        "issue": "连字符不折叠",
    },
]


def test_render_findings_includes_location_and_evidence():
    text = fix.render_findings(FINDINGS)
    assert "[HIGH] slugify.py:9" in text
    assert "只处理半角空格" in text
    assert "证据：" in text
    assert "[LOW]" in text


def test_render_findings_can_skip_low():
    text = fix.render_findings(FINDINGS, include_low=False)
    assert "[HIGH]" in text
    assert "[LOW]" not in text


def test_render_findings_empty():
    assert "没有给出具体问题" in fix.render_findings([])


def test_latest_review_picks_newest_for_target(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    task = db.create_task("demo", "green")
    target = db.create_run(task["id"], "codex", str(tmp_path))
    first = db.create_run(task["id"], "claude", str(tmp_path))
    second = db.create_run(task["id"], "claude", str(tmp_path))

    db.append_event(
        first["id"],
        1,
        "review.done",
        {"target_run": target["id"], "verdict": "revise", "counts": {}},
    )
    time.sleep(0.02)
    db.append_event(
        second["id"],
        1,
        "review.done",
        {"target_run": target["id"], "verdict": "accept", "counts": {}},
    )
    db.append_event(
        second["id"],
        2,
        "review.done",
        {"target_run": "run-other", "verdict": "reject", "counts": {}},
    )

    latest = fix.latest_review(task["id"], target["id"])
    assert latest["verdict"] == "accept"
    assert latest["review_run"] == second["id"]


def test_latest_review_returns_none_when_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    task = db.create_task("demo", "green")
    assert fix.latest_review(task["id"], "run-missing") is None


@pytest.mark.parametrize("state", ["failed", "running", "stalled", "completed"])
def test_fix_requires_completed_worker(tmp_path, monkeypatch, state):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    monkeypatch.setenv("SODUS_WORKSPACE", "fix-contract")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    tid = db.create_task("check worker outcome")["id"]
    target = db.create_run(tid, "codex", str(tmp_path))["id"]
    db.update_run(target, status="completed", ended_at=db.now())
    child = db.create_run(tid, "stub", str(tmp_path), parent_run_id=target)["id"]
    db.update_run(child, status=state)
    calls = []

    def check(*args, **kwargs):
        calls.append("verify")
        return dict(ok=True, exit=0, cmd=["pytest"])

    def judge(*args, **kwargs):
        calls.append(args[0])
        return dict(ok=True, verdict="accept", status="completed", review_run="r1")

    previous = dict(verdict="revise", reviewer="stub", review_run="r0")
    monkeypatch.setattr(fix, "latest_review", lambda *a: previous)
    monkeypatch.setattr(fix, "pick_fixer", lambda *a: "stub")
    monkeypatch.setattr(fix.RUNNER, "start", lambda *a, **k: db.get_run(child))
    monkeypatch.setattr(fix.verify, "run", check)
    monkeypatch.setattr(fix.review_mod, "run_review", judge)
    params = dict(target_run_id=target, rounds=1, timeout=0)
    pid = db.create_pipeline("fix", params)["id"]
    jobs.Jobs()._run(pid, "fix", params)
    row = db.get_pipeline(pid)
    result = json.loads(row["result_json"])
    passed = state == "completed"
    assert result["ok"] is passed
    assert (row["status"] == "completed") is passed
    assert calls == (["verify", child] if passed else [])
    assert db.get_task(tid)["status"] == ("done" if passed else state)


@pytest.mark.parametrize("cancel", [True, False])
def test_fix_stops_without_reusing_prior_success(tmp_path, monkeypatch, cancel):
    monkeypatch.setattr(config, "HOME", tmp_path / "state")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    tid = db.create_task("change")["id"]
    original = db.create_run(tid, "writer", str(tmp_path))["id"]
    db.update_run(original, status="completed")
    progress = []
    baseline = dict(ok=True, verdict="revise", reviewer="judge", review_run="baseline")
    monkeypatch.setattr(fix, "latest_review", lambda *a: baseline)
    monkeypatch.setattr(fix, "pick_fixer", lambda *a: "stub")
    def start(*args, **kwargs):
        row = db.create_run(tid, "stub", str(tmp_path), parent_run_id=original)
        db.update_run(row["id"], status="completed" if not progress else "failed")
        progress.append("run")
        return row
    def verify(*args, **kwargs):
        progress.append("check")
        return {"ok": True, "exit": 0}
    def review(*args, **kwargs):
        progress.append("review")
        return baseline
    monkeypatch.setattr(fix.RUNNER, "start", start)
    monkeypatch.setattr(fix.verify, "run", verify)
    monkeypatch.setattr(fix.review_mod, "run_review", review)
    result = fix.run_fix(original, rounds=2, cancelled=lambda: cancel and "check" in progress)
    assert result["ok"] is False
    assert progress == (["run", "check"] if cancel else ["run", "check", "review", "run"])
    if not cancel:
        assert result["worker_status"] == "failed"

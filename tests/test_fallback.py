"""Failover: a chain may only retry work that never started.

The fake CLI here is driven by its base URL: any endpoint whose host contains
`boom` answers 401. That keeps the test about the fallback rule instead of
about a mock library.
"""

from __future__ import annotations

import json
import sys
import textwrap

import pytest

from sodus import agents, config, db, providers, routes, runner

FAKE = textwrap.dedent(
    """
    import json, os, sys

    base = os.environ.get("ANTHROPIC_BASE_URL", "")
    boom = "boom" in base
    touched = "touches" in base

    def emit(obj):
        print(json.dumps(obj), flush=True)

    if "lost" in base:
        from pathlib import Path
        with Path("edited").open("a") as f:
            f.write("one")
        if "timeout" in base:
            print("upstream timed out", flush=True)
        sys.exit(7)

    if boom and touched:
        # it acted before the endpoint died: exactly the case that must not
        # be retried, because a second endpoint would replay the edit
        emit({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "x"}}
        ], "usage": {"input_tokens": 5, "output_tokens": 1}}})
        emit({"type": "result", "is_error": True, "result": "401 Unauthorized",
              "session_id": "s"})
        sys.exit(1)

    if boom:
        emit({"type": "result", "is_error": True, "result": "401 Unauthorized",
              "session_id": "s"})
        sys.exit(1)

    emit({"type": "system", "subtype": "init", "session_id": "s-ok", "model": "fake"})
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}],
          "usage": {"input_tokens": 10, "output_tokens": 5}}})
    emit({"type": "result", "result": "done", "session_id": "s-ok",
          "usage": {"input_tokens": 10, "output_tokens": 5}})
    sys.exit(0)
    """
)


@pytest.fixture()
def fake_chain(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    scripts = tmp_path / "fake.py"
    scripts.write_text(FAKE, encoding="utf-8")
    monkeypatch.setitem(
        agents.SPECS,
        "fake",
        agents.AgentSpec(
            name="fake",
            vendor="claude",
            command=(sys.executable, str(scripts)),
            accepts=(providers.ANTHROPIC,),
        ),
    )
    work = tmp_path / "work"
    work.mkdir()

    def make(name: str, host: str) -> None:
        providers.upsert(
            providers.Provider(
                name=name,
                protocol=providers.ANTHROPIC,
                base_url=f"https://{host}.test",
                key_secret="FAKE_KEY",
            )
        )

    def chain(*names: str) -> None:
        routes.upsert(routes.Route(name="fake", agent="fake", providers=names))

    monkeypatch.setenv("FAKE_KEY", "sk")
    monkeypatch.setattr(config, "load_secrets", lambda ws=None: {"FAKE_KEY": "sk"})
    return type("Rig", (), {"make": staticmethod(make), "chain": staticmethod(chain), "work": work})


def _task() -> dict:
    return db.create_task("goal", acceptance="do it")


def test_an_endpoint_that_failed_before_acting_is_replaced(fake_chain):
    fake_chain.make("bad", "boom")
    fake_chain.make("good", "good")
    fake_chain.chain("bad", "good")
    task = _task()

    run = runner.RUNNER.start(task["id"], "fake", cwd=str(fake_chain.work))
    finished = runner.RUNNER.wait(run["id"], timeout=60)

    assert finished["status"] == "completed"
    assert finished["provider"] == "good"
    usage = json.loads(finished["usage_json"])
    assert [a["provider"] for a in usage["attempts"]] == ["bad", "good"]
    types = [e["type"] for e in db.events_after(run["id"])]
    assert "run.fallback" in types


def test_a_worker_that_already_acted_is_never_retried(fake_chain):
    """The whole reason the rule exists: no duplicated side effects."""
    fake_chain.make("bad", "boom-touches")
    fake_chain.make("good", "good")
    fake_chain.chain("bad", "good")
    task = _task()

    run = runner.RUNNER.start(task["id"], "fake", cwd=str(fake_chain.work))
    finished = runner.RUNNER.wait(run["id"], timeout=60)

    assert finished["status"] == "failed"
    assert finished["provider"] == "bad"
    usage = json.loads(finished["usage_json"])
    assert [a["provider"] for a in usage["attempts"]] == ["bad"]
    types = [e["type"] for e in db.events_after(run["id"])]
    assert "run.fallback" not in types


def test_the_chain_ends_when_the_last_endpoint_also_fails(fake_chain):
    fake_chain.make("bad", "boom")
    fake_chain.make("worse", "boom-two")
    fake_chain.chain("bad", "worse")
    task = _task()

    run = runner.RUNNER.start(task["id"], "fake", cwd=str(fake_chain.work))
    finished = runner.RUNNER.wait(run["id"], timeout=60)

    assert finished["status"] == "failed"
    usage = json.loads(finished["usage_json"])
    assert [a["provider"] for a in usage["attempts"]] == ["bad", "worse"]


def test_success_on_the_first_endpoint_records_one_attempt(fake_chain):
    fake_chain.make("good", "good")
    fake_chain.chain("good")
    task = _task()

    run = runner.RUNNER.start(task["id"], "fake", cwd=str(fake_chain.work))
    finished = runner.RUNNER.wait(run["id"], timeout=60)

    assert finished["status"] == "completed"
    usage = json.loads(finished["usage_json"])
    assert [a["provider"] for a in usage["attempts"]] == ["good"]


def test_the_handoff_names_the_endpoint_that_ran(fake_chain):
    fake_chain.make("bad", "boom")
    fake_chain.make("good", "good")
    fake_chain.chain("bad", "good")
    task = _task()

    run = runner.RUNNER.start(task["id"], "fake", cwd=str(fake_chain.work))
    runner.RUNNER.wait(run["id"], timeout=60)

    from pathlib import Path

    text = Path(config.HOME / "runs" / run["id"] / "handoff.md").read_text(encoding="utf-8")
    assert "端点：good" in text
    assert "回退：bad → good" in text


def test_forbidden_provider_is_never_attempted(fake_chain):
    fake_chain.make("included", "boom")
    fake_chain.make("extra", "good")
    fake_chain.chain("included", "extra")
    (config.HOME / "config.json").write_text(json.dumps({"routing": {
        "allowed_providers": ["included"], "billing": {"included": "subscription", "extra": "api"}
    }}))
    run = runner.RUNNER.start(_task()["id"], "fake", cwd=str(fake_chain.work))
    done = runner.RUNNER.wait(run["id"], timeout=20)
    assert done["status"] == "failed"
    attempts = json.loads(done["usage_json"])["attempts"]
    assert [x["provider"] for x in attempts] == ["included"]
    assert attempts[0]["billing"] == "subscription"


def test_unconfirmed_billing_is_not_included(fake_chain):
    fake_chain.make("extra", "good")
    fake_chain.chain("extra")
    (config.HOME / "config.json").write_text(json.dumps({"routing": {"included_only": True}}))
    tid = _task()["id"]
    with pytest.raises(RuntimeError, match="billing"):
        runner.RUNNER.start(tid, "fake", cwd=str(fake_chain.work))
    assert db.list_runs(tid) == []


def test_attempt_separates_model_and_billing_sources(fake_chain):
    fake_chain.make("good", "good")
    fake_chain.chain("good")
    row = runner.RUNNER.start(_task()["id"], "fake", cwd=str(fake_chain.work), model="wanted")
    done = runner.RUNNER.wait(row["id"], timeout=20)
    attempt, = json.loads(done["usage_json"])["attempts"]
    assert attempt["requested_model"] == attempt["sent_model"] == "wanted"
    assert attempt["reported_model"] == "fake"
    assert attempt["model_status"] == "mismatch" and attempt["billing"] == "unknown"


def test_only_confirmed_included_provider_runs_and_history_does_not_change(fake_chain):
    fake_chain.make("paid", "good")
    fake_chain.make("included", "good")
    fake_chain.chain("paid", "included")
    path = config.HOME / "config.json"
    settings = {"included_only": True, "included_available": ["included"],
                "billing": {"paid": "api", "included": "subscription"}}
    path.write_text(json.dumps({"routing": settings}))
    rid = runner.RUNNER.start(_task()["id"], "fake", cwd=str(fake_chain.work))["id"]
    assert runner.RUNNER.wait(rid, timeout=10)["provider"] == "included"
    settings["included_available"] = []
    path.write_text(json.dumps({"routing": settings}))
    with pytest.raises(RuntimeError, match="billing"):
        runner.RUNNER.start(_task()["id"], "fake", cwd=str(fake_chain.work))
    assert json.loads(db.get_run(rid)["usage_json"])["attempts"][0]["billing"] == "subscription"


@pytest.mark.parametrize("host", ["lost", "lost-timeout"])
def test_no_receipt_after_a_write_never_reissues_work(fake_chain, host):
    from sodus import recover

    fake_chain.make("first", host)
    fake_chain.make("second", "good")
    fake_chain.chain("first", "second")
    row = runner.RUNNER.start(_task()["id"], "fake", cwd=str(fake_chain.work), verify_run=False)
    finished = runner.RUNNER.wait(row["id"], timeout=20)
    assert (fake_chain.work / "edited").read_text() == "one"
    assert finished["status"] == "failed"
    assert [a["provider"] for a in json.loads(finished["usage_json"])["attempts"]] == ["first"]
    assert db.events_filtered(row["id"], ("run.receipt_uncertain",))
    assert recover.retry_plan(finished)["gate"] == "managed-step"
    assert not db.write_holder(fake_chain.work)

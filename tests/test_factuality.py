"""Routing quality must not depend on names, network availability or invented receipts."""
import json
import time

import pytest

from sodus import config, policy, routes


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(policy, "REPORTS", tmp_path / "reports")
    routes.save({name: routes.Route(name, "codex", ("relay-openai",), model, "high")
                 for name, model in [("a", "lab-one"), ("b", "lab-two")]})
    return tmp_path


def entry(model, accuracy, hallucination):
    return {"slug": model, "name": model + " (High)", "reasoning_model": True,
            "evaluations": {"aa_omniscience_accuracy": accuracy,
                            "aa_omniscience_non_hallucination_rate": 1 - hallucination}}


def data():
    return {"data": [entry("lab-one", .5, .5), entry("lab-two", .6, .1)]}


def test_new_model_changes_fact_choice_without_network_or_code_change(home):
    task = policy.assess("核实论文的引用和出处", review=False)
    assert task["verification"] == "sources"
    assert policy.recommend(task)["route"] == "a"
    from sodus import factuality
    factuality.store(data())
    result = policy.recommend(task)
    assert result["route"] == "b"
    picked = result["scoring"]["candidates"][0]
    assert picked["knowledge"]["accuracy"] == .6
    assert picked["knowledge"]["hallucination"] == pytest.approx(.1)
    assert picked["knowledge_delta"] > 0
    assert policy.recommend(dict(task, verification="machine"))["route"] == "a"
    assert policy.recommend(dict(task, verification="unknown"))["route"] == "a"


def test_stale_bad_and_mismatched_evidence_never_promotes(home):
    from sodus import factuality
    factuality.store(data())
    with pytest.raises(ValueError):
        factuality.store({"data": [entry("lab-two", 90, .1)]})
    assert factuality.read()
    assert not factuality.read(now=time.time() + 16 * 86400)
    assert factuality.match(factuality.read(), "lab-two", "low") is None
    assert factuality.match(factuality.read(), "lab-two", "default") is None
    assert factuality.match(factuality.read(), "lab-two-latest", "high") is None
    assert factuality.match(factuality.read(), "lab-two", "high")
    (home / "omniscience.json").write_text("{", encoding="utf8")
    assert not factuality.read()


def test_knowledge_and_guessing_are_independent(home):
    from sodus import factuality
    task = policy.assess("核实引用来源", review=False)
    for a, b in [((.5,.3),(.6,.3)), ((.6,.4),(.6,.2))]:
        factuality.store({"data": [entry("lab-one", *a), entry("lab-two", *b)]})
        assert policy.recommend(task)["route"] == "b"


def test_alias_does_not_inherit_old_model_history(home):
    from sodus import db
    task = db.create_task("test")
    run = db.create_run(task["id"], "codex", str(home), route="a", model="lab-old")
    db.update_run(run["id"], status="completed")
    assert policy._run_history("a")["samples"] == 0


def test_local_grades_refresh_and_do_not_mix_with_public_results(home):
    from sodus import factuality
    factuality.store(data())
    task = policy.assess("核实论文出处", review=False)
    file = home / "factual-checks.json"
    batch = dict(suite="facts-1", tested_at=time.time(), results=[
        dict(model="lab-one", effort="high", correct=80, wrong=2, abstained=18),
        dict(model="lab-two", effort="high", correct=55, wrong=40, abstained=5)])
    file.write_text(json.dumps(batch))
    row = policy.recommend(task)["scoring"]["candidates"][0]
    assert row["route"] == "a" and row["knowledge"]["source"] == "local"
    assert row["knowledge"]["hallucination"] == .1
    batch["results"].pop()
    file.write_text(json.dumps(batch))
    assert policy.recommend(task)["route"] == "b"


def test_api_scheduled_fetch_is_opt_in_and_cached(home, monkeypatch):
    import io
    from sodus import factuality

    calls = []

    class FakeTransport:
        def open(self, request, timeout):
            calls.append(request.full_url)
            assert request.get_header("X-api-key") == "example"
            assert request.data is None
            return io.BytesIO(json.dumps(data()).encode())

    monkeypatch.setattr(factuality.urllib.request, "build_opener", lambda handler: FakeTransport())
    monkeypatch.delenv("SODUS_AA_API_KEY", raising=False)
    assert factuality.refresh() == "offline"
    monkeypatch.setenv("SODUS_AA_API_KEY", "example")
    assert factuality.refresh() == "updated"
    assert factuality.refresh() == "current"
    assert calls == ["https://artificialanalysis.ai/api/v2/language/models"]
    assert "example" not in (home / "omniscience.json").read_text()


def test_coordinator_keeps_source_checks_even_in_testable_repos(home):
    from sodus import coordinator, factuality
    factuality.store(data())
    def plan(text, **kwargs):
        return coordinator.plan(text, rules_only=True, machine_check=True, skip_review=True, **kwargs)
    assert plan("修复 app.py 函数，添加 pytest 单元测试").assessment["verification"] == "machine"
    assert plan("核实论文出处").executor_route == "b"
    assert plan("核实论文出处", model_override=True).executor_route == "a"
    assert plan("核实论文出处", executor="a").executor_route == "a"


def test_history_cannot_certify_facts(home, monkeypatch):
    def measures(need, present):
        return ({k: dict(measured_by="history", solve_rate=1 if k=="b" else 0, attempts=10)
                 for k in present}, {k: {"status":"unknown", "note":"fixture"} for k in present})
    monkeypatch.setattr(policy, "_live_measures", measures)
    result = policy.recommend(dict(verification="sources", difficulty=2))
    assert all(c["solve_rate"] is None for c in result["scoring"]["candidates"])
    result = policy.recommend(dict(verification="machine", difficulty=2))
    assert result["route"] == "b"


def test_auto_dispatch_keeps_the_score_evidence(home, monkeypatch):
    from sodus import factuality, routing
    factuality.store(data())
    monkeypatch.setattr(config, "role_defaults", lambda: {"executor": ("a", "test")})
    monkeypatch.setattr(routes, "ready", lambda name: True)
    decision = routing.decide({"goal": "核实论文出处"}, "auto", preview=True, skip_review=True)
    assert decision["route"] == "b"
    row = decision["recommendation"]["scoring"]["candidates"][0]
    assert row["knowledge"]["source"] == "AA-Omniscience"
    from sodus import dispatch
    view = dispatch.compare(dict(candidates=["a", "b"], compare="核实论文出处"))["comparison"]
    assert view["verification"] == "sources"
    assert view["knowledge"]["model"] == "lab-two"
    monkeypatch.setattr(routing, "protects_native_default", lambda: True)
    monkeypatch.setattr(routing, "ready_route", lambda recommendation: "")
    blocked = dispatch.compare(dict(candidates=["a"], compare="核实论文出处"))["comparison"]
    assert blocked["verification"] == "sources" and blocked["auto"]["route"] is None
    assert "knowledge" not in blocked

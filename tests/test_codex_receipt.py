"""Codex rollout facts must belong to the specific invocation."""
import datetime
import json

import pytest

from sodus import agents, capabilities, config, db, providers, runner


def test_codex_scoped_receipt_replays_without_changing_ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(config,"HOME",tmp_path/"state")
    config.HOME.mkdir()
    monkeypatch.setenv("SODUS_WORKSPACE","trial")
    monkeypatch.setenv("CODEX_HOME",str(tmp_path))
    config.config_path().write_text(json.dumps({"harnesses":{"codex":{"native":True}}}))
    sid="12345678-1234-1234-1234-abcdef123456"
    cwd=tmp_path/"project"
    cwd.mkdir()
    p=tmp_path/"sessions"/"2026"/"12"/"15"/f"rollout-test-{sid}.jsonl"
    p.parent.mkdir(parents=True)
    def event(sec,typ,**payload):
        return dict(timestamp=f"2026-12-15T21:10:{sec:02}Z",type=typ,payload=payload)
    events=[event(1,"session_meta",session_id=sid,cwd=str(cwd),cli_version="0.1",model_provider="openai",
                  creator_account_id="private",base_instructions="private"),
            event(3,"turn_context",turn_id="old",cwd=str(cwd),model="previous"),
            event(5,"event_msg",type="task_started",turn_id="now"),
            event(6,"turn_context",turn_id="now",cwd=str(cwd),model="model-new",effort="high"),
            event(7,"event_msg",type="token_count",rate_limits={"plan_type":"example-plan","account":"private"}),
            event(8,"event_msg",type="task_complete",turn_id="now",last_agent_message="private"),
            event(9,"turn_context",turn_id="next",cwd=str(cwd),model="later")]
    def save():
        p.write_text("".join(json.dumps(e)+"\n" for e in events),encoding="utf8")
    save()
    ref=dict(session_id=sid,provider="codex",cwd=str(cwd),home_id=capabilities.home_id(tmp_path))
    t=datetime.datetime.fromisoformat("2026-12-15T21:10:04Z").timestamp()
    tid=db.create_task("probe")["id"]
    rid=db.create_run(tid,"native-codex",str(cwd),provider="native-codex",route="native-codex")["id"]
    db.update_run(rid,status="completed",session_ref_json=json.dumps(ref),started_at=t,ended_at=t+4.5)
    original=db.get_run(rid)
    result=capabilities.describe(run_id=rid)["observed"]
    receipt=result["receipt"]
    assert receipt["context_model"]=="model-new" and receipt["effort"]=="high"
    assert receipt["plan_type"]=="example-plan" and result["reported_model"] is None
    assert "private" not in json.dumps(receipt)
    assert db.get_run(rid)==original
    attempt=dict(started_at=t,ended_at=t+4.5,session_ref=ref,usage={"input_tokens":10},
                 provider="native-codex",model="")
    runner.RUNNER._price(attempt,agents.get("native-codex"),providers.get("native-codex"),{},None)
    assert attempt["harness_receipt"]==receipt and attempt["usage"].get("cost") is None
    for index,key,value in [(0,"session_id","other"),(0,"cwd",str(tmp_path)),(3,"turn_id","mismatch"),
                            (3,"cwd",str(tmp_path)),(5,"turn_id","wrong")]:
        payload=events[index]["payload"]
        old=payload[key]
        payload[key]=value
        save()
        assert capabilities.describe(run_id=rid)["observed"]["receipt"] is None
        payload[key]=old
    events.append(events[2])
    save()
    assert capabilities.describe(run_id=rid)["observed"]["receipt"] is None


@pytest.mark.parametrize("case",["cumulative","already_local","repeated","inconsistent","reset"])
def test_resume_uses_only_this_turn_when_both_counters_agree(tmp_path, monkeypatch, case):
    monkeypatch.setattr(config,"HOME",tmp_path/"state")
    config.HOME.mkdir()
    monkeypatch.setenv("CODEX_HOME",str(tmp_path))
    config.config_path().write_text(json.dumps({"harnesses":{"codex":{"native":True}}}))
    sid="12345678-9999-1234-1234-abcdef123456"
    work=tmp_path/"code"
    work.mkdir()
    path=tmp_path/"sessions"/"2026"/"12"/"15"/f"rollout-test-{sid}.jsonl"
    path.parent.mkdir(parents=True)
    def event(s,kind,**fields):
        return dict(timestamp=f"2026-12-15T21:00:{s:02}Z",type=kind,payload=fields)
    def counts(inp,cache,out):
        return dict(input_tokens=inp,cached_input_tokens=cache,output_tokens=out,cache_write_input_tokens=0)
    def sample(sec,total,last):
        return event(sec,"event_msg",type="token_count",info=dict(total_token_usage=total,last_token_usage=last))
    base=counts(52822,25926,184)
    end=counts(80095,52727,216)
    data=[event(0,"session_meta",session_id=sid,cwd=str(work)),sample(1,base,base),
          event(3,"event_msg",type="task_started",turn_id="t"),
          event(4,"turn_context",turn_id="t",model="gpt",cwd=str(work)),
          sample(5,counts(53822,26826,194),counts(1000,900,10)),
          sample(6,end,counts(26273,25901,22)),
          event(7,"event_msg",type="task_complete",turn_id="t")]
    if case=="repeated":
        data.insert(5,data[4])
    if case=="inconsistent":
        data[5]["payload"]["info"]["last_token_usage"]["output_tokens"]=200
    if case=="reset":
        data[1]["payload"]["info"]["total_token_usage"]=counts(927000,50100,301)
    path.write_text("".join(json.dumps(e)+"\n" for e in data),encoding="utf8")
    start=datetime.datetime.fromisoformat("2026-12-15T21:00:02Z").timestamp()
    ref=dict(provider="codex",session_id=sid,cwd=str(work),continuation="resumed")
    expected=dict(input_tokens=472,cache_read=26801,output_tokens=32,cache_write=0)
    raw=dict(input_tokens=27368,cache_read=52727,output_tokens=216,cache_write=0)
    attempt=dict(usage=dict(expected if case=="already_local" else raw),
                 started_at=start,ended_at=start+6,session_ref=ref)
    row=db.create_run(db.create_task("tokens")["id"],"native-codex",str(work),route="native-codex",provider="native-codex")
    db.update_run(row["id"],started_at=start,ended_at=start+6,status="completed",
                  session_ref_json=json.dumps(ref),usage_json=json.dumps({**attempt["usage"],"attempts":[
                      {"receipt":{"source":"codex_turn_context"},"continuation":"resumed"}]}))
    runner.RUNNER._price(attempt,agents.get("native-codex"),providers.get("native-codex"),{},None)
    view=capabilities.describe(run_id=row["id"])["observed"]
    if case in ("inconsistent","reset"):
        assert "turn_tokens" not in attempt["harness_receipt"]
        assert view["tokens"]==raw
    else:
        assert {k:attempt["usage"][k] for k in expected}==expected
        assert view["tokens"]==expected
        assert attempt["harness_receipt"]["turn_tokens"]==expected
        assert attempt["harness_receipt"]["session_tokens"]==raw
        if case!="already_local":
            assert view["recorded_tokens"]==raw
            assert json.loads(db.get_run(row["id"])["usage_json"])["output_tokens"]==216

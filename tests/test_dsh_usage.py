import datetime
import json
from pathlib import Path

import pytest
import zstandard

from sodus import agents, config, db, meter, pricing, providers, runner

TZ=datetime.timezone(datetime.timedelta(hours=8))
SID="session-f903f60b-88f9-4b4c-bfe6-292941f1a1cd"


def day(hour=3):
    return datetime.datetime(2026,12,16,hour,0,tzinfo=TZ).timestamp()


def write_session(home, cwd, stamp, provider="deepseek-official"):
    path=home/"sessions"/"project"/SID/"session.v4.jsonl.zstd"
    path.parent.mkdir(parents=True, exist_ok=True)
    events=[{"type":"session","id":SID,"cwd":str(cwd)}]
    def emit(t, delta, data):
        events.append(dict(type=t, time=int((stamp+delta)*1000), seq=len(events), data=data))
    emit("request/header",-100,{"header":{"config":{"model":"previous"}}})
    emit("assistant/message",-90,{"usage":{"inputTokens":999999}})
    emit("turn/start",0,{"turn":2})
    emit("request/header",0,{"header":{"tools":[{"name":"read","description":"private"}],
                                       "config":{"provider":provider,"model":"deepseek-flash","reasoningEffort":"high"}}})
    emit("request/context",0,{"contextWindow":1048576,"model":"deepseek-flash","provider":provider})
    emit("user/message",0,{"content":"secret request","source":{"kind":"skill-catalog",
         "entries":[{"name":"skill1","description":"secret material"}]}})
    emit("session/title-llm-request",1,{"system":"private"})
    for dt,inp,out,cached in [(1,9961,157,0),(4,9643,15129,10112)]:
        emit("assistant/message",dt,{"message":{"source":{"model":"deepseek-flash","provider":provider}},
             "usage":{"inputTokens":inp,"outputTokens":out,"cacheReadTokens":cached,"cacheWriteTokens":0}})
    emit("turn/end",5,{"turn":2})
    path.write_bytes(b"".join(zstandard.ZstdCompressor().compress((json.dumps(x)+"\n").encode()) for x in events))
    return path


@pytest.fixture
def run_case(tmp_path,monkeypatch):
    monkeypatch.setattr(config,"HOME",tmp_path/"state")
    monkeypatch.setattr(Path,"home",classmethod(lambda cls:tmp_path))
    monkeypatch.setenv("SODUS_WORKSPACE","trial")
    workspace=tmp_path/"project"
    workspace.mkdir()
    start=day()
    write_session(tmp_path/".dsh",workspace,start)
    return workspace,dict(started_at=start,ended_at=start+8,model="",provider="deepseek",
                          usage=dict(input_tokens=19604,output_tokens=15286,cache_read=10112,cache_write=0),
                          session_ref={"session_id":SID,"cwd":str(workspace),"continuation":"resumed"})


def test_native_receipt_keeps_only_this_turn_and_prices_nonzero_usage(run_case,monkeypatch):
    cwd,attempt=run_case
    before=meter.Reading(9.50,"cny","balance")
    monkeypatch.setattr(meter,"read",lambda *a,**kw:before)
    gateway=[]
    monkeypatch.setattr(meter,"request_cost",lambda *a,**kw:gateway.append(True) or (99,40))
    runner.RUNNER._price(attempt,agents.get("dsh"),providers.load()["deepseek"],{},before)
    assert not gateway, "a lifetime session total cannot price a resumed turn"
    u=attempt["usage"]
    assert u["cost"]==pytest.approx(0.08095024,abs=1e-9)
    assert u["cost_basis"]=="list_price" and u["meter_observed"]==0
    assert attempt["reported_model"]=="deepseek-flash"
    receipt=attempt["harness_receipt"]
    assert receipt["requests"]==2 and receipt["auxiliary_requests"]==1
    assert (receipt["context_window"],receipt["tools"],receipt["skills"])==(1048576,1,1)
    assert "secret" not in json.dumps(receipt) and "private" not in json.dumps(receipt)


def test_zero_balance_delta_without_matching_session_is_unknown(run_case,monkeypatch):
    _,attempt=run_case
    attempt["session_ref"]["session_id"]="session-missing"
    before=meter.Reading(15,"cny","balance")
    monkeypatch.setattr(meter,"request_cost",lambda *a,**kw:None)
    monkeypatch.setattr(meter,"read",lambda *a,**kw:before)
    runner.RUNNER._price(attempt,agents.get("dsh"),providers.load()["deepseek"],{},before)
    assert attempt["usage"].get("cost") is None
    assert attempt["usage"]["meter_observed"]==0


def test_peak_crossing_and_provider_guard(run_case,tmp_path):
    from sodus import dsh_usage
    cwd,attempt=run_case
    at=day(9)-2
    home=tmp_path/".dsh"
    write_session(home,cwd,at)
    receipt=dsh_usage.receipt(home,SID,cwd,at,at+8)
    assert receipt["estimate_cny"]==pytest.approx(0.010589+2*0.07036124,abs=1e-9)
    assert dsh_usage.receipt(home,SID,cwd.parent,at,at+8) is None
    assert dsh_usage.receipt(home,SID,cwd,day(),day()+10) is None
    write_session(home,cwd,at,"other-relay")
    assert dsh_usage.receipt(home,SID,cwd,at,at+8)["estimate_cny"] is None


def test_deepseek_public_holidays_are_idle():
    for y,m,d in [(2026,10,1),(2026,6,19),(2027,2,10),(2027,9,15)]:
        assert not pricing.is_peak(datetime.datetime(y,m,d,10,tzinfo=TZ).timestamp())


def test_balance_meter_waits_for_decrease_and_stops(monkeypatch):
    before=meter.Reading(9,"cny","balance")
    values=iter([before,meter.Reading(8,"cny","balance")])
    monkeypatch.setitem(meter.READERS,"deepseek",lambda *a:next(values))
    monkeypatch.setattr(meter.time,"sleep",lambda *_:None)
    assert meter.read(providers.load()["deepseek"],{},settle_from=before).value==8


@pytest.mark.parametrize("legacy", [False, True])
def test_historical_receipt_uses_readonly_lookup(run_case, tmp_path, monkeypatch, legacy):
    from sodus import capabilities
    workspace, attempt = run_case
    tid = db.create_task("Review only")["id"]
    if legacy:
        attempt["session_ref"]["cwd"] = ""
    row = db.create_run(tid, "dsh", str(workspace), route="dsh",provider="deepseek")
    db.update_run(row["id"], status="completed", started_at=attempt["started_at"],
                  ended_at=attempt["ended_at"], session_ref_json=json.dumps(attempt["session_ref"]),
                  usage_json=json.dumps({**attempt["usage"], "cost":0.0, "cost_basis":"metered"}))
    before = db.get_run(row["id"])
    result = capabilities.describe(run_id=row["id"])["observed"]
    assert result["receipt"]["reported_model"]=="deepseek-flash"
    assert result["receipt"]["estimate_cny"]==pytest.approx(.08095024,abs=1e-9)
    assert result["recorded_cost"]==0 and result["source"]=="native_replay"
    assert db.get_run(row["id"])==before
    monkeypatch.setenv("SODUS_WORKSPACE","outside")
    with pytest.raises(KeyError):
        capabilities.describe(run_id=row["id"])


def test_corrupt_or_wrong_log_cannot_supply_a_receipt(run_case, tmp_path):
    from sodus import dsh_usage
    workspace, attempt = run_case
    f=next((tmp_path/".dsh").rglob("*.zstd"))
    f.write_bytes(b"not a frame")
    assert dsh_usage.for_attempt(tmp_path/".dsh",attempt) is None
    assert dsh_usage.receipt(tmp_path/".dsh","../wrong",workspace,0,100) is None


def test_observation_does_not_relabel_old_messages(tmp_path):
    from sodus import observe
    f=write_session(tmp_path,tmp_path,day())
    model,messages=observe.parse_session(f)
    assert model=="deepseek-flash"
    assert [m["model"] for m in messages]==["previous","deepseek-flash","deepseek-flash"]


def test_observation_does_not_assume_official_billing_for_other_providers(tmp_path):
    from sodus import observe
    write_session(tmp_path, tmp_path, day(), provider="other-relay")
    result = observe.scan(dry_run=True, root_dir=tmp_path)
    assert result["messages"] == result["unpriced"] == 3
    assert result["cost"] == {}



def test_known_dsh_estimate_never_waits_for_account_settlement(run_case,monkeypatch):
    _,attempt=run_case
    before=meter.Reading(9.50,"cny","balance")
    waits=[]
    def account(*a,**kw):
        waits.append(kw.get("settle",4.0))
        return before
    monkeypatch.setattr(meter,"read",account)
    runner.RUNNER._price(attempt,agents.get("dsh"),providers.load()["deepseek"],{},before)
    assert waits == [0]
    assert attempt["usage"]["cost"] == pytest.approx(.08095024)
    assert attempt["usage"]["settlement"] == "unconfirmed"

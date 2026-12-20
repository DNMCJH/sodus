"""Keep the full local stream without committing every progress tick to SQLite."""
import io
import json
from types import SimpleNamespace

from sodus import agents, config, providers, runner


def test_large_progress_stream_keeps_receipts_and_real_output(tmp_path,monkeypatch):
    values=[dict(type="system",subtype="thinking_tokens",estimated_tokens=k,
                 estimated_tokens_delta=1) for k in range(6000)]
    values.extend([dict(type="system",subtype="future_format"),
                   dict(type="assistant",message={"content":[dict(type="text",text="answer")]}),
                   dict(type="result",result="answer",usage=dict(input_tokens=210,output_tokens=11))])
    text="".join(json.dumps(v)+"\n" for v in values)
    proc=SimpleNamespace(stdout=io.StringIO(text))
    worker=runner.Runner()
    sent=[]
    monkeypatch.setattr(worker,"_emit",lambda rid,kind,data:sent.append((kind,data)))
    raw=tmp_path/"run.jsonl"
    attempt=dict(usage={},output_lines=0,noise=[],texts=[])
    worker._pump("probe",proc,raw,agents.get("claude"),attempt)
    assert raw.read_text()==text
    assert attempt["output_lines"]==6003 and not attempt["noise"]
    assert attempt["usage"]["output_tokens"]==11 and attempt["usage"]["input_tokens"]==210
    assert "answer" in attempt["texts"]
    assert sum(k=="raw" for k,v in sent)==1
    assert 1<=sum(k=="status" and v["phase"]=="thinking_progress" for k,v in sent)<10


def test_meter_respects_only_explicit_https_proxy_destinations(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setenv("HTTPS_PROXY","http://127.0.0.1:13001")
    assert providers.proxy_for("https://relay.test/v1") == {}
    config.config_path().write_text(json.dumps({"routing":{"system_proxy_hosts":["relay.test"]}}))
    assert providers.proxy_for("https://relay.test/v1")=={"https":"http://127.0.0.1:13001"}
    for url in ("http://relay.test","http://127.0.0.1","https://relay.test.attack.invalid","https://other.invalid/"):
        assert not providers.proxy_for(url)


def test_repeated_reads_emit_one_actionable_signal_but_do_not_cancel(tmp_path,monkeypatch):
    worker=runner.Runner()
    sent=[]
    monkeypatch.setattr(worker,"_emit",lambda rid,kind,data:sent.append((kind,data)))
    def playback(files):
        logs=[dict(type="tool_use",part=dict(tool=tool,callID=str(n),
              state=dict(input={"path":f"private-{item}"},status="completed",output="sample")))
              for n,(tool,item) in enumerate(files)]
        proc=SimpleNamespace(stdout=io.StringIO("".join(json.dumps(v)+"\n" for v in logs)))
        attempt=dict(usage={},output_lines=0,noise=[],texts=[],tool_calls=0)
        worker._pump("probe",proc,tmp_path/"raw",agents.get("opencode-gemini"),attempt)
        return [data for kind,data in sent if kind=="run.warning"]
    first=[("read",i) for i in range(16)]
    assert not playback(first)
    assert not playback(first+first[:6]+[("edit",4)]+first[:6])
    [warning]=playback(first*4)
    assert warning["reason"]=="repeated_reads" and "private-" not in str(warning)
    assert sent[-1][0]=="tool_result"

"""Independent OpenCode counters must match the session, directory and turn."""
import json
import sqlite3
from pathlib import Path

import pytest


@pytest.fixture
def evidence(tmp_path):
    root=tmp_path/"data"
    root.mkdir()
    db=root/"opencode.db"
    with sqlite3.connect(db) as c:
        c.executescript("""
        CREATE TABLE session_v2(id TEXT, directory TEXT);
        CREATE TABLE session_message(session_id TEXT,type TEXT,seq INT,time_created INT,data TEXT);
        """)
        c.execute("INSERT INTO session_v2 VALUES (?,?)",("ses_demo",str(tmp_path)))
        def row(seq,kind,millis,inp,out,thinking,read):
            data=dict(content="do-not-expose",model=dict(providerID="lab",id="model-1"),
                      tokens=dict(input=inp,output=out,reasoning=thinking,cache=dict(read=read,write=0)))
            c.execute("INSERT INTO session_message VALUES (?,?,?,?,?)",
                      ("ses_demo",kind,seq,millis,json.dumps(data)))
        row(1,"assistant",500,99,90,1,600)
        row(2,"user",1010,0,0,0,0)
        row(3,"assistant",1200,100,3,2,25)
        row(4,"compaction",1320,15,10,1,5)
        row(5,"assistant",1710,30,8,1,10)
    c.close()
    return root,dict(started_at=1.,ended_at=2.,usage=dict(input_tokens=130,output_tokens=14,cache_read=35,cache_write=0),
                     session_ref=dict(session_id="ses_demo",cwd=str(tmp_path)))


def test_counts_only_verified_turn_and_separate_compaction(evidence):
    from sodus import opencode_receipt
    root,attempt=evidence
    r=opencode_receipt.for_attempt(attempt,root=root)
    assert r["reported_model"]=="lab/model-1"
    assert r["turn_tokens"]==dict(input_tokens=145,output_tokens=25,cache_read=40,cache_write=0)
    assert r["compaction_tokens"]["input_tokens"]==15
    assert "do-not-expose" not in json.dumps(r)


@pytest.mark.parametrize("change",["different session","foreign folder","missing counts","earlier turn","ambiguous","model switched"])
def test_no_attribution_on_conflict(evidence,change):
    from sodus import opencode_receipt
    root,a=evidence
    if change=="different session": a["session_ref"]["session_id"]="ses_other"
    if change=="foreign folder": a["session_ref"]["cwd"]=str(root)
    if change=="missing counts": a["usage"]["input_tokens"]=129
    if change=="earlier turn": a["started_at"]=0.1
    if change in ("ambiguous","model switched"):
        with sqlite3.connect(root/"opencode.db") as c:
            if change=="ambiguous": c.execute("INSERT INTO session_message VALUES ('ses_demo','user',6,1810,'{}')")
            else:c.execute("UPDATE session_message SET data=json_set(data,'$.model.id','other') WHERE seq=5")
        c.close()
    assert opencode_receipt.for_attempt(a,root=root) is None

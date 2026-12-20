"""Account changes must invalidate old dispatch approvals without exposing credentials."""
import json
from pathlib import Path

import pytest

from sodus import agents, config, db, dispatch, providers, recover, routes, runner


@pytest.fixture
def account(tmp_path,monkeypatch):
    monkeypatch.setattr(config,"HOME",tmp_path/"state")
    monkeypatch.setenv("SODUS_WORKSPACE","continuity")
    monkeypatch.setenv("CODEX_HOME",str(tmp_path/"host"))
    monkeypatch.setattr(agents,"unavailable",lambda spec:[])
    config.token()
    config.harness_home("codex").mkdir()
    config.config_path().write_text(json.dumps({"harnesses":{"codex":{"native":True}}}))
    return tmp_path


def test_changed_codex_login_blocks_resume_without_reading_auth(account,monkeypatch):
    n="native-codex"
    auth=config.harness_home("codex")/"auth.json"
    auth.write_text('{"placeholder":1}')
    read=Path.read_text
    def checked(path,*a,**kw):
        assert path!=auth
        return read(path,*a,**kw)
    monkeypatch.setattr(Path,"read_text",checked)
    tid=db.create_task("Keep project context")["id"]
    rid=db.create_run(tid,n,str(account),route=n,provider=n,profile="default")["id"]
    before=dispatch.route_id(n)
    tag=dispatch.session_identity(agents.get(n),providers.get(n),"default",account)
    ref={"session_id":"local-session","identity":tag,"provider":"codex"}
    db.update_run(rid,status="completed",session_ref_json=json.dumps(ref))
    body=dict(task_id=tid,continue_run=rid)
    assert runner.continuation(body)["session_id"]=="local-session"
    auth.write_text('{"placeholder":22}')
    with pytest.raises(ValueError,match="identity changed"):
        runner.continuation(body)
    assert dispatch.route_id(n)!=before


def test_same_secret_name_rotated_and_unrelated_change(account):
    p=providers.Provider("lab","openai","https://api.invalid/v1","LAB_KEY")
    providers.upsert(p)
    routes.upsert(routes.Route("test-worker","codex",("lab",)))
    creds=config.HOME/"secrets.json"
    creds.write_text(json.dumps({"LAB_KEY":"fixture-A"}))
    def choice():
        row=dispatch.preview({"candidates":["test-worker"]})["selected"]
        assert row and "fixture-" not in json.dumps(row)
        return row["fingerprint"],dispatch.session_identity(agents.get("codex"),p,"default",account)
    original=choice()
    creds.write_text(json.dumps({"LAB_KEY":"fixture-A","unrelated":"another"}))
    assert choice()==original
    creds.write_text(json.dumps({"LAB_KEY":"fixture-B"}))
    current=choice()
    assert current[0]!=original[0] and current[1]!=original[1]
    unbound=dict(agent="codex",route="test-worker",provider="lab",cwd=str(account),profile="default")
    assert not recover._same_target(unbound)

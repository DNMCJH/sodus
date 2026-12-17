"""Independent changeset evidence. A paid retry or failed goal must not disappear."""
import hashlib
import json
import pytest

from sodus import config, db, verify
from sodus.cli import main


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path/"state")
    monkeypatch.setenv("SODUS_WORKSPACE","budget-sample")
    root=tmp_path/"project"
    root.mkdir()
    return root


def write_run(root, tid, name, contents, status="completed", **usage):
    row=db.create_run(tid,"codex",str(root),route="test",provider="fixture")
    db.update_run(row["id"],status=status,ended_at=db.now(),usage_json=json.dumps(usage))
    if name:
        target=root/name
        target.write_bytes(contents)
        db.add_artifact(row["id"],tid,"file",str(target),hashlib.sha256(contents).hexdigest(),name)
    return row["id"]


def report(capsys, *args):
    assert main(["stats","delivery",*args])==0
    return json.loads(capsys.readouterr().out)


def test_count_all_attempts_and_failed_goals_once(workspace,capsys):
    a=db.create_task("update",acceptance="pytest")["id"]
    b=db.create_task("blocked")["id"]
    write_run(workspace,a,"x.py",b"bad",status="failed",cost=.3,currency="CNY",cost_basis="metered")
    rid=write_run(workspace,a,"x.py",b"ok",cost=99,currency="CNY",attempts=[
        dict(status="failed",provider="one",cost=.2,currency="CNY",cost_basis="metered"),
        dict(status="ok",provider="two",cost=.1,currency="CNY",cost_basis="metered")])
    verify.persist(rid,a,"green",dict(ok=True,cmd=["pytest"],exit=0))
    write_run(workspace,b,None,None,status="failed",cost=.4,currency="CNY",cost_basis="metered")
    r=report(capsys,a,b,a,"--scope","x.py")
    assert r["goals"]==2 and r["accepted"]==1 and r["attempts"]==4
    assert r["by_currency"]["CNY"]["metered"]==pytest.approx(1)
    assert r["per_verified"]["CNY"]==pytest.approx(1)
    # First run of A, fallback attempt of A, and the failed goal B.
    assert r["failed_attempts"]==3
    assert sorted(x["amount"] for x in r["receipts"] if x["status"]=="failed")==[.2,.3,.4]
    assert r["tasks"][0]["verdict"]=="verified"
    assert r["tasks"][1]["verdict"]=="failed"
    (workspace/"x.py").write_bytes(b"later")
    assert report(capsys,a)["tasks"][0]["verdict"]=="stale"


def test_scope_unknown_and_changed_inputs_cannot_be_green(workspace,capsys):
    a=db.create_task("update",acceptance="pytest")["id"]
    write_run(workspace,a,"outside.py",b"other",status="failed")
    rid=write_run(workspace,a,"target.py",b"new",attempts=[
        dict(provider="sub",status="ok",billing="subscription",model="requested")])
    verify.persist(rid,a,"green",dict(ok=True,cmd=["pytest"],exit=0))
    r=report(capsys,a,"--scope","target.py")
    task=r["tasks"][0]
    assert task["delivery"]=="verified" and task["verdict"]=="scope_violation"
    assert r["unpriced"]==2 and r["per_verified"] is None
    assert report(capsys,a)["tasks"][0]["verdict"]=="incomplete_coverage"
    old=r["fingerprint"]
    (workspace/"outside.py").write_bytes(b"later")
    assert report(capsys,a,"--scope","target.py")["fingerprint"]!=old
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SODUS_WORKSPACE","other")
        assert main(["stats","delivery",a])==1


def test_prices_are_not_invoices(workspace,capsys):
    a=db.create_task("update",acceptance="pytest")["id"]
    rid=write_run(workspace,a,"x.py",b"ok",attempts=[
        dict(provider="x",status="ok",cost=.09,currency="CNY",cost_basis="list_price",
             meter_observed=0,settlement="unconfirmed",billing="api")])
    verify.persist(rid,a,"green",dict(ok=True,cmd=["pytest"],exit=0))
    r=report(capsys,a)
    assert r["accepted"]==1 and r["by_currency"]=={"CNY":{"list_price":.09}}
    assert r["per_verified"] is None and r["coverage"]["unsettled"]==1

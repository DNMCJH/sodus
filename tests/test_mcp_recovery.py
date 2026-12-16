"""MCP restores a stale daemon once, before forwarding a request."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading

import pytest

from sodus import config,daemon,mcp


@pytest.fixture
def stale(tmp_path,monkeypatch):
    monkeypatch.setattr(config,"HOME",tmp_path)
    monkeypatch.delenv("SODUS_ROLE",raising=False)
    monkeypatch.delenv("SODUS_DEPTH",raising=False)
    monkeypatch.delenv("SODUS_RUN",raising=False)
    daemon.write_state(423,4199)
    config.config_path().write_text(json.dumps({"daemon":{"restart_on_mcp":True}}))
    monkeypatch.setattr(daemon,"alive",lambda pid:False)
    monkeypatch.setattr(daemon,"health_info",lambda *a,**kw:{})
    return dict(pid=658,home=config.home_id(),ok=True)


def test_recover_before_post_but_never_resend_on_lost_reply(stale,monkeypatch):
    trace=[]
    def boot(**kw):
        trace.append("start")
        monkeypatch.setattr(daemon,"health_info",lambda *a,**kw:stale)
        return {"ok":True}
    def post(method,*a,**kw):
        trace.append(method)
        raise RuntimeError("daemon unreachable: lost reply")
    monkeypatch.setattr(daemon,"start",boot)
    monkeypatch.setattr(mcp.client,"call",post)
    with pytest.raises(mcp.ToolError):
        mcp._http("POST","/tasks",{"goal":"only once"})
    assert trace==["start","POST"]


@pytest.mark.parametrize("case",["off","stopped","worker","depth","other_port","live","healthy"])
def test_no_implicit_restart(stale,monkeypatch,case):
    if case=="off":
        config.config_path().write_text("{}")
    if case=="stopped":
        daemon.clear_state()
    if case=="worker":
        monkeypatch.setenv("SODUS_ROLE","worker")
    if case=="depth":
        monkeypatch.setenv("SODUS_DEPTH","1")
    if case=="other_port":
        daemon.write_state(423,5183)
    if case=="live":
        monkeypatch.setattr(daemon,"alive",lambda pid:True)
    if case=="healthy":
        monkeypatch.setattr(daemon,"health_info",lambda *a,**kw:stale)
    monkeypatch.setattr(daemon,"start",lambda **kw:pytest.fail("unwanted boot"))
    daemon.recover_for_mcp()


def test_no_request_or_recovery_on_wrong_home(stale,monkeypatch):
    monkeypatch.setattr(daemon,"health_info",lambda *a,**kw:dict(stale,home="other"))
    monkeypatch.setattr(daemon,"start",lambda **kw:pytest.fail("started over a foreign daemon"))
    monkeypatch.setattr(mcp.client,"call",lambda *a,**kw:pytest.fail("forwarded to foreign daemon"))
    with pytest.raises(RuntimeError,match="different state"):
        mcp._http("GET","/tasks")


def test_competing_mcp_clients_start_only_once(stale,monkeypatch):
    booted=threading.Event()
    barrier=threading.Barrier(4)
    calls=[]
    def boot(**kw):
        calls.append(1)
        booted.set()
        return {"ok":True}
    monkeypatch.setattr(daemon,"start",boot)
    monkeypatch.setattr(daemon,"health_info",lambda *a,**kw:stale if booted.is_set() else {})
    def recover(_):
        barrier.wait(5)
        daemon.recover_for_mcp()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(recover,range(4)))
    assert calls==[1]

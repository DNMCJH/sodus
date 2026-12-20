"""The operator window has its own temporary capability, not the daemon credential."""
import http.client
from contextlib import closing
import threading

import pytest

from sodus import config, workbench as desk


def test_window_keeps_assets_local_and_rejects_untrusted_actions(tmp_path,monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "empty")
    monkeypatch.delenv("SODUS_ROLE",raising=False)
    monkeypatch.delenv("SODUS_RUN",raising=False)
    monkeypatch.delenv("SODUS_DEPTH",raising=False)
    called=[]
    monkeypatch.setattr(desk,"action",lambda data:called.append(data) or {"ok":True})
    with desk.create() as web:
        thread=threading.Thread(target=web.serve_forever,kwargs={"poll_interval":.02},daemon=True)
        thread.start()
        def send(method, path, **headers):
            with closing(http.client.HTTPConnection(web.address, timeout=4)) as conn:
                conn.request(method,path,body='{"action":"ping"}' if method=="POST" else None,
                             headers={"Content-Type":"application/json", **headers})
                result=conn.getresponse()
                assert "no-store" in result.getheader("Cache-Control")
                assert "frame-ancestors 'none'" in result.getheader("Content-Security-Policy")
                return result.status,result.read()
        try:
            for resource in desk._STATIC:
                status,data=send("GET",resource)
                assert status==200 and data and web.window_key.encode() not in data
            assert send("GET","/../token")[0]==404
            valid={"Origin":"http://"+web.address,"X-Sodus-Window":web.window_key}
            for overrides in ({"Origin":"https://example.org"},{"Host":"other.invalid"},
                              {"X-Sodus-Window":"invalid"},{"Sec-Fetch-Site":"cross-site"}):
                assert send("POST","/action",**{**valid,**overrides})[0]==403
            assert not called
            assert send("POST","/action",**valid)[0]==200 and called==[{"action":"ping"}]
            assert not config.HOME.exists()
        finally:
            web.shutdown()
            thread.join(2)


def test_worker_cannot_open_or_control_desk(monkeypatch):
    monkeypatch.setenv("SODUS_ROLE","worker")
    with pytest.raises(ValueError):
        desk.create()
    with pytest.raises(ValueError):
        desk.action({"action":"start"})

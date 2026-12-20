"""Check the installed window entry, replacing only the browser launch."""
from __future__ import annotations

from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
from queue import Queue
import sys
from threading import Thread
from urllib.parse import urlsplit


def check(runtime: Path) -> None:
    from sodus import config, workbench
    from sodus.cli import main

    if Path(sys.executable).resolve().parent != runtime or not Path(workbench.__file__).resolve().is_relative_to(runtime):
        raise RuntimeError("window did not use the installed application")
    assert all(path.resolve().is_relative_to(runtime) for path, _ in workbench._STATIC.values())
    urls = Queue()
    workbench._open = urls.put
    Thread(target=main, args=(["setup", "--open"],), daemon=True).start()
    address = urlsplit(urls.get(timeout=15))
    assert address.hostname == "127.0.0.1" and address.fragment
    for route in ("/", "/app.js", "/app.css", "/logo.svg", "/dark.svg", "/favicon.ico",
                  *(f"/icons/{name}.svg" for name in config.HARNESS_VENDORS)):
        with closing(HTTPConnection(address.netloc, timeout=5)) as connection:
            connection.request("GET", route)
            reply = connection.getresponse()
            assert reply.status == 200 and reply.read(), route
    with closing(HTTPConnection(address.netloc, timeout=5)) as connection:
        connection.request("POST", "/action", '{"action":"summary"}', {
            "Origin": "http://" + address.netloc, "X-Sodus-Window": address.fragment,
            "Content-Type": "application/json",
        })
        reply = connection.getresponse()
        assert reply.status == 200
        view = json.loads(reply.read())
        assert view["version"] == config.VERSION
        assert not view["projects"] and not any(role["route"] for role in view["roles"].values())


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())

"""Exercise a persistent local service across refreshes, revisions and restarts.

Use a new results directory. Only synthetic projects and local HTTP are used.
The caller can create STOP there to halt the test without losing the journal.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import time


def run(root: Path, seconds: float, interval: float, restart: float):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    user = root / "person"
    work = [root / part / "同名项目" for part in ("east", "west")]
    home = root / "state"
    host = user / ".codex"
    for part in [host, home, *work]:
        part.mkdir(parents=True)
    os.chdir(root)
    base = Path(__file__).resolve().parents[1]
    assert (base / "sodus" / "server.py").is_file()
    preserve = {"SYSTEMROOT","WINDIR","COMSPEC","SYSTEMDRIVE","TEMP","TMP","PATHEXT","LANG","OS"}
    for key in list(os.environ):
        if key.upper() not in preserve:
            os.environ.pop(key)
    path = os.defpath
    if os.name == "nt":
        path = os.path.join(os.environ["SYSTEMROOT"],"System32") + os.pathsep + os.environ["SYSTEMROOT"]
    os.environ.update(PATH=path, SODUS_HOME=str(home), SODUS_WORKSPACE="qualification",
        PYTHONPATH=str(base), USERPROFILE=str(user), HOME=str(user), CODEX_HOME=str(host),
        APPDATA=str(user/"Roaming"), LOCALAPPDATA=str(user/"Local"), PYTHONUTF8="1",
        SODUS_OBSERVE_SYNC="0", SODUS_AUTO_RECOVER="0", PYTHONDONTWRITEBYTECODE="1")
    sys.path.insert(0,str(base))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    assert port != 4199
    (home/"daemon.json").write_text(json.dumps(dict(port=port,pid=0)))
    (home/"config.json").write_text(json.dumps(dict(automation=dict(level=1),
        model_discovery=dict(harnesses=["codex"]))))
    from sodus import config, daemon, db, mcp
    from sodus.cli import client
    assert config.HOME == home and client.PORT == port and Path(db.__file__).is_relative_to(base)
    digest = hashlib.sha256()
    for src in sorted((base/"sodus").rglob("*.py")):
        digest.update(src.relative_to(base).as_posix().encode())
        digest.update(src.read_bytes())
    def event(kind, **extra):
        with (root/"events.jsonl").open("a",encoding="utf8") as output:
            output.write(json.dumps(dict(at=time.time(), kind=kind, **extra))+"\n")
    def model(index):
        tmp = host / "change.tmp"
        tmp.write_text(json.dumps(dict(models=[dict(slug=f"demo-{index}",visibility="list")])))
        os.replace(tmp,host/"models_cache.json")
    def start():
        assert not daemon.health(port)
        info = daemon.start(port=port)
        assert info["ok"] and not info.get("already") and not info["home_mismatch"]
        assert daemon.health_info(port)["home"] == config.home_id()
        event("service",worker=info["pid"],port=port)
        return info["pid"]
    def stop(pid):
        state = daemon.health_info(port)
        assert state.get("home")==config.home_id() and state.get("pid")==pid
        assert daemon.stop(port)["ok"]
    def tool(name, **args):
        reply = mcp.call_tool("sodus_"+name,dict(args))
        assert not reply["isError"],reply
        return json.loads(reply["content"][0]["text"])
    def project(folder, name, revision):
        t = time.perf_counter()
        # Only a bridge running inside an unregistered project may assert
        # its local directory scope. Exercise a fresh one on each lookup.
        queries = [("initialize", {}),("tools/call",dict(name="sodus_work",
                   arguments=dict(query="export",brief=True)))]
        raw = "".join(json.dumps(dict(jsonrpc="2.0",id=i,method=m,params=p))+"\n"
                      for i,(m,p) in enumerate(queries))
        child = subprocess.run([sys.executable,"-B","-m","sodus","mcp"],cwd=folder,
                               input=raw,capture_output=True,timeout=25,check=True,encoding="utf8",
                               creationflags=config.NO_WINDOW)
        reply = json.loads(child.stdout.splitlines()[-1])["result"]
        assert not reply["isError"], reply
        result = json.loads(reply["content"][0]["text"])
        assert [r["task_id"] for r in result["items"]] == [name]
        assert result["brief"]["revision"]==revision
        return (time.perf_counter()-t)*1000
    start_time = time.monotonic()
    event("started",pid=os.getpid(),duration=seconds,interval=interval,source=digest.hexdigest())
    model(0)
    worker = start()
    try:
        ids = []
        for i, folder in enumerate(work):
            body = dict(title="export",goal=f"keep project {i}",cwd=str(folder),request_id=f"seed-{i}")
            row = client.call("POST","/tasks",body)
            assert client.call("POST","/tasks",body)["id"]==row["id"]
            ids.append(row["id"])
        assert len(set(ids))==2
        latest = 0
        batch = 0
        restarts = changes = 0
        last_restart = start_time
        last_change = 0
        expected = 0
        latencies=[]
        while True:
            began = time.monotonic()
            if (root/"STOP").exists():
                event("stopped",batch=batch)
                return
            if began-last_restart >= restart:
                stop(worker)
                worker = start()
                restarts += 1
                last_restart = time.monotonic()
            if batch % 6 == 0:
                correction = dict(task_id=ids[0],expected_revision=latest,
                                  request_id=f"correction-{latest}",correction=f"retain-{latest+1}")
                assert tool("task_revise",**correction)["revision"]==latest+1
                latest+=1
            assert tool("task_revise",**correction)["revision"]==latest
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                times = [pool.submit(project, folder, ids[i], 0 if i else latest)
                         for i, folder in enumerate(work)]
                latencies.extend(job.result() for job in times)
            item=tool("task_context",task_id=ids[0])
            assert item["task"]["revision"]==latest and item["revisions"][-1]["correction"]==f"retain-{latest}"
            assert item["delivery"]=="open" and not item["run"]
            assert daemon.health_info(port)["pid"]==worker
            catalog=client.call("GET","/context?days=0")["runtime"]["model_catalog"]
            inv=catalog.get("codex")
            if inv:
                assert inv["count"]==1 and not inv["error"]
                if expected and f"demo-{expected}" in inv["added"]:
                    assert inv["missing"]==[f"demo-{expected-1}"]
                    changes+=1
                    event("observed",model=expected,delay=began-last_change)
                    expected=0
                if not expected and began-last_change>=360:
                    expected=changes+1
                    model(expected)
                    last_change=began
            if expected:
                assert began-last_change < 360+interval, "catalog refresh overdue"
            if began-start_time > 360+interval:
                assert inv is not None
            batch+=1
            elapsed = time.monotonic()-start_time
            event("checked",batch=batch,revision=latest,restarts=restarts,updates=changes,
                  worker=worker,lookup_ms=latencies[-2:],elapsed=elapsed)
            if elapsed >= seconds:
                break
            time.sleep(min(max(0,interval-(time.monotonic()-began)),seconds-elapsed))
        if seconds>=720: assert changes>0
        if seconds>restart+interval: assert restarts>0
        with db.connection_scope():
            assert db.count_runs()==0 and len(db.list_tasks())==2
    except BaseException as error:
        event("failed",reason=type(error).__name__,detail=str(error)[:240])
        raise
    finally:
        stop(worker)
    event("passed",batches=batch,restarts=restarts,changes=changes,revisions=latest,
          elapsed=time.monotonic()-start_time,lookups=len(latencies),
          median_ms=statistics.median(latencies),p95_ms=sorted(latencies)[int(len(latencies)*.95)])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("directory",type=Path)
    parser.add_argument("--seconds",type=int,default=900)
    parser.add_argument("--interval",type=int,default=45)
    parser.add_argument("--restart",type=int,default=600)
    options=parser.parse_args()
    if min(options.seconds, options.interval, options.restart) < 1 or not __debug__:
        parser.error("positive durations and enabled assertions required")
    run(options.directory,options.seconds,options.interval,options.restart)

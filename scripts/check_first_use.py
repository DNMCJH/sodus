"""Exercise an installed CLI, its registered MCP bridge and daemon in a clean, disposable home."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import tomllib


def trial(directory, executable=None):
    # Do not inherit user login locations, API keys, model endpoints or workspaces.
    root = Path(directory).resolve()
    work = root / "示例 workspace"
    host = root / "codex"
    state = root / "sodus"
    work.mkdir()
    host.mkdir()
    original = b'# existing host setting\r\nmodel = "fixture"\r\n'
    target = host / "config.toml"
    target.write_bytes(original)
    inherit = ("SYSTEMROOT","WINDIR","TEMP","TMP","COMSPEC","PATHEXT","LANG","LC_ALL","OS","SYSTEMDRIVE")
    env = {k:v for k,v in os.environ.items() if k.upper() in inherit}
    env.update(USERPROFILE=str(root), HOME=str(root), SODUS_HOME=str(state),
               CODEX_HOME=str(host), APPDATA=str(root/"Roaming"), LOCALAPPDATA=str(root/"Local"),
               SODUS_OBSERVE_SYNC="0", SODUS_WORKSPACE="first-use", PYTHONUTF8="1",
               SODUS_AUTO_RECOVER="0", PYTHONDONTWRITEBYTECODE="1", PATH=os.defpath)
    if os.name == "nt":
        env["PATH"] = os.pathsep.join([os.path.join(os.environ["SystemRoot"],"System32"),os.environ["SystemRoot"]])
    cli = [str(Path(executable).resolve())] if executable else [sys.executable, "-I", "-B", "-m", "sodus"]

    def invoke(*args, cmd=cli, data=None, here=work):
        p = subprocess.run([*cmd,*args], cwd=here, env=env, input=data, capture_output=True,
                           timeout=45, encoding="utf8", errors="replace")
        if p.returncode:
            raise AssertionError(f"{args[:2]} failed ({p.returncode}): {p.stderr[-250:]} {p.stdout[-160:]}")
        return p.stdout.strip()

    def setup(*args):
        return json.loads(invoke("setup",*args,"--json"))

    view = setup()
    assert not state.exists(), "read-only discovery created state"
    assert all(not i["route"] for i in view["roles"].values())
    preview = setup("--host","codex")
    assert target.read_bytes()==original and not state.exists()
    saved = setup("--host","codex","--apply",preview["token"])
    assert saved["action"]=="connected"
    assert setup("--host","codex","--check")["bridge"]
    entry = tomllib.loads(target.read_text("utf8"))["mcp_servers"]["sodus"]
    command = [entry["command"], *entry["args"]]
    assert entry["args"] == ["-m","sodus","mcp"]
    if executable:
        app = Path(executable).resolve().parent
        assert Path(entry["command"]).resolve() == app / "runtime" / "pythonw.exe", "MCP uses an external runtime"
        assert Path(sys.executable).resolve() == app / "runtime" / "python.exe", "test uses an external runtime"
    assert setup()["automation"]["level"] == 1

    def tool(name, *, here=work, **args):
        messages = [("initialize",{}),("tools/list",{}),
                    ("tools/call",dict(name=name,arguments=args))]
        raw = invoke(cmd=command, here=here, data="".join(json.dumps(dict(jsonrpc="2.0",id=i,method=m,params=p))+"\n"
                                               for i,(m,p) in enumerate(messages,1)))
        hello, listing, response = [json.loads(line)["result"] for line in raw.splitlines()]
        assert hello["serverInfo"]["version"] == view["version"]
        assert "sodus_run" not in [t["name"] for t in listing["tools"]]
        assert not response["isError"],response
        return json.loads(response["content"][0]["text"])

    def start():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = sock.getsockname()[1]
        invoke("up","--port",str(port))
        assert json.loads((state/"daemon.json").read_text("utf8"))["port"]==port

    print("clean home connection verified", view["version"], flush=True)
    start()
    try:
        ctx=tool("sodus_context",days=0)
        assert ctx["runtime"]["version"] == view["version"]
        params=dict(title="Release checklist",description="Confirm the packaging checklist",
                    acceptance="one task recorded",request_id="first-use-1")
        tid=tool("sodus_task_create",**params)["task_id"]
        assert tool("sodus_task_create",**params)["task_id"] == tid
        change = dict(task_id=tid, expected_revision=0, request_id="first-use-change",
                      correction="保留用户原来的连接设置", acceptance="check original settings after undo")
        assert tool("sodus_task_revise", **change)["revision"] == 1
        other = root / "other" / work.name
        other.mkdir(parents=True)
        other_tid = tool("sodus_task_create", here=other, **dict(params, request_id="other-task"))["task_id"]
        assert other_tid != tid
    finally:
        invoke("down")
    start()
    try:
        # A new session knows the folder and title, not the original task ID.
        rows = tool("sodus_work", query=params["title"], brief=True)
        assert rows["brief"]["match"] == "unique" and rows["brief"]["revision"] == 1
        assert [row["task_id"] for row in rows["items"]] == [tid], "matched work in the wrong folder"
        exact=tool("sodus_task_context",task_id=rows["items"][0]["task_id"])
        assert exact["delivery"]=="open" and not exact["run"]
        assert exact["task"]["acceptance"] == change["acceptance"]
        assert [item["correction"] for item in exact["revisions"]] == [change["correction"]]
        assert tool("sodus_task_revise", **change)["revision"] == 1
        other_rows = tool("sodus_work", here=other)
        assert [row["task_id"] for row in other_rows["items"]] == [other_tid]
        rows = tool("sodus_work")
        assert [row["task_id"] for row in rows["items"]]==[tid], "fresh session lost the new task"
        assert [row["task_id"] for row in json.loads(invoke("work","--json"))["items"]]==[tid]
        assert not (state/"projects.json").exists()
    finally:
        invoke("down")
    print("separate sessions, revision replay, restart and same-title directory isolation verified",flush=True)
    back=setup("--undo")
    assert setup("--undo","--apply",back["token"])["action"]=="restored"
    assert target.read_bytes()==original
    assert not (state/"config.json").exists() and (state/"sodus.sqlite3").is_file()
    print("undo restored host bytes and preserved work",flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--cli")
    options=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="sodus-fresh-") as tmp:
        trial(tmp,options.cli)

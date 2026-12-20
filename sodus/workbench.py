"""Operator-only workbench. The browser never receives the daemon credential."""
from __future__ import annotations

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import sysconfig
import time
import webbrowser

from . import automation, config, daemon, db, discovery, handoff, onboarding, project_context, routes, setup_changes, work
from .cli import client
from .server import _QuietServer

_SOURCE = Path(__file__).resolve().parents[1]
_DATA = Path(sysconfig.get_path("data")) / "share" / "sodus"
_WEB = _SOURCE / "web" if (_SOURCE/"web"/"index.html").is_file() else _DATA/"web"
_BRAND = _SOURCE / "docs"/"branding"/"sodus"
if not (_BRAND/"sodus-mark.svg").is_file():
    _BRAND = _DATA/"branding"
_STATIC = {
    "/": (_WEB/"index.html", "text/html; charset=utf-8"),
    "/app.js": (_WEB/"app.js", "text/javascript; charset=utf-8"),
    "/app.css": (_WEB/"app.css", "text/css; charset=utf-8"),
    "/logo.svg": (_BRAND/"sodus-mark.svg", "image/svg+xml"),
    "/dark.svg": (_BRAND/"sodus-mark-reverse.svg", "image/svg+xml"),
    "/favicon.ico": (_BRAND/"sodus-favicon.ico", "image/x-icon"),
    **{f"/icons/{key}.svg": (_WEB/"icons"/f"{key}.svg","image/svg+xml") for key in onboarding.LABELS},
}


def _text(data, key, limit=255, optional=False):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > limit or (not optional and not value.strip()):
        raise ValueError("invalid input")
    return value.strip()


def _service():
    info = daemon.health_info(client.PORT, timeout=.6)
    if not isinstance(info,dict) or not info.get("ok"):
        return "off"
    if info.get("home") != config.home_id():
        return "other"
    return "on" if info.get("version") == config.VERSION else "old"


def summary():
    view = onboarding.inspect()
    catalog = project_context._catalog()
    for host in view["hosts"]:
        host["status"] = onboarding.CONNECTIONS[host["connection"]]
    projects = [project_context._public(p) for p in catalog.values()]
    for p in projects:
        if sum(q["name"] == p["name"] for q in projects) > 1:
            p["label"] = str(catalog[p["id"]]["primary"])
    return dict(version=config.VERSION, service=_service(), hosts=view["hosts"],
                roles={k:dict(**v, label=onboarding.role_label(v)) for k,v in view["roles"].items()},
                projects=projects,
                undo=any((config.HOME/"setup-history").glob("*.json")),
                automation=view["automation"]["level"])


def _register(data):
    raw = _text(data,"folder",2048)
    path = Path(raw).expanduser()
    if not path.is_absolute() or str(path).startswith(("\\\\","//")):
        raise ValueError("select an absolute local project directory")
    folder = handoff.project_root(path)
    if (folder == folder.parent or folder == Path.home().resolve()
            or folder.is_relative_to(config.HOME.resolve()) or config.HOME.resolve().is_relative_to(folder)):
        raise ValueError("select a specific project directory")
    target = handoff.console_path(folder)
    if not target.is_relative_to(folder):
        raise ValueError("handoff outside project")
    st = folder.stat()
    token = hashlib.sha256(json.dumps([str(folder),st.st_dev,st.st_ino,str(target),
                                     handoff._content_hash(handoff.projects_registry_path())]).encode()).hexdigest()
    if "apply" in data:
        if token != _text(data,"apply"):
            raise ValueError("directory changed")
        result = handoff.register_project(folder)
        return dict(folder=str(folder), project=result["registered"]["project_id"], token=token)
    return dict(folder=str(folder), project=handoff.project_id(folder), token=token)


def _project(data):
    item = project_context._catalog().get(_text(data,"project"))
    if not item:
        raise ValueError("project unavailable")
    return item


def _list(data, project):
    page = data.get("offset", 0)
    rows = work.read(project=project["id"], query=_text(data,"query",120,True),
                     view=data.get("view","active"), offset=page,limit=24)
    items = []
    for item in rows["items"]:
        items.append({**work.describe(item), "id":item["task_id"], "run":item["run_id"],
                      "stamp":item["started_at"], "count":item["runs"], "evidence":item["evidence"],
                      "delivery":item["delivery"], "filing":item["state"], "revision":item["revision"],
                      "inspect_only":item["historical"] or item["status"] in ("queued","running","stalled")})
    return dict(items=items, more=rows["next_offset"])


def _decisions(project, status):
    if not handoff.console_path(project["primary"]).is_relative_to(project["primary"]):
        raise ValueError("handoff outside project")
    result = handoff.list_decisions(cwd=project["primary"],status=status,remote=True)
    if result["errors"]:
        raise ValueError("cannot read project decisions")
    fields = {"id","title","status","why","options","recommend","revision","record","created_at","status_raw"}
    return [{k:v for k,v in row.items() if k in fields} for row in result["decisions"]]


def _task(project, data):
    tid = _text(data,"task")
    match = work.read(task_id=tid,view="all")["items"]
    if not match or (match[0]["project"] or {}).get("id") != project["id"]:
        raise ValueError("task changed")
    return tid,match[0]


def _can_launch(project):
    policy = automation.settings() or {}
    name = "native-codex"
    return bool(policy.get("level") == 2 and policy.get("routes") == [name]
                and policy.get("billing") == ["subscription"]
                and policy.get("roots") == [str(project["primary"])]
                and routes.native_auto(name) and routes.background_allowed(name))


def _grant(project, data):
    if (automation.settings() != {"level": 1} or config.role_defaults()["executor"][0]
            or onboarding.host_info("codex")["connection"] != "configured"):
        raise ValueError("existing project policy cannot be replaced")
    apply = _text(data, "apply", 64) if "apply" in data else None
    if apply and data.get("confirmed") is not True:
        raise ValueError("project consent required")
    return onboarding.configure("codex", workspace=project["primary"], billing="subscription",
                                background=True, included=True, apply=apply)


def _launch(project, data):
    if not _can_launch(project) or _service() != "on":
        raise ValueError("work is not enabled for this project")
    tid, item = _task(project, data)
    if (item["runs"] or item["historical"] or item["state"] != "active"
            or item["revision"] != data.get("revision")):
        raise ValueError("task changed")
    folder = project["primary"]
    stat = folder.stat()
    request = dict(candidates=["native-codex"], billing=["subscription"])
    selected = client.call("POST", "/dispatch/preview", request)["selected"]
    if not selected:
        raise ValueError("Codex unavailable")
    grant = automation.authorize(folder, selected)
    token = hashlib.sha256(json.dumps([tid, item["revision"], project["id"], str(folder),
                                      stat.st_dev, stat.st_ino, selected["fingerprint"], grant]).encode()).hexdigest()
    if "apply" not in data:
        current = db.get_task(tid)
        if not current or current["revision"] != item["revision"]:
            raise ValueError("task changed")
        return dict(folder=str(folder), token=token, title=item["title"], goal=current["goal"],
                    acceptance=current.get("acceptance") or "",
                    corrections=[r["correction"] for r in db.task_revisions(current)])
    if _text(data, "apply", 64) != token:
        raise ValueError("task or grant changed")
    request["expected"] = selected["fingerprint"]
    run = client.call("POST", "/runs", dict(task_id=tid, cwd=str(folder), dispatch=request,
                      first_revision=item["revision"], request_id=f"window-{tid}-{item['revision']}"))
    return {"id":run["id"]}


def action(data):
    """Allowlisted operations. Bind mutations to the exact local target shown in the preview."""
    setup_changes.guard()
    kind = _text(data, "action")
    if kind == "ping":
        return {}
    if kind == "summary":
        return summary()
    if kind == "models":
        sources = discovery.refresh(force=True) if data.get("refresh") is True else discovery.view()
        executor = config.role_defaults()["executor"][0]
        route = routes.resolve(executor) if executor else None
        return dict(sources=sources, billing=routes.billing_source(route.primary) if route else None,
                    usage=routes.usage_scope(route.primary) if route else None,
                    background=bool(route and routes.background_allowed(route.primary)),
                    automatic=bool(route and routes.native_auto(route.name)))
    if kind == "start":
        if _service() in ("old","other"):
            raise ValueError("different service")
        if not daemon.start(port=client.PORT)["ok"]:
            raise ValueError("cannot start service")
        return {"service":_service()}
    if kind in ("connect","undo"):
        apply = _text(data,"apply",64) if "apply" in data else None
        if kind == "undo":
            return onboarding.undo(apply=apply)
        return onboarding.configure(_text(data,"host"),apply=apply)
    if kind == "check":
        return onboarding.check(_text(data,"host"))
    if kind == "register":
        return _register(data)
    project = _project(data)
    if kind == "grant":
        return _grant(project,data)
    if kind == "launch":
        return _launch(project,data)
    if kind == "work":
        return _list(data,project)
    if kind == "decisions":
        return dict(items=_decisions(project, data.get("status","open")))
    if kind == "record":
        if _service() != "on":
            raise ValueError("service unavailable")
        title = _text(data,"title",120)
        request = _text(data,"request",100)
        task = client.call("POST","/tasks",dict(request_id=request, project=project["id"],
                           title=title, goal=_text(data,"goal",2000),
                           acceptance=_text(data,"acceptance",1000,True)))
        return {"id":task["id"]}
    if kind == "revise":
        if _service() != "on":
            raise ValueError("service unavailable")
        tid, item = _task(project, data)
        if data.get("run") != item["run_id"] or item["historical"]:
            raise ValueError("task changed")
        payload = dict(request_id=_text(data,"request",100), expected_revision=data.get("revision"),
                       correction=_text(data,"correction",2000))
        if acceptance := _text(data,"acceptance",1000,True):
            payload["acceptance"] = acceptance
        row = client.call("POST",f"/tasks/{tid}/revisions",payload)
        return {"revision":row["revision"]}
    if kind == "answer":
        did = _text(data,"decision")
        revision = _text(data,"revision")
        if not any(r["id"]==did and r["revision"]==revision for r in _decisions(project,"all")):
            raise ValueError("decision changed")
        result = handoff.decide_close(did, cwd=project["primary"], expected=revision,
                decision=_text(data,"answer",800), reason=_text(data,"reason",800,True),
                status=_text(data,"status"))
        return {"status":result["status"]}
    if kind == "detail":
        tid,item = _task(project,data)
        task = db.get_task(tid)
        if (data.get("run") != item["run_id"] or data.get("revision") != item["revision"]
                or task["revision"] != item["revision"]):
            raise ValueError("task changed")
        changes = db.task_revisions(task)
        return dict(goal=task["goal"][:4000], acceptance=(task["acceptance"] or "")[:2000],
                    can_launch=not item["runs"] and item["state"] == "active" and _can_launch(project),
                    latest=changes[-1]["correction"][:2000] if changes else None,
                    abbreviated=len(task["goal"])>4000 or len(task["acceptance"] or "")>2000
                    or bool(changes and len(changes[-1]["correction"])>2000))
    if kind == "file":
        tid,_ = _task(project,data)
        choice = _text(data, "choice")
        due = data.get("due")
        if due is not None and type(due) not in (int,float):
            raise ValueError("invalid date")
        res = work.change(tid, choice, reason=_text(data,"reason",600),
                          due_at=due, next_step=_text(data,"next",600,True),
                          apply=_text(data,"apply",80,True))
        return dict(token=res["preview"], done=res["applied"], projects=len(res["runs_by_project"]))
    raise ValueError("unknown operation")


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def _send(self, status, body, mime="application/json; charset=utf-8"):
        if not isinstance(body,bytes):
            body=json.dumps(body,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy","default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.end_headers()
        self.wfile.write(body)

    def _local(self):
        return self.headers.get_all("Host",[]) == [self.server.address]

    def do_GET(self):
        if not self._local() or self.path not in _STATIC:
            return self._send(404,{})
        path,mime=_STATIC[self.path]
        self._send(200,path.read_bytes(),mime)

    def do_POST(self):
        key = self.headers.get("X-Sodus-Window","")
        if (self.path != "/action" or not self._local()
                or self.headers.get_all("Origin",[]) != ["http://"+self.server.address]
                or self.headers.get("Sec-Fetch-Site","same-origin") != "same-origin"
                or not hmac.compare_digest(key.encode(), self.server.window_key.encode())):
            return self._send(403,{})
        data = {}
        try:
            length = int(self.headers.get("Content-Length","0"))
            if (not 0 < length <= 16384 or self.headers.get("Transfer-Encoding")
                    or self.headers.get_content_type()!="application/json"):
                return self._send(400,{})
            data = json.loads(self.rfile.read(length))
            if not isinstance(data,dict):
                return self._send(400,{})
            self.server.last_seen = time.monotonic()
            with db.connection_scope():
                result=action(data)
            return self._send(200,result)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error) as exc:
            # Never echo file contents, paths in exception messages, or the daemon response.
            message = "操作未完成。请检查本机设置后重试。"
            if isinstance(exc,ValueError) and "changed" in str(exc):
                message = "内容已变化，请刷新并重新确认。"
            elif isinstance(data,dict) and data.get("action")=="grant":
                message = "无法安全地更新权限。请检查 Codex 连接和已有项目设置。"
            elif isinstance(data,dict) and data.get("action")=="launch":
                message = "未确认启动结果。请刷新任务列表核对状态，再检查项目权限和本机服务。"
            elif isinstance(data,dict) and data.get("action")=="revise":
                message = "无法保存更正。任务可能正在运行或已被更新，请刷新查看。"
            elif isinstance(data,dict) and data.get("action")=="register":
                message = "请填写本机已有的项目文件夹完整路径。"
            elif isinstance(data,dict) and data.get("action") in ("connect","undo"):
                message = "现有设置需要保留。请核对工具的连接设置后再试。"
            return self._send(409, {"error":message})


def create():
    setup_changes.guard()
    server = _QuietServer(("127.0.0.1",0), Handler)
    server.address = f"127.0.0.1:{server.server_port}"
    server.window_key = secrets.token_urlsafe(32)
    server.last_seen = time.monotonic()
    return server


def _open(url):
    if os.name == "nt":
        for folder, rel in (("ProgramFiles(x86)","Microsoft/Edge/Application/msedge.exe"),
                            ("ProgramFiles","Microsoft/Edge/Application/msedge.exe"),
                            ("ProgramFiles","Google/Chrome/Application/chrome.exe")):
            if base := os.environ.get(folder):
                exe = Path(base)/rel
                if exe.is_file():
                    subprocess.Popen([str(exe), "--app="+url, "--window-size=1090,768"],
                                     cwd=str(exe.parent),close_fds=True)
                    return
    if not webbrowser.open_new_tab(url):
        raise ValueError("cannot open the local window; use sodus setup")


def launch():
    with create() as server:
        server.timeout = 1
        _open(f"http://{server.address}/#{server.window_key}")
        while time.monotonic() - server.last_seen < 150:
            server.handle_request()
    return 0

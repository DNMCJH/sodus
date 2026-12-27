"""MCP over stdio: the third interface next to HTTP/OpenAPI and the CLI.

Transport is the 2024-11-05 stdio one: **one JSON-RPC message per line**, no
`Content-Length` headers. MCP borrowed JSON-RPC from LSP but not its framing;
the spec says messages "are delimited by newlines, and MUST NOT contain
embedded newlines". Anything written to stdout that is not a protocol message
breaks the client, so stray prints are redirected to stderr while serving.

The daemon owns runs and storage. Native session lookup runs in the local bridge.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
import time
from urllib.parse import quote, urlencode
from pathlib import Path, PureWindowsPath
from typing import Any, Callable

from . import automation, config
from .cli import client
from .mcp_catalog import GUIDANCE, TOOLS, catalog_digest, changed_inputs

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_VERSIONS = (PROTOCOL_VERSION,)
#: What clients see as serverInfo.name. Every tool name shares this prefix.
SERVER_NAME = "sodus"

#: `wait=true` blocks until the run leaves queued/running. A client-side tool
#: timeout is usually shorter, so this is configurable and bounded.
WAIT_TIMEOUT = float(os.environ.get("SODUS_MCP_WAIT", "600"))


class ToolError(ValueError):
    """A caller mistake or a tool failure: reported as `isError`, never raised
    out of the server loop."""


def _arguments(value: Any) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ToolError("arguments 必须是一个对象")
    return dict(value)


def _string(args: dict, name: str, *, required: bool = True, default: str = "") -> str:
    value = args.pop(name, default)
    if value is None:
        value = default
    if not isinstance(value, str):
        raise ToolError(f"参数 `{name}` 必须是字符串")
    value = value.strip()
    if required and not value:
        raise ToolError(f"缺少必填参数 `{name}`")
    return value


def _boolean(args: dict, name: str, default: bool = False) -> bool:
    value = args.pop(name, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    if value in (0, 1):
        return bool(value)
    raise ToolError(f"参数 `{name}` 必须是布尔值")


def _integer(args: dict, name: str, default: int = 0) -> int:
    value = args.pop(name, default)
    if value is None:
        return default
    if isinstance(value, bool):
        raise ToolError(f"参数 `{name}` 必须是整数")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ToolError(f"参数 `{name}` 必须是整数") from None


def _no_extra(args: dict) -> None:
    if args:
        raise ToolError("未知参数：" + ", ".join(sorted(args)))


# ---- tools -------------------------------------------------------------


def _request_fields(args: dict) -> dict:
    return {"request_id": _string(args, "request_id")} if "request_id" in args else {}


def _capabilities(args: dict) -> dict:
    route = _string(args, "route", required=False)
    run_id = _string(args, "run_id", required=False)
    _no_extra(args)
    query = {k: v for k, v in (("route", route), ("run_id", run_id)) if v}
    result = _http("GET", "/capabilities" + ("?" + urlencode(query) if query else ""))
    if result.get("capability_version") != 1:
        raise ToolError("daemon lacks capability_version=1")
    return result


def _plan(args: dict) -> dict:
    action = _string(args, "action", required=False, default="status")
    if action == "inbox":
        _no_extra(args)
        return _http("GET", "/plan-inbox")
    pid = _string(args, "plan_id")
    path = "/plans/" + quote(pid, safe="")
    if action == "status":
        _no_extra(args)
        return _http("GET", path)
    if action not in ("schedule", "execute", "resume", "cancel", "pause"):
        raise ToolError("invalid plan action")
    _deny_worker()
    options = {}
    if action not in ("resume","cancel","pause"):
        if "route" in args:
            options["route"] = _string(args, "route")
        if "node_routes" in args:
            options["node_routes"] = args.pop("node_routes")
    _no_extra(args)
    return _http("POST", path + "/" + action, options)


def _task_revise(args: dict) -> dict:
    tid = _string(args, "task_id")
    expected = args.pop("expected_revision", None)
    if type(expected) is not int or expected < 0:
        raise ToolError("expected_revision 必须为非负整数")
    data = dict(expected_revision=expected, request_id=_string(args, "request_id"),
                correction=_string(args, "correction"))
    if "acceptance" in args:
        data["acceptance"] = _string(args, "acceptance")
    _no_extra(args)
    return _http("POST", "/tasks/" + quote(tid, safe="") + "/revisions", data)


def _local_directory(value):
    if os.name != "nt" and PureWindowsPath(value).drive:
        raise ToolError("cwd belongs to a different operating system")
    return Path(value).expanduser()


def _context(args: dict) -> dict:
    project=_string(args,"project",required=False)
    cwd=_string(args,"cwd",required=False)
    all_projects=_boolean(args,"all")
    days=args.pop("days",14)
    if type(days) is not int or days<0 or days>36500:
        raise ToolError("invalid context days")
    _no_extra(args)
    if sum(bool(v) for v in (project,cwd,all_projects))>1:
        raise ToolError("choose project, cwd or all")
    query={"days":days}
    if all_projects:
        query["all"]="1"
    elif project:
        query["project"]=project
    else:
        query["cwd"]=str(_local_directory(cwd or Path.cwd()).resolve())
    digest = catalog_digest(TOOLS)
    data = _http("GET", "/context?" + urlencode(query), headers={"X-Sodus-Tool-Catalog": digest})
    if data.get("context_version")!=1 or not data.get("runtime"):
        raise ToolError("daemon lacks project context")
    if (data.get("match") == "unassigned" and query.get("cwd") == str(Path.cwd().resolve())
            and client.local_scope()):
        data["directory_hint"] = (
            "当前目录未登记项目，无需重查或列出其他项目。找回本目录记录用 sodus_work，"
            "有标题时可带 query 和 brief=true。保存新待办用 sodus_task_create，"
            "省略 project 即按当前目录记录，正文不必写绝对路径。"
        )
    remote = data["runtime"]
    local_names = {tool["name"] for tool in TOOLS}
    # The bridge can see the daemon, but not the outer host's tool cache.
    client_view = dict(version=config.VERSION, tool_catalog=digest, host_tools_observed=False,
                       refresh_recommended=(digest != remote.get("tool_catalog")
                                            or config.VERSION != remote.get("version")))
    if isinstance(remote.get("tools"), list) and all(isinstance(t, str) for t in remote["tools"]):
        daemon_names = set(remote["tools"])
        client_view["missing_on_bridge"] = sorted(daemon_names - local_names)
        client_view["missing_on_daemon"] = sorted(local_names - daemon_names)
        client_view["refresh_recommended"] |= local_names != daemon_names
    client_view["changed_inputs"] = changed_inputs(TOOLS, remote, digest)
    data["client"] = client_view
    return data


def _work(args: dict) -> dict:
    if _boolean(args, "native_history"):
        from . import sessions
        if os.environ.get("SODUS_ROLE") == "worker" or os.environ.get("SODUS_DEPTH", "0") != "0":
            raise ToolError("native history is unavailable in workers")
        term = _string(args, "query").strip()
        vendor = _string(args, "vendor", required=False, default="")
        folder = _string(args, "cwd", required=False, default="")
        limit = args.pop("limit", 10)
        _no_extra(args)
        root = _local_directory(folder) if folder else Path.cwd()
        if root.resolve() != Path.cwd().resolve():
            raise ToolError("native history requires the current directory")
        if (not term or len(term) > 200 or (vendor and vendor not in sessions.SOURCES)
                or type(limit) is not int or not 1 <= limit <= 50):
            raise ToolError("expected a search term, optional known vendor and limit 1..50")
        coverage = {}
        rows = sessions.list_all(query=term, vendor=vendor, limit=limit, cwd=root,
                                 include_orphans=False, coverage=coverage, search_body=False)
        return dict(native_history=True, **sessions.summary(rows, coverage))
    query = {}
    for k in ("project", "cwd", "task_id", "session", "query", "view"):
        if k in args:
            query[k] = _string(args, k)
    for k in ("limit", "offset"):
        if k in args:
            if type(args[k]) is not int:
                raise ToolError("invalid work page")
            query[k] = args.pop(k)
    if _boolean(args, "brief"):
        query["brief"] = 1
        query.setdefault("view", "all")
    _no_extra(args)
    if not any(k in query for k in ("project", "task_id", "cwd")):
        query["cwd"] = str(Path.cwd().resolve())
    if "cwd" in query and _local_directory(query["cwd"]).resolve() == Path.cwd().resolve():
        query["cwd"] = str(Path.cwd().resolve())
        query.update(client.local_scope())
    if "task_id" in query:
        query.setdefault("view", "all")
    data = _http("GET", "/work?" + urlencode(query))
    if data.get("work_version") != 1 or ("brief" in query and "brief" not in data):
        raise ToolError("daemon lacks requested work lookup")
    return data


def _task_context(args: dict) -> dict:
    tid = _string(args, "task_id")
    rid = _string(args, "run_id", required=False)
    full = _boolean(args, "full_handoff")
    _no_extra(args)
    query = {"run_id": rid} if rid else {}
    if full:
        query["full_handoff"] = "1"
    path = "/tasks/" + quote(tid, safe="") + "/context"
    data = _http("GET", path + ("?" + urlencode(query) if query else ""))
    if full and (data.get("handoff") or {}).get("truncated"):
        raise ToolError("daemon cannot provide full_handoff")
    if data.get("context_version") != 1 or data.get("task_id") != tid:
        raise ToolError("daemon does not support context_version=1 for this task")
    return data


def _task_create(args: dict) -> dict:
    title = _string(args, "title")
    description = _string(args, "description")
    acceptance = _string(args, "acceptance", required=False, default="")
    fields = _request_fields(args)
    if "project" in args:
        fields["project"] = _string(args,"project")
    else:
        fields.update(cwd=str(Path.cwd().resolve()), **client.local_scope())
    _no_extra(args)
    task = _http("POST", "/tasks", {**fields, "goal": description, "acceptance": acceptance, "title": title})
    return {"task_id": task["id"], "description": task.get("goal", description), **task}


def _run(args: dict) -> dict:
    task_id = _string(args, "task_id")
    route = _string(args, "route", required=False, default="").strip()
    raw_cwd = _string(args, "cwd", required=False, default="")
    fields = _request_fields(args)
    wait = _boolean(args, "wait")
    if "queue" in args:
        fields["queue"] = _boolean(args, "queue")
    if "force_review" in args:
        fields["force_review"] = _boolean(args, "force_review")
    if "dispatch" in args:
        fields["dispatch"] = args.pop("dispatch")
    if "handoff_run" in args:
        fields["handoff_run"] = _string(args, "handoff_run")
    if "continue_run" in args:
        fields["continue_run"] = _string(args, "continue_run")
        fields["session_mode"] = _string(args, "session_mode", required=False, default="resume")
    if "note" in args:
        fields["note"] = _string(args, "note")
    _no_extra(args)

    cwd = _local_directory(raw_cwd) if raw_cwd else Path.cwd()
    if not cwd.is_dir():
        raise ToolError(f"cwd 不是已存在的目录：{cwd}")

    if raw_cwd or "continue_run" not in fields:
        fields["cwd"] = str(cwd.resolve())
    run = _http("POST", "/runs", {**fields, "task_id": task_id, "route": route})
    deadline = time.monotonic() + max(0, WAIT_TIMEOUT)
    while True:
        before = time.monotonic()
        remaining = max(0, deadline - before) if wait else 0
        payload = _status_payload(run["id"], min(10000, int(remaining * 1000)))
        if not wait or payload["status"] not in ("queued", "running") or time.monotonic() >= deadline:
            break
        # Older daemons ignore wait_ms. Avoid a tight polling loop on those.
        pause = min(deadline, before + 0.5) - time.monotonic()
        if pause > 0:
            time.sleep(pause)
    payload["waited"] = wait
    if wait:
        payload["wait_timed_out"] = payload["status"] in ("queued", "running")
    return payload


def _queue(args: dict) -> dict:
    action = _string(args, "action", required=False, default="list")
    if action == "list":
        _no_extra(args)
        return _http("GET", "/queue")
    if action != "cancel":
        raise ToolError("invalid queue action")
    _deny_worker()
    rid = _string(args,"run_id")
    _no_extra(args)
    return _http("POST", "/queue/" + quote(rid,safe="") + "/cancel", {})


def _run_status(args: dict) -> dict:
    run_id = _string(args, "run_id")
    if "after" not in args:
        _no_extra(args)
        return _status_payload(run_id)
    after = args.pop("after")
    wait = args.pop("wait_ms", 0)
    _no_extra(args)
    if (type(after) is not int or not 0 <= after < 2**63
            or type(wait) is not int or not 0 <= wait <= 10000):
        raise ToolError("invalid progress cursor or wait_ms")
    tail = _http("GET", f"/runs/{quote(run_id, safe='')}?after={after}&wait_ms={wait}")
    if "events" not in tail:
        raise ToolError("daemon does not support progress cursors")
    # Only report the type and sequence, never tool arguments or raw output.
    signals = []
    for ev in tail["events"]:
        kind = ev["type"]
        if kind in ("error", "verify.red", "run.warning", "run.failed", "run.fallback") or (
            kind == "tool_result" and ev["payload"].get("ok") is False
        ):
            signals.append({"seq": ev["seq"], "type": kind})
        after = max(after, ev["seq"])
    result = dict(run_id=run_id, status=tail["status"])
    if result["status"] not in ("queued", "running"):
        result = _status_payload(run_id)
    result["progress"] = dict(cursor=after, more=tail["more"], signals=signals)
    return result


def _http(method, path, body=None, **kwargs):
    from . import daemon
    try:
        if client.BASE == f"http://127.0.0.1:{client.PORT}":
            daemon.recover_for_mcp(port=client.PORT)
        if body is None:
            return client.call(method, path, **kwargs)
        return client.call(method, path, body, **kwargs)
    except (RuntimeError, OSError) as exc:
        if "unreachable" in str(exc) or isinstance(exc, OSError):
            raise ToolError(f"daemon 不可用，请先运行 sodus up：{exc}") from None
        raise


def _status_payload(run_id: str, wait_ms: int = 0) -> dict:
    suffix = f"?wait_ms={wait_ms}" if wait_ms else ""
    run = _http("GET", "/runs/" + quote(run_id, safe="") + suffix)
    if not run:
        raise ToolError(f"没有这个 run：{run_id}")
    return run.get("mcp", run)


def _proposals(args: dict) -> dict:
    _no_extra(args)
    rows = _http("GET", "/proposals")
    return {"count": len(rows), "proposals": [dict(row, proposal_id=row["id"], patch=row.get("patch_path", "")) for row in rows]}


def _cost_today(args: dict) -> dict:
    _no_extra(args)
    return _http("GET", "/cost/today")


def _memory_remember(args: dict) -> dict:
    text = _string(args, "text")
    source = _string(args, "source", required=False, default="agent") or "agent"
    _no_extra(args)
    return _http("POST", "/memory/remember", {"text": text, "source": source})


def _memory_candidates(args: dict) -> dict:
    project = _string(args, "project", required=False)
    limit = _integer(args, "limit", default=50)
    conflicts_only = _boolean(args, "conflicts_only")
    _no_extra(args)
    if not 1 <= limit <= 500:
        raise ToolError("limit 必须在 1 到 500 之间")
    return _http("GET", "/memory/harvest?" + urlencode(dict(project=project, limit=limit, conflicts_only=str(conflicts_only).lower())))


def _ask(args: dict) -> dict:
    body = {key: _string(args, key) for key in ("request_id", "text")}
    for key in ("cwd", "route", "follow_up_of"):
        if key in args:
            body[key] = _string(args, key, required=False)
    _no_extra(args)
    if "cwd" in body and body["cwd"]:
        raw = _local_directory(body["cwd"])
        if not raw.is_absolute() or body["cwd"].startswith("~"):
            body["cwd"] = str(raw.resolve())
    elif "cwd" in body:
        body.pop("cwd", None)
    body["origin"] = "mcp"
    return _http("POST", "/ask", body,
                       headers={"X-Sodus-Depth": os.environ.get("SODUS_DEPTH", "0")})


def _ask_status(args: dict) -> dict:
    from urllib.parse import quote
    from .cli import client
    aid = _string(args, "id")
    _no_extra(args)
    return _http("GET", "/ask/" + quote(aid, safe=""))


def _deny_worker() -> None:
    if os.environ.get("SODUS_ROLE") == "worker":
        raise ToolError("recursion_denied")
    try:
        depth = int(os.environ.get("SODUS_DEPTH", "0"))
    except ValueError:
        raise ToolError("invalid_depth") from None
    if depth >= 1:
        raise ToolError("recursion_denied")


_HANDLERS: dict[str, Callable[[dict], dict]] = {
    "sodus_ask": _ask,
    "sodus_ask_status": _ask_status,
    "sodus_task_create": _task_create,
    "sodus_task_context": _task_context,
    "sodus_context": _context,
    "sodus_work": _work,
    "sodus_task_revise": _task_revise,
    "sodus_capabilities": _capabilities,
    "sodus_plan": _plan,
    "sodus_dispatch_preview": lambda args: _http("POST", "/dispatch/preview", args),
    "sodus_run": _run,
    "sodus_run_status": _run_status,
    "sodus_queue": _queue,
    "sodus_proposals": _proposals,
    "sodus_cost_today": _cost_today,
    "sodus_memory_remember": _memory_remember,
    "sodus_memory_candidates": _memory_candidates,
}


def _handoff_read(args, action):
    cwd = _string(args, 'cwd', required=False) if action != 'list' else ''
    _no_extra(args)
    path = '/handoffs' if action == 'list' else '/handoff' + ('/check' if action == 'check' else '')
    return _http('GET', path + ('?' + urlencode({'cwd': cwd}) if cwd else ''))


def _handoff_decisions(args: dict) -> dict:
    all_projects = _boolean(args, 'all', default=False)
    status = _string(args, 'status', required=False, default='open') or 'open'
    cwd = _string(args, 'cwd', required=False)
    _no_extra(args)
    if status not in ('open', 'deferred', 'decided', 'all'):
        raise ToolError('status 必须是 open、deferred、decided 或 all')
    params: dict[str, str] = {'status': status}
    if all_projects:
        params['all'] = '1'
    else:
        resolved = Path(cwd or Path.cwd()).expanduser().resolve()
        if not resolved.is_dir():
            raise ToolError(f'cwd 不是已存在的目录：{cwd}')
        params['cwd'] = str(resolved)
    return _http('GET', '/handoff/decisions?' + urlencode(params))


for _action in ('show', 'list', 'check'):
    _HANDLERS['sodus_handoff_' + _action] = lambda args, action=_action: _handoff_read(args, action)
_HANDLERS['sodus_handoff_decisions'] = _handoff_decisions


# ---- MCP result helpers ------------------------------------------------


def _text_result(payload: Any) -> dict:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _error_result(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def call_tool(name: Any, arguments: Any = None) -> dict:
    """Run one tool and always return a tool result, never raise.

    MCP distinguishes protocol errors from tool failures; per Sodus' contract
    every failure here is a tool result with `isError: true` plus a readable
    message, so a bad argument cannot take the stdio session down.
    """
    if not isinstance(name, str) or not name:
        return _error_result("tools/call 缺少工具名")
    handler = _HANDLERS.get(name)
    if handler is None:
        known = ", ".join(sorted(_HANDLERS))
        return _error_result(f"未知工具：{name}。可用：{known}")
    try:
        if name in {"sodus_ask", "sodus_run", "sodus_task_create", "sodus_task_revise"}:
            _deny_worker()
        args = _arguments(arguments)
        if not automation.allowed(name, args, automation.settings()):
            raise ToolError("automation forbids this action")
        return _text_result(handler(args))
    except (ToolError, RuntimeError) as exc:
        return _error_result(str(exc))
    except Exception as exc:  # noqa: BLE001 - one bad tool must not end the server
        _log(f"{name} 执行异常：{type(exc).__name__}: {exc}")
        traceback.print_exc(file=sys.stderr)
        return _error_result(f"{name} 执行失败：{type(exc).__name__}: {exc}")


# ---- JSON-RPC ----------------------------------------------------------


def _error(request_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _initialize(params: dict) -> dict:
    requested = params.get("protocolVersion")
    # A server answers with a version it supports. Echoing an unknown one would
    # claim a capability we never tested against this implementation.
    version = requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION
    client = params.get("clientInfo")
    if isinstance(client, dict) and client.get("name"):
        _log(f"client {client.get('name')} {client.get('version') or ''}".rstrip())
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": automation.settings() is not None}},
        "serverInfo": {"name": SERVER_NAME, "version": config.VERSION},
        "instructions": (
            GUIDANCE
            + '只知道项目名时，本机可用 sodus handoff take "项目名" --json 定位交接。核对归属，避免遍历原始日志。'
            + "可用 sodus_queue 查等待项，不自动把陌生任务发到其他通道。"
            "用 sodus_ask 异步提问、sodus_ask_status 轮询；"
            "用 sodus_task_create 保存，sodus_task_context 读回，sodus_task_revise 追加更正。"
            "用 sodus_dispatch_preview 预览候选，sodus_run 明确派工，sodus_plan 查询或推进已批准计划。"
            "sodus_proposals 列待人工处理的提案，sodus_cost_today 看今日花费。"
        ),
    }


def _tools_call(params: dict) -> dict:
    name = params.get("name")
    arguments = params.get("arguments")
    return call_tool(name, {} if arguments is None else arguments)


def handle_message(message: Any) -> dict | None:
    """One decoded JSON-RPC message in, one response out (None for notifications)."""
    if not isinstance(message, dict):
        return _error(None, -32600, "invalid request: 必须是 JSON 对象")
    if message.get("jsonrpc") != "2.0":
        return _error(message.get("id"), -32600, "invalid request: 缺少 jsonrpc=2.0")
    method = message.get("method")
    if not isinstance(method, str) or not method:
        # A response from the client is not something this server initiates,
        # so there is nothing to answer. Notifications are the same: no reply.
        return None
    request_id = message.get("id")
    is_notification = "id" not in message
    params = message.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        if is_notification:
            return None
        return _error(request_id, -32602, "invalid params: params 必须是对象")

    if method == "initialize":
        result = _initialize(params)
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        policy = automation.settings()
        result = {"tools": [tool for tool in TOOLS if automation.allowed(tool["name"], {}, policy)]}
    elif method == "tools/call":
        result = _tools_call(params)
    else:
        if is_notification:
            return None
        return _error(request_id, -32601, f"method not found: {method}")

    if is_notification:
        return None
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


# ---- stdio transport ---------------------------------------------------


def _log(message: str) -> None:
    try:
        print(f"sodus mcp: {message}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def _send(writer, message: Any) -> bool:
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        writer.write(data + b"\n")
        writer.flush()
    except (BrokenPipeError, OSError, TypeError, ValueError):
        return False
    return True


def serve(stdin=None, stdout=None) -> int:
    """Read newline-delimited JSON-RPC on stdin, write replies on stdout.

    `stdin` / `stdout` are injectable for tests; production uses the binary
    buffers so the framing is bytes, not the locale's text encoding.
    """
    reader = stdin if stdin is not None else getattr(sys.stdin, "buffer", sys.stdin)
    writer = stdout if stdout is not None else getattr(sys.stdout, "buffer", sys.stdout)
    if stdout is None:
        # Nothing except protocol messages may reach the real stdout. A print
        # from a library would otherwise be parsed as a JSON-RPC message.
        sys.stdout = sys.stderr
    _log(f"ready ({config.VERSION}, protocol {PROTOCOL_VERSION})")

    announced = None
    initialized = False
    listed = False
    used, sent_notices = set(), {}
    for raw in reader:
        line = raw.strip()
        if not line:
            continue
        if isinstance(line, str):
            line = line.encode("utf-8")
        if line.startswith(b"\xef\xbb\xbf"):
            line = line[3:]
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            if not _send(writer, _error(None, -32700, f"parse error: {exc}")):
                break
            continue

        try:
            method = message.get("method") if isinstance(message, dict) else None
            if initialized and announced is not None:
                policy = automation.settings()
                visible = {t["name"] for t in TOOLS if automation.allowed(t["name"], {}, policy)}
                if visible != announced:
                    if not _send(writer, {"jsonrpc":"2.0","method":"notifications/tools/list_changed"}):
                        break
                    announced, listed = visible, False
                    used.clear()
            if isinstance(message, list):
                # JSON-RPC batching is not part of MCP 2024-11-05, but a list
                # is cheap to answer correctly instead of failing outright.
                if not message:
                    reply = _error(None, -32600, "invalid request: 空 batch")
                else:
                    replies = [r for r in (handle_message(m) for m in message) if r is not None]
                    reply = replies or None
            else:
                reply = handle_message(message)
        except Exception as exc:  # noqa: BLE001 - the loop must survive a bug
            _log(f"handler crashed: {type(exc).__name__}: {exc}")
            traceback.print_exc(file=sys.stderr)
            reply = _error(None, -32603, "internal error")

        if (method == "tools/call" and isinstance(reply, dict)
                and isinstance(message.get("params"), dict)
                and message["params"].get("name") == "sodus_context"
                and "result" in reply and not reply["result"].get("isError")):
            block = reply["result"]["content"][0]
            data = json.loads(block["text"])
            data["connection"] = dict(list_sent=listed, used=sorted(used),
                                      notices=automation.notices(sent_notices, time.time()))
            block["text"] = json.dumps(data, ensure_ascii=False)
        if reply is not None and not _send(writer, reply):
            break
        if isinstance(reply, dict) and "result" in reply:
            result = reply["result"]
            if method == "initialize":
                initialized = True
                if result["capabilities"]["tools"]["listChanged"]:
                    policy = automation.settings()
                    announced = {t["name"] for t in TOOLS if automation.allowed(t["name"], {}, policy)}
            elif method == "tools/list":
                listed = True
            elif method == "tools/call" and not result.get("isError"):
                used.add(message["params"]["name"])
    return 0

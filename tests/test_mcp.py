"""MCP over stdio: JSON-RPC framing, the five tools, and fail-soft errors."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import time

import pytest

from sodus import config, db, mcp

EXPECTED_TOOLS = {
    "sodus_handoff_show", "sodus_handoff_list", "sodus_handoff_check", "sodus_handoff_decisions",
    "sodus_ask", "sodus_ask_status",
    "sodus_task_create",
    "sodus_task_context",
    "sodus_context",
    "sodus_work",
    "sodus_task_revise",
    "sodus_capabilities",
    "sodus_dispatch_preview",
    "sodus_plan",
    "sodus_run",
    "sodus_run_status",
    "sodus_queue",
    "sodus_proposals",
    "sodus_cost_today",
    "sodus_memory_remember",
    "sodus_memory_candidates",
}


@pytest.fixture()
def home(tmp_path, monkeypatch, mcp_http):
    """A state directory per test: db.connect() creates it on demand."""
    monkeypatch.delenv("SODUS_ROLE", raising=False)
    monkeypatch.delenv("SODUS_DEPTH", raising=False)
    monkeypatch.setattr(config, "HOME", tmp_path / "home")
    monkeypatch.setenv("SODUS_WORKSPACE", "ws-mcp-test")
    (tmp_path / "home").mkdir()
    return tmp_path


def call(method: str, params: dict | None = None, request_id: int = 1) -> dict:
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    reply = mcp.handle_message(message)
    assert reply is not None, f"{method} produced no response"
    assert reply["jsonrpc"] == "2.0"
    assert reply["id"] == request_id
    return reply


def tool(name: str, arguments: dict | None = None) -> dict:
    reply = call("tools/call", {"name": name, "arguments": arguments or {}})
    result = reply["result"]
    payload = json.loads(result["content"][0]["text"]) if not result["isError"] else None
    return {"result": result, "payload": payload, "text": result["content"][0]["text"]}


# ---- lifecycle ---------------------------------------------------------


def test_initialize_handshake(home):
    reply = call(
        "initialize",
        {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        },
    )
    result = reply["result"]
    assert result["protocolVersion"] == "2024-11-05"
    assert result["capabilities"]["tools"] == {"listChanged": False}
    assert result["serverInfo"]["name"] == "sodus"
    assert result["serverInfo"]["version"] == config.VERSION


def test_initialize_falls_back_to_a_supported_version(home):
    reply = call("initialize", {"protocolVersion": "2099-01-01"})
    assert reply["result"]["protocolVersion"] == mcp.PROTOCOL_VERSION


def test_notifications_get_no_reply(home):
    initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert mcp.handle_message(initialized) is None
    assert mcp.handle_message({"jsonrpc": "2.0", "method": "unknown/notification"}) is None


def test_ping(home):
    assert call("ping")["result"] == {}


def test_unknown_method_is_a_jsonrpc_error(home):
    reply = call("resources/list")
    assert reply["error"]["code"] == -32601
    assert "resources/list" in reply["error"]["message"]


# ---- tools/list --------------------------------------------------------


def test_tools_list_returns_every_tool(home):
    reply = call("tools/list")
    tools = reply["result"]["tools"]
    assert {item["name"] for item in tools} == EXPECTED_TOOLS
    assert len(tools) == 21


def test_every_tool_has_an_object_input_schema(home):
    tools = call("tools/list")["result"]["tools"]
    for item in tools:
        schema = item["inputSchema"]
        assert item["description"]
        assert schema["type"] == "object"
        assert isinstance(schema["properties"], dict)
        assert set(schema["required"]) <= set(schema["properties"])
    required = {item["name"]: set(item["inputSchema"]["required"]) for item in tools}
    assert required["sodus_task_create"] == {"title", "description"}
    assert required["sodus_run"] == {"task_id"}
    assert required["sodus_task_revise"] == {"task_id", "expected_revision", "request_id", "correction"}
    assert required["sodus_task_context"] == {"task_id"}
    assert required["sodus_run_status"] == {"run_id"}


# ---- tools/call --------------------------------------------------------


def test_task_create_writes_a_real_task(home):
    got = tool(
        "sodus_task_create",
        {
            "title": "Add MCP",
            "description": "Expose Sodus over stdio",
            "acceptance": "pytest -q is green",
        },
    )
    assert got["result"]["isError"] is False
    payload = got["payload"]
    task = db.get_task(payload["task_id"])
    assert task["title"] == "Add MCP"
    assert task["goal"] == "Expose Sodus over stdio"
    assert task["acceptance"] == "pytest -q is green"
    assert payload["status"] == "open"


def test_task_create_acceptance_is_optional(home):
    got = tool("sodus_task_create", {"title": "t", "description": "d"})
    assert got["result"]["isError"] is False
    assert db.get_task(got["payload"]["task_id"])["acceptance"] == ""


def test_missing_required_argument_is_a_tool_error(home):
    got = tool("sodus_task_create", {"description": "no title"})
    assert got["result"]["isError"] is True
    assert "title" in got["text"]


def test_wrong_argument_type_is_a_tool_error(home):
    got = tool("sodus_task_create", {"title": 7, "description": "d"})
    assert got["result"]["isError"] is True
    assert "字符串" in got["text"]


def test_unknown_argument_is_rejected(home):
    got = tool("sodus_task_create", {"title": "t", "description": "d", "goal": "typo"})
    assert got["result"]["isError"] is True
    assert "goal" in got["text"]


def test_unknown_tool_is_a_tool_error(home):
    got = tool("sodus_does_not_exist")
    assert got["result"]["isError"] is True
    assert "未知工具" in got["text"]
    assert "sodus_cost_today" in got["text"]


def test_exception_inside_a_tool_becomes_is_error(home, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("database exploded")

    monkeypatch.setattr(mcp.client, "call", boom)
    got = tool("sodus_task_create", {"title": "t", "description": "d"})
    assert got["result"]["isError"] is True
    assert "database exploded" in got["text"]
    # The session survives: the next request is still answered.
    assert call("ping")["result"] == {}


def test_run_refuses_a_missing_cwd(home, tmp_path):
    got = tool("sodus_run", {"task_id": "task-x", "cwd": str(tmp_path / "nope")})
    assert got["result"]["isError"] is True
    assert "cwd" in got["text"]


# ---- read tools --------------------------------------------------------


def _seed_run(agent: str, cost: float, verify: str = "none") -> dict:
    task = db.create_task(goal=f"task for {agent}", title=agent, acceptance="pytest -q")
    run = db.create_run(task["id"], agent, str(config.HOME), route=agent, provider="relay")
    db.update_run(
        run["id"],
        status="completed",
        ended_at=time.time(),
        usage_json=json.dumps(
            {
                "input_tokens": 10,
                "output_tokens": 20,
                "cache_read": 30,
                "cache_write": 40,
                "cost": cost,
                "currency": "CNY",
                "cost_basis": "calibrated",
            }
        ),
    )
    if verify != "none":
        db.append_event(run["id"], 1, f"verify.{verify}", {})
    return run


def test_run_status_reports_cost_and_acceptance(home):
    run = _seed_run("claude", 0.012345, verify="green")
    got = tool("sodus_run_status", {"run_id": run["id"]})
    assert got["result"]["isError"] is False
    payload = got["payload"]
    assert payload["status"] == "completed"
    assert payload["verify"]["state"] == "ok"
    assert "测试通过" in payload["verify"]["meaning"]
    assert payload["usage"]["cost"] == pytest.approx(0.012345)
    assert payload["usage"]["currency"] == "CNY"
    assert payload["usage"]["cost_basis"] == "calibrated"
    assert payload["usage"]["output_tokens"] == 20


def test_run_status_unknown_id_is_a_tool_error(home):
    got = tool("sodus_run_status", {"run_id": "run-nope"})
    assert got["result"]["isError"] is True
    assert "run-nope" in got["text"]


def test_proposals_lists_only_open_ones(home):
    open_one = db.create_proposal(
        run_id="run-a",
        task_id="task-a",
        repo="C:/repo",
        branch="sodus/run-a",
        worktree="C:/repo/.sodus-worktrees/run-a",
        base="abc123",
        patch_path="C:/home/runs/run-a/proposal.patch",
        files=[{"path": "a.py", "added": 2, "removed": 1}],
        stat="1 file changed",
    )
    closed = db.create_proposal(
        run_id="run-b",
        task_id="task-b",
        repo="C:/repo",
        branch="sodus/run-b",
        worktree="C:/repo/.sodus-worktrees/run-b",
        base="abc123",
        patch_path="C:/home/runs/run-b/proposal.patch",
        files=[],
        stat="0 files changed",
    )
    db.close_proposal(closed["id"], "merged")

    got = tool("sodus_proposals")
    assert got["result"]["isError"] is False
    assert got["payload"]["count"] == 1
    item = got["payload"]["proposals"][0]
    assert item["proposal_id"] == open_one["id"]
    assert item["branch"] == "sodus/run-a"
    assert item["files"] == [{"path": "a.py", "added": 2, "removed": 1}]


def test_cost_today_groups_by_agent(home):
    _seed_run("claude", 0.5)
    _seed_run("claude", 0.25)
    _seed_run("codex", 0.1)

    got = tool("sodus_cost_today")
    assert got["result"]["isError"] is False
    payload = got["payload"]
    assert payload["runs"] == 3
    assert payload["priced"] == 3
    assert payload["totals"] == {"CNY": 0.85}
    by_agent = {row["agent"]: row for row in payload["by_agent"]}
    assert by_agent["claude"]["runs"] == 2
    assert by_agent["claude"]["costs"] == {"CNY": 0.75}
    assert by_agent["codex"]["costs"] == {"CNY": 0.1}


# ---- stdio framing -----------------------------------------------------


def test_stdio_session_is_newline_delimited(home):
    # MCP's stdio transport is one JSON object per line; Content-Length framing
    # (LSP) is wrong here. This drives the real loop with a real pipe shape.
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "sodus_cost_today", "arguments": {}}},
    ]
    raw = b"".join(json.dumps(item).encode("utf-8") + b"\n" for item in requests)
    out = io.BytesIO()
    assert mcp.serve(stdin=io.BytesIO(raw), stdout=out) == 0

    lines = out.getvalue().splitlines()
    assert len(lines) == 3, "the notification must not produce a response line"
    assert not any(b"Content-Length" in line for line in lines)
    replies = [json.loads(line) for line in lines]
    assert [reply["id"] for reply in replies] == [1, 2, 3]
    assert {item["name"] for item in replies[1]["result"]["tools"]} == EXPECTED_TOOLS
    assert replies[2]["result"]["isError"] is False


def test_parse_error_does_not_end_the_session(home):
    raw = b"not json\n" + json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}).encode() + b"\n"
    out = io.BytesIO()
    assert mcp.serve(stdin=io.BytesIO(raw), stdout=out) == 0
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(replies) == 2
    assert replies[0]["error"]["code"] == -32700
    assert replies[1]["result"] == {}

@pytest.mark.parametrize('name', ['sodus_ask', 'sodus_ask', 'sodus_run', 'sodus_task_create'])
@pytest.mark.parametrize('role,depth', [('worker', '0'), ('user', '1'), ('user', '3'), ('worker', 'bad')])
def test_worker_denied_before_any_side_effect(monkeypatch, name, role, depth):
    from sodus.cli import client
    def unexpected(*args, **kwargs):
        pytest.fail('worker must not perform HTTP or dispatch')
    monkeypatch.setattr(client, 'call', unexpected)
    monkeypatch.setattr(db, 'create_task', unexpected)
    monkeypatch.setenv('SODUS_ROLE', role)
    monkeypatch.setenv('SODUS_DEPTH', depth)
    result = tool(name)
    assert result['result']['isError']
    assert result['text'] == 'recursion_denied'


@pytest.mark.parametrize('relative', [True, False])
@pytest.mark.parametrize('depth', [None, '0'])
def test_ask_http_forwarding(monkeypatch, relative, depth):
    from sodus.cli import client
    monkeypatch.delenv('SODUS_ROLE', raising=False)
    if depth is None:
        monkeypatch.delenv('SODUS_DEPTH', raising=False)
    else:
        monkeypatch.setenv('SODUS_DEPTH', depth)
    absolute = 'A:/project' if os.name == 'nt' else '/tmp/project'
    args = dict(request_id='req-1', text='why?', cwd='project' if relative else absolute,
                route='codex', follow_up_of='ask-1')
    expected = dict(id='ask-2', status='queued', poll='/ask/ask-2')
    def forward(method, path, body, *, headers):
        assert (method, path) == ('POST', '/ask')
        assert body == dict(args, origin='mcp', cwd=str(Path("project").resolve()) if relative else absolute)
        assert headers == {'X-Sodus-Depth': '0'}
        return expected
    monkeypatch.setattr(client, 'call', forward)
    assert tool("sodus_ask", args)['payload'] == expected
    assert mcp._HANDLERS['sodus_ask'] is mcp._ask


@pytest.mark.parametrize('name', ['sodus_ask_status', 'sodus_ask_status'])
def test_ask_status_expired_error_unchanged(monkeypatch, name):
    from sodus.cli import client
    monkeypatch.setenv('SODUS_ROLE', 'worker')
    def forward(method, path):
        assert (method, path) == ('GET', '/ask/ask-old')
        raise RuntimeError('HTTP 410: {"error": "expired"}')
    monkeypatch.setattr(client, 'call', forward)
    result = tool(name, {'id': 'ask-old'})
    assert result['result']['isError']
    assert result['text'] == 'HTTP 410: {"error": "expired"}'


def test_ask_status_success(monkeypatch):
    from sodus.cli import client
    monkeypatch.setattr(client, 'call', lambda *a: {'id': 'ask-1', 'status': 'answered', 'answer': 'yes'})
    assert tool('sodus_ask_status', {'id': 'ask-1'})['payload']['answer'] == 'yes'

@pytest.mark.parametrize('name,args,method,path,response', [
    ('sodus_task_create', {'title':'t','description':'d'}, 'POST', '/tasks', {'id':'task-1'}),
    ('sodus_run_status', {'run_id':'run-1'}, 'GET', '/runs/run-1', {'status':'completed'}),
    ('sodus_proposals', {}, 'GET', '/proposals', []),
    ('sodus_cost_today', {}, 'GET', '/cost/today', {'runs':0}),
    ('sodus_memory_remember', {'text':'fact'}, 'POST', '/memory/remember', {'added':1}),
    ('sodus_memory_candidates', {}, 'GET', '/memory/harvest?', {'candidates':[]}),
])
def test_all_legacy_tools_forward_only_http(monkeypatch, name, args, method, path, response):
    monkeypatch.delenv('SODUS_ROLE', raising=False)
    monkeypatch.delenv('SODUS_DEPTH', raising=False)
    calls = []
    def forward(m, p, body=None):
        calls.append((m,p,body))
        assert m == method and p.startswith(path)
        return response
    monkeypatch.setattr(mcp.client, 'call', forward)
    assert not tool(name,args)['result']['isError']
    assert len(calls) == 1
    assert not hasattr(mcp, 'runner') and not hasattr(mcp, 'db')


@pytest.mark.parametrize('status,timeout', [('running',True), ('completed',False)])
def test_run_http_wait_timeout(monkeypatch, tmp_path, status, timeout):
    monkeypatch.delenv('SODUS_ROLE', raising=False)
    monkeypatch.delenv('SODUS_DEPTH', raising=False)
    monkeypatch.setattr(mcp, 'WAIT_TIMEOUT', 0)
    calls = []
    def forward(method,path,body=None):
        calls.append((method,path))
        if method == 'POST':
            assert body['cwd'] == str(tmp_path.resolve())
            return {'id':'run-1'}
        return {'mcp': {'run_id':'run-1', 'status':status}}
    monkeypatch.setattr(mcp.client,'call', forward)
    result = tool('sodus_run', {'task_id':'task-1','cwd':str(tmp_path),'wait':True})
    assert result['payload']['wait_timed_out'] is timeout
    assert calls == [('POST','/runs'), ('GET','/runs/run-1')]


def test_daemon_unavailable_has_start_hint(monkeypatch):
    def unavailable(*a, **k):
        raise RuntimeError('daemon unreachable: refused')
    monkeypatch.setattr(mcp.client,'call',unavailable)
    result = tool('sodus_cost_today')
    assert result['result']['isError']
    assert 'sodus up' in result['text']


@pytest.mark.parametrize("default,provided,expected", [
    ("sol", None, "sol"), ("sol", "claude", "claude"), ("", None, None),
])
def test_run_route_defaults_owned_by_daemon(home, monkeypatch, default, provided, expected):
    from sodus import runner
    (config.HOME / "config.json").write_text(json.dumps({"routing": {"default": default}}))
    task = db.create_task("minimal work")
    seen = []
    def start(**kwargs):
        seen.append(kwargs["route_name"])
        return db.create_run(task["id"], "stub", str(home))
    monkeypatch.setattr(runner.RUNNER, "start", start)
    params = {"task_id": task["id"], "cwd": str(home)}
    if provided:
        params["route"] = provided
    reply = tool("sodus_run", params)["result"]
    if expected is None:
        assert reply["isError"] and "sodus setup" in reply["content"][0]["text"]
        assert not seen and not db.list_runs(task["id"])
    else:
        assert not reply["isError"]
        assert seen == [expected]


def test_review_request_is_explicitly_forwarded_for_queue(home, monkeypatch):
    from sodus import runner
    task = db.create_task("review after restart")
    seen = []
    def start(**kwargs):
        seen.append((kwargs["route_name"], kwargs["queue"], kwargs["force_review"]))
        return db.create_run(task["id"], "stub", str(home))
    monkeypatch.setattr(runner.RUNNER, "start", start)
    params = {"task_id": task["id"], "cwd": str(home), "route": "auto",
              "queue": True, "force_review": True}
    assert not tool("sodus_run", params)["result"]["isError"]
    assert seen == [("auto", True, True)]
    assert tool("sodus_run", {**params, "force_review":"yes"})["result"]["isError"]
    assert len(seen) == 1


def test_handshake_guides_recovery_without_automatic_dispatch(home):
    result = call("initialize", {})["result"]
    instructions = result["instructions"]
    for tool in ("sodus_context", "sodus_work", "sodus_queue", "sodus_capabilities"):
        assert tool in instructions
    assert "历史" in instructions and "授权" in instructions
    assert "route sol" not in instructions
    assert "sodus handoff take" in instructions
    assert "--quotes" not in instructions


@pytest.mark.skipif(os.name=="nt", reason="Windows drive on a POSIX host")
def test_ask_does_not_reinterpret_another_platforms_project_as_local(monkeypatch):
    monkeypatch.setattr(mcp,"_http",lambda *a,**kw:pytest.fail("foreign path forwarded"))
    reply=tool("sodus_ask", {"text":"check","request_id":"foreign","cwd":"A:/project"})
    assert reply["result"]["isError"] and "different operating system" in reply["text"]

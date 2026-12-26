"""Per-vendor stream parsers.

Every parser turns one vendor line into a list of normalized events:

    session      {session_id}
    thinking     {text}
    message      {text}
    tool_call    {id, name, input}
    tool_result  {id, ok, text}
    usage        {input_tokens, output_tokens, cache_read, cache_write, cost}
    error        {message}
    raw          {data}

Unknown lines are preserved as `raw` instead of being dropped, so a vendor
upgrade degrades to noise rather than silence.
"""

from __future__ import annotations

import json
import re


class ClaudeToolAccess:
    """Track explicit host denials separately from tool errors and quoted output."""

    def __init__(self):
        self.pending = {}
        self.denials = 0
        self.succeeded = False
        self.write_blocked = False
        self.edit_denied = False

    def observe(self, kind, event):
        key = event.get("id")
        if not isinstance(key, str) or not key:
            return False
        if kind == "tool_call":
            self.pending[key] = event.get("name")
        elif kind == "tool_result":
            name = self.pending.pop(key, None)
            if not isinstance(name, str) or not name or name == "ToolSearch":
                return False
            editing = name in ("Write", "Edit", "MultiEdit", "NotebookEdit")
            if event.get("ok") is True:
                self.succeeded = True
                # A later mutation might be a workaround. It still needs review.
                if editing or name == "Bash":
                    self.write_blocked = False
            elif event.get("ok") is False and event.get("text", "").startswith(
                f"Permission to use {name} has been denied because Claude Code is running in don't ask mode."
            ):
                self.denials += 1
                if editing:
                    self.write_blocked = True
                    self.edit_denied = True
                return True
        return False

    def failure(self):
        if self.denials and not self.succeeded:
            return "tool permission denied: no successful work tool; check workspace access"
        if self.write_blocked:
            return "tool permission denied: edit blocked; check workspace access and output"
        return ""


def _load(line: str) -> dict | None:
    line = line.strip()
    if not line or not line.startswith("{"):
        return None
    try:
        return json.loads(line)
    except json.JSONDecodeError:
        return None


def _usage(u: dict | None) -> dict | None:
    if not isinstance(u, dict):
        return None
    out = {
        "input_tokens": u.get("input_tokens", 0) or 0,
        "output_tokens": u.get("output_tokens", 0) or 0,
        "cache_read": u.get("cache_read_input_tokens", 0) or 0,
        "cache_write": u.get("cache_creation_input_tokens", 0) or 0,
    }
    if "total_cost_usd" in u:
        out["cost"] = u["total_cost_usd"]
    return out


def parse_claude(line: str) -> list[dict]:
    obj = _load(line)
    if obj is None:
        return []
    t = obj.get("type")
    if t == "system" and obj.get("subtype") == "thinking_tokens":
        count = obj.get("estimated_tokens")
        if type(count) is int and count >= 0:
            return [dict(type="status", phase="thinking_progress", estimated_tokens=count)]
    if t == "system" and obj.get("subtype") == "init":
        declared = {k: len(obj[k]) for k in ("tools", "skills", "plugins", "mcp_servers")
                    if isinstance(obj.get(k), list)}
        if "mcp_servers" in declared:
            declared["mcp_connected"] = sum(
                1 for server in obj["mcp_servers"]
                if isinstance(server, dict) and server.get("status") == "connected")
        return [
            {
                "type": "session",
                "session_id": obj.get("session_id"),
                "model": obj.get("model"),
                "tools": obj.get("tools"),
                "declared": declared,
            }
        ]
    if t == "assistant":
        msg = obj.get("message") or {}
        out: list[dict] = []
        for block in msg.get("content") or []:
            kind = block.get("type")
            if kind == "text" and block.get("text"):
                out.append({"type": "message", "text": block["text"]})
            elif kind == "thinking" and block.get("thinking"):
                out.append({"type": "thinking", "text": block["thinking"]})
            elif kind == "tool_use":
                out.append(
                    {
                        "type": "tool_call",
                        "id": block.get("id"),
                        "name": block.get("name"),
                        "input": block.get("input"),
                    }
                )
        usage = _usage(msg.get("usage"))
        if usage:
            out.append({"type": "usage", "message_id": msg.get("id"), **usage})
        return out
    if t == "user":
        msg = obj.get("message") or {}
        out = []
        for block in msg.get("content") or []:
            if block.get("type") == "tool_result":
                content = block.get("content")
                if isinstance(content, list):
                    text = "\n".join(
                        b.get("text", "") for b in content if b.get("type") == "text"
                    )
                else:
                    text = str(content or "")
                out.append(
                    {
                        "type": "tool_result",
                        "id": block.get("tool_use_id"),
                        "ok": not block.get("is_error", False),
                        "text": text[:4000],
                    }
                )
        return out
    if t == "result":
        out = []
        text = obj.get("result")
        if isinstance(text, str) and text:
            out.append({"type": "message", "text": text, "final": True})
        usage = _usage(obj.get("usage"))
        if usage:
            # total_cost_usd sits on the result object, not inside usage
            if isinstance(obj.get("total_cost_usd"), (int, float)):
                usage["cost"] = float(obj["total_cost_usd"])
            out.append({"type": "usage", "summary": True, **usage})
        if obj.get("is_error"):
            # `result` is empty when the failure happened before any turn; the
            # real reason sits in `errors` and is the difference between
            # "claude error" and "no conversation found with that session id".
            detail = (
                obj.get("result")
                or (obj.get("errors") or [None])[0]
                or obj.get("subtype")
                or "claude error"
            )
            out.append({"type": "error", "message": str(detail)})
        return out
    return [{"type": "raw", "data": obj}]


def parse_codex(line: str) -> list[dict]:
    obj = _load(line)
    if obj is None:
        return []
    t = obj.get("type")
    if t == "thread.started":
        return [{"type": "session", "session_id": obj.get("thread_id")}]
    if t == "turn.failed":
        error = obj.get("error") or {}
        return [{"type": "error", "message": (error.get("message") if isinstance(error, dict)
                                             else str(error)) or "codex turn failed"}]
    if t == "turn.completed":
        reported = obj.get("usage")
        u = _usage(reported)
        if u and "cached_input_tokens" in reported:
            # Codex input includes cached tokens. The ledger adds disjoint buckets.
            total = max(0, int(u["input_tokens"]))
            hit = min(total, max(0, int(reported.get("cached_input_tokens") or 0)))
            write = min(total - hit, max(0, int(reported.get("cache_write_input_tokens") or 0)))
            u.update(input_tokens=total-hit-write, cache_read=hit, cache_write=write)
        return [{"type": "usage", "terminal": True, **u}] if u else [{"type": "terminal"}]
    if t in ("item.started", "item.completed"):
        item = obj.get("item") or {}
        it = item.get("type")
        done = t == "item.completed"
        if it == "agent_message" and done:
            return [{"type": "message", "text": item.get("text", "")}]
        if it == "reasoning" and done:
            return [{"type": "thinking", "text": item.get("text", "")}]
        if it == "error":
            message = item.get("message") or "codex error"
            if done and isinstance(message, str) and re.fullmatch(
                r"Model metadata for `[^`\r\n]+` not found\. Defaulting to fallback metadata; "
                r"this can degrade performance and cause issues\.", message
            ):
                return [{"type": "run.warning", "message": message}]
            return [{"type": "error", "message": message}]
        if it == "mcp_tool_call":
            if done:
                return [{"type": "tool_result", "id": item.get("id"),
                         "ok": item.get("status") == "completed" and not item.get("error"), "text": ""}]
            return [{"type": "tool_call", "id": item.get("id"), "input": {},
                     "name": f"mcp__{item.get('server', '')}__{item.get('tool', '')}"}]
        if it == "command_execution":
            if not done:
                return [
                    {
                        "type": "tool_call",
                        "id": item.get("id"),
                        "name": "shell",
                        "input": {"command": item.get("command")},
                    }
                ]
            return [
                {
                    "type": "tool_result",
                    "id": item.get("id"),
                    "ok": item.get("exit_code") in (0, None),
                    "text": (item.get("aggregated_output") or "")[:4000],
                }
            ]
        if done:
            return [{"type": "raw", "data": item}]
        return []
    return [{"type": "raw", "data": obj}]


def parse_dsh(line: str) -> list[dict]:
    obj = _load(line)
    if obj is None:
        return []
    t = obj.get("type")
    if t == "session":
        return [
            {
                "type": "session",
                "session_id": obj.get("sessionId"),
                "cwd": obj.get("cwd"),
            }
        ]
    if t == "final":
        return [{"type": "message", "text": obj.get("text", ""), "final": True}]
    if t == "text":
        return [{"type": "message", "text": obj.get("text", "")}]
    if t == "thinking":
        return [{"type": "thinking", "text": obj.get("text", "")}]
    if t == "tool_call":
        return [
            {
                "type": "tool_call",
                "id": obj.get("callId"),
                "name": obj.get("tool"),
                "input": obj.get("input"),
            }
        ]
    if t == "tool_result":
        return [
            {
                "type": "tool_result",
                "id": obj.get("callId"),
                "ok": obj.get("status") == "completed",
                "text": str(obj.get("result") or "")[:4000],
            }
        ]
    if t == "status":
        out: list[dict] = [{"type": "status", "phase": obj.get("phase")}]
        usage = obj.get("usage")
        if isinstance(usage, dict):
            out.append(
                {
                    "type": "usage",
                    "input_tokens": usage.get("inputTokens", 0) or 0,
                    "output_tokens": usage.get("outputTokens", 0) or 0,
                    "cache_read": usage.get("cacheReadTokens", 0) or 0,
                    "cache_write": usage.get("cacheWriteTokens", 0) or 0,
                }
            )
        # A turn that dies on an auth or transport error reports it here and
        # nowhere else: the trailing stderr line is not JSON, so dropping this
        # leaves the run with nothing but "exit code 1" and no way to tell an
        # endpoint failure from a task failure.
        reason = obj.get("reason")
        if isinstance(reason, dict) and reason.get("kind") == "error":
            error = reason.get("error") or {}
            message = error.get("message") if isinstance(error, dict) else None
            out.append({"type": "error", "message": str(message or reason)})
        return out
    if t == "error":
        return [{"type": "error", "message": str(obj)}]
    return [{"type": "raw", "data": obj}]


def parse_opencode(line: str) -> list[dict]:
    """opencode's `--format json`: one line per finished part.

    Every line is `{type, timestamp, sessionID, part}`. The payload is in
    `part`, and its shape depends on `type`:

        step_start   opens a step; the line still carries the session id
        text         a complete assistant message (not deltas)
        tool_use     a tool call, with its result already attached
        step_finish  closes a step: token counts + a cost number
        error        a transport/model failure

    A run with tool calls has several steps, so token counts arrive once per
    step and the runner sums them.
    """
    obj = _load(line)
    if obj is None:
        return []
    t = obj.get("type")
    part = obj.get("part") or {}
    if t == "retry":
        error = obj.get("error")
        status = error.get("status") if isinstance(error,dict) else None
        attempt = obj.get("attempt")
        return [dict(type="run.warning", reason="provider_retry",
                     attempt=attempt if type(attempt) is int else None,
                     status=status if type(status) is int else None)]
    if t == "step_start":
        session_id = obj.get("sessionID") or ""
        return [{"type": "session", "session_id": session_id}] if session_id else []
    if t == "text":
        text = part.get("text") or ""
        return [{"type": "message", "text": text}] if text else []
    if t in ("tool_use", "tool"):
        state = part.get("state") or {}
        status = state.get("status")
        call_id = part.get("callID") or part.get("id")
        out: list[dict] = [
            {
                "type": "tool_call",
                "id": call_id,
                "name": part.get("tool"),
                "input": state.get("input"),
            }
        ]
        if status == "completed":
            metadata = state.get("metadata") or {}
            # A shell tool reports its exit code in metadata, not as an error.
            ok = not state.get("error") and metadata.get("exit") in (0, None)
            out.append(
                {
                    "type": "tool_result",
                    "id": call_id,
                    "ok": ok,
                    "text": str(state.get("output") or "")[:4000],
                }
            )
        elif status == "error":
            out.append(
                {
                    "type": "tool_result",
                    "id": call_id,
                    "ok": False,
                    "text": str(state.get("error") or "")[:4000],
                }
            )
        return out
    if t == "step_finish":
        tokens = part.get("tokens")
        if not isinstance(tokens, dict):
            return []
        cache = tokens.get("cache") or {}
        # `reasoning` is billed as output and reported outside `output`, which
        # is how the other vendors report thinking tokens too.
        output = int(tokens.get("output") or 0) + int(tokens.get("reasoning") or 0)
        # `part.cost` is deliberately dropped: opencode computes it from its
        # price table, which has no entry for this custom provider, so it is
        # 0 here — a reported zero would be worse than no number at all. The
        # runner prices the run from the relay's meter instead.
        return [
            {
                "type": "usage",
                "step_finish": part.get("reason") or "unspecified",
                "input_tokens": int(tokens.get("input") or 0),
                "output_tokens": output,
                "cache_read": int(cache.get("read") or 0),
                "cache_write": int(cache.get("write") or 0),
            }
        ]
    if t == "reasoning":
        text = part.get("text") or ""
        return [{"type": "thinking", "text": text}] if text else []
    if t == "error":
        error = obj.get("error") if isinstance(obj.get("error"), dict) else {}
        if error.get("type") == "provider.auth" and error.get("status") in (401, 403):
            # OpenCode 2 may include credentials in the upstream error body.
            status = error["status"]
            return [{"type": "error", "message": f"OpenCode HTTP {status}: 服务商拒绝访问，请检查密钥与模型分组权限"}]
        if error.get("type") == "provider.invalid-output":
            return [{"type": "error", "message": "OpenCode 无法解析上游响应，请核对模型协议及已有的执行记录。"}]
        data = error.get("data") if isinstance(error.get("data"), dict) else {}
        message = data.get("message") or error.get("name") or "opencode error"
        return [{"type": "error", "message": str(message)}]
    return [{"type": "raw", "data": obj}]


def parse_pi(line: str) -> list[dict]:
    """Pi JSON mode repeats a message in deltas, turn_end and agent_end."""
    obj = _load(line)
    if not obj:
        return []
    t = obj.get("type")
    if t == "session":
        return [dict(type="session", session_id=obj.get("id"))]
    if t == "tool_execution_start":
        return [dict(type="tool_call", id=obj.get("toolCallId"), name=obj.get("toolName"), input={})]
    if t == "tool_execution_end":
        return [dict(type="tool_result", id=obj.get("toolCallId"), ok=not obj.get("isError"), text="")]
    if t == "agent_settled":
        if obj.get("aborted"):
            return [dict(type="error", message="Pi aborted")]
        return [dict(type="terminal")]
    if t != "message_end":
        return []
    msg = obj.get("message") or {}
    if msg.get("role") != "assistant":
        return []
    out = []
    provider, model = msg.get("provider"), msg.get("model")
    if model:
        out.append(dict(type="model", model=f"{provider}/{model}" if provider else model))
    usage = msg.get("usage") or {}
    if usage:
        out.append(dict(type="usage", input_tokens=usage.get("input",0), output_tokens=usage.get("output",0),
                        cache_read=usage.get("cacheRead",0), cache_write=usage.get("cacheWrite",0),
                        cost=(usage.get("cost") or {}).get("total")))
    stop = msg.get("stopReason")
    if stop in ("error", "aborted", "length"):
        out.append(dict(type="error", message=msg.get("errorMessage") or f"Pi stopped: {stop}"))
    text = "".join(b.get("text","") for b in msg.get("content",[]) if b.get("type")=="text")
    if text:
        out.append(dict(type="message", text=text, final=stop=="stop"))
    return out


def parse_agy(line: str) -> list[dict]:
    """One stream-json prompt per process. Only the final result is billable here."""
    obj = _load(line)
    if not obj:
        return []
    t = obj.get("event")
    if t == "init":
        data = obj.get("init") or {}
        return [dict(type="session",session_id=obj.get("conversation_id"),
                     tools=data.get("tools"),model=data.get("model"))]
    if t == "step_update":
        step = obj.get("step_update") or {}
        if step.get("step_type") != "tool" or step.get("state") not in ("DONE","ERROR","FAILED"):
            return []
        tool = step.get("tool_info") or {}
        key = str(step.get("step_index"))
        ok = step["state"] == "DONE" and not tool.get("error")
        return [dict(type="tool_call",id=key,name=step.get("tool_name") or tool.get("name"),input={}),
                dict(type="tool_result",id=key,ok=ok,text="")]
    if t != "result":
        return []
    result = obj.get("result") or {}
    out = []
    if result.get("conversation_id"):
        out.append(dict(type="session", session_id=result["conversation_id"], model=result.get("model")))
    usage = result.get("usage") or {}
    if usage:
        total = int(usage.get("input_tokens") or 0)
        cached = int(usage.get("cache_read_tokens") or 0)
        if not 0 <= cached <= total:
            return [dict(type="error",message="invalid Antigravity token usage")]
        out.append(dict(type="usage",input_tokens=total-cached,cache_read=cached,
                        output_tokens=usage.get("output_tokens",0)))
    if result.get("status") != "SUCCESS" or not result.get("conversation_id"):
        out.append(dict(type="error",message=str(result.get("error") or "Antigravity result not confirmed")))
    else:
        out.extend([dict(type="message",text=result.get("response") or "",final=True),dict(type="terminal")])
    return out


PARSERS = {
    "pi": parse_pi,
    "agy": parse_agy,
    "claude": parse_claude,
    "codex": parse_codex,
    "dsh": parse_dsh,
    "opencode": parse_opencode,
}


def parse(vendor: str, line: str) -> list[dict]:
    parser = PARSERS.get(vendor)
    if parser is None:
        return [{"type": "raw", "data": line}]
    try:
        return parser(line)
    except Exception as exc:  # a parser bug must not kill the run
        return [{"type": "error", "message": f"parser error: {exc}"}]

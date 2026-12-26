"""MCP declarations shared by discovery and the stdio bridge. No runtime I/O."""

from __future__ import annotations

import hashlib
import json

GUIDANCE = (
    "接手已有工作时，先用 sodus_context 查项目、sodus_work 找任务，再用 sodus_task_context 核对最新修订和证据。"
    "用户要找以前的对话时，用 sodus_work(native_history=true, query=关键词) 搜索当前目录的原生会话，检查 coverage。"
    "项目不明确时先消歧。历史执行需核对最新进度，查询进度不要重跑。工具缺失时查 sodus_capabilities 或使用只读的 sodus context。"
    "简单任务直接完成。仅在宿主和用户授权范围内派工，先核对路由、费用和停止条件。工作进程不递归派工。"
)

FALLBACKS = {
    "sodus_context": "sodus context",
    "sodus_work": "sodus work",
    "sodus_queue": "sodus debug queue",
}


def catalog_digest(tools):
    surface = {t["name"]: t.get("inputSchema") for t in tools}
    return hashlib.sha256(json.dumps(surface, sort_keys=True).encode()).hexdigest()[:16]


_STATUS_FALLBACK = "sodus debug watch <run-id> --after <seq>"


def negotiate(runtime, client_digest):
    """Send detailed schemas only to a bridge that reports a different catalog."""
    if not client_digest:
        # Older bridges forward runtime even if they cannot compare schemas.
        status = next(t for t in TOOLS if t["name"] == "sodus_run_status")["inputSchema"]
        optional = sorted(status["properties"].keys() - set(status["required"]))
        runtime["compatibility"] = {
            "sodus_run_status": {"optional": optional, "fallback": _STATUS_FALLBACK}
        }
    elif client_digest != runtime["tool_catalog"]:
        runtime["input_schemas"] = {t["name"]: t["inputSchema"] for t in TOOLS}


def changed_inputs(tools, remote, local_digest):
    """Report field names only. None means we cannot establish the remote contract."""
    schemas = remote.pop("input_schemas", None)
    expected = remote.get("tool_catalog")
    if local_digest == expected:
        return {}
    if not isinstance(schemas, dict) or not schemas:
        return None
    if catalog_digest([{"name": k, "inputSchema": v} for k, v in schemas.items()]) != expected:
        return None
    changes = {}
    for tool in tools:
        name, local = tool["name"], tool["inputSchema"]
        if name not in schemas or local == schemas[name]:
            continue
        other = schemas[name]
        if not isinstance(other, dict) or not isinstance(other.get("properties"), dict):
            return None
        required = other.get("required", [])
        if not isinstance(required, list) or not all(isinstance(k, str) for k in required):
            return None
        a, b = local["properties"], other["properties"]
        required_change = set(local.get("required", [])) ^ set(required)
        change = dict(only_on_daemon=sorted(b.keys() - a.keys()),
                      only_on_bridge=sorted(a.keys() - b.keys()),
                      modified=sorted(k for k in a.keys() & b.keys()
                                      if a[k] != b[k] or k in required_change))
        if name == "sodus_run_status":
            change["fallback"] = _STATUS_FALLBACK
        elif name in FALLBACKS:
            change["fallback"] = FALLBACKS[name]
        changes[name] = change
    return changes


def _schema(properties: dict, required: tuple[str, ...] = ()) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


_DISPATCH = {
    "candidates": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    "model": {"type": "string", "description": "仅接受可以显式指定此型号的入口"},
    "harness": {"type": "string"},
    "billing": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    "input_kinds": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                    "description": "筛选已验证的原生输入类型，现仅支持 text，不上传文件"},
}


TOOLS: list[dict] = [
    {
        "name": "sodus_work",
        "description": "找回已有任务与证据。用户要找宿主原生会话时，单独传 native_history=true 和 query，检查 coverage。只读，historical 是旧执行，不按旧进度派工。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": _schema({
            "project": {"type":"string"}, "cwd":{"type":"string"}, "task_id":{"type":"string"},
            "query": {"type":"string","description":"标题片段或完整任务、执行 ID；原生会话模式必填关键词"},
            "native_history": {"type":"boolean","description":"仅限本地当前目录，返回会话标题、来源与编号，不返回正文。只与 query、vendor、limit 和当前 cwd 合用。"},
            "vendor": {"type":"string","enum":["codex","claude","dsh"],"description":"仅用于原生会话查找"},
            "brief": {"type":"boolean","description":"按标题找回进度时优先使用。仅在唯一匹配时提取最新修订、机器及外部验收和下一步。包含归档，不能翻页。"},
            "session": {"type":"string","description":"本工具返回的会话键"},
            "view": {"type":"string","enum":["active","archived","deferred","all"]},
            "limit": {"type":"integer","minimum":1,"maximum":50},
            "offset": {"type":"integer","minimum":0},
        }),
    },
    {
        "name": "sodus_context",
        "description": "先查看当前项目、版本与能力、近期投入、遗漏的验证线索、交接建议。只读，不派工，不读取原生聊天记录。",
        "annotations":{"readOnlyHint":True},
        "inputSchema":_schema({
            "cwd":{"type":"string","description":"默认调用方目录"},
            "project":{"type":"string","description":"已登记项目 ID 或唯一名称"},
            "all":{"type":"boolean","description":"只列登记项目和归属覆盖率"},
            "days":{"type":"integer","minimum":0,"maximum":36500,"default":14},
        })
    },
    {
        "name": "sodus_plan",
        "description": "查询已有计划、预览节点分配或推进已获批准的计划。inbox 免填 plan_id，只读当前待处理消息。pause 在节点边界暂停。",
        "inputSchema": _schema({
            "plan_id": {"type": "string"},
            "action": {"type": "string", "enum": ["status", "schedule", "execute", "resume", "cancel", "pause", "inbox"], "default": "status"},
            "route": {"type": "string"},
            "node_routes": {"type": "object", "additionalProperties": {"type": "string"}},
        }),
    },
    {
        "name": "sodus_dispatch_preview",
        "description": "预览指定候选的优先级和计费依据。同优先级优先已确认包含用量的入口。不调用模型。",
        "annotations": {"readOnlyHint": True},
        "inputSchema": _schema({**_DISPATCH, "compare": {"type":"string","description":"只读比较同一目标的指定、规则自动和具名候选三条路径"}}, ("candidates",)),
    },
    {
        "name": "sodus_task_create",
        "description": (
            "在 Sodus 建一个任务：目标（description）+ 可选验收标准（acceptance）。"
            "返回 task_id。仅保存时无需派工，可用 sodus_task_context 读回。"
        ),
        "inputSchema": _schema(
            {
                "request_id": {"type": "string", "description": "重发相同创建请求时复用同一编号"},
                "title": {"type": "string", "description": "短标题，列表里显示这一行"},
                "description": {"type": "string", "description": "任务目标，交给 agent 的原文"},
                "project": {"type":"string","description":"指定登记项目 ID 或唯一名称，仅作归属，不扩大权限"},
                "acceptance": {
                    "type": "string",
                    "description": "验收标准；不传则由执行者自行判断",
                },
            },
            ("title", "description"),
        ),
    },
    {
        "name": "sodus_task_revise",
        "description": "给空闲任务追加更正。先从 task_context 读取 task.revision。重试复用请求号，不启动执行。",
        "inputSchema": _schema({
            "task_id": {"type": "string"},
            "expected_revision": {"type": "integer", "minimum": 0},
            "request_id": {"type": "string", "minLength": 1, "maxLength": 160},
            "correction": {"type": "string", "minLength": 1},
            "acceptance": {"type": "string", "minLength": 1, "description": "传入时替换当前验收要求"},
        }, ("task_id", "expected_revision", "request_id", "correction")),
    },
    {
        "name": "sodus_run",
        "description": (
            "为一个任务起一次执行，返回 run_id 与当前状态。默认立即返回；"
            "wait=true 会阻塞到这次执行结束（默认最多 600 秒，可由进程环境变量 "
            "SODUS_MCP_WAIT 调整）。cwd 必须是已存在的目录，默认当前进程的工作目录。"
        ),
        "inputSchema": _schema(
            {
                "request_id": {"type": "string", "description": "同一派工的去重编号"},
                "dispatch": _schema({**_DISPATCH, "expected": {"type": "string",
                    "description": "预览 selected.fingerprint，选择改变时停止"}}, ("candidates",)),
                "queue": {"type":"boolean", "description":"明确允许持久排队，服务重启时只恢复未派工的请求"},
                "force_review": {"type":"boolean", "description":"要求独立复核。固定复核路线，通过后才报告完成。受自动化和后台授权限制。"},
                "handoff_run": {"type": "string", "description": "同任务当前修订的一次完整交接。不会切换原生会话"},
                "continue_run": {"type": "string", "description": "同任务的原工作运行 ID，使用其原生会话与原目录"},
                "note": {"type": "string", "description": "本轮新增要求"},
                "session_mode": {"type": "string", "enum": ["resume", "fork"], "description": "仅在 continue_run 指定时可用"},
                "task_id": {"type": "string", "description": "sodus_task_create 返回的 id"},
                "route": {
                    "type": "string",
                    "description": "路由名（claude / codex / dsh / minimax ...），省略时采用后台 routing.default，可能与旧版 claude 不同",
                },
                "cwd": {
                    "type": "string",
                    "description": "执行目录，必须是已存在目录；默认当前工作目录",
                },
                "wait": {
                    "type": "boolean",
                    "description": "true = 等执行结束再返回（默认 false）",
                    "default": False,
                },
            },
            ("task_id",),
        ),
    },
    {
        "name": "sodus_capabilities",
        "description": "只读查询路由、CLI 能力与配置目录差异，实际工具以任务回执为准。不会启动执行者。",
        "inputSchema": _schema({
            "route": {"type": "string", "description": "可选路由名"},
            "run_id": {"type": "string", "description": "查询一次执行实际回执，与 route 二选一"},
        }),
    },
    {
        "name": "sodus_task_context",
        "annotations": {"readOnlyHint": True},
        "description": "只读查询任务、当前证据和缺项。省略 run_id 时选最近工作执行，不派工或写报告。",
        "inputSchema": _schema({
            "task_id": {"type": "string", "description": "任务 ID"},
            "run_id": {"type": "string", "description": "指定任务内的一次工作执行"},
            "full_handoff": {"type": "boolean", "description": "按需读取完整交接而非预览"},
        }, ("task_id",)),
    },
    {
        "name": "sodus_queue",
        "description": "查看当前工作区的等待和活动任务、阻塞原因与资源限制。cancel 仅取消尚未启动的排队任务。",
        "inputSchema": _schema({
            "action": {"type":"string", "enum":["list","cancel"], "default":"list"},
            "run_id": {"type":"string"},
        }),
    },
    {
        "name": "sodus_run_status",
        "annotations": {"readOnlyHint": True},
        "description": (
            "查执行、耗时、成本与验收。传 after 从事件序号增量观察风险，运行中只返回进度，工具报错不等于任务失败。"
            "verify 只有三种：ok（测试绿）、"
            "red（测试红）、none（没跑过测试，completed 只代表进程退出码 0）。"
        ),
        "inputSchema": _schema(
            {"run_id": {"type": "string", "description": "sodus_run 返回的 run id"},
             "after": {"type": "integer", "minimum": 0, "description": "首次为 0，之后用 progress.cursor"},
             "wait_ms": {"type": "integer", "minimum": 0, "maximum": 10000,
                         "description": "与 after 同用，等待新事件的毫秒数"}},
            ("run_id",),
        ),
    },
    {
        "name": "sodus_proposals",
        "description": (
            "列出待人工处理的提案：改动在独立 git 分支/worktree 上，主工作区没有被改。"
            "合入或丢弃由人在 CLI 里做（sodus merge / sodus reject）。"
        ),
        "inputSchema": _schema({}),
    },
    {
        "name": "sodus_cost_today",
        "description": (
            "今天的成本，按 agent 分组。窗口从本地时区 0 点开始；"
            "金额按记账时的币种分开汇总（不跨币种折算）。"
        ),
        "inputSchema": _schema({}),
    },
    {
        "name": "sodus_memory_remember",
        "description": (
            "把一条确认过的事实写进当前项目 AGENTS.md 的「已验证事实」小节，"
            "带日期和来源。不是另开一个存储：写的就是人和其它 harness 都读的那个文件，"
            "重复写同一条不会追加第二次。项目目录按 SODUS_PROJECT / config 的 "
            "project_dir / 当前工作目录的顺序确定。"
        ),
        "inputSchema": _schema(
            {
                "text": {
                    "type": "string",
                    "description": "一条自包含的事实，例如「构建脚本统一用 pnpm」",
                },
                "source": {
                    "type": "string",
                    "description": "来源标记，默认 agent；会写进括号里",
                },
            },
            ("text",),
        ),
    },
    {
        "name": "sodus_memory_candidates",
        "description": (
            "只读：列出各 harness 记忆文件（CLAUDE.md / AGENTS.md）里抽出来的候选事实，"
            "带来源路径、是否与另一条冲突、是否已采纳。"
            "采纳是人做的（sodus debug memory adopt），agent 不能替人决定。"
        ),
        "inputSchema": _schema(
            {
                "project": {
                    "type": "string",
                    "description": "项目目录；不传则用 SODUS_PROJECT / project_dir / cwd",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 500,
                    "default": 50,
                },
                "conflicts_only": {
                    "type": "boolean",
                    "description": "只看互相冲突的候选",
                    "default": False,
                },
            }
        ),
    },
]


for _name, _description, _properties, _required in (
    ("sodus_ask", "异步提问；返回 ask id，用 sodus_ask_status 轮询。需要 HTTP daemon。",
     {key: {"type": "string"} for key in ("request_id", "text", "cwd", "route", "follow_up_of")},
     ("request_id", "text")),
    ("sodus_ask_status", "查询 ask 结果；过期返回 410 错误。", {"id": {"type": "string"}}, ("id",)),
):
    TOOLS.append({"name": _name, "description": _description,
                  "inputSchema": _schema(_properties, _required)})


for _name in ('show', 'list', 'check'):
    TOOLS.append({'name': 'sodus_handoff_' + _name,
                  'description': '只读项目接力控制台：' + _name + '；不修改文件。',
                  'annotations': {'readOnlyHint': True},
                  'inputSchema': _schema({} if _name == 'list' else {'cwd': {'type': 'string'}})})

TOOLS.append({
    'name': 'sodus_handoff_decisions',
    'description': (
        '只读项目级决策收件箱：列出当前项目（默认调用方 cwd）或全部已知项目（all=true）'
        '在 HANDOFF.md 中等待拍板的 D-xxx 决策；写入仍由本地 CLI sodus handoff decide-* 完成。'
    ),
    'annotations': {'readOnlyHint': True},
    'inputSchema': _schema({
        'cwd': {'type': 'string', 'description': '项目目录；all=false 且不传时默认调用方当前目录'},
        'all': {'type': 'boolean', 'description': 'true = 聚合全部已知项目的待拍板决策', 'default': False},
        'status': {'type': 'string', 'enum': ['open', 'deferred', 'decided', 'all'], 'default': 'open'},
    }),
})

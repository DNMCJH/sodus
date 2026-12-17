> 产品名 Sodus。

# MCP over stdio

Sodus 的第三个接口（另两个是 HTTP/OpenAPI 和 CLI）。实现的是 MCP **2024-11-05**
的 stdio transport：**一行一个 JSON-RPC 2.0 消息**，不用 LSP 的 `Content-Length`
分帧。规范原文：*"Messages are delimited by newlines, and MUST NOT contain
embedded newlines."*（[Transports](https://modelcontextprotocol.io/specification/2024-11-05/basic/transports)）

入口：

```powershell
python -m sodus mcp        # 或装好之后：sodus mcp
```

进程只从 stdin 读协议消息、往 stdout 写协议消息；日志一律走 stderr。所有工具都通过 daemon HTTP 转发；请先运行 `sodus up`。daemon 是唯一的任务和存储所有者，MCP 进程退出后 run 仍可轮询。

## 工具

| 工具 | 参数 | 返回 |
|---|---|---|
| `sodus_ask` | `request_id`、`text`（必填），`cwd`、`route`、`follow_up_of`（可选） | `POST /ask` 的 JSON（新建 202，幂等重试 200） |
| `sodus_ask_status` | `id` | `GET /ask/{id}` 的 JSON；过期 410 错误原文 |
| `sodus_context` | `cwd`、`project` 和 `all=true` 三选一，可选 `days` | 当前能力、角色、近期工作和证据缺口，或汇总登记范围 |
| `sodus_work` | `project`、`cwd` 或 `task_id`，可按 `query`、`session`、`view`、`limit`、`offset` 筛选 | 只读任务索引、会话键、证据入口和下一步 |
| `sodus_task_create` | `title`、`description` 必填，可选 `acceptance`、`request_id`、`project` | `task_id` + 任务记录 |
| `sodus_dispatch_preview` | `candidates` 必填，可选 `harness`、`model`、`billing` | 预览匹配结果、实际提供方和拒绝理由，不派工 |
| `sodus_plan` | `plan_id` 必填，`action` 默认 `status`，可选 `schedule`、`execute`、`resume`、`cancel` | 查状态、预览分配，或明确推进已有且已批准的计划 |
| `sodus_capabilities` | 可选 `route` 或 `run_id`，两者互斥 | 路由配置预览或指定工作执行的观测证据 |
| `sodus_task_revise` | `task_id`、`expected_revision`、`correction`、`request_id`，可选 `acceptance` | 追加更正，显式提供验收要求时替换，返回新修订或首次写入回执 |
| `sodus_task_context` | `task_id` 必填，可选 `run_id`、`full_handoff` | 只读目标、工作执行、检查与证据，返回 `context_version=1` |
| `sodus_run` | `task_id`、可选 `request_id`、`route`（默认由服务决定）、`cwd`、`wait`（默认 false）、`continue_run`、`handoff_run`、`session_mode`、`note`、`dispatch`、`queue` | `run_id`、状态；`wait=true` 阻塞到结束 |
| `sodus_queue` | 默认 `action=list`，取消使用 `action=cancel` 和 `run_id` | 活动和等待项、资源限额、排队时长、阻塞原因，或取消结果 |
| `sodus_run_status` | `run_id`，可选 `after` 与 `wait_ms` | 默认返回交付、耗时和费用。传入游标后可增量观察风险信号 |
| `sodus_proposals` | 无 | 未处理的提案（分支、stat、文件） |
| `sodus_cost_today` | 无 | 今日（本地 0 点起）按 agent 分组的成本 |
| `sodus_memory_remember` | `text`、`source`（可选） | daemon 写入项目 AGENTS.md 的事实，重复不追加 |
| `sodus_memory_candidates` | `project`、`limit`（1–500）、`conflicts_only`（均可选） | 只读候选事实、来源与冲突；采纳仍由人决定 |
| `sodus_handoff_show` | `cwd`（可选） | 只读项目控制台：path/project_root/exists/snapshot_at/head/content |
| `sodus_handoff_list` | 无 | 只读已知项目元数据，无正文 |
| `sodus_handoff_check` | `cwd`（可选） | 只读校验：ok/errors 与元数据 |
| `sodus_handoff_decisions` | `cwd`、`all`、`status` | 已知项目的待决事项 |

当前共 21 个工具名。handoff 工具仅通过带 token 的 daemon HTTP GET
读取当前项目或 task/run 已知项目，不提供 init/append/sync 写工具；更新由人显式运行
本地 `sodus handoff` CLI。check 的校验失败表现为 `ok: false`，越界/鉴权失败为工具错误。

所有工具失败都返回 `isError: true` + 人类可读消息，不会让进程退出。协议层错误
（坏 JSON、未知 method）仍然是 JSON-RPC error。

`wait=true` 最多等 `SODUS_MCP_WAIT` 秒（默认 600），超时返回当前状态并带
`wait_timed_out: true` —— 别把"等到了超时"读成"跑完了"。

## 接手项目

先用 `sodus_context` 找到项目和最近执行，再用 `sodus_task_context` 验证具体任务。一个项目可以有多个目录，一段原生会话也可以触及不同项目。按执行归属，不把整个会话的金额复制到每个项目。未明确归属的条目留给用户或本地 CLI 纠正。项目查询不读取原生聊天或展示提示词原文。

用 `sodus_work` 查标题片段或精确任务、执行 ID，按返回的 `sessions[].key` 找回同一项目的相关执行。默认仅显示活跃任务，指定 `task_id` 默认包含归档和延期记录。将 `inspect` 交给 `sodus_task_context`。若为 `historical`，还需只传任务 ID 查看最新状态。外部接受、机器交付、归档相互独立。项目纠正、归档、恢复和延期仅在本机 CLI 提供。

`runtime` 给出后台工具、版本、默认角色与待命入口。`roles.*.source` 是具体配置键或 `builtin`（内置值）、`unset`（未设置）、`invalid`（评审配置无效）。路由选择不代表订阅剩余额度或已登录。`client.tool_catalog` 与 `runtime.tool_catalog` 比较桥接进程和后台的输入契约。不同会提示 `refresh_recommended`。该字段无法证明外层宿主已刷新自己的工具列表。旧客户端找不到入口时可用 `sodus context` 或重载当前 MCP 连接。项目归属写入与创建请求在同一事务内完成，旧后台不能忽略 `project` 参数执行。

0.20 起，`sodus_capabilities` 的 `sodus` 字段提供响应端版本、工具输入契约摘要和三个只读入口。旧桥接只要原样转发响应，就能拿到提示。CLI 的 `sodus debug capabilities` 在本机进程内查询，重启前可能与后台版本不同。

`sodus_context` 返回的 `client.missing_on_bridge` 和 `missing_on_daemon` 指出桥接进程或后台各自缺少哪些名称，旧后台未提供工具清单时省略。名称相同也可能有参数差异。`host_tools_observed=false` 表示服务看不到外层宿主的缓存。这里不推送消息、不热替换已启动的进程、不改写宿主指令。

## 宿主说明与兼容检查

### 同名工具的参数差异

从 0.20.0.dev2 起，新桥接在 `GET /context` 的请求头里附上 `X-Sodus-Tool-Catalog`。摘要相同时，后台无需再传整套输入结构。摘要不同时，后台将结构交给桥接比较。桥接在返回模型前移除原始结构，只返回变化的字段名和可用的只读替代命令。

- `client.missing_on_bridge` 和 `client.missing_on_daemon` 比较工具名。`client.changed_inputs` 只比较同名工具。
- `only_on_daemon` 里的字段旧桥接可能不接受。`only_on_bridge` 里的字段旧后台可能不认识。`modified` 包括同名字段的定义或必填状态变化。
- `{}` 表示没有检测到同名工具的输入差异。摘要不同且旧后台缺少明细或明细无法校验时，返回 `null`。工具名相同或版本相同都不能证明输入匹配。
- 老桥接不发送摘要时，后台会在 `runtime.compatibility` 里提示进度参数和只读替代命令。若当前会话的 `sodus_run_status` 只有 `run_id`，仍可按 ID 查询现状。需要跟踪时使用本机 `sodus debug watch <run-id> --after <seq>`，不要重新派工。

### 在本机预览和更新

```powershell
sodus mcp guidance
sodus mcp guidance --host codex
# 核对目标、状态和说明内容，再将本次 preview 填入下行
sodus mcp guidance --host codex --apply <preview>
sodus mcp guidance --host codex --remove
sodus mcp guidance --host codex --remove --apply <removal-preview>
```

预览不启动后台，不创建宿主目录，不输出原文件内容。检查 Codex、Claude、DSH、OpenCode、Pi 已有的指令文件。Antigravity 的指令读取位置未经验证，返回 `unverified_location`。文件存在不保证宿主已加载，缺文件也不说明工具不可用。

| 状态 | 处理 |
|---|---|
| `available`、`outdated` | 可为单个宿主预览添加或更新。应用值绑定原件、目标路径、操作与新内容 |
| `current`、`absent` | 内容已匹配，或移除时本来就没有受管区。无需写入 |
| `remove` | 仅移除已验证的说明块。需要本次移除预览值 |
| `legacy_conflict` | 发现旧入口、固定版本、固定路由或重复首轮指令。先核对来源，不自动重写 |
| `modified`、`invalid_block` | 内容被改过或标记不完整。不要用生成内容覆盖自定义约束 |
| `missing_file`、`unsafe_path`、`unreadable` | 不建文件，不改符号链接，无法读取的配置保持原样 |

说明与新 MCP 连接共用一段长期有效的指引，权限以用户、宿主和项目规则为准。静态说明的内容更新需要重新预览和应用。既有 `sodus handoff install-rules` 只管理旧的决策检查区，损坏或被改写的标记会报错并拒写。两种命令均禁止工作进程改写指令。

## 跨会话接手

只知道标题时，可用 `sodus_work` 的 `query` 和 `brief=true`。结果会给出唯一匹配、歧义、未找到或仅有历史记录四种判断。未登记目录优先省略路径，从当前目录查索引。指明项目、任务或路径时不得混用其他范围。简报只用于决定下一步，不能提升验收结果。旧版服务缺少相应参数时应先检查连接版本。

`sodus_handoff_decisions` 默认只返回当前项目的未处理项，传 `status=deferred` 查看延期，传 `status=decided` 查看答复。写入决定由本机操作者完成。原有 `all` 状态仍只包括未处理和延期事项。

## 授权与连接更新

默认不配置 `automation`，保留已有显式调用方式。只有需要对 MCP 和 HTTP 请求设额外上限时才添加这一项。先在独立状态目录验证再切换。示例使用已登记为本地推理的入口，名称和根目录需要换成实际值。

```json
{
  "automation": {
    "level": 2,
    "roots": ["D:/example/project"],
    "routes": ["local-review"],
    "billing": ["local"]
  }
}
```

| 等级 | 行为 |
|---|---|
| L0 | 只保留查询与预览。何时询问仍由宿主规则决定 |
| L1 | 可记录任务、修订和查询进度，不能派工 |
| L2 | 仅可在预先指定的目录、路由、计费方式内请求执行和排队。需要非空请求号和预览返回的确切指纹 |
| L3 | 沿用 L2 边界，额外允许已人工批准、附带时限和执行上限的串行计划。仅限本地或已确认包含的订阅 |

`roots` 采用解析后路径。订阅还需 `routing.included_available` 确认有已含额度，且 `routing.usage` 中对应提供方必须明确设为 `background`。未知计费、没有绑定预览、范围外路径、额外付费覆盖和递归派工均不能放行。预览、接纳和实际启动之间会复核配置，授权收回时不沿用旧票据。此策略限定调度入口，不能替代操作系统沙箱。持有本机完整权限的操作者可以更改配置或直接运行程序。启用限制后，不开放自动问答和写入记忆。操作者仍可停止工作。

`sodus_plan` 的 `action=inbox` 免填 `plan_id`，返回同一工作区待处理消息。其他动作必须提供计划编号。L3 的执行、暂停、恢复和取消使用 `execute`、`pause`、`resume` 和 `cancel`。计划批准和通知确认仍由操作者控制。参见 [0.22 长任务与恢复](cli.md#022-长任务与恢复)。

显式启用等级的桥接在握手中声明清单变更能力，后续请求抵达时检查等级变化。工具增减才发送 `notifications/tools/list_changed`，同一状态不重复发送。老连接不保证刷新，按当前实际可见工具回退。撤销时还原原有 `automation` 配置，必要时重新连接。

可选的 `notices` 配置为本机通知列表，每项有唯一 `id`、`message` 和 UNIX 秒 `expires_at`。只在当前 stdio 连接读取 `sodus_context` 时传递，通知是数据，不能授予权限。连接内同一条内容只发一次，改变内容或重新连接后可再次收到，过期项不返回。不要放入敏感数据。连接返回的 `list_sent` 表示清单曾被写入传输，`used` 只记录该连接成功调用的工具名。它们无法证明外层客户端已刷新、用户已读或模型理解了新规则。未安装新版桥接的宿主仍可能只收到兼容提示。

## 选择接力材料与执行路径

- `continue_run` 续接原生会话，保持任务、账号配置、通道、工作目录和会话编号的边界。新记录附带非密钥端点信息、目录身份和配置摘要。旧回执缺少新指纹时沿用已有证据，缺少必要的配置身份就停止。未读取私人令牌，不能判断同一配置背后所有账号切换。
- `handoff_run` 只选择交接材料，不改变执行者的会话。仅接受同任务、同修订、已完成且摘要匹配的工作。它可以与 `continue_run` 组合。例如先由一名执行者给完整结果，另一名执行者复核，再把复核材料交回最初会话。读取 `handoff_source` 查看来源。
- `sodus_dispatch_preview` 带 `compare` 时额外返回三条路径。首个具名入口、只用本地规则的自动建议、受筛选的候选选择分列。比较不会调用额外模型，实际运行时不能把 `compare` 原样传回。未确认余量的订阅不视为剩余额度充足。

## 等待和提前发现问题

直接等待可用 `sodus_run(wait=true)`。需并行做其他事时，用 `wait=false` 拿到执行 ID，再按需要调用 `sodus_run_status`。第一次传 `{"run_id":"run-…","after":0,"wait_ms":10000}`，后续传上次的 `progress.cursor`。每页最多 500 条，`more=true` 时继续取。每次等待上限为 10 秒，超时不取消执行。

运行中，增量模式只给出执行 ID、状态和进度。信号包含事件类型和序号，覆盖工具报错、验收失败、执行异常、告警和通道回退，不包含原始输出、参数或思考内容。出现信号可以先查已有证据，准备不冲突的只读检查。工具失败可能已被后续操作修复，不得据此宣布任务失败、重新派单、并发改写同一目录或切换付费通道。终态返回完整状态，最终验收仍需核对交接与检查。

新桥接会按事件唤醒，后台以数据库记录为准。事件丢失或来自其他进程时，定期回读状态。旧后台不支持游标时返回明确错误，省略游标仍可读常规状态。若旧连接缺新参数，继续使用单参数查询，升级后重载桥接再使用游标。详见[耗时口径与复测](cli.md#耗时口径与复测)。

## 持久排队

`sodus_run` 显式传 `queue=true` 时，后台可在当前客户端退出后继续等待资源。建议同时传唯一 `request_id`，重试同一次提交时保留它。旧服务必须先升级到支持 `queue` 的版本。客户端的 `wait=true` 只影响等待行为。未传 `queue` 时不自动排队。

`sodus_run_status` 和 `sodus_task_context` 在 `scheduling` 中提供领取阶段、等待秒数、Harness、当前提供方和上一次阻塞原因。新工具 `sodus_queue` 的查询对应 `GET /queue`，取消对应 `POST /queue/{id}/cancel`。取消和领取互斥。取消时若任务已取得名额，返回 `cancelled=false`。工作进程不能通过此接口取消任务。见 [排队与恢复](cli.md#排队与恢复)。

## 连接与后台恢复

[Pi 的 MCP 配置](https://docs.pi.dev/latest/mcp) 写入 `~/.pi/agent/mcp.json`，也可使用自定义 Pi 目录。[Antigravity CLI 的全局 MCP 配置](https://antigravity.google/docs/cli/mcp/) 写入 `~/.gemini/config/mcp_config.json`。分别用 `pi mcp list` 和 `agy mcp list` 验证宿主读取。MCP 服务已启用只表示宿主可以找到工具，不能据此确认模型已登录。

可选 `daemon.restart_on_mcp=true`。新 MCP 进程首次请求或后续请求发现默认端口失联时，先确认有本机服务记录且旧 PID 已退出，再串行拉起后台。工作进程不负责恢复。显式 `sodus down` 清除记录后需手动 `sodus up`。未启用时沿用原来的离线提示。该设置不注册系统启动项，不改变任务恢复选项，也不重发已提交的写请求。

## 调度前先检查

`sodus_dispatch_preview` 接受候选路由数组。可选 `input_kinds` 只做能力筛选。当前仅支持 `["text"]`，例如请求视频会收到 `unsupported_input`。任务与派工接口拒绝尚不支持的附件字段，不传输媒体内容。名单外的入口不参与选择。符合当前通道限制、有本地启动条件且预算可用的入口中，本地与已确认套餐用量优先，同级按输入顺序。无可用项时返回 `selected=null`。预览不验证真实账号权限和剩余额度。跨客户端先确认 daemon 的 `/health` 包含 `dispatch` 和 `plan_schedule`。

```json
{"candidates":["native-codex","dsh"],"harness":"codex"}
```

派工时将原条件放进 `sodus_run.dispatch`。可以把预览的 `selected.fingerprint` 作为 `dispatch.expected`。单次派工固定选中的提供方。调用者不得同时指定其他路由或原生会话。重复提交使用同一个 `request_id`。用 `sodus_task_context` 对照 `dispatch`、`attempts`、`delivery`。Codex 会话回放中的 `receipt.context_model` 来源为原生上下文，`receipt.plan_type` 保留宿主返回的原值，均不能证明实际扣款。工具声明和调用记录分别展示。

`sodus_plan` 的 `schedule` 与 `execute` 支持 `route` 和 `node_routes`，例如 `{"plan_id":"plan-…","action":"schedule","route":"native-codex","node_routes":{"check":"dsh"}}`。状态查询默认只读，执行与恢复返回异步结果，继续用同一 ID 查询。恢复使用原分配。MCP 不提供计划批准操作。旧客户端若未发现新增工具，需要重新加载 MCP 连接。

## 跨客户端接手

1. `sodus_task_create` 提交目标、用户修正与验收要求。只记录显式提供的内容。
2. 在另一个客户端用 `sodus_task_context` 查询 `task_id`。若已有工作执行，默认跳过审查子运行。带 `run_id` 时只取指定任务内的工作执行。查询不会写报告、重新派发或续写原生会话。
3. 按需要用现有工具完成下一步。只有明确发起工作才调用 `sodus_run`。省略路由时新版使用服务配置，旧行为可用 `route=claude` 显式保留。

补充约束时先读 `task.revision`，用 `sodus_task_revise` 追加。冲突后重读。修订会进入新执行和原生续接的提示。旧执行的 `task_revision` 与当前不符时 `delivery=stale`。需要交接尾部时显式设置 `full_handoff=true`。外部验收用本地 [CLI](cli.md#修订与外部验收) 提交，MCP 仅展示判断。

只传 `task_id` 开新会话。传同任务的 `continue_run` 和 `note` 续接原生会话，目录、路由、提供方和配置沿用原执行。默认 `session_mode=resume`，支持原生分叉的适配器也可选 `fork`。查看 `attempts[].continuation` 判断会话是否得到确认。会话丢失或回执冲突时停止，不自动改走另一条路。

重复请求可使用 `request_id`。服务按工作区、操作类型和编号持久去重。返回 `request_id_conflict` 表示同键不同内容，`request_failed` 表示首次启动已拒绝，`request_pending` 表示尚无可核实的执行记录。保留原请求号先核对，勿将超时等同于失败。旧服务缺少 `request_id` 能力时客户端会拒绝带编号的写请求，缺少 `context_version` 时拒绝把普通任务行当作完整接力。

`delivery=verified` 只针对记录的输入和匹配的验收命令。自然语言要求、缺少材料、证据过期或执行中的检查不能自动标成通过。执行中按时间发现超过 50 份文件会标记 `artifacts_truncated`，存在其他写入者或清单不完整时保留为未验收。费用和实际型号看 `attempts`，其中 `requested_model`、`sent_model`、`reported_model` 分列请求、CLI 参数与回执。没有回执时不推断实际型号。

## 一条命令安装宿主配置

```powershell
sodus mcp install --host codex,claude,dsh,opencode
sodus mcp install --host pi,agy
sodus mcp install --check
sodus mcp install --uninstall --host claude
```

安装会备份配置为 `.bak-<timestamp>`，重复执行不会产生 diff；`--dry-run` 只预览。DSH 依次查找 `--dsh-home`、配置中的 `home`、`DSH_HOME` 和已存在的 `~/.dsh`。未找到时提示跳过。DSH YAML 编辑需要 PyYAML（`python -m pip install PyYAML`），缺少时明确报错且不写配置。

默认检查原有四个宿主，另加配置中已启用原生入口的 Pi 和 Antigravity。未配置目录的 DSH 可能跳过。`--check` 输出 `configured/missing/drift/disabled/remote`。`configured` 仅表示配置匹配。检查到显式停用或同名远程连接时，安装与检查都返回 1，并保留对应条目。删除仍需显式 `--uninstall`。检查到多处同名 DSH 入口时拒绝自动合并。Codex 仅改父表启动字段，解析后对比其余设置，无法保留时拒绝写入。Codex 写 `~/.codex/config.toml` 的 `[mcp_servers.sodus]`，Claude 写 `~/.claude.json` 的 `mcpServers.sodus`，DSH 写 `$DSH_HOME/cordis.patch.yml` 的 insert 项；启动命令为当前 Python 解释器的绝对路径（Windows 优先用同目录的 `pythonw.exe`），参数为 `["-m", "sodus", "mcp"]`。请先安装本项目（`python -m pip install -e .`），再重启宿主。

## 接进 Claude Code

项目根目录的 `.mcp.json`：

```json
{
  "mcpServers": {
    "sodus": {
      "type": "stdio",
      "command": "A:\\Anaconda\\python.exe",
      "args": ["-m", "sodus", "mcp"],
      "env": {
        "PYTHONPATH": "A:\\VScode\\Code\\Projects\\sodus"
      }
    }
  }
}
```

用 `pip install -e .` 装过的话，`command` 可以直接写 `sodus`、`args` 写 `["mcp"]`，
`PYTHONPATH` 也可以省掉。GUI 客户端的 PATH 往往和终端不同，文档里用绝对路径更稳。

## 接进 DSH

在 `A:\dsh\home\cordis.patch.yml` 里追加（注意必须是 `insert:` 数组，否则会被当成
"修改一个不存在的条目"而静默跳过）：

```yaml
- insert:
    - name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: sodus
        transport: stdio
        command: 'A:\Anaconda\python.exe'
        args: ['-m', 'sodus', 'mcp']
        env:
          PYTHONPATH: 'A:\VScode\Code\Projects\sodus'
        toolCallTimeoutMs: 600000
```

重启 DSH 后工具会以 `mcp__sodus__sodus_task_create` 这样的名字出现。
`toolCallTimeoutMs` 要覆盖 `wait=true` 的等待时间；DSH 启动子进程时会清掉
`*_KEY` / `*_TOKEN` / `*_SECRET` 环境变量，但 Sodus 不需要任何密钥。

## 手动验证

```powershell
@'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"probe","version":"0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"sodus_cost_today","arguments":{}}}
'@ | python -m sodus mcp
```

stdout 会是三行 JSON（通知没有回复）；stderr 会有 `sodus mcp: ready ...`。

## 边界

- 0.7 已修复旧版双所有者问题：所有工具依赖 daemon（`sodus up`），MCP 退出不会中断 daemon 拥有的 run。
- stdio 是本地子进程协议，没有鉴权；不要把它包成网络端口暴露出去。
- `cwd` 必须是已存在的目录，不会替你创建。
- 工具提供查询、问答和建任务/起 run；**合入/丢弃提案仍然只在 CLI**（`sodus merge` /
  `sodus reject`），避免让模型自己批准自己的改动。


## Ask 与递归保护

`sodus_ask` 设置 `origin=mcp`，将进程 `SODUS_DEPTH`（默认 0）作为
`X-Sodus-Depth` 转发；使用 CLI 同一 localhost 地址与 Bearer token。
`SODUS_ROLE=worker` 或 `SODUS_DEPTH>=1` 时，`sodus_ask`、`sodus_ask`、
`sodus_run`、`sodus_task_create`、`sodus_task_revise` 在进程内返回 `isError=true`、`recursion_denied`，
不会创建任务或发送 HTTP。状态查询仍可使用；不提供会话推送或写回。
HTTP 仍兜底拒绝 depth>=1；直接 HTTP 故意省略深度头的 worker 是已知限制。

`sodus status` 的 `asks active` 行统计当前 workspace 未过期（24 小时 TTL）的 asks：
open=queued，running=running+stalled，done=answered+promoted，failed=failed。
它调用鉴权的 `GET /asks?workspace=<workspace_id>`；省略 workspace 则用 daemon 的 workspace，
响应只含 id/status/created_at/expires_at，按创建时间倒序，不含问题或答案。
ask 运行归 daemon 所有，MCP 退出后仍可按 id 轮询；所有 MCP run 工具也由同一 daemon 执行。


Memory review uses local CLI (`sodus debug memory candidates`, `candidate-adopt <id>`, `candidate-reject <id>`) or HTTP `GET /memory/candidates` and
`POST /memory/candidates/{id}` with `{action, version, text?}`. Actions are
`adopt`, `reject`, `edit`, `retire`; stale versions return 409. There is no new MCP
review tool. Historical memory rollback is local CLI: `sodus memory rollback --to V`.


## opencode 与多终端并发

`sodus mcp install --host opencode` 合并写入 `~/.config/opencode/opencode.json` 的 `mcp.sodus`：
`{"type":"local","command":["<当前 Python 绝对路径>","-m","sodus","mcp"],"enabled":true}`。
路径优先级为 `--opencode-config` > `OPENCODE_CONFIG` > `XDG_CONFIG_HOME/opencode/opencode.json` > 默认路径。
保留 provider 与其它 MCP 条目；配置损坏时拒绝写入，修改前备份并原子替换。默认安装/检查包含 opencode；支持 `--check`、`--uninstall` 和 `--dry-run`，不输出 provider 密钥。

Claude Code、Codex、opencode、DSH 四端各自启动的 MCP bridge 都只是 HTTP 客户端，连接同一配置 home 下的单实例、多线程 daemon。
不同 cwd 的 run 可并行，同一 cwd 的写锁将写任务串行；SQLite WAL 支持并发读取，但数据库仍是单写者。
每个新 run 启动时检查当日模型族软上限；正在执行的 run 不会被终止。
这是已记账花费的软门禁，并非成本预留：并发启动或尚未回写的成本可能超过上限，relay 余额才是真正硬约束。

## 模型族软预算

在配置中显式设置（金额为 CNY）：

```json
{"budget":{"soft_families":{"claude":100,"gpt":80,"other":80}}}
```

每族缺省或 `0` 表示关闭；不自动开启日硬上限。模型优先取 run.model，再取 usage_json.attempts[0].model；
claude/opus/sonnet/haiku 归 Claude，gpt 前缀或包含 gpt-/o1/o3/o4/o5/codex 归 GPT，其它归 other。
无模型时按 route（缺失时 agent）兜底：opus/claude/sonnet 归 Claude，sol/codex/terra 归 GPT。
今日按本地午夜统计，仅计 CNY；无币种成本沿用旧预算规则视为 CNY，无成本不估算，USD 不折算。
某族达到上限后拒绝该族新 run，`--allow-expensive` 可一次性豁免族软门禁和旧 expensive 门禁。
旧 `budget.daily_cny` / `budget.soft_cny` 仍兼容；显式日硬上限不能用该参数豁免。

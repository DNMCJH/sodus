# Sodus MCP

`sodus mcp` 在标准输入输出上传输逐行 JSON-RPC，工具请求转给本机 HTTP 服务。需要可用的后台。长连接可能仍持有旧的工具说明，先查询当前连接的 `tools/list`。

| 需求 | 入口 |
|---|---|
| 接手项目 | `sodus_context` 传可选 `project`、`cwd` 或 `all=true`。默认 14 天，`days=0` 查看历史覆盖 |
| 找回会话 | `sodus_work` 传 `project` 及标题片段 `query` 或会话键 `session`，按 `inspect` 查询证据 |
| 检查更新 | 先查 `sodus_context` 的 `client.changed_inputs` 和缺失工具。老连接查 `runtime.compatibility`。未取得字段证据时只用当前会话明确支持的参数。 |
| 核对事实 | `sodus_task_context` 传 `task_id`。结果以最新工作执行为主，审查独立列出 |
| 确认能力与费用 | `sodus_capabilities`、`sodus_dispatch_preview`、`sodus_cost_today` |
| 保存与修订 | `sodus_task_create`、`sodus_task_revise`。修订需要当前版本和唯一请求号 |
| 提交和查询 | `sodus_run`、`sodus_run_status`、`sodus_queue`。等待超时并不代表任务已停止 |
| 已批准计划 | `sodus_plan` 默认仅查状态。预览、执行和恢复使用对应 action |
| 非阻塞问题 | `sodus_ask` 和 `sodus_ask_status`。发起问答会使用执行通道 |
| 项目交接 | `sodus_handoff_show`、`sodus_handoff_list`、`sodus_handoff_check`、`sodus_handoff_decisions` |
| 记忆及提案 | `sodus_memory_candidates`、`sodus_memory_remember`、`sodus_proposals`。写入记忆前核实用户授权 |

对旧连接缺失的新入口先用对应 CLI 读回。当前桥接进程和服务端目录不一致时，先刷新 MCP，再执行依赖新参数的操作。所有真实派工以当前工具声明和授权范围为准。

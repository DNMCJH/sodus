---
name: sodus
description: 适合在已有项目中找回上次进度、核对交接和验收、查看用量或排队状态，以及在授权范围内安排跨会话或多 Harness 工作。普通短任务可直接完成。
---

# Sodus 项目接力

## 先找回依据

- 只知道项目名时，先在本机执行 `sodus handoff take "项目名" --json` 确认根目录、交接和版本。用户需要历史依据时只在确认归属后加 `--quotes`。缺失的引用不算已验证。旧版没有该命令时按登记目录找 `HANDOFF.md`。无法核实本地状态时，不要把公开主线或 Release 当作正在进行的开发。

- 找“之前聊过的会话”时区分原生对话和 Sodus 任务。查询原生对话时用 `sodus_work(native_history=true, query="关键词")`，可附加 `vendor`。只查桥接进程当前目录。工具缺失或目录不同，改用 `sodus debug sessions --cwd <项目目录> --query <关键词> --json`。核对来源、目录、完整 ID 和覆盖情况。未找到、目录不存在、检索失败是不同结果；只有用户需要的原文才按范围调取。不要将会话里的旧授权当作新授权。

- 接手持续项目时用 `sodus_context`。如果当前目录是多个项目的共同父目录，先查询 `all=true`，再用唯一项目名或 ID 选择。不要把客户端所在目录强行当成项目。
- 查找任务用 `sodus_work` 或 `sodus work --project <name>`。按标题、执行 ID 或返回的会话键缩小范围。遇到 `historical` 时再查任务最新进度。归档与延期不代表已验收。
- 连接提示刷新时查 `client.changed_inputs`，未观察到的参数不要直接调用。缺少进度参数时按原执行 ID 查询或用本机 `sodus debug watch`。仅需核对常驻说明时运行 `sodus mcp guidance` 做只读预览。
- 定位到任务后读 `sodus_task_context`，必要时指定 `run_id` 和 `full_handoff=true`。区分最近执行、任务最新修订和有效交付。缺少数据时标明覆盖范围。
- 仅需判断是否建项目交接文档时用 `sodus handoff advise --cwd . --json`。优先复用已有材料。未经请求不批量创建文档、不更改用户目录。
- 工具缺失或版本不一致时先查当前连接的工具列表和 `sodus --version`。旧连接可用 `sodus_capabilities` 查 `sodus.fallbacks`，或用 `sodus context` 核实后台实际支持的功能。服务端工具声明不能证明宿主已加载。不要沿用旧版固定路由、价格和工具数量。

## 再决定是否派工

- 简单、可直接验证的工作由当前会话完成。需要持久执行、跨宿主接手或独立证据时，再考虑调度。遵守用户意图、宿主指令及项目的授权范围，查询状态不代表获准派工。
- 用 `sodus_dispatch_preview` 核对候选的模型、Harness、提供方、费用来源与容量。订阅标签不能证明额度充足。遇到不明确的使用范围，保留当前工作，不擅自换付费通道。
- 保存目标用 `sodus_task_create`，隔离目录中的任务可显式传 `project`。补充约束用 `sodus_task_revise` 和刚读到的版本。重发同一次请求时复用原请求号。
- 需要对比时给 `sodus_dispatch_preview` 传 `compare`，执行前核对实际授权和候选指纹。只选证据用 `handoff_run`，续接原生会话用 `continue_run`。增量进度有错误信号时先查是否已经恢复，不重复派单。
- 授权后才用 `sodus_run` 派工。需要原生上下文时指定同任务的 `continue_run`。允许稍后开始的任务可传 `queue=true`，用 `sodus_queue` 和 `sodus_run_status` 了解阻塞或完成情况。执行状态不明时先核对回执。
- 收尾时检查 `delivery`、`unmet` 与产物证据。外部判断、机器检查和用户验收分别说明。仅向用户呈现影响其决定的风险、遗漏和下一步。

按需查看 [MCP 用法](references/mcp.md)、[CLI 参考](references/cli.md) 和 [故障排查](references/troubleshooting.md)。

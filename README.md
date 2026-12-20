# Sodus

> 名字来自拉丁语 nodus（结、节点）。0.9.0 起包名、CLI、仓库目录、默认状态目录统一叫 sodus（~/.sodus）；旧的 nodus 只作为迁移来源保留，用 sodus migrate-home --apply 把 ~/.nodus 复制过来。
> 2026-10-21 之前它叫 wb/workbench，更早的状态目录会在首次运行时自动迁移。迁移步骤见 docs/sodus-migration.md。

本地多 agent 任务编排器。不重写 agent loop，把 Claude Code / Codex / DSH / MiniMax 当 worker 驱动，
自己只管任务、会话、产物、交接和审计。产品原则见 [docs/vision.md](docs/vision.md)。

## Windows 安装

从 [GitHub Releases](https://github.com/DNMCJH/sodus/releases) 选择有 `Sodus-<版本>-windows-x64-setup.exe` 和同名 `.sha256` 文件的版本。没有这些附件的旧版本尚未提供 Windows 安装程序。校验、首次连接和卸载见 [Windows 安装说明](docs/windows.md)。

## 本地开发版 0.23.0.dev0

首次接入时，先在项目目录运行 `sodus setup --host codex`，确认预览后按提示连接。没有执行记录的新任务也能从创建目录找回。运行 `sodus work`，或在已经连接的工具里问“这个项目上次做到哪里？”。查看 [安装和接入说明](docs/windows.md)。

先运行 `sodus setup`。它检查本机工具、连接配置和默认分工，不发起模型请求。新装环境没有预选中转、模型或规划者。你的工具可以先接入 Sodus 查询任务，需要委派时再选择通道。详见 [首次接入和权限](docs/cli.md#首次接入和权限)。

新增进程启动保护、回执不确定时停止重发、可暂停的受限长期计划和工作区消息列表。已有个人配置不会自动启用 L3。详见 [长任务与恢复](docs/cli.md#022-长任务与恢复)。

用 `sodus debug dispatch <route> ... --compare "任务"` 对比路由选择，用 `sodus stats delivery <task-id>` 核对交付指纹、验收和重试费用。新版还支持选择具体交接材料、在授权范围内排队和并行执行已批准的只读快照节点。详见 [0.21 调度和交付](docs/cli.md#021-调度和交付)。

新旧连接的工具数量相同时，参数仍可能不同。用 `sodus_context` 查看 `client.changed_inputs`。本机执行 `sodus mcp guidance` 可预览宿主说明和旧规则冲突，默认不写文件。参见[宿主说明与兼容检查](docs/mcp.md#宿主说明与兼容检查)。

用 `sodus show task-…` 查看新运行的阶段耗时。增量观察用 `sodus_run_status` 的 `after` 与 `wait_ms` 参数。参见[耗时口径与复测](docs/cli.md#耗时口径与复测)和[等待与风险信号](docs/mcp.md#等待和提前发现问题)。

从[架构与代码导航](docs/architecture.md#从用户动作找到代码)了解项目。旧会话没有新版工具时，可调用已有的 `sodus_capabilities` 查看响应端版本和只读 CLI 入口。用 `sodus context` 查看执行、规划与评审路由的选择依据。配置检查会保留已停用的连接，详见 [MCP 接入](docs/mcp.md)。

用 `sodus work --project example` 从项目找回任务、会话和下一步。用 `--query` 筛选标题，按输出的 `sodus show` 命令核对证据。只想让已经处理过的工作退出日常列表时，用 `sodus work <task-id> --archive --reason "已在外部核对"` 预览，再按回执操作。归档可恢复，遇到新执行或证据变化会重新显示。详见[找回与收尾](docs/cli.md#找回与收尾)。

用 `sodus context` 或 MCP 的 `sodus_context` 接手项目。默认查看最近 14 天的 Sodus 工作、执行与验收记录缺口、用量和交接建议。用 `sodus context --all` 检查归属覆盖范围。仅需评估是否需要交接时，运行 `sodus handoff advise --cwd . --json`，不会自动建交接文件。详情见 [项目上下文与归属](docs/cli.md#项目上下文与归属)。

计划评审已移除固定的 sol 中转路由。优先使用显式指定的评审入口，再依次读取 `routing.plan_review`、显式配置的 `routing.planner` 或 `routing.default`。未配置时需要选择具体入口。新会话可以使用同一模型家族，不能由此证明异源复核。

**自动调度如何使用事实评测**　查证文献、核实出处等任务会独立比较准确率和答错倾向。项目测试通过率只用于工程表现。运行 `sodus route-for "核实论文出处" --json` 可在 `recommend.scoring` 查看判断依据。指定的执行路由不会被自动换掉。新模型需先作为可用路由接入，榜单不会创建账户、添加付费通道或运行模型。

- 默认离线。可让本地评测程序在 Sodus 数据目录原子更新 `factual-checks.json`。每批使用同一题集、同一判分规则，`tested_at` 为 Unix 秒。每行至少 30 题，其中至少 5 题未答对。需要至少两个匹配的模型和档位组合才能比较。下例为格式示例，非实测。

  ```json
  {"suite":"example-v1","tested_at":0,"results":[
    {"model":"model-a","effort":"high","correct":80,"wrong":5,"abstained":15},
    {"model":"model-b","effort":"high","correct":85,"wrong":10,"abstained":5}
  ]}
  ```

- 可选的 [Artificial Analysis API](https://artificialanalysis.ai/data-api/docs/reference) 需要能读取分项的 Pro+ 权限。仅当后台环境设置 `SODUS_AA_API_KEY` 时才自动更新。启动时和每 6 小时检查缓存，成功后 24 小时内不再请求。仅获取列表，不发送任务或配置。接口失败保留上次有效快照。两种来源都在 14 天后失效，本地样本足够时优先使用，跨来源不混排。
- 模型 ID 与推理档位都要匹配。未指定档位时仅接受本地 `default` 或明确的非推理模型。条件幻觉率为答错数除以答错与弃答之和。比较指标为正确率减去全题答错率，每条路线相对候选均值的加减分上限为 0.06。缺数据不调分。工作区已验收的执行记录继续随任务更新，换模型后排除旧型号的运行记录。

任务可以用 `sodus run <task-id> --queue --request-id <id> --route <route> --cwd .` 交给后台排队。用 `sodus debug queue` 查看阻塞原因和资源占用，`sodus debug queue --cancel <run-id>` 只取消未开始的任务。可以按总量、Harness、提供方或共享账号组限制并发。默认保持直接启动语义。升级前先停止旧服务并备份数据库，本版使用 SQLite v13。详见 [排队与恢复](docs/cli.md#排队与恢复)。

新增 Pi 与 Antigravity CLI 两种原生入口。用 `sodus mcp install --host pi,agy` 可以让它们访问 Sodus。反向派工需单独选定型号，未选时 `native-pi` 和 `native-agy` 不接单。详见 [Pi 与 Antigravity](docs/cli.md#pi-与-antigravity)。

本轮优先推进同一台机器上的跨 Harness 调度。先用 `sodus debug dispatch native-codex dsh` 预览可用入口、费用来源和排除理由。没有候选符合条件时停止。多节点任务可用 `sodus plan schedule <id> --route native-codex --assign check=dsh` 预览。**0.15 起显式 --route 覆盖节点 route_hint**，单独的节点分配优先于整份计划。旧版把 --route 当作备用值。详见 [调度与恢复](docs/cli.md#调度与恢复)。

用 `sodus debug capabilities` 检查 CLI、配置来源和可用的续接方式。默认保留现有通道。若想使用已经登录的个人 Harness，在 `~/.sodus/config.json` 中合并 `{"harnesses":{"codex":{"native":true}}}`，再用 `sodus debug capabilities --route native-codex` 只读确认。仅显式选择原生路由时使用该入口。配置方法见 [Harness 接入](docs/cli.md#harness-接入)。

保存目标、追加修订或读取交接均无需启动模型。

```powershell
$id = sodus task "保留旧数据，下一步重放归档样例" --title "兼容性修复" --accept "python -m pytest -q" --request-id archive-01
sodus show $id
sodus debug revise $id "同时保留原文件名" --expected-revision 0 --request-id archive-02
sodus show $id --full-handoff
```

在另一个已连接客户端调用 `sodus_task_context` 并传入同一个 `task_id` 即可。查看 `delivery`、`unmet` 和 `next_actions`，不要将进程结束理解成验收通过。普通交接没有自动复制原始聊天或未提交文件。接口与边界见 [交接与重放](docs/cli.md#交接与重放) 及 [MCP](docs/mcp.md)。

**升级注意**　旧版 MCP 在未指明路由时使用 Claude。新版采用服务的 `routing.default`，依赖旧行为的调用方请显式传 `route=claude`。检查当前服务版本、实际通道和费用设置后再派工。0.14 新增功能需要对应版本的服务。首次连接数据库会把旧记录升级为修订 0。不要让新旧版本共用一个正在写入的数据目录。

## 快速开始

已安装 Windows 版可直接打开 Sodus。开发者可在源码根目录运行 `python -m pip install -e .`。先检查工具和进度，无须提供模型密钥。

```powershell
sodus setup
sodus up
sodus context --all
```

选择你正在使用的工具，预览接入后用 `sodus setup --host codex --check` 核对本机连接程序。Sodus 使用本机独立进程，命令窗口退出后服务仍可运行。需要停止时先处理进行中的工作，再运行 `sodus down`。

重启时先核对所有者、仍存活的工作进程和目录锁。失联且确认退出的执行会保留已有文件。无法判断写入是否完成时停止重放。

## 命令

| 命令 | 作用 |
|---|---|
| `sodus topology` | agents / providers / routes 一屏看完 |
| `sodus agents` | 各 CLI 是否装了 |
| `sodus providers list\|show\|probe\|add\|rm` | 端点：地址、凭据、单价、探活 |
| `sodus routes list\|show\|set\|rm` | 路由组：一个 CLI + 有序回退链 |
| `sodus profiles list\|show\|use\|new\|rm` | 配置快照：切一套环境 |
| `sodus doctor` | 自检：目录、token、数据库、路由、会话、密钥、磁盘 |
| `sodus mcp` | MCP server over stdio（接 Claude Code / DSH，见 [docs/mcp.md](docs/mcp.md)） |
| `sodus migrate-home` | 把 `~/.sodus` 复制到 `~/.sodus` 并校验；默认 dry-run，`--apply` 才落地 |
| `sodus --version` | 版本 |
| `sodus task "goal" --accept "..."` | 建任务，返回 task-id |
| `sodus sessions [--vendor] [--query] [--source]` | 三家会话 + Sodus run，一张表 |
| `sodus session <id>` | 统一格式的对话记录 |
| `sodus brief <id> --task "..."` | 生成跨会话交接文件 |
| `sodus resume <id> --note "..."` | 接续一个会话（任何厂商） |
| `sodus branch <id> [--note]` | 从这段历史分叉/播种一个新会话 |
| `sodus run <task> --route NAME [--profile NAME] [--model M] [--wait SECONDS] [--no-verify] [--propose] --cwd PATH` | 起一次执行并跟踪（改过文件会自动跑测试；`--propose` 在独立 worktree 里干） |
| `sodus proposals [--all]` | 未合并的提案 |
| `sodus proposal <id>` | 看一份提案和它的 patch |
| `sodus merge <id>` | 合入主树（主树写锁） |
| `sodus reject <id>` | 丢弃提案和 worktree |
| `sodus watch <run>` | 跟踪已有 run |
| `sodus runs [--task ID]` | 列执行，带 route / provider / `verify=` 标记 |
| `sodus locks` | 哪些工作目录正被占用、被谁 |
| `sodus unlock <cwd>` | 强制释放一个目录（正常情况用不到） |
| `sodus show <run>` | 看 run 的原始记录 |
| `sodus handoff <run>` | 看这次生成的交接单 |
| `sodus stop <run>` | 杀掉进程树 |
| `sodus reconcile [--stale 900]` | 把进程已死却还停在 running 的 run 标成 failed |
| `sodus route <task>` | Jev 选 agent + effort（和上面的 `routes` 是两件事） |
| `sodus triage <run>` | Jev 给执行打分 |
| `sodus decisions [--last N]` | 看历史决策 |
| `sodus usage [--days N]` | 按 route 汇总 token 与花费，标出花费来源和回退次数 |
| `sodus cost` | 标定过的每 token 单价，以及标定 vs 账单的漂移 |
| `sodus probe` | 探活各 provider（免费） |
| `sodus status` | 探活结果 + 今日用量 |
| `sodus verify --cwd DIR [--command "pytest -q"]` | 跑测试，返回 exit code（不花 token） |
| `sodus tdd <task> --cwd DIR [--review]` | 红→绿 TDD；`--review` 追加交叉审查（跑在 daemon 里） |
| `sodus review <run> [--by codex] [--scope task\|run] [--dry-run]` | 换一家审改动，落结构化 findings；有问题返回 exit 2（跑在 daemon 里） |
| `sodus fix <run> [--by dsh] [--rounds 2] [--review-first]` | 审查→修→验证→复审，收敛才 exit 0（跑在 daemon 里） |
| `sodus pipelines [--status S]` | 谁在跑、跑完没有 |
| `sodus report <task-id\|run-id> [--print]` | 生成任务报告到 `tasks/<id>/report.md` |

`--agent` 仍然可用，是 `--route` 的旧名字。

## 结构

```
sodus.py                 入口，等价于 python -m sodus
sodus/cli/               argparse + 每个命令一个 handler
  client.py              HTTP 客户端（唯一知道 daemon 地址的地方）
sodus/config.py          路径、token、secrets、用户配置、旧目录迁移
sodus/providers.py       端点：地址、凭据、单价、计量口径（数据，可被 JSON 覆盖）
sodus/agents.py          CLI：可执行、参数方言、流格式、能说哪种协议
sodus/routes.py          路由组：一个 CLI + 有序 provider 回退链
sodus/profiles.py        配置快照：按 profile × agent × provider 物化配置目录
sodus/db.py              SQLite，所有读按 workspace 过滤
sodus/adapters.py        各家 JSONL → 统一事件
sodus/runner.py          起进程、读流、落事件、尝试循环与回退、生成交接单
sodus/verify.py          检测测试器、跑测试、把 red/green 落成证据
sodus/tdd.py             写测试 → 红 → 实现 → 绿 →（可选）审查
sodus/review.py          跨 agent 审查，结构化 findings
sodus/fix.py             审查 finding → 换一家修 → 验证 → 复审
sodus/report.py          任务报告
sodus/meter.py           计费表：run 前后读端点的账，求差
sodus/propose.py         提案：worktree / 提交 / patch / 合并 / 丢弃
sodus/jobs.py            daemon 作业：tdd/review/fix 跑在 daemon 里而不是终端里
sodus/decision.py        Jev 路由与分诊
sodus/telemetry.py       探活、用量、余额
sodus/sessions/          会话层：三家存储的读取 + 接续/分支的统一入口
  dsh.py                 zstd JSONL
  claude.py              projects/<cwd>/<uuid>.jsonl
  codex.py               sessions/YYYY/MM/DD/rollout-*.jsonl
sodus/server.py          HTTP + SSE，默认 127.0.0.1:4199
sodus/mcp.py             MCP over stdio（JSON-RPC 2.0，换行分帧）
openapi.yaml             HTTP API 契约（OpenAPI 3.1；daemon 也经 GET /openapi.yaml 直接给）
tests/                   自己的一套 pytest（195 条）
```

架构决策（为什么代码这样分层、安全边界在哪）见 [docs/architecture.md](docs/architecture.md)。

状态默认放 `%USERPROFILE%\.sodus\`：

```
providers.json                端点的覆盖项（只存和内置不同的部分）
routes.json                   路由组的覆盖项
profiles/<name>/profile.json  这个 profile 默认用哪条 route / 哪个 model / 哪个 effort
profiles/<name>/<agent>.json  手改的 agent 设置（modelSettings、sandbox、trust_level）
profiles/<name>/<agent>/<provider>/   实际给 CLI 的配置目录（由上面两者生成）
runs/<run-id>/raw-1.jsonl     第 1 次尝试的原始流（回退时会有 raw-2.jsonl）
runs/<run-id>/prompt.md       实际发给 agent 的上下文
runs/<run-id>/final.md        最终回复
runs/<run-id>/handoff.md      交接单
runs/<run-id>/verify-red.txt  red 阶段完整测试输出
runs/<run-id>/verify-green.txt
runs/<run-id>/review.json     结构化 findings
runs/<run-id>/review.md       人读版审查
runs/<run-id>/context.md      审查者看到的证据（可复查）
tasks/<task-id>/report.md     任务报告
backup/agents-<时间>/         升级前的 settings.json / config.toml 原件
sodus.sqlite3                 全部状态
```

## 三层：CLI / 端点 / 路由组

### 0.6 入口与记忆

`/ask` 可异步提问并轮询回答；通过人工验收后再 promote 为任务。MCP 提供 `sodus_ask` 与 `sodus_ask_status`。

```powershell
sodus debug memory-stats --json
sodus memory dream --dry-run
sodus memory dream --now
sodus memory reindex
sodus memory rollback --to 1
```

记忆操作围绕 episode、候选与 `AGENTS.md` marker 展开；rollback 使用显式版本号。

### 0.7 多宿主与 planner

- MCP 所有工具改由 daemon HTTP 执行（daemon 是唯一 run 所有者）；`sodus mcp install --host codex|claude|dsh` 一键写配置，`--check` / `--uninstall` 可查可撤。
- 新增只读 `GET /state`（面板/宠物/脚本用），看板展示层从 `server.py` 拆到 `sodus/board.py`。
- planner：`sodus plan new/review/approve` 与 `POST /plan`；`plan.json` v1 先过机械校验（base_sha、路径存在、DAG 无环、每节点有验收），规划和评审使用各自选定的入口，执行前需要人工批准。

```powershell
sodus mcp install --check
sodus plan new "目标" --cwd PATH --wait
```

0.7.1 修了启用前的单实例、auto-recover、Host 校验与 verify 误判等阻塞；无人值守前的 worker 沙箱/批准身份隔离仍在 0.7.2。

以前这三件事糊在一个对象里，叫 `AgentSpec`。结果 `minimax` 既是 agent 又是端点，
加一个后端要改 `argv()` 的 if/elif 链，`Pricing` 挂在 agent 上，failover 无处安放——因为"端点"根本不是个东西。

现在拆开：

```
provider  打给谁：地址、凭据、协议（anthropic/openai/deepseek）、单价、计量口径
agent     用什么跑：可执行文件、参数方言、流格式、能不能续会话
route     怎么配：一个 agent + 一串 provider，顺序就是回退顺序
profile   哪套环境：一个目录，装 agent 的本地配置，可切换、可复制、可回滚
```

同一个中转的两个协议入口是两个 provider（`relay` / `relay-openai`），共用一把 key。
这不是重复，是事实：它们确实共用凭据，而那值得被看得见。

```powershell
sodus topology                  # 一屏
sodus providers probe           # 四个端点各打一次模型列表，不花 token
sodus routes set cheap --agent claude --providers minimax
sodus run <task> --route cheap
sodus profiles new work --from default
sodus profiles use work
```

`providers.json` / `routes.json` 里**只存和内置不同的部分**。所以升级不会把你手上的默认值冻住。

### 回退只在"什么都没做"的时候发生

一条 route 上第一个端点失败，会换下一个——但**只有一个条件全部成立才换**：

1. 这次尝试**没有产生任何 tool_call**；
2. 失败信息像上游问题（401/403/429/5xx/连接/超时/限流），或者进程一个字都没输出就非零退出；
3. 后面还有 provider。

第一条压倒一切。跑到一半断线的 worker 不算上游故障——换个端点重跑会把同样的改动做第二遍，
那正是回退链最不该引入的故障模式。这条规则有独立测试（真起子进程，不是 mock）。

回退不是静默的：CLI 会打印 `!! relay-dead failed before doing anything (...) → retrying on minimax`，
交接单里写 `回退：relay-dead → minimax`，`sodus runs` 显示最终 provider，`sodus usage` 数回退次数。

实测一次（`run-90c6a47c9bae`）：第一段指向死端口，Claude Code 自己重试到放弃并打出
`Connection refused (ECONNREFUSED)`，Sodus 判定无副作用、换到 minimax，任务完成，花费 ¥0.013476。
代价是**慢**：CLI 自己的重试预算先耗掉了，整轮 187 秒。回退救的是结果，不是时间。


## 一个目录只能有一个写者

两个 run 同时改一棵树，是这套东西最容易造成的真实损失：后一个的编辑盖在前一个的半成品上，
两份交接单描述的都是一个从未存在过的状态。所以 run 建行的时候同时在 `write_lock` 表里插一行，
用**部分唯一索引**顶住——第二个 INSERT 直接失败，而不是两个 worker 悄悄互相覆盖。

```powershell
sodus run $t2 --cwd D:\work\demo
# error: D:\work\demo is already being written by run-10080926f04d (agent=claude, 6s);
#        wait for it, or use a different --cwd
sodus run $t2 --cwd D:\work\demo --wait 300    # 排队而不是报错
sodus locks                                    # 谁占着，占多久
```

行和锁在**同一个事务**里插入。分开插会留下"有锁没有 run"的窗口，另一个进程会合理地判定持有者已死。
锁跟着 run 的生命周期走：完成、失败、被对账判死，三条路径都释放，而且**先释放再写状态**——
这样 `sodus wait` 返回"完成"就意味着这个目录可以立刻给下一次 run 用了（`sodus tdd` 就是紧接着这么干的）。
持有者的 run 已经结束还留着锁，算残骸：`create_run` 会清掉它并重试一次，不需要 `--force`。

已实测：A 跑着的时候 `sodus locks` 显示 `run-10080926f04d claude@minimax 5s`，B 在同目录 exit 1 并报出持有者，
A 完成后 `sodus locks` 回到 `(no directory is locked)`。

## 会话：查询、读取、接续、分支

三家 CLI 各有一套自己的会话存储，Sodus 现在把它们当同一件事处理：

| | claude | codex | dsh |
|---|---|---|---|
| 存储 | `<config>/projects/<cwd>/<uuid>.jsonl` | `sessions/YYYY/MM/DD/rollout-*.jsonl` | `sessions/<cwd>/<id>/session.v4.jsonl.zstd` |
| 接续 | `--resume <id>` | `exec resume <id>` | `--session-id <id>` |
| 分支 | `--resume <id> --fork-session` | `exec fork <id>` | **没有原生 fork**，用 brief 播种 |

```powershell
sodus sessions                      # 三家会话 + Sodus run，一张表
sodus sessions --vendor claude --query 水印
sodus session claude:be6acd2c       # 统一格式，工具调用和系统噪音都滤掉
sodus resume  claude:be6acd2c --note "接着改"      # 同一会话加一轮
sodus branch  claude:be6acd2c --note "另起一条"    # 新会话，原会话不动
```

`vendor:id` 是完整写法；只给 id 或唯一前缀也行，歧义会报错并列出候选。

### 接续往哪里写：按归属决定

`resume` 把会话 id 交给 CLI（`--resume` / `exec resume` / `--session-id`），发出的是**你的 `--note` 原文**
（不走任务模板），追加到**同一个 session id**里。所以它确实会改到那段对话。

哪些对话可以被改，看是谁的：

| 会话归属 | 默认 | 为什么 |
|---|---|---|
| Sodus 的 run 建的（`source=run`） | **原地接续** | 这是我们的记录，没有人在读它 |
| 你自己建的（`source=user`） | **改成从它分叉** | 它就在你自己 CLI 读的存储里；DSH 更直接——GUI 里会多出一轮 |

DSH 只有在执行进程与桌面端指向同一份会话存储时才能直接续接。请先检查 `DSH_HOME` 或原生路由的 `home`。
所以默认不碰你自己的会话，要原地接续得显式 `--in-place`。

```powershell
sodus resume dsh:session-efa2394b --note "..."            # 你自己的 → 分叉
sodus resume dsh:session-efa2394b --note "..." --in-place  # 真的追加进原对话
sodus session dsh:session-efa2394b                        # 看它现在长什么样（含 Sodus 加的轮次）
```

接续时 CLI 会把**将要发送的原文**打出来，再告诉你它会出现在哪里，不用猜。

### 跨厂商：只能读，不能续

会话 id 由写它的那个 CLI 解释，从它自己的存储里查。所以：

| 想做的事 | 能做到吗 |
|---|---|
| dsh 接续 claude 的会话 | **不能**。`--session-id` 只认 dsh 自己写的会话 |
| claude 接续 codex 的会话 | **不能**。`--resume` 只在 `CLAUDE_CONFIG_DIR/projects` 里查 |
| 一个 claude 会话读另一个 claude 会话 | **不能**（CLI 一次只载入一个会话；`--resume` 是切换，不是并行） |
| 把 A 的对话交给 B 接着做 | **能**，但方式是 `--into`：读 A 的历史 → 在 B 上开**新会话**，第一句是交接文档 |

```powershell
sodus branch claude:63ff6726 --into dsh --note "总结这段对话在做什么"
# 跨厂商交接：读 claude 的对话，在 dsh 上开一个新会话。不是接续
```

实测：源会话 7 条消息不变，新会话是 `session-032dce9b…`（dsh），它准确复述了 claude 那段对话
（"先写 wait-b.txt，再补 wait-c.txt，最后 git init 出 feature/wait-d"）。

`--into` 的代价：交接文档是 `brief`，默认取最近 12 轮、上限 4 万字符。**长对话会被截断**，
所以它是"交接"不是"迁移"——真正需要原文的地方，得让对方自己去读路径。



接续和分支都会回到**写这个会话的那个端点**：`--resume` 是在那个 endpoint 的配置目录里查 id 的，
换一个 home 就会变成 "No conversation found"。所以 `resume` 会从会话路径反推出 `profile` 和 `provider`，
用 `--route` 显式覆盖才换端。不是 Sodus 建的会话（比如你 `~/.claude` 里的）只能读，接续会被拒绝并告诉你该用什么命令。

分支有两种质地，`branch` 会明说给的是哪一种：claude/codex 是**真 fork**（新 session id，历史原样搬过去），
dsh 是**播种**（新会话从一份 brief 开始，不是原历史的副本）。

实测（2026-10-21）：
- 接续 `claude:be6acd2c` → run 的 session id 不变，下一轮答出"两个文件均已就位（wait-b.txt = b，wait-c.txt = c）"，是同一段历史
- 分支 `claude:be6acd2c` → 新 session `63ff6726`，原会话消息数不变
- 接续 codex / 播种 dsh 各一次真任务，均 exit 0

## 并行：提案与合并

写锁解决"两个 agent 改同一棵树互相覆盖"，代价是**不能并行**。提案把这两半补齐：

```
branch   每个 run 一个真实 git worktree，分支 sodus/<run-id>
commit   run 结束时在 worktree 里提交
PR       proposal 行 + 一个可以读的 patch 文件
merge    在主树的写锁下把分支合进去
```

关键是 worktree 路径就是另一个 cwd——**现有的写锁立刻从"保护主树"变成"保护这条分支"**，
于是并行不需要放宽任何规则，而"拿主树的锁"这件事本身就成了 merge 的语义。

```powershell
sodus run $t --cwd D:\repo --propose      # 在独立 worktree 里干活
sodus proposals                           # 谁在提案、改了多少
sodus proposal prop-7fd1353f16cc          # 看 patch，不用打开文件
sodus merge prop-7fd1353f16cc             # 合入主树，删分支和 worktree
sodus reject prop-7fd1353f16cc            # 丢弃
```

实测（同一个仓库、两个任务同时跑）：

```
[completed] run-ebe16bd18f5e  ¥0.020291
[completed] run-30bf7dd3115c  ¥0.016180
elapsed: 26s                    ← 没有串行
主树：README.md                  ← 一个文件都没漏进去
proposals: 2 open

merge 两次之后：
主树：alpha.txt  beta.txt  README.md
git log: Merge branch 'sodus/run-...' ×2
branches: 只剩 main      worktrees: 只剩主树
```

边界：

- **需要 git**。没有 git 的目录没法便宜地隔离和合并，`--propose` 会明确拒绝，而不是偷偷串行。
- 冲突不会自动解决：`git merge` 失败就 abort，提案保持 open，主树一个字节都不动。
- 合并期间主树被别的 run 占着，merge 会把锁冲突说清楚。
- 空提案（run 没改任何东西）不进列表，worktree 直接删掉——否则列表会被噪音训练成没人看。

## 交接模型

跨 agent 传的是文件，不是对话。每次 run 的上下文 =
任务目标 + 验收标准 + 本次指令 + 上一次的 `handoff.md`。

交接单由 runner 确定性生成（不调模型）：目标、验收、本次结论、改动文件、错误、未决，外加一行 **验证**。

那一行的三种取值和 `sodus runs` 的 `verify=` 对齐：

| 标记 | 含义 |
|---|---|
| `ok` | 这个 run 上跑过测试并绿了 |
| `red` | 跑过，但红着 |
| `none` | 一次都没跑 —— **`completed` 只代表进程退出码 0** |

为什么要单独一列：2026-10-21 有一次真实事故，派给 dsh 的任务被 Windows 沙箱挡在启动前，
worker 什么都没干、把"被阻断"写进结论、进程照样退出 0，Sodus 记成 `completed`。
状态不会骗人，但它回答的是"进程活下来了吗"，不是"事情做成了吗"。
现在 `none` 会把这句话直接印在交接单和列表里，下一个 agent 和人都不会读错。

例外：审查 run 不注入交接单。审查者读上一轮的结论等于让它给自己找理由，实测会锚定（见下文 review 一节）。

## 受管执行的权限

| CLI | 端点 | 关键参数 | 说明 |
|---|---|---|---|
| claude | 用户选定的服务 | `--permission-mode dontAsk` | 需要另行审批的操作被拒绝。只读时使用计划模式 |
| minimax | minimax | 同 claude | 复用 Claude Code 这个壳，只换后端；差别只在 base URL、模型映射和价目 |
| codex | 用户选定的服务 | `--sandbox workspace-write` | 只读使用 `--sandbox read-only`，启动失败时不自动关闭沙箱 |
| dsh | deepseek | `DEEPSEEK_API_KEY` | DSH 启动子进程会清掉 `*_KEY`，必须在 `secrets.json` 里显式给 |

MiniMax 走的是 Anthropic 兼容端点（`https://api.minimax.cn/anthropic`），所以它和 claude 是同一个
agent（同一份 CLI、同一份 stream-json、同一个 parser），区别只有端点、模型映射和计费——
现在这件事在 `providers.json` 里是明写的，不再靠"另一个 AgentSpec"暗示。

那个 190 秒的坑还在，但结构变了：`~/.claude/settings.json` 的 `env` 块优先级高于进程环境变量。
Sodus 的做法是让生成的 settings.json **永远不含 `env`**，端点全从进程环境注入
（`profiles.materialize` 里有测试盯着这一条）。所以换端点不需要换 `CLAUDE_CONFIG_DIR`，
只需要换 provider——虽然配置目录仍然按 provider 分开，那是为了并发安全，不是为了隔离凭据。

## token 与耗时（2026-10-19 实测，单次 trivial 任务）

| vendor | 隔离配置后 input | 耗时 |
|---|---|---|
| claude | 34k–146k（随 cwd 文件量涨） | 7–30s |
| minimax | 18.5k（trivial 改词）/ 19.5k（修一行 bug，cache_read 97k） | 17s / 41s |
| codex | 20k–62k | 20–70s |
| dsh | 20k–24k（含 DSH 自身 system prompt + 全局 AGENTS.md，未隔离） | 1m18s |

MiniMax 的输入大头是 Claude Code 自己的 system prompt + 工具定义（约 18k），和模型无关。
这张表是 token 和耗时，不是钱——钱见下一节。

## 成本：标定过的 token 单价

**结论：能测出来的单价，比读余额差准，而且不受并发影响。**

成本的来源按可信度排：

| 来源 | 含义 | 并发安全 |
|---|---|---|
| `metered_request` | 网关逐请求读会话日志（dsh） | 是 |
| `calibrated` | **实测出来的每 token 单价**（relay 上的 claude/opus） | 是 |
| `metered` | run 前后读账户余额求差 | **否**：同一时间别的 run 花的钱也会算进来 |
| `list_price` | 公开价目表（minimax） | 是 |
| `reported` | CLI 自己算的账，常常是别家的价格 | 是但不可信 |

### 为什么不用 relay 的价目表

`/api/pricing` 拿得到（`claude-opus-5-5` = model_ratio 2 / completion 5 / cache 0.05），
但把它套进经典比例公式、用两次实测 run 联立，**缓存写系数解出负数**——公式形状不对。

改成能控变量的实验：固定模型、串行跑、每次只改一种 token 形状（输出长度 / 上下文 / 两者），
用账户表读前后差。6 次 run 的最小二乘拟合：

```
残差 RMS 0.1%   单点最大误差 0.3%
per_output       3.6728e-05
per_cache_read   9.6206e-08
per_cache_write  2.9769e-06
per_call         1.0350e-03      （站内余额）
```

留出验证（第七次、不同形状）：预测 0.059893，实测 0.059712，**误差 0.3%**。
之后两次干净核对：单调用 0.2%，多调用（cache_read 78k，超出标定范围）0.8%。

**sonnet 没有发布**：同样的方法拟合出 13.7% 残差和负截距，说明它的数据不支持同一个线性模型
（很可能这个 relay 把 sonnet 路由到多个后端分组）。不发布比发布一个错的强。

### 怎么重测

```powershell
python scripts/calibrate_relay.py --model "claude-opus-5-5[1M]"
# 系数不合格（负值或残差 >5%）时脚本拒绝输出
sodus cost                     # 看当前系数，以及标定 vs 账单的漂移
```

系数写在 `~/.sodus/config.json` 的 `cost_models`，覆盖内置的那一份——relay 调价时改配置，不用改代码。
`meter_observed` 会和标定值一起存在 run 里，用来发现"哪天真调价了"。

## 为什么不要一家一个 CLI

一轮五家就是 15 万 token 起。讨论/评审用裸模型 API，CLI 只用于需要工具的活。

## Jev（可选决策层）

Jev 接在编排层，不接进 worker。原因：决策要可审计、不占 agent 上下文、失败要能降级。

```powershell
# 1) 放 key 和代理
Copy-Item secrets.example.json $env:USERPROFILE\.sodus\secrets.json
# 编辑 secrets.json，填 TYPESAFE_API_KEY

# 2) 检查
A:\Anaconda\python.exe sodus.py jev

# 3) 路由：让 Jev 同时选 agent 和思考档位
A:\Anaconda\python.exe sodus.py route <task-id>
A:\Anaconda\python.exe sodus.py run <task-id> --agent auto
A:\Anaconda\python.exe sodus.py run <task-id> --agent codex --effort high

# 4) 分诊：给一次执行打分，决定你要不要看
A:\Anaconda\python.exe sodus.py triage <run-id>

# 5) 看历史决策，用来校准
A:\Anaconda\python.exe sodus.py decisions --last 10
```

路由的实现：一次请求里问两个 `choice`，`agent` 的 criteria 带上相对成本档和擅长项，
`effort` 的 criteria 是 low/medium/high 的语义。Jev 只输出标签，真正改参数的是 sodus：

| vendor | effort 落地方式 | 备注 |
|---|---|---|
| claude | `--effort <low\|medium\|high\|xhigh\|max>` | CLI 原生支持 |
| codex | `-c model_reasoning_effort="<level>"` | 走 config 覆盖 |
| dsh | 无 per-run 参数 | 由 Harness 配置决定，0.14 会拒绝无法传递的显式参数 |

行为约定：

- 任何失败（没 key、代理不通、451、超时、5xx）返回 `unavailable`，调用方按原逻辑继续。
- 决策只影响“先看哪个/用多深”，不认证完成、不授予权限。
- 每次决策追加到 `%USERPROFILE%\.sodus\decisions.jsonl`，包含 state hash、答案、token 用量和延迟，用来事后判断 Jev 是否真的省了事。
- 默认模型 `jev-latest`；官方 API 不接受 `jev-1.14` 这类版本号（会 400）。
- **成本档是占位值**（claude 3 / codex 2 / dsh 1），不是实测价格。要校准就改 `sodus/decision.py` 里的 `AGENT_PROFILE`，或者等 `decisions.jsonl` 攒够样本后按实际用量重排。
- Jev 自身只有 `jev-latest` 和 `jev-preview` 两个模型，没有思考档位；能调的是下游 agent 的 effort。

## 监控

探活走各家的 `/v1/models`，不花生成 token：
9527 一次约 1s 返回 43 个模型，TypeSafe 约 1s 返回 2 个。结果追加到
`%USERPROFILE%\.sodus\probes.jsonl`。

用量来自 run 表，按 agent 汇总。注意 `in` 是新鲜输入，`cache_read` 是缓存输入，
两者相加才是总的输入上下文；只把 `in` 当账单会严重低估。

Jev 没有余额接口，只能：
- 用 `/v1/models` 做连通性检查；
- 用 `decisions.jsonl` 里的 token 数估算消耗；
- 额度耗尽时接口会返回 401/402，探活会先发现。

坑：9527 会对默认的 Python UA 返回 403，必须显式带 `User-Agent`。

## 验收：verify

`sodus verify` 是唯一不依赖 agent 自述的验收信号。检测顺序：`pyproject.toml`/`pytest.ini`/`tox.ini`/`setup.cfg` → `package.json` 的 `scripts.test` → `Cargo.toml` → `go.mod`；都没有就返回 exit 2。

实测三种路径：

```
PASS  exit=0  3036ms  [pytest] A:\Anaconda\python.exe -m pytest -q
FAIL  exit=1  3384ms  [pytest] ...
no test runner detected in C:\Users\35336\AppData\Local\Temp
```

### run 结束时自动验一次

`completed` 原本只等于"进程退出 0"。现在：**这个 run 确实写了文件、且检测到已知的测试命令**，就在关闭前跑一次，
结果写成 `verify.green|red` 挂在这个 run 上（和 tdd 用的是同一套证据）。

```
· verify: A:\Anaconda\python.exe -m pytest -q (pyproject.toml present)
· verify green: PASS exit=0 (3830ms)
[completed] provider=minimax exit=0 ... 
```

三条边界：

- 没改文件就不跑（纯读的 run 没有可验的东西）。
- 检测不到已知测试命令就不跑。**不猜**——在没人看过的仓库里跑未知测试是这套东西少数能真正破坏工作的行为。
- `sodus run --no-verify` 单次关掉；全局默认在 `config.json` 的 `auto_verify`，或 `SODUS_AUTO_VERIFY=0`。

代价：run 会多花一次测试的时间（上面的例子 3.8 秒），而且这段时间它还是 `running`，写锁也还握着。
测试如果挂住，`SODUS_VERIFY_TIMEOUT`（默认 600 秒）兜底。

## 失败恢复：能自己好的不交给人

进程退出、daemon 重启、网络断掉，这些不是需要人做的决定。`sodus/recover.py` 把失败分成三类：

| 类 | 例子 | 处理 |
|---|---|---|
| transient | owner 进程没了（`orphaned:`）、超时、`ECONNRESET`/`fetch failed`、429、上游 5xx | 自动重试 |
| deterministic | 401/403/400、内容策略、模型不存在、参数错 | 不重试，看板上标"不会自动重试" |
| human | 其余，包括裸的 `exit code 1` | 上"需要你决定" |

重试是**子 run**，不是把失败记录改回 running：`parent_run_id` 指回失败那次，note 是
`auto-retry 1/2`，task / cwd / route / model / session 全部沿用（有 session 就 resume）。
一条链最多 2 次，退避 60s / 300s；orphaned 不用等——它的 owner 已经不在了。
24 小时以前的失败当历史，不复活；`task.budget_json` 的 `max_runs` / `max_cost` 是硬上限。

daemon 启动时，reap orphans 之后立刻跑一轮恢复，之后每 5 分钟一轮（`SODUS_AUTO_RECOVER_INTERVAL`）。
`SODUS_AUTO_RECOVER=0` 全关。已成功的、没失败的、需要人工判断的、超预算的一律不碰。

恢复状态分成三类：**需要人拍板**（human / 重试耗尽 / 超预算 / 红测试 / 提案，可通过 `GET /state` 与 `GET /runs/{id}` 查看结构化证据）、**自动重试中**（记录重试轮次与退避时间）、**不会自动重试**（deterministic，附“修好后再重跑”提示）。旧网页看板与桌宠层已在控制塔重构中退役。

```python
from sodus import recover
recover.auto_retry()   # {"retried": [...], "skipped": [{"class": "deterministic", "reason": "deterministic"}], ...}
```

## TDD 闭环（已验证）

writer 写失败测试 → `verify` 必须红 → impl 实现（禁止改测试）→ `verify` 转绿；失败重试 ≤2 次，带失败输出。测试文件前后做 hash 比对，被改动就标记 suspicious。验收只看 exit code。

每次验证保留独立输出和事件。首份沿用 `runs/<id>/verify-<phase>.txt`，重复验证另取文件名。以每次事件中的实际路径为准。

2026-10-20 用 `%TEMP%\sodus-slug-demo` 实测（一条命令 `sodus tdd task-07b9e79c4e68 --cwd ... --review`）：

```
writer  claude  6 个测试，全部按预期失败
red     exit=1  3517ms
impl    codex   拿到失败输出，实现 slugify
green   exit=0  3201ms
tests_changed  []        测试文件未被修改
review  claude  verdict=accept  critical=0 high=0 low=1
```

墙钟 2m52s，in 89k / out 15k / cache_read 472k，claude 侧 $0.73。

## 审查：review

审查者永远是**另一家** agent（codex 的活给 claude 审，反之亦然），读的是落盘的证据：任务目标、验收标准、artifact 里当前的文件内容（git 仓库里走 `git diff HEAD -- <改动文件>`），不是实现者的自述。上下文有上限（每文件 16k 字符、总 80k），截断会标 `context_truncated`。

结论只有三种 `accept / revise / reject`，findings 必须带文件、行号、证据、建议。**审查不是判决**：它不能把任务从失败改成成功，只能把 `done` 降级为 `needs_review`。exit code 只表达"审查这件事"：0 通过，2 有 `critical` 或未通过，1 没跑成。

负向对照（证明它真能抓到东西）：把已绿的实现换成"只折叠半角空格"的版本，6 条测试仍然全绿，`sodus review run-350c09aeb28b` 直接给出

```
verdict=revise  critical=0 high=1
[HIGH] slugify.py:9  只有半角空格被替换成连字符…\t、\n、\xa0 会原样输出
```

同一轮还暴露了一个设计错误：审查者读到了交接单里上一轮的审查结论，指出"它描述的代码和当前文件不一致"。这说明审查会被上一轮结论锚定，已改成审查 run 不注入 handoff（`include_handoff=False`）。恢复实现后再审，verdict 回到 `accept`。

## 修复回路：fix

`sodus fix <run> --review-first` 把审查结论交回给另一个 agent，修完重新跑测试，再用同一个审查者复审。停止条件只有三个：复审通过、测试变红、轮数用完。fixer 不能自己宣布成功。

2026-10-20 实测（task-07b9e79c4e68 / run-350c09aeb28b，预置"测试 6 passed 但只折叠半角空格"）：

```
review before: revise by claude（HIGH slugify.py:9）
round 1: fix=dsh  verify=PASS  re-review=accept
exit 0
```

dsh 只改了一行：`re.sub(r" +", ...)` → `re.sub(r"\s+", ...)`，测试文件没动，复审 accept。

局限：fix 只认最新一次审查结论。如果审查误报，fixer 会被要求修一个不存在的问题——目前只能靠在 prompt 里要求它说明"不成立"，没有自动驳回。

## 跨会话：读、交接、续跑

DSH 把每个会话存成 `$DSH_HOME/sessions/<project>/<id>/session.v4.jsonl.zstd`，append-only、zstd 压缩。DSH 的 CLI 只负责启动 profile，没有跨会话 API，所以 Sodus 直接读这个存储（只读，不写、不重压、不注入）。

能力边界，全部实测过：

| 想做的事 | 能不能 | 怎么做 |
|---|---|---|
| 读另一个会话的内容 | 能 | `sodus session <id>` / `sodus brief <id> --task ...` |
| 让另一个会话接着干 | 能，有条件 | `sodus resume <id> --note "..."`：走 DSH `--session-id`，必须用该会话记录的工作目录，开的是新 turn |
| 两个会话实时互相问答 | 不能 | DSH web 没有会话间消息通道；只能文件接力，由人或调度器触发 |
| 往正在 GUI 打开的会话里插话 | 不安全 | 同一会话双写会打架；`sodus resume` 默认拒绝 120s 内写过的会话，要 `--force` |

实测：

```
sodus sessions --limit 3
→ session-5711924e… 沐曦训练营课程截止时间查询  user=4

sodus resume 8bb738b6 --force --note "最后确认一次：我让你记的数字是多少？"
→ 7391   （会话是另一个进程建的，这次是 turn 3；Sodus 只负责续一轮）
```

交接文件是机械抽取，不是总结：任务 + 来源会话原话 + 提取到的链接/本地路径，标注「未改写」。目标会话拿到的是证据，不是转述。

三条护栏：读会话只读不写；`sodus resume` 用 `~/.sodus/locks/<session>.lock` 保证单写者，并拒绝 120 秒内被写过的会话；`~/.sodus/config.json` 里配 `session_roots` 可以限制只读哪些工作区的会话（不配则不过滤）。

## 多 agent 协作实测（2026-10-20）

三个场景，都是真实 agent 调用，没有 mock：

**A. 顺序交接**（task-242f58a8b3f8，demo `%TEMP%\sodus-handoff-demo`）

```
claude  只做第一步（明确要求不写第四行）  → data.txt 三行
dsh     无额外指令，读 handoff 续做        → alpha/beta/gamma/delta
检查：handoff 点名 data.txt；run2 的 prompt 含 run1 结论原文
```

**B. 审查 → 修复 → 复审**（task-07b9e79c4e68）

```
预置：6 passed，但实现只折叠半角空格
claude 审查  → revise（HIGH slugify.py:9）
dsh    修复  → 一行改动 r" +" → r"\s+"
verify      → PASS（fix1，2995ms），测试文件未改
claude 复审  → accept
```

**C. 并发**（task-9c6598b809ac / task-54378b63663f）

```
两个 dsh 任务同时跑，52s 全部完成，产物各就各位
PRAGMA integrity_check = ok；每个 run 的 seq 无重复
```

并发这一轮撞到一次真挂起：dsh 子进程 13 分钟没有输出，进程还活着。因此补了两层：

- runner 空闲看门狗：`SODUS_IDLE_TIMEOUT`（默认 900s）内没有任何输出就杀掉并标 failed，不再无限等；
- `sodus reconcile`：把"启动它的进程已经死了、状态还停在 running"的 run 标成 failed（这次就是用它清掉的）。
- 报告也改了口径：完全没有验证记录时写"结果只靠 agent 自述"，不再硬说"缺少 red"。

## 报告：report

`sodus report <task>` 把 run、事件、决策汇成一页：墙钟与 agent 累计时间、token、成本、每次验证的 exit 和证据路径、审查结论、Jev 决策、以及**标记**（失败 run、测试被改、没有 red、red 意外通过、最新审查未通过、`needs_review`）。

`usage_json` 里记四个字段：`cost`、`currency`、`cost_basis`、`meter`。
`cost_basis` 只有四种取值，从可信到不可信：

| basis | 来源 | 什么时候用 |
|---|---|---|
| `metered_request` | 本地网关按会话读到的每次调用成本 | 装了网关且是 dsh 时 |
| `metered` | provider 计费接口的前后差值 | 其他所有能读表的 |
| `list_price` | token × 公开价目 | 按价目扣费的（minimax） |
| `reported` | CLI 自报 `total_cost_usd` | 前三者都拿不到时的兜底，报告里标"CLI 自报" |

币种仍然分开加总，不跨币种相加——2026-10-20 之前的历史 run 是 `reported`（USD），
读起来会偏大，`sodus usage` 会在后面标"（含 CLI 自报，偏大）"。
那批数据没有逐 run 账单可回溯，所以不猜、也不改，只标来源。

2026-10-20 修复：`total_cost_usd` 在 Claude 的 result 对象上，不在 `usage` 里，适配器之前一直漏读；已修，并回填了 7 个历史 run。

## 已知限制

- Windows 上子进程可能继承 stdout 管道不释放，runner 用 2s 退出宽限兜底，不是完美方案。
- 目录锁负责协调写入。宿主能否执行操作取决于实际权限、插件和系统隔离。
- CLI 的 `sodus watch` 仍是轮询（0.5s），没有 SSE 客户端；只读状态快照由 `GET /state` 与 `GET /handoff/decisions` 提供（旧 `/board` 网页看板已退役）。
- handoff 是确定性的模板，不是模型总结；接 `--parent` 做分叉还没验证。
- dsh 已跑通（2026-10-20）：headless + `--json` 的 `tool_call` / `tool_result` / `usage` / `text` 都能解析。没有 per-run effort 入口。
- ~~dsh 没有隔离配置目录，跑的时候带着你的全局 AGENTS.md、skills 和 MCP~~ —— 2026-10-21 量过，这个判断是错的：
  `DSH_HOME` 确实认（`resolveDshHome`: 显式配置 > `$DSH_HOME` > `~/.dsh`），但 headless 用的是自动生成的 `headless` profile，
  本来就不加载用户的全局配置。同一个 prompt 实测 global `in=9424/cache=19456` vs isolated `in=9451/cache=29312`，
  没有收益，反而多一轮工具调用。所以没做隔离。
- `--model` 已接：`sodus run <task> --route claude --model claude-opus-5-5[1M]`。claude 走 `--model`，codex 走 `-c model="..."`，dsh 没有 per-run 入口（只记进 run 记录）。
- 回退链救结果不救时间：CLI 自己的重试预算会先耗掉（实测死端点那次整轮 187 秒）。要更快失败得给"首字节前"设单独的短超时，那是猜，没做。
- 回退链里第 2 个端点用的是**它自己的模型**，不是本次 pin 的模型。pin 只对第一个端点生效，否则会把一个那端点不认识的模型名发过去。
- 路由准确性没测过；一次 choice 在 criteria 写得含糊时会给高置信度的错答案（实测把文档任务判给 codex，0.90）。
- usage 是逐条 assistant 消息累加，`input_tokens` 经常只有个位数、`cache_read` 偏高，只能看趋势不能当账单。
- 审查读的是**当前工作区**，不是 run 时刻的快照。文件被改动时，`context.md` 里对应文件会标"当前内容与 run 记录不一致"，但审查仍按当前内容做——负向对照就是靠这一点。
- 审查上下文到 80k 字符会截断，`review.json` 里有 `context_truncated` 字段，`review.md` 里没有显式警告，大 diff 时容易误判"看全了"。
- 成本：relay 上只有 claude-opus-5-5[1M] 有标定，其余模型仍走余额差（并发时是上界）；还有几个洞：minimax 要 admin key 才能读余额（普通 key 返回 `token_type_mismatch`），所以它用价目表；dsh 的 DeepSeek 余额只有 0.01 元精度，低于这个数的 run 记 0；**dsh 和本机 DSH 会话共用同一个 key**，所以它的余额 delta 会混进别的用量，那个数是上界不是精确值；中转站的余额差是账户级的，两个 claude/codex run 并发时窗口重叠，那个数会偏大。
- 一次 run 有多次尝试时，顶层 `cost` 记的是**最后那次**（真正产出结果的那次）。前面失败尝试的开销留在 `usage.attempts[]` 里，`sodus usage` 的合计只加顶层那个——失败尝试通常没花到钱，但不是永远为 0。
- 并发只测了 2 个 run 同时跑；SQLite 单写者，10 个以上并发和跨小时长任务没测。
- fix 回路只认最新一次审查；审查误报时没有自动驳回，只能靠 fixer 在回复里说明"不成立"。
- 跨会话续跑只支持 dsh；claude/codex 的会话 ID 体系不同，没接。
- DSH 会话文件没有"正在被 GUI 使用"的标记，只能按最近写入时间猜；`--force` 有双写风险。
- 读会话依赖 `zstandard`（本机已装）；会话是 append-only，Sodus 只读不写。
- ~~流水线命令在 CLI 进程里执行（ADR-004）：关终端会中断~~ —— 2026-10-21 已改成 daemon 作业：`sodus tdd/review/fix` 提交给 daemon，CLI 只跟随；实测杀掉客户端进程后流水线照常跑完。
- `sodus run` 不会自动跑验收：`completed` 只等于 exit 0，要不要验证得显式调 `sodus tdd` 或 `sodus verify`。`verify=none` 就是这个意思，别把它读成通过。
- 工作目录不提供安全隔离。仅在可信项目中执行工作，限制配置和服务令牌的读取权限。
- `sodus route` 的画像表里还没有 minimax，`--agent auto` 只会在 claude / codex / dsh 里选。
- minimax 复用的是 Claude Code，所以 Claude Code 的限制它全都有：本地按 200k 上下文档位算（MiniMax 实际是 1M）、`--effort` 档位走 Claude 的枚举（MiniMax 支持 low/medium/high/xhigh/max，`xhigh` 没验证过）、不能 `sodus resume`。
- profiles 是快照，不是运行时隔离：切换只影响新起的 run，正在跑的那一个还用着旧目录。两个 run 用不同 provider 并发是安全的（目录按 provider 分开），用同一个 provider 但不同 profile 也安全（按 profile 分开）。

## 下一步

1. 给 dsh 建隔离 profile（`DSH_HOME` 或独立 headless 配置），别让它带着全局指令和 MCP 跑；profile 层已经在了，缺的是 dsh 认哪个环境变量。
2. ~~`sodus run` 跑完自动验一次~~ —— 已做（2026-10-21），见「验收：verify」。
3. 打包：PyInstaller 单文件先试，失败就换 Go 重写这几百行。
4. `sodus discuss`：同一问题发给多家裸模型，产出对照表（不要一家一个 CLI，成本会炸）。
5. VS Code 扩展只做三件事：列表、派活、看事件流和 diff。
6. 多写者锁 + propose/merge：现在一个 cwd 只能有一个 run 在写，"协作"还只是串行交接。

## 一个问题，一个入口

命令有 46 个，但日常只该记住下面这张表。其余是给排障和扩展用的，`sodus --help` 里都在。

| 你想知道 / 想做的事 | 用这个 |
|---|---|
| 后台服务起来了吗，怎么看 | `sodus up` → 打开 `http://127.0.0.1:4199/` |
| 停掉它 | `sodus down` |
| 现在有几个任务在跑、花了多少钱、有什么等我决定 | 看板首屏 |
| 派一个活给某个 agent | `sodus run --route <claude\|codex\|dsh\|opencode-glm\|opencode-gemini>` |
| 看某次执行到底做了什么 | `sodus show <run-id>` |
| 有提案在等合入吗 | `sodus proposals list` |
| 合入 / 丢弃一个提案 | `sodus merge <id>` / `sodus reject <id>` |
| 这台机器上哪些 agent 真能用 | `sodus agents` |
| 自检（目录、token、库、凭据、锁、磁盘） | `sodus doctor` |
| 今天花了多少、按 agent 分 | `sodus cost` |
| 把一个任务从头接管/续跑 | `sodus resume <session>` / `sodus branch <session>` |
| 让别的工具接进来（IDE、agent） | HTTP：`/openapi.yaml`；MCP：`sodus mcp` |

三条原则：

1. **判决只看可执行证据**（测试 exit code + 测试文件 hash），agent 的自述不是判决。
2. **能自愈的不找人**：进程退出、超时、网络抖动由 `recover` 自动重试（上限 2 次），只有耗尽或无法归类才进「需要你决定」。
3. **一个配置键只有一个写者**：同一目录同一时间只有一个 run 能写（写锁），别的会被拒绝并告诉你谁占着。

项目接力控制台：`sodus handoff init` 创建项目根 `HANDOFF.md`，用
`show/append/sync/check/list` 查看、维护、同步机器段和校验快照；人工段落由人维护。
CLI 无需启动 daemon，HTTP/MCP 仅提供鉴权后的只读查看、列表和校验。
配置和命令详见 [CLI 文档](docs/cli.md)，工具详见 [MCP 文档](docs/mcp.md)。


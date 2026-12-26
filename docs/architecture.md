# Sodus 架构

## 从用户动作找到代码

Sodus 在一台机器上由多个入口共享本地状态。下表是 0.24 候选版本的阅读路径。箭头表示数据经过的主要步骤，同一模块可能参与多条路径。产品验收见 [PRODUCT](PRODUCT.md)，设计取舍见 [DESIGN](DESIGN.md)，权限边界见 [SECURITY](SECURITY.md)。

| 想弄清什么 | 从哪里开始读 | 重要边界 |
|---|---|---|
| 宿主怎样接入 | [安装与检查](../sodus/cli/commands/mcp.py) → [声明](../sodus/mcp_catalog.py) → [stdio 桥接](../sodus/mcp.py) | 配置文件、桥接进程、当前 Agent 可见工具是三种证据 |
| 原生对话如何找回 | [宿主记录](../sodus/sessions/) → 本机 CLI 或 MCP 桥接 | 按目录核对来源与扫描覆盖；受管 DSH 的补充来源还需工作区回执 |
| 工作区如何补充授权 | [逐文件规则](../sodus/file_access.py) → [执行器](../sodus/runner.py) → Claude Code | 仅受管工作执行，按目录和提供方匹配，和本机宿主自身规则共同生效 |
| 一句话如何变成执行 | [任务命令](../sodus/cli/commands/tasks.py) 或 MCP → [HTTP](../sodus/server.py) → [执行器](../sodus/runner.py) | [显式候选筛选](../sodus/dispatch.py) 和 [自动规划](../sodus/coordinator.py) 是不同入口。自动路径还经过 [策略](../sodus/policy.py) |
| 谁启动程序、谁限制并发 | [调度](../sodus/scheduler.py) → 执行器 → [宿主命令与环境](../sodus/agents.py) → [事件解析](../sodus/adapters.py) | [计划](../sodus/plan.py) 决定节点顺序。调度负责名额和排队，数据库保存写锁。直接运行也经过资源检查 |
| 为什么这次工作还没有通过 | [验收](../sodus/verify.py) 和 [复核](../sodus/review.py) → [任务证据](../sodus/task_context.py) | 进程状态、检查、外部判断、归档各有依据，不能互相代替 |
| 为何某个项目找不到任务 | [项目归属](../sodus/project_context.py) → [工作列表](../sodus/work.py) → [交接](../sodus/handoff.py) | 后两者各自读取归属记录。先查执行覆盖，再查任务覆盖和所属目录。未登记不等于没有工作 |
| 费用从何而来 | 宿主回执 → [用量与金额](../sodus/ledger.py) → [预算](../sodus/budget.py) | 核对币种、计价依据和缺失值。订阅标记不能用作零费用证据 |

[SQLite 与迁移](../sodus/db.py) 保存任务、执行、事件、请求、锁和证据索引。产物和完整交接还依赖磁盘文件。CLI 部分本地命令直接访问库或配置，例如归档和归属纠正，不能假设全部写入都经过 HTTP。查跨端问题时分别核对工作区、状态目录、版本和具体运行 ID。

建议先看 [工作找回用例](../tests/test_work.py)、[调度用例](../tests/test_scheduler.py) 或 [配置写入用例](../tests/test_mcp_install.py)，再沿对应路径下钻。[产品原则](vision.md) 记录决策依据。下方按历史版本保留原有讨论，涉及当前行为时请回查代码。

## 历史架构与决策

> 版本 0.9.0 · 2026-11-10 · 以下为当时的设计依据，后续增补见各节。
> 2026-11-03 校准：补齐 0.4.0 之后进主干的模块（observe / ledger / usage / telemetry / budget / policy /
> recover / memory / lineage / bench / llm / jobs / harness_status / lifecycle），把已实现的 ADR 标出来，
> 第 7 节改成真实现状。同一天新增 `sodus/lifecycle.py`（状态机，只定义不迁移调用方）和
> `docs/overlap-audit.md`（谁在重复算同一件事）。
> 2026-11-08 校准（`feat/sodus-0.6` 分支，W0 只改文档）：新增 ADR-019 / ADR-020，ADR 状态行改为逐条现状；
> 第 2 节补上未列出的模块；第 7 节的 `DSH_HOME` 条目按 README 实测结论改写；0.6 设计见 `docs/sodus-0.6-design.md`。

## 1. 需求（先定边界）

Sodus 是**任务验收层**：它不训练模型、不代理请求、不写 agent runtime，只回答一个问题——这个任务算不算完成。

| 角色 | 动作 | 系统里的落点 |
|---|---|---|
| 派活的人 | 写目标 + 验收标准，指定或让 Jev 选 agent | `task` → `run` |
| 干活的 agent | 读任务、改代码、留下交接 | `runner` + `handoff.md` |
| 验收的人 | 看 exit code、看证据路径、看审查结论 | `verify` / `review` / `report` |
| 下一个会话 | 读 brief 或 resume，接着干 | `sessions/` + `brief` / `resume` |

四条硬规则，写在代码里而不是文档里：

1. **验收只认可执行证据**：测试 exit code + 测试文件 hash，agent 自述不算。
2. **审查只降级不升级**：review 可以把 `done` 变成 `needs_review`，不能把失败变成成功。
3. **跨会话只读 + 显式续写**：会话文件只读；续写要过锁、过 cwd 校验、过白名单。
4. **单机单用户优先**：SQLite、环回监听、一个 token；多租户只留 workspace_id 接缝。

## 2. 分层

```
sodus/cli/            argparse + 每个命令一个 handler（不碰业务）
  client.py        HTTP 客户端：唯一知道 daemon 地址的地方
sodus/server.py       HTTP + SSE，状态所有者；看板把行分成 needs_you / handling / stopped
                      （watchdog 标的 stalled 在 stopped）
sodus/daemon.py       daemon 自身：`sodus up/down`，分离进程的生命周期
sodus/jobs.py         daemon 作业：tdd/review/fix 的线程与持久化状态（pipeline 表）
sodus/tdd.py          流水线：红→绿→（可选）审查
sodus/review.py       跨 agent 审查：证据收集 + 结构化 findings
sodus/fix.py          修复回路：审查→修→验→复审
sodus/report.py       任务报告（只读聚合）
sodus/runner.py       进程生命周期：尝试循环、spawn、读流、落事件、交接单
sodus/propose.py      提案：worktree 分支 → patch → proposal 行；merge / reject
sodus/routes.py       路由组：一个 CLI + 有序 provider 链 + 校验
sodus/profiles.py     配置快照：按 profile × agent × provider 物化配置目录
sodus/agents.py       CLI 注册表：可执行、参数方言、流格式、能说哪种协议
sodus/providers.py    端点注册表：地址、凭据名、协议、单价、计量口径
sodus/adapters.py     各家 JSONL → 统一事件（纯函数）
sodus/verify.py       测试检测与执行（纯函数 + 落盘）
sodus/sessions/       会话层：三家存储统一读取 + 接续/分支（DSH/Claude/Codex 各一个适配器）
sodus/lineage.py      会话血缘：一次任务的所有 sitting / run / 成功与未验证（ok/unverified）
sodus/meter.py        计费表：run 前后读端点的账
sodus/pricing.py      标定单价：token → 钱（basis=list_price，峰值/空闲两档）
sodus/ledger.py       usage_json 的唯一读法：解析、求和（含跑着的行的事件流）、分币种、缓存命中率
sodus/harness.py      harness 指纹与只读证据：brief 模板哈希、按 (组件, cause) 聚合跑过没有（`sodus debug harness-stats`）
sodus/usage.py        `sodus stats usage` 的薄壳：选行 + JSON 信封，算术在 ledger
sodus/diagnosis.py    失败分类的唯一词表：13 cause / 4 class / 13 kind，以及每个 cause 的
                      problem / suggestion / advice / fix（建议句和停下的行的名词短语都从这里取）
sodus/telemetry.py    端点探活 + 旧的 per-route 汇总（token/金额已交 ledger，形状未变）
sodus/budget.py       机器级日额度：CNY 上限、拒绝新 run、不杀在跑的
sodus/lifecycle.py    run/proposal 状态机 + needs_attention，纯函数，不碰 db/网络
sodus/watchdog.py     卡住检测：running 但 N 分钟没有实质事件 → stalled（这条边的第一个 writer）
sodus/recover.py      自动恢复：gate 决定重试/退避/停下，按价值而不是次数
sodus/policy.py       派活前判断：难度、类型、所需能力 → 推荐路由（规则优先，Jev 复核）
sodus/observe.py      DSH 会话观察：读 session 日志、定价、写 observation
sodus/observe_sync.py 观察的定时同步（daemon 里扫，不用人手动 --import）
sodus/observe_magpie.py / observe_ccswitch.py  第三方用量日志的只读覆盖探针（不写 observation）
sodus/harness_status.py 五个终端：装没装、在不在跑、今天多少（只读，不启动任何东西）
sodus/memory.py       记忆摘要：读各 harness 已有的 AGENTS/CLAUDE 文件，等人采纳
sodus/bench.py        任务级评测：hidden_tests 打分，不看 agent 自述
sodus/mcp.py          MCP stdio 服务：sodus_task_create / run / run_status / proposals / cost_today /
                      memory_remember / memory_candidates / ask / handoff
sodus/evidence.py     单条失败/测试红 run 的只读证据装配（供 GET /runs/{id} 与 sodus show）
sodus/state.py        轻量只读状态快照（GET /state）；看板与桌宠层（ui/board/pet/mood/statuslight/desk/llm）已退役
sodus/decision.py     路由决策辅助与策略快照
sodus/db.py           SQLite：所有读取都按 workspace 过滤；工作目录写锁；`runs_in_window`
                      是「今天取哪些行」的唯一 SQL（看板、stats、预算闸、终端面板共用）
sodus/config.py       路径、token、secrets、用户配置、当前 profile
```

依赖方向是单向的：

```
config → providers → agents → routes → profiles → runner
      → {tdd, review, fix, report, propose, jobs} → {cli, server}
```

`adapters` 和 `verify` 不依赖上层；`db` 是基础设施，被所有层使用，但不反向 import 业务；
`meter` 只依赖 config + providers。

0.4.0 之后新加的模块大多按"只读/纯函数"摆在链外，这是有意的：`ledger` 只读 `usage_json`，
`lifecycle` 不 import 任何内部模块（纯函数，测试可以只喂字典），`observe`/`harness_status` 只读别人的日志和
run 表，`recover`/`policy`/`budget` 只读 run/task/event。唯一的例外是 `watchdog`：它要写 `run.status`，
但只写 `running -> stalled` 这一条边，而且先过 `lifecycle.can_transition`，不是第二个状态判断。

**同一件事只剩一个定义**，这是 0.5.0 的主干判据（对应 `docs/overlap-audit.md` 的收口）：

- 金额：只经 `ledger.parse` / `cost_of` / `summarize` / `Money`；缺币种进 `"-"` 桶，按来源展示，不跨币种相加。
- 跑着的行的用量：`ledger.sum_events`；落盘的用量：`ledger.parse`。`server._live_rows` 不再自己求和。
- "今天取哪些行"：`db.runs_in_window`。各面板在它上面保留自己的口径（预算闸把无币种当 CNY、看板和 CLI
  叠加观察账、终端面板含跨午夜的 live 行），但不再各写一条 WHERE。
- 失败是什么：`diagnosis`。cause → kind / label / problem / suggestion / advice / fix 是同一行的投影，
  渲染句经 `CAUSE_BY_LABEL` 找回同一行，没有第二张文案表。
- 失败计数与状态快照：`state.snapshot()`（`GET /state`）统一基于 `db` + `lifecycle` + `recover` 汇总；单条失败/红测证据统一经 `evidence.collect()` 提供给 `GET /runs/{id}`。旧 `board_state()` / `attention()` 与桌宠层已退役。

### watchdog：没失败，但没在动

`recover` 回答"失败了要不要再试"；watchdog 回答另一件事：状态还是 `running`，但最近 N 分钟没有新的
实质事件（tool_call / artifact / 状态变化）。N 由 `SODUS_STALL_SECONDS` 给，默认 600 秒，比
`runner.IDLE_TIMEOUT` 的 900 秒早：十分钟先让看板说"没在动"，不是等它被记成一条超时失败。

判据不新写一遍：它把最后一条实质事件的 ts 交给 `lifecycle.needs_attention`，只有答案是 `stalled`
才动手。写入顺序是固定的：先 `db.release_write`（和 runner 一样，释放先于状态写入，目录先可用），
再 `UPDATE run SET status='stalled' WHERE status='running'`（先过 `lifecycle.can_transition`，晚到的
完成/失败只记日志、不改），最后追加一条 `run.stalled` 事件，写明最后事件和 idle 时长。

同一条 run 只标一次：sweep 只看 `running`，已经是 `stalled` 的行（包括上一个 daemon 留下的）不会再处理，
所以重启不重复。daemon 里隔 60 秒扫一次（`SODUS_WATCHDOG=0` 关掉），只查 live 行。

worker 分三种处理：本 daemon 拥有且已经有过 tool_call 的进程树会被 kill；没有 tool_call 的不杀，交给
runner 自己的 900 秒 idle kill；别的进程拥有的不碰。后两种如实写进事件的 `worker` 字段，不假装已经停掉。
没有 tool_call 不杀的原因很具体：runner 的 fallback 规则把"没 tool_call + 非零退出"当成上游故障，会换
下一个 endpoint 再花一笔钱——那正好是 watchdog 要避免的。

被 kill 的那一种有个代价，写在明处：runner 会按自己的收尾把 run 写成 `failed`（`stalled -> failed` 是
状态表里的合法边），所以这条 `stalled` 只活到 runner 收尾为止，最终态是 failed，后面的重试判断交给
`recover`。事件流里 `run.stalled` 在 `run.failed` 之前，卡住的原因不会丢。另外两种 worker 才会让
`stalled` 一直留到人或 runner 的 900 秒 kill。

仍在 `stalled` 的行不属于失败（没有 error、exit code 或 failure class），也不进 `needs_you`（只包含合并提案、超阈花费与方向决策），在 `GET /state` 中保留在 `running` 列表里供人工或 runner 900 秒超时接管。

**这条依赖链是这次重构的判据。** 0.3.0 里 `meter._relay()` 要反读 `AgentSpec.config_home` 下的
`settings.json` 才能拿到 base URL 和 token——那说明"端点"这个概念不存在，事实寄居在别处。
现在 `providers` 在 `meter` 的上游，同样的事实只有一个家。

### 为什么 CLI 不直接 import 业务

`sodus run` 走 HTTP；`sodus tdd/review/fix` 走 `POST /pipelines`，由 daemon 起线程跑（ADR-016，取代
ADR-004 的"流水线在 CLI 进程里跑"）。两种路径都只通过 `db` 落状态，所以 `sodus watch` 从另一个进程也能看到。
代价写在 ADR 里，不藏。

例外是 `sodus providers/routes/profiles`：它们是纯文件操作，故意不走 daemon——
端点坏掉正是你需要敲这些命令的时候。

## 3. 扩展点

| 想加什么 | 改哪里 | 不用改 |
|---|---|---|
| 新 CLI（Gemini CLI 等） | `agents.py` 加一个 `AgentSpec`；`adapters.py` 加一个 parser | runner、CLI、db |
| 新端点（同一 CLI 换 provider） | `providers.json` 加一条；或 `sodus providers add` | 任何 .py |
| 新回退链 | `routes.json` 加一条；或 `sodus routes set` | 任何 .py |
| 新配置快照 | `sodus profiles new` | 任何 .py |
| 新命令 | `sodus/cli/commands/<module>.py` 里 `add(sub)` + 一个 handler | 其他命令 |
| 新事件类型 | `adapters.py` 返回新的 `type`；消费方按前缀过滤 | schema（event 是 JSON） |
| 新存储后端 | 按 `db.py` 的函数面重写；调用方只认函数名 | 业务层 |
| 新状态 / 新"要不要人管"的判断 | `lifecycle.py` 加状态和边；调用方传 facts | 四个各自判状态的模块 |
| 新成本口径 | 只在 `ledger.py` 加；不要再解析 `usage_json` | CLI、看板、报表 |
| 新终端（harness） | `harness_status.py` 加一个 `Harness`；`agents.py` 里已有就能跑 | 看板 |
| 新通知渠道 | 目前没有；加的时候挂在 event 流的订阅侧 | 核心 |

## 4. 安全模型

Plan approval requires interactive local CLI; worker/run processes are rejected and HTTP approve is disabled (403). A process running as the same local user can still spoof a TTY, change environment markers, read the token or call the Python API directly. This is not cryptographic identity isolation; it raises the difficulty of unattended/worker approval.

| 面 | 措施 | 位置 |
|---|---|---|
| 网络 | 只绑 127.0.0.1；非环回要 `SODUS_ALLOW_REMOTE=1` | `server.serve` |
| 认证 | Bearer token，`hmac.compare_digest` 常量时间比较 | `server.authorized` |
| 请求体 | 上限 1 MB，超了 413 | `server.body_allowed` |
| 密钥 | `~/.sodus/secrets.json`，per-workspace 覆盖；ACL 去掉继承（仅当前用户 + SYSTEM）；只进入子进程环境，不打印 | `config.load_secrets` |
| 凭据注入 | `Provider.key_secret` 声明 secret 名，`providers.env()` 物化成该协议的环境变量；生成的 CLI 配置里**不允许出现 `env` 块** | `providers.env` / `profiles.materialize` |
| 最小权限 | 只注入端点自己的 key + agent 显式声明的额外 secret，不再把 secrets.json 全量灌进每个 worker | `agents.build_env` |
| 数据隔离 | 每张表带 `workspace_id`，所有读操作过滤 | `db.py` |
| 会话读取 | 可选 `session_roots` 白名单；默认不限制但每次显式指定会话 | `sessions._allowed` |
| 会话写入 | 单写者文件锁 + 会话 cwd 校验 + 120s 新鲜度守卫 | `sessions.session_lock` |
| Worker 环境（B3） | 固定基础环境白名单，再注入所选 provider/agent 凭据及 worker 标记；不继承任意 daemon 变量 | `agents.build_env` |
| 只读运行（B3） | plan/review：Codex `--sandbox read-only`，Claude `--permission-mode plan`；DSH/opencode 无只读开关，记录 warning | `agents.argv` / `runner` |
| 规划目录（B3） | Git detached 临时 worktree（HEAD 快照，不含未提交修改）；非 Git 过滤 copy（跳过依赖、缓存、检查点、符号链接）；完成/失败 finally 清理 | `plan._start_planner_run` |

隔离创建失败会记录 warning 并回退原 cwd，此时不保证只读；普通 work run 保留原执行权限。
这不是 OS 级隔离：同用户仍可读取 token/凭据文件或通过绝对路径访问主树，DSH/opencode 尤其依赖 worker 遵守指令；临时 worktree 的 Git 元数据也关联原仓库。进程崩溃/断电可留下临时目录，正常完成、启动失败与超时路径会尝试清理并记录清理错误。

已知缺口（不粉饰）：

- Windows 上 token 文件没有 ACL 加固，`chmod` 是 no-op。
- 没有文件读取审计；review 读哪些文件只记录在 `context.md`。
- 会话锁是建议性的：绕过 Sodus 直接跑 `dsh --session-id` 不会看这把锁。
- agent 能执行任意命令，这是产品定位决定的，不是遗漏。
- codex 的 `experimental_bearer_token` 写在它自己的 config.toml 里（codex 只能从配置读），
  那是用户私有目录，和 0.3.0 一样，没有变好也没有变坏。

## 5. ADR（架构决策记录）

状态（2026-11-08 校准）：

| ADR | 状态 |
|---|---|
| 001–003、005–017 | 已实现（主干 0.5.1） |
| 004 | 已被 ADR-016 取代，保留原文作为历史 |
| 018 | 已实现定义；`run.stalled` 的写方（watchdog）已接上，读方（recover / server / lineage）未迁移 |
| 019 | 0.6 新增，已决定、未实现（`feat/sodus-0.6`，设计见 `docs/sodus-0.6-design.md`） |
| 020 | 0.6 新增，已决定、未实现；扩展 ADR-018，不取代 |

历史记录：0.5.0 时这一行写的是"ADR-001 至 ADR-017 全部已实现；ADR-018 是本次新增（只建立定义，未迁移调用方）"。

**ADR-001 SQLite + WAL，单写者。已实现。** 单机单用户，状态量小，事务简单；WAL 让读不阻塞写。并发上限是真实的：10 个以上同时写没测过。

**ADR-002 文件交接，不共享对话。已实现。** 跨 agent 传的是 handoff.md（确定性模板）+ artifact，不传聊天记录。好处是上下文可预算、可审计；坏处是长任务需要人补「未决」。

**ADR-003 审查是建议，不是判决。已实现。** review 的 verdict 只影响任务状态降级和是否触发 fix；它不能替代测试。理由：LLM 审查会误报，也会漏报，门禁必须可执行。

**ADR-004 流水线在 CLI 进程执行。已被 ADR-016 取代，不再成立。** `sodus tdd/review/fix` 直接在命令行进程里起 agent，不经过 daemon 队列。好处是终端能实时流、Ctrl-C 即停；坏处是关终端会中断流水线，且 `sodus stop` 管不到别的进程里的 run。这条代价就是 ADR-016 要修的问题，已经修完。

**ADR-005 会话桥只读 + 显式续写。已实现。** DSH 没有会话间消息通道；往 append-only 存储里注入会破坏 GUI 的 live state。所以读走文件、写走 `--session-id` 新 turn，并要求同 cwd + 单写者。

**ADR-006 一个 CLI = 一个 spec + 一个 parser；一个端点 = 一条数据。已实现。** 除 `agents.py` 和 `adapters.py`
两处外，代码里不出现 CLI 名字；除 `providers.py` 的默认表外，代码里不出现厂商 URL。
0.3.0 把这两件事混在 `AgentSpec` 里，代价是加后端要写 Python，`minimax` 这个"agent"其实是
"claude CLI + minimax 端点"的粘合体。见 ADR-009。

**ADR-007 后端可换，壳不用换。已实现。** MiniMax 提供 Anthropic 兼容端点，Claude Code 的 stream-json 契约不变，
所以在 0.3.0 里它的 `vendor` 字段是 `claude`——同一个 CLI、同一个 parser、同一个 runner，差别只在
base URL、凭据和价目。0.4.0 把这个"差别"从 `AgentSpec` 的一个副本提升成 `Provider` 这个类型：
`claude` 只是 CLI，`relay` 和 `minimax` 是两个端点。
代价：`~/.claude/settings.json` 的 `env` 块优先级高于进程环境变量，换端点必须让配置文件里没有 `env`
（0.3.0 的做法是换 `CLAUDE_CONFIG_DIR`，实测报 401 并退避重试 10 次、烧掉 190 秒）。
0.4.0 改成"生成的 settings.json 永远不含 env，端点只从进程环境注入"，并留了一条测试盯着它。

**ADR-008 成本读表，不读自述。已实现。** 成本有四个来源，优先级 metered_request > metered > list_price > reported。metered_request 是本地网关 tail 各 agent 的会话文件、按会话 id 算出每次调用的成本（精度 1e-6，且不受并发污染）；metered 是在 run 前后读 provider 计费接口求差（中转站累计消耗、DeepSeek 余额）；list_price 是 token × 公开价目，只有确认对方按价目扣费时才等价于实付；reported 是 CLI 自己算的账，只做兜底。
理由：CLI 的价目表是别人的（Claude Code 用 Anthropic 价格给任意后端计价），中转站还会叠自己的分组倍率，两者都推不出来，只能读表。实测同一个 run：CLI 自报 0.2627，实付 0.3230（站内余额），比值 1.23；换一次模型组合变成 1.44。
理由二：余额差有精度下限（DeepSeek 只有 0.01 元）和并发污染，网关按请求读两个问题都没有。实测同一个 dsh 任务：网关 0.001386 美元（4 次调用），余额差是 0.09 元或 0——差两个数量级。
代价：每个 run 多一次前置 HTTP 和最多 4s 的落账等待（走网关再加最多 6s）；余额差的窗口会重叠，`meter.window_s` 记录窗口但不消除重叠。中转站"站内余额"到人民币的换算比例是账户事实，API 不暴露，放在 `config.json` 的 `cost_rates` 里；网关的成本是美元（它自己打印 `≈$`），靠 `currency` 字段区分。
0.4.0 的补充：计费挂在 `Provider` 上而不是 agent 上（同一个中转的两个协议入口共用一本账，
所以 `_relay()` 会把 base_url 末尾的 `/v1` 剥掉再请求账单），并且**按 attempt 各记一笔**，
`usage.attempts[]` 留全部，顶层只放产出结果的那一次。

**ADR-009 三层：CLI、端点、路由组。已实现。** 三者变化的原因不同（CLI 升级 / 端点故障或换价 / 任务该走哪条路），
所以是三个类型：`AgentSpec`（可执行 + 方言 + 流格式）、`Provider`（协议 + 地址 + 凭据名 + 单价 + 计量口径）、
`Route`（一个 CLI + 有序 provider 链）。`Route` 还解决了一个命名骗局：`--agent minimax` 里的
`minimax` 从来不是 agent，现在它是 route 名，指向 `claude` CLI 的 `minimax` 端点。
理由：只要"端点"不是第一类对象，failover、价目、探活、计费口径就都只能寄生在别处，改一处漏一处。
代价：`run` 表多了 `route` / `provider` / `profile` 三列；`usage` 的分组从 agent 改成 route，
历史行没有 route 就回落到 agent 名。

**ADR-010 回退只在"什么都没做"时发生。已实现。** 换端点重跑的唯一正当理由是上一次尝试没有产生任何副作用。
判据是**事件流里有几个 `tool_call`**，不是花了多少时间、也不是退出码：
有 tool_call 就算上游 401 也不换（重跑会把同样的改动做第二遍），没 tool_call 且错误像上游问题
（401/403/429/5xx/连接/超时/限流）才换。CLI 打在 stderr 上的非 JSON 噪声也进判定，
因为连接失败常常只出现在那里——0.4.0 修 DSH 的 `status.turn_end.reason` 时顺手补的。
代价：回退不是静默的（CLI 打 `!!`、交接单写 `回退：A → B`、run 记录只留最终 provider），
而且慢——CLI 自己的重试预算先耗掉，实测死端点那次整轮 187 秒。回退救结果，不救时间。

**ADR-011 profile 是"生成"的，不是"手改"的。已实现。** 每个 (profile, agent, provider) 一个配置目录，
内容由两层生成：手改的 `profiles/<p>/<agent>.json` 覆盖层 + provider 的地址/凭据/模型映射。
理由：Claude Code 从 JSON 的 `env` 读端点，Codex 从 TOML 的 `experimental_bearer_token` 读，
两条路径各写一遍必然漂移；生成让"provider 是唯一真相"在两家都成立。
目录按 provider 分开，是为了两个 run 用不同端点并发时不互相覆盖配置（同输入产出同字节，不同输入不同目录）。
代价：切换 profile 只影响新起的 run；配置目录里 CLI 自己写的东西（会话、onboarding）
跟着 (agent, provider) 走而不是跟着人走。

**ADR-012 一个目录一个写者，锁跟着 run 走。已实现。** 两个 run 同时写一棵树，后一个的编辑会盖在前一个的半成品上，
两份交接单描述的状态都不存在。约束落在数据库里：`write_lock` 表 + `WHERE released_at IS NULL` 的部分唯一索引，
第二个 INSERT 失败而不是两个 worker 悄悄覆盖。行和锁同一事务插入，避免"有锁没有 run"的窗口被误判成持有者已死。
释放先于状态写入，所以 `wait()` 返回"完成"就保证目录可再用——`sodus tdd` 紧接着就起下一个 run。
代价：`review`/`fix` 会借走目标目录，目标 run 还在跑时会被拒；这是对的（审查一份正在变的树本来就没有意义），
但报错信息必须点名持有者，否则用户会以为是 Sodus 坏了。

**ADR-013 会话是能力，不是 DSH 的附属。已实现。** 查询、读取、接续、分支四个动作对三家都成立，
差别只在 CLI 的语法和存储格式，所以有 `sodus/sessions/` 一层，每个厂商一个适配器，上层只认 `Session`。
接续必须回到**写这个会话的那个端点**：`--resume` 在 endpoint 自己的配置目录里查 id，换 home 就变成
"No conversation found"（0.4.0 实测踩到过一次，报错原文就是这句）。所以会话对象带 `profile` + `provider`，
由路径反推；不在我们 profiles 里的会话（用户自己的 `~/.claude`）只能读，接续会明确拒绝。
分支有两种质地，不假装一样：claude/codex 是真 fork（新 id，历史原样），dsh 没有原生 fork，用 brief 播种。
代价：三家的 id 空间没有统一（dsh 是 `session-<uuid>`），所以 `find` 支持 `vendor:id`，并且只把**已知厂商名**当限定符——
否则 `session:` 会被误读成厂商。codex 一个 thread 可能写多个 rollout 文件，扫描时按 id 取最新的一份。

**ADR-014 改过文件的 run，关之前自己验一次。已实现。** `completed` 一直只等于"进程退出 0"，而这个产品的全部主张是
验收只认可执行证据。检测器已经知道四种标准测试命令，那就在 run 关闭前跑一次，落 `verify.green|red`，
和 tdd 共用一套证据。三条边界：没改文件不跑、检测不到已知命令不跑（**不猜**，在没人看过的仓库里跑未知测试
是少数能真正破坏工作的行为）、`--no-verify` 单次关掉。
代价：run 多花一次测试的时间（实测 3.8 秒），这段时间它仍算 `running`、写锁仍握着；测试挂住由
`SODUS_VERIFY_TIMEOUT`（默认 600 秒）兜底。验收从"事后可选"变成"默认发生"，这是这次改动唯一不可逆的地方。

**ADR-015 提案把"不能并行"这半个问题补上。已实现。** 写锁只解决互相覆盖，代价是同一棵树只能有一个写者；
而"协作"的另一半是同时干。解法是复用 git 已有的机制，而不是发明一套：每个 run 在 `git worktree` 里跑，
分支 `sodus/<run-id>`，结束时提交并落一份 patch + `proposal` 行，合并时在主树的写锁下 `git merge`。
这样做能成立的原因很具体：**worktree 路径就是另一个 cwd**，现有写锁立刻从"保护主树"变成"保护这条分支"，
并行不需要放宽任何规则，而"拿主树的锁"本身就成了 merge 的语义。这就是 ADR-012 里说的"写锁是地基不是终点"。
代价：提案必须有 git（没有 git 就明确拒绝，而不是偷偷退回串行）；冲突不自动解决，merge 失败就 abort、
提案留 open、主树不动；空提案不进列表，worktree 直接删——否则列表会被噪音训练成没人看。

**ADR-016 流水线归 daemon，不归终端。已实现。** ADR-004 承认的代价是"关终端会中断流水线、`sodus stop` 管不到"。
daemon 既然已经拥有 run，就该拥有 run 的序列：`sodus tdd/review/fix` 改成 `POST /pipelines`，
daemon 起线程跑同一批函数，CLI 只跟随（`pipeline.child` 事件告诉它该去看哪个 run 的流）。
行是持久的、线程不是——所以 daemon 重启会把 `running` 的流水线标失败，和孤儿 run 一个道理，不复活。
`sodus stop` 现在同时认 run id 和 pipe id。代价：多一张 `pipeline` 表和一跳 HTTP；
CLI 的进度靠轮询（0.5s），不是 SSE。

**ADR-017 成本用标定的 token 单价，不用账户余额差。已实现。** ADR-008 的 `metered` 档有个默认的洞：
余额差是**账户级**的，两个 run 并发时看到的是同一笔钱，合计必然偏高。修法不是排队（那会毁掉并行），
是给每个模型测出单价：固定模型、串行跑、每次只改一种 token 形状，读账户表前后差，最小二乘解系数。
opus 拟合残差 0.1%，留出验证 0.3%，多调用大 cache 的干净核对 0.8%，所以在成本阶梯里排在 `metered` 之上。
依据是**实验**而不是 relay 的价目表：同一张表套进经典比例公式联立，缓存写系数解出负数——
表是真的，公式不是。sonnet 用同样方法得到 13.7% 残差和负截距，因此**不发布**，继续走余额差。
代价：系数来自本账户本时刻，relay 调价就漂；所以每个 run 同时存 `meter_observed`，`sodus cost` 能看出漂移。
重新标定是 `scripts/calibrate_relay.py`，系数不合格时脚本拒绝输出。

**ADR-018 状态和"要不要人管"只有一个定义。已实现（仅定义，未迁移调用方）。**
状态这件事在 0.4.0 之后分成了四份：`runner` 只写 `completed`/`failed`，`recover` 自己从 error 文本判
可重试性并给出 gate，`server` 把同一批失败分成 needs_you / handling / stopped，`lineage` 又按
"completed + verify" 判 ok/unverified。四份都能跑，但"这条 run 到底算不算结束""要不要叫人"没有单一答案。
解法不是再写一个第五份，而是把合法状态、合法转移和四种注意力答案写死在一个纯函数模块里
（`sodus/lifecycle.py`）：run 的 `queued → running → {completed, failed, stalled}`（`stalled → running | failed`），
proposal 的 `open → {merged, rejected}`；`needs_attention` 只读调用方传进来的 facts，不查库。
理由：纯函数可以在测试里把 recover 的 gate、lineage 的 ok/unverified、看板的三组行都抄出来对照，
四个模块互相矛盾时测试会红；而如果把判断做成服务或在各模块里继续加 if，矛盾只会更深。
代价：本提交只建立定义，**没有迁移任何调用方**，现有行为一字未改；`docs/overlap-audit.md` 记录了
谁还在自己算、以及建议留谁退谁。当时 `stalled` 没有任何 writer——900 秒无输出仍被 runner 记为
`failed`（cause=timeout）。2026-11-03 的 `watchdog` 补上了这条边（见第 2 节），但 recover/server/lineage
仍各自判断状态，迁移没有发生。


**ADR-019 事实源与暂存层分离。已决定，未实现（0.6）。**
0.5 的 `routing-memory-lineage.md` 写明"记忆不再有 SQLite 表"：事实写进项目 `AGENTS.md` 的「已验证事实」，
人能读、能 diff、能回退。0.6 要做 dream（把结束的 run 巩固成候选），需要 episode、候选、证据、曝光、批次游标和
全文索引，这些放进文件没法做事务和计数。两件事看似冲突，解法是把"事实"和"为产出事实而做的工作"分开：
**`AGENTS.md` 的 marker 区块（`<!-- sodus:facts:begin/end -->`）是已采纳事实的唯一真源**；SQLite 只放可以从
L0（run 目录、会话日志）和 L3（AGENTS.md）重建的暂存与索引——`episode` / `candidate` / `candidate_evidence` /
`memory_exposure` / `dream_batch` / FTS。删库重建不丢任何已采纳事实；唯一不可重建的 exposure 丢失只会让退役更保守。
配套规则：`meta.schema_version` 从 1 升到 2，迁移按版本函数顺序执行并有升级/重复升级/降级测试；Sodus 每次写区块后
记区块 hash，写前重算，不一致（人手改过）就挂起该文件的 dream，`reindex` 以文件为准追上；所有 L3 写入（dream、
看板采纳、退役、回滚）走同一条 staging + `os.replace` + recovery journal 路径，并经 `db.lock_path` 拿 ADR-012
的写锁——这顺带补上 `memory.adopt` 现在不拿锁的缺口。回滚按 DB 里记录的 ops 重放到指定 `memory_version`，不依赖 git。
旧的三档作用域与同 key 覆盖不恢复：作用域只剩项目文件 / 全局文件，覆盖改为"新采纳 + 旧退役提案"。
代价：同一份事实有两种形态（文件里的文本、库里的索引），靠 hash 检测漂移而不是靠同步；人改文件后需要一次 reindex
dream 才恢复；schema 迁移从"补列"升级为有版本号的框架，多一套要测的东西。

**ADR-020 任务状态与入口边界。已决定，未实现（0.6）。**
0.6 加一个对话入口（`POST /ask` / MCP `sodus_ask`），v0.1 草案给 ask 和 task 各写了一套状态机——那正是
ADR-018 要消灭的"第五份定义"。决定：`lifecycle.py` 只增加两个**派生函数**，不增加可写状态表。
`task_state` 由最新 work run 的状态 + verify verdict（pass / red / unverified / failed）+ review verdict + 人工确认
算出（open / running / stalled / failed / needs_review / unverified / done），`task.status` 列只作为它的缓存写回；
`ask_state` 由 ask 的 run + `promoted_task_id` + TTL 算出。run 的状态表不变，`completed` 仍只是"进程退出 0"。
人工确认只记 `task.accepted_by='human'`，不把 `unverified` 变成 `done`——人工拍板不是验收通过（ADR-014）。
入口边界同在这条 ADR：`/ask` 只产生回答，执行要显式 promote 成 task（必须带验收标准）；`request_id` + payload hash
幂等，同 id 异 payload 返回 409，TTL 24 小时；没有推送，结果靠 `GET /ask/{id}` 与 `sodus status` 轮询，SSE 只服务
看板，不写任何活跃 DSH 会话（ADR-005 不变）；worker 环境带 `SODUS_ROLE=worker` / `SODUS_DEPTH`，HTTP 带
`X-Sodus-Depth`，worker 内禁用 ask 与派活，嵌套最多 1 层。ask 与 dream 都是 run（`kind='ask'` / `kind='dream'`），
成本、预算闸、watchdog、回退全部复用。
代价：`tdd`/`fix` 直接写 `task.status` 的地方要迁到派生函数，迁移前后要有对照测试；轮询意味着 DSH 用户要主动问
"好了没"；防递归只拦经 MCP 或带头的调用，直接拿 token 打 HTTP 的 worker 拦不住（与 ADR-005 会话锁同属建议性约束）。

## 6. 质量门槛

- `python -m pytest -q -o addopts=""`：880 条（2026-11-03，0.5.0；2026-11-08 在 0.5.1 上收集到 896 条；仓库 addopts 已含 `-q`，必须覆盖 addopts 才看得到摘要），
  覆盖解析、策略、隔离、写锁、提案/合并（真 git 仓库）、会话、自动验收、daemon 作业、成本标定、报告、计费表、
  端点/路由/配置物化、自动恢复、状态机与真实历史回归、卡住检测，以及回退规则（真起子进程，不是 mock）。
- `scripts/smoke_cli.ps1`：命令逐个 `--help` + 关键命令真实执行。
- 每个新能力都要有一次真实调用记录：0.4.0 的四条 route（relay / minimax / relay-openai / deepseek）
  各跑过一次真任务，failover 用一条指向死端口的 route 实测过（`run-90c6a47c9bae`）。
- `docs/overlap-audit.md`：同一件事被多个模块各算一遍的清单，带文件:行证据；改之前先看它。

## 7. 还没做的

已经做完、从待办里移出的（2026-11-03 校准）：

- daemon 作业队列 —— ADR-016 已实现：`jobs.py` + `pipeline` 表，`sodus tdd/review/fix` 走 `POST /pipelines`。
- UI / SSE —— 已实现：`server._sse`（`text/event-stream`）+ `ui.py` 的看板；CLI 侧 `pipeline.py` 仍轮询（0.5s），
  这是客户端选择，不是缺 SSE。
- 多写者 propose/merge —— ADR-015 已实现：`propose.py` + `proposal` 表 + `git worktree` 分支，merge 在主树写锁下做。
- 卡住检测 —— `watchdog.py` 已实现：`running` 且 N 分钟没有实质事件 → `stalled`，看板进"已停止"；
  默认 600 秒，`SODUS_WATCHDOG=0` 关闭。

还没做：

- 打包（PyInstaller / Go）。
- 多租户鉴权（现在只有 workspace 字段）。
- ~~dsh 的 `DSH_HOME` 隔离：profile 层已经在了，缺的是 dsh 认哪个环境变量。~~
  2026-11-08 校准：这条前提已被 README「已知限制」的 2026-10-21 实测推翻——dsh 认 `DSH_HOME`，headless profile
  本来就不加载全局配置，隔离无收益，所以不做。保留删除线作为历史。
- 把现有调用方迁到 `lifecycle`：`recover` / `server` / `lineage` 仍在各自判状态，清单见 `docs/overlap-audit.md`。
  已收口的是「谁写状态」（watchdog）和「失败是多少」（board 唯一计数），读方的迁移还没做。
- `sodus` 包接管各模块（现在只是入口面，模块仍在 `sodus/`）；仓库目录改名是阶段 D，单独立项。
- 0.6（`feat/sodus-0.6`，未合并）：单入口 `/ask`、任务状态派生、记忆暂存层与 dream。设计与分周计划见
  `docs/sodus-0.6-design.md`，对应 ADR-019 / ADR-020。


### Lightweight state and board presentation (0.7.0-b)

`GET /state` is a token-authenticated, read-only snapshot for panels and pets.
`sodus/state.py` queries live queued/running/stalled runs (newest 20), uncapped
running/queued counts and retained asks on each request. `asks.open` means queued,
`asks.done` means answered; it does not expire or mutate records. Today includes
workspace runs of every kind plus observed sessions, on the same local-day ledger
basis as `/cost/today` and MCP `sodus_cost_today`; `CNY` has no FX conversion and
`unpriced` counts missing prices. No per-agent expansion is built.
Today, open proposal count and pending database memory candidate count are cached
for 1.5 seconds, keyed by database home, workspace, local day and saved project.
Pending memory means proposed/retire_proposed, excluding already adopted facts and
filesystem harvest. `needs_you` follows board's 50-work-run window and capped open
proposal list; `unverifiable` is the board section count (0 or 1), not run count.
It never calls full `board_state`, git, evidence rendering or harness probes.

`sodus/evidence.py` owns per-run failure/red-test evidence assembly for `GET /runs/{id}`.
The legacy HTML board, desktop pet, statuslight, desk, and `/llm/chat` modules (`board.py`,
`ui.py`, `pet.py`, `mood.py`, `statuslight.py`, `desk.py`, `llm.py`) have been retired in
favor of the headless `/state` + CLI + MCP contract. HTTP routing, authentication and SSE
stay in `server.py`.


### 项目 handoff 控制台迁移与检查

`sodus.handoff` 只通过显式本地命令写入项目控制台。已有人工 HANDOFF.md
首次执行 `sodus handoff sync` 时，若完全没有 auto 标记，先建立同目录 `.bak-*`
原始备份，再在 `## 实时状态` 后插入机器段；缺节时在文件末尾追加并向 stderr 提示。
单边、逆序、重复标记一律拒绝。临时文件 fsync + replace 保证写入失败不破坏原文件，
人工段字节和 CRLF 保留；已有完整标记时只替换机器段。

`check` 输出 errors/warnings，ok 和 CLI 退出码只看 errors。HEAD 漂移是 warning，
因此提交控制台后正常产生的新 HEAD 不阻断检查；无自动段提示 auto_block_missing
warning 和 sync 迁移，不推断 daemon 故障。缺文件、异常标记、snapshot 无效或过期
（默认 7 天）、关键路径缺失、已有自动段时 daemon 不可用及版本不一致仍是 error。

HTTP POST 在认证拒绝之前先读取长度受限的请求体，避免未读 JSON 污染持久连接的
下一个请求，以及 Windows 客户端仍在发送 body 时连接关闭的竞争；非法长度或超限则关闭连接。
断连识别只处理既有网络断连类型，其他产品异常仍保留错误日志。

### Approved plan execution (0.8.1)

Schema v8 adds plan_node.run_id and plan_execution.feedback. Materialization claims
an approved plan as materializing, creates tasks in topological order, and records
task ids for idempotence. The daemon serializes local materialization and uses a
SQLite conditional state update to exclude concurrent execution across callers.
Execution claims executing before returning HTTP 202, checks the machine daily/
soft/family budget before every node, then starts a work run with verify_run=True
in the plan cwd (route_hint first, explicit fallback route second). Completed runs
mark nodes done. Any start/wait/budget failure marks the active node and plan failed
and leaves remaining nodes unstarted. Plan errors retain the failing node and reason;
run ids retain detailed run evidence. A completed run is the execution criterion;
it does not by itself certify a passing verification verdict.
Daemon startup reconciles orphaned planning/executing/materializing plans to failed,
retaining tasks, run ids and completed nodes; it never automatically resumes work.
POST /plans/{id}/execute and /replan inherit bearer authentication and worker depth
protection. Replan persists parent_id, version+1 and feedback, uses the configured
opus planner and existing validation collector, and never copies prior approval.
Failure recovery is an explicit replan/review/approval cycle, not implicit retry.


### 本地开发版 0.13 的增量约定

SQLite v9 只新增 `operation_request`。任务创建和编号认领位于同一事务。运行先认领目标 ID，再执行已有预算、目录锁、路由和进程启动流程。若中断发生在认领与建立运行之间，保留待核实记录。服务不会推断外部动作一定没有发生。普通任务、执行、事件、交接和产物仍是事实来源。

`GET /tasks/{id}/context` 是只读视图。工作执行与审查运行分开选择。校验要求、记录文件、输出文件和复审依据。受审范围以已记录的文件清单为限，未记录的外部输入与环境不在保证内。历史摘要兼容 16 位十六进制前缀。交接只在当前数据目录按执行 ID 定位，历史绝对路径不参与读文件。

测试和复审分别记录。TDD 的预期失败不充当正式验收，同命令重试按发起顺序取值。不同命令互不覆盖。未完成的子运行不进入复测，测试基准变化需复核。通用自动恢复跳过审查、临时问答和已经交由流水线管理的步骤。可识别的测试文件包括常规 Python、JS/TS、Go 和 Rust 测试目录或命名，不能据此保证所有自定义测试输入都已覆盖。

计划节点可以将 `deps` 中依赖交付结果的直接前驱列入 `verified_deps`。启动该节点前，逐一读取前驱对应运行的交付结论。只有全部为 `verified` 时才能启动。没有该字段的旧计划仍按执行状态推进。命令按参数逐项匹配，Python 解释器路径归一化。计划不直接执行验收字符串。额外参数或非命令要求会保守地保留在待核对列表。


### 本地开发版 0.14 的增量约定

- 厂商 CLI 自行管理推理、私有记忆、插件、MCP、上下文和权限。Sodus 管理任务更正、启动参数、计费归属、可重放的交接和结果证据。查询 `GET /capabilities` 时只做本地探测。工具或技能数量是指定位置的声明数，缺少数据时留空，不能用它推算可用权限。
- `POST /runs` 传 `continue_run` 时先校验原工作执行，按可得到的身份信息固定工作区、目录、提供方和配置目录指纹。启动后对比原生会话 ID。续接期待同 ID，分叉期待新 ID。早期执行可能缺配置目录指纹。切换提供方或 Agent 使用新执行加任务交接。适配器不保证宿主保留全部历史。
- SQLite v10 增加 `task_revision` 历史、`task.revision`、`run.task_revision`。旧记录保持版本 0 的指纹算法。修订与请求认领原子提交，工作进程领取写锁时再比对版本。执行中的任务拒绝更正。检查、复审和人工判断分别保存。临时目录、时间范围和已登记的文件清单限制了核验范围。
- `POST /runs/{id}/assessments` 在原有事件流记录申请者声明的来源、判断与证据摘要。提交者保留原件。判断目标由执行 ID、状态、需求与文件、完整交接摘要、检查及复审共同确定。要求变更后保留旧判断，不沿用它签收新成果。
- DSH 的 v4 会话回执按会话、工作目录和执行时间筛选，主请求总用量须与该次输出流相符。仅对有已知价格的官方返回逐请求估价。新会话若有明确的网关逐请求记录优先使用。续接不使用整段会话累计值。账户余额差仅作可区分的观测值，零差额与非零用量并存不推断免费。共享目录的派工时间段从个人观察合计中排除，原始导入行保留。历史回放不追写旧账。
- 估价依据为 [DeepSeek 官方价目表](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)，时区为北京时间。节假日表按 [2026 年安排](https://www.beijing.gov.cn/zhengce/zhengcefagui/202511/t20251104_4258873.html) 和 [2027 年安排](https://www.dxh.gov.cn/ZWGK/zc_zwgk/ZFWJ/TZGG/202611/t20261106_2875104.shtml) 维护，其他年份只应用周末和时段规则。价格调整或新模型需要更新资料。主请求估算未含无法分摊的标题等请求，实际扣款以账户明细为准。


[Codex 事件结构](https://github.com/openai/codex/blob/main/codex-rs/exec/src/exec_events.rs) 分开报告输入和缓存命中。[Codex 用量计算](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/protocol.rs) 将命中视为输入的一部分，Sodus 入账时拆开各项。[Claude Code 成本说明](https://code.claude.com/docs/en/agent-sdk/cost-tracking) 区分消息、当轮用量与累计费用。同一消息 ID 只计一次，终态用量替代分步合计。续接时累计美元数单独保留，不用来表示新增扣款。


### 本地开发版 0.15 的调度与恢复

- `dispatch.preview` 只检查列出的候选，复用路由、配置、预算和 Harness 适配器。显式的模型过滤以 CLI 真能发出的型号为准。每个候选同时记录 Harness、配置目录指纹、通道和计费依据。选择后传给原 `Runner`，继续走工作目录写锁、用量、检查和交接。预览签名用于发现变动，不是认证凭据，也不涵盖用户私有文件内容。
- 计划调度和单任务共用路由身份计算。显式的单任务候选派工固定一个提供方。计划节点按既有路由语义执行。计划保存 `plan.schedule` 事件，按节点预留 run ID 后才派工。重启仅对本工作区作失败对账。恢复前检查批准、任务修订、保存的调度信息和历史执行。已发出且无可确认回执的节点不会被猜测为未开始。
- 直接依赖的完整交接按 ID 加载。普通依赖和要求验收的依赖保持区别。候选调度增加的 `dispatch.selected` 事件供任务查询读取。没有新队列或第二套账本，数据库仍为 v10。
- Codex 只读回放限定到匹配会话、目录、时间窗和同一 turn ID 的完成轮次。仅记录上下文型号、推理档位、提供方、CLI 版本和宿主套餐字段。不保存该回放中的提示、回答和账号标识。


Codex 续接可能在 `turn.completed` 中返回累积用量。仅在会话、目录、轮次和时间范围匹配，且每步累计差都与独立的单请求用量一致、CLI 数字等于累计值或当轮值时，按当轮增量记账。仅刷新额度时重复的计数不累加。若底稿不足，回执标为 `usage_scope=unconfirmed` 或为空，不猜测增量。旧运行用 `debug capabilities --run-id` 只读重算可核对的当轮值，`recorded_tokens` 保留原统计。


### 0.16 原生入口与输入类型

**保持职责边界。** Pi 管理账号、提供方与资源，Sodus 用一次性 JSON 进程获取会话头及最终消息。需要双向交互时再评估 [Pi RPC](https://docs.pi.dev/latest/rpc)，当前没有长驻 RPC 控制器。Antigravity 采用单轮 JSONL 输入，避免长文本经过命令行。最终结果负责结算，工具步骤只作执行证据。以下三个参考方向沿用已有调度和账本。

| 参考项目 | Sodus 中的取舍 |
|---|---|
| [Magpie](https://usemagpie.ai/docs/integrate) | 复用现有只读观察器。请求目标、网关实际模型、宿主报告值、估算和实扣需要分别取证，不能把回环网关视为本地推理 |
| [CC Switch](https://github.com/farion1231/cc-switch) | 切换提供方由外部工具或宿主完成。Sodus 将部分原生配置的文件大小、修改时间、文件标识加入路由指纹。预览锁定后若配置变化，重新预览。该检查不读取认证文件，也无法识别保留文件元数据的修改或网关内部切换 |
| [Cherry Studio](https://github.com/CherryHQ/cherry-studio) | 将本地模型和远端服务视作独立候选，按已声明的费用来源筛选。只有确认推理实际落在本机时才配置为 local |

**本轮仅开放文本。** `AgentSpec.input_kinds` 描述 Sodus 适配器验证过的输入形式。即使模型本身支持图像，也不能通过只实现了文本的适配器发送图像。派工令牌、任务描述和交接正文中不嵌入原始媒体。

**未来接入条件。** 有实际需求时，先补充可核验的文件引用、媒体类型、大小、内容摘要、可读取的范围和可否上传的约束。再匹配宿主与具体型号的共同能力。不兼容时在发送前失败。远端异步生成须持久化外部任务 ID、取消规则、产物校验和实际计量单位，重启后先查询原任务。未实现上传、视频轮询或按秒结算。


### 0.17 并发与恢复

`scheduler.py` 与 `db.py` 复用工作执行 ID。SQLite v11 新增 `run_schedule` 及状态索引。即时运行在同一个写事务中创建运行、取得目录锁并检查并发。延后运行先保存调度参数，完成派工记录后转入 waiting。后台按提交时间寻找可执行项，在一个 SQLite 写事务里同时绑定目录和名额。配置中不保存凭据，启动时重新加载并复查。提供方切换也须通过目标通道的并发检查。实际模型尝试结束后释放名额，验证环节仍可保持写锁。

等待任务的恢复以持久状态为准。仅 waiting 的执行可以再次领取。进入 active 之后若有中断，后台首先确认原执行者以及已记录的子进程 PID 是否仍存活。确认原工作进程退出后，记录可发现的产物并将执行标记为失败。进程存活判断依赖本机进程号，重用进程号可能让恢复保守地等待。它不能确认外部服务器上的操作状态。进程启动与 PID 落入数据库之间仍存在时间窗，远端副作用需要独立回执。不能承诺任意外部动作恰好执行一次。

测试入口为 `tests/test_scheduler.py` 和 `tests/test_queue_restart.py`。后者在临时目录主动退出自己的测试父进程，再启动隔离服务，验证仍存活的子进程和后继任务没有同时写入。


### 0.18 项目归属与接力证据

保留现有目录注册表。新版本接受显式 ID 和附加目录。SQLite v12 的 `project_link` 是工作区内按任务或执行追加的归属记录，不复制原始会话、产物与费用。撤销写入 auto，先回到任务归属，再回到路径推断。目录匹配使用规范化路径的最长前缀，独立项目同名或同根时避免任选。当前只做单次执行级别的归属，暂不将同一次请求按主题拆分。

项目聚合复用账本、检查历史和外部判断的存在性。独立记录实际执行、最近的验收事件、产物类别和价格来源。不存在检查、验收证据过期、执行失败或时间窗内没有活动分别处理。洞察供定位证据，不自动改变任务状态，也不写入个人记忆。需要当前有效的验收结论时再读取该任务的完整证据。

原生 Codex 模型家族从本机已选配置读取，实际调用以会话或服务回执为准。选择异源审查者要求双方都能识别且家族不同。计划评审的固定通道已移除，启动失败要清除之前的评审结果并记录 review_failed，避免旧结论继续用于批准。

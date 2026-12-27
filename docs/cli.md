> 产品名 Sodus。命令一律写 `sodus`；从 nodus 迁移见 [sodus-migration.md](sodus-migration.md)。

# Sodus CLI

## 让受管 Claude Code 读取指定资料并交付文件

在个人 Sodus 配置 `config.json` 中，将以下条目合并进已有的 `harnesses.claude`。只使用你确认过的提供方名称和本机路径。示例中的 `provider` 是提供方 ID，可能和路由名不同。

```json
{
  "harnesses": {
    "claude": {
      "file_access": [{
        "cwd": "D:/Projects/Orders",
        "provider": "example",
        "read": ["D:/References/input.txt"],
        "edit": ["report.txt"]
      }]
    }
  }
}
```

仅在工作目录与提供方都匹配时，受管 Claude Code 的普通工作执行获得额外规则。资料使用绝对文件路径，输出使用工作区相对文件路径，父目录须已存在。不要填目录、通配符、隐藏凭据、链接或跳转路径。删除条目即可撤销后续启动的额外权限。已启动的子进程不会自动获得或收回规则。

规则作用于单次启动，不改全局 Claude 配置，不额外开放 Shell。它是宿主原有权限上的补充，不能收窄已有权限，也不能覆盖宿主的拒绝项。原生宿主、只读执行及审查不继承这些附加规则。排队期间配置变化需要重新核对。运行中有权限拒绝时，在交接和状态回执核对实际产物；即使进程返回成功也需确认最终要求。

> 24 个顶层命令，`sodus --help` 一屏读完。低频命令和诊断命令收在 `sodus debug` 下，
> 统计报表收在 `sodus stats` 下。旧名字都还能用（隐藏别名），只是不列在帮助里。

## 顶层命令

### 从一句“接手项目”开始

已知项目名称时可直接运行 `sodus handoff take "订单工具" --check --json`。默认不输出原话。`--check` 会校验非空交接、Git 提交和已选段落，信息不足时以非零退出并保留诊断。普通非 Git 目录不要求提交号。遇到 `conflict` 先核对交接前言、自动区和实际 HEAD，不能只取其中一项。通过仅代表这些检查成立，不能保证历史决定齐全或代码已经验收。没有关联选段时，0/0 不代表已经读过原对话。

在当前用户的电脑上，先用 `sodus handoff take "订单工具" --json`。只需提供已登记的项目名或完整项目 ID，可以从父目录调用，无需后台、模型或联网。返回的目录、Git 状态依据、交接预览和原话数量帮助判断下一步。未登记时，先在项目目录确认或创建 `HANDOFF.md`，再运行 `sodus handoff register . --name "订单工具"`。同名项目需用 ID。

将仓库中 `skills/sodus-takeover` 目录或 Python 安装目录下 `share/sodus/skills/sodus-takeover` 放进支持 Agent Skills 的用户技能目录，例如 `~/.agents/skills/`。新 MCP 连接也会提示本机命令。宿主能否加载技能及执行本机命令仍取决于它的实际配置。发现本机不可读时，将本机进度标为待核实。远端主线和最新发布可能落后于正在开发的分支。

需要固定一项容易丢失的决定时，在本机使用 `sodus handoff pin "订单工具" --session <完整的Codex会话UUID> --quote "只统计每个订单最后一条记录仍为已付款的订单"`。选取用户消息中唯一出现的连续原文，保留否定词和条件。可以重复传入 `--quote`。每项目至多 12 段，每段 8 到 600 个字符，跳过超过 1 MiB 的单条日志记录。仅限经过允许的本机 Codex 用户消息，不能从助手、工具或其他项目取段。只有会话从未分配的项目直接父目录开始、且已核对选段归属时才加 `--shared-parent`。选择前自行检查敏感信息，不要将密钥传入命令行或提交到仓库。模式检查无法识别所有秘密。

索引只保存在当前 Sodus 工作区的本机目录，记录原生日志位置、校验摘要和选段范围。按名称确认目录后加 `--quotes` 才显示原文。校验通过只证明这段字确实出现在原始记录中，不能证明完整语义或授权仍有效。日志缺失、目录归属变动或选段无法核实时检查来源。用 `sodus handoff unpin "订单工具" --session <UUID>` 移除该项目中指向这段会话的引用，不动原会话。

### 找回原生会话

指定目录时，Codex 与 Claude 记录在首次确认属于其他工作区后停止读取。覆盖状态仅描述本次查找，无法识别目录的文件仍需处理；它不代表所有会话文件都完好。

在项目目录执行 `sodus debug sessions --cwd . --query "订单统计" --json`。需要时加 `--vendor codex`、`--vendor claude` 或 `--vendor dsh`。限定目录按当前文件夹匹配，包含其他项目的共同父目录不会自动扩大为搜索全部子目录。命中范围包括标题、完整会话编号和前 40 条可见消息。JSON 不含正文，标题可能来自用户第一条消息；分享前请检查。

`coverage` 按来源报告可读记录、空目录、缺少存储位置、部分可用或读取失败。遇到 `partial` 或 `unavailable` 不要据此声称从未讨论过。只有任务执行记录而没有可用原文时可加 `--no-orphans` 排除这些占位项。相同会话用于多轮工作时显示最新一轮。同一 ID 位于不同目录时先区分目录，避免附错标题。

受管 DSH 与日常 DSH 使用不同主目录时，额外找回仅限本工作区已有回执且宿主目录身份、会话编号和工作目录都匹配的记录。没有身份回执的旧记录仍可能需要手动定位。

### 排队与复核

`sodus run <task-id> --route auto --queue --review --cwd <directory>` 在提交时选择执行路线并固定复核人。也可以提供已确认的路线或具名候选。MCP 对应 `sodus_run` 的 `queue` 和 `force_review`。显式要求复核时，即时和排队任务都需等到独立复核接受；自动建议的非强制复核仍可稍后返回。复核通过也要另查任务的实际交付证据。

仅已获后台授权的执行者可排队。仅按请求使用的订阅、只允许手动调用的中转及既有自动化策略不会因排队获得新权限。自动选择只在提交时进行。重启恢复前核对工作目录、任务修订、通道身份和复核计划；发生变化时停止并报告，避免更换付费账户或漏审。不能与提案工作树、澄清或同步等锁组合。

| 命令 | 干什么 | 例子 |
|---|---|---|
| `sodus context` | 所属项目、近期活动、交接建议和服务能力 | `sodus context --days 14` |
| `handoff` | 项目接力控制台 | `sodus handoff show --json` |
| `sodus up` | 后台起 daemon，关终端不断 | `sodus up` |
| `sodus down` | 停掉本机 daemon | `sodus down` |
| `sodus status` | 最近探针 + 今日用量 + 余额 | `sodus status` |
| `sodus doctor` | 检查状态目录、令牌、数据库、后台版本、可用 Agent 与会话 | `sodus doctor` |
| `sodus task "目标"` | 建任务，打印 task-id | `sodus task "修 README 错别字" --accept "pytest 绿"` |
| `sodus run <task-id>` | 给任务派一次 run 并跟到底 | `sodus run task-abc123 --route auto` |
| `sodus runs` | 列 run | `sodus runs --task task-abc123` |
| `sodus show <task-id> [--run-id ID]` | 按任务读取交接，默认取最新工作执行 | `sodus show task-abc123` |
| `sodus show <run-id>` | 一个 run 的原始记录（JSON） | `sodus show run-abc123` |
| `sodus proposals` | 待合入的提案 | `sodus proposals --all` |
| `sodus merge <id>` | 把提案合进主树 | `sodus merge prop-abc123` |
| `sodus reject <id>` | 丢弃提案和 worktree | `sodus reject prop-abc123` |
| `sodus verify` | 跑检测到的测试命令 | `sodus verify --cwd .` |
| `sodus review <run-id>` | 跨 agent 审查一次 run | `sodus review run-abc123` |
| `sodus audit` | 对一批运行逐一审查 | `sodus audit --task task-abc123 --since 7d` |
| `sodus stats` | 今日概览：花费、用量、缓存命中 | `sodus stats` |
| `sodus mcp` | stdio MCP server（Claude Code / DSH 接） | `sodus mcp` |
| `sodus serve` | 前台跑 HTTP daemon | `sodus serve --port 4199` |
| `sodus migrate-home` | 把 `~/.nodus` 复制到 `~/.sodus` 并校验；默认 dry-run，`--apply` 才落地 | `sodus migrate-home` |
| `sodus debug <name>` | 31 个低频/诊断命令，见下 | `sodus debug lineage ses-abc123` |

## 项目上下文与归属

```powershell
sodus context
sodus context --all --days 0
sodus context --project example --days 14
sodus handoff advise --cwd . --json
```

`context` 默认用调用者目录匹配已登记的项目，不扫描整台机器。`--all` 只列当前登记项目的 ID、名称、目录数、执行和用量覆盖，另列共享与未归属部分。记录属于当前工作区。按执行的开始时间计入最近若干天，0 表示全部历史。这些统计只覆盖通过 Sodus 产生的工作执行，不代表个人全部工作量。问答、计划、审查子进程、仅被观察的宿主会话及模型私有历史不在该口径内。

### 登记与纠正

```powershell
sodus handoff register ./app --name example --extra-root ./library --extra-root ./notes
$id = sodus task "检查兼容性" --project example --request-id check-01
$preview = sodus debug project-link $id example --dry-run | ConvertFrom-Json
$preview.affected_runs
sodus debug project-link $id example --expect $preview.preview
sodus debug project-link run-… shared
sodus debug project-link run-… auto
```

- 现有 `projects.json` 仍可读。旧登记通过规范化主目录得到确定性 ID，下一次登记时保存。移动目录时保留原项目 ID。重名项目请用项目 ID。
- 再次指定 `--extra-root` 会替换原附加目录清单，省略时保留，`--clear-extra-roots` 清空。附加目录只认归属，不扩展远程交接读取白名单，也不赋予写权限。
- 当前归属依次采用执行纠正、任务纠正和路径匹配。最深匹配优先，同一深度多个项目归入 shared。未匹配时归入 unassigned。每条执行只入账一次。纠正仅追加映射，原执行和费用不变。`auto` 撤销本层覆盖。映射和目录规则会影响重新查询历史时的分类。
- 本地 `handoff advise` 也能预览未登记项目。它检查目录中的交接线索和最多 100 条本地 Git 提交日期，不注册项目，不读取提交正文。出现 `inspect_existing` 时先查原有交接位置。无交接且近期在多个日期持续工作时才建议创建。有旧快照时先核对时间和后续提交。一次高用量不构成建档理由。
- `insights` 每项有依据、反例与下一步。按给出的 ID 用 `sodus show` 核对。执行成功不表示已验收，缺少记录也不代表用户疏忽。文件信号按单次执行内出现过的类别去重，一次工作可以同时涉及代码和测试。用量是记录值，未定价单列，货币和依据分别汇总。

## 找回与收尾

```powershell
sodus work --project example --query "兼容"
sodus work --project example --session session-… --view all
sodus work --unassigned --query "兼容"
sodus work task-… --json
sodus show task-… --run-id run-… --full-handoff
```

- 默认查当前目录唯一匹配的项目，按最近的匹配执行排序，包含显式指定项目但尚未启动的任务。每页 10 项，用 `--limit` 调整到 1 至 50 项，用 `--offset` 跳过已有结果。翻页期间有新活动时建议从头刷新。
- 每张卡指向一项任务。查看执行次数、分组后的会话、证据数量和下一步。`--query` 支持显式标题片段、完整任务或执行 ID。由目标自动生成的标题隐去且不参与搜索。会话键按工作区、Harness 提供方、原生 home 或提供方及会话 ID 计算，仅用于检索。续接仍需同一任务的 `continue_run`。
- `historical=true` 表示该筛选内的最后一次执行之后还有其他工作。用卡片中的 `inspect` 追溯这一次，再单独查最新任务。不要根据历史片段重试或覆盖后来进度。精确查询任务 ID 时默认显示所有状态。
- `--unassigned` 限本机使用，需要标题或 ID 查询、或已知会话键。只返回未归属工作，隐藏标题、路径和自由文本。先按 ID 核对，确认临时目录里的任务确实归该项目，再按上节预览。使用 `--expect` 时受影响的执行或归属发生变化会拒绝写入。撤销时将同一对象的目标设为原回执的 `previous`，再次预览。老脚本不传这两个选项仍直接生效。
- 交付状态、外部判断与列表可见性分别呈现。`review_closure` 提醒核对收尾。外部判断有效仍可能缺机器检查。用 `debug assess` 补充已有验收依据，用 `debug revise` 追加新要求，均不由归档替代。

### 归档、延期和恢复

```powershell
$id = 'task-…'
$action = @('work', $id, '--archive', '--reason', '已核对输出，保留记录', '--json')
$preview = sodus @action | ConvertFrom-Json
$preview
# 核对涉及的项目、修订和执行后应用同一份预览
sodus @action --apply $preview.preview
sodus work --project example --view archived
sodus work $id --restore --reason "继续跟进"
# 对另一项活跃任务预览延期
sodus work task-… --defer-until 2028-01-05T09:00+08:00 --reason "等待样本" --next-step "检查新样本"
```

- 每次操作只针对一个确切任务，影响该任务的当前进度。恢复和延期同样需要在原命令后加 `--apply` 和对应的预览值。变更理由会保留在本机，并在精确任务查询的 `filing.history` 中可见，请勿写入敏感内容。工作进程不能执行这些操作。
- 归档和延期只影响日常列表与项目待办提醒，原始执行、机器检查、费用和任务状态不变。`--view all` 显示全部，`--view deferred` 查看延期项。延期到期后下次查询会自动显示，不会触发模型、定时提醒或派工。
- 新执行、修订、已记录的检查或判断变化、可验证的材料失效等会使旧决定失去效力。正在排队、执行、持有写锁或由活动计划管理的任务禁止归档。归档操作使用 SQLite v13 新增的追加表，升级前停止旧服务并备份。
- 只覆盖当前工作区已有的 Sodus 记录。没有登记过的文件、宿主内直接进行的聊天和外部验收文件原件不会被自动收集。检查指纹符合记录不证明外部材料仍可找到。

## 交接与重放

- 只保存时使用 `sodus task "目标、最后修正和下一步" --title "标题" --accept "验收条件" --request-id 编号`。跨会话传递打印出的任务 ID。已有任务但无执行时，`sodus show task-…` 返回 `delivery=open`。查进度无需调用 `run`。
- 取指定工作执行的完整交接用 `sodus debug handoff run-… --scope run`。默认 `--scope task` 按原约定取任务最新一份交接。缺失、摘要不符或不属于当前工作区时不读其他轮次。任务上下文中的交接正文超过 4000 字符时标记 `truncated`。
- `task` 和 `run` 可分别传 `--request-id`。编号在工作区和操作内唯一。同一编号仅用于原请求的相同内容。已完成认领时返回原 ID，不同内容返回冲突。首次派工尚未建立执行记录或意外断开时先核实状态，再决定是否用新编号。没有编号时沿用逐次创建语义。
- 真正运行时，明确指定的路由不再触发全候选评分。显式档位优先，随后使用选定路由和本地配置。使用 `--route auto` 才让策略选择执行者。指定 `--review` 时，无法规划复审就拒绝启动。需要人工确认的取舍与测试结果分别记录。

### Harness 接入

1. 安装要使用的厂商 CLI，先确认它本身能工作。在同一系统用户下运行 `sodus debug capabilities`。只读探测不拉起模型，`installed` 仅说明找到了启动入口。版本只在能读到匹配的本地包元数据时显示。权限、登录、额度和实际可调用的工具仍需分别验证。
2. 已有托管路由继续生效。个人配置按厂商单独启用。在 `$SODUS_HOME/config.json`（默认 `~/.sodus/config.json`）合并需要的行即可。未列出的厂商保持原样。

```json
{
  "harnesses": {
    "codex": {"native": true},
    "claude": {"native": true},
    "dsh": {"native": true},
    "opencode": {"native": true},
    "pi": {"native": true},
    "agy": {"native": true}
  }
}
```

3. 用 `sodus debug capabilities --route native-codex` 检查具体配置。明确选择 `native-codex`、`native-claude`、`native-dsh` 或 `native-opencode` 才会走个人入口。可以单独授权默认宿主参与自动选择，详见下文的订阅与派工设置。请勿为原生路由设置同名自定义端点。沿用厂商的无交互权限，可能无法执行需要弹窗批准的操作。各 Harness 自己可能写会话与缓存。托管的 Codex 和 Claude 使用独立配置，DSH 和 OpenCode 可能本来就共用个人目录。
4. 非默认目录用单个厂商条目中的 `home` 指向已有绝对路径。其次读取 `CODEX_HOME`、`CLAUDE_CONFIG_DIR`、`DSH_HOME`、`OPENCODE_CONFIG_DIR`，最后使用常规位置。DSH 优先查找 PATH 中的 `dsh`，可用 `SODUS_DSH_BIN` 指定程序或 JS 入口，JS 入口支持 `SODUS_NODE`。原生 DSH 当前仍需要现有密钥配置中的 `DEEPSEEK_API_KEY`。Sodus 不复制宿主的私人记忆和其他提供方的密钥。扫码登录、插件和依赖外部环境变量的 MCP 在无交互模式下可能不可用。
5. 派工会触发实际模型调用。用 `sodus run task-… --route native-codex --cwd .` 启动新会话。要续接已记录的工作执行，用 `sodus run --continue run-… --note "继续检查第二组样本"`。未经确认的原生会话不会回退到新的提供方。个人会话文件可用 `sodus debug resume codex:… --route native-codex --note "…"`，默认分叉，追加到本人会话需显式 `--in-place`。DSH 不支持原生分叉。OpenCode 可按 run 续接，未接入个人历史扫描。
6. 用 `sodus debug capabilities --run-id run-…` 读取执行证据。配置目录指纹相同只说明路径相同。会话 ID 相同仍可能发生厂商上下文压缩。工具列表、实际调用、缓存用量分开看。模型别名不足以确认具体日期版本，无法传给 CLI 的 DSH 型号或推理档位会被拒绝。

### Pi 与 Antigravity

两条路径可以单独用。宿主通过 MCP 查询 Sodus 不需要为 Sodus 派工另选模型。反向派工需在对应厂商的 `harnesses` 条目中显式设置 `native: true` 和 `model`。只有 `native` 时入口处于待配置状态，调度预览会显示 `model_not_selected`，不会从宿主默认值中猜一个模型。

| 入口 | 型号来源 | 交互方式与约束 |
|---|---|---|
| `native-pi` | `harnesses.pi.model` 填 Pi 已配置的完整 `provider/model` | [Pi 官方安装](https://pi.dev/)。单次 JSON 进程，提示从标准输入传入。按原生 ID 续接。配置目录依次为 `home`、`PI_CODING_AGENT_DIR`、`~/.pi/agent`。只读任务关闭扩展与 MCP，仅留读文件和查找工具 |
| `native-agy` | `harnesses.agy.model` 填当前账号可用的精确模型 ID | [官方安装](https://antigravity.google/docs/getting-started/?app=antigravity&tab=cli)。使用 [双向 stream-json](https://antigravity.google/docs/cli/headless/)。先检查 `agy login --status`，未登录时不会投送正文。沿用标准用户目录，启用沙箱，只读任务使用 plan 模式 |

```powershell
sodus debug capabilities --route native-pi
sodus debug capabilities --route native-agy
sodus debug dispatch native-pi native-agy
sodus debug dispatch native-pi --billing local --input-kind text
```

两条路径均要求进程成功退出、收到终态、非空最终文本和会话 ID。续接只接受完整 UUID，不使用最近会话，也不能原生分叉。受限于宿主事件，部分回执可能没有模型或费用字段。模型选择和登录信息分别由用户配置、宿主维护，Sodus 不复制认证文件。

**只使用本地模型。** 先在 Pi 中连接已核实的本地推理服务，设置对应的完整型号。若只允许这一路由，将 `routing.allowed_providers` 设为 `["native-pi"]`，并把 `routing.billing.native-pi` 声明为 `local`，同时设置匹配的默认路由和规划路由。候选预览可再用 `--billing local` 限制。请单独核对模型实际位置。回环地址也可能是外部中转的入口。`local` 是路由声明，Pi 的 `--offline` 关闭启动时联网操作。这些设置均不提供系统级断网保证，宿主插件、MCP 和远程回退策略仍需单独核实。

### 修订与外部验收

- `sodus show task-… --full-handoff` 读取完整交接。可用 `--run-id` 指定执行。默认 4,000 字符只限制预览，摘要不符时不会放行正文。
- `sodus debug revise task-… "同时保留原文件名" --expected-revision 0 --request-id archive-02` 将更正追加到当前任务。可选 `--accept` **替换**验收要求。版本取自 `task.revision`。正在执行、请求号冲突或版本不符时先重读。旧执行保留原状态，当前交付会显示 `stale`。
- `sodus debug assess run-… --source external --verdict accepted --reason "独立抽检 20 个原文件名均保留" --evidence ./result.txt --request-id audit-01` 记录本地已有的人工或外部判断。来源可用 `manual` 或 `external`，结论可用 `accepted`、`rejected`、`inconclusive`。仅存证据文件 SHA-256、理由与归属信息。请自行保留证据原件，理由中不要写敏感内容。来源为提交者自述，未签名。使用 `sodus show task-…` 核对 `assessments[].current`，它只表示判断所针对的交付指纹仍匹配。接受不会补齐机器检查，拒绝会提示复核。

### 通道与费用

以下是 `config.json` 的可选局部示例。示例限制只允许当前明确确认仍有包含用量的端点，使用前换成实际的提供方名称。

```json
{
  "routing": {
    "default": "example-route",
    "allowed_providers": ["example-provider"],
    "billing": {"example-provider": "subscription"},
    "included_only": true,
    "included_available": ["example-provider"]
  }
}
```

`allowed_providers` 限制实际提供方，首次执行和回退均检查。空数组不允许派工。`billing` 只记录用户声明的 `subscription`、`credits`、`api`、`relay` 或 `local`，未声明记 `unknown`。开启 `included_only` 时，只允许 local 和同时列在 `included_available` 的 subscription。未知或额度用尽时移出该列表。限制模式不自动调用外部需求澄清或 Jev 辅助评分。现有费用与预算检查仍生效。

这些字段不查询账户余额、不改变厂商登录方式，也不能把中转请求转换为订阅内调用。未设置限制时沿用原通道配置。若无法核实，直接在当前会话工作并只用任务交接。

## 后台版本与审查结果

升级后用 `sodus doctor` 核对 CLI 与正在运行的 daemon。服务离线时该项允许通过。版本不匹配时，`doctor` 返回非零，`sodus up` 复用已有服务并显示警告。确认任务和流水线空闲后，依次运行 `sodus down` 和 `sodus up` 加载新版。

`sodus review` 退出码为 0 表示审查接受，1 表示审查失败或结果无效，2 表示审查完成且要求修订或拒绝。`--dry-run` 成功仅表示能生成审查请求。审查记录中的 `ok` 表示是否获得有效结论，判断通过还需 `verdict=accept`。审查进程失败或等待超时后，原文保存在 `review.json` 的 `raw_reply` 字段中，供排查使用。

`sodus audit` 接受一组运行 ID，重复 ID 只审一次。按条件选择时，`--task` 先限定任务，再从 `/runs` 返回的最近 50 条记录中选择已完成的工作运行。`--failed-only` 改选失败运行，`--since` 接受 `7d` 这样的正整数天数。自动筛选会跳过审查子运行。每次审查使用任务级证据。

只要有一个目标未完成审查、审查结果无效或未获接受，批次就返回 1。其余目标仍会继续审查。全部接受返回 0。筛选结果为空时也返回 0 并显示 `No runs to audit`，要求必须有覆盖的调用方应另行检查目标数量。

## stats 明细

| 命令 | 干什么 | 例子 |
|---|---|---|
| `sodus stats cost` | 标定单价，以及和账单的漂移 | `sodus stats cost --runs 10` |
| `sodus stats usage` | 按日/月/全部 × route/model/provider/agent 的用量与成本 | `sodus stats usage --period month --by model` |
| `sodus stats bench` | 在 `eval/tasks` 上给一个 route 打分 | `sodus stats bench --route opencode-glm` |
| `sodus stats balance` | 中转站余额 | `sodus stats balance` |

## 隐藏别名（脚本不用改）

- `sodus cost|usage|bench|balance` ≡ `sodus stats <name>`，参数和输出不变。
- `sodus debug` 里的 31 个命令也都能直接敲：`sodus lineage`、`sodus report`、
  `sodus probe`、`sodus sessions`……和 `sodus debug <name>` 是同一个 handler。
- 这些名字不在 `--help` 里显示，但解析行为和以前完全一样。


### Memory consolidation and rollback (0.6)

```powershell
sodus memory dream --dry-run --json
sodus memory dream --now --limit 50 --json
sodus memory reindex --project .
sodus memory rollback --to 2 --project .
```

`dream --now` plans, extracts and counts evidence into staged candidates. The daemon
runs consolidation when no queued/running run exists, once per local calendar day
(persisted per workspace, including failed attempts). It then applies human-approved
adoptions/retirements through the same journalled L3 writer. Extraction uses
`routing.dream` (fallback `routing.default`); `memory.dream_daily_tokens` defaults to
100000. At the daily token ceiling no new batch starts; an ongoing run is not killed.
Failures are logged and do not stop the daemon. The scheduler checks every 300 seconds.

Rollback replays recorded ops through the requested global memory version for the
selected project's AGENTS.md, including the initial marker baseline, then performs
a new apply: versions keep increasing and old batches remain intact. Other sections
of the file are preserved. Invalid/unrecorded versions are rejected. Manual marker
drift refuses writes with a request to run `memory reindex` first. Rollback does not
require git. Versions predating recorded history cannot be reconstructed.

The memory board exposes candidate status, independent evidence count, and
adopt/reject/edit/retire actions. Edits carry evidence to the replacement candidate;
stale versions return HTTP 409 and ask the operator to refresh. Approval queues the
L3 change for the daemon; it never allows a model to approve its own facts.

### mcp install

`sodus mcp install --host codex|claude|dsh|opencode` 配置 MCP 宿主；可逗号分隔或重复 `--host`。`--check` 检查状态，`--uninstall` 删除 Sodus 条目，`--dry-run` 预览。

### Plan generation and approval (0.7.0-c2a)

- `sodus plan new <goal> --cwd PATH [--accept COMMAND] [--route ROUTE] [--wait|--no-wait]`
- `sodus plan review <id> [--route ROUTE]` starts a separate review session. Selection follows an explicit override, then configured `routing.plan_review`, `routing.planner` and `routing.default`. An empty selection or `auto` is rejected. The review returns its actual selected route. A new session does not establish a different model family.
- `sodus plan approve <id> --by human` requires an approving review. Approval requires interactive CLI with both stdin/stdout TTY. It shows id, status, review verdict and the first 12 hash characters, then requires the exact plan id; mismatch or EOF cancels. `SODUS_ROLE=worker` / `SODUS_RUN=1` processes are rejected.
- `sodus plan show <id> [--json]` / `sodus plan list` show status, run and review.

Start the daemon with `sodus up`. New and review use daemon HTTP;
generation waits by default, while `--no-wait` returns immediately
after run submission. Failures persist with errors; repeat `new` for a fresh attempt.
Approval runs locally via `plan.approve(id, "human")`, retaining hash/HEAD/AGENTS/validator checks. HTTP `POST /plans/{id}/approve` is disabled (403 `approve_requires_cli`).
Validate, import, show and list run locally; import writes directly to local SQLite
as a transitional behavior.
Set `routing.planner` explicitly, or select a concrete `routing.default` for both roles. Without a selection, `sodus setup` explains the missing role and no planning worker is launched.
Planning/review request read-only behavior but do not enforce a filesystem sandbox.

`mcp install` 默认包含 opencode；`--opencode-config PATH` 覆盖其配置路径，也支持 `OPENCODE_CONFIG` / `XDG_CONFIG_HOME`。详见 [MCP 文档](mcp.md)。

## 项目接力控制台

`sodus handoff` 无需启动 daemon；项目根优先取 git root，否则取 cwd。
默认文件为根目录 `HANDOFF.md`；用户配置 `handoff.path` 可设相对项目根或绝对路径。

```text
sodus handoff init [--force]
sodus handoff show [--json]
sodus handoff append "完成阶段验收" [--section 最近变更]
sodus handoff sync
sodus handoff check [--json]
sodus handoff list [--json]
```

`init` 默认拒绝覆盖；`append` 在已有二级标题节追加日期 bullet 并刷新
`snapshot_at`。写文件采用临时文件 + replace。`sync` 仅替换
`<!-- sodus:auto:start -->` 与 `<!-- sodus:auto:end -->` 之间的机器段，
包含 HEAD、标签、分支、后台版本与 PID、项目工作记录及预算族上限。
SQLite v12 起，主目录的执行统计与 `context --days 0` 使用同一套归属规则。追加目录和隔离执行可计入，工作执行以外的审查不计入。同一任务只计一次。`tasks_summary` 记录原始任务状态，查看归档和延期请用 `work`。未登记的目录只汇总按目录匹配该根且没有明确归属的工作。同步不会新增读取权限。

首次对无标记的已有文件执行 `sodus handoff sync`，会先在同目录备份为
`HANDOFF.md.bak-*`，再在“实时状态”标题后插入标记；缺少该节时追加到末尾并在 stderr 提示。
不完整、逆序或重复标记仍拒绝执行。原子替换保留人工段、原有换行（包括 CRLF）和 snapshot。

`check` 检查文件、snapshot（默认 7 天，可配 `handoff.max_age_days`）、HEAD、
关键路径和 daemon 版本。检查器支持 `## 关键路径` 和 `## 关键路径与真实状态`，包括数字编号和全角括号说明。项目根目录是本地相对路径的基准。可用反引号单独列出文件、目录，或用 Markdown 链接声明目标。混合状态段正文中仅提及文件简称时，建议改用明确的链接或带目录的文件路径来启用检查。围栏代码示例、网络链接和纯页内锚点会跳过。结果包含 `errors` 和 `warnings`。
HEAD 漂移（包括正常提交后的祖先 HEAD）为 `head_mismatch` warning；无自动段时为
`auto_block_missing` warning，提示先运行 sync 迁移，不报 daemon_unavailable。
缺文件、异常标记、snapshot 无效/过期、关键路径缺失、有自动段但 daemon 不可用或版本不一致仍为 error。
`ok` 和退出码仅由 errors 决定：无 error 返回 0，否则 1。
`sync/check` 仅尝试读取 daemon，不会自动启动。`list` 从当前 cwd 和现有 DB 的
task/run cwd 去重，只输出元数据；DB 不可用时退回当前项目，不创建正文库或缓存。
旧逐 run 交接仍为 `sodus debug handoff <run>`。

HTTP 只读 `GET /handoff?cwd=...`、`GET /handoffs`、`GET /handoff/check?cwd=...`
均需 bearer token；cwd 必须解析到当前或已有 task/run 的项目根。
相对控制台路径禁止通过 symlink/上级路径逃到项目外；显式绝对配置路径由用户信任。
不提供写端点、内容聚合或自动 hook。

## 首次接入和权限

`sodus setup` 在本机检查工具和接入设置。技术详情见 `sodus setup --json`。找到程序、已写入设置、成功登录、模型可以调用、任务获得验收是分开的证据。默认不会向模型发送数据。

新安装未绑定默认执行工具。指定具体的 `routing.default` 后，未单独设置的规划工具会沿用它。规划和复核需要支持只读的入口。不要用 `auto` 充当具体规划者。原来的自定义名称和已选择的角色不需要重命名。

在 `routing.usage` 中按提供方标明用途。明确指定 `interactive` 会阻止非交互执行，`manual` 只允许直接运行。订阅用于排队或后台工作时，必须同时有 `background` 使用资格和 `routing.included_available` 中的额度确认。额度不构成后台授权。变更后旧预览和排队选择失效。以供应商允许的范围和账户实际余量为准。

受管 Codex 默认限制在工作区内写入，只读时请求只读沙箱。受管 Claude Code 遇到未获许可的操作将拒绝，受管 OpenCode 不再自动同意操作。只读任务对 DSH、OpenCode 会拒绝启动。规划目录隔离失败时保留原件，不退回原目录执行。配置或目录锁不能取代操作系统的安全隔离。

### 配置一个工具

```powershell
sodus setup --host codex
sodus setup --host codex --apply <刚才显示的预览码>
sodus setup --host codex --check
sodus setup --undo
```

把 `codex` 替换成需要接入的工具名称。首次只接入一个工具时，新建的配置只允许查询和记录。已有的设置保持原样，连接现有账户前先检查其权限。检查会启动预期的本机连接程序进行握手，不调用模型，也不能证明外层工具已加载。验证后新开会话试着保存一项工作，再让另一个会话从相同目录找回。

需要在某个项目中允许后台执行时，先核实账户允许的用途、可用额度和提供方。在该项目中运行 `sodus setup --host codex --workspace . --billing subscription --included --background` 可预览绑定和范围。只在确认订阅允许后台使用且额度可用时选用此组合。其他计费方式不加 `--included`。确认配置仍需附上匹配的预览码。此向导不替换已有的其他通道和定制策略，冲突时会停止。这里的执行权限仍要求固定候选和请求编号。Pi 和 Antigravity 需先设置实际型号。

`--undo` 按后进先出预览撤销，加上本次撤销的预览码才会恢复。连接时会在本地状态目录保存变更文件的原始内容，可能包含私人设置，请勿上传。如果用户、工具或其他连接管理器修改过相同文件，向导会拒绝覆盖。撤销不删除任务历史。

### 从当前目录找回

在项目内运行 `sodus work`。无须先登记项目。未登记时只按当前目录、最近的仓库根目录和已有记录做匹配，不扫描兄弟项目，不自动关联目录。任务转移到另一项目时，历史记录与最新进度分开显示。未能确认目录归属时可用标题或明确的任务编号继续核对。旧版创建但从未执行、也没有目录依据的任务不会凭空推断所属项目。

### 查一件事，纠正提醒

`sodus work --query "发布清单" --brief` 一次核对当前目录下同名工作的最新修订、执行、外部判断与自动验收。检索默认包含延期和归档。即使只取一条结果，只要还有下一页就不会代为选择。只有历史执行时不把它当作当前状态。需要具体内容时再读取确切任务。该流程只读，不会自动重跑。

下面的动作默认先预览。核对范围后，在原命令后加 `--apply` 和对应预览码。要求、结果或相关文件变化后，旧预览不能继续使用。

```powershell
sodus work <任务编号> --elsewhere --reason "已在另一个工作区交付"
sodus work <任务编号> --defer-until 2027-01-08T09:00+08:00 --next-step "核对回复" --reason "等外部结果"
sodus work <任务编号> --belongs-to <正确项目> --reason "之前关联错了"
sodus work <任务编号> --belongs-to auto --reason "恢复按文件夹匹配"
sodus work <任务编号> --restore --reason "继续处理"
```

“已在别处完成”从当前待办移走提醒，保留历史执行、原始费用和原验收。新要求、新执行、验收材料变化或到期时，任务会带原因重新出现。纠正项目归属不移动文件，也不改写执行目录。反馈计数反映操作结果，不自动改变其他项目的规则。

### 让交接摘要跟上进度

`sodus handoff advise --cwd .` 只在本机核对提交和快照。发现提交与交接记录不符时提醒复查，即使提交时间早于快照时间。只有交接文件变化的提交单独处理。

已准备好交接文件时，可用 `sodus handoff register . --auto-sync` 明确开启本项目的摘要刷新，关闭用 `--no-auto-sync`。默认关闭。Sodus 工作执行结束后异步更新已有机器段，不创建新的交接文件，不替换人工段，不跟随重定向，不把手工判断改成验收通过。文件是本轮交付材料、项目仍有其他写者或授权变化时跳过，必要时再手动核对。独立于 Sodus 的会话结束不会触发此操作。

在项目中使用 `sodus handoff decide-draft "是否保留旧导出格式"` 起草问题，同题同内容重复执行会返回现有编号。不同项目的同一编号互相独立。用 `sodus handoff decisions --json` 查看当前修订。在 `sodus handoff decide-close <编号> --decision "保留旧格式"` 后加 `--expect <revision>` 可防止用旧会话的回答覆盖新状态。延期用 `--status deferred`。查看已答复记录用 `sodus handoff decisions --status decided`。跨项目汇总需要显式指定 `--all`。

新安装默认不导入 DSH 历史。之前已持续导入且没有启用新自动化设置的旧工作区沿用原行为。可用 `daemon.observe_dsh` 明确开启或关闭，也可在服务进程设置 `SODUS_OBSERVE_SYNC=0` 或 `1`。关闭不删除已有记录。

## 0.22 长任务与恢复

单次请求设置唯一的 `--request-id`。连接断开后沿用同一请求及参数，先查询原执行。返回 `request_pending` 时核对原目录、已有进程和产物。新编号会创建新的工作。启动进程和登记 PID 之间由子进程继承的系统句柄保护。失联后仍有进程存活证据时保留名额和写锁。缺少回执、超时、已调用工具或发现写入时，不自动换端点重做。仍可识别明确拒绝且没有工作痕迹的请求。远端是否已经扣费要另查账单。

**可选的 L3**　在计划顶层添加 `run_limits`，让审批人看到运行上限。以下为示例，上限由操作者选择。

```json
{
  "run_limits": {
    "max_runs": 4,
    "seconds": 3600,
    "idle_seconds": 300,
    "resume_on_restart": false
  }
}
```

1. 在计划上核对节点、依赖、路由和 `verified_deps`。先完成审查和人工批准，再将 [自动化设置](mcp.md#授权与连接更新) 限定在需要的工作区、路由和计费来源，设置 `level` 为 3。没有 `run_limits` 的计划不能在受限模式下启动。L3 首版只允许由本机声明为本地推理或已确认包含额度的订阅执行串行节点。没有给按量付费通道开启长期执行。
2. 用 `sodus plan execute <id> --no-wait` 启动。每个工作节点绑定一个执行编号、通道和授权摘要。总时限从首次启动算起，暂停期间继续计时。运行上限统计已登记的节点执行，无法计算模型内部请求数或承诺供应商实际账单。停滞计时依据已观察的消息、工具和验证事件，不能证明模型在有效推进。长时间静默的任务应预留充分时间。
3. `sodus plan show <id>` 返回已完成数、等待的依赖、运行编号和时间限制。`sodus plan pause <id>` 让在途节点收尾，在下一批之前暂停。`sodus plan cancel <id>` 请求停止执行或取消审查。迟到的审查结果不能恢复已经取消的计划。
4. `sodus plan resume <id>` 先核对已完成回执、原计划、任务修订、目录身份和授权。没有证明上次执行安全结束时保持阻塞。仅当 `resume_on_restart` 显式为真，后台启动才对上次正在执行的目标尝试一次恢复。人工暂停和取消不自动恢复。时限、次数及无进展条件触发后不会自行扩额。停止已发出的请求可能需要等待子进程退出。
5. `sodus plan inbox` 查看同一工作区最近七天仍有效的计划消息。每个计划只列最新的一条，先列需决策项。恢复后旧警报自动失效。用 `sodus plan inbox --ack <消息ID>` 确认当前消息，其他连接再查询时同步消失。读取不会自动确认，过期不再显示，审计历史保留。该入口不依赖系统通知权限。

计划完成表示节点执行结束。是否满足机器验收、外部验收或真实用户需求，仍需核对相应证据。

## 0.21 调度和交付

```powershell
sodus debug dispatch native-codex dsh --compare "核对上一次交接是否仍然有效"
sodus stats delivery task-… task-… --scope src --scope tests
sodus mcp guidance --host dsh --legacy
sodus plan schedule plan-…
sodus plan cancel plan-…
```

**比较与派工**　`--compare` 只预览。具名候选先按 `routing.priority` 的整数值由高到低，再按已确认包含费用、计费来源有记录和输入顺序选择。已显式选择原生个人入口作为默认时，`auto` 仍不隐式进入个人目录，也不因候选不足自行切到未经许可的收费入口。按需提供 `--candidate`、`--expect-dispatch`、`--request-id` 和 `--cwd` 锁定选择。限制策略见 [MCP 授权](mcp.md#授权与连接更新)。

**材料与会话**　`sodus run <task> --route <route> --handoff-run <run>` 指定完整交接。留在原生会话时用 `--continue <原执行> --handoff-run <复核执行>`。查询与接力分开，执行命令会实际调用所选通道。

**只读并行**　在已审查、由人批准的计划里设置 `parallel_reads` 为 1 至 16 的整数，默认 1。只读节点必须带 `readonly_inputs`，键为文件的相对路径，值为对应 SHA-256，范围与 `file_scope` 完全一致。仅支持原生 Codex 的只读沙箱。各节点只复制指定普通文件到不同临时目录，并验证前后材料和副本文件集合。目录、外链、越界、未支持的宿主或哈希不匹配都会拒绝。该限制保护文件写入，不赋予读取私人材料或调用外部服务的权限。

同批独立读取仍经全局队列申请资源，写节点串行。依赖未满足不放行，取消时停止活动节点并等待收尾。失败或取消不会自动重发。只读检查没有写入产物时，进程成功仍不构成机器验收。需要独立验证的依赖继续使用 `verified_deps`。升级和降级前先清空队列，旧版本无法理解新增的只读约束。

**交付摘要**　`stats delivery` 按唯一任务聚合工作、重试与复核，可指定重复的 `--scope` 相对目录或文件。只核对已记录的工作产物，不能发现完全未记入的写入。上次执行产生的其他文件未被最后一轮证据覆盖时，不计入合格目标。机器结果、范围与最终汇总分列，证据失效会改变摘要。已有任务和归档状态保持不变。

每次尝试保留时间、通道、计费来源和令牌证据，不把最后一轮的合计重复加到重试成本上。按币种与计价依据分列。分母只计通过当前范围验收的目标，分子包括所选失败目标。没有合格目标、缺价、只含估算或结算未确认时，`per_verified` 返回空值。DSH 已有请求级标价估算时只额外查一次余额，未确认扣款不会推断为免费。

**历史说明**　`mcp guidance --legacy` 预览有已知旧标记的技术片段，列出保留的用户约束与重复项。对单个宿主核对后使用相同命令加 `--apply <preview>`。原文件副本保存到本机状态目录的 `guidance-undo`，应按私人资料保管。恢复使用 `--legacy --remove` 预览并附该次预览值，文件已变化则拒绝。该命令不自动移除用户指定的默认策略。

## 耗时口径与复测

`sodus show task-…` 返回所选执行的 `timing`，`sodus show run-…` 返回 `mcp.timing`。缺少测量的历史记录、启动中断或时钟不一致时，不推算百分比。运行中尚未结算，可能为空。单次运行从服务接收执行请求并进入派工逻辑，到生成终态时间戳为止。直接在进程内运行从进入执行器起算。

| 字段 | 含义 |
|---|---|
| `total_s` | 上述墙钟总时间，含队列，不含任务创建、客户端启动和结果回传 |
| `queue_s` | 持久排队到获得名额。立即获准时为零 |
| `harness_s` | 所有尝试中从启动子进程到收完输出并等待退出的时间，含重试、工具、外部服务和重叠的事件处理。无法单独推算模型思考时间 |
| `meter_s` | 用量回执处理、启动前后查账和等待计费入账 |
| `verify_s`、`review_s` | 自动验收和阻塞审查。后台建议性审查不拖延主任务终态 |
| `other_s` | 剩余部分，含路由、准备、同步等锁、收集文件和生成交接，可能含额外澄清 |
| `control_pct` | `100 × (meter_s + other_s) / total_s`。观察服务内额外等待的近似量，不是 CPU 使用率 |

各次尝试的 `first_line_s` 表示子进程启动到收到第一行输出，可能只是初始化消息。并发任务看关键路径，同一任务的子审查已计入父执行时勿重复相加。多执行的用户目标还需另计派工前的规划、重试、人工介入与最后一次验收。

### 离线对照

在仓库根目录运行。每次使用新的临时状态目录和回环 HTTP 服务，先预热一对，再交替执行相同的子进程。无模型费用，不连接用户后台。

```powershell
python -I -B scripts/bench_overhead.py --client mcp --seconds 2 --pairs 6 --events 5
python -I -B scripts/bench_overhead.py --client mcp --seconds 10 --pairs 4 --events 5
python -I -B scripts/bench_overhead.py --client cli --seconds .3 --pairs 5 --events 120
python -I -B scripts/bench_overhead.py --client overlap --seconds 2 --pairs 7 --prepare .6
```

`share_pct` 按每对计算 `100 × (经 Sodus 的时长 − 直跑时长) / 经 Sodus 的时长` 后取中位数。负值保留以反映计时噪声。它包含 HTTP、客户端等待、落盘和交接。两组使用同一离线程序、相同执行目录和任务说明，程序按指定时长等待并发出合成事件。主测量从提交已存在的任务开始，复用已启动的宿主和服务，未计冷启动、对话、真实模型和网络开销。短样本的 p95 接近样本最大值，仅用于发现异常。

`overlap` 比较同一工具出错后两种执行方式。串行组等主进程结束才做独立准备，重叠组看到明确失败信号就开始。二者仍等待主任务结束并检查产物，不跳过验收。模拟的准备时间可配置。收益只适用于可并行、需求不会因后续输出改变的准备工作。

## 排队与恢复

只对明确允许稍后执行的工作使用 `--queue`。同目录、祖先目录和子目录共享写入互斥，彼此无关的目录可并行。等待者不持有写锁或执行名额。按提交次序考察各任务，暂时阻塞的候选不会卡住其他可运行的任务。即时请求仍可能先获得空闲名额。

```powershell
$id = sodus task "检查归档兼容性" --request-id archive-task
sodus run $id --route native-codex --cwd . --queue --request-id archive-check
sodus debug queue
sodus show $id
```

排队返回 run ID，可以关闭终端。用 `sodus debug watch <run-id>` 追踪。取消待执行任务可用 `sodus debug queue --cancel <run-id>`。已经启动时返回未取消，需用 `sodus debug stop <run-id>` 明确请求停止工作进程。停止进程不会撤销已发生的写入。没有排队时沿用现有目录冲突处理，可用 `--wait` 限定等锁时间。

### 并发配置

以下是可合并到 `config.json` 的示例。省略某一层即不限制该层，所有限制必须为正整数。提供方名称以本机 `providers` 配置为准。多个入口共用同一个账号或中转余额时可以定义共享组。

```json
{
  "concurrency": {
    "total": 4,
    "harnesses": {"codex": 2},
    "providers": {"deepseek": 1},
    "groups": {
      "shared-account": {"limit": 1, "providers": ["relay", "relay-openai"]}
    }
  }
}
```

并发按同一 Sodus 数据目录计数，包括共用该目录的其他工作区。队列只显示当前工作区内的运行。调度预览中的 `capacity_blocker` 是当时的占用提示，可能为 `total`、`harness:…`、`provider:…` 或 `group:…`。实际名额以领取时的事务为准。容量不足不会触发跨账号付费回退。

### 任务重启边界

- 只接受具体工作路由、明确的候选选择或已确认的原生续接。排队时绑定当时可用的一个端点，不使用执行时回退。不能与 `auto`、提案、强制审查、澄清或等锁时间混用。
- `waiting` 表示请求已持久化且尚未取得执行权。同版本后台重新启动后重新检查目录、任务修订、路由、权限、额度和预算。发现变动会停止，原因见执行错误。模型额度仍以本机声明为准。
- `active` 表示已取得名额。后台退出时，若原工作进程仍在运行，继续等待该进程退出并保留写锁。退出后按中断记录文件，交给使用者核对，禁止无依据重发。原生会话 ID 可核实时可用 `--continue` 发起新的明确指令。没有回执时应检查已有产物。
- `released` 仅表示名额已释放，验证和复审可能尚未结束。`cancelled` 表示还在排队时取消。执行状态与交付验收仍各自独立。
- 排队不同于把正在运行的进程迁移到另一台机器。升级、降级前请清空或取消等待任务，确认写锁、工作任务与流水线均已结束，备份本地数据库与配置。旧版本应配合升级前的数据库副本使用。

## 调度与恢复

### 单任务

```powershell
sodus debug dispatch native-codex dsh
sodus debug dispatch native-codex dsh --harness codex
sodus debug dispatch codex claude --billing subscription
```

预览只查本地信息，包含候选端点、计费声明、排除原因和实际可传给 CLI 的型号。设定 `--model` 后，无法由命令行固定该型号的入口不能入选。选择范围限于具名候选，先按本地或已确认包含用量筛选优先级，其余按给定顺序。未声明通道时显示 `unknown`，它仍可能消耗额度。如需禁止额外付费，使用前面的 `included_only` 策略。登录和套餐字段仅作证据，不能代替额度确认。

真正执行的命令会调用模型。以下写法把本次候选限于 Codex，并要求执行条件与预览一致。

```powershell
$preview = sodus debug dispatch native-codex --harness codex | ConvertFrom-Json
if ($preview.selected) {
    sodus run $id --candidate native-codex --harness codex --expect-dispatch $preview.selected.fingerprint --request-id sample-01
}
```

`--candidate` 可重复。选定后绑定具体提供方，启动失败不再改走其他候选。与直接 `--route`、`--continue` 或 `--resume` 分开使用。原生续接仍用 `sodus run --continue run-…`。模型变更后应再次检查预览。路径和版本匹配不能排除 Harness 私有设置或服务端别名变化。

### 已批准的多节点计划

```powershell
sodus plan schedule <id> --route native-codex --assign check=dsh
sodus plan execute <id> --route native-codex --assign check=dsh --no-wait
sodus plan show <id>
sodus plan resume <id> --wait
```

`schedule` 不创建任务。0.15 的优先级为节点 `--assign`、整体 `--route`、原节点 `route_hint`。0.14 及更早版本优先使用节点提示。计划里的每条路由仍按自身配置运行，可能有提供方回退链。预览列出端点及计费声明，实际可用性和预算在启动时检查。执行要求原有的人工批准。节点按依赖顺序串行，直接前驱的交接按所属任务、执行 ID 和摘要读取。指定 `verified_deps` 才会要求相应前驱通过机器验收。请勿在交接中存放敏感信息。

失败后查看每个节点的 `run_id`。重启不会自动补发。显式 `resume` 仅用于有原分配记录的已批准失败计划。已完成节点跳过，未启动的节点可以继续。无法确认的执行、已有失败执行、已修订任务或已变更的待执行路由配置都会阻止恢复。此时先核对原记录，必要时使用 `sodus plan replan <id> --feedback TEXT` 创建新版本并重新审查。新计划不会覆盖旧计划。

## 订阅与派工

### 同一个工具的两种用法

只需要找回、记录和更正时，连接即可。后台工作需要额外的权限。新用户可在工作台选择「模型与权限 → 选择项目」，逐项确认目录和订阅使用范围。当前图形向导适用于一个已连接的 Codex 和一个项目。用户确认后，已连接工具可以按 L2 规则在该项目派工。工作台只提供未启动任务的首次执行入口。预览显示原要求、全部更正、验收条件与文件夹。更正、切换目录、撤回授权或已经开始执行后，旧预览不可重用。

已有本机配置的用户，若只想让一次明确的 `--route auto` 请求使用原生 Codex，可合并以下字段。保留其他配置，尤其是已有的 `automation` 和费用限制。

```json
{
  "harnesses": {"codex": {"native": true}},
  "routing": {
    "default": "native-codex",
    "billing": {"native-codex": "subscription"},
    "usage": {"native-codex": "on_request"}
  }
}
```

此选项仅适用于已登录 ChatGPT 的原生 Codex。启动时检查登录与自定义提供方。不会推断剩余额度，也不授权排队、定时、长期目标或使用其他付费通道。原来的 L1 仍然禁止派工。L2/L3 要求在所授权的文件夹中使用已确认的候选、预览指纹和请求号，详见[接入规则](mcp.md#授权与连接更新)。

配置中的 `routing.priority` 使用「路线名 → 整数」映射，数值越大越优先。资格、预算和必要能力限制仍然生效。自动评分对订阅有小幅偏好，实际调用不保证免费。DSH 当前需要 API 密钥。即使账号已订阅，也应单独核对该密钥的结算方式，向导不把它当成本地模型或已确认的订阅额度。

### 诊断和排队

在项目目录运行 `sodus debug dispatch native-codex --compare "核对验收条件"`。这只做预览。单次可用、后台允许、实际启动、成功交付分别核对。若 CLI 报告需要宿主确认，先在交互会话操作，或直接在工作台保存并读回。请勿将全局权限设为自动批准来排查单个工具。

- 使用 `sodus models` 查看目录。用 `sodus debug capabilities --run-id <执行编号>` 核对发送型号与宿主回执。OpenCode v2 只在会话、目录、时间和计数都吻合时补充型号和上下文压缩用量。它不能证明中转服务的上游实现。历史查询不会重写原账单。
- `routing.system_proxy_hosts` 接受明确的 HTTPS 主机名列表。仅匹配的目录和计量请求使用当前进程的 HTTPS 代理。外部建议服务默认关闭；启用 `routing.external_advisor` 可能向外部服务发送任务描述。仅本地或有限制的路由策略不使用该服务。
- Windows 可选 `concurrency.windows_min_commit_mib`，设为正整数后，当进程可继续提交的内存低于该值时，停止接纳新执行。等待中的任务保持排队，不中断已在运行的程序。用 `sodus debug queue` 查看原因。
- `harnesses.codex.worker_disabled_mcp` 是可选的服务名列表，仅用于本机 Codex 子进程，不修改宿主设置。变更后请重做预览。登录文件或所选密钥变化可能使原生续接失效；此时先检查账号和已完成的副作用。

## 模型目录与更新

运行 `sodus models` 查看本地快照，`sodus models --refresh --json` 立即重新读取。连接的 Agent 可以通过 `sodus_context` 和 `sodus_capabilities` 查看目录变化。模型列表是候选信息，实际访问要看登录、授权、协议和运行回执。发现一个模型不会改动已有路线，也不会调用模型或自动购买额度。

默认只读已启用的原生宿主的本地信息。Codex 读取可见模型缓存，OpenCode 读取 opencode.json，Pi 读取 models.json，DSH 读取 cordis.patch.yml 中的模型声明。配置中写有某个型号不能证明服务端仍在提供它。缓存文件的原始时间保留，超过七天会标记过期。

可以在 Sodus 配置的顶层合并以下选项。示例只访问本地文件。

```json
{"model_discovery":{"harnesses":["codex","opencode","dsh"],"providers":[]}}
```

如需服务端目录，将已配置且允许访问的服务商名称加入 `providers`。仅对名单中的端点使用该服务商的密钥发送模型列表 GET 请求，支持 HTTPS 和本机回环 HTTP，拒绝重定向。标记为 local 的服务商只接受回环地址。每五分钟检查本地目录。同一账号的服务端列表成功后至少间隔一天，失败至少间隔一小时，手动刷新除外。临时失败时保留该账号的上次结果并显示错误。更新中报告新增、未列出与元数据变化，标价变动只作提示，不用于结算。

同一家服务商的不同分组可能提供不同模型。更换或移除密钥后，旧分组的列表立即从查询结果中隐藏。下次检查会按新凭据重新获取目录，也可以手动刷新。首次升级到按凭据区分缓存的版本时，旧目录需要重新获取一次。目录不保存密钥，只有本机生成的校验标识。

只列目录的端点使用 `protocol: catalog`，不接受执行。托管 OpenCode 采用独立进程配置，以所选提供方为准。OpenAI 兼容聊天使用 `openai` 与 `wire_api: chat`，Gemini 原生流使用 `gemini` 与 `wire_api: gemini`。在提供方的 `model` 中按 `sodus-提供方名/型号` 固定模型，按服务商支持的实际窗口填写可选的 `limits` 对象，包含整数 `context` 和 `output`。保留足够的输入空间。请勿把模型官网的最大值直接当成每个中转站的承诺。

### 事实评测

查证文献、核实出处等任务会独立比较准确率和答错倾向。工程测试通过率不能替代事实证据。运行 `sodus route-for "核实论文出处" --json` 可在 `recommend.scoring` 查看判断依据。指定的执行路由不会被自动换掉。新模型需先作为可用路由接入，榜单不会创建账户、添加付费通道或运行模型。

- 默认离线。可让本地评测程序在 Sodus 数据目录原子更新 `factual-checks.json`。每批使用同一题集、同一判分规则，`tested_at` 为 Unix 秒。每行至少 30 题，其中至少 5 题未答对。需要至少两个匹配的模型和档位组合才能比较。格式示例使用虚构数据。

  ```json
  {"suite":"example-v1","tested_at":0,"results":[
    {"model":"model-a","effort":"high","correct":80,"wrong":5,"abstained":15},
    {"model":"model-b","effort":"high","correct":85,"wrong":10,"abstained":5}
  ]}
  ```

- 可选的 [Artificial Analysis API](https://artificialanalysis.ai/data-api/docs/reference) 需要能读取分项的 Pro+ 权限。仅当后台环境设置 `SODUS_AA_API_KEY` 时才自动更新。启动时和每 6 小时检查缓存，成功后 24 小时内不再请求。仅获取列表，不发送任务或配置。接口失败保留上次有效快照。两种来源都在 14 天后失效，本地样本足够时优先使用，跨来源不混排。
- 模型 ID 与推理档位都要匹配。未指定档位时仅接受本地 `default` 或明确的非推理模型。条件幻觉率为答错数除以答错与弃答之和。比较指标为正确率减去全题答错率，每条路线相对候选均值的加减分上限为 0.06。缺数据不调分。工作区已验收的执行记录继续随任务更新，换模型后排除旧型号的运行记录。

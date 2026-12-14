---
title: Sodus review integrity handoff
updated: 2026-12-14
version: 0.12.0
status: local-development
snapshot_at: 2026-12-14 11:37:00 +0800
---

# Sodus Handoff

## 0. 背景与边界

Sodus 是跨 Harness、跨模型的 Agent 协作控制平面，负责任务状态、协作运行、跨会话接续、独立审查和可核验交付。当前版本目标是完成一轮可靠性修订，不扩展新的组织图或第二套 Agent API。

## 1. 当前唯一优先事项

先用一份新代码改动验证独立审查的增量价值。固定源码和验收标准，让单 Agent 与协作流程分别给出结论，再按可复现的漏检和误报核对结果。`codex/sodus-review-integrity` 已完成本地可靠性修订，正式发布版本仍为 v0.12.0。

## 2. 当前禁止事项

- 远端 `main` 若已前进，先核对差异并整合新状态，不覆盖远端历史。
- CI 失败时保留候选分支，定位并修复后重新验证，再创建 Release。
- 不要删除、暂存或改写既存未跟踪项 `docs/plans/`、`scripts/_eval_runs.ps1` 和 `scripts/_eval_task.ps1`。
- 不要覆盖现有标签，也不要对远端执行强推。
- 不要把计划或本地测试结果描述为用户验收或 GitHub CI 通过。

## 3. 来源优先级

来源优先级为当前源码和工作区、Git 远端实时状态、项目测试输出、项目文档、历史交接。历史记录冲突时以当前源码、测试和远端读回为准。

- Checked 表示直接读取的源码、配置或实时 Git 状态。
- Measured 表示命令实际产生的测试、构建或协议结果。
- Unverified 表示尚待远端验证或用户现场验收的内容。

## 4. 状态快照

- snapshot_at 为 `2026-12-14 11:37:00 +0800`（Asia/Shanghai）。
- 开发分支 `codex/sodus-review-integrity` 基于 `33780a3`，使用 v0.12.0 的包版本号。
- Measured 本地开发分支经 `sodus.verify` 执行 `python -m pytest --tb=short`，1192 项通过，pytest 耗时 233.02 秒。实际 CLI 审查预览成功，明确指定不存在的 run 时 `audit` 完成 0/1、退出 1。
- Unverified 这轮修订的远端 CI、用户验收与 12 项配对实验。

### v0.12.0 发布记录

- Checked 远端 `main` 的发布提交为 `945deeb3c8e45e4946a705bad1561f4e85ddffc1`。
- Checked `v0.11.0` tag 解引用到 `0377b046414675483d33db0f3e2371adbdf65e24`。
- Checked `v0.12.0` 为 annotated tag，解引用到 `945deeb3c8e45e4946a705bad1561f4e85ddffc1`。
- Measured 源码 CLI、Anaconda editable metadata、状态接口、OpenAPI 和 wheel metadata 均报告 `0.12.0`。
- Measured `python -m pytest` 全量通过 1165 项，耗时 266.28 秒（2026-12-14）；审查只读参数的定向回归测试随后通过。
- Measured `python -m build --wheel --no-isolation` 重新生成 `sodus-0.12.0-py3-none-any.whl`，wheel metadata 为 0.12.0。
- Measured GitHub Actions run `49163418676` 在 Windows Python 3.11、3.12、3.13 矩阵成功。
- Checked GitHub Release `v0.12.0` 已发布，链接为 https://github.com/DNMCJH/sodus/releases/tag/v0.12.0。
- 工作区另有三项已有未跟踪用户内容，保留原状并从提交排除。

## 5. 权威文件索引

- `sodus/runner.py` 记录 run 终态、阻塞审查 gate 和 handoff。
- `sodus/review.py` 记录审查子 run、父子关联与结果解析。
- `sodus/plan.py` 记录计划节点依赖和失败停止逻辑。
- `sodus/state.py`、`sodus/__init__.py`、`pyproject.toml` 记录版本来源。
- `openapi.yaml`、`skills/sodus/references/cli.md` 记录对外接口版本描述。
- `tests/test_runner_review_gate.py`、`tests/test_review.py`、`tests/test_plan.py` 覆盖审查、父子运行和 DAG 行为。
- `CHANGELOG.md` 记录 0.12.0 发布变更。
- `docs/cli.md` 记录审查退出码、自动筛选范围、版本诊断及路径语法。回归测试见 `tests/test_audit.py`、`tests/test_project_handoff.py` 和 `tests/test_daemon.py`。
- `docs/roadmap-agent-interface.md` 将 JSON-RPC 收束提案标为非当前开发主线。
- Obsidian 会话路线文档记录产品方向、Agent 特有失效模式、公开编排参考、入口边界与 Sodus 1.0 目标。

## 6. 进度门与验收条件

### 已完成

- 阻塞审查仅在审查 run 完成、结果可解析且 verdict 严格为 `accept` 后放行。
- 拒绝、审查异常、超时/未完成、无审查者和空/未知 verdict fail closed，任务进入 `needs_review`。
- Advisory 审查仍不延迟执行 run 完成。
- 审查子 run 标记 `kind=review` 并关联父 run。
- 审查子 run 使用只读模式，并覆盖其启动参数。
- 源码、OpenAPI 与 0.12.0 wheel metadata 已核验一致。
- 已将旧 JSON-RPC 路线标为历史提案。

### v0.12.0 发布核对

- [x] 再跑完整 `python -m pytest` 并记录结果。
- [x] 查看完整 diff 和暂存文件清单。
- [x] 提交并快进推送远端 `main`，提交为 `945deeb3c8e45e4946a705bad1561f4e85ddffc1`。
- [x] `.github/workflows/ci.yml` 的 Windows Python 3.11、3.12、3.13 矩阵全部通过。
- [x] CI 通过后创建 annotated tag `v0.12.0` 和 GitHub Release。
- [x] 从 GitHub 读回 main、tag、Actions 与 Release，更新本文件及 Obsidian 路线文档。

## 7. 排序任务队列

1. [ ] 选一个未参与本次排错的改动，冻结输入、预期行为和独立测试，完成首个配对样本。
2. [ ] 比较检出的真实缺陷、误报、额外成本、耗时及人工介入，判断下一类任务是否值得引入额外审查。
3. [ ] 补测审查中断、取消与守护进程重启后，计划节点和后继任务的一致性。


## 8. 状态刷新命令

```powershell
git status --short --branch
git fetch origin
git ls-remote origin HEAD refs/heads/main refs/tags/v0.11.0 refs/tags/v0.12.0
gh run list --repo DNMCJH/sodus --branch main --limit 5
gh release view v0.12.0 --repo DNMCJH/sodus
```

## 9. 新会话启动与协作协议

继续 Sodus 审查可靠性工作。先核对 Git 分支与发布标签、CLI 和在线服务版本，检查 `sodus handoff check --json`。从新样本开始首组配对评测，已知回归用例留给日常测试。

本轮由 Codex 负责集成。DSH 在独立源码快照上做只读分析。后续并行修改应先明确工作目录与文件所有权。

## 接力日志

- 2026-12-14 04:35:06 +0800 — 建立 0.12 候选交接和发布前门槛。
- 2026-12-14 04:45:32 +0800 — 从头完整测试通过，1165 passed in 272.78s；GitHub CI、tag 和 Release 仍待验证。
- 2026-12-14 04:56:59 +0800 — 只读审查回归断言通过，完整套件 1165 passed in 266.28s，wheel 重建成功。
- 2026-12-14 05:08:24 +0800 — 提交 `945deeb` 推送至 `main`，CI run `49163418676` 三版本全通过，`v0.12.0` tag 与 Release 已读回。

- 2026-12-14 11:37:00 +0800 本地修订覆盖批量审查、审查结果持久化、交接路径和后台版本检查。独立检查发现的三类问题已通过回归复现。

## State Commit

- 已验证本地 1192 项测试、审查预览和批量审查失败退出码。审查运行结果、`review.json`、`review.done` 公共字段有一致性回归测试。
- 正式发布的 CI 证据对应 `945deeb`。当前分支的多模型净收益仍待配对评测。
- 下一步用 15 至 30 分钟冻结首个样本的输入、独立验收用例与评分规则。

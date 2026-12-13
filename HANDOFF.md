---
title: Sodus v0.12 release handoff
updated: 2026-12-14
version: 0.12.0
status: release-candidate
snapshot_at: 2026-12-14 05:01:26 +0800
---

# Sodus Handoff

## 0. 背景与边界

Sodus 是跨 Harness、跨模型的 Agent 协作控制平面，负责任务状态、协作运行、跨会话接续、独立审查和可核验交付。当前版本目标是完成一轮可靠性修订，不扩展新的组织图或第二套 Agent API。

## 1. 当前唯一优先事项

完成 v0.12.0 候选的完整本地复验、代码审查、推送和发布读回。当前候选分支 `codex/sodus-0.12-reliability` 从 `0377b04` 开始，远端 `main` 与 `v0.11.0` tag 仍指向该提交。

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

- snapshot_at 为 `2026-12-14 05:01:26 +0800`（Asia/Shanghai）。
- 候选分支为 `codex/sodus-0.12-reliability`。
- 基线提交为 `0377b046414675483d33db0f3e2371adbdf65e24`。
- Checked 远端 `main` 为 `0377b046414675483d33db0f3e2371adbdf65e24`。
- Checked 远端 `v0.11.0` tag 解引用到 `0377b046414675483d33db0f3e2371adbdf65e24`。
- Measured 源码 CLI、Anaconda editable metadata、状态接口、OpenAPI 和 wheel metadata 均报告 `0.12.0`。
- Measured `python -m pytest` 全量通过 1165 项，耗时 266.28 秒（2026-12-14）；审查只读参数的定向回归测试随后通过。
- Measured `python -m build --wheel --no-isolation` 重新生成 `sodus-0.12.0-py3-none-any.whl`，wheel metadata 为 0.12.0。
- Unverified GitHub Actions、远端 `v0.12.0` tag 和 GitHub Release。
- 工作区另有三项已有未跟踪用户内容，保留原状并从提交排除。

## 5. 权威文件索引

- `sodus/runner.py` 记录 run 终态、阻塞审查 gate 和 handoff。
- `sodus/review.py` 记录审查子 run、父子关联与结果解析。
- `sodus/plan.py` 记录计划节点依赖和失败停止逻辑。
- `sodus/state.py`、`sodus/__init__.py`、`pyproject.toml` 记录版本来源。
- `openapi.yaml`、`skills/sodus/references/cli.md` 记录对外接口版本描述。
- `tests/test_runner_review_gate.py`、`tests/test_review.py`、`tests/test_plan.py` 覆盖审查、父子运行和 DAG 行为。
- `CHANGELOG.md` 记录 0.12.0 候选变更。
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

### 发布前待办

- [x] 再跑完整 `python -m pytest` 并记录结果。
- [x] 查看完整 diff 和暂存文件清单。
- [ ] 提交候选并推送远端 `main`。
- [ ] 等待 `.github/workflows/ci.yml` 的 Windows Python 3.11、3.12、3.13 矩阵完成。
- [ ] CI 成功后创建 `v0.12.0` tag 和 GitHub Release。
- [ ] 远端读回 commit、tag 和 Release，再更新本文件及 Obsidian 路线文档。

## 7. 排序任务队列

1. 显式暂存已审文件并核对暂存差异。
2. 提交候选并推送至远端 `main`。
3. 监控 GitHub Windows CI 矩阵，修复并复验失败项。
4. CI 通过后创建 `v0.12.0` tag 和 Release。
5. 读回远端状态，更新接力状态和产品路线记录。


## 8. 状态刷新命令

```powershell
git status --short --branch
git fetch origin
git ls-remote origin HEAD refs/heads/main refs/tags/v0.11.0 refs/tags/v0.12.0
gh run list --repo DNMCJH/sodus --branch main --limit 5
gh release view v0.12.0 --repo DNMCJH/sodus
```

## 9. 新会话启动与协作协议

继续完成 Sodus v0.12.0 发布。先刷新远端状态和工作区状态，保留三项既存未跟踪内容。审查完整 diff 与暂存清单，提交并推送。等待 Windows CI，成功后创建 tag 和 Release，再从 GitHub 读回确认。

当前由单一集成者在候选分支开发。仓库指导不允许未授权子代理或并行修改。之后若需要并行工作，先建立独立 worktree 并明确文件所有权。

## 接力日志

- 2026-12-14 04:35:06 +0800 — 建立 0.12 候选交接和发布前门槛。
- 2026-12-14 04:45:32 +0800 — 从头完整测试通过，1165 passed in 272.78s；GitHub CI、tag 和 Release 仍待验证。
- 2026-12-14 04:56:59 +0800 — 只读审查回归断言通过，完整套件 1165 passed in 266.28s，wheel 重建成功。

## State Commit

- 已验证：阻塞审查拒绝/异常/未完成路径、advisory 行为、MCP 工具协议、版本输出和 0.12.0 wheel metadata。
- 尚未验证：GitHub Actions、`v0.12.0` tag 与 Release。
- 证据：`python -m pytest`（1165 passed，266.28 秒），审查只读参数定向测试通过，`python -m build --wheel --no-isolation` 成功，CLI 与 pip metadata 均为 0.12.0，handoff audit 通过。
- 下一步：提交并推送到远端 `main`，等待 Windows CI。

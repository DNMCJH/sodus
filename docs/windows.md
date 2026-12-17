# 从 GitHub Releases 安装 Sodus

适用于 Windows x64 的本地 CLI 和 MCP 服务。安装包内置 Python 运行时。需要自行安装并登录至少一个要使用的宿主，例如 Codex CLI 或 DSH。安装程序不要求填写模型密钥，不自动注册宿主、启动后台或启用自动派工。

## 下载与安装

1. 进入 [DNMCJH/sodus 的 Releases](https://github.com/DNMCJH/sodus/releases)，在同一版本的 Assets 下下载 `Sodus-<版本>-windows-x64-setup.exe` 和 `.exe.sha256`。只列有 Source code 的版本没有安装包。开发分支构建物可能还在测试。
2. 在下载目录用 PowerShell 运行下列命令，将示例文件名换成下载的版本。散列校验检查下载的一致性，不能证明发布者身份。当前候选安装器没有代码签名。若来源或系统提示存疑，请停止安装。
3. 双击校验过的安装程序，默认仅为当前账户安装。在开始菜单打开 **Sodus**。只有这个命令窗口会临时添加安装路径，其他终端的 PATH 保持原样。

```powershell
$file = 'Sodus-<版本>-windows-x64-setup.exe'
if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne
    (Get-Content -LiteralPath "$file.sha256" -Raw).Split(' ')[0]) { throw '校验失败' }
```

## 打开工作台

开始菜单中的 **Sodus** 打开本机工作台，**Sodus CLI** 打开命令行。已安装命令行的用户也可以运行 `sodus setup --open`。Windows 优先使用系统已有的 Edge 或 Chrome 独立窗口，其他环境可以在默认浏览器中打开。页面资源都来自本机，不需要注册 Sodus 账号。关闭窗口后，窗口服务会在停止收到心跳约两分半后退出。已启动的任务后台独立运行。

选择「连接工具」，核对预览并确认。连接后可以检查设置，也可以撤销最近一次更改。选择「添加项目」后先核对文件夹，已连接的工具将能查询该项目的记录。打开「我的工作」记录待办，在「待决定」查看、延期或回答交接文件中的问题。仅保存待办不会发起模型调用。

## 在命令行中连接工具

从开始菜单打开 Sodus CLI，在窗口中运行以下命令。示例用 Codex，使用 DSH 时把 `codex` 换成 `dsh`。

```powershell
sodus setup --host codex
```

核对将要修改的文件，再在同一条命令后加上 `--apply` 和窗口里显示的预览码。执行下面两条命令，检查连接并启动后台。

```powershell
sodus setup --host codex --check
sodus up
```

这一步不需要模型密钥，不发送项目内容。已配置表示连接设置存在。请在项目文件夹中新开会话，让它记录一件待办，在另一个会话中问“上次要做什么？”。只连接一个工具即可完成这项验证。

撤回连接时，运行 `sodus setup --undo`。确认后加 `--apply` 和本次撤销预览码。向导会恢复最近一次变更，用户后来手工改过的文件不会被覆盖。备份存放在本地 Sodus 数据目录。

## 升级和卸载

- 先检查 `sodus debug queue` 和 `sodus plan list`。等运行、排队和审查工作结束。关闭连接该安装目录的宿主进程，执行 `sodus down` 并退出命令窗口。若安装文件仍被占用，停止升级，不要强制关闭其他任务。
- 备份实际使用的 Sodus 数据目录，默认是用户目录下的 `.sodus`，以及宿主配置。备份中可能含私人信息，应保存在本机。安装新版本后再核对版本、接入与历史。跨版本迁移与回滚仍在验证，勿让旧程序直接打开已迁移的数据库。
- 卸载前按已接入的宿主逐个执行 `sodus mcp install --host codex --uninstall`，再从 Windows 的“已安装的应用”中卸载 Sodus。用户数据和宿主备份保留在本机。

## 维护者发布前检查

在开发分支手动触发 CI。Windows 安装任务使用隔离账号路径和固定散列的运行时、依赖。它实际安装、接入、覆盖安装、启动和关闭服务，再撤销接入并卸载。成功后候选文件保留七天。安装器和校验文件各自独立保存。正式发布时将验证过的原文件分别作为 Release 附件。发布前另行验证从上一个公开版本升级、恢复备份以及公开下载链路。不要将本机状态或项目日志附入 Release。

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

## 先接入一个宿主

在开始菜单打开的 Sodus 窗口中运行以下命令。使用 DSH 时将 `codex` 改为 `dsh`。先看预览中的配置目录是否正确。已存在的配置在实际更新前会备份到同目录。

```powershell
sodus --version
sodus up
sodus mcp install --host codex --dry-run
sodus mcp install --host codex
sodus mcp install --host codex --check
sodus context --all
```

新开宿主会话，尝试查询已有项目的进度。如果没有项目，空结果正常。显示 configured 只表示配置项已存在。先确认新会话确实能读取服务版本，再按需要设置执行通道。能查询进度不代表有模型额度或已允许自动执行。

## 升级和卸载

- 先检查 `sodus debug queue` 和 `sodus plan list`。等运行、排队和审查工作结束。关闭连接该安装目录的宿主进程，执行 `sodus down` 并退出命令窗口。若安装文件仍被占用，停止升级，不要强制关闭其他任务。
- 备份实际使用的 Sodus 数据目录，默认是用户目录下的 `.sodus`，以及宿主配置。备份中可能含私人信息，应保存在本机。安装新版本后再核对版本、接入与历史。跨版本迁移与回滚仍在验证，勿让旧程序直接打开已迁移的数据库。
- 卸载前按已接入的宿主逐个执行 `sodus mcp install --host codex --uninstall`，再从 Windows 的“已安装的应用”中卸载 Sodus。用户数据和宿主备份保留在本机。

## 维护者发布前检查

在开发分支手动触发 CI。Windows 安装任务使用隔离账号路径和固定散列的运行时、依赖。它实际安装、接入、覆盖安装、启动和关闭服务，再撤销接入并卸载。成功后候选文件保留七天。下载 CI 产物后仅把其中的安装器和校验文件分别作为 Release 附件，不向用户分发 CI 归档。发布前另行验证从上一个公开版本升级、恢复备份以及公开下载链路。不要将本机状态或项目日志附入 Release。

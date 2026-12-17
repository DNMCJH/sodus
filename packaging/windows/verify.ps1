# Run only on a disposable Windows runner. This exercises the real per-user installer.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'Use a GitHub-hosted Windows runner'
}
function Invoke-SodusSetup([string]$File, [string[]]$Options) {
    $process = Start-Process -FilePath $File -ArgumentList $Options -Wait -PassThru -WindowStyle Hidden
    if ($process.ExitCode -ne 0) { throw "Installer failed with code $($process.ExitCode)" }
}
$lab = Join-Path $env:RUNNER_TEMP ('sodus-setup-' + [guid]::NewGuid())
New-Item -Path $lab -ItemType Directory | Out-Null
$compiler = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Inno Setup 6\ISCC.exe'
if (!(Test-Path -LiteralPath $compiler)) { $compiler = (Get-Command ISCC.exe).Source }
$quiet = @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/SP-')
python -I "$PSScriptRoot/build.py" --iscc $compiler --out "$lab/out"
if ($LASTEXITCODE) { throw 'Build failed' }
$installer = (Get-ChildItem -LiteralPath "$lab/out" -Filter '*.exe').FullName
if ((Get-FileHash -LiteralPath $installer).Hash -ne (Get-Content -LiteralPath "$installer.sha256").Split(' ')[0]) { throw 'Hash mismatch' }
$env:SODUS_HOME = Join-Path $lab 'state'
$env:CODEX_HOME = Join-Path $lab 'codex'
$env:SODUS_OBSERVE_SYNC = '0'
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
$app = Join-Path $lab 'Sodus 隔离'
$install = $quiet + @(('/DIR="' + $app + '"'))
Invoke-SodusSetup $installer $install
$cli = Join-Path $app 'sodus.cmd'
Push-Location $app
try {
    & "$app/sodus-shell.cmd" | Out-Null
    if ($LASTEXITCODE) { throw 'Start menu command failed' }
} finally { Pop-Location }
& "$app/runtime/python.exe" -I -B -X utf8 "$PSScriptRoot/../../scripts/check_first_use.py" --cli $cli
if ($LASTEXITCODE) { throw 'First user workflow failed in installer' }
$version = & $cli --version
if ($LASTEXITCODE -or $version -notmatch '^sodus ' -or $installer -notlike "*$($version.Split(' ')[1])*") { throw 'Version mismatch' }
New-Item -ItemType Directory $env:CODEX_HOME | Out-Null
Set-Content -LiteralPath "$env:CODEX_HOME/config.toml" -Value 'model = "local-test"' -Encoding utf8NoBOM
& $cli mcp install --host codex
if ($LASTEXITCODE) { throw 'Registration failed' }
New-Item -ItemType Directory $env:SODUS_HOME -Force | Out-Null
Set-Content -LiteralPath "$env:SODUS_HOME/keep" -Value 'keep'
Invoke-SodusSetup $installer $install
& $cli mcp install --host codex --check
if ($LASTEXITCODE) { throw 'Registration lost after reinstall' }
& $cli up
if ($LASTEXITCODE) { throw 'Clean daemon startup failed' }
try {
    $health = Invoke-RestMethod -Uri 'http://127.0.0.1:4199/health' -NoProxy
    if ("sodus $($health.version)" -ne $version) { throw 'Wrong daemon version' }
    & $cli context --all | Out-Null
    if ($LASTEXITCODE) { throw 'Local API failed' }
} finally {
    & $cli down
    if ($LASTEXITCODE) { throw 'Clean daemon shutdown failed' }
}
$probe = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' | & $cli mcp
if ($LASTEXITCODE -or "sodus $(($probe | ConvertFrom-Json).result.serverInfo.version)" -ne $version) { throw 'MCP failed' }
& $cli mcp install --host codex --uninstall
if ($LASTEXITCODE -or !(Select-String -Path "$env:CODEX_HOME/config.toml" -SimpleMatch 'model = "local-test"')) { throw 'Host settings changed' }
Invoke-SodusSetup "$app/unins000.exe" $quiet
if ((Test-Path -LiteralPath $cli) -or (Get-Content -LiteralPath "$env:SODUS_HOME/keep") -ne 'keep') { throw 'Uninstall failed' }
"assets=$lab/out" | Out-File -FilePath $env:GITHUB_OUTPUT -Append -Encoding utf8

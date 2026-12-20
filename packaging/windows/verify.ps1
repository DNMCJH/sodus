# Run only on a disposable Windows runner. This exercises the real per-user installer.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'Use a GitHub-hosted Windows runner'
}
function Invoke-SodusSetup([string]$File, [string[]]$Options, [switch]$ExpectRefusal) {
    $process = Start-Process -FilePath $File -ArgumentList $Options -Wait -PassThru -WindowStyle Hidden
    if ($ExpectRefusal) {
        if ($process.ExitCode -eq 0) { throw 'Installer unexpectedly modified an unavailable target' }
        return
    }
    if ($process.ExitCode -ne 0) { throw "Installer failed with code $($process.ExitCode)" }
}
function Get-SodusShortcut([string]$Name) {
    $path = Join-Path $menu "$Name.lnk"
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing shortcut $Name" }
    # Read the Unicode shell link, including paths outside the runner's code page.
    $link = (New-Object -ComObject Shell.Application).Namespace($menu).ParseName("$Name.lnk").GetLink
    $working = [Environment]::ExpandEnvironmentVariables($link.WorkingDirectory)
    $target = [Environment]::ExpandEnvironmentVariables($link.Path)
    if (-not $working -or -not $target) { throw "Missing shortcut target or working directory for $Name" }
    # Shell links may store the short name of the same directory.
    & "$app/runtime/python.exe" -I -B -c "import os,sys; assert os.path.samefile(*sys.argv[1:])" $working $app
    if ($LASTEXITCODE) { throw "Wrong working directory for $Name. Expected [$app], got [$working]" }
    return [pscustomobject]@{ WorkingDirectory=$working; TargetPath=$target; Arguments=$link.Arguments }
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
$driverPython = (Get-Command python.exe).Source
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
$app = Join-Path $lab 'Sodus 隔离'
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Sodus'
$foreign = Join-Path $lab 'OtherApp'
New-Item -ItemType Directory -Path "$foreign/runtime" | Out-Null
Invoke-SodusSetup $installer ($quiet + @(('/DIR="' + $foreign + '"'))) -ExpectRefusal
if (Test-Path -LiteralPath "$foreign/sodus.cmd") { throw 'Foreign runtime overwritten' }
$project = Join-Path $lab 'Existing project'
New-Item -ItemType Directory -Path $project | Out-Null
$script = Join-Path $project 'sodus.cmd'
Set-Content -LiteralPath $script -Value '@echo user command' -Encoding ascii
$originalHash = (Get-FileHash -LiteralPath $script).Hash
Invoke-SodusSetup $installer ($quiet + @(('/DIR="' + $project + '"'))) -ExpectRefusal
if ((Get-FileHash -LiteralPath $script).Hash -ne $originalHash -or
    (Test-Path -LiteralPath "$project/runtime")) { throw 'Existing project changed' }
$install = $quiet + @(('/DIR="' + $app + '"'))
New-Item -ItemType Directory -Path $app | Out-Null
Invoke-SodusSetup $installer $install
$cli = Join-Path $app 'sodus.cmd'
$window = Get-SodusShortcut 'Sodus'
$console = Get-SodusShortcut 'Sodus CLI'
& "$app/runtime/python.exe" -I -B -c "import os,sys; assert os.path.samefile(*sys.argv[1:])" $window.TargetPath "$app\runtime\pythonw.exe"
if ($LASTEXITCODE -or $window.Arguments -ne '-I -B -m sodus setup --open') {
    throw "Invalid workbench shortcut [$($window.TargetPath)] [$($window.Arguments)]"
}
if ((Split-Path -Leaf $console.TargetPath) -ne 'cmd.exe' -or $console.Arguments -ne '/D /K sodus-shell.cmd') {
    throw 'Invalid CLI shortcut'
}
Push-Location $console.WorkingDirectory
try {
    # Close the command prompt after setup instead of leaving CI at a prompt.
    & $console.TargetPath /D /C sodus-shell.cmd | Out-Null
    if ($LASTEXITCODE) { throw 'Start menu command failed' }
} finally { Pop-Location }
$windowCheck = Start-Process -FilePath $window.TargetPath -WorkingDirectory $window.WorkingDirectory -Wait -PassThru -WindowStyle Hidden -ArgumentList @(
    '-I', '-B', ('"' + $PSScriptRoot + '\check_window.py"'), ('"' + $app + '\runtime"')
)
if ($windowCheck.ExitCode) { throw 'Installed workbench assets or startup failed' }
if (Test-Path -LiteralPath "$env:SODUS_HOME/config.json") { throw 'First launch silently changed settings' }
& $driverPython -I -B -X utf8 "$PSScriptRoot/../../scripts/check_desktop.py" "$app/runtime"
if ($LASTEXITCODE) { throw 'Browser trial failed on the installed application' }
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
$preservedHost = (Get-FileHash -LiteralPath "$env:CODEX_HOME/config.toml").Hash
$locked = [IO.File]::Open($window.TargetPath, 'Open', 'Read', 'Read')
try {
    Invoke-SodusSetup $installer $install -ExpectRefusal
    Invoke-SodusSetup "$app/unins000.exe" $quiet -ExpectRefusal
    if (!(Test-Path -LiteralPath $cli)) { throw 'Failed update removed the CLI' }
} finally { $locked.Dispose() }
Invoke-SodusSetup $installer $install
if ($preservedHost -ne (Get-FileHash -LiteralPath "$env:CODEX_HOME/config.toml").Hash) { throw 'Host config changed during reinstall' }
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
if ((Test-Path -LiteralPath "$menu/Sodus.lnk") -or (Test-Path -LiteralPath "$menu/Sodus CLI.lnk") -or
    (Test-Path -LiteralPath $window.TargetPath)) { throw 'Uninstall left launchers behind' }
"assets=$lab/out" | Out-File -FilePath $env:GITHUB_OUTPUT -Append -Encoding utf8

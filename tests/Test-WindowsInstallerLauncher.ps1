$ErrorActionPreference = 'Stop'

# 只加载函数；端到端测试使用单独的合成安装包。
$root = Split-Path -Parent $PSScriptRoot
$launcherPath = Join-Path $root 'install-windows.ps1'
$Utf8NoBom = [Text.UTF8Encoding]::new($false, $true)
$launcher = $Utf8NoBom.GetString([IO.File]::ReadAllBytes($launcherPath))
$tokens = $null
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseInput($launcher, $launcherPath, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors -join "`n") }
$definitions = @{}
foreach ($definition in $ast.EndBlock.Statements) {
    if ($definition -is [Management.Automation.Language.FunctionDefinitionAst]) {
        $definitions[$definition.Name] = $definition.Extent.Text
        . ([scriptblock]::Create($definition.Extent.Text))
    }
}

function Assert-LauncherTest {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}

function Assert-LauncherError {
    param([scriptblock]$Operation, [string]$ExpectedText)
    try { & $Operation | Out-Null }
    catch {
        Assert-LauncherTest ($_.Exception.Message.Contains($ExpectedText)) "错误提示不匹配：$($_.Exception.Message)"
        return
    }
    throw "预期报错：$ExpectedText"
}

function Invoke-LauncherTestProcess {
    param([Diagnostics.ProcessStartInfo]$Start, [int]$ExpectedCode, [string]$ExpectedOutput = '')

    $Start.UseShellExecute = $false
    $Start.RedirectStandardOutput = $true
    $Start.RedirectStandardError = $true
    $Start.StandardOutputEncoding = $Utf8NoBom
    $Start.StandardErrorEncoding = $Utf8NoBom
    $process = [Diagnostics.Process]::Start($Start)
    try {
        $output = $process.StandardOutput.ReadToEndAsync()
        $errors = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(30000) -or -not $output.Wait(2000) -or -not $errors.Wait(2000)) {
            throw '合成安装器未在限定时间内结束。'
        }
        Assert-LauncherTest ($process.ExitCode -eq $ExpectedCode -and $output.Result.Contains($ExpectedOutput)) (
            "预期退出码 $ExpectedCode 和输出「$ExpectedOutput」，实际退出码 $($process.ExitCode)：`n$($output.Result)`n$($errors.Result)")
    }
    finally {
        if (-not $process.HasExited) { $process.Kill(); $process.WaitForExit() }
        $process.Dispose()
    }
}

$temp = Join-Path ([IO.Path]::GetTempPath()) ('claude-windows-launcher-' + [guid]::NewGuid().ToString('N'))
try {
    [IO.Directory]::CreateDirectory($temp) | Out-Null
    $scriptFiles = @('install-windows.bat', 'install-windows.ps1') + @(
        Get-ChildItem -LiteralPath (Join-Path $root 'scripts'), (Join-Path $root 'tests') -Filter '*.ps1' -File |
            ForEach-Object FullName)
    foreach ($file in $scriptFiles) {
        $path = if ([IO.Path]::IsPathRooted($file)) { $file } else { Join-Path $root $file }
        $text = $Utf8NoBom.GetString([IO.File]::ReadAllBytes($path))
        Assert-LauncherTest ($text[0] -ne [char]0xFEFF) "文件必须为 UTF-8 无 BOM：$file"
    }
    foreach ($relative in 'install-windows.bat', 'scripts\Invoke-Utf8Script.ps1') {
        Assert-LauncherTest ([IO.File]::ReadAllText((Join-Path $root $relative)) -notmatch '[^\u0000-\u007F]') "CMD/5.1 引导文件必须为 ASCII：$relative"
    }
    Assert-LauncherTest (Test-PowerShell7Version "PowerShell 7.6.0`r`n") '应接受最低版本 PowerShell 7.6。'
    Assert-LauncherTest (-not (Test-PowerShell7Version 'PowerShell 7.5.11')) '不应选择较旧的 PowerShell 7。'
    Assert-LauncherTest (-not (Test-PowerShell7Version 'PowerShell 7.7.0-preview.1')) '默认不选择预览版。'
    if ($PSVersionTable.PSEdition -eq 'Core') {
        $version = Get-InstallerPowerShellVersion (Join-Path $PSHOME 'pwsh.exe')
        Assert-LauncherTest ($version.Trim() -eq "PowerShell $($PSVersionTable.PSVersion)") '未能正确探测当前 pwsh.exe 版本。'
    }

    $missingExe = Join-Path $temp 'not-installed.exe'
    $nativeError = 0
    try { Start-InstallerHost ([pscustomobject]@{ Path = $missingExe }) $temp $false $false $false }
    catch { $nativeError = Get-LaunchWin32Error $_.Exception }
    Assert-LauncherTest ($nativeError -eq 2) '启动错误必须保留原生 Win32 错误码。'

    $defaultContext = New-InstallerContext @{} $temp
    Assert-LauncherTest ($defaultContext.Interactive -and $defaultContext.OriginalUserSid -match '^S-1-') '默认应打开菜单并记录原用户 SID。'
    foreach ($action in 'install', 'uninstall', 'disable-updates', 'enable-updates', 'sync-skills', 'unsync-skills') {
        $context = New-InstallerContext @{ Action = $action; Language = 'zh-TW' } $temp
        Assert-LauncherTest (-not $context.Interactive -and $context.Action -eq $action -and $context.Language -eq 'zh-TW') "非交互操作未保留：$action"
    }
    Assert-LauncherError { New-InstallerStage (Join-Path $temp '缺少安装包') $defaultContext $temp } '安装文件不完整'
    Assert-LauncherTest (-not (Test-Path -LiteralPath (Join-Path $temp 'ClaudeDesktopZhCnInstaller'))) '缺少载荷时不应先创建暂存目录。'
    Assert-LauncherTest (-not (Wait-InstallerReady $temp ([pscustomobject]@{ HasExited = $true }) $false)) '直接启动失败不能报告就绪。'
    $ready = Join-Path $temp 'installer.ready'
    [IO.File]::WriteAllText($ready, '')
    Assert-LauncherError { Wait-InstallerExit $temp } '提前退出'
    Remove-Item -LiteralPath $ready

    # 模拟运行时发现和 UAC，不申请真实权限或打开 Terminal。
    $script:testPwsh = 'C:\Program Files\PowerShell\7\pwsh.exe'
    $script:testTerminal = 'C:\Terminal\wt.exe'
    function Find-InstallerPowerShell7 { $script:testPwsh }
    function Get-Command {
        param($Name, $CommandType, $ErrorAction)
        if ($Name -ne 'wt.exe' -or $CommandType -ne 'Application') { throw "意外的命令发现：$Name" }
        if ($script:testTerminal) { [pscustomobject]@{ Path = $script:testTerminal } }
    }
    $terminalName = 'Windows Terminal + PowerShell 7'
    $batchOrder = "$terminalName,PowerShell 7,Windows PowerShell 5.1"
    $stagePath = Join-Path $temp '中文 暂存 [样例]'
    $strict = @(Get-InstallerHosts $false $stagePath)
    $batch = @(Get-InstallerHosts $true $stagePath)
    Assert-LauncherTest (($strict.Name -join ',') -eq $terminalName) 'PS1 入口只允许 Terminal + PowerShell 7。'
    Assert-LauncherTest (($batch.Name -join ',') -eq $batchOrder) 'BAT 兼容回退顺序不正确。'
    $terminalStart = New-InstallerStartInfo $strict[0] $stagePath $false $true $false
    $stagedEntry = Join-Path $stagePath 'install-windows.ps1'
    Assert-LauncherTest ($terminalStart.UseShellExecute -and $terminalStart.Verb -eq 'runas' -and $terminalStart.FileName -eq $script:testTerminal) 'Terminal 应通过系统 UAC 启动。'
    Assert-LauncherTest ($terminalStart.Arguments.StartsWith(('-w new new-tab -d "{0}" "{1}" ' -f $stagePath, $script:testPwsh))) 'Terminal 应在新窗口中启动指定的 pwsh.exe。'
    Assert-LauncherTest ($terminalStart.Arguments.EndsWith(('-NonInteractive -File "{0}" -RunStaged' -f $stagedEntry))) '非交互也走 Terminal，并引用绝对脚本路径。'
    Assert-LauncherTest (@(Get-InstallerHosts $false "$temp;分隔符").Count -eq 0) '不能把含分号的暂存路径交给 wt 解析。'
    $savedTerminal = $script:testTerminal
    $script:testTerminal = $null
    Assert-LauncherTest (@(Get-InstallerHosts $false $temp).Count -eq 0) '缺少 Terminal 时 PS1 必须停止。'
    Assert-LauncherTest (((Get-InstallerHosts $true $temp).Name -join ',') -eq 'PowerShell 7,Windows PowerShell 5.1') '缺少 Terminal 时仅 BAT 可使用直接启动。'
    $script:testTerminal = $savedTerminal
    $savedPwsh = $script:testPwsh
    $script:testPwsh = $null
    Assert-LauncherTest (@(Get-InstallerHosts $false $temp).Count -eq 0) '缺少 PowerShell 7 时 PS1 必须停止。'
    Assert-LauncherTest (((Get-InstallerHosts $true $temp).Name -join ',') -eq 'Windows PowerShell 5.1') '缺少 PowerShell 7 时仅 BAT 可回退 5.1。'
    $script:testPwsh = $savedPwsh

    $script:started = @()
    $script:launchErrors = @{}
    $script:confirmReady = $true
    $script:waited = $false
    function Test-InstallerAdministrator { return $false }
    function Wait-InstallerReady { return $script:confirmReady }
    function Wait-InstallerExit { $script:waited = $true; return 37 }
    function Start-InstallerHost {
        param($Candidate, $StageDirectory, $Interactive, $Elevate)
        Assert-LauncherTest $Elevate '非管理员启动必须明确请求 UAC。'
        $script:started += $Candidate.Name
        if ($script:launchErrors[$Candidate.Name]) {
            throw [ComponentModel.Win32Exception]::new([int]$script:launchErrors[$Candidate.Name])
        }
    }
    foreach ($failure in @(@(1223, '已取消 UAC'), @(1260, '组织策略'))) {
        $script:started = @()
        $script:launchErrors[$terminalName] = $failure[0]
        Assert-LauncherError { Invoke-InstallerLaunch $temp $true $true } $failure[1]
        Assert-LauncherTest (($script:started -join ',') -eq $terminalName) 'UAC 或策略拒绝后不能回退。'
    }
    $script:started = @()
    $script:launchErrors[$terminalName] = 1920
    Assert-LauncherError { Invoke-InstallerLaunch $temp $true $false } '无法启动安装器'
    Assert-LauncherTest (($script:started -join ',') -eq $terminalName) '严格 PS1 入口不应回退。'
    $script:started = @()
    Assert-LauncherTest ((Invoke-InstallerLaunch $temp $true $true) -eq 37) 'BAT 应在 Terminal 明确不可用时直接启动 PowerShell 7。'
    Assert-LauncherTest (($script:started -join ',') -eq "$terminalName,PowerShell 7") 'BAT 回退顺序不正确。'
    $script:started = @()
    $script:launchErrors['PowerShell 7'] = 2
    Assert-LauncherTest ((Invoke-InstallerLaunch $temp $true $true) -eq 37) 'BAT 应在 PowerShell 7 不可用时使用 5.1。'
    Assert-LauncherTest (($script:started -join ',') -eq $batchOrder) 'BAT 应逐级回退。'
    $script:started = @()
    $script:launchErrors = @{}
    $script:confirmReady = $false
    Assert-LauncherError { Invoke-InstallerLaunch $temp $true $true } '未能确认安装器启动'
    Assert-LauncherTest (($script:started -join ',') -eq $terminalName) '启动状态不明时不能重复运行。'
    $script:started = @()
    $script:confirmReady = $true
    $script:waited = $false
    Assert-LauncherTest ((Invoke-InstallerLaunch $temp $false $false) -eq 37 -and $script:waited) '非交互应等待 Terminal 内安装器的退出码。'
    Assert-LauncherTest (($script:started -join ',') -eq $terminalName) '非交互仍应走 Terminal。'
    Assert-LauncherError { Invoke-StagedInstaller $temp } '没有获得管理员权限'

    # 用真实 BAT 和两个解释器运行合成载荷；只替换管理员检测、机器依赖和暂存根。
    $source = Join-Path $temp '中文 安装包 [测试];样例'
    $scripts = Join-Path $source 'scripts'
    [IO.Directory]::CreateDirectory($scripts) | Out-Null
    [IO.Directory]::CreateDirectory((Join-Path $source 'resources')) | Out-Null
    Copy-Item -LiteralPath (Join-Path $root 'install-windows.bat') -Destination $source
    $loader = Join-Path $root 'scripts\Invoke-Utf8Script.ps1'
    Copy-Item -LiteralPath $loader -Destination $scripts
    $installerPath = Join-Path $root 'scripts\install_windows.ps1'
    $installerAst = [Management.Automation.Language.Parser]::ParseInput([IO.File]::ReadAllText($installerPath), [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw ($errors -join "`n") }
    $logFunctions = ($installerAst.EndBlock.Statements | Where-Object {
        $_ -is [Management.Automation.Language.FunctionDefinitionAst] -and $_.Name -in 'Start-InstallLog', 'Stop-InstallLog'
    } | ForEach-Object { $_.Extent.Text }) -join "`n"
    $payload = @'
param([switch]$Interactive, [string]$Action, [string]$Language, [switch]$AllowTakeOwnership,
    [string]$ClaudePath, [string]$OriginalUserSid, [string]$OriginalUserProfile,
    [string]$OriginalAppData, [string]$OriginalLocalAppData, [string]$OriginalScoop)
$Utf8NoBom = [Text.UTF8Encoding]::new($false)
'@ + "`n" + $logFunctions + "`n" + @'
Start-InstallLog
Write-Host '中文日志内容'
Stop-InstallLog
$result = @{} + $PSBoundParameters
$result.Interactive = [bool]$Interactive
$result.AllowTakeOwnership = [bool]$AllowTakeOwnership
$result.OwnershipConsent = $env:CLAUDE_ZH_ALLOW_TAKE_OWNERSHIP
$result.SkipUpdateCheck = $env:CLAUDE_ZH_SKIP_UPDATE_CHECK
$result.Runtime = $PSVersionTable.PSEdition
$result.Text = '中文载荷'
[IO.File]::WriteAllText((Join-Path $PSScriptRoot '..\received.json'), ($result | ConvertTo-Json), $Utf8NoBom)
exit 37
'@
    [IO.File]::WriteAllText((Join-Path $scripts 'install_windows.ps1'), $payload, $Utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $source 'resources\manifest.json'), '{}', $Utf8NoBom)

    $legacy = $PSVersionTable.PSEdition -eq 'Desktop'
    $expectedRuntime = if ($legacy) { 'Desktop' } else { 'Core' }
    $synthetic = $launcher.Replace($definitions['Test-InstallerAdministrator'], 'function Test-InstallerAdministrator { return $true }').Replace(
        '[string]$StageBase = [Environment]::GetFolderPath(''LocalApplicationData'')', '[string]$StageBase = $env:TEMP')
    $paths = $definitions['Get-InstallerHosts'].Replace("Get-Command -Name 'wt.exe' -CommandType Application -ErrorAction SilentlyContinue", '@()')
    $synthetic = $synthetic.Replace($definitions['Get-InstallerHosts'], $paths)
    if ($legacy) {
        $synthetic = $synthetic.Replace($definitions['Find-InstallerPowerShell7'], 'function Find-InstallerPowerShell7 {}')
    }
    [IO.File]::WriteAllText((Join-Path $source 'install-windows.ps1'), $synthetic, $Utf8NoBom)

    $claude = Join-Path $source "Claude [自定义];O'Brien!"
    $command = '/d /s /c ""{0}" uninstall zh-HK -AllowTakeOwnership -ClaudePath ".\{1}""' -f (Join-Path $source 'install-windows.bat'), (Split-Path -Leaf $claude)
    $start = [Diagnostics.ProcessStartInfo]::new((Join-Path ([Environment]::SystemDirectory) 'cmd.exe'), $command)
    $start.WorkingDirectory = $source
    $start.EnvironmentVariables['TEMP'] = $source
    $start.EnvironmentVariables['TMP'] = $source
    $start.EnvironmentVariables['SCOOP'] = (Join-Path $source '自定义 Scoop') + '\'
    $start.EnvironmentVariables['CLAUDE_PATH'] = Join-Path $source '环境变量路径不应优先'
    $start.EnvironmentVariables['CLAUDE_ZH_SKIP_UPDATE_CHECK'] = '1'
    $start.EnvironmentVariables['CLAUDE_ZH_ALLOW_TAKE_OWNERSHIP'] = 'yes'
    if ($legacy) {
        # 只对这个 CMD 子进程模拟没有 pwsh.exe。
        $start.EnvironmentVariables.Remove('ProgramW6432')
        $start.EnvironmentVariables['Path'] = [Environment]::SystemDirectory
    }
    else {
        $start.EnvironmentVariables['Path'] = "$PSHOME;$env:PATH"
    }
    $expectedNotice = if ($legacy) { 'https://github.com/PowerShell/PowerShell/releases/latest' } else { 'PowerShell 7' }
    Invoke-LauncherTestProcess $start 37 $expectedNotice

    $staged = @(Get-ChildItem -LiteralPath (Join-Path $source 'ClaudeDesktopZhCnInstaller') -Directory)
    Assert-LauncherTest ($staged.Count -eq 1) '一次调用只能成功暂存一份安装包。'
    $stage = $staged[0].FullName
    $received = [IO.File]::ReadAllText((Join-Path $stage 'received.json'), $Utf8NoBom) | ConvertFrom-Json
    Assert-LauncherTest ($received.Runtime -eq $expectedRuntime -and $received.Text -ceq '中文载荷') '运行时或无 BOM 中文解析不正确。'
    Assert-LauncherTest ($received.Action -eq 'uninstall' -and $received.Language -eq 'zh-HK' -and -not $received.Interactive) 'BAT 转发的操作参数未保留。'
    Assert-LauncherTest ($received.OriginalUserSid -eq $defaultContext.OriginalUserSid -and $received.ClaudePath -ceq $claude) '没有正确交接原用户 SID 或自定义路径。'
    foreach ($property in 'OriginalUserProfile', 'OriginalAppData', 'OriginalLocalAppData') {
        Assert-LauncherTest ($received.$property -eq $defaultContext[$property]) "没有正确传递 $property。"
    }
    Assert-LauncherTest ($received.OriginalScoop -ceq $start.EnvironmentVariables['SCOOP']) '原用户 Scoop 目录未原样传递。'
    Assert-LauncherTest ($received.AllowTakeOwnership -and $received.OwnershipConsent -eq 'yes' -and $received.SkipUpdateCheck -eq '1') '未传递授权或更新检查选项。'
    foreach ($file in 'launch-context.json', 'install-windows-launch.log', 'install-windows.log', 'received.json', 'installer.exit') {
        $text = $Utf8NoBom.GetString([IO.File]::ReadAllBytes((Join-Path $stage $file)))
        Assert-LauncherTest ($text[0] -ne [char]0xFEFF) "生成文件必须是无 BOM 的 UTF-8：$file"
        if ($file -eq 'install-windows.log') {
            Assert-LauncherTest ($text.Contains('中文日志内容')) '安装日志未保留中文。'
        }
    }
    Write-Host "PASS：双入口、兼容回退、UTF-8 无 BOM、UAC 保护、原用户参数和退出码（$($PSVersionTable.PSVersion)）。"
}
finally {
    if (Test-Path -LiteralPath $temp -PathType Container) { Remove-Item -LiteralPath $temp -Recurse -Force }
}

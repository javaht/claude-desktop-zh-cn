[CmdletBinding(DefaultParameterSetName = 'Launch')]
param(
    [Parameter(Position = 0, ParameterSetName = 'Launch')]
    [ValidateSet('install', 'uninstall', 'disable-updates', 'enable-updates', 'sync-skills', 'unsync-skills')]
    [string]$Action = 'install',

    [Parameter(Position = 1, ParameterSetName = 'Launch')]
    [ValidateSet('zh-CN', 'zh-TW', 'zh-HK')]
    [string]$Language = 'zh-CN',

    [Parameter(ParameterSetName = 'Launch')][switch]$Interactive,
    [Parameter(ParameterSetName = 'Launch')][string]$ClaudePath,
    [Parameter(ParameterSetName = 'Launch')][switch]$AllowTakeOwnership,
    [Parameter(ParameterSetName = 'Launch', DontShow)][switch]$FromBatch,
    [Parameter(Mandatory, ParameterSetName = 'Staged', DontShow)][switch]$RunStaged
)

$ErrorActionPreference = 'Stop'
$Utf8NoBom = [Text.UTF8Encoding]::new($false)

function Test-InstallerAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        return [Security.Principal.WindowsPrincipal]::new($identity).IsInRole(
            [Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    finally {
        $identity.Dispose()
    }
}

function Test-PowerShell7Version {
    param([string]$VersionText)

    return ($VersionText.Trim() -match '^PowerShell (\d+\.\d+\.\d+(?:\.\d+)?)$') -and
        ([version]$Matches[1] -ge [version]'7.6.0')
}

function Get-LaunchWin32Error {
    param([Exception]$Exception)

    while ($Exception) {
        if ($Exception -is [ComponentModel.Win32Exception]) {
            return $Exception.NativeErrorCode
        }
        $Exception = $Exception.InnerException
    }
    return -1
}

function Test-LaunchUnavailable {
    param([Exception]$Exception)
    return (Get-LaunchWin32Error $Exception) -in 2, 3, 50, 1155, 1920
}

function Get-InstallerPowerShellVersion {
    param([string]$Path)

    $start = [Diagnostics.ProcessStartInfo]::new($Path, '-NoLogo -NoProfile -NonInteractive -Version')
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    try {
        $process = [Diagnostics.Process]::Start($start)
    }
    catch {
        if (Test-LaunchUnavailable $_.Exception) { return }
        throw
    }
    try {
        $output = $process.StandardOutput.ReadToEndAsync()
        $null = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(5000)) {
            if (-not $process.HasExited) { $process.Kill() }
            return
        }
        if ($process.ExitCode -eq 0 -and $output.Wait(1000)) { return $output.Result }
    }
    finally {
        $process.Dispose()
    }
}

function Find-InstallerPowerShell7 {
    $programFiles = [Environment]::GetFolderPath('ProgramFiles')
    $paths = @(
        if ($programFiles) { Join-Path $programFiles 'PowerShell\7\pwsh.exe' }
        Get-Command -Name 'pwsh.exe' -CommandType Application -All -ErrorAction SilentlyContinue |
            ForEach-Object { $_.Path }
        if ($PSVersionTable.PSEdition -eq 'Core') { Join-Path $PSHOME 'pwsh.exe' }
    )
    foreach ($path in ($paths | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        try {
            if (Test-PowerShell7Version (Get-InstallerPowerShellVersion $path)) { return $path }
        }
        catch {
            throw "无法检查 PowerShell 7：$($_.Exception.Message)。如受组织策略限制，请联系管理员。"
        }
    }
}

function Get-InstallerHosts {
    param([bool]$FromBatch, [string]$StageDirectory)

    $pwsh = Find-InstallerPowerShell7
    if ($pwsh) {
        # wt 把分号解释成新命令；此类路径只可从 BAT 的直接启动路径使用。
        if ($StageDirectory -notlike '*;*' -and $pwsh -notlike '*;*') {
            $terminal = Get-Command -Name 'wt.exe' -CommandType Application -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($terminal) {
                [pscustomobject]@{ Name = 'Windows Terminal + PowerShell 7'; Path = $terminal.Path; PowerShell = $pwsh; Terminal = $true; Legacy = $false }
            }
        }
        if ($FromBatch) {
            [pscustomobject]@{ Name = 'PowerShell 7'; Path = $pwsh; Terminal = $false; Legacy = $false }
        }
    }
    if ($FromBatch) {
        $legacy = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
        if (Test-Path -LiteralPath $legacy -PathType Leaf) {
            [pscustomobject]@{ Name = 'Windows PowerShell 5.1'; Path = $legacy; Terminal = $false; Legacy = $true }
        }
    }
}

function Write-PowerShellInstallLinks {
    Write-Host '  Windows Terminal（Microsoft Store）：https://apps.microsoft.com/detail/9n0dx20hk701'
    Write-Host '  PowerShell 7（Microsoft Store）：https://www.microsoft.com/store/apps/9MZ1SNWT0N5D'
    Write-Host '  商店不可用时，从官方 GitHub Releases 获取 PowerShell 7：'
    Write-Host '  https://github.com/PowerShell/PowerShell/releases/latest'
    Write-Host '  微软安装指南：https://learn.microsoft.com/en-us/powershell/scripting/install/installing-powershell-on-windows'
}

function New-InstallerContext {
    param([System.Collections.IDictionary]$Options, [string]$SourceDirectory)

    $customPath = if ($Options['ClaudePath']) { $Options['ClaudePath'] } else { $env:CLAUDE_PATH }
    if ($customPath) {
        Push-Location -LiteralPath $SourceDirectory
        try {
            $provider = $null
            $drive = $null
            $customPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath(
                $customPath, [ref]$provider, [ref]$drive)
            if ($provider.Name -ne 'FileSystem') { throw '-ClaudePath 和 CLAUDE_PATH 必须指向文件系统目录。' }
        }
        finally {
            Pop-Location
        }
    }

    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        $profilePath = [Environment]::GetFolderPath('UserProfile')
        $appData = [Environment]::GetFolderPath('ApplicationData')
        $localAppData = [Environment]::GetFolderPath('LocalApplicationData')
        return [ordered]@{
            Interactive = [bool]$Options['Interactive'] -or
                ('Interactive' -notin $Options.Keys -and 'Action' -notin $Options.Keys -and 'Language' -notin $Options.Keys)
            Action = if ('Action' -in $Options.Keys) { $Options['Action'] } else { 'install' }
            Language = if ('Language' -in $Options.Keys) { $Options['Language'] } else { 'zh-CN' }
            AllowTakeOwnership = [bool]$Options['AllowTakeOwnership']
            ClaudePath = [string]$customPath
            OriginalUserSid = $identity.User.Value
            OriginalUserProfile = if ($profilePath) { $profilePath } else { [string]$env:USERPROFILE }
            OriginalAppData = if ($appData) { $appData } else { [string]$env:APPDATA }
            OriginalLocalAppData = if ($localAppData) { $localAppData } else { [string]$env:LOCALAPPDATA }
            OriginalScoop = [string]$env:SCOOP
            OwnershipConsent = [string]$env:CLAUDE_ZH_ALLOW_TAKE_OWNERSHIP
            SkipUpdateCheck = [string]$env:CLAUDE_ZH_SKIP_UPDATE_CHECK
        }
    }
    finally {
        $identity.Dispose()
    }
}

function Assert-InstallerPayload {
    param([string]$Directory)

    foreach ($relativePath in @('install-windows.ps1', 'scripts\Invoke-Utf8Script.ps1', 'scripts\install_windows.ps1', 'resources\manifest.json')) {
        if (-not (Test-Path -LiteralPath (Join-Path $Directory $relativePath) -PathType Leaf)) {
            throw "安装文件不完整（缺少 $relativePath）。请重新解压完整项目，保留同级 scripts 和 resources 目录。"
        }
    }
}

function New-InstallerStage {
    param([string]$SourceDirectory, [System.Collections.IDictionary]$Context,
        [string]$StageBase = [Environment]::GetFolderPath('LocalApplicationData'))

    Assert-InstallerPayload $SourceDirectory
    if (-not $StageBase) { $StageBase = [IO.Path]::GetTempPath() }
    $tempDrive = [IO.Path]::GetPathRoot($StageBase)
    if ($tempDrive -notmatch '^[A-Za-z]:[\\/]$' -or [IO.DriveInfo]::new($tempDrive).DriveType -ne [IO.DriveType]::Fixed) {
        throw "暂存目录不在本地固定磁盘上：$StageBase。请使用本地 Windows 路径。"
    }
    # 用长路径暂存，避免 %TEMP% 和解压目录的 8.3 短路径引起复制失败。
    $source = (Get-Item -LiteralPath $SourceDirectory).FullName
    $base = (Get-Item -LiteralPath $StageBase).FullName
    $stage = Join-Path (Join-Path $base 'ClaudeDesktopZhCnInstaller') ([guid]::NewGuid().ToString('N'))
    try {
        [IO.Directory]::CreateDirectory($stage) | Out-Null
        foreach ($name in @('install-windows.ps1', 'scripts', 'resources')) {
            Copy-Item -LiteralPath (Join-Path $source $name) -Destination $stage -Recurse -Force
        }
        Assert-InstallerPayload $stage
        [IO.File]::WriteAllText((Join-Path $stage 'launch-context.json'), ($Context | ConvertTo-Json -Compress), $Utf8NoBom)
    }
    catch {
        throw "无法暂存安装文件：$($_.Exception.Message)`n来源：$source`n暂存：$stage"
    }
    return $stage
}

function Write-InstallerLaunchLog {
    param([string]$StageDirectory, [string]$Message)

    [IO.File]::AppendAllText((Join-Path $StageDirectory 'install-windows-launch.log'), "$Message`r`n", $Utf8NoBom)
}

function New-InstallerStartInfo {
    param($Candidate, [string]$StageDirectory, [bool]$Interactive, [bool]$Elevate, [bool]$FromBatch)

    $arguments = '-NoLogo -NoProfile'
    if ($FromBatch -or (Get-ExecutionPolicy -Scope Process) -eq 'RemoteSigned') {
        # Windows Terminal 或跨账户提权不一定继承调用者进程的执行策略。
        $arguments += ' -ExecutionPolicy RemoteSigned'
    }
    if (-not $Interactive) { $arguments += ' -NonInteractive' }
    $stagedLauncher = Join-Path $StageDirectory 'install-windows.ps1'
    if ($Candidate.Legacy) {
        $loader = Join-Path $StageDirectory 'scripts\Invoke-Utf8Script.ps1'
        $arguments += ' -File "{0}" "{1}" -RunStaged' -f $loader, $stagedLauncher
    }
    else {
        $arguments += ' -File "{0}" -RunStaged' -f $stagedLauncher
    }
    if ($Candidate.Terminal) {
        $arguments = '-w new new-tab -d "{0}" "{1}" {2}' -f $StageDirectory, $Candidate.PowerShell, $arguments
    }
    $start = [Diagnostics.ProcessStartInfo]::new($Candidate.Path, $arguments)
    $start.WorkingDirectory = $StageDirectory
    $start.UseShellExecute = $Elevate -or $Interactive -or $Candidate.Terminal
    if ($Elevate) { $start.Verb = 'runas' }
    return $start
}

function Start-InstallerHost {
    param($Candidate, [string]$StageDirectory, [bool]$Interactive, [bool]$Elevate, [bool]$FromBatch)

    # Start-Process 不保留原生 Win32 错误码，无法可靠识别 UAC 取消。
    [Diagnostics.Process]::Start((New-InstallerStartInfo $Candidate $StageDirectory $Interactive $Elevate $FromBatch))
}

function Wait-InstallerReady {
    param([string]$StageDirectory, $Process, [bool]$Terminal)

    $readyPath = Join-Path $StageDirectory 'installer.ready'
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while (-not (Test-Path -LiteralPath $readyPath -PathType Leaf)) {
        # wt 可能委托给其他进程，其退出不代表 PowerShell 没有启动。
        if ($timer.Elapsed.TotalSeconds -ge 12 -or (-not $Terminal -and $Process -and $Process.HasExited)) {
            return (Test-Path -LiteralPath $readyPath -PathType Leaf)
        }
        Start-Sleep -Milliseconds 150
    }
    return $true
}

function Wait-InstallerExit {
    param([string]$StageDirectory)

    $readyPath = Join-Path $StageDirectory 'installer.ready'
    while ($true) {
        try {
            [IO.File]::OpenRead($readyPath).Dispose()
            break
        }
        catch [IO.IOException] {
            # 子进程持有排他句柄；即使窗口被关闭或进程崩溃，系统也会释放它。
            if (($_.Exception.GetBaseException().HResult -band 0xffff) -ne 32) { throw }
            Start-Sleep -Milliseconds 150
        }
    }
    $resultPath = Join-Path $StageDirectory 'installer.exit'
    $code = 0
    if (-not (Test-Path -LiteralPath $resultPath -PathType Leaf) -or
        -not [int]::TryParse([IO.File]::ReadAllText($resultPath), [ref]$code)) {
        throw "安装器提前退出，没有返回有效的结果。请查看日志目录：$StageDirectory"
    }
    return $code
}

function Invoke-InstallerLaunch {
    param([string]$StageDirectory, [bool]$Interactive, [bool]$FromBatch)

    $hosts = @(Get-InstallerHosts $FromBatch $StageDirectory)
    $logPath = Join-Path $StageDirectory 'install-windows-launch.log'
    $elevate = -not (Test-InstallerAdministrator)
    $lastUnavailable = $null
    if ($hosts.Count -eq 0) {
        Write-PowerShellInstallLinks
        if ($FromBatch) { throw '没有找到可用的 PowerShell 7.6+ 或 Windows PowerShell 5.1。' }
        throw '此入口需要可用的 Windows Terminal 和 PowerShell 7.6 或更新稳定版。请检查安装及路径，或双击 BAT 使用兼容模式。'
    }
    if ($FromBatch -and -not $hosts[0].Terminal -and -not $hosts[0].Legacy) {
        Write-Host 'Windows Terminal 不可用，改用 PowerShell 7 直接运行。' -ForegroundColor Yellow
    }

    foreach ($candidate in $hosts) {
        if ($candidate.Legacy) {
            Write-Host '无法使用 PowerShell 7.6+，将使用 Windows PowerShell 5.1 兼容模式。' -ForegroundColor Yellow
            Write-PowerShellInstallLinks
        }
        Write-InstallerLaunchLog $StageDirectory "启动方式：$($candidate.Name)；请求 UAC：$elevate"
        try {
            $process = Start-InstallerHost $candidate $StageDirectory $Interactive $elevate $FromBatch
        }
        catch {
            $code = Get-LaunchWin32Error $_.Exception
            Write-InstallerLaunchLog $StageDirectory "启动失败（Win32 $code）：$($_.Exception.Message)"
            if ($code -eq 1223) { throw "已取消 UAC 管理员授权，未修改 Claude Desktop。启动日志：$logPath" }
            # 仅在系统明确未创建启动进程时回退；策略错误和不明确的状态都停止。
            if ($FromBatch -and (Test-LaunchUnavailable $_.Exception)) {
                $lastUnavailable = "$($candidate.Name) 无法启动（Win32 $code）"
                Write-Host "$lastUnavailable，检查兼容启动方式。" -ForegroundColor Yellow
                continue
            }
            Write-PowerShellInstallLinks
            throw "无法启动安装器：$($_.Exception.Message)。如受组织策略限制，请联系管理员。启动日志：$logPath"
        }

        try {
            if (-not (Wait-InstallerReady $StageDirectory $process $candidate.Terminal)) {
                Write-InstallerLaunchLog $StageDirectory '已发出启动请求，但尚未确认安装器接管。'
                throw "未能确认安装器启动，不会自动重试。请查看新窗口和启动日志：$logPath。若是组织策略拦截，请联系管理员。"
            }
            Write-Host "安装器已在 $($candidate.Name) 中启动。日志目录：$StageDirectory"
            if ($FromBatch -or -not $Interactive) {
                $code = Wait-InstallerExit $StageDirectory
                Write-InstallerLaunchLog $StageDirectory "安装器退出码：$code"
                if ($code -ne 0) { Write-Host "操作未完成，请查看日志：$StageDirectory" -ForegroundColor Red }
                return $code
            }
            return 0
        }
        finally {
            if ($process) { $process.Dispose() }
        }
    }
    Write-PowerShellInstallLinks
    throw "所有可用的启动方式均未能启动安装器，未修改 Claude Desktop。最后一次错误：$lastUnavailable。启动日志：$logPath"
}

function Invoke-StagedInstaller {
    param([string]$StageDirectory)

    if (-not (Test-InstallerAdministrator)) { throw '暂存安装器没有获得管理员权限，未修改 Claude Desktop。' }
    $version = $PSVersionTable.PSVersion
    $legacy = $PSVersionTable.PSEdition -eq 'Desktop' -and $version.Major -eq 5 -and $version.Minor -eq 1
    if (-not ($legacy -or (Test-PowerShell7Version "PowerShell $version"))) {
        throw "安装器收到不支持的 PowerShell 版本 $version，未修改 Claude Desktop。"
    }
    Assert-InstallerPayload $StageDirectory
    $context = Get-Content -LiteralPath (Join-Path $StageDirectory 'launch-context.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    $params = @{
        Interactive = [bool]$context.Interactive
        Action = [string]$context.Action
        Language = [string]$context.Language
        AllowTakeOwnership = [bool]$context.AllowTakeOwnership
        ClaudePath = [string]$context.ClaudePath
        OriginalUserSid = [string]$context.OriginalUserSid
        OriginalUserProfile = [string]$context.OriginalUserProfile
        OriginalAppData = [string]$context.OriginalAppData
        OriginalLocalAppData = [string]$context.OriginalLocalAppData
        OriginalScoop = [string]$context.OriginalScoop
    }
    $env:CLAUDE_ZH_SKIP_UPDATE_CHECK = [string]$context.SkipUpdateCheck
    $env:CLAUDE_ZH_ALLOW_TAKE_OWNERSHIP = [string]$context.OwnershipConsent
    Write-InstallerLaunchLog $StageDirectory "已验证暂存安装器；PowerShell $version"
    $ready = [IO.File]::Open((Join-Path $StageDirectory 'installer.ready'), [IO.FileMode]::CreateNew)
    try {
        $installer = Join-Path $StageDirectory 'scripts\install_windows.ps1'
        if ($legacy) {
            & (Join-Path $StageDirectory 'scripts\Invoke-Utf8Script.ps1') $installer $params
        }
        else {
            & $installer @params
        }
        $code = $LASTEXITCODE
        [IO.File]::WriteAllText((Join-Path $StageDirectory 'installer.exit'), [string]$code, $Utf8NoBom)
    }
    finally {
        $ready.Dispose()
    }
    exit $code
}

try {
    if ($env:OS -ne 'Windows_NT') { throw '此安装入口仅适用于 Windows。' }
    [Console]::OutputEncoding = $Utf8NoBom
    if ($RunStaged) {
        Invoke-StagedInstaller $PSScriptRoot
    }
    else {
        if ($PSVersionTable.PSEdition -eq 'Desktop' -and -not $FromBatch) {
            throw 'Run install-windows.bat or open this script in PowerShell 7.6+.'
        }
        $source = (Get-Item -LiteralPath $PSScriptRoot).FullName
        $context = New-InstallerContext $PSBoundParameters $source
        $stage = New-InstallerStage $source $context
        exit (Invoke-InstallerLaunch $stage $context.Interactive $FromBatch)
    }
}
catch {
    $message = $_.Exception.Message
    if ($RunStaged -and (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'launch-context.json') -PathType Leaf)) {
        try { Write-InstallerLaunchLog $PSScriptRoot "暂存安装器失败：$message" } catch { }
    }
    Write-Host "[错误] $message" -ForegroundColor Red
    exit 1
}

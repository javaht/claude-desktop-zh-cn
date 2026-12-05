$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Load-InstallerFunctions.ps1') -FunctionNames @(
    'Wait-ProcessesExit',
    'Stop-ProcessById',
    'Stop-ClaudeProcessesGracefully'
)

# Keep this file pure ASCII: Windows PowerShell 5.1 reads BOM-less scripts as ANSI.
# Windows-only: calls the real taskkill.exe.
# When Claude Desktop is running during a reinstall, child processes exit on their own
# right after the main process is killed. taskkill then prints
# `ERROR: The process "N" not found.` to stderr, and under $ErrorActionPreference = 'Stop'
# PowerShell 5.1 turns that into a terminating error, which aborted the whole installer
# while it was still closing the app (reproduced on Claude Desktop 18.35363.2).

if ($env:OS -ne 'Windows_NT') {
    Write-Host 'SKIP: needs taskkill.exe.'
    exit 0
}

# Windows PIDs are always a multiple of 4, so this one can never belong to a process.
$ghostId = 999999
if (Get-Process -Id $ghostId -ErrorAction SilentlyContinue) {
    throw 'The ghost PID unexpectedly exists.'
}

# --- 1. Killing a process that is already gone must not throw ---
Stop-ProcessById -Id $ghostId
Write-Host 'PASS: taskkill on a process that already exited does not throw.' -ForegroundColor Green

# --- 2. The race inside the graceful stop: listed by the enumeration, gone before taskkill ---
$script:Enumerations = 0
function Get-ClaudeDesktopProcesses {
    $script:Enumerations++
    if ($script:Enumerations -le 2) {
        return @([pscustomobject]@{ Id = $ghostId; ProcessName = 'claude'; MainWindowHandle = 0 })
    }
    return @()
}
function Get-ClaudeCoworkProcesses { return @() }
function Stop-CoworkVMService { }

$stopped = $false
try {
    $stopped = Stop-ClaudeProcessesGracefully -TimeoutSeconds 0
}
catch {
    throw "The graceful stop must tolerate a process that exits on its own: $($_.Exception.Message)"
}
if (-not $stopped) {
    throw 'The graceful stop should report success once no process is left.'
}
Write-Host 'PASS: the graceful stop tolerates a process that exits between enumeration and taskkill.' -ForegroundColor Green

# The real taskkill calls above leave a non-zero $LASTEXITCODE behind. CI runs these test
# files one after another in one session and uses $LASTEXITCODE as the step result, so
# reset it explicitly instead of relying on the next test to overwrite it.
exit 0

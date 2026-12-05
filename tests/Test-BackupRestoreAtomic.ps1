$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Load-InstallerFunctions.ps1') -FunctionNames @(
    'Require-File',
    'Align-4',
    'Get-UInt32LE',
    'Get-Int32LE',
    'Get-Sha256Hex',
    'Get-FileSha256Hex',
    'Read-AsarHeader',
    'Read-AsarHeaderFromFile',
    'Get-AsarFileIntegrity',
    'Get-AsarEntryNode',
    'Read-AsarEntryBytes',
    'Get-AsarLastEntry',
    'Get-AsarTailProbe',
    'Test-AsarTail',
    'New-AsarArchive',
    'Test-FileIntact',
    'Get-BackupRoot',
    'Get-ClaudeAppPathFromResources',
    'Move-FileWithRetry',
    'Copy-FileVerified',
    'Test-FilesEqual',
    'Restore-LatestBackup'
)

# Keep this file pure ASCII: Windows PowerShell 5.1 reads BOM-less scripts as ANSI.
# Restore-LatestBackup used to overwrite the live files with Copy-Item -Force, which
# truncates the target before writing. A run that was interrupted (window closed,
# Ctrl+C, antivirus, busy disk) left app.asar / ion-dist.asar at 0 bytes, or at the
# right length with an unwritten tail, and Claude then exited silently on launch
# (issue #265). Backup and restore must now copy to a temp file, verify it with
# SHA-256, and only then replace the target.

$temp = Join-Path ([IO.Path]::GetTempPath()) ('claude-backup-restore-' + [guid]::NewGuid().ToString('N'))
$AsarIntegrityBlockSize = 4MB
# Restore-LatestBackup maps backup paths with Windows separators ("_app\..."), so the
# restore scenarios below only run on Windows. The verified-copy check runs everywhere.
$onWindows = $env:OS -eq 'Windows_NT'

function Assert-SameFile([string]$Expected, [string]$Actual, [string]$Message) {
    if ((Get-FileSha256Hex $Expected) -ne (Get-FileSha256Hex $Actual)) {
        throw $Message
    }
}

function Assert-Throws([scriptblock]$Action, [string]$Pattern, [string]$Message) {
    $threw = $false
    try {
        & $Action
    }
    catch {
        $threw = $true
        if ($_.Exception.Message -notmatch $Pattern) {
            throw "Unexpected error for '$Message': $($_.Exception.Message)"
        }
    }
    if (-not $threw) {
        throw "Expected failure did not happen: $Message"
    }
}

function Set-PatchedState([string]$App, [string]$Resources) {
    [IO.File]::WriteAllText((Join-Path $Resources 'app.asar'), 'PATCHED-app')
    [IO.File]::WriteAllText((Join-Path $Resources 'ion-dist.asar'), 'PATCHED-ion')
    [IO.File]::WriteAllText((Join-Path $App 'Claude.exe'), 'PATCHED-exe')
}

function Assert-PatchedState([string]$App, [string]$Resources, [string]$Message) {
    if ([IO.File]::ReadAllText((Join-Path $Resources 'app.asar')) -ne 'PATCHED-app') { throw "$Message (app.asar was modified)" }
    if ([IO.File]::ReadAllText((Join-Path $Resources 'ion-dist.asar')) -ne 'PATCHED-ion') { throw "$Message (ion-dist.asar was modified)" }
    if ([IO.File]::ReadAllText((Join-Path $App 'Claude.exe')) -ne 'PATCHED-exe') { throw "$Message (Claude.exe was modified)" }
    foreach ($dir in @($Resources, $App)) {
        $leftovers = @(Get-ChildItem -LiteralPath $dir -Filter '*.zh-cn-copy-*.tmp' -File -ErrorAction SilentlyContinue)
        if ($leftovers.Count -gt 0) { throw "$Message (temp file left behind: $($leftovers[0].Name))" }
    }
}

try {
    $app = Join-Path $temp 'app'
    $resources = Join-Path $app 'resources'
    $exe = Join-Path $app 'Claude.exe'
    New-Item -ItemType Directory -Path $resources -Force | Out-Null

    # Two small real archives. Entries are laid out by name, so z.bin is physically last
    # and is the entry whose SHA-256 Test-FileIntact checks.
    $fixture = Join-Path $temp 'fixture'
    New-Item -ItemType Directory -Path $fixture -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $fixture 'a.js'), 'console.log("a")')
    $tail = [byte[]]::new(4096)
    for ($i = 0; $i -lt $tail.Length; $i++) { $tail[$i] = 0xAB }
    [IO.File]::WriteAllBytes((Join-Path $fixture 'z.bin'), $tail)

    $backup = Join-Path $resources '.zh-cn-backups\20260101-000000'
    New-Item -ItemType Directory -Path (Join-Path $backup '_app') -Force | Out-Null
    $backupApp = Join-Path $backup 'app.asar'
    $backupIon = Join-Path $backup 'ion-dist.asar'
    $backupExe = Join-Path $backup '_app\Claude.exe'
    New-AsarArchive $fixture $backupApp
    New-AsarArchive $fixture $backupIon
    [IO.File]::WriteAllText($backupExe, 'ORIGINAL-EXE')

    # --- 1. Copy-FileVerified writes a brand-new file byte for byte ---
    $source = Join-Path $temp 'source.bin'
    $copyTarget = Join-Path $temp 'nested\copy.bin'
    [IO.File]::WriteAllBytes($source, [byte[]]::new(70000))
    Copy-FileVerified -Source $source -Destination $copyTarget
    Assert-SameFile $source $copyTarget 'Copy-FileVerified produced a different file.'
    Write-Host 'PASS: Copy-FileVerified writes a new file byte for byte.'

    if (-not $onWindows) {
        Write-Host 'SKIP: Restore-LatestBackup scenarios need Windows path semantics.'
        return
    }

    # --- 2. Normal restore replaces every live file byte for byte ---
    Set-PatchedState $app $resources
    Restore-LatestBackup $resources
    Assert-SameFile $backupApp (Join-Path $resources 'app.asar') 'app.asar was not restored byte for byte.'
    Assert-SameFile $backupIon (Join-Path $resources 'ion-dist.asar') 'ion-dist.asar was not restored byte for byte.'
    Assert-SameFile $backupExe $exe 'Claude.exe was not restored byte for byte.'
    Write-Host 'PASS: restore replaces app.asar, ion-dist.asar and Claude.exe byte for byte.'

    # --- 3. A repeated restore must not rewrite files that are already original ---
    $script:CopyCalls = 0
    function script:Copy-Item {
        param([string]$LiteralPath, [string]$Destination, [switch]$Force)
        $script:CopyCalls++
        throw 'Copy-Item must not run for a file that already matches its backup.'
    }
    Restore-LatestBackup $resources
    if ($script:CopyCalls -ne 0) {
        throw "A repeated restore rewrote $($script:CopyCalls) file(s) that were already original."
    }
    Assert-SameFile $backupApp (Join-Path $resources 'app.asar') 'The repeated restore changed app.asar.'
    Write-Host 'PASS: a repeated restore does not rewrite files that are already original.'

    # --- 4. A copy that dies half way must leave every live file untouched ---
    Set-PatchedState $app $resources
    function script:Copy-Item {
        param([string]$LiteralPath, [string]$Destination, [switch]$Force)
        [IO.File]::WriteAllBytes($Destination, [byte[]]::new(1024))
        throw 'simulated interruption'
    }
    Assert-Throws { Restore-LatestBackup $resources } 'simulated interruption' 'interrupted restore'
    Assert-PatchedState $app $resources 'An interrupted restore modified the installation.'
    Write-Host 'PASS: an interrupted restore leaves every live file untouched.'

    # --- 5. A temp file with the right length but no data must be rejected ---
    # CopyFile sets the destination length before the data arrives, so an interrupted
    # copy looks complete by size. Only a content check can catch it.
    function script:Copy-Item {
        param([string]$LiteralPath, [string]$Destination, [switch]$Force)
        $stream = [IO.File]::Create($Destination)
        try {
            $stream.SetLength((Get-Item -LiteralPath $LiteralPath).Length)
        }
        finally {
            $stream.Dispose()
        }
    }
    Assert-Throws { Restore-LatestBackup $resources } '\.asar' 'restore of an empty, full-length copy'
    Assert-PatchedState $app $resources 'A copy with the right length but no data was accepted.'
    Write-Host 'PASS: a copy with the right length but no data is rejected before replacing anything.'

    Remove-Item Function:\Copy-Item

    # --- 6. A damaged backup set must be refused before any live file is touched ---
    Set-PatchedState $app $resources
    $lengthBefore = (Get-Item -LiteralPath $backupIon).Length
    $stream = [IO.File]::Open($backupIon, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite)
    try {
        [void]$stream.Seek(-512, [IO.SeekOrigin]::End)
        $stream.Write([byte[]]::new(512), 0, 512)
    }
    finally {
        $stream.Dispose()
    }
    if ((Get-Item -LiteralPath $backupIon).Length -ne $lengthBefore) {
        throw 'The test fixture should keep its length when its tail is zeroed.'
    }
    if (Test-FileIntact $backupIon) {
        throw 'An archive with the right length but a zeroed tail must not pass Test-FileIntact.'
    }
    Assert-Throws { Restore-LatestBackup $resources } 'ion-dist\.asar' 'restore from a damaged backup set'
    Assert-PatchedState $app $resources 'A damaged backup set was restored over the installation.'
    Write-Host 'PASS: a damaged backup set is refused before any live file is touched.'

    # --- 7. Leftover temp files are never restored, and get cleaned up ---
    New-AsarArchive $fixture $backupIon
    Set-PatchedState $app $resources
    $staleInBackup = Join-Path $backup 'app.asar.zh-cn-copy-deadbeef.tmp'
    $staleInLive = Join-Path $resources 'ion-dist.asar.zh-cn-copy-cafebabe.tmp'
    [IO.File]::WriteAllText($staleInBackup, 'leftover')
    [IO.File]::WriteAllText($staleInLive, 'leftover')
    Restore-LatestBackup $resources
    foreach ($stale in @($staleInBackup, $staleInLive)) {
        if (Test-Path -LiteralPath $stale) {
            throw "A leftover temp file was not cleaned up: $stale"
        }
    }
    Assert-SameFile $backupApp (Join-Path $resources 'app.asar') 'app.asar was not restored around the leftover temp files.'
    Assert-SameFile $backupIon (Join-Path $resources 'ion-dist.asar') 'ion-dist.asar was not restored around the leftover temp files.'
    Assert-SameFile $backupExe $exe 'Claude.exe was not restored around the leftover temp files.'
    Write-Host 'PASS: leftover temp files are ignored and cleaned up.'
}
finally {
    if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

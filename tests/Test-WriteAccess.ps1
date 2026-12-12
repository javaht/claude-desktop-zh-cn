$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Load-InstallerFunctions.ps1') -FunctionNames @(
    'Initialize-InstallerModules',
    'Get-BackupRoot',
    'New-BackupSet',
    'Test-WriteAccess',
    'Confirm-TakeOwnership',
    'Take-OwnershipAndGrant',
    'Grant-WriteAccess',
    'Enable-WriteAccess',
    'Assert-WriteAccess',
    'Get-ClaudeAppPathFromResources'
)

Initialize-InstallerModules
foreach ($name in @('Microsoft.PowerShell.Security', 'Microsoft.PowerShell.Utility')) {
    $module = Get-Module $name
    if (-not $module.Path.StartsWith($PSHOME, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Installer loaded a foreign host module: $($module.Path)"
    }
}

# Everything here runs against a throwaway temp directory. The point is to prove that
# permission handling is driven by an actual write probe rather than by reading the
# ACL, and that Grant-WriteAccess never escalates to takeown on writable targets.
# Keep this file pure ASCII: Windows PowerShell 5.1 reads BOM-less scripts as ANSI.

$temp = Join-Path ([IO.Path]::GetTempPath()) ('claude-desktop-perm-' + [guid]::NewGuid().ToString('N'))
$onWindows = $env:OS -eq 'Windows_NT'

try {
    New-Item -ItemType Directory -Path $temp -Force | Out-Null

    # --- Test-WriteAccess: probe based on real I/O ---
    if (-not (Test-WriteAccess $temp)) {
        throw 'Test-WriteAccess should report a writable directory as writable.'
    }
    $file = Join-Path $temp 'probe.txt'
    [IO.File]::WriteAllText($file, 'x')
    if (-not (Test-WriteAccess $file)) {
        throw 'Test-WriteAccess should report a writable file as writable.'
    }
    if (Test-WriteAccess (Join-Path $temp 'does-not-exist')) {
        throw 'Test-WriteAccess should report a missing path as not writable.'
    }

    # The probe must not leave artifacts behind in the target directory.
    $leftovers = @(Get-ChildItem -LiteralPath $temp -Filter '.zh-cn-write-test-*' -Force -ErrorAction SilentlyContinue)
    if ($leftovers.Count -ne 0) {
        throw "Write probe left $($leftovers.Count) temp entr(ies) behind."
    }

    # --- Grant-WriteAccess: already writable means no ACL work at all ---
    $ownerBefore = $null
    if ($onWindows) {
        $ownerBefore = (Get-Acl -LiteralPath $temp).Owner
    }
    if (-not (Grant-WriteAccess $temp)) {
        throw 'Grant-WriteAccess should succeed on an already-writable directory.'
    }
    if ($onWindows) {
        $ownerAfter = (Get-Acl -LiteralPath $temp).Owner
        if ($ownerAfter -ne $ownerBefore) {
            throw "Grant-WriteAccess changed the owner of a writable directory ($ownerBefore -> $ownerAfter)."
        }
    }

    # Missing paths are "nothing to do", not failures.
    if (-not (Grant-WriteAccess (Join-Path $temp 'missing\path'))) {
        throw 'Grant-WriteAccess should treat a missing path as already satisfied.'
    }

    # --- Deny-write targets: probe says no, Grant restores it (current user owns them) ---
    if ($onWindows) {
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

        $locked = Join-Path $temp 'locked.txt'
        [IO.File]::WriteAllText($locked, 'x')
        $acl = Get-Acl -LiteralPath $locked
        $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
                $identity, 'Write', 'None', 'None', 'Deny'))
        Set-Acl -LiteralPath $locked -AclObject $acl

        if (Test-WriteAccess $locked) {
            throw 'Test-WriteAccess should report a deny-write file as not writable.'
        }
        if (-not (Grant-WriteAccess $locked)) {
            throw 'Grant-WriteAccess should restore write access on a deny-write file it owns.'
        }
        if (-not (Test-WriteAccess $locked)) {
            throw 'Write access should be usable after Grant-WriteAccess.'
        }

        $lockedDir = Join-Path $temp 'locked-dir'
        New-Item -ItemType Directory -Path $lockedDir -Force | Out-Null
        $dirAcl = Get-Acl -LiteralPath $lockedDir
        $dirAcl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
                $identity, 'Write', 'ContainerInherit,ObjectInherit', 'None', 'Deny'))
        Set-Acl -LiteralPath $lockedDir -AclObject $dirAcl

        if (Test-WriteAccess $lockedDir) {
            throw 'Test-WriteAccess should report a deny-write directory as not writable.'
        }
        if (-not (Grant-WriteAccess $lockedDir)) {
            throw 'Grant-WriteAccess should restore write access on a deny-write directory it owns.'
        }
    }

    # --- Parent-only FullControl must not pass the inheritance probe ---
    if ($onWindows) {
        $parentOnly = Join-Path $temp 'parent-only'
        New-Item -ItemType Directory -Path $parentOnly | Out-Null
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                $identity, 'FullControl', 'None', 'None', 'Allow'))
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                $identity, 'ReadAndExecute', 'ContainerInherit,ObjectInherit', 'InheritOnly', 'Allow'))
        Set-Acl -LiteralPath $parentOnly -AclObject $acl
        if (Test-WriteAccess $parentOnly) {
            throw 'Parent-only FullControl must not pass the child write probe.'
        }
        if (-not (Grant-WriteAccess $parentOnly)) {
            throw 'Grant-WriteAccess should repair missing child inheritance.'
        }
        $leftovers = @(Get-ChildItem -LiteralPath $parentOnly -Force)
        if ($leftovers.Count) { throw 'Failed inheritance probe left artifacts.' }
    }

    # Stub native commands: never execute takeown/icacls against the real install.
    # Reset global LASTEXITCODE in finally so simulated native failures do not leak
    # into subsequent scripts running in the same PowerShell session.
    try {
        & {
            function Confirm-TakeOwnership { return $true }
            function Test-WriteAccess { return $true }
            function takeown.exe { $global:LASTEXITCODE = 0 }
            function icacls.exe {
                $script:CapturedGrant = $args[2]
                $global:LASTEXITCODE = 0
            }
            if (-not (Take-OwnershipAndGrant $temp)) { throw 'Directory fallback failed.' }
            if ($script:CapturedGrant -ne '*S-1-5-32-544:(OI)(CI)F') {
                throw 'Directory fallback must grant inheritable access.'
            }
            if (-not (Take-OwnershipAndGrant $file)) { throw 'File fallback failed.' }
            if ($script:CapturedGrant -ne '*S-1-5-32-544:F') {
                throw 'File fallback must not include inheritance flags.'
            }
            function icacls.exe { $global:LASTEXITCODE = 5 }
            if (Take-OwnershipAndGrant $temp) { throw 'icacls failure must not report success.' }
            function takeown.exe { $global:LASTEXITCODE = 5 }
            function icacls.exe { throw 'icacls must not run after takeown failure.' }
            if (Take-OwnershipAndGrant $temp) { throw 'takeown failure must not report success.' }
        }
    }
    finally {
        $global:LASTEXITCODE = 0
    }

    # --- Assert-WriteAccess: silent when everything is writable ---
    $resources = Join-Path $temp 'app\resources'
    New-Item -ItemType Directory -Path $resources -Force | Out-Null
    $localeFile = $null
    if ($onWindows) {
        $localeFile = Join-Path $resources 'zh-CN.json'
        [IO.File]::WriteAllText($localeFile, '{}')
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        $localeAcl = Get-Acl -LiteralPath $localeFile
        $localeAcl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
                $identity, 'Write', 'None', 'None', 'Deny'))
        Set-Acl -LiteralPath $localeFile -AclObject $localeAcl
        if (Test-WriteAccess $localeFile) {
            throw 'Test-WriteAccess should report a deny-write locale file as not writable.'
        }
    }
    Assert-WriteAccess $resources 'install'
    if ($onWindows -and -not (Test-WriteAccess $localeFile)) {
        throw 'Assert-WriteAccess should restore write access to existing locale files.'
    }

    # --- Backup preflight: both a leftover root and an existing set are repaired ---
    $backupRoot = Get-BackupRoot $resources
    New-Item -ItemType Directory -Path $backupRoot -Force | Out-Null
    if ($onWindows) {
        $acl = Get-Acl -LiteralPath $backupRoot
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                $identity, 'Write', 'None', 'None', 'Deny'))
        Set-Acl -LiteralPath $backupRoot -AclObject $acl
    }
    $script:CurrentBackupSetPath = $null
    $backupSet = New-BackupSet $resources
    if (-not (Test-WriteAccess $backupSet)) { throw 'New backup set must be writable.' }
    foreach ($cached in @($false, $true)) {
        if ($onWindows) {
            $acl = Get-Acl -LiteralPath $backupSet
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                    $identity, 'Write', 'None', 'None', 'Deny'))
            Set-Acl -LiteralPath $backupSet -AclObject $acl
        }
        $script:CurrentBackupSetPath = if ($cached) { $backupSet } else { $null }
        if ((New-BackupSet $resources) -ne $backupSet) { throw 'Must reuse oldest backup set.' }
        if (-not (Test-WriteAccess $backupSet)) { throw 'Reused backup set must be writable.' }
    }

    # --- Confirm-TakeOwnership: non-interactive runs must not take ownership silently ---
    # No -Interactive, no -AllowTakeOwnership, no env var -> decline, and stay declined
    # so the remaining paths do not each re-ask.
    $script:TakeOwnershipAcknowledged = $false
    $script:TakeOwnershipDeclined = $false
    if (Confirm-TakeOwnership (Join-Path $temp 'needs-ownership')) {
        throw 'Confirm-TakeOwnership should decline when non-interactive without explicit consent.'
    }
    if (-not $script:TakeOwnershipDeclined) {
        throw 'Confirm-TakeOwnership should remember the decline.'
    }
    if (Confirm-TakeOwnership (Join-Path $temp 'needs-ownership-again')) {
        throw 'Confirm-TakeOwnership should keep declining after the first refusal.'
    }

    # --- Assert-WriteAccess: must stop the run when access cannot be obtained ---
    # A genuine "cannot write" state is not portable to fabricate, so stub the
    # producer and assert the contract: false must turn into a hard stop.
    function Enable-WriteAccess {
        param([string]$ResourcesPath)
        return $false
    }
    $threw = $false
    try {
        Assert-WriteAccess $resources 'install'
    }
    catch {
        $threw = $true
    }
    if (-not $threw) {
        throw 'Assert-WriteAccess should throw when write access cannot be obtained.'
    }

    Write-Host 'PASS: write access is decided by a real probe, not by reading the ACL.' -ForegroundColor Green
    Write-Host 'PASS: Grant-WriteAccess leaves already-writable targets untouched.' -ForegroundColor Green
    Write-Host 'PASS: Assert-WriteAccess aborts instead of continuing without write access.' -ForegroundColor Green
}
finally {
    if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

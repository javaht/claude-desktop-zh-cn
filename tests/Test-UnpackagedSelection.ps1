$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Load-InstallerFunctions.ps1') -FunctionNames @(
    'Require-File',
    'Align-4',
    'Get-UInt32LE',
    'Get-Int32LE',
    'Read-AsarHeader',
    'Read-AsarHeaderFromFile',
    'Get-AsarEntryPaths',
    'Test-AsarFrontendArchive',
    'Test-FrontendBundleAvailable',
    'Get-FrontendBundleMode',
    'Expand-AsarArchive',
    'Get-AsarFileIntegrity',
    'New-AsarArchive',
    'Test-UnpackagedClaudeDeadDirectory',
    'Get-ClaudeResourcesPath'
)

$temp = Join-Path ([IO.Path]::GetTempPath()) ('claude-unpackaged-selection-' + [guid]::NewGuid().ToString('N'))
$utf8NoBom = [Text.UTF8Encoding]::new($false)

function New-FakeUnpackagedApp {
    param([string]$Root, [string]$Name, [switch]$Dead, [switch]$NoFrontend)

    $app = Join-Path $Root $Name
    $res = Join-Path $app 'resources'
    New-Item -ItemType Directory -Path $res -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $app 'Claude.exe'), 'x', $utf8NoBom)
    if (-not $NoFrontend) {
        $src = Join-Path $Root ("src-" + $Name)
        $assets = Join-Path $src 'assets\v1'
        $dyn = Join-Path $src 'i18n\dynamic'
        New-Item -ItemType Directory -Path $assets -Force | Out-Null
        New-Item -ItemType Directory -Path $dyn -Force | Out-Null
        [IO.File]::WriteAllText((Join-Path $assets 'index-abc.js'), 'const l=[];', $utf8NoBom)
        # 19.56994+ layout: only translated/dynamic catalogs, no i18n/en-US.json.
        [IO.File]::WriteAllText((Join-Path $dyn 'en-US.json'), '{"k":"v"}', $utf8NoBom)
        New-AsarArchive $src (Join-Path $res 'ion-dist.asar')
    }
    if ($Dead) {
        [IO.File]::WriteAllText((Join-Path $app '.dead'), '', $utf8NoBom)
    }
    return $app
}

try {
    New-Item -ItemType Directory -Path $temp -Force | Out-Null

    $noFrontend = New-FakeUnpackagedApp $temp 'app-20.3155.1' -NoFrontend
    $deadApp = New-FakeUnpackagedApp $temp 'app-19.56994.1' -Dead
    $goodApp = New-FakeUnpackagedApp $temp 'app-19.39161.4'

    function script:Get-CustomClaudePaths { return @() }
    function script:Get-ScoopClaudePaths { return @() }
    function script:Find-ClaudePath { return $null }
    function script:Get-ClaudeExeProductVersion { param([string]$Path) return 'test-version' }
    function script:Get-UnpackagedClaudePaths { return @($noFrontend, $deadApp, $goodApp) }

    if (-not (Test-UnpackagedClaudeDeadDirectory $deadApp)) {
        throw 'Dead marker was not detected.'
    }
    if (Test-UnpackagedClaudeDeadDirectory $goodApp) {
        throw 'Non-dead directory was misdetected as dead.'
    }

    $items = @(Get-ClaudeResourcesPath 6>&1)
    $selected = @($items | Where-Object { $_ -is [hashtable] }) | Select-Object -Last 1
    $text = (@($items | Where-Object { $_ -isnot [hashtable] } | ForEach-Object { $_.ToString() })) -join "`n"

    if ($null -eq $selected -or $selected['App'] -ne $goodApp) {
        throw "Expected to select the live app dir, got: $($selected['App'])"
    }
    if ($text -notmatch '跳过' -or $text -notmatch [regex]::Escape($noFrontend)) {
        throw 'Skip reason for a directory without frontend bundle was not printed.'
    }
    if ($text -notmatch [regex]::Escape($deadApp)) {
        throw 'Skip message for .dead directory was not printed.'
    }

    # Only a .dead directory left: must not install into it.
    function script:Get-UnpackagedClaudePaths { return @($deadApp) }
    $threw = $false
    try {
        $null = Get-ClaudeResourcesPath 6>$null
    }
    catch {
        $threw = $true
    }
    if (-not $threw) {
        throw 'A .dead-only candidate should not be selected.'
    }

    Write-Host 'PASS: .dead directories are skipped with an immediate message; live candidates still selected.' -ForegroundColor Green
}
finally {
    if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

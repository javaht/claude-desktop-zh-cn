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
    'New-AsarArchive'
)

$temp = Join-Path ([IO.Path]::GetTempPath()) ('claude-asar-tests-' + [guid]::NewGuid().ToString('N'))
$source = Join-Path $temp 'source'
$extracted = Join-Path $temp 'extracted'
$updatedExtracted = Join-Path $temp 'updated-extracted'
$resources = Join-Path $temp 'resources'
$archive = Join-Path $resources 'ion-dist.asar'
$updatedArchive = Join-Path $temp 'ion-dist-updated.asar'
$utf8NoBom = [Text.UTF8Encoding]::new($false)
$AsarIntegrityBlockSize = 4MB

try {
    $assets = Join-Path $source 'assets\v1'
    $i18n = Join-Path $source 'i18n'
    $dynamic = Join-Path $i18n 'dynamic'
    New-Item -ItemType Directory -Path $assets -Force | Out-Null
    New-Item -ItemType Directory -Path $dynamic -Force | Out-Null
    New-Item -ItemType Directory -Path $resources -Force | Out-Null

    [IO.File]::WriteAllText(
        (Join-Path $assets 'index-fixture.js'),
        'const supported=["en-US","de-DE","fr-FR","ko-KR","ja-JP"];',
        $utf8NoBom
    )
    [IO.File]::WriteAllText((Join-Path $i18n 'en-US.json'), '{"hello":"Hello"}', $utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $dynamic 'en-US.json'), '{"dynamic":"Dynamic"}', $utf8NoBom)
    $binary = [byte[]](0..255)
    [IO.File]::WriteAllBytes((Join-Path $source 'fixture.bin'), $binary)

    New-AsarArchive $source $archive
    if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) {
        throw 'New-AsarArchive did not create the archive.'
    }
    if ((Get-FrontendBundleMode $resources) -ne 'Asar') {
        throw 'ion-dist.asar was not detected as the ASAR frontend layout.'
    }
    if (-not (Test-FrontendBundleAvailable $resources)) {
        throw 'A valid ion-dist.asar was rejected.'
    }

    Expand-AsarArchive $archive $extracted
    $roundTripBinary = [IO.File]::ReadAllBytes((Join-Path $extracted 'fixture.bin'))
    if ([Convert]::ToBase64String($roundTripBinary) -cne [Convert]::ToBase64String($binary)) {
        throw 'Binary archive entry was not preserved.'
    }

    [IO.File]::WriteAllText((Join-Path $extracted 'i18n\zh-CN.json'), '{"hello":"你好"}', $utf8NoBom)
    New-AsarArchive $extracted $updatedArchive
    Expand-AsarArchive $updatedArchive $updatedExtracted
    if (-not (Test-Path -LiteralPath (Join-Path $updatedExtracted 'i18n\zh-CN.json'))) {
        throw 'New nested ASAR entry was not installed.'
    }
    $updatedText = [IO.File]::ReadAllText((Join-Path $updatedExtracted 'i18n\zh-CN.json'), [Text.Encoding]::UTF8)
    if ($updatedText -notmatch '你好') {
        throw 'Updated ASAR entry content did not round-trip.'
    }

    # 19.56994+ ships no i18n/en-US.json: the English source strings live in the JS
    # bundle and only translated catalogs are shipped. Such an archive is valid.
    $newLayout = Join-Path $temp 'source-new-layout'
    $newAssets = Join-Path (Join-Path $newLayout 'assets') 'v1'
    $newI18n = Join-Path $newLayout 'i18n'
    $newDynamic = Join-Path $newI18n 'dynamic'
    New-Item -ItemType Directory -Path $newAssets -Force | Out-Null
    New-Item -ItemType Directory -Path $newDynamic -Force | Out-Null
    [IO.File]::WriteAllText(
        (Join-Path $newAssets 'index-newlayout.js'),
        'const supported=["en-US","de-DE","fr-FR","ko-KR","ja-JP"];',
        $utf8NoBom
    )
    [IO.File]::WriteAllText((Join-Path $newI18n 'ja-JP.json'), '{"hello":"Hello"}', $utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $newDynamic 'en-US.json'), '{"dynamic":"Dynamic"}', $utf8NoBom)
    $newLayoutArchive = Join-Path $temp 'ion-dist-newlayout.asar'
    New-AsarArchive $newLayout $newLayoutArchive
    if (-not (Test-AsarFrontendArchive $newLayoutArchive)) {
        throw 'Frontend archive without i18n/en-US.json was rejected.'
    }

    # An archive with the bundle but no i18n catalog at all is still rejected.
    $noI18nLayout = Join-Path $temp 'source-no-i18n'
    $noI18nAssets = Join-Path (Join-Path $noI18nLayout 'assets') 'v1'
    New-Item -ItemType Directory -Path $noI18nAssets -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $noI18nAssets 'index-fixture.js'), 'const x=1;', $utf8NoBom)
    $noI18nArchive = Join-Path $temp 'ion-dist-no-i18n.asar'
    New-AsarArchive $noI18nLayout $noI18nArchive
    if (Test-AsarFrontendArchive $noI18nArchive) {
        throw 'Frontend archive without any i18n catalog should be rejected.'
    }

    Write-Host 'PASS: ion-dist.asar detection (including 19.56994+ layout without en-US.json) and binary-safe archive round-trip.' -ForegroundColor Green
}
finally {
    if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

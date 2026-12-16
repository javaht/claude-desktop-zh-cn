$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Load-InstallerFunctions.ps1') -FunctionNames @(
    'Get-BackupRoot',
    'New-BackupSet',
    'Get-RelativeResourcePath',
    'Backup-ModifiedFile',
    'Merge-LocaleJson',
    'Convert-FrameShellHtml',
    'Get-FrontendMessageCatalogPath',
    'Get-FrontendDefaultMessageGuard',
    'Require-File',
    'Resolve-FrontendAssetsDir',
    'Get-FrontendJsFilesContaining',
    'Install-LanguageFiles',
    'Install-ReverseLocaleLayer',
    'Install-DynamicLocaleLayer'
)

$Utf8NoBom = [Text.UTF8Encoding]::new($false)
# 回退路径会把 asar 解包后整体重打包，单文件备份由 asar 备份负责。
$script:SkipFrontendFileBackups = $true

$temp = Join-Path ([IO.Path]::GetTempPath()) ('claude-language-files-' + [guid]::NewGuid().ToString('N'))
$resources = Join-Path $temp 'resources'
$ion = Join-Path $resources 'ion-dist'
$i18n = Join-Path $ion 'i18n'
$packDir = Join-Path $temp 'pack'

try {
    New-Item -ItemType Directory -Path $i18n -Force | Out-Null
    New-Item -ItemType Directory -Path $packDir -Force | Out-Null

    $frontendPack = Join-Path $packDir 'frontend-zh-CN.json'
    $jsOnlyPack = Join-Path $packDir 'frontend-js-zh-CN.json'
    [IO.File]::WriteAllText($frontendPack, '{"Greeting":"Welcome","Old":"Old","Untranslated":"Plain"}', $Utf8NoBom)
    [IO.File]::WriteAllText($jsOnlyPack, '{"Greeting":"你好","JsOnly":"只有 JS 的消息"}', $Utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $packDir 'desktop-zh-CN.json'), '{"Desktop":"桌面"}', $Utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $packDir 'statsig-zh-CN.json'), '{"flag":"ok"}', $Utf8NoBom)
    $frameCatalog = Join-Path $packDir 'frame-shell-zh-CN.json'
    [IO.File]::WriteAllText($frameCatalog, '{"title":"标题"}', $Utf8NoBom)
    $frameHtmlPath = Join-Path $ion 'frame-shell.html'
    [IO.File]::WriteAllText($frameHtmlPath, '<html><head><meta name="frame-shell-i18n" data-shipped="en-US" data-catalogs="en-US:deadbeef"></head></html>', $Utf8NoBom)
    $assets = Join-Path $ion 'assets\v1'
    New-Item -ItemType Directory -Path $assets -Force | Out-Null
    $sharedChunk = Join-Path $assets 'shared-0-test.js'
    [IO.File]::WriteAllText($sharedChunk, 'const sharedChunk="shared";', $Utf8NoBom)

    $pack = @{
        Frontend = $frontendPack
        Desktop = (Join-Path $packDir 'desktop-zh-CN.json')
        Statsig = (Join-Path $packDir 'statsig-zh-CN.json')
    }

    # defaultMessage 守卫要覆盖 JS-only 词条，否则它们会被硬编码替换改坏。
    $jsOnlyCatalog = Get-FrontendMessageCatalogPath $pack 'zh-CN'
    $guard = Get-FrontendDefaultMessageGuard $frontendPack $jsOnlyCatalog
    if (-not $guard.Ids.Contains('Greeting') -or -not $guard.Ids.Contains('JsOnly')) {
        throw "Frontend defaultMessage guard does not cover JS-only catalog ids. catalog=$jsOnlyCatalog ids=$(@($guard.Ids) -join ',')"
    }
    if ($guard.Ids.Contains('Untranslated')) {
        throw 'Frontend defaultMessage guard must only cover ids with Chinese messages.'
    }

    Install-LanguageFiles $resources $pack 'zh-CN'

    $target = Join-Path $i18n 'zh-CN.json'
    if (-not (Test-Path -LiteralPath $target -PathType Leaf)) {
        throw 'Install-LanguageFiles did not write the frontend catalog.'
    }
    $merged = [IO.File]::ReadAllText($target, [Text.Encoding]::UTF8) | ConvertFrom-Json
    if ($merged.JsOnly -ne '只有 JS 的消息' -or $merged.Greeting -ne '你好' -or $merged.Old -ne 'Old') {
        throw 'Install-LanguageFiles did not merge JS-only messages into the frontend catalog.'
    }

    $frameTarget = Join-Path $i18n 'frame-shell\zh-CN.json'
    if (-not (Test-Path -LiteralPath $frameTarget -PathType Leaf)) {
        throw 'Install-LanguageFiles did not install the frame-shell catalog.'
    }
    $catalogBytes = [IO.File]::ReadAllBytes($frameTarget)
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $digest = ([BitConverter]::ToString($sha.ComputeHash($catalogBytes))).Replace('-', '').ToLowerInvariant().Substring(0, 8)
    }
    finally {
        $sha.Dispose()
    }
    $frameHtml = [IO.File]::ReadAllText($frameHtmlPath, [Text.Encoding]::UTF8)
    if (-not $frameHtml.Contains('data-shipped="en-US,zh-CN"') -or
        -not $frameHtml.Contains("zh-CN:$digest") -or
        -not $frameHtml.Contains('en-US:deadbeef')) {
        throw "frame-shell.html meta was not registered for zh-CN: $frameHtml"
    }

    # 重复安装必须幂等，不能重复追加词表或改写 meta。
    Install-LanguageFiles $resources $pack 'zh-CN'
    if ([IO.File]::ReadAllText($frameHtmlPath, [Text.Encoding]::UTF8) -cne $frameHtml) {
        throw 'Second Install-LanguageFiles run changed frame-shell.html.'
    }

    # 目录／回退路径同样要注入英文反向还原层，且重复安装不重复追加。
    Install-ReverseLocaleLayer $resources 'zh-CN'
    $reverseText = [IO.File]::ReadAllText($sharedChunk, [Text.Encoding]::UTF8)
    if (-not $reverseText.StartsWith('const sharedChunk="shared";') -or
        -not $reverseText.Contains('g.__claudeZhReverseLocaleLayer=1')) {
        throw 'Install-ReverseLocaleLayer did not append the reverse layer to shared-0.'
    }
    if ($reverseText.IndexOf('g.__claudeZhReverseLocaleLayer=1') -ne $reverseText.LastIndexOf('g.__claudeZhReverseLocaleLayer=1')) {
        throw 'Install-ReverseLocaleLayer must append the reverse layer exactly once.'
    }
    Install-ReverseLocaleLayer $resources 'zh-CN'
    if ([IO.File]::ReadAllText($sharedChunk, [Text.Encoding]::UTF8) -cne $reverseText) {
        throw 'Second Install-ReverseLocaleLayer run changed the shared-0 chunk.'
    }

    # 目录／回退路径也要注入运行时动态补译层，且重复安装不重复追加。
    Install-DynamicLocaleLayer $resources 'zh-CN'
    $dynamicText = [IO.File]::ReadAllText($sharedChunk, [Text.Encoding]::UTF8)
    if (-not $dynamicText.StartsWith($reverseText.TrimEnd(), [StringComparison]::Ordinal) -or
        -not $dynamicText.Contains('g.__claudeZhDynamicLayer=1') -or
        $dynamicText.IndexOf('g.__claudeZhDynamicLayer=1') -le $dynamicText.IndexOf('g.__claudeZhReverseLocaleLayer=1')) {
        throw 'Install-DynamicLocaleLayer did not append the dynamic layer after the reverse layer.'
    }
    if ($dynamicText.IndexOf('g.__claudeZhDynamicLayer=1') -ne $dynamicText.LastIndexOf('g.__claudeZhDynamicLayer=1')) {
        throw 'Install-DynamicLocaleLayer must append the dynamic layer exactly once.'
    }
    Install-DynamicLocaleLayer $resources 'zh-CN'
    if ([IO.File]::ReadAllText($sharedChunk, [Text.Encoding]::UTF8) -cne $dynamicText) {
        throw 'Second Install-DynamicLocaleLayer run changed the shared-0 chunk.'
    }

    # A write failure after merging must propagate, not become a JSON warning.
    & {
        $desktopTarget = Join-Path $resources 'zh-CN.json'
        $extraPath = Join-Path (Split-Path -Parent $script:InstallerScriptRoot) 'resources\desktop-extra-zh-CN.json'
        if (-not (Test-Path -LiteralPath $extraPath)) { throw 'Desktop extra fixture is missing.' }
        function Merge-LocaleJson {
            [IO.File]::SetAttributes($desktopTarget, [IO.FileAttributes]::ReadOnly)
            return @{ Changed = 1; Json = '{"Merged":true}' }
        }
        $threw = $false
        try {
            Install-LanguageFiles $resources $pack 'zh-CN' -DesktopOnly
        }
        catch {
            if ($_.Exception.InnerException -isnot [UnauthorizedAccessException]) { throw }
            $threw = $true
        }
        finally {
            [IO.File]::SetAttributes($desktopTarget, [IO.FileAttributes]::Normal)
        }
        if (-not $threw) { throw 'Desktop write error was swallowed as a JSON warning.' }
    }
    Write-Host 'PASS: desktop merge write failures abort rather than reporting invalid JSON.' -ForegroundColor Green
    Write-Host 'PASS: fallback install merges JS-only messages and registers the frame-shell catalog.' -ForegroundColor Green
}
finally {
    if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$ErrorActionPreference = 'Stop'

$tests = @(
    'Test-StructuralReplacements.ps1'
    'Test-SlashCommandMenu.ps1'
    'Test-UnregisterLanguage.ps1'
    'Test-AsarFrontend.ps1'
    'Test-AsarIntegrity.ps1'
    'Test-AsarFrontendWorkflow.ps1'
    'Test-DirectAsarFastPath.ps1'
    'Test-DesktopShell.ps1'
    'Test-WriteAccess.ps1'
    'Test-ProcessStop.ps1'
    'Test-AsarReplace.ps1'
    'Test-AppxRestartTarget.ps1'
    'Test-CoworkPatch.ps1'
    'Test-AppxPathResolution.ps1'
    'Test-WindowsInstallerLauncher.ps1'
)

$loader = Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\Invoke-Utf8Script.ps1'
foreach ($test in $tests) {
    Write-Host "== $test =="
    $path = Join-Path $PSScriptRoot $test
    if ($PSVersionTable.PSEdition -eq 'Desktop') { & $loader $path }
    else { & $path }
}

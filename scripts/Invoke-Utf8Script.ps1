# ASCII entry for Windows PowerShell 5.1, which decodes BOM-less scripts using the ANSI code page.
param([string]$ScriptPath)

$ErrorActionPreference = 'Stop'

try {
    if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage' -or
        [System.Management.Automation.Security.SystemPolicy]::GetSystemLockdownPolicy() -ne 'None' -or
        (Get-ExecutionPolicy) -notin 'RemoteSigned', 'Unrestricted', 'Bypass') {
        throw 'Script execution or application control policy blocks this UTF-8 loader. Contact your administrator.'
    }

    $file = Get-Item -LiteralPath $ScriptPath -ErrorAction Stop
    $drive = [IO.Path]::GetPathRoot($file.FullName)
    if ($file -isnot [IO.FileInfo] -or $drive -notmatch '^[A-Za-z]:[\\/]$' -or
        [IO.DriveInfo]::new($drive).DriveType -ne 'Fixed' -or
        (Get-Item -LiteralPath $file.FullName -Stream *).Stream -contains 'Zone.Identifier') {
        throw 'The UTF-8 loader only runs local scripts without an Internet-zone mark. Verify and extract a trusted package first.'
    }

    $tokens = $null
    $errors = $null
    $text = [Text.UTF8Encoding]::new($false, $true).GetString([IO.File]::ReadAllBytes($file.FullName))
    $ast = [Management.Automation.Language.Parser]::ParseInput($text, $file.FullName, [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw ($errors -join [Environment]::NewLine) }

    # A PowerShell caller can pass a parameter map; cmd.exe forwards native arguments.
    if ($args.Count -eq 1 -and $args[0] -is [hashtable]) {
        $parameters = $args[0]
        & ($ast.GetScriptBlock()) @parameters
    }
    else {
        & ($ast.GetScriptBlock()) @args
    }
}
catch {
    Write-Error -ErrorRecord $_
}

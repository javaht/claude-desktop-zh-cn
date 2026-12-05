@echo off
setlocal EnableExtensions DisableDelayedExpansion

if not exist "%~dp0install-windows.ps1" goto incomplete
if not exist "%~dp0scripts\Invoke-Utf8Script.ps1" goto incomplete

set "pwsh=%ProgramW6432%\PowerShell\7\pwsh.exe"
if defined ProgramW6432 if exist "%pwsh%" goto check_pwsh
for %%P in (pwsh.exe) do set "pwsh=%%~$PATH:P"
if not defined pwsh goto legacy

:check_pwsh
rem Probe only; never retry an installer that has already been invoked.
"%pwsh%" -NoLogo -NoProfile -NonInteractive -Version >nul 2>&1
set "probeExit=%errorlevel%"
if "%probeExit%"=="9009" goto legacy
if "%probeExit%"=="1920" goto legacy
if not "%probeExit%"=="0" goto blocked

"%pwsh%" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0install-windows.ps1" -FromBatch %*
goto finished

:legacy
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\Invoke-Utf8Script.ps1" "%~dp0install-windows.ps1" -FromBatch %*
goto finished

:incomplete
echo Installer files are missing. Extract the complete archive before running this file.
set "installerExit=1"
goto pause_on_error

:blocked
echo PowerShell 7 could not start ^(exit %probeExit%^). Check its installation or contact your administrator.
set "installerExit=%probeExit%"
goto pause_on_error

:finished
set "installerExit=%errorlevel%"
if "%installerExit%"=="0" exit /b 0

:pause_on_error
if "%~1"=="" (
    echo Press any key to close this window.
    pause >nul
)
exit /b %installerExit%

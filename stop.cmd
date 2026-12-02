@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
title Stop Deep Search Agent Harness

set "DRTULU_EXIT_CODE=1"
pushd "%~dp0" || (
    echo [ERROR] Could not open the project folder.
    goto :finish
)
if not exist ".drtulu\" mkdir ".drtulu"
set "DRTULU_STOP_SIGNAL_FAILED="
echo [stop] Requesting terminal panel exit...
> ".drtulu\stop.request" echo stop || (
    echo [ERROR] Could not signal the terminal panel to close.
    set "DRTULU_STOP_SIGNAL_FAILED=1"
)

"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -File "%~dp0scripts\stop-wsl.ps1"
set "DRTULU_EXIT_CODE=%ERRORLEVEL%"
if defined DRTULU_STOP_SIGNAL_FAILED if "%DRTULU_EXIT_CODE%"=="0" set "DRTULU_EXIT_CODE=1"
popd

:finish
echo.
if "%DRTULU_EXIT_CODE%"=="0" (
    echo [OK] DR-Tulu2 shutdown complete.
) else (
    echo [ERROR] DR-Tulu2 shutdown did not complete ^(exit code %DRTULU_EXIT_CODE%^). See the message above.
)
if /i not "%~1"=="--no-pause" pause
exit /b %DRTULU_EXIT_CODE%

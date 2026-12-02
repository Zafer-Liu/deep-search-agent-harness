@echo off
setlocal
chcp 65001 >nul
title Deep Search Agent Harness

pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Project Python environment not found: .venv\Scripts\python.exe
    echo Restore the project environment before starting Deep Search Agent Harness.
    popd
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m drtulu_agent %*
set "DRTULU_EXIT_CODE=%ERRORLEVEL%"
popd

if not "%DRTULU_EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] DR-Tulu2 exited with code %DRTULU_EXIT_CODE%.
    pause
)

exit /b %DRTULU_EXIT_CODE%

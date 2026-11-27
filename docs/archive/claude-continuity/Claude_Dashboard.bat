@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

pushd "%~dp0" || exit /b 1

set "NO_PAUSE=0"
for %%A in (%*) do (
    if /I "%%~A"=="--no-pause" set "NO_PAUSE=1"
)

set "PY_CMD="
where python >nul 2>&1 && set "PY_CMD=python"
if not defined PY_CMD (
    where py >nul 2>&1 && set "PY_CMD=py -3"
)
if not defined PY_CMD (
    echo [ERROR] Python 3.10+ not found in PATH.
    set "EXIT_CODE=1"
    goto finish
)

%PY_CMD% "tools\claude-continuity\launcher.py" --dashboard %*
set "EXIT_CODE=%ERRORLEVEL%"

:finish
echo.
echo [Dashboard] Exit code: %EXIT_CODE%
popd
if "%NO_PAUSE%"=="0" pause
exit /b %EXIT_CODE%

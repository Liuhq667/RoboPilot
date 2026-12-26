@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "oldcp="
for /f "tokens=2 delims=:" %%C in ('chcp') do set "oldcp=%%C"
chcp 65001 >nul
set "result=0"
if not exist ".robopilot\tmp\" mkdir ".robopilot\tmp"
if not exist ".robopilot\tmp\" (
    echo 无法创建项目临时目录，请检查项目目录写入权限。
    set "result=1"
    goto done
)
set "TEMP=%~dp0.robopilot\tmp"
set "TMP=%TEMP%"
set "TMPDIR=%TEMP%"
set "PYTHONDONTWRITEBYTECODE=1"
if not exist ".venv\Scripts\python.exe" (
    echo 未找到项目的 Python 环境。请按 docs\DEPLOY.md 创建 .venv。
    set "result=1"
    goto done
)
".venv\Scripts\python.exe" -X utf8 -m robopilot --live --provider menu
set "result=%errorlevel%"

:done
if not "%result%"=="0" pause
if defined oldcp chcp %oldcp% >nul
popd
exit /b %result%

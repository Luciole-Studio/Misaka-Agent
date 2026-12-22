@echo off
setlocal
set "POWERSHELL_TELEMETRY_OPTOUT=1"
set "MISAKA_TELEMETRY=0"
set "PYTHONUTF8=1"
if not defined MISAKA_HOME if exist "%~dp0.runtime\home\" (
    set "MISAKA_HOME=%~dp0.runtime\home"
    set "PATH=%~dp0.runtime\bin;%~dp0.venv\Scripts;%PATH%"
    if "%~1"=="" if exist "%~dp0.runtime\workspace\" cd /d "%~dp0.runtime\workspace"
)
"%~dp0.venv\Scripts\python.exe" -I -B -X utf8 "%~dp0scripts\start_agent.py" %*
exit /b %errorlevel%

@echo off
setlocal
set "MISAKA_TELEMETRY=0"
set "PYTHONUTF8=1"
"%~dp0.venv\Scripts\python.exe" -B -X utf8 -I "%~dp0scripts\start_web.py" --workspace "%~dp0." %*
exit /b %errorlevel%

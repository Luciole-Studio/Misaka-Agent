@echo off
setlocal
set "PYTHONUTF8=1"
set "MISAKA_TELEMETRY=0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-desktop.ps1" %*
if errorlevel 1 (
  echo Desktop start failed. See docs\desktop\local.md
  exit /b 1
)

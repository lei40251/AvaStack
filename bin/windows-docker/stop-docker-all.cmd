@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0docker-demo.ps1" -Action StopAll
set "result=%errorlevel%"
if not "%result%"=="0" pause
exit /b %result%

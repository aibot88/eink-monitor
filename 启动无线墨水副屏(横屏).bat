@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_monitor.ps1" -Width 1200 -Height 824
echo.
pause

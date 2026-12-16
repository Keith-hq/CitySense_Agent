@echo off
cd /d "%~dp0"
echo Starting CitySense. Open http://127.0.0.1:8000 in your browser.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
pause

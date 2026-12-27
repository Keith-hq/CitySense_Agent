@echo off
cd /d "%~dp0"
echo CitySense course demo. Open http://127.0.0.1:8000/ when the server starts.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" -CourseDemo
pause

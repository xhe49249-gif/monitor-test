@echo off
setlocal
cd /d "D:\monitor-test" || exit /b 1
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" -u -m src.app
if errorlevel 1 pause

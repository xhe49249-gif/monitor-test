@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not defined APP_DATABASE_FILE set "APP_DATABASE_FILE=%CD%\data\app.sqlite3"
if not defined APP_EXPECTED_DATABASE_FILE set "APP_EXPECTED_DATABASE_FILE=%CD%\data\app.sqlite3"
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" -u -m src.app
if errorlevel 1 pause

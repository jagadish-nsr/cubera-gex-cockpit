@echo off
rem ==============================================================================
rem Launch Cubera GEX Cockpit in PRODUCTION Mode
rem - Runs on Port 8640
rem - High-stability, zero-reload execution
rem ==============================================================================
cd /d "%~dp0"
call "%~dp0scripts\use_venv.bat"
if not exist "logs" mkdir "logs"

echo ======================================================================
echo   STARTING CUBERA GEX COCKPIT -- PRODUCTION MODE
echo   URL  : http://localhost:8640
echo   Python : %PY%
echo   Mode : Stable Institutional Daemon
echo ======================================================================

"%PY%" web_server.py --port 8640
if errorlevel 1 pause

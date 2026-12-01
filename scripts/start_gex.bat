@echo off
setlocal

rem Change to project root
cd /d "%~dp0.."
call "%~dp0use_venv.bat"

echo Starting GEX Daemon (option chain & participant OI)...
start "GEX Daemon" /B "%PY%" scripts\gex_daemon.py
set DAEMON_PID=%!

echo Starting the web cockpit...
"%PY%" web_server.py --port 8640

rem Cleanup when the server exits
taskkill /F /IM python.exe /FI "WINDOWTITLE eq GEX Daemon" >nul 2>&1

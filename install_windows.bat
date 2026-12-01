@echo off
rem Double-click or run from a prompt. Forwards flags to install_windows.ps1.
rem   install_windows.bat
rem   install_windows.bat -Recreate
rem   install_windows.bat -Test
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_windows.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" echo Install failed (exit %RC%).
echo.
pause
exit /b %RC%

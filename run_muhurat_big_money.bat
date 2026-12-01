@echo off
rem Muhurat futures tape. Exits immediately unless today is a listed session.
cd /d "%~dp0"
call "%~dp0scripts\use_venv.bat"
"%PY%" -c "from data.session_calendar import is_muhurat_session; import sys; sys.exit(0 if is_muhurat_session() else 1)"
if errorlevel 1 exit /b 0
call "%~dp0run_big_money.bat"

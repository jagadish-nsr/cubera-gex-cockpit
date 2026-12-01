@echo off
rem Muhurat afternoon collector. Exits immediately unless today is a listed session.
cd /d "%~dp0"
call "%~dp0scripts\use_venv.bat"
if not exist "data\journal" mkdir "data\journal"
"%PY%" -c "from data.session_calendar import is_muhurat_session; import sys; sys.exit(0 if is_muhurat_session() else 1)"
if errorlevel 1 exit /b 0
>> "data\journal\timeseries_run.log" echo %DATE% %TIME% muhurat collect
"%PY%" scripts\log_timeseries.py >> "data\journal\timeseries_run.log" 2>&1

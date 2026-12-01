@echo off
rem NSE SPAN file and the Dhan futures tape for the margin-stress map.
cd /d "%~dp0"
call "%~dp0scripts\use_venv.bat"
if not exist "data\journal" mkdir "data\journal"
"%PY%" scripts\refresh_liquidation_inputs.py >> "data\journal\liquidation_inputs_run.log" 2>&1

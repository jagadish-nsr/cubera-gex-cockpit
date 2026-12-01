@echo off
rem Index-futures tape. Waits for 09:15 IST and stops at the F&O close.
rem A second start leaves the live process alone (the Python collector and
rem Task Scheduler MultipleInstances IgnoreNew both cover that).
cd /d "%~dp0"
call "%~dp0scripts\use_venv.bat"
if not exist "data\journal" mkdir "data\journal"
"%PY%" scripts\run_big_money_collector.py --market-hours >> "data\journal\big_money_cron.log" 2>&1

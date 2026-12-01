@echo off
rem Expiry-afternoon option ticks for Nifty, Bank Nifty, and Sensex.
rem Waits for the 13:00 IST freeze. An index whose nearest expiry is not today
rem is skipped. Stops at the F&O close.
cd /d "%~dp0"
call "%~dp0scripts\use_venv.bat"
if not exist "data\journal" mkdir "data\journal"
"%PY%" scripts\run_blast_ticks.py --market-hours --freeze 13:00 --symbols NIFTY,BANKNIFTY,SENSEX >> "data\journal\blast_ticks_run.log" 2>&1

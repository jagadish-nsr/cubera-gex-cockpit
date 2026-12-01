@echo off
rem Launcher called by the scheduled task — fetches NSE's F&O bhavcopy (EOD, per
rem contract) and caches Nifty and Bank Nifty futures OI build-up to
rem data\journal\futures\<SYMBOL>\YYYY-MM-DD.csv (one row/day; per-index).
rem
rem Best-effort + idempotent: if the bhavcopy isn't published yet it walks back a few
rem days; if today is already captured it's a no-op. Runs once per weekday evening
rem (the bhavcopy is EOD, published after the 15:30 IST close).
rem Console output + any errors append to data\journal\futures_buildup_run.log.
cd /d "%~dp0"
call "%~dp0scripts\use_venv.bat"
if not exist "data\journal" mkdir "data\journal"
rem brief settle so Wi-Fi reconnects if we just woke from sleep (~5s).
ping -n 6 127.0.0.1 >nul 2>&1
(
  "%PY%" scripts\log_futures_buildup.py --symbol NIFTY
  "%PY%" scripts\log_futures_buildup.py --symbol BANKNIFTY
) >> "data\journal\futures_buildup_run.log" 2>&1

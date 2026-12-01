#!/usr/bin/env bash
# Launcher for the scheduled task — fetches NSE's F&O bhavcopy (EOD).
# Default script backfill fills gaps when an earlier evening missed a day.
cd "$(dirname "$0")" || exit
# shellcheck disable=SC1091
source scripts/use_venv.sh
mkdir -p data/journal
sleep 5
{
  "${PYTHON}" scripts/log_futures_buildup.py --symbol NIFTY
  "${PYTHON}" scripts/log_futures_buildup.py --symbol BANKNIFTY
} >> data/journal/futures_buildup_run.log 2>&1

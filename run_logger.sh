#!/usr/bin/env bash
# Launcher for the scheduled task — logs today's Nifty GEX snapshot.
cd "$(dirname "$0")" || exit
# shellcheck disable=SC1091
source scripts/use_venv.sh
mkdir -p data/journal
sleep 15
"${PYTHON}" scripts/log_session.py >> data/journal/logger_run.log 2>&1

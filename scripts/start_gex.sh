#!/bin/bash
set -e

# Change to project root
cd "$(dirname "$0")/.." || exit 1
# shellcheck disable=SC1091
source scripts/use_venv.sh

echo "Starting GEX Daemon (option chain & participant OI)..."
"${PYTHON}" scripts/gex_daemon.py &
DAEMON_PID=$!

echo "Starting the web cockpit..."
"${PYTHON}" web_server.py --port 8640

# Cleanup when the server exits
kill $DAEMON_PID

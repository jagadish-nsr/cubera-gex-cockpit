#!/usr/bin/env bash
# ==============================================================================
# Launch Cubera GEX Cockpit in DEVELOPMENT Mode
# - Runs on Port 8650 (isolated from Production on 8640)
# - Enables Auto-Reload (--reload) for real-time development
# ==============================================================================
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${DIR}"
# shellcheck disable=SC1091
source "${DIR}/scripts/use_venv.sh"

echo "======================================================================"
echo "  🛠️ STARTING CUBERA GEX COCKPIT — DEVELOPMENT MODE"
echo "  URL  : http://localhost:8650"
echo "  Python : ${PYTHON}"
echo "  Mode : Hot Reload Active"
echo "  Watchdog : soft (log-only stalls; no process restart)"
echo "  Dhan chain: yields to prod ingest in session (CUBERA_DHAN_CHAIN_YIELD=0 overrides)"
echo "======================================================================"

# Soft watchdog: stalls emit watchdog.stall events; never execv on 8650.
export COCKPIT_WATCHDOG="${COCKPIT_WATCHDOG:-soft}"
"${PYTHON}" web_server.py --port 8650 --reload --dev

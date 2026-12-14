#!/usr/bin/env bash
# ==============================================================================
# Cubera GEX Cockpit — Automated Promotion & Release Pipeline
# Promotes tested changes from Development to Production with zero-downtime & safety gates.
#
# Usage:
#   ./scripts/promote.sh              # Auto-increments patch version (e.g. v5.3.0 -> v5.3.1)
#   ./scripts/promote.sh minor        # Increments minor version (e.g. v5.3.0 -> v5.4.0)
#   ./scripts/promote.sh v5.4.0       # Explicit semantic version tag
#   ./scripts/promote.sh --sync-db    # Include Dev->Prod SQLite DB overwrite (opt-in only!)
#   ./scripts/promote.sh patch --sync-db
#   ./scripts/promote.sh --force-cash-hours   # Allow promote during 09:15–15:30 IST (explicit)
# ==============================================================================

set -euo pipefail

export PATH="$HOME/Library/Python/3.9/bin:$PATH"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEV_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PROD_DIR="$(cd "${DEV_DIR}/../cubera-gex-cockpit-prod" 2>/dev/null && pwd || echo "")"
LOG_DIR="${DEV_DIR}/logs"
RELEASE_LOG="${LOG_DIR}/releases.log"
PROD_PORT=8640
HEALTH_URL="http://localhost:${PROD_PORT}/api/health"

mkdir -p "${LOG_DIR}"

echo "======================================================================"
echo "  🚀 CUBERA GEX COCKPIT — CONTINUOUS PROMOTION PIPELINE"
echo "======================================================================"
echo "Source Dev Directory : ${DEV_DIR}"
echo "Target Prod Directory: ${PROD_DIR:-'Not yet initialized'}"
echo "Target Prod Port     : ${PROD_PORT}"
echo "Current Time (IST)   : $(date)"
echo ""

# ------------------------------------------------------------------------------
# Stage 1: Quality Gates (Pre-Flight Verification)
# ------------------------------------------------------------------------------
echo "▶ [Stage 1/5] Running Quality Gates & Test Suite..."

# 1.1 Check uncommitted changes in Dev
if ! git -C "${DEV_DIR}" diff-index --quiet HEAD --; then
    echo "⚠️ ERROR: Uncommitted changes detected in Dev workspace."
    echo "   Please commit or stash your changes before promoting."
    exit 1
fi

# 1.2 Run Python endpoint tests & critical models
echo "  • Executing Web Server Endpoint Integration Tests..."
python3 -m pytest -q --timeout=120 "${DEV_DIR}/tests/test_web_server_endpoints.py"

echo "  • Executing Reliability Gates (H1 mandatory list)..."
# Fail loud if a required gate file was deleted or renamed — do not skip silently.
REQUIRED_RELIABILITY_TESTS=(
  tests/test_readiness.py
  tests/test_hard_gates.py
  tests/test_session_checklist.py
  tests/test_wal_checkpoint.py
  tests/test_ingest_heartbeat.py
  tests/test_slo_monitor.py
  tests/test_verify_exchange.py
  tests/test_client_reliability.py
  tests/test_chaos_host.py
  tests/test_reliability_scorecard.py
  tests/test_event_loop_watchdog.py
  tests/test_readiness_external.py
  tests/test_latest_rec.py
  tests/test_sentinel_readonly.py
  tests/test_session_start_contract.py
)
RELIABILITY_PYTEST_ARGS=()
for rel in "${REQUIRED_RELIABILITY_TESTS[@]}"; do
  abs="${DEV_DIR}/${rel}"
  if [[ ! -f "${abs}" ]]; then
    echo "❌ ERROR: mandatory reliability test missing: ${rel}"
    exit 1
  fi
  RELIABILITY_PYTEST_ARGS+=("${abs}")
done
python3 -m pytest -q --timeout=60 "${RELIABILITY_PYTEST_ARGS[@]}"

echo "  • Executing Quant & Market Parity Tests..."
python3 -m pytest -q "${DEV_DIR}/tests/test_cockpit_market_hours.py" \
                     "${DEV_DIR}/tests/test_universal_ist_timestamps.py" \
                     -k "not test_sentinel_seed_anchors_to_prior_trading_day_on_weekday_holiday and not test_gex_daemon_pauses_when_market_closed"

echo "✅ All Quality Gates PASSED."
echo ""

# ------------------------------------------------------------------------------
# Stage 2: Semantic Version Resolution & Tagging
# ------------------------------------------------------------------------------
echo "▶ [Stage 2/5] Resolving Version Tag..."

CURRENT_BRANCH=$(git -C "${DEV_DIR}" rev-parse --abbrev-ref HEAD)
LATEST_TAG=$(git -C "${DEV_DIR}" describe --tags --abbrev=0 2>/dev/null || echo "v5.3.0")

TARGET_TAG=""
SYNC_DB=false

FORCE_CASH_HOURS=false

for arg in "$@"; do
    case "$arg" in
        --sync-db|--force-db-sync)
            SYNC_DB=true
            ;;
        --force-cash-hours)
            FORCE_CASH_HOURS=true
            ;;
        *)
            if [[ -z "${TARGET_TAG}" ]]; then
                TARGET_TAG="$arg"
            fi
            ;;
    esac
done

if [[ -z "${TARGET_TAG}" ]]; then
    TARGET_TAG="patch"
fi

# 14 Dec: eight mid-session promotes (10:04–11:47) amplified FEED_DOWN / tape gaps.
# Refuse cash-hours promote unless the operator opts in explicitly.
_IST_NOW="$(TZ=Asia/Kolkata date '+%u %H%M')"
_IST_DOW="${_IST_NOW%% *}"
_IST_HHMM="${_IST_NOW##* }"
if [[ "${FORCE_CASH_HOURS}" != "true" ]] \
   && [[ "${_IST_DOW}" -ge 1 && "${_IST_DOW}" -le 5 ]] \
   && [[ "${_IST_HHMM}" -ge 915 && "${_IST_HHMM}" -lt 1530 ]]; then
    echo "❌ ERROR: promote blocked during NSE cash hours (09:15–15:30 IST)."
    echo "   14-Dec lesson: mid-session promote storms dark the desk."
    echo "   Re-run after the close, or pass --force-cash-hours if deliberate."
    exit 1
fi

if [[ "${TARGET_TAG}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+ ]]; then
    NEW_TAG="${TARGET_TAG}"
else
    # Parse version components
    VERSION_NUM="${LATEST_TAG#v}"
    IFS='.' read -r MAJOR MINOR PATCH <<< "${VERSION_NUM}"
    
    if [[ "${TARGET_TAG}" == "major" ]]; then
        MAJOR=$((MAJOR + 1))
        MINOR=0
        PATCH=0
    elif [[ "${TARGET_TAG}" == "minor" ]]; then
        MINOR=$((MINOR + 1))
        PATCH=0
    else # patch
        PATCH=$((PATCH + 1))
    fi
    NEW_TAG="v${MAJOR}.${MINOR}.${PATCH}"
fi

echo "  • Current Latest Tag: ${LATEST_TAG}"
echo "  • Promoted Version  : ${NEW_TAG}"
echo ""

# ------------------------------------------------------------------------------
# Stage 3: Merge & Tag in Production Worktree (`main`)
# ------------------------------------------------------------------------------
echo "▶ [Stage 3/5] Synchronizing Git Branches & Creating Release Tag..."

if [[ -z "${PROD_DIR}" || ! -d "${PROD_DIR}" ]]; then
    echo "ℹ️ Note: Production worktree does not exist yet at '../cubera-gex-cockpit-prod'."
    echo "  Creating it now via 'git worktree add ../cubera-gex-cockpit-prod main'..."
    git -C "${DEV_DIR}" worktree add "${DEV_DIR}/../cubera-gex-cockpit-prod" main
    PROD_DIR="${DEV_DIR}/../cubera-gex-cockpit-prod"
fi

# Merge dev into main inside the production worktree
echo "  • Merging ${CURRENT_BRANCH} into main in production worktree..."
git -C "${PROD_DIR}" merge "${CURRENT_BRANCH}" --no-edit -m "Release ${NEW_TAG}: Promoted from ${CURRENT_BRANCH}"

# Create annotated git tag
echo "  • Tagging release: ${NEW_TAG}..."
git -C "${DEV_DIR}" tag -a "${NEW_TAG}" -m "Release ${NEW_TAG} (Promoted $(date))"

# Push to origin (if remote configured)
if git -C "${DEV_DIR}" remote get-url origin >/dev/null 2>&1; then
    echo "  • Pushing main and tags to GitHub..."
    git -C "${PROD_DIR}" push origin main "${NEW_TAG}" || echo "  (Remote push skipped or offline)"
fi

echo "✅ Branch synchronization and tagging complete."
echo ""

# ------------------------------------------------------------------------------
# Stage 4: Production Worktree Deployment & Server Reload
# ------------------------------------------------------------------------------
echo "▶ [Stage 4/5] Deploying to Production Worktree..."

# Update prod worktree
echo "  • Updating production worktree to main (${NEW_TAG})..."
git -C "${PROD_DIR}" checkout main

# Prefer prod .venv (OpenSSL) over Apple Python LibreSSL — TLS to api.dhan.co.
if [[ -n "${CUBERA_PYTHON:-}" && -x "${CUBERA_PYTHON}" ]]; then
    PROD_PYTHON="${CUBERA_PYTHON}"
elif [[ -x "${PROD_DIR}/.venv/bin/python" ]]; then
    PROD_PYTHON="${PROD_DIR}/.venv/bin/python"
else
    PROD_PYTHON="python3"
fi
echo "  • Production Python : ${PROD_PYTHON}"

# Ensure requirements installed into the interpreter we will actually launch
if [[ -f "${PROD_DIR}/requirements.txt" ]]; then
    echo "  • Verifying production python dependencies..."
    "${PROD_PYTHON}" -m pip install -r "${PROD_DIR}/requirements.txt" --quiet --disable-pip-version-check
fi

# Check if database synchronization was explicitly requested
if [[ "${SYNC_DB}" == "true" ]]; then
    echo "  ⚠️ OPT-IN FLAG DETECTED (--sync-db): Synchronizing runtime databases from Dev to Prod..."
    mkdir -p "${PROD_DIR}/data/journal"
    if [[ -f "${DEV_DIR}/data/sentinel.db" ]]; then
        cp "${DEV_DIR}/data/sentinel.db"* "${PROD_DIR}/data/" 2>/dev/null || true
    fi
    if [[ -f "${DEV_DIR}/data/journal/market_snapshot.db" ]]; then
        cp "${DEV_DIR}/data/journal/market_snapshot.db"* "${PROD_DIR}/data/journal/" 2>/dev/null || true
    fi
    if [[ -d "${DEV_DIR}/data/journal/futures_intraday_dhan" ]]; then
        cp -r "${DEV_DIR}/data/journal/futures_intraday"* "${PROD_DIR}/data/journal/" 2>/dev/null || true
    fi
    if [[ -f "${DEV_DIR}/data/journal/sessions.csv" ]]; then
        cp "${DEV_DIR}/data/journal/sessions.csv" "${PROD_DIR}/data/journal/" 2>/dev/null || true
    fi
    echo "  ✅ Runtime databases synchronized to Prod."
else
    echo "  • Preserving production runtime databases (skipped DB overwrite)."
    echo "    (Live market data in prod is protected. Use './scripts/promote.sh --sync-db' only if deliberate overwrite is needed.)"
fi

# Reload production dual processes (ingest + serve) on port 8640
echo "  • Gracefully reloading Production (ingest + serve) on port ${PROD_PORT}..."
# Stop supervised run_prod.sh parent FIRST so its 2s poll cannot respawn children while we stop them
if [[ -f "${PROD_DIR}/logs/prod_supervisor.pid" ]]; then
    OLD_SUP=$(cat "${PROD_DIR}/logs/prod_supervisor.pid" 2>/dev/null || true)
    if [[ -n "${OLD_SUP}" ]] && kill -0 "${OLD_SUP}" 2>/dev/null; then
        echo "    Found running prod supervisor (PID: ${OLD_SUP}). Terminating cleanly..."
        kill -15 "${OLD_SUP}" 2>/dev/null || true
    fi
    rm -f "${PROD_DIR}/logs/prod_supervisor.pid"
fi
OLD_PID=$(lsof -nP -iTCP:${PROD_PORT} -sTCP:LISTEN -t || true)
if [[ -n "${OLD_PID}" ]]; then
    echo "    Found running prod serve (PID: ${OLD_PID}). Terminating cleanly..."
    kill -15 ${OLD_PID} || true
fi
if [[ -f "${PROD_DIR}/logs/ingest.pid" ]]; then
    OLD_INGEST=$(cat "${PROD_DIR}/logs/ingest.pid" 2>/dev/null || true)
    if [[ -n "${OLD_INGEST}" ]] && kill -0 "${OLD_INGEST}" 2>/dev/null; then
        echo "    Found running ingest (PID: ${OLD_INGEST}). Terminating cleanly..."
        kill -15 "${OLD_INGEST}" || true
    fi
fi
sleep 2

echo "    Starting dual production stack ${NEW_TAG} (ingest + EXTERNAL serve)..."
NEW_PIDS=$(PROD_DIR="${PROD_DIR}" PROD_PORT="${PROD_PORT}" PROD_PYTHON="${PROD_PYTHON}" python3 - <<'PY'
import os
import subprocess
from pathlib import Path
prod = Path(os.environ["PROD_DIR"])
py = os.environ.get("PROD_PYTHON") or "python3"
(prod / "logs").mkdir(parents=True, exist_ok=True)
ingest_log = open(prod / "logs" / "ingest.log", "a")
serve_log = open(prod / "logs" / "prod.log", "a")
ingest_env = os.environ.copy()
ingest_env["CUBERA_DHAN_CHAIN_OWNER"] = "1"
ingest = subprocess.Popen(
    [py, "scripts/run_ingest.py"],
    cwd=prod,
    stdout=ingest_log,
    stderr=subprocess.STDOUT,
    env=ingest_env,
    start_new_session=True,
)
env = os.environ.copy()
env["COCKPIT_INGEST_EXTERNAL"] = "1"
env["COCKPIT_ROLE"] = "serve"
serve = subprocess.Popen(
    [py, "web_server.py", "--port", os.environ["PROD_PORT"]],
    cwd=prod,
    stdout=serve_log,
    stderr=subprocess.STDOUT,
    env=env,
    start_new_session=True,
)
(prod / "logs" / "ingest.pid").write_text(str(ingest.pid))
(prod / "logs" / "prod_server.pid").write_text(str(serve.pid))
print(f"{ingest.pid},{serve.pid}")
PY
)
INGEST_NEW="${NEW_PIDS%%,*}"
SERVE_NEW="${NEW_PIDS##*,}"
NEW_PID="${SERVE_NEW}"
echo "    Ingest PID ${INGEST_NEW} · Serve PID ${SERVE_NEW}"
echo ""

# ------------------------------------------------------------------------------
# Stage 5: Post-Deployment Smoke Health Check
# ------------------------------------------------------------------------------
echo "▶ [Stage 5/5] Running Post-Deployment Smoke Health Checks..."
HEALTH_PASSED=false

for i in {1..10}; do
    echo "  • Polling ${HEALTH_URL} (Attempt $i/10)..."
    if curl -s -f "${HEALTH_URL}" > /tmp/health_resp.json 2>/dev/null; then
        HEALTH_PASSED=true
        break
    fi
    sleep 1
done

if [[ "${HEALTH_PASSED}" == "true" ]]; then
    cat /tmp/health_resp.json | python3 -m json.tool || cat /tmp/health_resp.json
    # Schema assert: version matches tag + readiness block present (high-reliability H2)
    python3 - <<PY
import json, sys
tag = "${NEW_TAG}".lstrip("v")
data = json.load(open("/tmp/health_resp.json"))
ver = str(data.get("version") or "")
if ver != tag and not ver.startswith(tag):
    # Accept exact tag without v, or full semver equal
    if ver.replace("v", "") != tag:
        print(f"ERROR: health version {ver!r} != promoted {tag!r}", file=sys.stderr)
        sys.exit(1)
rd = data.get("readiness")
if not isinstance(rd, dict):
    print("ERROR: /api/health missing readiness object", file=sys.stderr)
    sys.exit(1)
for key in ("ready", "degrade_mode", "probes"):
    if key not in rd:
        print(f"ERROR: readiness missing required key {key!r}", file=sys.stderr)
        sys.exit(1)
probes = rd.get("probes") or {}
if "ingest" not in probes:
    print("ERROR: readiness.probes.ingest missing", file=sys.stderr)
    sys.exit(1)
print(
    f"  • Smoke OK: version={ver} ready={rd.get('ready')} "
    f"degrade_mode={rd.get('degrade_mode')!r} probes.ingest present"
)
PY
    echo ""
    echo "======================================================================"
    echo "  🎉 SUCCESS! Version ${NEW_TAG} PROMOTED TO PRODUCTION"
    echo "  Live Cockpit URL : http://localhost:${PROD_PORT}"
    echo "  Rollback Command : ./scripts/rollback.sh"
    echo "======================================================================"
    
    # Record deployment
    echo "$(date '+%Y-%m-%d %H:%M:%S') | PROMOTED | ${NEW_TAG} | PID: ${NEW_PID} | PROD_PORT: ${PROD_PORT}" >> "${RELEASE_LOG}"
    exit 0
else
    echo "❌ ERROR: Production health check failed after reload!"
    echo "  Triggering automated rollback to ${LATEST_TAG}..."
    "${SCRIPT_DIR}/rollback.sh" "${LATEST_TAG}"
    exit 1
fi

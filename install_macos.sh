#!/usr/bin/env bash
# One-time (and re-runnable) install for macOS.
#
#   ./install_macos.sh                 # venv, dependencies, .env, IST cron
#   ./install_macos.sh --recreate      # delete .venv first, then install again
#   ./install_macos.sh --test          # same install, then run the test suite
#   ./install_macos.sh --no-schedule   # skip crontab
#
# Requires Python 3.11 or newer (python.org or Homebrew). The schedule step
# needs the Mac set to India Standard Time. Details: docs/INSTALL.md.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${ROOT}"

RECREATE=0
RUN_TESTS=0
SCHEDULE=1

usage() {
  cat <<'EOF'
Usage: ./install_macos.sh [--recreate] [--test] [--no-schedule]

  Creates .venv with Python 3.11 or newer, installs requirements.txt, and
  copies .env.example to .env when .env is absent. Then registers the IST
  data-collection cron (docs/INSTALL.md). Safe to re-run.

  --recreate      Delete the existing .venv and build it again.
  --test          Run python -m pytest -q after the install.
  --no-schedule   Skip crontab. The venv install still runs.
  -h, --help      Show this help.
EOF
}

for arg in "$@"; do
  case "${arg}" in
    --recreate) RECREATE=1 ;;
    --test) RUN_TESTS=1 ;;
    --no-schedule) SCHEDULE=0 ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "Unknown argument: ${arg}" >&2
      usage >&2
      exit 1
      ;;
  esac
done

# Bash 3.2 (the macOS /bin/bash) has no reliable way to compare version
# strings. Ask the interpreter.
python_is_new_enough() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'
}

pick_python() {
  local candidate
  for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "${candidate}" >/dev/null 2>&1 && python_is_new_enough "${candidate}"; then
      command -v "${candidate}"
      return 0
    fi
  done
  return 1
}

BASE_PYTHON="$(pick_python)" || {
  echo "Python 3.11 or newer was not found on PATH." >&2
  echo "Install it from https://www.python.org/downloads/ or: brew install python@3.12" >&2
  exit 1
}

echo "Base Python: $("${BASE_PYTHON}" -c 'import sys; print(sys.executable, sys.version.split()[0])')"

if [[ "${RECREATE}" -eq 1 && -e "${ROOT}/.venv" ]]; then
  echo "Removing ${ROOT}/.venv"
  rm -rf "${ROOT}/.venv"
fi

if [[ ! -x "${ROOT}/.venv/bin/python" ]]; then
  echo "Creating ${ROOT}/.venv"
  if ! "${BASE_PYTHON}" -m venv "${ROOT}/.venv"; then
    echo "Could not create a virtualenv. Install a python.org or Homebrew Python that includes ensurepip." >&2
    exit 1
  fi
else
  echo "Reusing ${ROOT}/.venv (pass --recreate to rebuild it)"
fi

VENV_PYTHON="${ROOT}/.venv/bin/python"
"${VENV_PYTHON}" -m pip install --upgrade pip
"${VENV_PYTHON}" -m pip install -r "${ROOT}/requirements.txt"

if [[ ! -f "${ROOT}/.env" ]]; then
  cp "${ROOT}/.env.example" "${ROOT}/.env"
  echo "Created .env from .env.example."
  echo "Fill in DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN before a live session."
else
  echo ".env already present; left it unchanged."
fi

mkdir -p "${ROOT}/logs" "${ROOT}/data/journal"

echo "Checking the installed stack..."
"${VENV_PYTHON}" -c '
import config
import dotenv  # noqa: F401
import fastapi  # noqa: F401
import numpy  # noqa: F401
import pandas  # noqa: F401
import uvicorn  # noqa: F401
import yaml  # noqa: F401

if config.DEALER_SIGN_MODEL != "short_call_short_put":
    raise SystemExit(
        "sign model is %s; this install expects short_call_short_put" % config.DEALER_SIGN_MODEL
    )
parts = ["%s lot %s" % (key, config.INDICES[key].lot_size) for key in ("NIFTY", "BANKNIFTY", "SENSEX")]
print("ready:", ", ".join(parts))
print("sign: short_call_short_put")
'

if [[ "${RUN_TESTS}" -eq 1 ]]; then
  echo "Running tests..."
  "${VENV_PYTHON}" -m pytest -q
fi

if [[ "${SCHEDULE}" -eq 1 ]]; then
  echo "Registering the data-collection cron..."
  "${ROOT}/scripts/install_schedule_macos.sh"
else
  echo "Skipped cron (--no-schedule). Register later with: scripts/install_schedule_macos.sh"
fi

cat <<'EOF'

Install finished.
  Start the cockpit:  ./run_prod.sh     http://localhost:8640
  Dev cockpit:         ./run_dev.sh      http://localhost:8650
  Offline sanity:      .venv/bin/python cli.py --demo
  Schedule:            crontab -l
  Guide:               docs/INSTALL.md

Launchers use .venv when it is present. The cockpit is not a cron job.
EOF

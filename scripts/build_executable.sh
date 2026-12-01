#!/usr/bin/env bash
# Build the one-file cockpit binary for this operating system.
# macOS writes dist/CuberaGEX. Windows writes dist/CuberaGEX.exe (run the
# PowerShell script there; PyInstaller cannot cross-compile).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}"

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

BASE="$(pick_python)" || {
  echo "Python 3.11 or newer is required to build the executable." >&2
  exit 1
}

VENV="${ROOT}/exe_pack/.build-venv"
if [[ ! -x "${VENV}/bin/python" ]]; then
  echo "Creating ${VENV}"
  "${BASE}" -m venv "${VENV}"
fi

echo "Installing build dependencies..."
"${VENV}/bin/python" -m pip install --upgrade pip
"${VENV}/bin/python" -m pip install -r "${ROOT}/requirements.txt" pyinstaller

echo "Building dist/CuberaGEX ..."
"${VENV}/bin/python" -m PyInstaller "${ROOT}/exe_pack/cubera.spec" --noconfirm --clean --distpath "${ROOT}/dist" --workpath "${ROOT}/build"

echo ""
echo "Built ${ROOT}/dist/CuberaGEX"
echo "Put .env beside that file. Journals and logs are created in the same folder."
echo "Start it with:  ./dist/CuberaGEX"
echo "The page is http://localhost:8640"

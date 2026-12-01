#!/usr/bin/env bash
# Register the data-collection cron for this Mac.
#
#   scripts/install_schedule_macos.sh            # install (or refresh) the jobs
#   scripts/install_schedule_macos.sh --print    # show the lines, write nothing
#   scripts/install_schedule_macos.sh --remove   # remove this checkout's block
#
# The computer must be set to India Standard Time (UTC+5:30). Cron fires on the
# local clock, and every line below is an IST wall time.
#
# When this folder's parent also holds cubera-gex-cockpit and
# cubera-gex-cockpit-prod, the dual-tree installer runs instead so prod stays
# three minutes behind dev. See docs/INSTALL.md.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "${ROOT}"

MODE="apply"

usage() {
  cat <<'EOF'
Usage: scripts/install_schedule_macos.sh [--print | --remove]

  Installs the IST data-collection cron for this checkout.
  The Mac timezone must be India Standard Time (UTC+5:30).

  --print    Show the crontab block and write nothing.
  --remove   Remove this checkout's cubera-gex schedule block.
  -h, --help Show this help.
EOF
}

for arg in "$@"; do
  case "${arg}" in
    --print) MODE="print" ;;
    --remove) MODE="remove" ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "Unknown argument: ${arg}" >&2
      usage >&2
      exit 1
      ;;
  esac
done

require_ist() {
  local offset
  offset="$(date +%z)"
  if [[ "${offset}" != "+0530" ]]; then
    echo "This Mac's clock offset is ${offset}. These jobs are IST (UTC+5:30)." >&2
    echo "Set the timezone to Kolkata (India Standard Time) and run this again." >&2
    exit 1
  fi
}

python_bin() {
  if [[ -x "${ROOT}/.venv/bin/python" ]]; then
    echo "${ROOT}/.venv/bin/python"
  else
    echo "python3"
  fi
}

print_block() {
  "$(python_bin)" "${ROOT}/scripts/data_schedule.py" --cron --root "${ROOT}"
}

strip_block() {
  # Drop a previously installed single-checkout block. Leave every other line,
  # including the dual-tree "cubera-gex data collection" block, alone.
  awk '
    /# BEGIN cubera-gex schedule/ { skip = 1 }
    skip && /# END cubera-gex schedule/ { skip = 0; next }
    skip { next }
    { print }
  '
}

chmod_launchers() {
  local dir="$1"
  local name
  for name in run_timeseries.sh run_logger.sh run_participant_oi.sh run_futures_buildup.sh \
              run_liquidation_inputs.sh run_big_money.sh run_blast_ticks.sh \
              run_muhurat_collect.sh run_muhurat_big_money.sh; do
    if [[ -f "${dir}/${name}" ]]; then
      chmod +x "${dir}/${name}"
    fi
  done
}

if [[ "${MODE}" == "print" ]]; then
  require_ist
  print_block
  exit 0
fi

if [[ "${MODE}" == "remove" ]]; then
  current="$(crontab -l 2>/dev/null || true)"
  filtered="$(printf '%s\n' "${current}" | strip_block | sed '/^[[:space:]]*$/d')"
  printf '%s\n' "${filtered}" | crontab -
  echo "Removed the cubera-gex schedule block for ${ROOT}."
  echo "View what remains with: crontab -l"
  exit 0
fi

require_ist
chmod_launchers "${ROOT}"

PARENT="$(cd "${ROOT}/.." && pwd -P)"
DEV_DIR="${PARENT}/cubera-gex-cockpit"
PROD_DIR="${PARENT}/cubera-gex-cockpit-prod"
if [[ -d "${DEV_DIR}" && -d "${PROD_DIR}" \
      && ( "${ROOT}" == "${DEV_DIR}" || "${ROOT}" == "${PROD_DIR}" ) \
      && -f "${DEV_DIR}/setup_mac_cron.sh" ]]; then
  chmod_launchers "${DEV_DIR}"
  chmod_launchers "${PROD_DIR}"
  echo "Dev and prod checkouts are both present. Installing the dual-tree cron."
  exec "${DEV_DIR}/setup_mac_cron.sh"
fi

BLOCK="$(print_block)"
current="$(crontab -l 2>/dev/null || true)"
filtered="$(printf '%s\n' "${current}" | strip_block | sed '/^[[:space:]]*$/d')"
{
  if [[ -n "${filtered}" ]]; then
    printf '%s\n\n' "${filtered}"
  fi
  printf '%s\n' "${BLOCK}"
} | crontab -

echo "Cron jobs installed for ${ROOT}."
echo "Timezone check: IST (+0530)."
echo "View them with: crontab -l"
echo "Remove them with: scripts/install_schedule_macos.sh --remove"

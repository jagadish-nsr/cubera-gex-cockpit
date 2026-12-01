# Source this after the launcher has cd'd to the repository root.
# Sets PYTHON to the project virtualenv when install_macos.sh created one.
# CUBERA_PYTHON overrides that choice (absolute path to an interpreter).
if [[ -n "${CUBERA_PYTHON:-}" ]]; then
  PYTHON="${CUBERA_PYTHON}"
elif [[ -x .venv/bin/python ]]; then
  PYTHON=".venv/bin/python"
else
  PYTHON="python3"
fi

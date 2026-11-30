#!/usr/bin/env bash
# Install / remove / inspect the CI agent's launchd jobs. See setup_ci_agent_launchd.py --help.
# Nothing here touches the prod worktree or restarts a cockpit server.
set -euo pipefail
cd "$(dirname "$0")/.."
exec /usr/bin/python3 scripts/setup_ci_agent_launchd.py "$@"

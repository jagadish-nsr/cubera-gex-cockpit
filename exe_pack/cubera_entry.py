"""Entry point for the single-file Cubera GEX Cockpit executable.

Build it with scripts/build_executable.sh (macOS) or scripts/build_executable.ps1
(Windows). The binary is the cockpit only. Capture jobs stay on the schedule
described in docs/INSTALL.md.
"""
from __future__ import annotations

import multiprocessing
import os
import sys

multiprocessing.freeze_support()

try:
    import build_version
except ImportError:
    build_version = None

if build_version is not None and getattr(build_version, "VERSION", ""):
    os.environ.setdefault("CUBERA_VERSION", str(build_version.VERSION).lstrip("v"))

if getattr(sys, "frozen", False):
    # One process owns the Dhan chain budget. The executable is not the
    # cubera-gex-cockpit-prod worktree, so the :8640 checkout guard needs the
    # explicit override that run_prod.sh does not need.
    os.environ.setdefault("CUBERA_DHAN_CHAIN_OWNER", "1")
    os.environ.setdefault("COCKPIT_ALLOW_DEV_ON_8640", "1")

from web_server import main


if __name__ == "__main__":
    main()

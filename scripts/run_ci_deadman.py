#!/usr/bin/env python3
"""Dead-man's switch: run every 2 minutes by launchd, independent of the monitor.

It checks the monitor heartbeat, every scheduled job against its grace window, coverage gaps and the
kill switch. If the notification router or ci_agent.db is unavailable it notifies macOS directly.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.ci_agent import deadman, notify  # noqa: E402


def main() -> int:
    try:
        raised = deadman.check()
    except Exception as exc:  # noqa: BLE001 - the dead-man switch must never die silently
        notify.direct_macos("[P1] CI dead-man switch crashed", f"{type(exc).__name__}: {exc}"[:200])
        return 1
    for a in raised:
        print(a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

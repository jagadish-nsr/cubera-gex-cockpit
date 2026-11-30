#!/usr/bin/env python3
"""Install, remove or inspect the CI agent's launchd jobs (run via setup_ci_agent_launchd.sh).

    setup_ci_agent_launchd.sh plan               # show the schedule, write nothing
    setup_ci_agent_launchd.sh install [--dry-run] [--only monitor deadman]
    setup_ci_agent_launchd.sh status
    setup_ci_agent_launchd.sh uninstall

The jobs are read-only against prod. They run from the DEV tree: a branch switch or a half-edited
file there affects the agent, and the dead-man switch will say so if a job stops running.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.ci_agent import launchd  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("plan", "install", "uninstall", "status"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", nargs="*", help="job names (default: all)")
    ap.add_argument("--python", default="/usr/bin/python3")
    ap.add_argument("--allow-non-ist", action="store_true", help="install although the Mac is not on IST")
    a = ap.parse_args(argv)
    paths = launchd.default_paths()
    uid = os.getuid()

    problems = launchd.coverage_problems() if a.cmd in ("plan", "install") else []
    if problems:
        print("schedule does not cover the dead-man deadlines:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1

    if a.cmd == "plan":
        for s in launchd.SPECS:
            when = (f"{s.at[0]:02d}:{s.at[1]:02d} " + ("daily" if not s.days else
                    "Sat" if s.days == launchd.SATURDAY else "Mon-Fri")) if s.at else f"every {s.interval_s}s"
            print(f"{s.name:<16} {when:<18} {s.script} {' '.join(s.args)}  {s.note}")
        return 0
    if a.cmd == "status":
        for r in launchd.status(agents_dir=paths["agents_dir"], uid=uid):
            print(f"{r['job']:<16} installed={r['installed']!s:<5} loaded={r['loaded']}")
        return 0
    if a.cmd == "uninstall":
        res = launchd.uninstall(agents_dir=paths["agents_dir"], uid=uid, dry_run=a.dry_run)
    else:
        if not launchd.zone_ok() and not a.allow_non_ist:
            print("this Mac is not on IST (+0530); launchd would fire at the wrong time. "
                  "Fix the zone or pass --allow-non-ist.", file=sys.stderr)
            return 1
        res = launchd.install(root=paths["root"], python=a.python, agents_dir=paths["agents_dir"],
                              log_dir=paths["log_dir"], uid=uid, dry_run=a.dry_run, only=a.only)
    for line in res.actions:
        print(("[dry run] " if a.dry_run else "") + line)
    for err in res.errors:
        print("ERROR " + err, file=sys.stderr)
    return 1 if res.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Build the weekly postmortem for an ISO week (default: the last full Mon-Fri week).

    run_weekly_postmortem.py                 # last full week, writes docs/weekly-postmortem-<week>.md
    run_weekly_postmortem.py --week 2026-W47
    run_weekly_postmortem.py --week 2026-W47 --dry-run      # print the facts, write and store nothing

Always a DRAFT: an operator reviews it in Admin (or with --review NAME) before lessons carry forward.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.ci_agent import postmortem, weekly  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--week")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--review", metavar="OPERATOR", help="mark the stored report REVIEWED by this operator")
    args = ap.parse_args(argv)
    week = args.week or weekly.last_full_week(date.today())
    if args.review:
        print(json.dumps(postmortem.review(week, args.review), indent=2))
        return 0
    if args.dry_run:
        print(json.dumps(weekly.compute(week), indent=2, default=str))
        return 0
    out = postmortem.generate(week)
    print(f"{week}: narrative from {out['source']}; report {out['report_path']}; "
          f"stale lessons {out['stale_lessons'] or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

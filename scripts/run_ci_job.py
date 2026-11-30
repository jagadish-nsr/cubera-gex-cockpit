#!/usr/bin/env python3
"""Run one scheduled CI-agent job through the job wrapper (a `ci_job_runs` row, P1 on failure).

    run_ci_job.py eval-close [--date 2026-11-26]   # 16:05 weekdays: evaluate, plan, follow-ups
    run_ci_job.py eval-eod                         # 21:15 weekdays: end-of-day pass
    run_ci_job.py digest-intraday                  # 15:50 weekdays
    run_ci_job.py weekly                           # Saturday 10:00: weekly postmortem
    run_ci_job.py monthly                          # first trading day 10:30: Ops Excellence scorecard
    run_ci_job.py canary                           # nightly: detectors still fire on known faults

Read-only against prod. Never merges, promotes or restarts anything. Exit code 1 means the job raised.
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

from app.ci_agent import schedule  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job", choices=sorted(schedule.JOBS))
    ap.add_argument("--date", help="session date YYYY-MM-DD (default today)")
    ap.add_argument("--today", help="pretend today is this date (weekly and monthly jobs)")
    ap.add_argument("--if-first-trading-day", action="store_true",
                    help="exit 0 without running unless today is the first NSE trading day of the month "
                         "(launchd cannot express that, so the monthly plist fires on weekdays and asks here)")
    args = ap.parse_args(argv)
    today = date.fromisoformat(args.today) if args.today else None
    if args.if_first_trading_day:
        from app.ci_agent import deadman
        if not deadman.is_first_trading_day_of_month(today or date.today()):
            print(json.dumps({"skipped": "not the first trading day of the month"}))
            return 0
    code, result = schedule.run(args.job, day=args.date, today=today)
    print(json.dumps(result, indent=2, default=str))
    return code


if __name__ == "__main__":
    raise SystemExit(main())

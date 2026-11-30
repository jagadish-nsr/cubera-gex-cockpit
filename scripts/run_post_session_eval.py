#!/usr/bin/env python3
"""Post-session evaluation of every workflow. Read-only against prod.

    run_post_session_eval.py --date 2026-11-26 --dry-run   # evaluate, print, write nothing
    run_post_session_eval.py                               # today, log gaps, write the report

Writes only to ~/.cubera (the CI store plus ci_evals/*.json) and docs/ci-evals/<date>.md in
this tree. Nothing is written under the prod tree, no Dhan call is made, and no order is
placed. Fixes are never applied here. Exit code 2 means P0 or P1 findings exist (the dry-run
and scheduled job both use it).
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

from app.ci_agent import config, evaluator  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", default=date.today().isoformat(), help="session date YYYY-MM-DD (default today)")
    ap.add_argument("--prod-root", default=str(config.PROD_DIR))
    ap.add_argument("--dry-run", action="store_true", help="evaluate and print; write and notify nothing")
    ap.add_argument("--mid-session", action="store_true", help="the session is not over; skip end-of-day checks")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    report = evaluator.evaluate(
        args.date, prod_root=Path(args.prod_root), persist=not args.dry_run,
        session_over=not args.mid_session,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, default=str))
    else:
        print(f"{report.session_date}: overall {report.overall}"
              + (" [dry run: nothing written]" if args.dry_run else ""))
        for r in report.results:
            print(f"  {r.verdict:<7} {r.title}")
            for f in r.findings:
                print(f"           [{f.severity}] {f.title}")
        for f in report.incident_findings:
            print(f"  live incident [{f.severity}] {f.title}")
        if report.report_path:
            print(f"report: {report.report_path}")
    urgent = any(f.severity in ("P0", "P1") for f in report.findings)
    return 2 if urgent else 0


if __name__ == "__main__":
    raise SystemExit(main())

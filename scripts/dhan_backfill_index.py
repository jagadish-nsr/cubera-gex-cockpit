"""Backfill 1-min cash INDEX OHLC from Dhan into data/journal/dhan_index/.

  python scripts/dhan_backfill_index.py
  python scripts/dhan_backfill_index.py NIFTY
  python scripts/dhan_backfill_index.py NIFTY 2026-11-01 2026-12-03

Needs DHAN_ACCESS_TOKEN / data/.dhan_token. VERIFY live that charts/intraday
serves instrument=INDEX on IDX_I for Nifty 13 / BankNifty 25 / Sensex 51.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data.dhan import backfill_index_intraday  # noqa: E402


def _print(s: str = "") -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    print(s, flush=True)


def main() -> None:
    args = sys.argv[1:]
    start = end = None
    if not args:
        symbols = ["NIFTY", "BANKNIFTY", "SENSEX"]
    elif len(args) == 1:
        symbols = [args[0].upper()]
    elif len(args) == 3:
        symbols = [args[0].upper()]
        try:
            start = date.fromisoformat(args[1]).isoformat()
            end = date.fromisoformat(args[2]).isoformat()
        except ValueError:
            raise SystemExit("START and END must be YYYY-MM-DD") from None
    else:
        raise SystemExit(
            "usage: python scripts/dhan_backfill_index.py [SYMBOL [START END]]"
        )
    _print("Dhan intraday cash INDEX backfill (IDX_I, 1-min, ≤90 days)\n")
    for sym in symbols:
        _print(f"{sym}:" + (f"  {start} .. {end}" if start else ""))
        backfill_index_intraday(sym, start=start, end=end, log=_print)
        _print("")
    _print("done")


if __name__ == "__main__":
    main()

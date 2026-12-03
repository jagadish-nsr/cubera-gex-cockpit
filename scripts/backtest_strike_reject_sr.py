"""Point-in-time replay of cash-index wick-reject S/R (same detector as live).

Prefers data/journal/dhan_index/<SYMBOL>/*.parquet. Falls back to dhan_futures
only when --allow-futures is passed (structural debug — not production tape).

  python scripts/backtest_strike_reject_sr.py
  python scripts/backtest_strike_reject_sr.py NIFTY
  python scripts/backtest_strike_reject_sr.py NIFTY --allow-futures
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analytics.strike_reject_sr import (  # noqa: E402
    bars_from_ohlc_rows,
    detect_strike_sr,
    resample_ohlc,
)
from data.dhan import DHAN_FUT_DIR, DHAN_INDEX_DIR, load_futures_intraday_day, load_index_intraday_day  # noqa: E402


def _days(sym: str, use_fut: bool) -> list[str]:
    base = DHAN_FUT_DIR / sym if use_fut else DHAN_INDEX_DIR / sym
    if not base.exists():
        return []
    return sorted(p.stem for p in base.glob("*.parquet"))


def _load_day(sym: str, day: str, use_fut: bool):
    if use_fut:
        return load_futures_intraday_day(sym, day)
    return load_index_intraday_day(sym, day)


def main() -> None:
    ap = argparse.ArgumentParser(description="Backtest strike S/R wick rejects")
    ap.add_argument("symbol", nargs="?", default="NIFTY")
    ap.add_argument("--allow-futures", action="store_true",
                    help="Use dhan_futures when dhan_index is empty (debug only)")
    ap.add_argument("--oos-start", default="2026-11-06",
                    help="Hold-out start date YYYY-MM-DD")
    args = ap.parse_args()
    sym = args.symbol.upper()
    use_fut = False
    days = _days(sym, False)
    if not days and args.allow_futures:
        days = _days(sym, True)
        use_fut = True
        print(f"WARNING: using FUTURES tape for {sym} (not cash). Structural only.\n")
    if not days:
        print(f"No dhan_index days for {sym}. Run: python scripts/dhan_backfill_index.py {sym}")
        raise SystemExit(1)

    print(f"Strike S/R backtest {sym}  days={len(days)}  source={'futures' if use_fut else 'cash index'}")
    print(f"OOS from {args.oos_start}\n")

    counts = {"PROMOTE": 0, "GOLD": 0, "GOLD+": 0}
    oos_counts = {"PROMOTE": 0, "GOLD": 0, "GOLD+": 0}

    for day in days:
        df = _load_day(sym, day, use_fut)
        if df is None or df.empty:
            continue
        rows = df.to_dict(orient="records")
        b1 = bars_from_ohlc_rows(rows, day=day)
        b5 = resample_ohlc(b1, 5)
        b15 = resample_ohlc(b1, 15)
        if len(b15) < 8:
            continue
        spot = b1[-1].close if b1 else None
        levels = detect_strike_sr(sym, b5, b15, spot=spot)
        bucket = oos_counts if day >= args.oos_start else counts
        for lv in levels:
            bucket[lv.tier] = bucket.get(lv.tier, 0) + 1
            times = " → ".join(r.ts.strftime("%H:%M") for r in lv.rejects[:4])
            print(
                f"{day} {lv.tier:7} {int(lv.strike)} {lv.side} n={lv.reject_count}  "
                f"{times}  pb={lv.max_pullback_steps:.1f}"
            )

    print("\n--- totals ---")
    print(f"tune (<{args.oos_start}): {counts}")
    print(f"OOS  (>={args.oos_start}): {oos_counts}")


if __name__ == "__main__":
    main()

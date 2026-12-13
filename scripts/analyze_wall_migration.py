"""Offline audit: does WEAKENING precede WALL title changes in the expiry ledger?

  python scripts/analyze_wall_migration.py --symbol NIFTY --expiry 2026-04-14

Reads ``data/journal/wall_expiry.db`` snapshots. Decision-support research only —
does not retune production thresholds by itself.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data.journal import wall_expiry_store as store  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--symbol", default="NIFTY")
    ap.add_argument("--expiry", required=True, help="ISO expiry date YYYY-MM-DD")
    args = ap.parse_args()

    hist = store.load_expiry_history(args.symbol, args.expiry)
    if len(hist) < 2:
        print(f"need ≥2 snapshots for {args.symbol} {args.expiry}; got {len(hist)}")
        return 1

    migrations = 0
    preceded = 0
    for i in range(1, len(hist)):
        prev, cur = hist[i - 1], hist[i]
        for side, key, state_key in (
            ("CALL", "call_wall", "cw_state"),
            ("PUT", "put_wall", "pw_state"),
        ):
            try:
                a = float(prev.get(key) or 0)
                b = float(cur.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if a <= 0 or b <= 0 or abs(a - b) < 1e-6:
                continue
            migrations += 1
            if str(prev.get(state_key) or "") == "WEAKENING":
                preceded += 1
                print(
                    f"{side} migrate {int(a)}→{int(b)} at {cur.get('timestamp_utc')} "
                    f"(prior state WEAKENING, dom={prev.get('cw_dom' if side == 'CALL' else 'pw_dom')})"
                )
            else:
                print(
                    f"{side} migrate {int(a)}→{int(b)} at {cur.get('timestamp_utc')} "
                    f"(prior state {prev.get(state_key) or '—'})"
                )

    print(
        f"\n{args.symbol} {args.expiry}: {migrations} title moves; "
        f"{preceded} preceded by WEAKENING"
        + (f" ({100 * preceded / migrations:.0f}%)" if migrations else "")
    )
    seal = store.get_seal(args.symbol, args.expiry)
    if seal:
        print(f"sealed: final CW={seal.get('final_call_wall')} PW={seal.get('final_put_wall')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

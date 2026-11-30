#!/usr/bin/env python3
"""Read-only check of the quote-audit columns in the prod journal.

Run after a few live sessions with the quote audit deployed. It reports:
  - how many strike rows carry call_src/put_src, and how many are "mid" versus "last";
  - bid/ask coverage;
  - the intrinsic-violation rate for ITM premiums, split by mid versus last.

The violation rate is the number that decides whether last-trade fallbacks
explain the earlier finding (13% of ITM calls, 70% of ITM puts below intrinsic).

Exit code 1 when no qualifying rows exist, so a scheduled run shows a failure.
Writes nothing. Decision-support check only.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "cubera-gex-cockpit-prod"
# Streams that carry per-strike rows. Other journal folders are skipped.
STREAM_HINTS = ("oi_strikes", "gamma_blast")
TOLERANCE_PTS = 1.0  # same tolerance as the earlier diagnosis


def find_files(root: Path, since: str) -> list[Path]:
    base = root / "data" / "journal"
    if not base.exists():
        return []
    out = []
    for p in base.rglob("*.csv"):
        if ".bak" in p.name or len(p.stem) != 10 or p.stem < since:
            continue
        rel = p.relative_to(base)
        if not any(h in rel.parts[0] for h in STREAM_HINTS):
            continue
        try:
            with open(p, encoding="utf-8") as fh:
                header = fh.readline()
        except OSError:
            continue
        if "call_src" in header:
            out.append(p)
    return sorted(out)


def load(files: list[Path], base: Path) -> pd.DataFrame:
    frames = []
    for p in files:
        d = pd.read_csv(p)
        rel = p.relative_to(base)
        d["_stream"] = rel.parts[0]
        d["_symbol"] = rel.parts[1] if len(rel.parts) > 2 else "?"
        frames.append(d)
    return pd.concat(frames, ignore_index=True)


def report(df: pd.DataFrame) -> None:
    print(f"rows {len(df)} · snapshots {df['timestamp_utc'].nunique()} · "
          f"days {df['date_ist'].nunique()}")
    for (stream, sym), g in df.groupby(["_stream", "_symbol"]):
        print(f"  {stream}/{sym}: rows {len(g)}, days {g['date_ist'].nunique()}")

    for side in ("call", "put"):
        src = df[f"{side}_src"].fillna("(blank)")
        print(f"{side}_src: {src.value_counts().to_dict()}")
        both = df[f"{side}_bid"].notna() & df[f"{side}_ask"].notna()
        print(f"  {side} quoted on both sides: {both.mean():.1%}")

    spot, strike = df["spot"], df["strike"]
    checks = (
        ("call", strike < spot, spot - strike),   # ITM call: intrinsic = S - K
        ("put", strike > spot, strike - spot),    # ITM put: intrinsic = K - S
    )
    print("intrinsic violations (premium below intrinsic by more than "
          f"{TOLERANCE_PTS:g} pt), ITM rows only:")
    for side, itm, intrinsic in checks:
        px = df[f"{side}_ltp"]
        viol = itm & (px < intrinsic - TOLERANCE_PTS)
        for src in ("mid", "last"):
            m = itm & (df[f"{side}_src"] == src)
            n = int(m.sum())
            rate = f"{viol[m].mean():.1%}" if n else "n/a"
            print(f"  {side} src={src}: {rate} of n={n}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--root", default=str(DEFAULT_ROOT),
                    help="prod worktree root (default: ../cubera-gex-cockpit-prod)")
    ap.add_argument("--since", default="2026-11-27",
                    help="first IST date to include (YYYY-MM-DD)")
    args = ap.parse_args()

    root = Path(args.root)
    files = find_files(root, args.since)
    if not files:
        print(f"NO QUALIFYING FILES since {args.since} under {root}.")
        print("Check that the prod serve process restarted on v5.3.176 and that the "
              "market was open.")
        return 1

    print(f"files {len(files)} (since {args.since}) under {root}")
    df = load(files, root / "data" / "journal")
    if df["call_src"].isna().all() and df["put_src"].isna().all():
        print("NO QUOTE-AUDIT VALUES: the columns exist but every value is blank.")
        return 1
    report(df)
    return 0


if __name__ == "__main__":
    sys.exit(main())

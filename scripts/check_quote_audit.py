#!/usr/bin/env python3
"""Read-only check of the quote-audit columns in the prod journal.

Run after a few live sessions with the quote audit deployed. It reports:
  - how many strike rows carry call_src/put_src, and how many are "mid" versus "last";
  - bid/ask coverage;
  - the intrinsic-violation rate for ITM premiums, split by mid versus last,
    against both the printed spot and the parity forward.

NSE index options price off the forward. Against spot, deep ITM puts look
cheap by about the carry (observed ~16 pts on 2026-11-30). Against the
parity forward the same mids clear. The spot column stays in the report so
the measurement error is visible; the forward column is the arb check.

Premium for src=mid is (bid+ask)/2. Premium for src=last is the LTP.

Exit code 1 when no qualifying rows exist, so a scheduled run shows a failure.
Writes nothing. Decision-support check only.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "cubera-gex-cockpit-prod"
# Streams that carry per-strike rows. Other journal folders are skipped.
STREAM_HINTS = ("oi_strikes", "gamma_blast")
TOLERANCE_PTS = 1.0  # same tolerance as the earlier diagnosis
# Near-ATM band for a per-snapshot forward when parity_spot is blank.
ATM_BAND_PTS = 75.0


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


def _mid(bid, ask) -> pd.Series:
    b = pd.to_numeric(bid, errors="coerce")
    a = pd.to_numeric(ask, errors="coerce")
    m = (b + a) / 2.0
    m[(b <= 0) | (a <= 0) | b.isna() | a.isna()] = np.nan
    return m


def premium(df: pd.DataFrame, side: str) -> pd.Series:
    """Mid when src=mid and both sides quoted; LTP when src=last; else NaN."""
    src = df[f"{side}_src"]
    mid = _mid(df[f"{side}_bid"], df[f"{side}_ask"])
    ltp = pd.to_numeric(df[f"{side}_ltp"], errors="coerce")
    out = pd.Series(np.nan, index=df.index, dtype=float)
    out = out.mask(src == "mid", mid)
    out = out.mask(src == "last", ltp)
    return out


def snapshot_forward(df: pd.DataFrame) -> pd.Series:
    """Per-row forward from ATM mid parity; fall back to journal parity_spot.

    Mid parity is the median of K + call_mid − put_mid within ATM_BAND_PTS
    of spot, per snapshot. That matches the mid premium used in the arb
    check. parity_spot (K + call_ltp − put_ltp at the nearest strike; see
    app.timeseries.chain_parity_spot) fills gaps when mids are missing.
    """
    spot = pd.to_numeric(df["spot"], errors="coerce")
    strike = pd.to_numeric(df["strike"], errors="coerce")
    cm = _mid(df["call_bid"], df["call_ask"])
    pm = _mid(df["put_bid"], df["put_ask"])
    near = cm.notna() & pm.notna() & (strike - spot).abs() <= ATM_BAND_PTS
    cell = (strike + cm - pm).where(near)
    out = cell.groupby(df["timestamp_utc"]).transform("median")

    if "parity_spot" in df.columns:
        ps = pd.to_numeric(df["parity_spot"], errors="coerce")
        out = out.fillna(ps)
    return out

def _violation_block(df: pd.DataFrame, ref: pd.Series, label: str,
                     bands: bool = False) -> None:
    strike = pd.to_numeric(df["strike"], errors="coerce")
    checks = (
        ("call", strike < ref, ref - strike),
        ("put", strike > ref, strike - ref),
    )
    print(f"intrinsic vs {label} (premium below intrinsic by more than "
          f"{TOLERANCE_PTS:g} pt), ITM rows only:")
    for side, itm, intrinsic in checks:
        px = premium(df, side)
        viol = itm & px.notna() & (px < intrinsic - TOLERANCE_PTS)
        for src in ("mid", "last"):
            m = itm & (df[f"{side}_src"] == src) & px.notna()
            n = int(m.sum())
            rate = f"{viol[m].mean():.1%}" if n else "n/a"
            print(f"  {side} src={src}: {rate} of n={n}")
        if bands:
            depth = (strike - ref).abs()
            mid_m = itm & (df[f"{side}_src"] == "mid") & px.notna()
            for lo, hi, lab in (
                (0, 150, "0-150"),
                (150, 400, "150-400"),
                (400, 1e9, "400+"),
            ):
                m = mid_m & (depth >= lo) & (depth < hi)
                n = int(m.sum())
                if not n:
                    continue
                print(f"    {side} mid depth {lab}: "
                      f"{viol[m].mean():.1%} of n={n}")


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

    spot = pd.to_numeric(df["spot"], errors="coerce")
    fwd = snapshot_forward(df)
    carry = (fwd - spot).dropna()
    if len(carry):
        print(f"parity forward − spot (pts): median {carry.median():.1f} · "
              f"n={len(carry)}")
    else:
        print("parity forward − spot: no forward available")

    _violation_block(df, spot, "spot")
    # Spot overstates put violations by about the carry. Forward is the arb
    # check; depth bands show that residual breaks sit in wide-spread deep ITM.
    _violation_block(df, fwd, "parity forward", bands=True)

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

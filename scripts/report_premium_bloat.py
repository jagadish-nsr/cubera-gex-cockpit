#!/usr/bin/env python3
"""Phase 5 surface: research CLI for premium-bloat scores.

Reads the prod (or local) oi_strikes_* journal, builds mid IVs off the parity
forward, accrues in-bucket history, and prints the latest levels table.

Optional ``--validate`` walks the same history point-in-time and summarises
IV_t − RV_to_expiry by band. With only a few sessions of quote history the
validation report will almost always set claim_ok=False — that is correct.

Decision-support only. Not financial advice. No trade suggestions. No cockpit
card is wired from this script.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analytics import premium_bloat as pb  # noqa: E402

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "cubera-gex-cockpit-prod"
DISCLAIMER = (
    "RESEARCH / DECISION-SUPPORT ONLY. Not financial advice. "
    "The score says whether near-ATM premium looks rich vs its own history — "
    "not that a wall holds, and not a trade to take. No auto-execution."
)


def find_files(root: Path, symbol: str, since: str) -> list[Path]:
    """Prefer oi_strikes_dhan; fall back to oi_strikes only when dhan is empty.

    Both streams must not be walked together — the NSE folder sorts after
    dhan alphabetically in some layouts and would steal the "latest" print.
    """
    base = root / "data" / "journal"

    def _collect(stream: str) -> list[Path]:
        folder = base / stream / symbol
        if not folder.is_dir():
            return []
        found = []
        for p in sorted(folder.glob("*.csv")):
            if ".bak" in p.name or len(p.stem) != 10 or p.stem < since:
                continue
            try:
                header = p.read_text(encoding="utf-8").splitlines()[0]
            except OSError:
                continue
            if "call_bid" in header and "call_src" in header:
                found.append(p)
        return found

    dhan = _collect("oi_strikes_dhan")
    return dhan if dhan else _collect("oi_strikes")


def _expiry_spot_map(df: pd.DataFrame) -> dict[str, float]:
    """Last printed spot on each expiry's own date, keyed by expiry ISO date."""
    out: dict[str, float] = {}
    if "expiry" not in df.columns or "date_ist" not in df.columns:
        return out
    d = df.copy()
    d["expiry_d"] = d["expiry"].astype(str).str[:10]
    d["date_ist"] = d["date_ist"].astype(str).str[:10]
    # On the expiry day itself, take the last timestamp's spot.
    on_day = d[d["expiry_d"] == d["date_ist"]]
    if on_day.empty:
        # Fall back: last spot seen for that expiry label on any day.
        for exp, g in d.groupby("expiry_d"):
            g = g.sort_values("timestamp_utc")
            out[exp] = float(g["spot"].iloc[-1])
        return out
    for exp, g in on_day.groupby("expiry_d"):
        g = g.sort_values("timestamp_utc")
        out[exp] = float(g["spot"].iloc[-1])
    return out


def iter_snapshots(files: list[Path], symbol: str, forecast_rv: float | None):
    """Yield PricingSnapshot for each timestamp that has mid quotes."""
    for path in files:
        df = pd.read_csv(path)
        if "call_src" not in df.columns:
            continue
        for ts, g in df.groupby("timestamp_utc"):
            mids = g[g["call_src"].fillna("") == "mid"]
            if mids.empty:
                continue
            spot = float(mids["spot"].iloc[0])
            exp_raw = mids["expiry"].dropna()
            if exp_raw.empty:
                continue
            exp = str(exp_raw.iloc[0])[:10]
            day = str(mids["date_ist"].iloc[0])[:10]
            try:
                T = pb.T_from_dates(
                    datetime.fromisoformat(day).date(),
                    datetime.fromisoformat(exp).date(),
                )
            except ValueError:
                continue
            snap = pb.price_from_mids(
                mids, spot=spot, T=T, r=pb.DEFAULT_R, expiry=exp,
                symbol=symbol, timestamp_utc=str(ts),
                forecast_rv=forecast_rv,
            )
            yield snap, day, exp


def run(root: Path, symbol: str, since: str, forecast_rv: float | None,
        do_validate: bool) -> int:
    files = find_files(root, symbol, since)
    if not files:
        print(f"NO QUALIFYING FILES for {symbol} since {since} under {root}")
        return 1

    print(DISCLAIMER)
    print(f"files {len(files)} · symbol {symbol} · since {since} · root {root}")

    # Load all rows once for expiry-spot map when validating.
    expiry_spot: dict[str, float] = {}
    if do_validate:
        frames = [pd.read_csv(p) for p in files]
        expiry_spot = _expiry_spot_map(pd.concat(frames, ignore_index=True))

    hist = pb.BloatHistory()
    last_report = None
    last_ts = ""
    val_items = []
    n_snap = 0
    for snap, day, exp in iter_snapshots(files, symbol, forecast_rv):
        n_snap += 1
        atm = snap.components.atm_strike if snap.components else None
        levels = {"ATM": atm} if atm is not None else None
        report = pb.score_levels(snap, hist, levels=levels, record=True)
        if (snap.timestamp_utc or "") >= last_ts:
            last_ts = snap.timestamp_utc or ""
            last_report = report
        if do_validate and snap.snapshot_gate == "PASS" and snap.forward is not None:
            s_exp = expiry_spot.get(exp)
            straddle = (
                snap.components.atm_straddle_mid if snap.components else None
            )
            if s_exp is not None:
                val_items.append(
                    (report, snap.spot, s_exp, snap.T, straddle)
                )

    print(f"snapshots priced {n_snap} · history book {len(hist.book)}")
    if last_report is None:
        print("No mid-quoted snapshots to score.")
        return 1

    print()
    print(last_report.as_table())
    print()
    log = last_report.inputs
    print(
        f"inputs · lot={log.get('lot_size')} F={log.get('forward')} "
        f"carry={log.get('carry_pts')} T={log.get('T')} r={log.get('r')} "
        f"q={log.get('q')} gate={log.get('snapshot_gate')}"
    )

    if do_validate:
        outcomes, skipped = pb.outcomes_from_reports(val_items)
        # Point-in-time: outcomes_from_reports uses the report scored before
        # the same snap was the only new history point when record=True above;
        # each report was scored against prior history only.
        vr = pb.validate_outcomes(outcomes, n_skipped=skipped)
        print()
        print(vr.as_text())
        if not vr.claim_ok:
            print("Phase 5 surface stays CLI/research until claim_ok is true.")

    print()
    print(DISCLAIMER)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--root", default=str(DEFAULT_ROOT),
                    help="journal root (default: ../cubera-gex-cockpit-prod)")
    ap.add_argument("--symbol", default="NIFTY")
    ap.add_argument("--since", default="2026-11-30")
    ap.add_argument("--forecast-rv", type=float, default=None,
                    help="optional annualised RV for VRP / straddle EM "
                         "(never invented if omitted)")
    ap.add_argument("--validate", action="store_true",
                    help="run Phase 4 point-in-time validation on the walk")
    args = ap.parse_args(argv)
    return run(
        Path(args.root), args.symbol, args.since,
        args.forecast_rv, args.validate,
    )


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Read-only Workflow Engine efficiency, net-cost & mirror-placebo evaluator.

Evaluates recorded ``workflow_engine.db`` sessions (plus ``orderflow_tape.db`` for
filter ablation) across:
  1. Alert hygiene (volume/idx, actionable share, duplicates, stale:recovered parity)
  2. Gate & Flight-Plan conversion funnel
  3. Signal outcomes in bps and net pts after Indian round-trip costs
     (pulled from ``config.INDICES`` + ``config.WORKFLOW_INDEX_PARAMS``)
  4. Same-distance mirror placebo comparison (opposite-direction baseline)
  5. Blocked-filter ablation (``bo_blocked_charm_*``, ``init_block_*``) vs tape
  6. Honest Stage 5B sample-size gate (``n / 100`` signals)
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from workflow.models import EngineConfig, IndexSymbol  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


def _open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _cost_pts_for(symbol: str, cfg: EngineConfig) -> float:
    """Round-trip cost converted into futures points per lot from config."""
    key = config.index_key(symbol)
    spec = cfg.spec_for(IndexSymbol(key))
    return float(spec.roundtrip_cost_per_lot) / float(spec.lot_size)


def _lookup_fut_forward_pts(
    tape_conn: Optional[sqlite3.Connection],
    symbol: str,
    session_date: str,
    sig_ts_iso: str,
    horizon_sec: int,
) -> Optional[float]:
    """Read signed raw futures move (close[t+h] - close[t]) from orderflow_tape.db."""
    if tape_conn is None:
        return None
    try:
        dt = datetime.fromisoformat(sig_ts_iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        t0 = int(dt.timestamp())
        fut_key = f"{config.index_key(symbol)}-FUT"
        r0 = tape_conn.execute(
            """
            SELECT bar_ts, close FROM footprint_bars_5m
            WHERE instrument_key = ? AND session_date = ? AND bar_ts <= ?
            ORDER BY bar_ts DESC LIMIT 1
            """,
            (fut_key, session_date, t0),
        ).fetchone()
        if not r0:
            return None
        r1 = tape_conn.execute(
            """
            SELECT bar_ts, close FROM footprint_bars_5m
            WHERE instrument_key = ? AND session_date = ? AND bar_ts >= ?
            ORDER BY bar_ts ASC LIMIT 1
            """,
            (fut_key, session_date, int(r0["bar_ts"]) + horizon_sec),
        ).fetchone()
        if not r1:
            return None
        return float(r1["close"]) - float(r0["close"])
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description="Evaluate Workflow Engine efficiency read-only")
    ap.add_argument("--wf-db", type=Path, default=ROOT / "data" / "journal" / "workflow_engine.db")
    ap.add_argument("--tape-db", type=Path, default=ROOT / "data" / "journal" / "orderflow_tape.db")
    ap.add_argument("--target-signals", type=int, default=100, help="Stage 5B sample-size gate")
    args = ap.parse_args()

    if not args.wf_db.exists():
        print(f"ERROR: {args.wf_db} not found")
        sys.exit(1)

    cfg = EngineConfig()
    wf_conn = _open_ro(args.wf_db)
    tape_conn = _open_ro(args.tape_db) if args.tape_db.exists() else None

    try:
        dates = [
            r["d"]
            for r in wf_conn.execute(
                "SELECT DISTINCT substr(ts, 1, 10) AS d FROM workflow_notifications ORDER BY d"
            ).fetchall()
        ]
        print("=== 1. ALERT HYGIENE BY SESSION ===")
        print(f"{'Date':10s} {'Total':>6s} {'/Idx':>6s} {'SIG+ACT':>8s} {'Dups':>5s} {'Fut S:R':>9s} {'Opt S:R':>9s} {'FP v/i/t':>10s}")
        for d in dates:
            rows = wf_conn.execute(
                "SELECT ts, symbol, severity, dedupe_key FROM workflow_notifications WHERE ts LIKE ?",
                (f"{d}%",),
            ).fetchall()
            tot = len(rows)
            sig_act = sum(1 for r in rows if r["severity"] in ("SIGNAL", "ACTIONABLE"))
            dups = sum(
                v - 1
                for v in Counter((r["ts"][:19], r["symbol"], r["dedupe_key"]) for r in rows).values()
                if v > 1
            )
            fs = sum(1 for r in rows if r["dedupe_key"] == "futures_feed_stale")
            fr = sum(1 for r in rows if r["dedupe_key"] == "futures_feed_recovered")
            os_ = sum(1 for r in rows if r["dedupe_key"] == "options_feed_stale")
            or_ = sum(1 for r in rows if r["dedupe_key"] == "options_feed_recovered")
            fv = sum(1 for r in rows if str(r["dedupe_key"]).startswith("fp_val_"))
            fi = sum(1 for r in rows if str(r["dedupe_key"]).startswith("fp_inv_"))
            ft = sum(1 for r in rows if str(r["dedupe_key"]).startswith("fp_trg_"))
            print(
                f"{d:10s} {tot:6d} {tot/3:6.1f} {100*sig_act/max(1,tot):7.1f}% {dups:5d} "
                f"{fs:4d}:{fr:<4d} {os_:4d}:{or_:<4d} {fv:2d}/{fi:2d}/{ft:2d}"
            )

        print("\n=== 2. SIGNAL OUTCOMES (BPS & NET AFTER INDIAN COSTS vs MIRROR PLACEBO) ===")
        outcomes = [dict(r) for r in wf_conn.execute("SELECT * FROM workflow_signal_outcomes ORDER BY signal_ts").fetchall()]
        n_tot = len(outcomes)
        print(f"Total signals: {n_tot} / {args.target_signals} Stage 5B gate ({100*n_tot/max(1,args.target_signals):.1f}%)")
        by_key: Dict[str, List[dict]] = {}
        for r in outcomes:
            by_key.setdefault(r["dedupe_key"], []).append(r)

        for key, items in sorted(by_key.items()):
            print(f"\n  [{key}] (n={len(items)})")
            for label, col in (("+5m", "ret_5m"), ("+15m", "ret_15m"), ("+30m", "ret_30m"), ("EOD", "ret_eod")):
                valid = [x for x in items if x.get(col) is not None and float(x["entry_price"]) > 0]
                if not valid:
                    print(f"    {label:4s}: —")
                    continue
                gross_bps = [10000.0 * float(x[col]) / float(x["entry_price"]) for x in valid]
                net_bps = [
                    10000.0 * (float(x[col]) - _cost_pts_for(x["symbol"], cfg)) / float(x["entry_price"])
                    for x in valid
                ]
                mirror_bps = [
                    10000.0 * (-float(x[col]) - _cost_pts_for(x["symbol"], cfg)) / float(x["entry_price"])
                    for x in valid
                ]
                wr = sum(1 for v in gross_bps if v > 0) / len(gross_bps)
                print(
                    f"    {label:4s}: n={len(valid):2d}  WR={100*wr:5.1f}%  "
                    f"gross={sum(gross_bps)/len(gross_bps):+6.1f} bps  "
                    f"net={sum(net_bps)/len(net_bps):+6.1f} bps  "
                    f"mirror_net={sum(mirror_bps)/len(mirror_bps):+6.1f} bps"
                )

        print("\n=== 3. FILTER ABLATION (BLOCKED ALERTS -> +15m / +30m RAW FUTURES MOVE) ===")
        blocked_keys = ("bo_blocked_charm_up", "bo_blocked_charm_dn", "bo_blocked_charm", "init_block_PD_VAL", "init_block_PUT_WALL")
        placeholders = ",".join("?" for _ in blocked_keys)
        b_rows = wf_conn.execute(
            f"SELECT ts, symbol, dedupe_key FROM workflow_notifications WHERE dedupe_key IN ({placeholders}) ORDER BY ts",
            blocked_keys,
        ).fetchall()
        if not b_rows:
            print("  No blocked-filter alerts recorded yet.")
        else:
            groups: Dict[str, List[Tuple[Optional[float], Optional[float]]]] = {}
            for r in b_rows:
                s_date = str(r["ts"])[:10]
                m15 = _lookup_fut_forward_pts(tape_conn, r["symbol"], s_date, r["ts"], 900)
                m30 = _lookup_fut_forward_pts(tape_conn, r["symbol"], s_date, r["ts"], 1800)
                groups.setdefault(r["dedupe_key"], []).append((m15, m30))
            for k, vals in sorted(groups.items()):
                v15 = [a for a, _ in vals if a is not None]
                v30 = [b for _, b in vals if b is not None]
                a15 = f"{sum(v15)/len(v15):+.1f} pts (n={len(v15)})" if v15 else "—"
                a30 = f"{sum(v30)/len(v30):+.1f} pts (n={len(v30)})" if v30 else "—"
                print(f"  {k:24s} count={len(vals):3d} | raw +15m: {a15} | raw +30m: {a30}")

        n_trades = wf_conn.execute("SELECT COUNT(*) FROM workflow_trades").fetchone()[0]
        print(f"\n=== 4. LIVE RISK LEDGER ===")
        print(f"  Registered trades (workflow_trades): {n_trades}")
    finally:
        wf_conn.close()
        if tape_conn is not None:
            tape_conn.close()


if __name__ == "__main__":
    main()

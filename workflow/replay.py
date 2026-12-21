"""Read-only historical replay dry-run over recorded orderflow_tape.db sessions.

Strictly read-only (opens external SQLite with ``mode=ro&immutable=1``) and runs inside
a throwaway ``IntradayWorkflowEngine`` so live state & WAL DB are never mutated.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

from .engine import IntradayWorkflowEngine
from .footprint_metrics import (
    compute_flow_state_from_bars,
    compute_prior_day_vp_from_bars,
    enrich_footprint_bar,
)
from .models import (
    Candle,
    DepthTier,
    IndexSymbol,
    MarketSnapshot,
    OptionsContext,
    ProfileLevels,
)
from .notifications import to_ist_naive
from .tpo30_and_ib import analyze_tpo_30m, merge_tpo_into_profile

IST = timezone(timedelta(hours=5, minutes=30))


def _open_ro(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.resolve()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def list_replay_sessions(db_path: Path, symbol: str = "NIFTY") -> List[Dict[str, Any]]:
    key = config.index_key(symbol)
    fut_key = f"{key}-FUT"
    if not db_path.exists():
        return []
    with _open_ro(db_path) as conn:
        rows = conn.execute(
            """
            SELECT session_date, bin_pts, COUNT(*) AS bars
            FROM footprint_bars_5m
            WHERE instrument_key = ?
            GROUP BY session_date, bin_pts
            ORDER BY session_date DESC
            LIMIT 30
            """,
            (fut_key,),
        ).fetchall()
    return [{"session_date": r["session_date"], "bin_pts": float(r["bin_pts"]), "bars": int(r["bars"])} for r in rows]


def replay_session(
    db_path: Path,
    symbol: str = "NIFTY",
    session_date: Optional[str] = None,
    *,
    max_bars: int = 200,
) -> Dict[str, Any]:
    """Replay a recorded FUT session bar-by-bar strictly point-in-time (dry-run)."""
    key = config.index_key(symbol)
    sym = IndexSymbol(key)
    fut_key = f"{key}-FUT"
    if not db_path.exists():
        return {"error": f"DB not found: {db_path}", "bars_replayed": 0}

    with _open_ro(db_path) as conn:
        if not session_date:
            row = conn.execute(
                "SELECT session_date, bin_pts FROM footprint_bars_5m WHERE instrument_key = ? ORDER BY session_date DESC, bin_pts ASC LIMIT 1",
                (fut_key,),
            ).fetchone()
            if not row:
                return {"error": f"No footprint_bars_5m rows for {fut_key}", "bars_replayed": 0}
            session_date = str(row["session_date"])
            bin_pts = float(row["bin_pts"])
        else:
            row = conn.execute(
                "SELECT bin_pts FROM footprint_bars_5m WHERE instrument_key = ? AND session_date = ? ORDER BY bin_pts ASC LIMIT 1",
                (fut_key, session_date),
            ).fetchone()
            if not row:
                return {"error": f"No rows for {fut_key} on {session_date}", "bars_replayed": 0}
            bin_pts = float(row["bin_pts"])

        # Prior session strictly < session_date for point-in-time PD VAH/POC/VAL
        prev_day_row = conn.execute(
            """
            SELECT session_date FROM footprint_bars_5m
            WHERE instrument_key = ? AND session_date < ?
            GROUP BY session_date ORDER BY session_date DESC LIMIT 1
            """,
            (fut_key, session_date),
        ).fetchone()
        pd_bars: List[Candle] = []
        prev_date_str: Optional[str] = None
        if prev_day_row:
            prev_date_str = str(prev_day_row["session_date"])
            for r in conn.execute(
                """
                SELECT bar_ts, open, high, low, close, tot_vol
                FROM footprint_bars_5m
                WHERE instrument_key = ? AND session_date = ? AND bin_pts = ?
                ORDER BY bar_ts ASC
                """,
                (fut_key, prev_date_str, bin_pts),
            ).fetchall():
                pd_bars.append(
                    Candle(
                        timestamp=datetime.fromtimestamp(int(r["bar_ts"]), IST),
                        open=float(r["open"]),
                        high=float(r["high"]),
                        low=float(r["low"]),
                        close=float(r["close"]),
                        volume=float(r["tot_vol"]),
                        is_closed=True,
                    )
                )

        rows = conn.execute(
            """
            SELECT bar_ts, open, high, low, close, bar_poc, delta, tot_vol, cvd, cells_json
            FROM footprint_bars_5m
            WHERE instrument_key = ? AND session_date = ? AND bin_pts = ?
            ORDER BY bar_ts ASC
            LIMIT ?
            """,
            (fut_key, session_date, bin_pts, int(max_bars)),
        ).fetchall()

    pd_vah, pd_poc, pd_val = compute_prior_day_vp_from_bars(pd_bars, bin_pts)
    eng = IntradayWorkflowEngine()
    spec = eng.config.spec_for(sym)
    depth_tier = DepthTier.MBP_20 if spec.exchange.upper() == "NSE" else DepthTier.MBP_5

    seen_bars: List[Candle] = []
    seen_cvd: List[float] = []
    all_events = []

    for r in rows:
        bts = datetime.fromtimestamp(int(r["bar_ts"]) + 300, IST)
        bar = Candle(
            timestamp=datetime.fromtimestamp(int(r["bar_ts"]), IST),
            open=float(r["open"]),
            high=float(r["high"]),
            low=float(r["low"]),
            close=float(r["close"]),
            volume=float(r["tot_vol"]),
            is_closed=True,
        )
        seen_bars.append(bar)
        seen_cvd.append(float(r["cvd"]))

        fp = enrich_footprint_bar(
            timestamp=to_ist_naive(bar.timestamp),
            open_px=bar.open,
            high_px=bar.high,
            low_px=bar.low,
            close_px=bar.close,
            total_volume=float(r["tot_vol"]),
            bar_delta=float(r["delta"]),
            candle_poc=float(r["bar_poc"]),
            cells_raw=r["cells_json"],
            bin_pts=bin_pts,
            lot_size=spec.lot_size,
            is_closed=True,
        )
        prof = ProfileLevels(pd_vah=pd_vah, pd_poc=pd_poc, pd_val=pd_val)
        tpo_sum = analyze_tpo_30m(seen_bars, bin_pts=bin_pts, prior_vah=pd_vah, prior_val=pd_val)
        prof = merge_tpo_into_profile(prof, tpo_sum)

        flow = compute_flow_state_from_bars(seen_bars, seen_cvd)
        snap = MarketSnapshot(
            symbol=sym,
            timestamp=bts,
            spot_price=bar.close,          # Note: replay DB has FUT only (no historical option chain)
            futures_price=bar.close,
            futures_feed_age_sec=0.5,
            depth_tier=depth_tier,
            options=OptionsContext(is_stale=True, age_seconds=999.0),  # Fail-loud: no fake GEX in replay!
            profile=prof,
            flow=flow,
            latest_footprint=fp,
            recent_5m_bars=list(seen_bars[-60:]),
        )
        all_events.extend(eng.process_snapshot(snap))

    sev_counts = Counter(e.severity.value for e in all_events)
    cat_counts = Counter(e.category.value for e in all_events)
    st = eng.get_state(sym)
    final_prof = eng.build_state_payload(sym).get("profile") or {}
    return {
        "symbol": sym.value,
        "session_date": session_date,
        "prior_session_date": prev_date_str,
        "bin_pts": bin_pts,
        "bars_replayed": len(rows),
        "pd_levels": {"vah": pd_vah, "poc": pd_poc, "val": pd_val},
        "final_day_type": final_prof.get("day_type"),
        "ib15": [final_prof.get("ib15_low"), final_prof.get("ib15_high")],
        "ib60": [final_prof.get("ib60_low"), final_prof.get("ib60_high")],
        "last_deep_trade_pattern": st.last_deep_trade_pattern,
        "event_count": len(all_events),
        "by_severity": dict(sev_counts),
        "by_category": dict(cat_counts),
        "events": [e.to_dict() for e in all_events[:40]],
    }

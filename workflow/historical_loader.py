"""Authentic historical OHLCV loader from synced ``dhan_futures`` parquets & ``sentinel.db``.

Strictly uses REAL recorded OHLC bars — never fabricates opens, highs, or lows from
close-only CSVs. Builds completed ``(monthly, weekly, daily)`` bars for the Staircase
Radar, empirical median daily ranges, and prior-day profile / naked POC / EQH-EQL levels.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import config

from .models import Candle

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parents[1]


def _load_daily_from_dhan_parquets(symbol_key: str) -> Dict[str, Candle]:
    """Aggregate authentic 1m OHLCV parquets in ``data/journal/dhan_futures/<SYMBOL>/`` to daily."""
    out: Dict[str, Candle] = {}
    d = ROOT / "data" / "journal" / "dhan_futures" / symbol_key
    if not d.exists():
        return out
    try:
        import pandas as pd
        for fp in sorted(d.glob("*.parquet")):
            day_s = fp.stem
            if len(day_s) != 10:
                continue
            df = pd.read_parquet(fp, columns=["open", "high", "low", "close", "volume"])
            if df is None or df.empty:
                continue
            df = df.dropna(subset=["open", "high", "low", "close"])
            if df.empty:
                continue
            op = float(df["open"].iloc[0])
            hi = float(df["high"].max())
            lo = float(df["low"].min())
            cl = float(df["close"].iloc[-1])
            vol = float(df["volume"].fillna(0.0).sum())
            if hi < lo or op <= 0 or cl <= 0:
                continue
            out[day_s] = Candle(
                timestamp=datetime.fromisoformat(day_s + "T15:30:00"),
                open=op,
                high=hi,
                low=lo,
                close=cl,
                volume=vol,
                is_closed=True,
            )
    except Exception as exc:
        log.debug("dhan_futures parquet load skipped for %s: %s", symbol_key, exc)
    return out


def _load_daily_from_sentinel_db(symbol_key: str) -> Dict[str, Candle]:
    """Aggregate authentic ``sentinel_bars`` (``<SYMBOL>-FUT`` 5m/1m) to daily OHLCV."""
    out: Dict[str, Candle] = {}
    db = ROOT / "data" / "sentinel.db"
    if not db.exists():
        return out
    inst_id = f"{symbol_key}-FUT"
    try:
        conn = sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True, timeout=5)
        rows = conn.execute(
            """
            SELECT substr(start_ts, 1, 10) AS d, start_ts, open, high, low, close, volume_units
            FROM sentinel_bars
            WHERE instrument_id = ? AND timeframe = '5m'
            ORDER BY start_ts ASC
            """,
            (inst_id,),
        ).fetchall()
        conn.close()
        grouped: Dict[str, List[tuple]] = {}
        for r in rows:
            grouped.setdefault(str(r[0]), []).append(r)
        for day_s, grp in grouped.items():
            if len(grp) < 10:
                continue
            op = float(grp[0][2])
            hi = max(float(x[3]) for x in grp)
            lo = min(float(x[4]) for x in grp)
            cl = float(grp[-1][5])
            vol = sum(max(0.0, float(x[6] or 0.0)) for x in grp)
            if hi < lo or op <= 0 or cl <= 0:
                continue
            out[day_s] = Candle(
                timestamp=datetime.fromisoformat(day_s + "T15:30:00"),
                open=op,
                high=hi,
                low=lo,
                close=cl,
                volume=vol,
                is_closed=True,
            )
    except Exception as exc:
        log.debug("sentinel_db daily load skipped for %s: %s", symbol_key, exc)
    return out


def load_real_daily_bars(symbol_key: str) -> List[Candle]:
    """Merge real daily OHLCV bars (``dhan_futures`` preferred, ``sentinel.db`` fills gaps/SENSEX)."""
    key = config.index_key(symbol_key)
    by_day = _load_daily_from_sentinel_db(key)
    # Prefer dhan_futures 1m parquets where available (full 390-bar sessions)
    by_day.update(_load_daily_from_dhan_parquets(key))
    return [by_day[d] for d in sorted(by_day)]


def resample_completed_mtf(
    daily_bars: List[Candle],
    today_str: str,
) -> Tuple[List[Candle], List[Candle], List[Candle]]:
    """Build strictly completed ``(monthly, weekly, daily)`` bars prior to ``today_str``."""
    closed_daily = [b for b in daily_bars if b.timestamp.strftime("%Y-%m-%d") < today_str and b.is_closed]
    if not closed_daily:
        return [], [], []
    today_dt = datetime.fromisoformat(today_str).date()
    cur_week = today_dt.isocalendar()[:2]
    cur_month = (today_dt.year, today_dt.month)

    weeks: Dict[Tuple[int, int], List[Candle]] = {}
    months: Dict[Tuple[int, int], List[Candle]] = {}
    for b in closed_daily:
        d = b.timestamp.date()
        wk = d.isocalendar()[:2]
        mo = (d.year, d.month)
        if wk < cur_week:
            weeks.setdefault(wk, []).append(b)
        if mo < cur_month:
            months.setdefault(mo, []).append(b)

    def _agg(groups: Dict[Tuple[int, int], List[Candle]]) -> List[Candle]:
        out: List[Candle] = []
        for k in sorted(groups):
            grp = groups[k]
            out.append(
                Candle(
                    timestamp=grp[-1].timestamp,
                    open=grp[0].open,
                    high=max(c.high for c in grp),
                    low=min(c.low for c in grp),
                    close=grp[-1].close,
                    volume=sum(c.volume for c in grp),
                    is_closed=True,
                )
            )
        return out

    return _agg(months), _agg(weeks), closed_daily


def empirical_median_daily_range(symbol_key: str) -> Optional[float]:
    """Median high-low daily range from real recorded daily OHLCV bars."""
    bars = load_real_daily_bars(symbol_key)
    if len(bars) < 5:
        return None
    spans = sorted(b.high - b.low for b in bars if b.high > b.low)
    if not spans:
        return None
    mid = len(spans) // 2
    med = spans[mid] if len(spans) % 2 == 1 else 0.5 * (spans[mid - 1] + spans[mid])
    return round(med, 2)


def load_sentinel_5m_bars_for_day(symbol_key: str, session_date: str) -> Tuple[List[Candle], List[float], Optional[float]]:
    """Return ``(closed_5m_bars, cvd_series, oi_delta)`` from ``data/sentinel.db`` for fallback/prefill."""
    db = ROOT / "data" / "sentinel.db"
    if not db.exists():
        return [], [], None
    inst_id = f"{config.index_key(symbol_key)}-FUT"
    try:
        conn = sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True, timeout=5)
        rows = conn.execute(
            """
            SELECT start_ts, open, high, low, close, volume_units, cvd, oi
            FROM sentinel_bars
            WHERE instrument_id = ? AND timeframe = '5m' AND substr(start_ts, 1, 10) = ?
            ORDER BY start_ts ASC
            """,
            (inst_id, session_date),
        ).fetchall()
        conn.close()
        bars: List[Candle] = []
        cvd_s: List[float] = []
        ois: List[float] = []
        for r in rows:
            ts = datetime.fromisoformat(str(r[0]))
            bars.append(
                Candle(
                    timestamp=ts,
                    open=float(r[1]),
                    high=float(r[2]),
                    low=float(r[3]),
                    close=float(r[4]),
                    volume=max(0.0, float(r[5] or 0.0)),
                    is_closed=True,
                )
            )
            cvd_s.append(float(r[6] or 0.0))
            if r[7] is not None and float(r[7]) > 0:
                ois.append(float(r[7]))
        oi_delta = round(ois[-1] - ois[0], 2) if len(ois) >= 2 else None
        return bars, cvd_s, oi_delta
    except Exception:
        return [], [], None


def load_prior_session_context_from_sentinel(
    symbol_key: str,
    before_date: str,
    bin_pts: float,
) -> Dict[str, Optional[float] | List[float]]:
    """Compute real prior-day ``pd_vah, pd_poc, pd_val, pdh, pdl, naked_pocs`` from ``sentinel.db``."""
    out: Dict[str, Optional[float] | List[float]] = {
        "pd_vah": None, "pd_poc": None, "pd_val": None,
        "pdh": None, "pdl": None, "naked_pocs": [],
    }
    db = ROOT / "data" / "sentinel.db"
    if not db.exists():
        return out
    inst_id = f"{config.index_key(symbol_key)}-FUT"
    try:
        conn = sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True, timeout=5)
        days = [
            str(r[0]) for r in conn.execute(
                """
                SELECT DISTINCT substr(start_ts, 1, 10) AS d
                FROM sentinel_bars
                WHERE instrument_id = ? AND timeframe = '5m' AND substr(start_ts, 1, 10) < ?
                ORDER BY d DESC LIMIT 5
                """,
                (inst_id, before_date),
            ).fetchall()
        ]
        conn.close()
        if not days:
            return out
        from .footprint_metrics import compute_prior_day_vp_from_bars
        npocs: List[float] = []
        session_ranges: List[Tuple[float, float]] = []
        for idx, d in enumerate(days):
            bars, _, _ = load_sentinel_5m_bars_for_day(symbol_key, d)
            if len(bars) < 20:
                continue
            hi = max(b.high for b in bars)
            lo = min(b.low for b in bars)
            vah, poc, val = compute_prior_day_vp_from_bars(bars, bin_pts)
            if idx == 0:
                out["pd_vah"] = vah
                out["pd_poc"] = poc
                out["pd_val"] = val
                out["pdh"] = hi
                out["pdl"] = lo
            elif poc is not None:
                # Naked POC if no subsequent session traded through it
                visited = any(sl <= poc <= sh for sl, sh in session_ranges)
                if not visited:
                    npocs.append(poc)
            session_ranges.append((lo, hi))
        out["naked_pocs"] = npocs
    except Exception as exc:
        log.debug("prior sentinel context skipped for %s: %s", symbol_key, exc)
    return out

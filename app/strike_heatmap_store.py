"""SQLite WAL rolling store for Strike × Time intraday heatmap slices.

Writes happen in ``ingest`` (``app/live_fetcher.py``) on each valid live
snapshot publish during active market sessions; ``serve`` reads read-only
from SQLite WAL (with optional fallback to ``app/timeseries`` per-strike CSVs
when available).

Decision-support only. Never fabricates or mixes synthetic books.
"""

from __future__ import annotations

from contextlib import closing
import json
import logging
import math
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd

import config

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "journal" / "strike_heatmap.db"
RETAIN_DAYS = 5

_WRITE_LOCK = threading.RLock()
_INITIALIZED_PATHS: set[str] = set()


def _conn(readonly: bool = False) -> sqlite3.Connection:
    path = DB_PATH
    if not readonly:
        path.parent.mkdir(parents=True, exist_ok=True)
    if readonly:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10.0, check_same_thread=False)
        conn.execute("PRAGMA query_only=ON")
    else:
        conn = sqlite3.connect(str(path), timeout=15.0, check_same_thread=False)
        conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema() -> None:
    path_key = str(DB_PATH.resolve())
    if path_key in _INITIALIZED_PATHS and DB_PATH.exists():
        return
    with _WRITE_LOCK:
        if path_key in _INITIALIZED_PATHS and DB_PATH.exists():
            return
        with closing(_conn(readonly=False)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strike_heatmap_slices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    session_date TEXT NOT NULL,
                    ts_epoch INTEGER NOT NULL,
                    time_ist TEXT NOT NULL,
                    spot REAL NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    rows_json TEXT NOT NULL,
                    UNIQUE(symbol, session_date, time_ist)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_shm_sym_date_ts "
                "ON strike_heatmap_slices(symbol, session_date, ts_epoch DESC)"
            )
            conn.commit()
        _INITIALIZED_PATHS.add(path_key)


def record_dashboard_slice(dash: Any) -> bool:
    """Persist one per-strike slice from a valid live ``DashboardData`` bundle."""
    if dash is None or bool(getattr(dash, "is_degraded", False)):
        return False
    src = str(getattr(dash, "source", "") or "")
    if any(k in src.lower() for k in ("demo", "synthetic", "mock", "test")):
        return False

    from analytics.strike_heatmap import extract_strike_snapshot_cells, ist_from_dt

    fetched = getattr(dash, "fetched_at", None)
    ist_dt = ist_from_dt(fetched if isinstance(fetched, datetime) else None)
    if not config.is_market_open(ist_dt, include_fno_extended=True):
        return False

    rows = extract_strike_snapshot_cells(dash)
    if not rows:
        return False

    spot = 0.0
    for cand in (getattr(dash, "chain_spot", None), getattr(getattr(dash, "levels", None), "spot", None)):
        try:
            f = float(cand or 0.0)
            if math.isfinite(f) and f > 0:
                spot = f
                break
        except (TypeError, ValueError):
            continue
    if spot <= 0:
        return False

    sym = config.index_key(getattr(dash, "symbol", None))
    session_date = ist_dt.date().isoformat()
    time_ist = ist_dt.strftime("%H:%M")
    ts_epoch = int(ist_dt.timestamp())

    ensure_schema()
    payload_json = json.dumps(rows, separators=(",", ":"))
    cutoff_date = (ist_dt.date() - timedelta(days=RETAIN_DAYS)).isoformat()

    with _WRITE_LOCK:
        with closing(_conn(readonly=False)) as conn:
            conn.execute(
                """
                INSERT INTO strike_heatmap_slices
                    (symbol, session_date, ts_epoch, time_ist, spot, source, rows_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, session_date, time_ist) DO UPDATE SET
                    ts_epoch = excluded.ts_epoch,
                    spot = excluded.spot,
                    source = excluded.source,
                    rows_json = excluded.rows_json
                """,
                (sym, session_date, ts_epoch, time_ist, round(spot, 2), src[:48], payload_json),
            )
            conn.execute(
                "DELETE FROM strike_heatmap_slices WHERE session_date < ?",
                (cutoff_date,),
            )
            conn.commit()
    return True


def _latest_csv_day(sym: str, dirs: tuple[Path, ...]) -> tuple[str | None, Path | None]:
    """Find the most recent YYYY-MM-DD CSV across candidate strike journal directories."""
    best_day: str | None = None
    best_dir: Path | None = None
    for d in dirs:
        sym_dir = d / sym
        if not sym_dir.is_dir():
            continue
        for p in sym_dir.glob("*.csv"):
            day_str = p.stem
            if len(day_str) != 10:
                continue
            if best_day is None or day_str > best_day:
                best_day = day_str
                best_dir = d
    return best_day, best_dir


def _num_or_none(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _load_from_timeseries_csv(sym: str, session_date: str | None, limit: int) -> list[dict[str, Any]]:
    """Fallback reader for ``app/timeseries`` per-strike CSV logs if present."""
    try:
        from app.timeseries import (
            GAMMA_BLAST_DHAN_DIR,
            GAMMA_BLAST_DIR,
            OISTRIKES_DHAN_DIR,
            OISTRIKES_DIR,
            load_strikes_day,
        )
    except Exception:
        return []

    dirs = (OISTRIKES_DHAN_DIR, OISTRIKES_DIR, GAMMA_BLAST_DHAN_DIR, GAMMA_BLAST_DIR)
    df = None
    src_dir: Path | None = None

    if session_date:
        for d in dirs:
            cand = load_strikes_day(session_date, sym, directory=d)
            if cand is not None and not cand.empty:
                df = cand
                src_dir = d
                break
    else:
        latest_day, latest_dir = _latest_csv_day(sym, dirs)
        if latest_day and latest_dir is not None:
            cand = load_strikes_day(latest_day, sym, directory=latest_dir)
            if cand is not None and not cand.empty:
                df = cand
                src_dir = latest_dir

    if df is None or df.empty or "time_ist" not in df.columns:
        return []

    # Normalize shares → lots if a Dhan CSV holds share-denominated OI.
    lot = int(config.get_index(sym).lot_size)
    oi_div = 1.0
    if src_dir in (OISTRIKES_DHAN_DIR, GAMMA_BLAST_DHAN_DIR) and lot > 1:
        try:
            from app.expiry_desk import _infer_oi_unit
            if _infer_oi_unit(df, lot, source="dhan") == "shares":
                oi_div = float(lot)
        except Exception:
            pass

    slices: list[dict[str, Any]] = []
    grouped = list(df.groupby("time_ist", sort=True))[-max(1, int(limit)):]
    for time_ist, grp in grouped:
        spot_series = pd.to_numeric(grp["spot"], errors="coerce").dropna() if "spot" in grp.columns else pd.Series([], dtype=float)
        spot_series = spot_series[spot_series.map(math.isfinite)]
        spot = float(spot_series.iloc[0]) if not spot_series.empty else 0.0
        rows = []
        for rec in grp.to_dict("records"):
            # Note: STRIKE_FIELDS net_gex is call_gex + put_gex (both negative), NOT call-put balance.
            raw_gex = _num_or_none(rec.get("net_gex"))
            gross_gex = abs(raw_gex) if raw_gex is not None else None
            c_oi = _num_or_none(rec.get("call_oi"))
            p_oi = _num_or_none(rec.get("put_oi"))
            c_doi = _num_or_none(rec.get("call_doi"))
            p_doi = _num_or_none(rec.get("put_doi"))
            rows.append({
                "strike": _num_or_none(rec.get("strike")),
                "gross_gex": gross_gex,
                "call_oi": (c_oi / oi_div) if c_oi is not None else None,
                "put_oi": (p_oi / oi_div) if p_oi is not None else None,
                "call_doi": (c_doi / oi_div) if c_doi is not None else None,
                "put_doi": (p_doi / oi_div) if p_doi is not None else None,
                "call_iv": _num_or_none(rec.get("call_iv")),
                "put_iv": _num_or_none(rec.get("put_iv")),
            })
        slices.append({
            "time_ist": str(time_ist)[:5],
            "spot": spot,
            "csv_fallback": True,
            "rows": rows,
        })
    return slices


def load_time_slices(
    symbol: str,
    session_date: str | None = None,
    limit: int = 48,
) -> list[dict[str, Any]]:
    """Load ordered intraday per-strike slices for ``symbol`` (oldest → newest)."""
    sym = config.index_key(symbol)
    lim = max(1, min(180, int(limit)))

    if DB_PATH.exists():
        try:
            with closing(_conn(readonly=True)) as conn:
                target_day = session_date
                if not target_day:
                    row = conn.execute(
                        "SELECT session_date FROM strike_heatmap_slices "
                        "WHERE symbol = ? ORDER BY ts_epoch DESC LIMIT 1",
                        (sym,),
                    ).fetchone()
                    target_day = row["session_date"] if row else None
                if target_day:
                    db_rows = conn.execute(
                        """
                        SELECT time_ist, spot, source, rows_json
                        FROM strike_heatmap_slices
                        WHERE symbol = ? AND session_date = ?
                        ORDER BY ts_epoch DESC
                        LIMIT ?
                        """,
                        (sym, target_day, lim),
                    ).fetchall()
                    if db_rows:
                        out: list[dict[str, Any]] = []
                        for r in reversed(db_rows):
                            try:
                                parsed_rows = json.loads(r["rows_json"] or "[]")
                            except json.JSONDecodeError:
                                parsed_rows = []
                            out.append({
                                "time_ist": str(r["time_ist"])[:5],
                                "spot": float(r["spot"] or 0.0),
                                "source": r["source"],
                                "rows": parsed_rows,
                            })
                        return out
        except sqlite3.Error as exc:
            log.warning("strike_heatmap_store read failed for %s: %s", sym, exc)

    return _load_from_timeseries_csv(sym, session_date, lim)

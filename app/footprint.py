"""5-Minute Footprint Candles aggregator, SQLite WAL store, and raw-tick replay.

Builds Bid × Ask volume profiles inside each 5-minute candle for:
  * Near Futures (``NIFTY-FUT``, ``BANKNIFTY-FUT``, ``SENSEX-FUT``)
  * Active ATM CE / PE option legs (``NIFTY-25400-CE``, ``NIFTY-25400-PE``)

Aggressor classification uses ``app.big_money.classify_aggressor`` (Lee-Ready:
``ltp >= ask`` → buy/Ask vol, ``ltp <= bid`` → sell/Bid vol) with tick-rule
fallback when inside the spread or missing quote.

Also supports reconstructing historical 5m footprints from raw tick CSVs in
``data/journal/big_money_raw/<SYMBOL>/YYYY-MM-DD.csv``.
"""

from __future__ import annotations

import csv
import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))

ROOT = Path(__file__).resolve().parents[1]
_DB_PATH = ROOT / "data" / "journal" / "orderflow_tape.db"
_RAW_DIR = ROOT / "data" / "journal" / "big_money_raw"
_WRITE_LOCK = threading.RLock()
_MEM_LOCK = threading.RLock()
_SCHEMA_READY = False

RETAIN_DAYS = 10
_FUT_BINS = {"NIFTY": 5.0, "BANKNIFTY": 20.0, "SENSEX": 20.0}
_FLUSH_INTERVAL_S = 3.0
_LIVE_FRESH_S = 30.0

# In-memory live bars: (instrument_key, session_date, bin_pts) -> {bar_ts: bar_dict}
_BARS: dict[tuple[str, str, float], dict[int, dict[str, Any]]] = {}
_LAST_VOL: dict[str, int] = {}
_LAST_LTP: dict[str, float] = {}
_LAST_DIR: dict[str, int] = {}
_LAST_FLUSH: dict[tuple[str, str, float], float] = {}
_LAST_TICK_EP: dict[tuple[str, str, float], float] = {}


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_DB_PATH), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def ensure_schema() -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with _WRITE_LOCK:
        if _SCHEMA_READY:
            return
        with _conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS footprint_bars_5m (
                    instrument_key TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    session_date TEXT NOT NULL,
                    bar_ts INTEGER NOT NULL,
                    time_ist TEXT NOT NULL,
                    bin_pts REAL NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    bar_poc REAL NOT NULL,
                    delta INTEGER NOT NULL,
                    tot_vol INTEGER NOT NULL,
                    cvd INTEGER NOT NULL,
                    cells_json TEXT NOT NULL,
                    updated_ts TEXT NOT NULL,
                    PRIMARY KEY (instrument_key, session_date, bar_ts, bin_pts)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fp_sym_day "
                "ON footprint_bars_5m(instrument_key, session_date, bin_pts, bar_ts)"
            )
            conn.commit()
        _SCHEMA_READY = True


def default_bin_pts(symbol: str, instrument: str = "FUT") -> float:
    sym = config.index_key(symbol)
    inst = str(instrument or "FUT").upper().strip()
    if inst in ("FUT", "FUTURE", f"{sym}-FUT"):
        return float(_FUT_BINS.get(sym, 5.0))
    return 1.0


def _bin_price(ltp: float, bin_pts: float) -> float:
    bp = float(bin_pts)
    return round(round(float(ltp) / bp) * bp, 2)


def _bar_epoch_5m(epoch: float) -> int:
    return (int(epoch) // 300) * 300


def _ist_dt(epoch: float) -> datetime:
    return datetime.fromtimestamp(float(epoch), IST)


def _compute_imbalances(
    cells: dict[float, list[int]],
    bin_pts: float,
    lot_size: int,
) -> tuple[list[float], list[float]]:
    """Diagonal >=3x imbalances: Ask[p] >= 3*Bid[p - bp] and Bid[p] >= 3*Ask[p + bp]."""
    floor_qty = max(1, int(lot_size) * 3)
    buy_imb: list[float] = []
    sell_imb: list[float] = []
    bp = float(bin_pts)
    for px, (bid_v, ask_v) in cells.items():
        below = round(px - bp, 2)
        above = round(px + bp, 2)
        if below in cells:
            b_below = cells[below][0]
            if ask_v >= floor_qty and b_below > 0 and ask_v >= 3 * b_below:
                buy_imb.append(px)
        if above in cells:
            a_above = cells[above][1]
            if bid_v >= floor_qty and a_above > 0 and bid_v >= 3 * a_above:
                sell_imb.append(px)
    return sorted(buy_imb), sorted(sell_imb)


def _finalize_bar_metrics(
    bars_map: dict[int, dict[str, Any]],
    *,
    bin_pts: float,
    lot_size: int,
) -> list[dict[str, Any]]:
    """Recompute Bar POC, Bar Delta, Tot Vol, CVD, and 3x imbalances across session bars."""
    ordered = [bars_map[k] for k in sorted(bars_map.keys())]
    running_cvd = 0
    out: list[dict[str, Any]] = []
    for bar in ordered:
        raw_cells = bar["cells"]
        cells_f: dict[float, list[int]] = {
            round(float(p), 2): [int(v[0]), int(v[1])]
            for p, v in raw_cells.items()
        }
        poc_px = bar["close"]
        max_tot = -1
        tot_bid = 0
        tot_ask = 0
        for p, (bv, av) in sorted(cells_f.items()):
            tot_bid += bv
            tot_ask += av
            if (bv + av) > max_tot:
                max_tot = bv + av
                poc_px = p
        delta = tot_ask - tot_bid
        tot_vol = tot_bid + tot_ask
        running_cvd += delta
        buy_imb, sell_imb = _compute_imbalances(cells_f, bin_pts, lot_size)
        bar["bar_poc"] = float(poc_px)
        bar["delta"] = int(delta)
        bar["tot_vol"] = int(tot_vol)
        bar["cvd"] = int(running_cvd)
        out.append({
            "bar_ts": int(bar["bar_ts"]),
            "time": bar["time"],
            "open": round(float(bar["open"]), 2),
            "high": round(float(bar["high"]), 2),
            "low": round(float(bar["low"]), 2),
            "close": round(float(bar["close"]), 2),
            "bar_poc": round(float(poc_px), 2),
            "delta": int(delta),
            "tot_vol": int(tot_vol),
            "cvd": int(running_cvd),
            "cells": {f"{p:.2f}" if bin_pts < 1 else f"{p:g}": vals for p, vals in sorted(cells_f.items(), reverse=True)},
            "buy_imbalances": buy_imb,
            "sell_imbalances": sell_imb,
        })
    return out


def _persist_bars(
    instrument_key: str,
    symbol: str,
    session_date: str,
    bin_pts: float,
    bars_map: dict[int, dict[str, Any]],
    lot_size: int,
) -> None:
    if not bars_map:
        return
    finalized = _finalize_bar_metrics(bars_map, bin_pts=bin_pts, lot_size=lot_size)
    now_iso = datetime.now(IST).isoformat()
    rows = [
        (
            instrument_key,
            symbol,
            session_date,
            b["bar_ts"],
            b["time"],
            float(bin_pts),
            b["open"],
            b["high"],
            b["low"],
            b["close"],
            b["bar_poc"],
            b["delta"],
            b["tot_vol"],
            b["cvd"],
            json.dumps(b["cells"]),
            now_iso,
        )
        for b in finalized
    ]
    try:
        ensure_schema()
        with _WRITE_LOCK:
            with _conn() as conn:
                conn.executemany(
                    """
                    INSERT INTO footprint_bars_5m (
                        instrument_key, symbol, session_date, bar_ts, time_ist, bin_pts,
                        open, high, low, close, bar_poc, delta, tot_vol, cvd, cells_json, updated_ts
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(instrument_key, session_date, bar_ts, bin_pts) DO UPDATE SET
                        open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close,
                        bar_poc=excluded.bar_poc, delta=excluded.delta, tot_vol=excluded.tot_vol,
                        cvd=excluded.cvd, cells_json=excluded.cells_json, updated_ts=excluded.updated_ts
                    """,
                    rows,
                )
                conn.commit()
    except Exception:
        log.debug("footprint_bars_5m persist failed", exc_info=True)


def record_footprint_tick(
    instrument_key: str,
    symbol: str,
    *,
    ltp: float | None,
    ltq: int | None = None,
    volume: int | None = None,
    bid: float | None = None,
    ask: float | None = None,
    epoch: float | None = None,
    lot_size: int | None = None,
    bin_pts: float | None = None,
    persist: bool = True,
) -> dict[str, Any] | None:
    """Ingest one trade/Full tick into the active 5-minute footprint bar."""
    if ltp is None or float(ltp) <= 0:
        return None
    from app.big_money import classify_aggressor

    sym = config.index_key(symbol)
    lot = int(lot_size or config.get_index(sym).lot_size)
    px = float(ltp)
    bp = float(bin_pts or (default_bin_pts(sym, instrument_key)))
    ep = float(time.time() if epoch is None else epoch)
    dt = _ist_dt(ep)
    day = dt.strftime("%Y-%m-%d")
    bar_ts = _bar_epoch_5m(ep)
    time_ist = _ist_dt(bar_ts).strftime("%H:%M")

    with _MEM_LOCK:
        # Compute traded volume delta without double-counting unchanged cumulative volume
        if volume is not None and int(volume) >= 0:
            vol_i = int(volume)
            prev_v = _LAST_VOL.get(instrument_key)
            _LAST_VOL[instrument_key] = vol_i
            if prev_v is None:
                dvol = max(0, int(ltq or 0))
            elif vol_i >= prev_v:
                dvol = vol_i - prev_v
            else:
                dvol = max(0, int(ltq or 0))
        else:
            dvol = max(0, int(ltq or 0))

        prev_px = _LAST_LTP.get(instrument_key)
        if prev_px is not None:
            if px > prev_px:
                _LAST_DIR[instrument_key] = 1
            elif px < prev_px:
                _LAST_DIR[instrument_key] = -1
        _LAST_LTP[instrument_key] = px
        tick_dir = _LAST_DIR.get(instrument_key, 1)

        if dvol <= 0:
            return None

        aggr = classify_aggressor(px, bid, ask)
        if aggr is None:
            aggr = "buy" if tick_dir >= 0 else "sell"

        key = (instrument_key, day, bp)
        bars_map = _BARS.setdefault(key, {})
        rolled = bar_ts not in bars_map and bool(bars_map)
        bar = bars_map.get(bar_ts)
        if bar is None:
            bar = {
                "bar_ts": bar_ts,
                "time": time_ist,
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "cells": {},
            }
            bars_map[bar_ts] = bar
        else:
            bar["high"] = max(float(bar["high"]), px)
            bar["low"] = min(float(bar["low"]), px)
            bar["close"] = px

        bpx = _bin_price(px, bp)
        cell = bar["cells"].setdefault(bpx, [0, 0])
        if aggr == "buy":
            cell[1] += dvol
        else:
            cell[0] += dvol
        _LAST_TICK_EP[key] = max(float(_LAST_TICK_EP.get(key) or 0.0), float(ep))

        should_flush = persist and (rolled or (ep - _LAST_FLUSH.get(key, 0.0)) >= _FLUSH_INTERVAL_S)
        snapshot_bars = dict(bars_map) if should_flush else None
        if should_flush:
            _LAST_FLUSH[key] = ep

    if snapshot_bars is not None:
        _persist_bars(instrument_key, sym, day, bp, snapshot_bars, lot)

    return bar


def flush_footprint(instrument_key: str | None = None) -> None:
    """Force-flush in-memory footprint bars to SQLite."""
    items: list[tuple[tuple[str, str, float], dict[int, dict[str, Any]]]] = []
    with _MEM_LOCK:
        for k, bmap in _BARS.items():
            if instrument_key is None or k[0] == instrument_key:
                items.append((k, dict(bmap)))
    for (ikey, day, bp), bmap in items:
        sym = config.index_key(ikey.split("-")[0])
        _persist_bars(ikey, sym, day, bp, bmap, config.get_index(sym).lot_size)


def _parse_iso_epoch(ts_str: str | None) -> float | None:
    if not ts_str:
        return None
    try:
        dt = datetime.fromisoformat(str(ts_str))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return float(dt.timestamp())
    except Exception:
        return None


def _read_db_bars_with_ts(
    instrument_key: str,
    session_date: str,
    bin_pts: float,
    lot_size: int,
) -> tuple[list[dict[str, Any]], float | None]:
    try:
        ensure_schema()
        with _conn() as conn:
            rows = conn.execute(
                "SELECT * FROM footprint_bars_5m "
                "WHERE instrument_key=? AND session_date=? AND bin_pts=? "
                "ORDER BY bar_ts ASC",
                (instrument_key, session_date, float(bin_pts)),
            ).fetchall()
    except Exception:
        return [], None
    bars_map: dict[int, dict[str, Any]] = {}
    last_ep: float | None = None
    for r in rows:
        try:
            raw_cells = json.loads(r["cells_json"] or "{}")
        except json.JSONDecodeError:
            raw_cells = {}
        ep_row = _parse_iso_epoch(r["updated_ts"])
        if ep_row is not None and (last_ep is None or ep_row > last_ep):
            last_ep = ep_row
        bars_map[int(r["bar_ts"])] = {
            "bar_ts": int(r["bar_ts"]),
            "time": r["time_ist"],
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "cells": {round(float(k), 2): [int(v[0]), int(v[1])] for k, v in raw_cells.items()},
        }
    return (_finalize_bar_metrics(bars_map, bin_pts=bin_pts, lot_size=lot_size) if bars_map else []), last_ep


def _read_db_bars(
    instrument_key: str,
    session_date: str,
    bin_pts: float,
    lot_size: int,
) -> list[dict[str, Any]]:
    bars, _ = _read_db_bars_with_ts(instrument_key, session_date, bin_pts, lot_size)
    return bars


def _latest_db_session(
    instrument_key: str,
    bin_pts: float,
    *,
    before_day: str | None = None,
) -> str | None:
    """Most recent session_date in WAL for this key/bin, optionally strictly before ``before_day``."""
    try:
        ensure_schema()
        with _conn() as conn:
            if before_day:
                row = conn.execute(
                    "SELECT session_date FROM footprint_bars_5m "
                    "WHERE instrument_key=? AND bin_pts=? AND session_date<? "
                    "ORDER BY session_date DESC LIMIT 1",
                    (instrument_key, float(bin_pts), before_day),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT session_date FROM footprint_bars_5m "
                    "WHERE instrument_key=? AND bin_pts=? "
                    "ORDER BY session_date DESC LIMIT 1",
                    (instrument_key, float(bin_pts)),
                ).fetchone()
            return str(row[0]) if row and row[0] else None
    except Exception:
        return None


def _latest_raw_csv_day(symbol: str, *, before_day: str | None = None) -> str | None:
    """Newest ``YYYY-MM-DD.csv`` under big_money_raw for symbol, optionally before ``before_day``."""
    sym = config.index_key(symbol)
    folder = _RAW_DIR / sym
    if not folder.is_dir():
        return None
    days = sorted(
        (p.stem for p in folder.glob("????-??-??.csv") if len(p.stem) == 10),
        reverse=True,
    )
    for d in days:
        if before_day and d >= before_day:
            continue
        return d
    return None


def hydrate_from_big_money_raw(
    symbol: str,
    day: str,
    *,
    bin_pts: float | None = None,
) -> list[dict[str, Any]]:
    """Reconstruct 5m footprint bars from ``data/journal/big_money_raw/<SYM>/<DAY>.csv``."""
    from app.big_money import classify_aggressor

    sym = config.index_key(symbol)
    path = _RAW_DIR / sym / f"{day}.csv"
    if not path.is_file():
        return []
    bp = float(bin_pts or default_bin_pts(sym, "FUT"))
    lot = int(config.get_index(sym).lot_size)
    bars_map: dict[int, dict[str, Any]] = {}
    last_vol: int | None = None
    last_px: float | None = None
    tick_dir = 1

    try:
        with open(path, "r", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                roll = str(row.get("roll") or "near").lower()
                if roll not in ("near", ""):
                    continue
                try:
                    ep = float(row["epoch"])
                    px = float(row["ltp"])
                except (KeyError, TypeError, ValueError):
                    continue
                if px <= 0:
                    continue
                ltq = int(float(row.get("ltq") or 0))
                vol = int(float(row["volume"])) if row.get("volume") not in (None, "") else None
                bid = float(row["bid"]) if row.get("bid") not in (None, "") else None
                ask = float(row["ask"]) if row.get("ask") not in (None, "") else None

                if vol is not None:
                    dvol = (vol - last_vol) if (last_vol is not None and vol >= last_vol) else ltq
                    last_vol = vol
                else:
                    dvol = ltq
                if last_px is not None:
                    if px > last_px:
                        tick_dir = 1
                    elif px < last_px:
                        tick_dir = -1
                last_px = px
                if dvol <= 0:
                    continue
                aggr = classify_aggressor(px, bid, ask) or ("buy" if tick_dir >= 0 else "sell")
                bts = _bar_epoch_5m(ep)
                bar = bars_map.get(bts)
                if bar is None:
                    bar = {
                        "bar_ts": bts,
                        "time": _ist_dt(bts).strftime("%H:%M"),
                        "open": px,
                        "high": px,
                        "low": px,
                        "close": px,
                        "cells": {},
                    }
                    bars_map[bts] = bar
                else:
                    bar["high"] = max(bar["high"], px)
                    bar["low"] = min(bar["low"], px)
                    bar["close"] = px
                bpx = _bin_price(px, bp)
                cell = bar["cells"].setdefault(bpx, [0, 0])
                cell[1 if aggr == "buy" else 0] += dvol
    except Exception:
        log.debug("footprint raw replay failed for %s %s", sym, day, exc_info=True)
        return []
    return _finalize_bar_metrics(bars_map, bin_pts=bp, lot_size=lot) if bars_map else []


def latest_footprint_tip(
    symbol: str,
    instrument: str = "FUT",
    *,
    bin_pts: float | None = None,
    window: str | None = None,
) -> dict[str, Any] | None:
    """Latest active 5m footprint bar for 1s WS broadcasts."""
    from app.orderbook_tape import resolve_instrument

    sym = config.index_key(symbol)
    ikey, label, _ = resolve_instrument(sym, instrument, window=window)
    bp = float(bin_pts or default_bin_pts(sym, instrument))
    day = datetime.now(IST).strftime("%Y-%m-%d")
    lot = int(config.get_index(sym).lot_size)
    last_ep: float | None = None
    bars: list[dict[str, Any]] = []
    source = "live_ws"
    with _MEM_LOCK:
        bmap = _BARS.get((ikey, day, bp))
        if bmap:
            bars = _finalize_bar_metrics(dict(bmap), bin_pts=bp, lot_size=lot)
            last_ep = _LAST_TICK_EP.get((ikey, day, bp))
    if not bars:
        bars, last_ep = _read_db_bars_with_ts(ikey, day, bp, lot)
        if bars:
            source = "sqlite_wal"
    if not bars:
        return None
    now = time.time()
    age_s = max(0.0, round(now - float(last_ep), 1)) if last_ep is not None else None
    is_live = bool(age_s is not None and age_s <= _LIVE_FRESH_S)
    # Tips are always for today only — never broadcast a last-session prefill bar.
    return {
        "symbol": sym,
        "instrument": str(instrument).upper(),
        "instrument_key": ikey,
        "label": label,
        "bin_pts": bp,
        "session_date": day,
        "source": source,
        "prefill": False,
        "last_tick_epoch": int(last_ep) if last_ep is not None else None,
        "age_s": age_s,
        "is_live": is_live,
        "bar": bars[-1],
    }


def get_footprint_payload(
    symbol: str,
    *,
    instrument: str = "FUT",
    bin_pts: float | None = None,
    n_bars: int = 10,
    day: str | None = None,
    window: str | None = None,
) -> dict[str, Any]:
    """Full 5m Footprint payload for `/api/footprint-5m`.

    Cold start / off-hours: if the requested day is empty, fall back to the latest
    prior session in SQLite (then FUT raw CSV). Prefill is never marked live; WS tips
    stay today-only so the UI must replace (not merge) when realtime starts.
    """
    from app.orderbook_tape import get_atm_pair, resolve_instrument

    sym = config.index_key(symbol)
    lot = int(config.get_index(sym).lot_size)
    pair = get_atm_pair(sym, window=window)
    ikey, label, _ = resolve_instrument(sym, instrument, window=window)
    bp = float(bin_pts or default_bin_pts(sym, instrument))
    today = datetime.now(IST).strftime("%Y-%m-%d")
    explicit_day = day is not None
    day = day or today
    # Auto last-session fallback only when the caller asked for "current" (no explicit day).
    allow_prefill = not explicit_day

    bars: list[dict[str, Any]] = []
    source = "live_ws"
    last_ep: float | None = None
    prefill = False
    with _MEM_LOCK:
        bmap = _BARS.get((ikey, day, bp))
        if bmap:
            bars = _finalize_bar_metrics(dict(bmap), bin_pts=bp, lot_size=lot)
            last_ep = _LAST_TICK_EP.get((ikey, day, bp))

    if not bars:
        bars, last_ep = _read_db_bars_with_ts(ikey, day, bp, lot)
        if bars:
            source = "sqlite_wal"

    if not bars and str(instrument).upper() in ("FUT", "FUTURE", ikey):
        bars = hydrate_from_big_money_raw(sym, day, bin_pts=bp)
        if bars:
            source = "raw_csv_replay"
            last_ep = None

    # Last completed session fallback (HTTP paint only; tips never use this).
    if not bars and allow_prefill:
        prior = _latest_db_session(ikey, bp, before_day=today)
        if prior:
            bars, last_ep = _read_db_bars_with_ts(ikey, prior, bp, lot)
            if bars:
                day = prior
                source = "sqlite_wal"
                prefill = True
        if not bars and str(instrument).upper() in ("FUT", "FUTURE", ikey):
            csv_day = prior or _latest_raw_csv_day(sym, before_day=today)
            if csv_day:
                bars = hydrate_from_big_money_raw(sym, csv_day, bin_pts=bp)
                if bars:
                    day = csv_day
                    source = "raw_csv_replay"
                    last_ep = None
                    prefill = True

    now = time.time()
    age_s = max(0.0, round(now - float(last_ep), 1)) if last_ep is not None else None
    # Prefill / replay of a prior session is never Live.
    is_live = bool(
        not prefill
        and source != "raw_csv_replay"
        and bars
        and age_s is not None
        and age_s <= _LIVE_FRESH_S
    )

    visible = bars[-int(n_bars):] if bars else []
    return {
        "symbol": sym,
        "instrument": str(instrument or "FUT").upper(),
        "instrument_key": ikey,
        "label": label,
        "session_date": day,
        "bin_pts": bp,
        "lot_size": lot,
        "atm_ce_label": pair["ce_label"] if pair else "ATM CE",
        "atm_pe_label": pair["pe_label"] if pair else "ATM PE",
        "source": source,
        "prefill": prefill,
        "last_tick_epoch": int(last_ep) if last_ep is not None else None,
        "age_s": age_s,
        "is_live": is_live,
        "bars": visible,
        "note": "Dhan Full ticks (ltp vs bid/ask Lee-Ready). Gold box = Bar POC.",
    }


def prune_old_footprints(
    retain_days: int = RETAIN_DAYS,
    *,
    archive: bool = True,
    archive_root: Path | None = None,
) -> int:
    """Archive and drop 5m footprint candles older than ``retain_days`` trading dates."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            days = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT session_date FROM footprint_bars_5m ORDER BY session_date DESC"
                ).fetchall()
            ]
            drop = days[retain_days:]
            if not drop:
                return 0
            total_deleted = 0
            for day in drop:
                if archive:
                    from app.archive_manager import archive_query_by_date

                    archive_query_by_date(
                        conn,
                        category="footprint_5m",
                        table="footprint_bars_5m",
                        date_col="session_date",
                        where_sql="session_date = ?",
                        params=(day,),
                        archive_root=archive_root,
                    )
                cur = conn.execute(
                    "DELETE FROM footprint_bars_5m WHERE session_date = ?",
                    (day,),
                )
                conn.commit()
                total_deleted += cur.rowcount
            return total_deleted

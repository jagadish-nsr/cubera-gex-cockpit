"""Live Orderbook (20-level / 5-level DOM) rolling buffer & SQLite WAL persistence.

Collects 20-level depth (NSE Equity/F&O via ``data/dhan_depth20``) and 5-level
Full-packet depth + Lee-Ready ``LTQ`` trade prints (``app/ws_spot_feed``) for:
  * Near-month futures (``NIFTY-FUT``, ``BANKNIFTY-FUT``, ``SENSEX-FUT``)
  * Active ATM CE / PE option legs (``NIFTY-25400-CE``, ``NIFTY-25400-PE``, ...)

Writes happen in the ``ingest`` (or combined) process into ``data/journal/orderflow_tape.db``
(SQLite WAL); ``serve`` reads either the local memory ring or SQLite WAL so split-process
deployments have full parity without opening a second Dhan WebSocket.

Decision-support only — aggregated exchange order book, no participant IDs.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))

ROOT = Path(__file__).resolve().parents[1]
_DB_PATH = ROOT / "data" / "journal" / "orderflow_tape.db"
_WRITE_LOCK = threading.RLock()
_MEM_LOCK = threading.RLock()
_SCHEMA_READY = False

RETAIN_DAYS = 5
_RING_MAXLEN = 180
_SLICE_INTERVAL_S = 1.0
_DB_FLUSH_EVERY = 2
_MAX_PENDING_PRINTS = 24

# In-memory live rings keyed by instrument_key (e.g. "NIFTY-FUT", "NIFTY-25400-CE")
_RINGS: dict[str, deque[dict[str, Any]]] = {}
_LAST_SLICE_TS: dict[str, float] = {}
_PENDING_PRINTS: dict[str, list[dict[str, Any]]] = {}
_PENDING_DB_ROWS: list[tuple] = []
_LATEST_DOM: dict[str, dict[str, Any]] = {}
_LAST_TRADE_LTP: dict[str, tuple[float, int]] = {}  # instrument_key -> (ltp, epoch)
_ATM_PAIR: dict[tuple[str, str], dict[str, Any]] = {}  # (sym, expiry) -> {strike, ce_key, pe_key, ...}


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
                CREATE TABLE IF NOT EXISTS orderbook_depth_slices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    instrument_key TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    session_date TEXT NOT NULL,
                    ts_epoch INTEGER NOT NULL,
                    time_ist TEXT NOT NULL,
                    depth_levels INTEGER NOT NULL DEFAULT 5,
                    ltp REAL,
                    best_bid REAL,
                    best_ask REAL,
                    tot_buy_qty INTEGER,
                    tot_sell_qty INTEGER,
                    bids_json TEXT NOT NULL,
                    asks_json TEXT NOT NULL,
                    prints_json TEXT NOT NULL DEFAULT '[]'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ob_slices_key_ts "
                "ON orderbook_depth_slices(instrument_key, session_date, ts_epoch DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS orderbook_meta (
                    instrument_key TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    role TEXT NOT NULL,
                    strike REAL,
                    side TEXT,
                    expiry TEXT,
                    lot_size INTEGER NOT NULL,
                    tick_size REAL NOT NULL,
                    updated_ts TEXT NOT NULL
                )
                """
            )
            conn.commit()
        _SCHEMA_READY = True


def _ist_dt(epoch: float | None = None) -> datetime:
    t = float(time.time() if epoch is None else epoch)
    return datetime.fromtimestamp(t, IST)


def fut_instrument_key(symbol: str) -> str:
    return f"{config.index_key(symbol)}-FUT"


def opt_instrument_key(symbol: str, strike: float, side: str, expiry: str | None = None) -> str:
    base = f"{config.index_key(symbol)}-{int(round(float(strike)))}-{str(side).upper()}"
    return f"{base}-{expiry}" if expiry else base


def _short_expiry(expiry: str | None) -> str:
    if not expiry:
        return ""
    try:
        return datetime.fromisoformat(str(expiry)[:10]).strftime("%d %b")
    except ValueError:
        return str(expiry)


def last_trade_ltp(instrument_key: str) -> float | None:
    """Return the latest real trade LTP for ``instrument_key``, or None (never mid)."""
    with _MEM_LOCK:
        rec = _LAST_TRADE_LTP.get(instrument_key)
        return float(rec[0]) if rec else None


def last_trade_ltp_with_ts(instrument_key: str) -> tuple[float, int] | None:
    """Return ``(ltp, epoch_s)`` for the latest real trade LTP, or None.

    Checks ingest memory first; when empty (e.g. prod serve running with
    ``COCKPIT_INGEST_EXTERNAL=1``), queries the most recent SQLite WAL
    ``orderbook_depth_slices`` row with a **non-empty ``prints_json``** so carried-forward
    depth ticks never masquerade as fresh trades.
    """
    with _MEM_LOCK:
        rec = _LAST_TRADE_LTP.get(instrument_key)
        if rec:
            return (float(rec[0]), int(rec[1]))
    try:
        if not _DB_PATH.exists():
            return None
        with _conn() as conn:
            row = conn.execute(
                """
                SELECT ltp, ts_epoch, prints_json
                FROM orderbook_depth_slices
                WHERE instrument_key = ?
                  AND prints_json IS NOT NULL
                  AND prints_json != ''
                  AND prints_json != '[]'
                ORDER BY ts_epoch DESC, id DESC
                LIMIT 1
                """,
                (instrument_key,),
            ).fetchone()
        if not row:
            return None
        prints = json.loads(row["prints_json"])
        if not isinstance(prints, list) or not prints:
            return None
        last_p = prints[-1]
        if not isinstance(last_p, dict):
            return None
        px_raw = last_p.get("px") if last_p.get("px") is not None else (last_p.get("price") if last_p.get("price") is not None else row["ltp"])
        p_ts = last_p.get("ts_epoch")
        if p_ts is None:
            p_ts = last_p.get("ts")
        if p_ts is None:
            p_ts = last_p.get("t")
        if p_ts is None:
            p_ts = row["ts_epoch"]
        if px_raw is None or p_ts is None:
            return None
        ltp_val = float(px_raw)
        trade_ts = int(float(p_ts))
        if ltp_val > 0 and trade_ts > 0:
            return (ltp_val, trade_ts)
    except Exception:
        return None
    return None


def register_atm_pair(
    symbol: str,
    strike: float,
    expiry: str | None = None,
) -> dict[str, Any]:
    """Record the active ATM strike + expiry for ``symbol`` so UI / API resolve ATM_CE & ATM_PE."""
    sym = config.index_key(symbol)
    idx = config.get_index(sym)
    stk = int(round(float(strike)))
    exp_s = str(expiry or "")[:10]
    ce_key = opt_instrument_key(sym, stk, "CE", exp_s or None)
    pe_key = opt_instrument_key(sym, stk, "PE", exp_s or None)
    exp_tag = f" · {_short_expiry(exp_s)}" if exp_s else ""
    info = {
        "symbol": sym,
        "strike": float(stk),
        "expiry": exp_s or None,
        "ce_key": ce_key,
        "pe_key": pe_key,
        "ce_label": f"{stk} CE{exp_tag}",
        "pe_label": f"{stk} PE{exp_tag}",
        "lot_size": int(idx.lot_size),
    }
    with _MEM_LOCK:
        _ATM_PAIR[(sym, exp_s)] = info
    try:
        ensure_schema()
        now = _ist_dt().isoformat()
        with _WRITE_LOCK:
            with _conn() as conn:
                for role, key, side in (("ATM_CE", ce_key, "CE"), ("ATM_PE", pe_key, "PE")):
                    conn.execute(
                        """
                        INSERT INTO orderbook_meta (
                            instrument_key, symbol, role, strike, side, expiry,
                            lot_size, tick_size, updated_ts
                        ) VALUES (?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(instrument_key) DO UPDATE SET
                            role=excluded.role, expiry=excluded.expiry,
                            lot_size=excluded.lot_size, updated_ts=excluded.updated_ts
                        """,
                        (key, sym, role, float(stk), side, exp_s, int(idx.lot_size), 0.05, now),
                    )
                conn.commit()
    except Exception:
        log.debug("orderbook_meta ATM upsert failed for %s", sym, exc_info=True)
    return info


def get_atm_pair(symbol: str, *, window: str | None = None, expiry: str | None = None) -> dict[str, Any] | None:
    sym = config.index_key(symbol)
    target_exp = str(expiry or "")[:10]
    if not target_exp and window:
        try:
            from data.expiry import expiry_for_window
            target_exp = expiry_for_window(sym, window)
        except Exception:
            target_exp = ""
    with _MEM_LOCK:
        if target_exp and (sym, target_exp) in _ATM_PAIR:
            return dict(_ATM_PAIR[(sym, target_exp)])
        # If exact window expiry isn't cached yet, match any cached expiry if no window was specified
        if not target_exp:
            matches = [v for (s, _), v in _ATM_PAIR.items() if s == sym]
            if matches:
                return dict(matches[-1])
    try:
        ensure_schema()
        with _conn() as conn:
            if target_exp:
                rows = conn.execute(
                    "SELECT * FROM orderbook_meta WHERE symbol=? AND expiry=? AND role IN ('ATM_CE', 'ATM_PE') "
                    "ORDER BY updated_ts DESC LIMIT 2",
                    (sym, target_exp),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM orderbook_meta WHERE symbol=? AND role IN ('ATM_CE', 'ATM_PE') "
                    "ORDER BY updated_ts DESC LIMIT 2",
                    (sym,),
                ).fetchall()
        if not rows:
            return None
        ce = next((dict(r) for r in rows if r["side"] == "CE"), None)
        pe = next((dict(r) for r in rows if r["side"] == "PE"), None)
        ref = ce or pe
        if not ref:
            return None
        stk = int(round(float(ref["strike"])))
        exp_s = str(ref.get("expiry") or "")[:10]
        exp_tag = f" · {_short_expiry(exp_s)}" if exp_s else ""
        return {
            "symbol": sym,
            "strike": float(stk),
            "expiry": exp_s or None,
            "ce_key": (ce or {}).get("instrument_key") or opt_instrument_key(sym, stk, "CE", exp_s or None),
            "pe_key": (pe or {}).get("instrument_key") or opt_instrument_key(sym, stk, "PE", exp_s or None),
            "ce_label": f"{stk} CE{exp_tag}",
            "pe_label": f"{stk} PE{exp_tag}",
            "lot_size": int(ref.get("lot_size") or config.get_index(sym).lot_size),
        }
    except Exception:
        return None


def resolve_instrument(
    symbol: str,
    instrument: str = "FUT",
    *,
    window: str | None = None,
    expiry: str | None = None,
) -> tuple[str, str, float]:
    """Resolve ('FUT'|'ATM_CE'|'ATM_PE'|explicit key) -> (instrument_key, label, tick_size)."""
    sym = config.index_key(symbol)
    inst = str(instrument or "FUT").upper().strip()
    if inst in ("FUT", "FUTURE", fut_instrument_key(sym)):
        tick = 0.5 if sym == "NIFTY" else 1.0
        return fut_instrument_key(sym), f"{sym}-FUT", tick
    pair = get_atm_pair(sym, window=window, expiry=expiry)
    if inst in ("ATM_CE", "CE"):
        if pair:
            return pair["ce_key"], pair["ce_label"], 0.05
        return opt_instrument_key(sym, 0, "CE", expiry), "ATM CE", 0.05
    if inst in ("ATM_PE", "PE"):
        if pair:
            return pair["pe_key"], pair["pe_label"], 0.05
        return opt_instrument_key(sym, 0, "PE", expiry), "ATM PE", 0.05
    return inst, inst, 0.05


def record_trade_print(
    instrument_key: str,
    symbol: str,
    *,
    ltp: float | None,
    ltq: int | None,
    bid: float | None = None,
    ask: float | None = None,
    lot_size: int | None = None,
    epoch: float | None = None,
) -> None:
    """Attach an aggressor-classified LTQ print event to the upcoming depth slice."""
    if ltp is None or float(ltp) <= 0 or ltq is None or int(ltq) <= 0:
        return
    from app.big_money import classify_aggressor

    sym = config.index_key(symbol)
    lot = int(lot_size or config.get_index(sym).lot_size)
    qty = int(ltq)
    ts = int(time.time() if epoch is None else epoch)
    with _MEM_LOCK:
        _LAST_TRADE_LTP[instrument_key] = (round(float(ltp), 2), ts)
    # Persist every real print so serve-mode LTP age matches ingest memory.
    # Wall / iceberg readers still apply their own lot-size floors.
    aggr = classify_aggressor(float(ltp), bid, ask) or "mid"
    ev = {
        "px": round(float(ltp), 2),
        "qty": qty,
        "lots": round(qty / max(1, lot), 1),
        "aggr": aggr,
        "ts": ts,
    }
    with _MEM_LOCK:
        buf = _PENDING_PRINTS.setdefault(instrument_key, [])
        buf.append(ev)
        if len(buf) > _MAX_PENDING_PRINTS:
            del buf[:-_MAX_PENDING_PRINTS]


def _flush_db_rows(rows: list[tuple]) -> None:
    if not rows:
        return
    try:
        ensure_schema()
        with _WRITE_LOCK:
            with _conn() as conn:
                conn.executemany(
                    """
                    INSERT INTO orderbook_depth_slices (
                        instrument_key, symbol, session_date, ts_epoch, time_ist,
                        depth_levels, ltp, best_bid, best_ask, tot_buy_qty, tot_sell_qty,
                        bids_json, asks_json, prints_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    rows,
                )
                conn.commit()
    except Exception:
        log.debug("orderbook_tape db flush failed", exc_info=True)


def record_depth_tick(
    instrument_key: str,
    symbol: str,
    *,
    bids: list[dict[str, Any]] | None,
    asks: list[dict[str, Any]] | None,
    ltp: float | None = None,
    tot_buy_qty: int | None = None,
    tot_sell_qty: int | None = None,
    depth_levels: int | None = None,
    epoch: float | None = None,
    persist: bool = True,
) -> dict[str, Any] | None:
    """Update live DOM snapshot and sample a 1s Price × Time slice when interval elapses."""
    bids_clean = [
        {"px": round(float(b["px"]), 2), "qty": int(b["qty"]), "orders": int(b.get("orders") or 0)}
        for b in (bids or [])
        if b.get("px") and int(b.get("qty") or 0) > 0
    ]
    asks_clean = [
        {"px": round(float(a["px"]), 2), "qty": int(a["qty"]), "orders": int(a.get("orders") or 0)}
        for a in (asks or [])
        if a.get("px") and int(a.get("qty") or 0) > 0
    ]
    if not bids_clean and not asks_clean:
        return None

    sym = config.index_key(symbol)
    now_f = float(time.time() if epoch is None else epoch)
    dt = _ist_dt(now_f)
    best_bid = bids_clean[0]["px"] if bids_clean else None
    best_ask = asks_clean[0]["px"] if asks_clean else None
    sum_bid = sum(b["qty"] for b in bids_clean)
    sum_ask = sum(a["qty"] for a in asks_clean)
    t_buy = int(tot_buy_qty) if tot_buy_qty is not None else sum_bid
    t_sell = int(tot_sell_qty) if tot_sell_qty is not None else sum_ask
    levels_n = int(depth_levels or max(len(bids_clean), len(asks_clean)))

    to_flush: list[tuple] = []
    emitted_slice: dict[str, Any] | None = None
    with _MEM_LOCK:
        # Never invent LTP from (best_bid + best_ask) / 2: use real trade LTP or carried real trade LTP only.
        if ltp is not None and float(ltp) > 0:
            ltp_f: float | None = round(float(ltp), 2)
            ltp_src: str | None = "trade"
            _LAST_TRADE_LTP[instrument_key] = (ltp_f, int(now_f))
        elif instrument_key in _LAST_TRADE_LTP:
            ltp_f = float(_LAST_TRADE_LTP[instrument_key][0])
            ltp_src = "carried_trade"
        else:
            ltp_f = None
            ltp_src = None

        dom_snap = {
            "instrument_key": instrument_key,
            "symbol": sym,
            "ts_epoch": int(now_f),
            "time": dt.strftime("%H:%M:%S"),
            "depth_levels": levels_n,
            "ltp": ltp_f,
            "ltp_source": ltp_src,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "tot_buy_qty": t_buy,
            "tot_sell_qty": t_sell,
            "bids": bids_clean,
            "asks": asks_clean,
        }

        # Preserve higher depth tier (20L) if a 5L tick arrives right after on the same key
        prev_dom = _LATEST_DOM.get(instrument_key)
        if (
            prev_dom
            and int(prev_dom.get("depth_levels") or 0) > levels_n
            and (int(now_f) - int(prev_dom.get("ts_epoch") or 0)) <= 3
        ):
            # Merge fresh real trade LTP / tot_buy / tot_sell onto the richer 20L DOM without downgrading to 5L
            merged = dict(prev_dom)
            if ltp_f is not None:
                merged["ltp"] = ltp_f
                merged["ltp_source"] = ltp_src
            if tot_buy_qty is not None:
                merged["tot_buy_qty"] = t_buy
            if tot_sell_qty is not None:
                merged["tot_sell_qty"] = t_sell
            merged["ts_epoch"] = int(now_f)
            merged["time"] = dt.strftime("%H:%M:%S")
            _LATEST_DOM[instrument_key] = merged
            dom_snap = merged
        else:
            _LATEST_DOM[instrument_key] = dom_snap

        last_t = _LAST_SLICE_TS.get(instrument_key, 0.0)
        if (now_f - last_t) >= _SLICE_INTERVAL_S:
            _LAST_SLICE_TS[instrument_key] = now_f
            prints = list(_PENDING_PRINTS.pop(instrument_key, []))
            emitted_slice = {
                **dom_snap,
                "session_date": dt.strftime("%Y-%m-%d"),
                "prints": prints,
            }
            ring = _RINGS.setdefault(instrument_key, deque(maxlen=_RING_MAXLEN))
            ring.append(emitted_slice)
            if persist:
                _PENDING_DB_ROWS.append((
                    instrument_key,
                    sym,
                    dt.strftime("%Y-%m-%d"),
                    int(now_f),
                    dt.strftime("%H:%M:%S"),
                    int(dom_snap["depth_levels"]),
                    dom_snap["ltp"],
                    dom_snap["best_bid"],
                    dom_snap["best_ask"],
                    dom_snap["tot_buy_qty"],
                    dom_snap["tot_sell_qty"],
                    json.dumps(dom_snap["bids"]),
                    json.dumps(dom_snap["asks"]),
                    json.dumps(prints),
                ))
                if len(_PENDING_DB_ROWS) >= _DB_FLUSH_EVERY:
                    to_flush = list(_PENDING_DB_ROWS)
                    _PENDING_DB_ROWS.clear()

    if to_flush:
        _flush_db_rows(to_flush)
    return emitted_slice


def flush_pending() -> None:
    """Force-flush buffered depth slices to SQLite."""
    with _MEM_LOCK:
        rows = list(_PENDING_DB_ROWS)
        _PENDING_DB_ROWS.clear()
    if rows:
        _flush_db_rows(rows)


def _read_db_slices(instrument_key: str, *, limit: int = 90) -> list[dict[str, Any]]:
    try:
        ensure_schema()
        with _conn() as conn:
            rows = conn.execute(
                "SELECT * FROM orderbook_depth_slices WHERE instrument_key=? "
                "ORDER BY ts_epoch DESC, id DESC LIMIT ?",
                (instrument_key, int(limit)),
            ).fetchall()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for r in reversed(rows):
        try:
            bids = json.loads(r["bids_json"] or "[]")
            asks = json.loads(r["asks_json"] or "[]")
            prints = json.loads(r["prints_json"] or "[]")
        except json.JSONDecodeError:
            bids, asks, prints = [], [], []
        out.append({
            "instrument_key": r["instrument_key"],
            "symbol": r["symbol"],
            "session_date": r["session_date"],
            "ts_epoch": int(r["ts_epoch"]),
            "time": r["time_ist"],
            "depth_levels": int(r["depth_levels"] or 5),
            "ltp": r["ltp"],
            "best_bid": r["best_bid"],
            "best_ask": r["best_ask"],
            "tot_buy_qty": r["tot_buy_qty"],
            "tot_sell_qty": r["tot_sell_qty"],
            "bids": bids,
            "asks": asks,
            "prints": prints,
        })
    return out


def _session_date_of(ts_epoch: int | float | None, fallback: str | None = None) -> str | None:
    if ts_epoch is None or int(ts_epoch) <= 0:
        return fallback
    try:
        return _ist_dt(float(ts_epoch)).strftime("%Y-%m-%d")
    except Exception:
        return fallback


def latest_orderbook_tip(
    symbol: str,
    instrument: str = "FUT",
    *,
    window: str | None = None,
) -> dict[str, Any] | None:
    """Latest DOM + slice for 1s WS telemetry broadcasts (with explicit 15s freshness)."""
    key, label, tick_sz = resolve_instrument(symbol, instrument, window=window)
    base: dict[str, Any] | None = None
    from_mem = False
    with _MEM_LOCK:
        ring = _RINGS.get(key)
        dom = _LATEST_DOM.get(key)
        if ring:
            base = dict(ring[-1])
            from_mem = True
        elif dom:
            base = {"prints": [], **dom}
            from_mem = True
    if base is None:
        rows = _read_db_slices(key, limit=1)
        if rows:
            base = rows[-1]
    if base is None:
        return None
    now_s = int(time.time())
    ts_ep = int(base.get("ts_epoch") or 0)
    age_s = max(0, now_s - ts_ep) if ts_ep > 0 else None
    is_live = bool(ts_ep > 0 and age_s is not None and age_s <= 15)
    sess = base.get("session_date") or _session_date_of(ts_ep)
    source = "live_ws" if from_mem else "sqlite_wal"
    prefill = bool(not from_mem and not is_live)
    tip = {
        "instrument": str(instrument or "FUT").upper(),
        "instrument_key": key,
        "label": label,
        "tick_size": tick_sz,
        **base,
        "session_date": sess,
        "source": source,
        "prefill": prefill,
        "is_live": is_live,
        "age_s": age_s,
    }
    return tip


def get_heatmap_payload(
    symbol: str,
    *,
    instrument: str = "FUT",
    window: str | None = None,
    limit: int = 90,
) -> dict[str, Any]:
    """Full Orderbook Heatmap + Live DOM payload for `/api/orderbook-heatmap`.

    Memory miss falls back to WAL slices (any recent session). Prefill is never Live;
    the UI must replace slices when a live tip for a new session arrives.
    """
    sym = config.index_key(symbol)
    idx = config.get_index(sym)
    pair = get_atm_pair(sym, window=window)
    key, label, tick_sz = resolve_instrument(sym, instrument, window=window)

    slices: list[dict[str, Any]] = []
    dom: dict[str, Any] | None = None
    from_mem = False
    with _MEM_LOCK:
        ring = _RINGS.get(key)
        if ring:
            slices = [dict(s) for s in list(ring)[-int(limit):]]
            from_mem = True
        dom = dict(_LATEST_DOM[key]) if key in _LATEST_DOM else None
        if dom is not None:
            from_mem = True

    if not slices:
        slices = _read_db_slices(key, limit=int(limit))
        from_mem = False
    if dom is None and slices:
        dom = dict(slices[-1])

    now_s = int(time.time())
    ts_ep = int((dom or {}).get("ts_epoch") or 0)
    age_s = max(0, now_s - ts_ep) if ts_ep > 0 else None
    is_live = bool(dom and ts_ep > 0 and age_s is not None and age_s <= 15)
    depth_levels = int((dom or {}).get("depth_levels") or (slices[-1].get("depth_levels") if slices else 5) or 5)
    sess = None
    if slices:
        sess = slices[-1].get("session_date") or _session_date_of(slices[-1].get("ts_epoch"))
    elif dom:
        sess = dom.get("session_date") or _session_date_of(ts_ep)
    source = "live_ws" if from_mem else ("sqlite_wal" if slices else "none")
    prefill = bool(slices and not from_mem and not is_live)

    return {
        "symbol": sym,
        "instrument": str(instrument or "FUT").upper(),
        "instrument_key": key,
        "label": label,
        "window": window,
        "expiry": pair.get("expiry") if pair else None,
        "lot_size": int(idx.lot_size),
        "tick_size": tick_sz,
        "depth_levels": depth_levels,
        "session_date": sess,
        "source": source,
        "prefill": prefill,
        "is_live": is_live,
        "age_s": age_s,
        "atm_strike": pair["strike"] if pair else None,
        "atm_ce_label": pair["ce_label"] if pair else "ATM CE",
        "atm_pe_label": pair["pe_label"] if pair else "ATM PE",
        "slices": slices,
        "dom": dom,
        "note": (
            f"Dhan {'20-level' if depth_levels >= 20 else '5-level'} "
            f"{'live' if is_live else ('DB' if prefill else 'DOM')} · "
            "Aggregated exchange book (no participant IDs)."
        ),
    }


def prune_old_tape(retain_days: int = RETAIN_DAYS) -> int:
    """Drop orderbook slices older than ``retain_days`` trading dates."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            days = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT session_date FROM orderbook_depth_slices ORDER BY session_date DESC"
                ).fetchall()
            ]
            drop = days[retain_days:]
            if not drop:
                return 0
            qm = ",".join("?" * len(drop))
            cur = conn.execute(
                f"DELETE FROM orderbook_depth_slices WHERE session_date IN ({qm})",
                drop,
            )
            conn.commit()
            return cur.rowcount

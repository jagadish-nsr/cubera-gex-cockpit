"""Orderbook heatmap + footprint insights with persisted price levels.

Reads the shared ``orderflow_tape.db`` WAL (depth slices + 5m footprint bars)
for Nifty / Bank Nifty / Sensex near futures, derives positioning-map notes,
and upserts them so the cockpit can show durable levels — not just a live
canvas glance.

Decision-support only. Aggression / stack location is inventory context under
the same honesty rules as GEX: not a fade forecast, not dealer defense.
Open-session holes and thin Sensex-FUT coverage are surfaced explicitly.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config
from app.footprint import _finalize_bar_metrics, default_bin_pts, ensure_schema as ensure_fp_schema
from app.orderbook_tape import ensure_schema as ensure_ob_schema, fut_instrument_key

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))

ROOT = Path(__file__).resolve().parents[1]
_DB_PATH = ROOT / "data" / "journal" / "orderflow_tape.db"
_WRITE_LOCK = threading.RLock()
_SCHEMA_READY = False

RETAIN_DAYS = 10
_MIN_DEPTH_SLICES = 60
_MIN_DEPTH_USABLE = 500  # below this → thin heatmap (14-Dec Sensex-FUT ~312)
_MIN_FP_BARS = 6
_STACK_TOP_N = 5
_STACK_HIT_FRAC = 0.18
_IMB_BAR_HITS = 2
_DELTA_RATIO_FLOOR = 0.28
_MIN_DELTA_BAR_LOTS = 8  # ignore tiny-volume 100% delta bars on thin tape
_CROSS_TOL_BINS = 1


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
        ensure_ob_schema()
        ensure_fp_schema()
        with _conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS orderflow_insights (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    insight_key TEXT NOT NULL UNIQUE,
                    symbol TEXT NOT NULL,
                    instrument_key TEXT NOT NULL,
                    session_date TEXT NOT NULL,
                    insight_type TEXT NOT NULL,
                    side TEXT,
                    level REAL NOT NULL,
                    level_lo REAL,
                    level_hi REAL,
                    strength REAL NOT NULL DEFAULT 0,
                    bar_ts INTEGER,
                    time_ist TEXT,
                    time_first TEXT,
                    time_last TEXT,
                    summary TEXT NOT NULL,
                    evidence_json TEXT NOT NULL DEFAULT '{}',
                    first_seen_ts TEXT NOT NULL,
                    last_seen_ts TEXT NOT NULL
                )
                """
            )
            for col, decl in (("time_first", "TEXT"), ("time_last", "TEXT")):
                try:
                    conn.execute(f"ALTER TABLE orderflow_insights ADD COLUMN {col} {decl}")
                except sqlite3.OperationalError:
                    pass
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ofi_sym_day "
                "ON orderflow_insights(symbol, session_date, last_seen_ts DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ofi_level "
                "ON orderflow_insights(instrument_key, session_date, level)"
            )
            conn.commit()
        _SCHEMA_READY = True


def _ist_now() -> datetime:
    return datetime.now(IST)


def _session_date(day: str | None = None) -> str:
    if day:
        return str(day)[:10]
    return _ist_now().strftime("%Y-%m-%d")


def _round_level(px: float, step: float) -> float:
    s = float(step) if step > 0 else 1.0
    return round(round(float(px) / s) * s, 2)


def _load_footprint_bars(
    instrument_key: str,
    session_date: str,
    bin_pts: float,
    lot_size: int,
) -> list[dict[str, Any]]:
    ensure_fp_schema()
    try:
        with _conn() as conn:
            rows = conn.execute(
                "SELECT * FROM footprint_bars_5m "
                "WHERE instrument_key=? AND session_date=? AND bin_pts=? "
                "ORDER BY bar_ts ASC",
                (instrument_key, session_date, float(bin_pts)),
            ).fetchall()
    except Exception:
        log.debug("orderflow_insights footprint load failed", exc_info=True)
        return []
    bars_map: dict[int, dict[str, Any]] = {}
    for r in rows:
        try:
            raw_cells = json.loads(r["cells_json"] or "{}")
        except json.JSONDecodeError:
            raw_cells = {}
        bars_map[int(r["bar_ts"])] = {
            "bar_ts": int(r["bar_ts"]),
            "time": r["time_ist"],
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "cells": {round(float(k), 2): [int(v[0]), int(v[1])] for k, v in raw_cells.items()},
        }
    return _finalize_bar_metrics(bars_map, bin_pts=bin_pts, lot_size=lot_size) if bars_map else []


def _load_depth_slices(
    instrument_key: str,
    session_date: str,
    *,
    limit: int = 20000,
) -> list[dict[str, Any]]:
    ensure_ob_schema()
    try:
        with _conn() as conn:
            rows = conn.execute(
                "SELECT * FROM orderbook_depth_slices "
                "WHERE instrument_key=? AND session_date=? "
                "ORDER BY ts_epoch ASC, id ASC LIMIT ?",
                (instrument_key, session_date, int(limit)),
            ).fetchall()
    except Exception:
        log.debug("orderflow_insights depth load failed", exc_info=True)
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            bids = json.loads(r["bids_json"] or "[]")
            asks = json.loads(r["asks_json"] or "[]")
            prints = json.loads(r["prints_json"] or "[]")
        except json.JSONDecodeError:
            bids, asks, prints = [], [], []
        out.append({
            "ts_epoch": int(r["ts_epoch"]),
            "time": r["time_ist"],
            "ltp": r["ltp"],
            "best_bid": r["best_bid"],
            "best_ask": r["best_ask"],
            "tot_buy_qty": int(r["tot_buy_qty"] or 0),
            "tot_sell_qty": int(r["tot_sell_qty"] or 0),
            "bids": bids,
            "asks": asks,
            "prints": prints,
        })
    return out


_CASH_OPEN_HHMM = "09:15"


def _norm_time(t: str | None) -> str | None:
    if not t:
        return None
    s = str(t).strip()
    if not s:
        return None
    # Keep HH:MM for 5m bars; HH:MM:SS for depth — trim to HH:MM for chips.
    parts = s.split(":")
    if len(parts) >= 2:
        return f"{parts[0].zfill(2)}:{parts[1].zfill(2)}"
    return s


def _is_cash_hhmm(t: str | None) -> bool:
    nt = _norm_time(t)
    return bool(nt and nt >= _CASH_OPEN_HHMM)


def _occurred_at(row: dict[str, Any]) -> str:
    """Latest IST HH:MM this insight fired (evidence last hit, else time_last)."""
    ev = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    candidates = [
        row.get("time_last"),
        row.get("time_ist"),
        (ev or {}).get("last_time"),
        (ev or {}).get("to"),
    ]
    bar_times = (ev or {}).get("bar_times") or []
    if isinstance(bar_times, list) and bar_times:
        candidates.insert(0, bar_times[-1])
    for c in candidates:
        nt = _norm_time(c)
        if nt:
            return nt
    return ""


def _time_sort_key(row: dict[str, Any]) -> tuple:
    """Recent-first by last occurrence, then started-at, then strength."""
    t_occ = _occurred_at(row)
    t_first = _norm_time(row.get("time_first")) or t_occ
    # Prefer punctual/recent events over all-session stacks when last-hit ties.
    span = 0
    if t_occ and t_first:
        try:
            oh, om = (int(x) for x in t_occ.split(":"))
            fh, fm = (int(x) for x in t_first.split(":"))
            span = max(0, (oh * 60 + om) - (fh * 60 + fm))
        except (TypeError, ValueError):
            span = 0
    strength = float(row.get("strength") or 0)
    # reverse=True ⇒ larger occurred_at first; smaller span first via negative span
    return (t_occ, -span, t_first, strength)


def _sort_insights_chrono(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=_time_sort_key, reverse=True)


def _insight(
    *,
    symbol: str,
    instrument_key: str,
    session_date: str,
    insight_type: str,
    side: str | None,
    level: float,
    summary: str,
    strength: float,
    evidence: dict[str, Any],
    level_lo: float | None = None,
    level_hi: float | None = None,
    bar_ts: int | None = None,
    time_ist: str | None = None,
    time_first: str | None = None,
    time_last: str | None = None,
) -> dict[str, Any]:
    lvl = round(float(level), 2)
    t_first = _norm_time(time_first) or _norm_time(time_ist)
    t_last = _norm_time(time_last) or t_first
    t_show = t_last or t_first
    # Include occurrence time so same-level events (high-delta bars, imbalance streaks)
    # do not collide on UNIQUE(insight_key).
    if insight_type in ("FP_HIGH_DELTA_BAR", "HM_BOOK_IMBALANCE", "FP_CVD_DIVERGENCE") or (
        insight_type.startswith("CROSS_")
    ):
        stamp = str(bar_ts or t_first or t_last or "")
        key = (
            f"{session_date}|{instrument_key}|{insight_type}|"
            f"{side or '-'}|{lvl:.2f}|{stamp}"
        )
    else:
        key = (
            f"{session_date}|{instrument_key}|{insight_type}|"
            f"{side or '-'}|{lvl:.2f}"
        )
    row = {
        "insight_key": key,
        "symbol": symbol,
        "instrument_key": instrument_key,
        "session_date": session_date,
        "insight_type": insight_type,
        "side": side,
        "level": lvl,
        "level_lo": None if level_lo is None else round(float(level_lo), 2),
        "level_hi": None if level_hi is None else round(float(level_hi), 2),
        "strength": round(float(strength), 3),
        "bar_ts": bar_ts,
        "time_ist": t_show,
        "time_first": t_first,
        "time_last": t_last,
        "summary": summary,
        "evidence": evidence,
    }
    row["occurred_at"] = _occurred_at(row)
    return row


def _footprint_insights(
    symbol: str,
    instrument_key: str,
    session_date: str,
    bars: list[dict[str, Any]],
    bin_pts: float,
    lot_size: int,
) -> list[dict[str, Any]]:
    if len(bars) < 2:
        return []
    out: list[dict[str, Any]] = []
    min_delta_vol = max(1, int(lot_size) * _MIN_DELTA_BAR_LOTS)
    buy_hits: dict[float, list[str]] = {}
    sell_hits: dict[float, list[str]] = {}
    for b in bars:
        t = str(b.get("time") or "")
        for px in b.get("buy_imbalances") or []:
            buy_hits.setdefault(float(px), []).append(t)
        for px in b.get("sell_imbalances") or []:
            sell_hits.setdefault(float(px), []).append(t)

    for px, times in buy_hits.items():
        if len(times) < _IMB_BAR_HITS:
            continue
        out.append(_insight(
            symbol=symbol,
            instrument_key=instrument_key,
            session_date=session_date,
            insight_type="FP_BUY_IMBALANCE_STACK",
            side="buy",
            level=px,
            strength=min(1.0, len(times) / max(4, len(bars) * 0.25)),
            time_ist=times[-1],
            time_first=times[0],
            time_last=times[-1],
            summary=(
                f"Buy-side ≥3× footprint imbalance stacked at {px:g} "
                f"from {times[0]}–{times[-1]} across {len(times)} bars "
                f"(aggression map, not a fade)."
            ),
            evidence={"bar_times": times[-8:], "bin_pts": bin_pts, "hits": len(times)},
        ))
    for px, times in sell_hits.items():
        if len(times) < _IMB_BAR_HITS:
            continue
        out.append(_insight(
            symbol=symbol,
            instrument_key=instrument_key,
            session_date=session_date,
            insight_type="FP_SELL_IMBALANCE_STACK",
            side="sell",
            level=px,
            strength=min(1.0, len(times) / max(4, len(bars) * 0.25)),
            time_ist=times[-1],
            time_first=times[0],
            time_last=times[-1],
            summary=(
                f"Sell-side ≥3× footprint imbalance stacked at {px:g} "
                f"from {times[0]}–{times[-1]} across {len(times)} bars "
                f"(aggression map, not a fade)."
            ),
            evidence={"bar_times": times[-8:], "bin_pts": bin_pts, "hits": len(times)},
        ))

    # High |delta| bars → level = bar POC (skip tiny-volume noise)
    for b in bars:
        tot = int(b.get("tot_vol") or 0)
        delta = int(b.get("delta") or 0)
        if tot < min_delta_vol:
            continue
        ratio = delta / tot
        if abs(ratio) < _DELTA_RATIO_FLOOR:
            continue
        side = "buy" if delta > 0 else "sell"
        t_bar = str(b.get("time") or "")
        out.append(_insight(
            symbol=symbol,
            instrument_key=instrument_key,
            session_date=session_date,
            insight_type="FP_HIGH_DELTA_BAR",
            side=side,
            level=float(b["bar_poc"]),
            level_lo=float(b["low"]),
            level_hi=float(b["high"]),
            strength=min(1.0, abs(ratio)),
            bar_ts=int(b["bar_ts"]),
            time_ist=t_bar,
            time_first=t_bar,
            time_last=t_bar,
            summary=(
                f"High {abs(ratio):.0%} {side} bar-delta at {t_bar} · "
                f"POC {float(b['bar_poc']):g} (Δ {delta:+d} / vol {tot})."
            ),
            evidence={
                "delta": delta,
                "tot_vol": tot,
                "delta_ratio": round(ratio, 3),
                "close": b["close"],
            },
        ))

    # Session footprint volume POC (cell sum across bars)
    cell_vol: dict[float, int] = {}
    for b in bars:
        for px_s, vals in (b.get("cells") or {}).items():
            px = float(px_s)
            cell_vol[px] = cell_vol.get(px, 0) + int(vals[0]) + int(vals[1])
    if cell_vol:
        poc_px = max(cell_vol.items(), key=lambda kv: kv[1])[0]
        t0 = str(bars[0].get("time") or "")
        t1 = str(bars[-1].get("time") or "")
        out.append(_insight(
            symbol=symbol,
            instrument_key=instrument_key,
            session_date=session_date,
            insight_type="FP_SESSION_POC",
            side=None,
            level=poc_px,
            strength=1.0,
            time_ist=t1,
            time_first=t0,
            time_last=t1,
            summary=(
                f"Session footprint volume POC at {poc_px:g} "
                f"(cell-sum {t0}–{t1} across {len(bars)} 5m bars)."
            ),
            evidence={"cell_vol": int(cell_vol[poc_px]), "n_bars": len(bars)},
        ))

    # Simple CVD vs price divergence on last third of session bars
    if len(bars) >= 8:
        window = bars[-max(8, len(bars) // 3):]
        px_hi = max(float(b["high"]) for b in window)
        px_lo = min(float(b["low"]) for b in window)
        cvd_start = int(window[0]["cvd"])
        cvd_end = int(window[-1]["cvd"])
        last = window[-1]
        made_hh = float(last["high"]) >= px_hi - 1e-9
        made_ll = float(last["low"]) <= px_lo + 1e-9
        if made_hh and cvd_end < cvd_start:
            tw0 = str(window[0].get("time") or "")
            tw1 = str(last.get("time") or "")
            out.append(_insight(
                symbol=symbol,
                instrument_key=instrument_key,
                session_date=session_date,
                insight_type="FP_CVD_DIVERGENCE",
                side="sell",
                level=float(last["high"]),
                strength=min(1.0, abs(cvd_end - cvd_start) / max(1, abs(cvd_start) + 1)),
                bar_ts=int(last["bar_ts"]),
                time_ist=tw1,
                time_first=tw0,
                time_last=tw1,
                summary=(
                    f"Price near window high {float(last['high']):g} ({tw0}–{tw1}) while CVD drifted "
                    f"{cvd_start:+d}→{cvd_end:+d} (exhaustion candidate, not a short signal)."
                ),
                evidence={"cvd_start": cvd_start, "cvd_end": cvd_end, "window_bars": len(window)},
            ))
        elif made_ll and cvd_end > cvd_start:
            tw0 = str(window[0].get("time") or "")
            tw1 = str(last.get("time") or "")
            out.append(_insight(
                symbol=symbol,
                instrument_key=instrument_key,
                session_date=session_date,
                insight_type="FP_CVD_DIVERGENCE",
                side="buy",
                level=float(last["low"]),
                strength=min(1.0, abs(cvd_end - cvd_start) / max(1, abs(cvd_start) + 1)),
                bar_ts=int(last["bar_ts"]),
                time_ist=tw1,
                time_first=tw0,
                time_last=tw1,
                summary=(
                    f"Price near window low {float(last['low']):g} ({tw0}–{tw1}) while CVD drifted "
                    f"{cvd_start:+d}→{cvd_end:+d} (exhaustion candidate, not a long signal)."
                ),
                evidence={"cvd_start": cvd_start, "cvd_end": cvd_end, "window_bars": len(window)},
            ))
    return out


def _heatmap_insights(
    symbol: str,
    instrument_key: str,
    session_date: str,
    slices: list[dict[str, Any]],
    tick: float,
) -> list[dict[str, Any]]:
    if len(slices) < 10:
        return []
    out: list[dict[str, Any]] = []
    bid_hits: dict[float, list[tuple[str, int]]] = {}
    ask_hits: dict[float, list[tuple[str, int]]] = {}
    for sl in slices:
        t = str(sl.get("time") or "")
        for lvl in (sl.get("bids") or [])[:5]:
            try:
                px = _round_level(float(lvl.get("price") or lvl.get("px") or 0), tick)
                qty = int(lvl.get("qty") or lvl.get("quantity") or 0)
            except (TypeError, ValueError):
                continue
            if px <= 0 or qty <= 0:
                continue
            bid_hits.setdefault(px, []).append((t, qty))
        for lvl in (sl.get("asks") or [])[:5]:
            try:
                px = _round_level(float(lvl.get("price") or lvl.get("px") or 0), tick)
                qty = int(lvl.get("qty") or lvl.get("quantity") or 0)
            except (TypeError, ValueError):
                continue
            if px <= 0 or qty <= 0:
                continue
            ask_hits.setdefault(px, []).append((t, qty))

    need = max(8, int(len(slices) * _STACK_HIT_FRAC))

    def _top_stacks(hits: dict[float, list[tuple[str, int]]], side: str, itype: str) -> None:
        ranked = sorted(
            ((px, rows) for px, rows in hits.items() if len(rows) >= need),
            key=lambda kv: (len(kv[1]), sum(q for _, q in kv[1])),
            reverse=True,
        )[:_STACK_TOP_N]
        for px, rows in ranked:
            avg_qty = int(sum(q for _, q in rows) / max(1, len(rows)))
            out.append(_insight(
                symbol=symbol,
                instrument_key=instrument_key,
                session_date=session_date,
                insight_type=itype,
                side=side,
                level=px,
                strength=min(1.0, len(rows) / max(need * 2, 1)),
                time_ist=rows[-1][0],
                time_first=rows[0][0],
                time_last=rows[-1][0],
                summary=(
                    f"Persistent {side} book stack at {px:g} "
                    f"from {_norm_time(rows[0][0])}–{_norm_time(rows[-1][0])} "
                    f"({len(rows)} depth hits · avg qty {avg_qty}). "
                    "Resting liquidity map — NSE hedging unmeasured."
                ),
                evidence={
                    "hits": len(rows),
                    "avg_qty": avg_qty,
                    "first_time": rows[0][0],
                    "last_time": rows[-1][0],
                },
            ))

    _top_stacks(bid_hits, "buy", "HM_BID_STACK")
    _top_stacks(ask_hits, "sell", "HM_ASK_STACK")

    # Sustained tot_buy vs tot_sell imbalance windows → level at mid of window LTP
    streak_side: str | None = None
    streak_start = 0
    for i, sl in enumerate(slices + [{"tot_buy_qty": 0, "tot_sell_qty": 0}]):
        buy = int(sl.get("tot_buy_qty") or 0)
        sell = int(sl.get("tot_sell_qty") or 0)
        tot = buy + sell
        side = None
        if tot > 0:
            if buy >= 1.8 * max(1, sell):
                side = "buy"
            elif sell >= 1.8 * max(1, buy):
                side = "sell"
        if side != streak_side:
            if streak_side and (i - streak_start) >= 12:
                window = slices[streak_start:i]
                ltps = [float(x["ltp"]) for x in window if x.get("ltp")]
                if ltps:
                    mid = sum(ltps) / len(ltps)
                    t_from = str(window[0].get("time") or "")
                    t_to = str(window[-1].get("time") or "")
                    out.append(_insight(
                        symbol=symbol,
                        instrument_key=instrument_key,
                        session_date=session_date,
                        insight_type="HM_BOOK_IMBALANCE",
                        side=streak_side,
                        level=_round_level(mid, tick),
                        level_lo=min(ltps),
                        level_hi=max(ltps),
                        strength=min(1.0, (i - streak_start) / 60.0),
                        time_ist=t_to,
                        time_first=t_from,
                        time_last=t_to,
                        summary=(
                            f"Sustained {streak_side} total-book imbalance for "
                            f"{i - streak_start}s around {_round_level(mid, tick):g} "
                            f"({_norm_time(t_from)}–{_norm_time(t_to)})."
                        ),
                        evidence={
                            "seconds": i - streak_start,
                            "from": t_from,
                            "to": t_to,
                        },
                    ))
            streak_side = side
            streak_start = i
    return out


def _cross_insights(
    symbol: str,
    instrument_key: str,
    session_date: str,
    fp_insights: list[dict[str, Any]],
    hm_insights: list[dict[str, Any]],
    bin_pts: float,
) -> list[dict[str, Any]]:
    """Footprint aggression near a resting opposite-side stack → location only."""
    out: list[dict[str, Any]] = []
    bids = {float(i["level"]): i for i in hm_insights if i["insight_type"] == "HM_BID_STACK"}
    asks = {float(i["level"]): i for i in hm_insights if i["insight_type"] == "HM_ASK_STACK"}
    tol = float(bin_pts) * _CROSS_TOL_BINS

    for fi in fp_insights:
        if fi["insight_type"] not in ("FP_HIGH_DELTA_BAR", "FP_BUY_IMBALANCE_STACK", "FP_SELL_IMBALANCE_STACK"):
            continue
        lvl = float(fi["level"])
        if fi.get("side") == "sell":
            # Sell aggression into resting bids
            for bpx, bi in bids.items():
                if abs(bpx - lvl) <= tol:
                    t_a = fi.get("time_first") or bi.get("time_first")
                    t_b = fi.get("time_last") or fi.get("time_ist") or bi.get("time_last")
                    out.append(_insight(
                        symbol=symbol,
                        instrument_key=instrument_key,
                        session_date=session_date,
                        insight_type="CROSS_SELL_INTO_BID",
                        side="buy",
                        level=bpx,
                        level_lo=min(bpx, lvl),
                        level_hi=max(bpx, lvl),
                        strength=min(1.0, 0.5 * float(fi["strength"]) + 0.5 * float(bi["strength"])),
                        time_ist=t_b,
                        time_first=t_a,
                        time_last=t_b,
                        summary=(
                            f"Sell aggression near resting bid stack {bpx:g} "
                            f"around {_norm_time(t_b) or '—'} "
                            f"(footprint {fi['insight_type']} @ {lvl:g}). "
                            "Location map only — not absorption confirmation."
                        ),
                        evidence={
                            "footprint": fi["insight_type"],
                            "heatmap": "HM_BID_STACK",
                            "fp_level": lvl,
                            "hm_level": bpx,
                        },
                    ))
        elif fi.get("side") == "buy":
            for apx, ai in asks.items():
                if abs(apx - lvl) <= tol:
                    t_a = fi.get("time_first") or ai.get("time_first")
                    t_b = fi.get("time_last") or fi.get("time_ist") or ai.get("time_last")
                    out.append(_insight(
                        symbol=symbol,
                        instrument_key=instrument_key,
                        session_date=session_date,
                        insight_type="CROSS_BUY_INTO_ASK",
                        side="sell",
                        level=apx,
                        level_lo=min(apx, lvl),
                        level_hi=max(apx, lvl),
                        strength=min(1.0, 0.5 * float(fi["strength"]) + 0.5 * float(ai["strength"])),
                        time_ist=t_b,
                        time_first=t_a,
                        time_last=t_b,
                        summary=(
                            f"Buy aggression near resting ask stack {apx:g} "
                            f"around {_norm_time(t_b) or '—'} "
                            f"(footprint {fi['insight_type']} @ {lvl:g}). "
                            "Location map only — not absorption confirmation."
                        ),
                        evidence={
                            "footprint": fi["insight_type"],
                            "heatmap": "HM_ASK_STACK",
                            "fp_level": lvl,
                            "hm_level": apx,
                        },
                    ))
    return out


def _replace_session_insights(
    symbol: str,
    session_date: str,
    instrument_key: str,
    rows: list[dict[str, Any]],
) -> None:
    """Replace one session's insights so moved POC / dead stacks do not leave stale times."""
    now_iso = _ist_now().isoformat()
    ensure_schema()
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in rows:
        k = str(r.get("insight_key") or "")
        if not k or k in seen:
            continue
        seen.add(k)
        deduped.append(r)
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "DELETE FROM orderflow_insights "
                "WHERE symbol=? AND session_date=? AND instrument_key=?",
                (symbol, session_date, instrument_key),
            )
            for r in deduped:
                conn.execute(
                    """
                    INSERT INTO orderflow_insights (
                        insight_key, symbol, instrument_key, session_date,
                        insight_type, side, level, level_lo, level_hi, strength,
                        bar_ts, time_ist, time_first, time_last, summary, evidence_json,
                        first_seen_ts, last_seen_ts
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        r["insight_key"],
                        r["symbol"],
                        r["instrument_key"],
                        r["session_date"],
                        r["insight_type"],
                        r.get("side"),
                        float(r["level"]),
                        r.get("level_lo"),
                        r.get("level_hi"),
                        float(r["strength"]),
                        r.get("bar_ts"),
                        r.get("time_ist"),
                        r.get("time_first"),
                        r.get("time_last"),
                        r["summary"],
                        json.dumps(r.get("evidence") or {}),
                        now_iso,
                        now_iso,
                    ),
                )
            conn.commit()


def _read_persisted(
    symbol: str,
    session_date: str,
    instrument_key: str,
    *,
    limit: int = 40,
) -> list[dict[str, Any]]:
    ensure_schema()
    try:
        with _conn() as conn:
            rows = conn.execute(
                "SELECT * FROM orderflow_insights "
                "WHERE symbol=? AND session_date=? AND instrument_key=? "
                "ORDER BY COALESCE(time_last, time_ist, '') DESC, "
                "COALESCE(time_first, '') DESC, strength DESC LIMIT ?",
                (symbol, session_date, instrument_key, int(limit)),
            ).fetchall()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            evidence = json.loads(r["evidence_json"] or "{}")
        except json.JSONDecodeError:
            evidence = {}
        t_ist = r["time_ist"]
        try:
            t_first = r["time_first"]
            t_last = r["time_last"]
        except (KeyError, IndexError):
            t_first = evidence.get("first_time") or (
                (evidence.get("bar_times") or [None])[0]
            )
            t_last = evidence.get("last_time") or (
                (evidence.get("bar_times") or [None])[-1]
            ) or evidence.get("to")
        t_first = _norm_time(t_first) or _norm_time(t_ist)
        t_last = _norm_time(t_last) or t_first
        row_out = {
            "insight_key": r["insight_key"],
            "symbol": r["symbol"],
            "instrument_key": r["instrument_key"],
            "session_date": r["session_date"],
            "insight_type": r["insight_type"],
            "side": r["side"],
            "level": float(r["level"]),
            "level_lo": None if r["level_lo"] is None else float(r["level_lo"]),
            "level_hi": None if r["level_hi"] is None else float(r["level_hi"]),
            "strength": float(r["strength"] or 0),
            "bar_ts": r["bar_ts"],
            "time_ist": _norm_time(t_ist) or t_last,
            "time_first": t_first,
            "time_last": t_last,
            "summary": r["summary"],
            "evidence": evidence,
            "first_seen_ts": r["first_seen_ts"],
            "last_seen_ts": r["last_seen_ts"],
        }
        row_out["occurred_at"] = _occurred_at(row_out)
        out.append(row_out)
    return _sort_insights_chrono(out)


def _coverage(
    slices: list[dict[str, Any]],
    bars: list[dict[str, Any]],
) -> dict[str, Any]:
    first_depth = slices[0]["time"] if slices else None
    last_depth = slices[-1]["time"] if slices else None
    first_fp = bars[0]["time"] if bars else None
    last_fp = bars[-1]["time"] if bars else None
    thin = (
        len(slices) < _MIN_DEPTH_SLICES
        or len(slices) < _MIN_DEPTH_USABLE
        or len(bars) < _MIN_FP_BARS
    )
    open_gap = False
    if first_depth:
        try:
            hh, mm, *_ = str(first_depth).split(":")
            open_gap = (int(hh) * 60 + int(mm)) > (9 * 60 + 20)
        except (TypeError, ValueError):
            open_gap = False
    if len(slices) < _MIN_DEPTH_SLICES or len(bars) < _MIN_FP_BARS:
        note = "Thin OrderFlow coverage — treat levels as provisional."
    elif len(slices) < _MIN_DEPTH_USABLE:
        note = (
            f"Sparse FUT depth ({len(slices)} slices) — heatmap stacks weak; "
            "footprint levels may still be usable."
        )
    elif open_gap:
        note = "Depth started after open — early cash levels missing."
    else:
        note = "Coverage usable for session levels."
    return {
        "depth_slices": len(slices),
        "footprint_bars": len(bars),
        "first_depth_ist": first_depth,
        "last_depth_ist": last_depth,
        "first_footprint_ist": first_fp,
        "last_footprint_ist": last_fp,
        "thin": thin,
        "open_gap": open_gap,
        "note": note,
    }


def compute_and_persist_insights(
    symbol: str,
    *,
    day: str | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Compute FUT heatmap/footprint insights for one index and optionally upsert."""
    sym = config.index_key(symbol)
    session_date = _session_date(day)
    ikey = fut_instrument_key(sym)
    idx = config.get_index(sym)
    lot = int(idx.lot_size)
    bp = float(default_bin_pts(sym, "FUT"))
    tick = 0.5 if sym == "NIFTY" else 1.0

    bars_all = _load_footprint_bars(ikey, session_date, bp, lot)
    slices_all = _load_depth_slices(ikey, session_date)
    # Insights use cash-hours only so pre-open 09:05 ticks do not skew POC / first times.
    bars = [b for b in bars_all if _is_cash_hhmm(b.get("time"))]
    slices = [s for s in slices_all if _is_cash_hhmm(s.get("time"))]
    cov = _coverage(slices_all, bars_all)

    fp_rows = _footprint_insights(sym, ikey, session_date, bars, bp, lot)
    hm_rows = _heatmap_insights(sym, ikey, session_date, slices, tick)
    cross_rows = _cross_insights(sym, ikey, session_date, fp_rows, hm_rows, bp)
    # Prefer stacked imbalances / stacks / cross / POC over every high-delta bar flood
    high_delta = [r for r in fp_rows if r["insight_type"] == "FP_HIGH_DELTA_BAR"]
    high_delta.sort(key=lambda r: r["strength"], reverse=True)
    fp_core = [r for r in fp_rows if r["insight_type"] != "FP_HIGH_DELTA_BAR"] + high_delta[:6]
    all_rows = _sort_insights_chrono(fp_core + hm_rows + cross_rows)

    if persist:
        _replace_session_insights(sym, session_date, ikey, all_rows)

    stored = _read_persisted(sym, session_date, ikey) if persist else list(all_rows)
    # Chip strip follows recent-first order of unique levels
    levels: list[float] = []
    seen_lvl: set[float] = set()
    for row in stored:
        lvl = round(float(row["level"]), 2)
        if lvl in seen_lvl:
            continue
        seen_lvl.add(lvl)
        levels.append(lvl)
    return {
        "symbol": sym,
        "instrument": "FUT",
        "instrument_key": ikey,
        "session_date": session_date,
        "bin_pts": bp,
        "lot_size": lot,
        "coverage": cov,
        "levels": levels,
        "insights": stored,
        "counts": {
            "footprint": len(fp_core),
            "heatmap": len(hm_rows),
            "cross": len(cross_rows),
            "persisted": len(stored),
        },
        "disclaimer": (
            "Positioning map from aggregated exchange depth + Lee-Ready prints. "
            "Not a direction call; NSE hedging unmeasured; OI/depth lag."
        ),
        "generated_at": _ist_now().isoformat(),
        "ts_epoch": int(time.time()),
    }


def get_insights_payload(
    symbol: str | None = None,
    *,
    day: str | None = None,
    refresh: bool = True,
) -> dict[str, Any]:
    """Payload for ``/api/orderflow-insights``.

    Default: refresh+persist the requested symbol (or all three when symbol omitted).
    """
    ensure_schema()
    day_s = _session_date(day)
    if symbol:
        payload = compute_and_persist_insights(symbol, day=day_s, persist=refresh)
        return {
            "session_date": day_s,
            "symbols": [payload["symbol"]],
            "by_symbol": {payload["symbol"]: payload},
            "levels": payload["levels"],
            "insights": payload["insights"],
            "disclaimer": payload["disclaimer"],
            "generated_at": payload["generated_at"],
        }

    by_sym: dict[str, Any] = {}
    all_insights: list[dict[str, Any]] = []
    all_levels: list[float] = []
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        p = compute_and_persist_insights(sym, day=day_s, persist=refresh)
        by_sym[sym] = p
        all_insights.extend(p["insights"])
        all_levels.extend(p["levels"])
    all_insights = _sort_insights_chrono(all_insights)
    return {
        "session_date": day_s,
        "symbols": ["NIFTY", "BANKNIFTY", "SENSEX"],
        "by_symbol": by_sym,
        "levels": list(dict.fromkeys(all_levels)),
        "insights": all_insights[:60],
        "disclaimer": (
            "Positioning map from aggregated exchange depth + Lee-Ready prints. "
            "Not a direction call; NSE hedging unmeasured; OI/depth lag."
        ),
        "generated_at": _ist_now().isoformat(),
    }


def prune_old_insights(*, retain_days: int = RETAIN_DAYS) -> int:
    ensure_schema()
    cutoff = (_ist_now() - timedelta(days=int(retain_days))).strftime("%Y-%m-%d")
    with _WRITE_LOCK:
        with _conn() as conn:
            cur = conn.execute(
                "DELETE FROM orderflow_insights WHERE session_date < ?",
                (cutoff,),
            )
            conn.commit()
            return int(cur.rowcount or 0)

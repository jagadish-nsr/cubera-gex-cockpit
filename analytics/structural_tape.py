"""Load futures tape for volume-profile and supply/demand structural levels."""

from __future__ import annotations

from pathlib import Path


def _fut_dir() -> Path:
    from data.dhan import DHAN_FUT_DIR
    return DHAN_FUT_DIR


def available_futures_days(symbol: str) -> list[str]:
    folder = _fut_dir() / str(symbol).upper()
    if not folder.is_dir():
        return []
    return sorted(
        p.stem for p in folder.glob("*.parquet")
        if len(p.stem) == 10
    )


def prior_futures_day(symbol: str, today: str) -> str | None:
    days = [d for d in available_futures_days(symbol) if d < today]
    return days[-1] if days else None


def _sentinel_futures_day(symbol: str, day: str):
    """1-min futures OHLC+volume from the Sentinel store for ``{SYMBOL}-FUT``.

    Cash Sentinel bars (instrument ``NIFTY``) use tick-count volume — not for VP.
    """
    import pandas as pd
    from sentinel.storage.db import _get_read_conn

    iid = f"{str(symbol).upper()}-FUT"
    rows = _get_read_conn().execute(
        "SELECT start_ts, open, high, low, close, volume_units, oi FROM sentinel_bars "
        "WHERE instrument_id=? AND timeframe='1m' AND start_ts>=? AND start_ts<? "
        "ORDER BY start_ts",
        (iid, day, f"{day}\uffff"),
    ).fetchall()
    data = []
    for r in rows:
        hhmm = str(r[0])[11:16]
        if not ("09:15" <= hhmm <= "15:40"):
            continue
        vol = float(r[5] or 0)
        if vol <= 0:
            continue
        data.append({
            "time_ist": hhmm,
            "open": float(r[1]),
            "high": float(r[2]),
            "low": float(r[3]),
            "close": float(r[4]),
            "volume": vol,
            "oi": float(r[6] or 0),
        })
    if len(data) < 20:
        return None
    return pd.DataFrame(data)


def load_futures_bars(symbol: str, day: str):
    """OHLC+volume rows for one day, or None.

    Prefer the Dhan futures parquet; if today's file is missing (charts backfill
    stalled), fall back to the live Sentinel ``{SYMBOL}-FUT`` 1m tape.
    """
    try:
        from data.dhan import load_futures_intraday_day
        frame = load_futures_intraday_day(symbol.upper(), day)
    except Exception:
        frame = None
    if frame is not None and not getattr(frame, "empty", True):
        return frame
    try:
        return _sentinel_futures_day(symbol, day)
    except Exception:
        return None


def _shift_profile_to_cash(prof: dict | None, basis: float | None) -> dict | None:
    """Shift futures VP levels onto cash-spot basis when ``basis`` is valid."""
    if not prof:
        return None
    out = dict(prof)
    if basis is None:
        out["basis"] = None
        out["basis_adjusted"] = False
        return out
    b = float(basis)
    out["basis"] = round(b, 1)
    out["basis_adjusted"] = True
    for key in ("vpoc", "vah", "val", "hi", "lo"):
        if out.get(key) is not None:
            out[f"raw_{key}"] = round(float(out[key]), 1)
            out[key] = round(float(out[key]) - b, 1)
    for list_key in ("hvns", "lvns"):
        shifted_nodes = []
        for node in out.get(list_key) or []:
            item = dict(node)
            if item.get("price") is not None:
                item["raw_price"] = round(float(item["price"]), 1)
                item["price"] = round(float(item["price"]) - b, 1)
            shifted_nodes.append(item)
        out[list_key] = shifted_nodes
    return out


def _shift_zones_to_cash(zones: list[dict], basis: float | None) -> list[dict]:
    """Shift futures S/D zone boxes onto cash-spot basis when ``basis`` is valid."""
    if basis is None:
        return [dict(z, basis=None, basis_adjusted=False) for z in zones]
    b = float(basis)
    out = []
    for z in zones:
        item = dict(z)
        for key in ("lo", "hi", "mid"):
            if item.get(key) is not None:
                item[f"raw_{key}"] = round(float(item[key]), 1)
                item[key] = round(float(item[key]) - b, 1)
        item["basis"] = round(b, 1)
        item["basis_adjusted"] = True
        out.append(item)
    return out


def vp_and_zones_for(
    symbol: str,
    today: str,
    spot: float,
    *,
    strike_step: float = 50.0,
) -> dict:
    """Prior-session volume profile + supply/demand boxes; optional today session VP.

    Fail loud on basis: when futures bars exist but basis is rejected/unavailable,
    do **not** paint unadjusted futures VP / S/D as cash levels. Surface
    ``basis_status`` instead.
    """
    from analytics.level_ledger import day_basis_status
    from analytics.supply_demand import (
        detect_supply_demand,
        impulse_pts_for,
        zones_nearest_spot,
    )
    from analytics.volume_profile import bin_pts_for, profile_from_bars

    sym = symbol.upper()
    out = {
        "volume_profile": None,
        "session_vp": None,
        "session_vpoc": None,
        "supply_demand": [],
        "prior_day": None,
        "session_day": None,
        "prior_basis": None,
        "session_basis": None,
        "basis_status": "no_data",
        "basis_note": None,
    }

    prior = prior_futures_day(sym, today)
    impulse = impulse_pts_for(sym, strike_step)
    bp = bin_pts_for(sym, strike_step)
    status_rank = {"rejected": 3, "unavailable": 2, "no_data": 1, "ok": 0}

    if prior:
        out["prior_day"] = prior
        prior_bars = load_futures_bars(sym, prior)
        if prior_bars is not None:
            prior_basis, prior_st = day_basis_status(sym, prior)
            out["prior_basis"] = round(float(prior_basis), 1) if prior_basis is not None else None
            if status_rank.get(prior_st, 0) >= status_rank.get(out["basis_status"], 0):
                out["basis_status"] = prior_st
            if prior_st == "ok" and prior_basis is not None:
                raw_vp = profile_from_bars(
                    prior_bars,
                    symbol=sym,
                    bin_pts=bp,
                    strike_step=strike_step,
                    day=prior,
                )
                out["volume_profile"] = _shift_profile_to_cash(raw_vp, prior_basis)
                zones = detect_supply_demand(
                    prior_bars,
                    impulse_pts=impulse,
                    day=prior,
                )
                shifted_zones = _shift_zones_to_cash(zones, prior_basis)
                out["supply_demand"] = zones_nearest_spot(shifted_zones, spot, max_each=2)
            else:
                out["basis_note"] = (
                    f"Prior VP skipped — basis {prior_st} (not painting unadjusted futures as cash)."
                )

    session_bars = load_futures_bars(sym, today)
    if session_bars is not None and len(session_bars) >= 20:
        out["session_day"] = today
        sess_basis, sess_st = day_basis_status(sym, today)
        out["session_basis"] = round(float(sess_basis), 1) if sess_basis is not None else None
        if status_rank.get(sess_st, 0) >= status_rank.get(out["basis_status"], 0):
            out["basis_status"] = sess_st
        if sess_st == "ok" and sess_basis is not None:
            raw_sess_vp = profile_from_bars(
                session_bars,
                symbol=sym,
                bin_pts=bp,
                strike_step=strike_step,
                day=today,
            )
            sess_vp = _shift_profile_to_cash(raw_sess_vp, sess_basis)
            out["session_vp"] = sess_vp
            if sess_vp and sess_vp.get("vpoc"):
                out["session_vpoc"] = {
                    "price": sess_vp["vpoc"],
                    "raw_price": sess_vp.get("raw_vpoc"),
                    "basis": sess_vp.get("basis"),
                    "basis_adjusted": sess_vp.get("basis_adjusted", False),
                    "day": today,
                    "n_bars": sess_vp.get("n_bars"),
                    "total_volume": sess_vp.get("total_volume"),
                }
        else:
            note = f"Session VP skipped — basis {sess_st}."
            out["basis_note"] = (out.get("basis_note") + " " + note).strip() if out.get("basis_note") else note
    return out

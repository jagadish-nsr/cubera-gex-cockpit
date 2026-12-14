"""Pure Strike Heatmap builders for Cubera GEX Cockpit.

Supports two complementary 2D views over the ``short_call_short_put`` book:
  1. ``expiry`` — Strike × Expiry term-structure surface computed directly from
     ``DashboardData.contracts`` (with parity-implied carry and BS recomputed greeks).
  2. ``time``   — Strike × Time intraday flow map built from stored per-strike
     snapshots (``app/strike_heatmap_store`` or ``app/timeseries``).

Decision-support only. Never fabricates missing cells or second sign models.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
import math
from typing import Any

import numpy as np
import pandas as pd

import config
from gex import core
from gex.bs import bs_delta, bs_gamma
from gex.weighting import expiry_weights

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
VALID_MODES = ("expiry", "time")
VALID_METRICS = ("net_gex", "gross_gex", "net_dex", "net_oi", "net_doi", "iv")

_METRIC_META = {
    "net_gex": {
        "label": "Call−Put GEX",
        "unit": "inr",
        "scale": "diverging",
        "lo_label": "Put-heavy (−)",
        "hi_label": "Call-heavy (+)",
    },
    "gross_gex": {
        "label": "Gross |GEX|",
        "unit": "inr",
        "scale": "sequential",
        "lo_label": "Low |GEX|",
        "hi_label": "Peak |GEX|",
    },
    "net_dex": {
        "label": "Net DEX (Inventory)",
        "unit": "inr",
        "scale": "diverging",
        "lo_label": "Short-δ (−)",
        "hi_label": "Long-δ (+)",
    },
    "net_oi": {
        "label": "Call−Put OI",
        "unit": "lots",
        "scale": "diverging",
        "lo_label": "Put OI (−)",
        "hi_label": "Call OI (+)",
    },
    "net_doi": {
        "label": "Call−Put ΔOI",
        "unit": "lots",
        "scale": "diverging",
        "lo_label": "Put ΔOI (−)",
        "hi_label": "Call ΔOI (+)",
    },
    "iv": {
        "label": "Implied Vol (%)",
        "unit": "pct",
        "scale": "sequential",
        "lo_label": "Low IV",
        "hi_label": "High IV",
    },
}


def normalize_mode(mode: str | None) -> str:
    m = str(mode or "expiry").strip().lower()
    return m if m in VALID_MODES else "expiry"


def normalize_metric(metric: str | None) -> str:
    m = str(metric or "net_gex").strip().lower()
    return m if m in VALID_METRICS else "net_gex"


def _finite(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _round_opt(val: float | None, nd: int = 2) -> float | None:
    if val is None or not math.isfinite(float(val)):
        return None
    return round(float(val), nd)


def ist_from_dt(dt: datetime | None) -> datetime:
    """Convert a naive-UTC or aware datetime into aware IST."""
    if dt is None:
        return datetime.now(IST)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).astimezone(IST)
    return dt.astimezone(IST)


def _book_spot(dash: Any) -> float:
    """Resolve the chain spot at which contracts/Greeks were computed."""
    if dash is None:
        return 0.0
    chain = _finite(getattr(dash, "chain_spot", None))
    if chain and chain > 0:
        return chain
    levels = getattr(dash, "levels", None)
    return _finite(getattr(levels, "spot", None)) or 0.0


def _strike_grid(spot: float, step: float, band_steps: int) -> list[float]:
    """Uniform descending strike grid centered on spot (high strike at row 0)."""
    if spot <= 0 or step <= 0:
        return []
    n = max(3, min(20, int(band_steps)))
    center = round(float(spot) / float(step)) * float(step)
    return [float(center + off * float(step)) for off in range(n, -n - 1, -1)]


def walls_from_dash(dash: Any = None, walls: dict[str, Any] | None = None) -> dict[str, float | None]:
    """Extract canonical wall/magnet/flip markers, hiding walls when near book expired."""
    if walls is not None:
        return {
            "call_wall": _finite(walls.get("call_wall")),
            "put_wall": _finite(walls.get("put_wall")),
            "magnet": _finite(walls.get("magnet")),
            "flip": _finite(walls.get("flip")),
        }
    levels = getattr(dash, "levels", None) if dash is not None else None
    if levels is None:
        return {"call_wall": None, "put_wall": None, "magnet": None, "flip": None}
    expired = bool(getattr(levels, "near_book_expired", False))
    return {
        "call_wall": None if expired else _finite(getattr(levels, "call_wall", None)),
        "put_wall": None if expired else _finite(getattr(levels, "put_wall", None)),
        "magnet": None if expired else _finite(getattr(levels, "magnet", None)),
        "flip": _finite(getattr(levels, "flip", None)),
    }


def _expiry_label(exp_val: Any, ref_date: date | None = None) -> str:
    try:
        if isinstance(exp_val, datetime):
            d = exp_val.date()
        elif isinstance(exp_val, date):
            d = exp_val
        else:
            d = date.fromisoformat(str(exp_val)[:10])
        base = d.strftime("%d %b")
        if ref_date is not None and (d - ref_date).days == 0:
            return f"0DTE · {base}"
        return base
    except Exception:
        return str(exp_val)


def _prepare_contracts_with_greeks(
    contracts: pd.DataFrame,
    spot: float,
    parity_fits: dict | None = None,
    expiry_weighting: str | None = None,
) -> pd.DataFrame:
    """Compute parity carry, missing IVs, BS gamma/delta, and expiry weights on valid contracts."""
    if contracts is None or contracts.empty or spot <= 0:
        return pd.DataFrame()
    df = contracts.copy()
    df["strike"] = pd.to_numeric(df["strike"], errors="coerce")
    df["oi"] = pd.to_numeric(df["oi"], errors="coerce").fillna(0.0)
    df["iv"] = pd.to_numeric(df["iv"], errors="coerce")
    df["T"] = pd.to_numeric(df["T"], errors="coerce")
    df["type"] = df["type"].astype(str).str.upper().str.strip()
    df = df[
        df["type"].isin(["C", "P"])
        & df["strike"].notna() & np.isfinite(df["strike"]) & (df["strike"] > 0)
        & df["T"].notna() & np.isfinite(df["T"]) & (df["T"] > 0)
    ].copy()
    if df.empty:
        return df

    # Populate parity-implied carry BEFORE missing-IV inversion so F = S * exp(r*T) matches levels.py.
    df["r"] = 0.0
    df["q"] = 0.0
    if isinstance(parity_fits, dict):
        for exp, fit in parity_fits.items():
            if getattr(fit, "flagged", True) or not getattr(fit, "forward", None):
                continue
            mask = df["expiry"] == exp
            if mask.any():
                T_s = df.loc[mask, "T"].clip(lower=1e-6)
                df.loc[mask, "r"] = np.log(float(fit.forward) / float(spot)) / T_s

    df["iv_fill_error"] = False
    if df["iv"].isna().any() and "mid" in df.columns:
        try:
            from gex.levels import _fill_missing_iv
            df = _fill_missing_iv(df, spot)
        except Exception as exc:
            log.warning("strike_heatmap: missing-IV inversion failed: %s", exc)
            df["iv_fill_error"] = True

    valid_iv = df["iv"].notna() & np.isfinite(df["iv"]) & (df["iv"] > 0)
    df["gamma"] = np.nan
    df["delta"] = np.nan
    if valid_iv.any():
        sub = df.loc[valid_iv]
        df.loc[valid_iv, "gamma"] = bs_gamma(
            spot,
            sub["strike"].to_numpy(float),
            sub["T"].to_numpy(float),
            sub["iv"].to_numpy(float),
            sub["r"].to_numpy(float),
            sub["q"].to_numpy(float),
        )
        df.loc[valid_iv, "delta"] = bs_delta(
            spot,
            sub["strike"].to_numpy(float),
            sub["T"].to_numpy(float),
            sub["iv"].to_numpy(float),
            sub["r"].to_numpy(float),
            sub["q"].to_numpy(float),
            option_type=sub["type"].to_numpy(),
        )

    days = df["T"].to_numpy(float) * 365.25
    scheme = expiry_weighting or getattr(config, "EXPIRY_WEIGHTING", "equal")
    halflife = float(getattr(config, "EXPIRY_WEIGHT_HALFLIFE_DAYS", 5.0))
    df["weight"] = expiry_weights(days, scheme=scheme, halflife_days=halflife)
    return df


def _build_grid_cells(
    strikes: list[float],
    col_maps: list[dict[float, dict[str, float | None]]],
    metric: str,
) -> list[list[dict[str, Any]]]:
    """Assemble the 2D cell matrix [row=strike][col] with uniform field rounding."""
    cells: list[list[dict[str, Any]]] = []
    for stk in strikes:
        row_cells: list[dict[str, Any]] = []
        for s_map in col_maps:
            rec = s_map.get(stk)
            if rec is None:
                rec = next((v for k, v in s_map.items() if abs(k - stk) < 0.51), None)
            if rec is None:
                row_cells.append({"v": None})
                continue
            val = _finite(rec.get(metric))
            row_cells.append({
                "v": _round_opt(val, 2),
                "net_gex": _round_opt(_finite(rec.get("net_gex")), 1),
                "gross_gex": _round_opt(_finite(rec.get("gross_gex")), 1),
                "call_gex": _round_opt(_finite(rec.get("call_gex")), 1),
                "put_gex": _round_opt(_finite(rec.get("put_gex")), 1),
                "net_dex": _round_opt(_finite(rec.get("net_dex")), 1),
                "call_oi": _round_opt(_finite(rec.get("call_oi")), 0),
                "put_oi": _round_opt(_finite(rec.get("put_oi")), 0),
                "net_oi": _round_opt(_finite(rec.get("net_oi")), 0),
                "call_doi": _round_opt(_finite(rec.get("call_doi")), 0),
                "put_doi": _round_opt(_finite(rec.get("put_doi")), 0),
                "net_doi": _round_opt(_finite(rec.get("net_doi")), 0),
                "iv": _round_opt(_finite(rec.get("iv")), 2),
            })
        cells.append(row_cells)
    return cells


def _metric_range(cells: list[list[dict[str, Any]]], metric: str) -> tuple[float, float]:
    vals: list[float] = []
    for row in cells:
        for cell in row:
            v = cell.get("v")
            if v is not None and math.isfinite(float(v)):
                vals.append(float(v))
    if not vals:
        return 0.0, 0.0
    if _METRIC_META[metric]["scale"] == "diverging":
        abs_max = max(abs(min(vals)), abs(max(vals)))
        return -abs_max, abs_max
    return min(vals), max(vals)


def _fmt_iso_utc(dt: Any) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt.strip() or None
    if isinstance(dt, datetime):
        d = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc).isoformat()
    return str(dt)


def _fmt_ist_hm(dt: Any) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return ist_from_dt(dt).strftime("%d-%b %H:%M IST")
    if isinstance(dt, str):
        s = dt.strip()
        if len(s) == 5 and ":" in s:
            return f"{s} IST"
        try:
            parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return ist_from_dt(parsed).strftime("%d-%b %H:%M IST")
        except ValueError:
            return s or None
    return None


def _base_payload(
    *,
    symbol: str,
    mode: str,
    metric: str,
    spot: float,
    step: float,
    lot_size: int,
    strikes: list[float],
    x_labels: list[str],
    spot_series: list[float | None],
    cells: list[list[dict[str, Any]]],
    walls: dict[str, float | None],
    oi_stale: bool = False,
    is_degraded: bool = False,
    source: str = "",
    note: str = "",
    oi_timestamp: Any = None,
    fetched_at: Any = None,
) -> dict[str, Any]:
    min_v, max_v = _metric_range(cells, metric)
    meta = _METRIC_META[metric]
    clean_spot = _round_opt(_finite(spot) or 0.0, 2) or 0.0
    oi_iso = _fmt_iso_utc(oi_timestamp)
    fetch_iso = _fmt_iso_utc(fetched_at)
    as_of_ist = _fmt_ist_hm(oi_timestamp) or _fmt_ist_hm(fetched_at)
    return {
        "symbol": symbol,
        "mode": mode,
        "metric": metric,
        "metric_meta": dict(meta),
        "spot": clean_spot,
        "book_spot": clean_spot,
        "strike_step": float(step),
        "lot_size": int(lot_size),
        "dealer_sign_model": core.SIGN_MODEL,
        "strikes": strikes,
        "x_labels": x_labels,
        "spot_series": spot_series,
        "cells": cells,
        "min_val": round(min_v, 4),
        "max_val": round(max_v, 4),
        "walls": walls,
        "oi_stale": bool(oi_stale),
        "is_degraded": bool(is_degraded),
        "oi_timestamp": oi_iso,
        "fetched_at": fetch_iso,
        "oi_as_of_ist": as_of_ist,
        "source": source,
        "note": note,
        "empty": len(x_labels) == 0 or len(strikes) == 0,
    }


def _nearest_expiry_doi_map(dash: Any) -> dict[float, dict[str, float]]:
    out: dict[float, dict[str, float]] = {}
    for row in (getattr(dash, "oi_strikes", None) or []):
        k = _finite(row.get("strike"))
        if k is None:
            continue
        c_doi = _finite(row.get("call_doi_near"))
        p_doi = _finite(row.get("put_doi_near"))
        if c_doi is None and p_doi is None:
            c_doi = _finite(row.get("call_doi"))
            p_doi = _finite(row.get("put_doi"))
        if c_doi is None and p_doi is None:
            continue
        out[k] = {
            "call_doi": c_doi or 0.0,
            "put_doi": p_doi or 0.0,
        }
    return out


def build_strike_heatmap_expiry(
    dash: Any,
    *,
    symbol: str | None = None,
    metric: str = "net_gex",
    band_steps: int = 8,
    max_expiries: int = 6,
) -> dict[str, Any]:
    """Build a Strike × Expiry heatmap payload from a ``DashboardData`` bundle."""
    sym = config.index_key(symbol or getattr(dash, "symbol", None))
    idx = config.get_index(sym)
    step = float(idx.strike_step)
    lot = int(idx.lot_size)
    met = normalize_metric(metric)

    levels = getattr(dash, "levels", None) if dash is not None else None
    spot = _book_spot(dash)
    walls = walls_from_dash(dash)
    oi_stale = bool(getattr(levels, "oi_stale", False)) if levels is not None else False
    is_degraded = bool(getattr(dash, "is_degraded", False)) if dash is not None else False
    source = str(getattr(dash, "source", "") or "") if dash is not None else ""
    oi_ts = getattr(levels, "oi_timestamp", None) if levels is not None else None
    fetched_at = getattr(dash, "fetched_at", None) if dash is not None else None

    contracts = getattr(dash, "contracts", None) if dash is not None else None
    if dash is None or spot <= 0 or contracts is None or getattr(contracts, "empty", True):
        return _base_payload(
            symbol=sym, mode="expiry", metric=met, spot=spot, step=step, lot_size=lot,
            strikes=[], x_labels=[], spot_series=[], cells=[], walls=walls,
            oi_stale=oi_stale, is_degraded=is_degraded, source=source,
            note="No live option contracts available for Strike × Expiry surface.",
            oi_timestamp=oi_ts, fetched_at=fetched_at,
        )

    strikes = _strike_grid(spot, step, band_steps)
    scheme = str(getattr(levels, "expiry_weighting", None) or getattr(config, "EXPIRY_WEIGHTING", "equal"))
    df = _prepare_contracts_with_greeks(
        contracts,
        spot,
        parity_fits=getattr(levels, "parity_fits", None),
        expiry_weighting=scheme,
    )
    if df.empty:
        return _base_payload(
            symbol=sym, mode="expiry", metric=met, spot=spot, step=step, lot_size=lot,
            strikes=strikes, x_labels=[], spot_series=[], cells=[], walls=walls,
            oi_stale=oi_stale, is_degraded=is_degraded, source=source,
            note="No usable contracts with positive time-to-expiry.",
            oi_timestamp=oi_ts, fetched_at=fetched_at,
        )

    expiries = sorted(df["expiry"].dropna().unique())[:max(1, int(max_expiries))]
    ref_date = ist_from_dt(fetched_at).date() if isinstance(fetched_at, datetime) else None
    x_labels = [_expiry_label(exp, ref_date=ref_date) for exp in expiries]
    sign_model = getattr(levels, "dealer_sign_model", None) or core.SIGN_MODEL
    doi_near_map = _nearest_expiry_doi_map(dash)

    exp_maps: list[dict[float, dict[str, float | None]]] = []
    for exp_idx, exp in enumerate(expiries):
        sub = df[df["expiry"] == exp]
        greek_sub = sub[sub["gamma"].notna() & sub["delta"].notna()]
        strike_map: dict[float, dict[str, float | None]] = {}

        if not greek_sub.empty:
            pg = core.per_strike_gex(
                greek_sub[["strike", "type", "gamma", "oi", "weight"]],
                spot=spot, contract_size=lot, dealer_sign_model=sign_model,
            )
            pdx = core.per_strike_dex(
                greek_sub[["strike", "type", "delta", "oi", "weight"]],
                spot=spot, contract_size=lot, dealer_sign_model=sign_model,
            )
            merged = core.merge_gex_dex(pg, pdx)
            for r in merged.itertuples(index=False):
                cg = _finite(getattr(r, "call_gex", None))
                pgex = _finite(getattr(r, "put_gex", None))
                cg_val = cg if cg is not None else 0.0
                pg_val = pgex if pgex is not None else 0.0
                strike_map[float(r.strike)] = {
                    "call_gex": cg_val,
                    "put_gex": pg_val,
                    "net_gex": -cg_val + pg_val,
                    "gross_gex": abs(cg_val) + abs(pg_val),
                    "net_dex": _finite(getattr(r, "net_dex", None)),
                }

        for stk, grp in sub.groupby("strike"):
            sk = float(stk)
            rec = strike_map.setdefault(sk, {
                "call_gex": None, "put_gex": None,
                "net_gex": None, "gross_gex": None, "net_dex": None,
            })
            c_oi = float(grp[grp["type"] == "C"]["oi"].sum())
            p_oi = float(grp[grp["type"] == "P"]["oi"].sum())
            rec["call_oi"] = c_oi
            rec["put_oi"] = p_oi
            rec["net_oi"] = c_oi - p_oi

            ivs = grp.loc[grp["iv"].notna() & np.isfinite(grp["iv"]) & (grp["iv"] > 0), "iv"].astype(float)
            rec["iv"] = float(ivs.mean()) * 100.0 if not ivs.empty else None

            if exp_idx == 0 and sk in doi_near_map:
                c_doi = doi_near_map[sk]["call_doi"]
                p_doi = doi_near_map[sk]["put_doi"]
                rec["call_doi"] = c_doi
                rec["put_doi"] = p_doi
                rec["net_doi"] = c_doi - p_doi
            else:
                rec["call_doi"] = None
                rec["put_doi"] = None
                rec["net_doi"] = None

        exp_maps.append(strike_map)

    cells = _build_grid_cells(strikes, exp_maps, met)

    notes: list[str] = []
    if bool(df["iv_fill_error"].any()):
        notes.append("Missing-IV inversion failed for one or more contracts; affected greeks/IV omitted.")
    if len(expiries) == 1:
        notes.append(f"Single expiry in active snapshot ({x_labels[0]}). Run Dhan Sync or wait for multi-expiry refresh for term surface.")
    if met == "net_doi" and len(expiries) > 1:
        notes.append("Per-expiry ΔOI is published for the nearest expiry; further expiries stay blank.")
    if scheme != "equal" and met in ("net_gex", "gross_gex", "net_dex"):
        notes.append(f"Expiry weighting: {scheme}.")

    return _base_payload(
        symbol=sym,
        mode="expiry",
        metric=met,
        spot=spot,
        step=step,
        lot_size=lot,
        strikes=strikes,
        x_labels=x_labels,
        spot_series=[_round_opt(spot, 2)] * len(x_labels),
        cells=cells,
        walls=walls,
        oi_stale=oi_stale,
        is_degraded=is_degraded,
        source=source,
        note=" ".join(notes),
        oi_timestamp=oi_ts,
        fetched_at=fetched_at,
    )


def build_strike_heatmap_time(
    slices: list[dict[str, Any]],
    *,
    symbol: str | None = None,
    spot: float = 0.0,
    metric: str = "net_gex",
    band_steps: int = 8,
    walls: dict[str, Any] | None = None,
    oi_stale: bool = False,
    is_degraded: bool = False,
    source: str = "",
    oi_timestamp: Any = None,
    fetched_at: Any = None,
) -> dict[str, Any]:
    """Build a Strike × Time intraday heatmap payload from ordered snapshot slices."""
    sym = config.index_key(symbol)
    idx = config.get_index(sym)
    step = float(idx.strike_step)
    lot = int(idx.lot_size)
    met = normalize_metric(metric)
    clean_spot = _finite(spot) or 0.0
    clean_walls = walls_from_dash(walls=walls)

    if not slices:
        return _base_payload(
            symbol=sym, mode="time", metric=met, spot=clean_spot, step=step, lot_size=lot,
            strikes=_strike_grid(clean_spot, step, band_steps) if clean_spot > 0 else [],
            x_labels=[], spot_series=[], cells=[], walls=clean_walls,
            oi_stale=oi_stale, is_degraded=is_degraded, source=source,
            note="Waiting for intraday per-strike snapshots (captured during market hours).",
            oi_timestamp=oi_timestamp, fetched_at=fetched_at,
        )

    latest_spot = clean_spot or (_finite(slices[-1].get("spot")) or 0.0)
    if latest_spot <= 0:
        for sl in reversed(slices):
            sp = _finite(sl.get("spot"))
            if sp and sp > 0:
                latest_spot = sp
                break
    strikes = _strike_grid(latest_spot, step, band_steps)

    x_labels: list[str] = []
    spot_series: list[float | None] = []
    slice_maps: list[dict[float, dict[str, float | None]]] = []
    has_csv_fallback = False

    for sl in slices:
        if sl.get("csv_fallback"):
            has_csv_fallback = True
        x_labels.append(str(sl.get("time_ist") or "--")[:5])
        spot_series.append(_round_opt(_finite(sl.get("spot")), 2))
        s_map: dict[float, dict[str, float | None]] = {}
        rows = sl.get("rows") or []
        iter_rows = rows.values() if isinstance(rows, dict) else rows
        for r in iter_rows:
            sk = _finite(r.get("strike"))
            if sk is None:
                continue
            cg = _finite(r.get("call_gex"))
            pg = _finite(r.get("put_gex"))
            stored_bal = _finite(r.get("net_gex"))
            if cg is not None and pg is not None:
                bal_gex = -cg + pg
                gross_gex = abs(cg) + abs(pg)
            else:
                bal_gex = stored_bal
                gross_gex = abs(stored_bal) if stored_bal is not None else None

            explicit_gross = _finite(r.get("gross_gex"))
            resolved_gross = explicit_gross if explicit_gross is not None else gross_gex

            c_oi = _finite(r.get("call_oi"))
            p_oi = _finite(r.get("put_oi"))
            net_oi = (c_oi - p_oi) if (c_oi is not None and p_oi is not None) else None

            c_doi = _finite(r.get("call_doi"))
            p_doi = _finite(r.get("put_doi"))
            net_doi = (c_doi - p_doi) if (c_doi is not None and p_doi is not None) else None

            # Stored rows carry `iv` in percent; CSV/quote fallback carries decimal `call_iv`/`put_iv`.
            iv = _finite(r.get("iv"))
            if iv is None:
                civ = _finite(r.get("call_iv"))
                piv = _finite(r.get("put_iv"))
                valid_ivs = [v * 100.0 if v <= 3.0 else v for v in (civ, piv) if v is not None and v > 0]
                iv = (sum(valid_ivs) / len(valid_ivs)) if valid_ivs else None

            s_map[sk] = {
                "call_gex": cg,
                "put_gex": pg,
                "net_gex": bal_gex,
                "gross_gex": resolved_gross,
                "net_dex": _finite(r.get("net_dex")),
                "call_oi": c_oi,
                "put_oi": p_oi,
                "net_oi": net_oi,
                "call_doi": c_doi,
                "put_doi": p_doi,
                "net_doi": net_doi,
                "iv": iv,
            }
        slice_maps.append(s_map)

    cells = _build_grid_cells(strikes, slice_maps, met)

    note = ""
    if has_csv_fallback and met in ("net_gex", "net_dex"):
        note = "CSV fallback lacks per-leg Call/Put GEX and DEX; select Gross |GEX|, OI, ΔOI, or IV."
    elif len(x_labels) == 1:
        note = "Single snapshot captured so far — additional slices accumulate during market hours."

    return _base_payload(
        symbol=sym,
        mode="time",
        metric=met,
        spot=latest_spot,
        step=step,
        lot_size=lot,
        strikes=strikes,
        x_labels=x_labels,
        spot_series=spot_series,
        cells=cells,
        walls=clean_walls,
        oi_stale=oi_stale,
        is_degraded=is_degraded,
        source=source,
        note=note,
        oi_timestamp=oi_timestamp or x_labels[-1],
        fetched_at=fetched_at,
    )


def extract_strike_snapshot_cells(dash: Any, *, band_steps: int = 16) -> list[dict[str, Any]]:
    """Extract compact per-strike rows from ``DashboardData`` for time-series storage."""
    if dash is None:
        return []
    spot = _book_spot(dash)
    if spot <= 0:
        return []
    levels = getattr(dash, "levels", None)
    sym = config.index_key(getattr(dash, "symbol", None))
    step = float(config.strike_step_for(sym))
    max_dist = step * max(6, int(band_steps))

    per_strike_map: dict[float, dict[str, Any]] = {}
    ps = getattr(levels, "per_strike", None)
    if ps is not None and hasattr(ps, "empty") and not ps.empty:
        for row in ps.to_dict("records"):
            sk = _finite(row.get("strike"))
            if sk is None or abs(sk - spot) > max_dist + 0.51:
                continue
            cg = _finite(row.get("call_gex")) or 0.0
            pg = _finite(row.get("put_gex")) or 0.0
            per_strike_map[sk] = {
                "strike": sk,
                "call_gex": round(cg, 2),
                "put_gex": round(pg, 2),
                "net_gex": round(-cg + pg, 2),
                "gross_gex": round(abs(cg) + abs(pg), 2),
                "net_dex": _round_opt(_finite(row.get("net_dex")), 2),
            }

    oi_map: dict[float, dict[str, Any]] = {}
    for row in (getattr(dash, "oi_strikes", None) or []):
        sk = _finite(row.get("strike"))
        if sk is None or abs(sk - spot) > max_dist + 0.51:
            continue
        oi_map[sk] = row

    all_strikes = sorted(set(per_strike_map) | set(oi_map))
    out: list[dict[str, Any]] = []
    for sk in all_strikes:
        g = per_strike_map.get(sk, {})
        o = oi_map.get(sk, {})
        civ = _finite(o.get("call_iv"))
        piv = _finite(o.get("put_iv"))
        valid_ivs = [v * 100.0 if v <= 3.0 else v for v in (civ, piv) if v is not None and v > 0]
        iv_pct = round(sum(valid_ivs) / len(valid_ivs), 2) if valid_ivs else None

        # Never fall back to oi_strikes["net_gex"] for call-put balance: data_access stores
        # call_gex + put_gex (<= 0, i.e. -gross_gex) there. Only use its magnitude for gross_gex.
        raw_oi_gex = _finite(o.get("net_gex"))
        gross_gex = g.get("gross_gex")
        if gross_gex is None and raw_oi_gex is not None:
            gross_gex = round(abs(raw_oi_gex), 2)

        out.append({
            "strike": sk,
            "call_gex": g.get("call_gex"),
            "put_gex": g.get("put_gex"),
            "net_gex": g.get("net_gex"),
            "gross_gex": gross_gex,
            "net_dex": g.get("net_dex") if g.get("net_dex") is not None else _round_opt(_finite(o.get("net_dex")), 2),
            "call_oi": _round_opt(_finite(o.get("call_oi")), 0),
            "put_oi": _round_opt(_finite(o.get("put_oi")), 0),
            "call_doi": _round_opt(_finite(o.get("call_doi")), 0),
            "put_doi": _round_opt(_finite(o.get("put_doi")), 0),
            "iv": iv_pct,
        })
    return out

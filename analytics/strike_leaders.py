"""Top-N CE / PE strike leaders by gamma, OI, volume, ΔOI, ΔVol, ΔLTP.

Pure ranking helpers for the cockpit Strike Leaders card. No network.
Gamma ranks by magnitude under short_call_short_put (same wall convention).
ΔVol is session journal delta (vendor has no option prev-day volume).
"""

from __future__ import annotations

from typing import Any, Optional

METRIC_KEYS = ("gamma", "oi", "volume", "doi", "dvol", "dltp")

# (ce_value_field, pe_value_field, rank_abs, ltp_ce, ltp_pe)
_METRIC_SPEC = {
    "gamma": ("call_gex", "put_gex", True, "call_ltp", "put_ltp"),
    "oi": ("call_oi", "put_oi", False, "call_ltp", "put_ltp"),
    "volume": ("call_vol", "put_vol", False, "call_ltp", "put_ltp"),
    "doi": ("call_doi", "put_doi", True, "call_ltp", "put_ltp"),
    "dvol": ("call_dvol", "put_dvol", True, "call_ltp", "put_ltp"),
    "dltp": ("call_dprem", "put_dprem", True, "call_ltp", "put_ltp"),
}


def _f(x: Any) -> Optional[float]:
    if x is None or x == "":
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def session_volume_delta(
    current_rows: list[dict] | None,
    baseline_rows: list[dict] | None,
) -> dict[float, dict]:
    """Per-strike call/put volume delta vs a session baseline stamp.

    ``dvol = current_vol − baseline_vol``. Missing baseline side → treat baseline
    as 0 (first-seen volume ≈ day cumulative so far). Returns
    ``{strike: {call_dvol, put_dvol}}``.
    """
    base: dict[float, dict] = {}
    for row in baseline_rows or []:
        k = _f(row.get("strike"))
        if k is None:
            continue
        cell = base.setdefault(k, {"call_vol": 0.0, "put_vol": 0.0})
        cv = _f(row.get("call_vol"))
        pv = _f(row.get("put_vol"))
        if cv is not None:
            cell["call_vol"] = cv
        if pv is not None:
            cell["put_vol"] = pv

    out: dict[float, dict] = {}
    for row in current_rows or []:
        k = _f(row.get("strike"))
        if k is None:
            continue
        b = base.get(k, {"call_vol": 0.0, "put_vol": 0.0})
        cv = _f(row.get("call_vol"))
        pv = _f(row.get("put_vol"))
        out[k] = {
            "call_dvol": None if cv is None else cv - float(b.get("call_vol") or 0.0),
            "put_dvol": None if pv is None else pv - float(b.get("put_vol") or 0.0),
        }
    return out


def _top_side(
    rows: list[dict],
    value_key: str,
    ltp_key: str,
    *,
    rank_abs: bool,
    top_n: int,
) -> list[dict]:
    scored: list[tuple[float, float, float, Optional[float]]] = []
    for row in rows:
        strike = _f(row.get("strike"))
        val = _f(row.get(value_key))
        if strike is None or val is None:
            continue
        rank_key = abs(val) if rank_abs else val
        if not rank_abs and rank_key < 0:
            # Levels (OI / volume): only positive concentration.
            continue
        scored.append((rank_key, strike, val, _f(row.get(ltp_key))))
    # Highest rank first; ties → lower strike first (stable desk read).
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [
        {"strike": strike, "value": value, "ltp": ltp}
        for _, strike, value, ltp in scored[:top_n]
    ]


def _empty_metrics(top_n: int) -> dict:
    return {
        key: {"ce": [], "pe": []}
        for key in METRIC_KEYS
    }


def build_strike_leaders(
    oi_strikes: list[dict] | None,
    per_strike_rows: list[dict] | None = None,
    *,
    top_n: int = 3,
    dvol_by_strike: dict[float, dict] | None = None,
    dvol_partial: bool = False,
) -> dict:
    """Rank top-N CE and PE leaders for each metric.

    ``per_strike_rows`` supply ``call_gex`` / ``put_gex`` (joined by strike).
    ``dvol_by_strike`` supplies ``call_dvol`` / ``put_dvol`` from session_volume_delta.
    """
    top_n = max(1, int(top_n or 3))
    if not oi_strikes:
        return {
            "top_n": top_n,
            "metrics": _empty_metrics(top_n),
            "dvol_note": "session_vs_first_journal",
            "dvol_partial": bool(dvol_partial),
        }

    gex_map: dict[float, dict] = {}
    for prow in per_strike_rows or []:
        k = _f(prow.get("strike"))
        if k is None:
            continue
        gex_map[k] = {
            "call_gex": _f(prow.get("call_gex")),
            "put_gex": _f(prow.get("put_gex")),
        }

    dvol_map = dvol_by_strike or {}
    rows: list[dict] = []
    for raw in oi_strikes:
        k = _f(raw.get("strike"))
        if k is None:
            continue
        g = gex_map.get(k, {})
        d = dvol_map.get(k, {})
        # float-key soft match within a rupee
        if not g:
            for gk, gv in gex_map.items():
                if abs(gk - k) < 0.51:
                    g = gv
                    break
        if not d:
            for dk, dv in dvol_map.items():
                if abs(dk - k) < 0.51:
                    d = dv
                    break
        rows.append({
            "strike": k,
            "call_oi": raw.get("call_oi"),
            "put_oi": raw.get("put_oi"),
            "call_vol": raw.get("call_vol"),
            "put_vol": raw.get("put_vol"),
            "call_doi": raw.get("call_doi"),
            "put_doi": raw.get("put_doi"),
            "call_dprem": raw.get("call_dprem"),
            "put_dprem": raw.get("put_dprem"),
            "call_ltp": raw.get("call_ltp"),
            "put_ltp": raw.get("put_ltp"),
            "call_gex": g.get("call_gex"),
            "put_gex": g.get("put_gex"),
            "call_dvol": d.get("call_dvol"),
            "put_dvol": d.get("put_dvol"),
        })

    metrics = {}
    for key, (ce_k, pe_k, rank_abs, ce_ltp, pe_ltp) in _METRIC_SPEC.items():
        metrics[key] = {
            "ce": _top_side(rows, ce_k, ce_ltp, rank_abs=rank_abs, top_n=top_n),
            "pe": _top_side(rows, pe_k, pe_ltp, rank_abs=rank_abs, top_n=top_n),
        }

    return {
        "top_n": top_n,
        "metrics": metrics,
        "dvol_note": "session_vs_first_journal",
        "dvol_partial": bool(dvol_partial),
    }

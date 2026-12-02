"""sentinel/engine/efficiency.py — OrderFlow Sentinel Signal Efficiency Analytics.

Calculates descriptive performance analytics for Sentinel microstructure signals on a
Daily and Weekly basis:
  - Hit Rate / Win Rate (% reaching profit target or positive excursion)
  - Stop-Out Rate (% breaching invalidation level)
  - Edge Ratio (Average MFE / Average MAE)
  - Forward Return Expectancy (+1m, +3m, +5m, +15m, +30m)
  - Performance Breakdown by Signal Type, Bias, and GEX Wall Alignment
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config
from sentinel.storage.db import _get_read_conn, _DB_PATH

log = logging.getLogger(__name__)

# Rolling type gate (last-10d audit 2026-12-02): when confirmed ≥70 expectancy
# flips negative, suspend that type from recs / FIRE until the window recovers.
_SUSPEND_LOOKBACK_DAYS = 10
_SUSPEND_MIN_N = 12
# Barely-negative expectancy (e.g. ABS_BEAR −4.8 with 50% hit) stays live;
# hard suspend when avg +5m < −10, or negative with hit rate < 35%.
_SUSPEND_HARD_RET_5M = -10.0
_SUSPEND_WEAK_HIT_PCT = 35.0
_IST = timezone(timedelta(hours=5, minutes=30))

_SUSPEND_CACHE_LOCK = threading.Lock()
_SUSPEND_CACHE: dict[str, tuple[float, frozenset[str]]] = {}
_SUSPEND_CACHE_TTL_S = 60.0
_TAPE_COMP_CACHE: tuple[float, dict[str, Any]] | None = None
_TAPE_COMP_CACHE_TTL_S = 60.0
# Fail-closed when DB lookup fails and cache is empty — last-10d toxic set.
_SUSPEND_FAIL_CLOSED_FALLBACK = frozenset({
    "ABSORPTION_BULL",
    "CONTINUATION_BULL",
    "CVD_DIVERGENCE_BULL",
    "EXHAUSTION_DOWN",
})


@dataclass
class PeriodEfficiency:
    period: str                     # 'YYYY-MM-DD' (daily) or 'YYYY-Www' (weekly)
    instrument_id: str
    total_signals: int
    target_hits: int
    stopped_outs: int
    hit_rate_pct: float
    stop_rate_pct: float
    avg_mfe_pts: float
    avg_mae_pts: float
    edge_ratio: float
    avg_ret_1m: float | None
    avg_ret_3m: float | None
    avg_ret_5m: float | None
    avg_ret_15m: float | None
    avg_ret_30m: float | None


@dataclass
class CategoryBreakdown:
    label: str                      # Signal Type or GEX Alignment
    total_signals: int
    target_hits: int
    hit_rate_pct: float
    avg_mfe_pts: float
    avg_mae_pts: float
    edge_ratio: float


@dataclass
class SignalEfficiencyReport:
    instrument_id: str
    period_type: str                # "daily" | "weekly"
    total_signals: int
    overall_hit_rate: float
    overall_stop_rate: float
    overall_avg_mfe: float
    overall_avg_mae: float
    overall_edge_ratio: float
    expectancy_curve: dict[str, float]  # {"+1m": x, "+3m": y, "+5m": z, "+15m": w, "+30m": v}
    timeline: list[PeriodEfficiency] = field(default_factory=list)
    by_type: list[CategoryBreakdown] = field(default_factory=list)
    by_alignment: list[CategoryBreakdown] = field(default_factory=list)
    by_category: list[CategoryBreakdown] = field(default_factory=list)


def _suspend_cache_key(
    instrument_id: str | None,
    lookback_days: int,
    min_n: int,
    hard_ret_5m: float,
    weak_hit_pct: float,
) -> str:
    return (
        f"{instrument_id or 'ALL'}|{int(lookback_days)}|{int(min_n)}|"
        f"{float(hard_ret_5m)}|{float(weak_hit_pct)}"
    )


def clear_suspend_caches() -> None:
    """Test helper — drop TTL caches for suspend + tape completeness."""
    global _TAPE_COMP_CACHE
    with _SUSPEND_CACHE_LOCK:
        _SUSPEND_CACHE.clear()
        _TAPE_COMP_CACHE = None


def suspended_signal_types(
    instrument_id: str | None = None,
    *,
    lookback_days: int = _SUSPEND_LOOKBACK_DAYS,
    min_n: int = _SUSPEND_MIN_N,
    hard_ret_5m: float = _SUSPEND_HARD_RET_5M,
    weak_hit_pct: float = _SUSPEND_WEAK_HIT_PCT,
) -> frozenset[str]:
    """Return signal types whose recent confirmed ≥70 expectancy is toxic.

    Cohort: CONFIRMED_BAR, score≥70, bar_start within lookback calendar days
    (IST). Requires ≥min_n outcomes. Suspend when avg +5m < hard_ret_5m, or
    avg +5m < 0 with hit rate < weak_hit_pct. NULL horizons skipped.

    Cached 60s. On DB error: return last good cache, else fail-closed fallback
    (never invent an empty clear set — that would re-open toxic FIRE/recs).
    """
    key = _suspend_cache_key(instrument_id, lookback_days, min_n, hard_ret_5m, weak_hit_pct)
    now = time.monotonic()
    with _SUSPEND_CACHE_LOCK:
        hit = _SUSPEND_CACHE.get(key)
        if hit is not None and (now - hit[0]) < _SUSPEND_CACHE_TTL_S:
            return hit[1]

    try:
        cutoff = (datetime.now(_IST) - timedelta(days=int(lookback_days))).strftime("%Y-%m-%d")
        conn = _get_read_conn()
        try:
            where = (
                "WHERE o.event_id IS NOT NULL "
                "AND s.trigger_speed = 'CONFIRMED_BAR' "
                "AND s.score >= 70 "
                "AND substr(s.bar_start_ts, 1, 10) >= ?"
            )
            params: list[Any] = [cutoff]
            if instrument_id and str(instrument_id).upper() not in ("ALL", ""):
                where += " AND s.instrument_id = ?"
                params.append(instrument_id)
            rows = conn.execute(
                f"""
                SELECT s.type AS typ,
                       COUNT(*) AS n,
                       AVG(o.ret_5m_pts) AS avg_ret5,
                       100.0 * SUM(CASE WHEN o.target_hit = 1 THEN 1 ELSE 0 END)
                           / COUNT(*) AS hit_pct
                FROM sentinel_signals s
                JOIN signal_outcomes o ON s.event_id = o.event_id
                {where}
                GROUP BY s.type
                HAVING n >= ?
                   AND avg_ret5 IS NOT NULL
                   AND (
                        avg_ret5 < ?
                        OR (avg_ret5 < 0 AND hit_pct < ?)
                   )
                """,
                params + [int(min_n), float(hard_ret_5m), float(weak_hit_pct)],
            ).fetchall()
            out = frozenset(str(r["typ"]) for r in rows if r["typ"])
            if out:
                log.info(
                    "sentinel type suspend (lookback=%sd min_n=%s): %s",
                    lookback_days, min_n, sorted(out),
                )
            with _SUSPEND_CACHE_LOCK:
                _SUSPEND_CACHE[key] = (time.monotonic(), out)
            return out
        finally:
            conn.close()
    except Exception:
        log.exception("suspended_signal_types failed — fail-closed")
        with _SUSPEND_CACHE_LOCK:
            hit = _SUSPEND_CACHE.get(key)
            if hit is not None:
                return hit[1]
        return frozenset(_SUSPEND_FAIL_CLOSED_FALLBACK)


def is_signal_type_suspended(
    sig_type: str | None,
    instrument_id: str | None = None,
    **kwargs: Any,
) -> bool:
    """True when ``sig_type`` is in the rolling negative-expectancy set."""
    t = str(sig_type or "").upper()
    if not t:
        return False
    return t in {x.upper() for x in suspended_signal_types(instrument_id, **kwargs)}


def session_tape_completeness(
    *,
    lookback_days: int = _SUSPEND_LOOKBACK_DAYS,
    instrument_id: str | None = None,
) -> dict[str, Any]:
    """Compare calendar lookback to days that actually have confirmed signals.

    Weekends are expected gaps. Weekday holes (and near-empty days) are flagged
    so operators do not treat WR as if every session was taped. Cached 60s.
    Fail-loud: ``complete=False`` on error.
    """
    global _TAPE_COMP_CACHE
    # Cross-index default path is what GO uses — cache that hot path.
    cacheable = instrument_id is None or str(instrument_id).upper() in ("ALL", "")
    now = time.monotonic()
    if cacheable and lookback_days == _SUSPEND_LOOKBACK_DAYS:
        with _SUSPEND_CACHE_LOCK:
            if (
                _TAPE_COMP_CACHE is not None
                and (now - _TAPE_COMP_CACHE[0]) < _TAPE_COMP_CACHE_TTL_S
            ):
                return dict(_TAPE_COMP_CACHE[1])

    try:
        now_dt = datetime.now(_IST)
        cutoff_d = (now_dt - timedelta(days=int(lookback_days))).date()
        conn = _get_read_conn()
        try:
            where = "WHERE substr(bar_start_ts, 1, 10) >= ?"
            params: list[Any] = [cutoff_d.isoformat()]
            if instrument_id and str(instrument_id).upper() not in ("ALL", ""):
                where += " AND instrument_id = ?"
                params.append(instrument_id)
            rows = conn.execute(
                f"""
                SELECT substr(bar_start_ts, 1, 10) AS d, COUNT(*) AS n
                FROM sentinel_signals
                {where}
                GROUP BY d
                """,
                params,
            ).fetchall()
            present = {str(r["d"]): int(r["n"]) for r in rows}
        finally:
            conn.close()

        expected_weekdays: list[str] = []
        missing_weekdays: list[str] = []
        thin_days: list[dict[str, Any]] = []
        cur = cutoff_d
        end = now_dt.date()
        while cur <= end:
            iso = cur.isoformat()
            if cur.weekday() < 5:  # Mon–Fri
                expected_weekdays.append(iso)
                n = present.get(iso, 0)
                if n == 0:
                    missing_weekdays.append(iso)
                elif n < 5:
                    thin_days.append({"date": iso, "signals": n})
            cur += timedelta(days=1)
        pack = {
            "lookback_days": int(lookback_days),
            "expected_weekdays": expected_weekdays,
            "present_days": sorted(present.keys()),
            "missing_weekdays": missing_weekdays,
            "thin_days": thin_days,
            "complete": len(missing_weekdays) == 0 and len(thin_days) == 0,
        }
        if cacheable and lookback_days == _SUSPEND_LOOKBACK_DAYS:
            with _SUSPEND_CACHE_LOCK:
                _TAPE_COMP_CACHE = (time.monotonic(), dict(pack))
        return pack
    except Exception:
        log.exception("session_tape_completeness failed")
        return {
            "lookback_days": int(lookback_days),
            "expected_weekdays": [],
            "present_days": [],
            "missing_weekdays": [],
            "thin_days": [],
            "complete": False,
            "error": True,
        }


def compute_signal_efficiency(
    instrument_id: str | None = None,
    period_type: str = "daily",
    limit_periods: int = 30,
) -> SignalEfficiencyReport:
    """Compute daily or weekly signal efficiency metrics from sentinel_signals and signal_outcomes.

    Args:
        instrument_id: Optional symbol filter (e.g. 'SENSEX-FUT', 'NIFTY-FUT', or None for ALL).
        period_type: 'daily' (YYYY-MM-DD) or 'weekly' (YYYY-Www).
        limit_periods: Number of recent periods to return in the timeline.

    Returns:
        SignalEfficiencyReport dataclass with aggregated KPIs, timeline, and category breakdowns.
    """
    conn = _get_read_conn()
    try:
        # 1. Base query joining signals with outcomes
        where_clause = "WHERE o.event_id IS NOT NULL"
        params: list[Any] = []
        if instrument_id and instrument_id.upper() not in ("ALL", ""):
            where_clause += " AND s.instrument_id = ?"
            params.append(instrument_id)

        period_expr = (
            "substr(s.bar_start_ts, 1, 10)"
            if period_type == "daily"
            else "strftime('%Y-W%W', s.bar_start_ts)"
        )

        query = f"""
            SELECT
                {period_expr} AS period_label,
                s.instrument_id,
                COUNT(*) AS total_count,
                SUM(CASE WHEN o.target_hit = 1 THEN 1 ELSE 0 END) AS target_hits,
                SUM(CASE WHEN o.stopped_out = 1 THEN 1 ELSE 0 END) AS stopped_outs,
                AVG(o.mfe_pts) AS avg_mfe,
                AVG(o.mae_pts) AS avg_mae,
                AVG(o.ret_1m_pts) AS avg_ret_1m,
                AVG(o.ret_3m_pts) AS avg_ret_3m,
                AVG(o.ret_5m_pts) AS avg_ret_5m,
                AVG(o.ret_15m_pts) AS avg_ret_15m,
                AVG(o.ret_30m_pts) AS avg_ret_30m
            FROM sentinel_signals s
            JOIN signal_outcomes o ON s.event_id = o.event_id
            {where_clause}
            GROUP BY period_label
            ORDER BY period_label DESC
            LIMIT ?
        """
        timeline_rows = conn.execute(query, params + [limit_periods]).fetchall()

        def _avg_ret(row: Any, key: str) -> float | None:
            # NULL horizons stay unknown — never invent 0.0 expectancy.
            v = row[key] if row is not None else None
            return round(float(v), 2) if v is not None else None

        timeline: list[PeriodEfficiency] = []
        for r in timeline_rows:
            n = r["total_count"]
            hits = r["target_hits"] or 0
            stops = r["stopped_outs"] or 0
            mfe = round(float(r["avg_mfe"] or 0.0), 2)
            mae = round(float(r["avg_mae"] or 0.0), 2)
            edge = round(mfe / mae, 2) if mae > 0.001 else round(mfe, 2)
            timeline.append(
                PeriodEfficiency(
                    period=str(r["period_label"]),
                    instrument_id=instrument_id or "ALL",
                    total_signals=n,
                    target_hits=hits,
                    stopped_outs=stops,
                    hit_rate_pct=round((hits / n) * 100.0, 1) if n > 0 else 0.0,
                    stop_rate_pct=round((stops / n) * 100.0, 1) if n > 0 else 0.0,
                    avg_mfe_pts=mfe,
                    avg_mae_pts=mae,
                    edge_ratio=edge,
                    avg_ret_1m=_avg_ret(r, "avg_ret_1m"),
                    avg_ret_3m=_avg_ret(r, "avg_ret_3m"),
                    avg_ret_5m=_avg_ret(r, "avg_ret_5m"),
                    avg_ret_15m=_avg_ret(r, "avg_ret_15m"),
                    avg_ret_30m=_avg_ret(r, "avg_ret_30m"),
                )
            )

        # 2. Overall Summary KPIs
        tot_query = f"""
            SELECT
                COUNT(*) AS total_count,
                SUM(CASE WHEN o.target_hit = 1 THEN 1 ELSE 0 END) AS target_hits,
                SUM(CASE WHEN o.stopped_out = 1 THEN 1 ELSE 0 END) AS stopped_outs,
                AVG(o.mfe_pts) AS avg_mfe,
                AVG(o.mae_pts) AS avg_mae,
                AVG(o.ret_1m_pts) AS avg_ret_1m,
                AVG(o.ret_3m_pts) AS avg_ret_3m,
                AVG(o.ret_5m_pts) AS avg_ret_5m,
                AVG(o.ret_15m_pts) AS avg_ret_15m,
                AVG(o.ret_30m_pts) AS avg_ret_30m
            FROM sentinel_signals s
            JOIN signal_outcomes o ON s.event_id = o.event_id
            {where_clause}
        """
        tot_r = conn.execute(tot_query, params).fetchone()
        total_n = tot_r["total_count"] if tot_r else 0
        tot_hits = (tot_r["target_hits"] if tot_r else 0) or 0
        tot_stops = (tot_r["stopped_outs"] if tot_r else 0) or 0
        overall_mfe = round(float(tot_r["avg_mfe"] or 0.0), 2) if tot_r else 0.0
        overall_mae = round(float(tot_r["avg_mae"] or 0.0), 2) if tot_r else 0.0
        overall_edge = round(overall_mfe / overall_mae, 2) if overall_mae > 0.001 else overall_mfe

        expectancy_raw = {
            "+1m": _avg_ret(tot_r, "avg_ret_1m"),
            "+3m": _avg_ret(tot_r, "avg_ret_3m"),
            "+5m": _avg_ret(tot_r, "avg_ret_5m"),
            "+15m": _avg_ret(tot_r, "avg_ret_15m"),
            "+30m": _avg_ret(tot_r, "avg_ret_30m"),
        }
        # Omit unknown horizons — do not publish NULL as 0.0.
        expectancy = {k: v for k, v in expectancy_raw.items() if v is not None}

        # 3. Breakdown by Signal Type
        type_query = f"""
            SELECT
                s.type AS group_label,
                COUNT(*) AS count,
                SUM(CASE WHEN o.target_hit = 1 THEN 1 ELSE 0 END) AS hits,
                AVG(o.mfe_pts) AS avg_mfe,
                AVG(o.mae_pts) AS avg_mae
            FROM sentinel_signals s
            JOIN signal_outcomes o ON s.event_id = o.event_id
            {where_clause}
            GROUP BY s.type
            ORDER BY count DESC
        """
        by_type = [
            CategoryBreakdown(
                label=r["group_label"],
                total_signals=r["count"],
                target_hits=r["hits"] or 0,
                hit_rate_pct=round(((r["hits"] or 0) / r["count"]) * 100.0, 1),
                avg_mfe_pts=round(float(r["avg_mfe"] or 0.0), 2),
                avg_mae_pts=round(float(r["avg_mae"] or 0.0), 2),
                edge_ratio=round(float(r["avg_mfe"] or 0.0) / float(r["avg_mae"] or 1.0), 2),
            )
            for r in conn.execute(type_query, params).fetchall()
        ]

        # 4. Breakdown by GEX Wall Alignment
        align_query = f"""
            SELECT
                s.gex_alignment AS group_label,
                COUNT(*) AS count,
                SUM(CASE WHEN o.target_hit = 1 THEN 1 ELSE 0 END) AS hits,
                AVG(o.mfe_pts) AS avg_mfe,
                AVG(o.mae_pts) AS avg_mae
            FROM sentinel_signals s
            JOIN signal_outcomes o ON s.event_id = o.event_id
            {where_clause}
            GROUP BY s.gex_alignment
            ORDER BY count DESC
        """
        by_alignment = [
            CategoryBreakdown(
                label=r["group_label"],
                total_signals=r["count"],
                target_hits=r["hits"] or 0,
                hit_rate_pct=round(((r["hits"] or 0) / r["count"]) * 100.0, 1),
                avg_mfe_pts=round(float(r["avg_mfe"] or 0.0), 2),
                avg_mae_pts=round(float(r["avg_mae"] or 0.0), 2),
                edge_ratio=round(float(r["avg_mfe"] or 0.0) / float(r["avg_mae"] or 1.0), 2),
            )
            for r in conn.execute(align_query, params).fetchall()
        ]

        # 5. Breakdown by Category (BULLISH / BEARISH / CAUTION)
        cat_query = f"""
            SELECT
                s.category AS group_label,
                COUNT(*) AS count,
                SUM(CASE WHEN o.target_hit = 1 THEN 1 ELSE 0 END) AS hits,
                AVG(o.mfe_pts) AS avg_mfe,
                AVG(o.mae_pts) AS avg_mae
            FROM sentinel_signals s
            JOIN signal_outcomes o ON s.event_id = o.event_id
            {where_clause}
            GROUP BY s.category
            ORDER BY count DESC
        """
        by_category = [
            CategoryBreakdown(
                label=r["group_label"],
                total_signals=r["count"],
                target_hits=r["hits"] or 0,
                hit_rate_pct=round(((r["hits"] or 0) / r["count"]) * 100.0, 1),
                avg_mfe_pts=round(float(r["avg_mfe"] or 0.0), 2),
                avg_mae_pts=round(float(r["avg_mae"] or 0.0), 2),
                edge_ratio=round(float(r["avg_mfe"] or 0.0) / float(r["avg_mae"] or 1.0), 2),
            )
            for r in conn.execute(cat_query, params).fetchall()
        ]

        return SignalEfficiencyReport(
            instrument_id=instrument_id or "ALL",
            period_type=period_type,
            total_signals=total_n,
            overall_hit_rate=round((tot_hits / total_n) * 100.0, 1) if total_n > 0 else 0.0,
            overall_stop_rate=round((tot_stops / total_n) * 100.0, 1) if total_n > 0 else 0.0,
            overall_avg_mfe=overall_mfe,
            overall_avg_mae=overall_mae,
            overall_edge_ratio=overall_edge,
            expectancy_curve=expectancy,
            timeline=timeline,
            by_type=by_type,
            by_alignment=by_alignment,
            by_category=by_category,
        )

    finally:
        conn.close()


def calculate_model_calibration_and_expectancy(
    eff_report: SignalEfficiencyReport,
    spot: float = 24000.0,
    atm_iv: float | None = None,
    dte_days: float = 5.0,
    horizon_minutes: int = 30,
) -> dict[str, Any]:
    """Calculate theoretical calibration alpha and Black-76 options expectancy curve.

    Bridges OrderFlow Sentinel empirical results with Target Engine quantitative models:
      1. Compares empirical win/hit rates against theoretical reflection-principle P(touch).
         Calibration Alpha = Empirical Hit Rate % - Theoretical P(touch) %.
      2. Reprices forward returns into ATM options price/percentage returns and Greeks attribution.
    """
    import math
    from target_engine.levels import compute_touch_probability
    from target_engine.pricer import price, reprice
    from target_engine.time_utils import get_horizon_annual_duration

    if atm_iv is None or float(atm_iv) <= 0:
        return {}  # never invent 0.14 for expectancy
    eff_iv = max(float(atm_iv), 0.05)
    h_years = get_horizon_annual_duration(horizon_minutes)
    sigma_h = max(spot * eff_iv * math.sqrt(h_years), 15.0)

    # 1. Overall model calibration
    target_dist = max(eff_report.overall_avg_mfe, 25.0)
    theo_p_touch = compute_touch_probability(target_dist, sigma_h) * 100.0
    calib_alpha = round(eff_report.overall_hit_rate - theo_p_touch, 1)

    # 2. Breakdowns calibration
    by_type_calib = []
    for item in eff_report.by_type:
        d = max(item.avg_mfe_pts, 15.0)
        p = compute_touch_probability(d, sigma_h) * 100.0
        by_type_calib.append({
            "label": item.label,
            "count": item.total_signals,
            "empirical_hit": item.hit_rate_pct,
            "theoretical_p": round(p, 1),
            "alpha": round(item.hit_rate_pct - p, 1),
        })

    by_align_calib = []
    for item in eff_report.by_alignment:
        d = max(item.avg_mfe_pts, 15.0)
        p = compute_touch_probability(d, sigma_h) * 100.0
        by_align_calib.append({
            "label": item.label,
            "count": item.total_signals,
            "empirical_hit": item.hit_rate_pct,
            "theoretical_p": round(p, 1),
            "alpha": round(item.hit_rate_pct - p, 1),
        })

    # 3. Black-76 Options Expectancy Curve
    step = float(config.strike_step_for(eff_report.instrument_id))
    atm_strike = round(spot / step) * step
    t0 = max(dte_days, 0.1) / 365.0
    p0_ce = price(F=spot, K=atm_strike, T=t0, sigma=eff_iv, r=0.065, option_type="CE")
    p0_pe = price(F=spot, K=atm_strike, T=t0, sigma=eff_iv, r=0.065, option_type="PE")

    options_curve = []
    for h_label, idx_pts in eff_report.expectancy_curve.items():
        try:
            m_min = int(h_label.replace("+", "").replace("m", ""))
        except ValueError:
            m_min = 5

        t_h = max(1e-4, t0 - (m_min / (375.0 * 252.0)))
        f_h = spot + idx_pts

        ph_ce = reprice(F_new=f_h, K=atm_strike, T_new=t_h, sigma_new=eff_iv, r=0.065, option_type="CE")
        pnl_pts = ph_ce - p0_ce
        pnl_pct = (pnl_pts / p0_ce * 100.0) if p0_ce > 0 else 0.0
        delta_contrib = 0.50 * idx_pts
        decay_contrib = pnl_pts - delta_contrib

        options_curve.append({
            "horizon": h_label,
            "index_ret_pts": round(idx_pts, 1),
            "opt_entry": round(p0_ce, 1),
            "opt_target": round(ph_ce, 1),
            "opt_ret_pts": round(pnl_pts, 1),
            "opt_ret_pct": round(pnl_pct, 1),
            "delta_pnl": round(delta_contrib, 1),
            "theta_pnl": round(decay_contrib, 1),
        })

    return {
        "sigma_h": round(sigma_h, 1),
        "target_dist": round(target_dist, 1),
        "theoretical_p_touch": round(theo_p_touch, 1),
        "empirical_hit_rate": round(eff_report.overall_hit_rate, 1),
        "calibration_alpha": calib_alpha,
        "atm_strike": int(atm_strike),
        "atm_call_entry": round(p0_ce, 1),
        "atm_put_entry": round(p0_pe, 1),
        "by_type_calibration": by_type_calib,
        "by_alignment_calibration": by_align_calib,
        "options_expectancy_curve": options_curve,
    }


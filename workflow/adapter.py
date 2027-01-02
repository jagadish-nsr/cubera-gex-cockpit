"""Read-only adapter bridging existing Cubera GEX Cockpit feeds into IntradayWorkflowEngine.

Reuses (zero duplicate WebSockets or option-chain pollers):
  * ``app.live_fetcher.latest_any_window`` -> dict ``{"data": DashboardData, "fetched": ...}``
    where ``DashboardData.view`` is ``RegimeView``, ``DashboardData.fetched_at`` is ``datetime``,
    and ``DashboardData.contracts`` is a long-format DataFrame (``strike,type,oi,iv,T,expiry``).
  * ``app.spot_ticker`` / ``app.orderbook_tape.last_trade_ltp_with_ts`` (real futures age!).
  * ``app.footprint`` (closed 5m Futures Bid×Ask bars + cells_json in orderflow_tape.db).
  * ``app.futures_buildup`` (intraday Futures OI delta CSVs).
  * ``data.heavyweights`` (cached Nifty-50 heavyweights breadth ratio; scoped to NIFTY).
  * ``data.expiry`` (``next_weekly_expiry(date, exchange)`` / ``next_monthly_expiry(date, exchange)``).
  * ``gex.bs`` (signed ``bs_vanna`` / ``bs_charm`` with fractional intraday T to 15:30 IST).
  * ``analytics.volume_profile`` (prior-day PD VAH/POC/VAL strictly < today).
"""

from __future__ import annotations

import csv
import json
import logging
import math
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
    FootprintBar,
    HeatmapWallEvent,
    IndexSymbol,
    MarketSnapshot,
    NotificationEvent,
    OptionsContext,
    ProfileLevels,
)
from .notifications import to_ist_naive
from .synthetic_wall import SyntheticWallTracker
from .tpo30_and_ib import analyze_tpo_30m, merge_tpo_into_profile

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parents[1]


def _safe_float(val: Any) -> Optional[float]:
    try:
        if val is None or val == "":
            return None
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _norm_iv_decimal(iv_raw: Optional[float]) -> Optional[float]:
    """Normalize IV to decimal (e.g. 0.145). Treats values > 1.5 as percent (14.5 -> 0.145)."""
    if iv_raw is None or iv_raw <= 0:
        return None
    return iv_raw / 100.0 if iv_raw > 1.5 else iv_raw


def _compute_signed_bs_greeks(
    contracts: Any,
    spot: float,
    lot_size: int,
    now_ist: datetime,
    *,
    parity_fits: Optional[Dict[str, Any]] = None,
) -> Dict[str, Optional[float]]:
    """Compute signed portfolio Vanna, Charm, 0DTE GEX & Ex-0DTE GEX from ``DashboardData.contracts``.

    Convention: ``short_call_short_put`` (both legs written -> ``-oi * greek``).
      * ``charm_net`` is a signed model inventory tag only. NSE hedging is unmeasured and OI lags.
      * ``gex_0dte`` and ``gex_ex_0dte`` are computed in the EXACT same pass with matching
        ``spot``, ``r``, ``q``, ``365.25`` day count, and ``lot_size * spot^2 * 0.01`` scale.
      * Expired contracts (``secs <= 0`` on/after ``15:30 IST``) yield ``T = 0`` -> ``0.0`` greeks (never blown up).
    """
    out: Dict[str, Optional[float]] = {
        "vanna": None,
        "charm": None,
        "gex_0dte": None,
        "gex_ex_0dte": None,
        "dte_days": None,
        "atm_iv_pct": None,
    }
    if contracts is None or spot <= 0:
        return out
    try:
        import math as _math
        import numpy as np
        from gex.bs import bs_charm, bs_gamma, bs_vanna

        rows = (
            contracts.to_dict("records")
            if hasattr(contracts, "to_dict") and hasattr(contracts, "columns")
            else list(contracts)
        )
        if not rows:
            return out
        q_yield = 0.0  # Match production gex/levels.py implied carry (r=ln(F/S)/T, q=0)
        pfits = parity_fits if isinstance(parity_fits, dict) else {}
        now_tz = now_ist.astimezone(IST) if now_ist.tzinfo else now_ist.replace(tzinfo=IST)
        today_d = now_tz.date()
        gex_scale = float(spot) * float(spot) * 0.01 * float(lot_size)

        # Match production gex/levels.py flagged-fit policy:
        #   * Empty fits or EVERY fit failed -> r=0.0 (never 0.068).
        #   * A flagged/missing fit drops that expiry when any other fit succeeded.
        all_fits_flagged = (not pfits) or all(
            bool(pf.get("flagged") if isinstance(pf, dict) else getattr(pf, "flagged", False))
            for pf in pfits.values()
        )
        mid_fill_ran = False

        # Match production gex/levels.py missing-IV rule: back out IV from mid price when DataFrame has mid/T.
        if hasattr(contracts, "columns") and {"iv", "mid", "strike", "type", "T"}.issubset(set(contracts.columns)):
            try:
                import pandas as pd
                from gex.levels import _fill_missing_iv
                df = contracts.copy()
                df["r"] = 0.0 if all_fits_flagged else np.nan
                df["q"] = 0.0
                for ek_raw, pf in pfits.items():
                    pf_flagged = bool(pf.get("flagged") if isinstance(pf, dict) else getattr(pf, "flagged", False))
                    pf_fwd = _safe_float(pf.get("forward") if isinstance(pf, dict) else getattr(pf, "forward", None))
                    if not pf_flagged and pf_fwd is not None and pf_fwd > 0 and spot > 0:
                        m = df["expiry"].astype(str).str[:10] == str(ek_raw)[:10]
                        t_s = pd.to_numeric(df.loc[m, "T"], errors="coerce").clip(lower=1e-6)
                        df.loc[m, "r"] = np.log(pf_fwd / float(spot)) / t_s
                if not all_fits_flagged:
                    df = df[df["r"].notna()].copy()
                df = _fill_missing_iv(df, float(spot))
                rows = df.to_dict("records")
                mid_fill_ran = True
            except Exception as exc:
                log.debug("_fill_missing_iv fallback skipped: %s", exc)

        # Expiry-median fallback only when vendor/synthetic rows lack mid prices.
        # After production mid-fill, remaining missing IV is dropped (same as gex/levels.py).
        exp_ivs: Dict[str, List[float]] = {}
        exp_med_iv: Dict[str, float] = {}
        global_med_iv: Optional[float] = None
        if not mid_fill_ran:
            for row in rows:
                iv_c = _norm_iv_decimal(_safe_float(row.get("iv") if row.get("iv") is not None else row.get("implied_volatility")))
                if iv_c is not None:
                    ek = str(row.get("expiry") or "")[:10]
                    exp_ivs.setdefault(ek, []).append(iv_c)
            exp_med_iv = {ek: float(np.median(vs)) for ek, vs in exp_ivs.items() if vs}
            global_med_iv = float(np.median([v for vs in exp_ivs.values() for v in vs])) if exp_ivs else None
        vanna_sum = 0.0
        charm_sum = 0.0
        gex_0dte_call = 0.0
        gex_0dte_put = 0.0
        gex_ex_call = 0.0
        gex_ex_put = 0.0
        saw_0dte = False
        saw_ex_0dte = False
        min_dte_days: Optional[float] = None
        atm_dist = float("inf")
        atm_iv_dec: Optional[float] = None
        saw_any = False

        for row in rows:
            k = _safe_float(row.get("strike"))
            exp_key = str(row.get("expiry") or "")[:10]
            iv_raw = _safe_float(row.get("iv"))
            if iv_raw is None:
                iv_raw = _safe_float(row.get("implied_volatility"))
            iv = _norm_iv_decimal(iv_raw)
            if iv is None and not mid_fill_ran:
                iv = exp_med_iv.get(exp_key) or global_med_iv
            if not k or not iv:
                continue

            # Prefer contract T frozen at fetched_at (matches gex/levels.py); compute from now_ist only if absent.
            t_years: Optional[float] = None
            is_0dte_row = False
            exp_date_obj = None
            exp = row.get("expiry")
            if exp is not None and str(exp).strip():
                try:
                    exp_key = str(exp)[:10]
                    exp_date = datetime.fromisoformat(exp_key).date()
                    exp_date_obj = exp_date
                    is_0dte_row = (exp_date == today_d)
                except Exception:
                    exp_date_obj = None

            t_col = _safe_float(row.get("T"))
            if t_col is not None and t_col > 0:
                if exp_date_obj is not None:
                    close_dt = datetime(exp_date_obj.year, exp_date_obj.month, exp_date_obj.day, 15, 30, tzinfo=IST)
                    if (close_dt - now_tz).total_seconds() <= 0:
                        continue
                t_years = t_col
                dte_d = t_col * 365.25
                if exp_date_obj is None:
                    is_0dte_row = (dte_d <= 0.75)
                min_dte_days = dte_d if min_dte_days is None else min(min_dte_days, dte_d)
            elif exp_date_obj is not None:
                close_dt = datetime(exp_date_obj.year, exp_date_obj.month, exp_date_obj.day, 15, 30, tzinfo=IST)
                secs = (close_dt - now_tz).total_seconds()
                if secs <= 0:
                    continue
                t_years = secs / (365.25 * 86400.0)
                dte_d = secs / 86400.0
                min_dte_days = dte_d if min_dte_days is None else min(min_dte_days, dte_d)
            if not t_years or t_years <= 0:
                continue

            # Match production gex/levels.py carry & flagged-fit rule:
            # drop flagged/missing expiry unless EVERY fit failed (then r=0.0, NEVER 0.068).
            r_rate = 0.0 if all_fits_flagged else None
            pf = None
            if exp_date_obj is not None and exp_date_obj in pfits:
                pf = pfits[exp_date_obj]
            elif exp_key and exp_key in pfits:
                pf = pfits[exp_key]
            if pf is not None:
                pf_flagged = bool(pf.get("flagged") if isinstance(pf, dict) else getattr(pf, "flagged", False))
                pf_fwd = _safe_float(pf.get("forward") if isinstance(pf, dict) else getattr(pf, "forward", None))
                if pf_flagged:
                    if not all_fits_flagged:
                        continue
                    r_rate = 0.0
                elif pf_fwd is not None and pf_fwd > 0 and spot > 0:
                    r_rate = _math.log(pf_fwd / float(spot)) / max(t_years, 1e-6)
            elif pfits and not all_fits_flagged:
                continue
            if r_rate is None:
                continue

            d = abs(k - spot)
            if d < atm_dist:
                atm_dist = d
                atm_iv_dec = iv

            # Support both long-format (type='C'/'P', oi=...) and wide-format (call_oi, put_oi)
            opt_t = str(row.get("type") or "").upper().strip()
            if opt_t in ("C", "CE", "CALL"):
                oi = _safe_float(row.get("oi")) or 0.0
                if oi > 0:
                    v = float(bs_vanna(spot, k, t_years, iv, r=r_rate, q=q_yield))
                    c = float(bs_charm(spot, k, t_years, iv, r=r_rate, q=q_yield, option_type="C"))
                    g = float(bs_gamma(spot, k, t_years, iv, r=r_rate, q=q_yield))
                    vanna_sum += (-oi) * v * lot_size
                    charm_sum += (-oi) * c * lot_size
                    if is_0dte_row:
                        gex_0dte_call += oi * g * gex_scale
                        saw_0dte = True
                    else:
                        gex_ex_call += oi * g * gex_scale
                        saw_ex_0dte = True
                    saw_any = True
            elif opt_t in ("P", "PE", "PUT"):
                oi = _safe_float(row.get("oi")) or 0.0
                if oi > 0:
                    v = float(bs_vanna(spot, k, t_years, iv, r=r_rate, q=q_yield))
                    c = float(bs_charm(spot, k, t_years, iv, r=r_rate, q=q_yield, option_type="P"))
                    g = float(bs_gamma(spot, k, t_years, iv, r=r_rate, q=q_yield))
                    vanna_sum += (-oi) * v * lot_size
                    charm_sum += (-oi) * c * lot_size
                    if is_0dte_row:
                        gex_0dte_put += oi * g * gex_scale
                        saw_0dte = True
                    else:
                        gex_ex_put += oi * g * gex_scale
                        saw_ex_0dte = True
                    saw_any = True
            else:
                coi = _safe_float(row.get("call_oi")) or 0.0
                poi = _safe_float(row.get("put_oi")) or 0.0
                if coi > 0 or poi > 0:
                    v = float(bs_vanna(spot, k, t_years, iv, r=r_rate, q=q_yield))
                    cc = float(bs_charm(spot, k, t_years, iv, r=r_rate, q=q_yield, option_type="C"))
                    cp = float(bs_charm(spot, k, t_years, iv, r=r_rate, q=q_yield, option_type="P"))
                    g = float(bs_gamma(spot, k, t_years, iv, r=r_rate, q=q_yield))
                    vanna_sum += (-coi - poi) * v * lot_size
                    charm_sum += (-coi * cc - poi * cp) * lot_size
                    if is_0dte_row:
                        gex_0dte_call += coi * g * gex_scale
                        gex_0dte_put += poi * g * gex_scale
                        saw_0dte = True
                    else:
                        gex_ex_call += coi * g * gex_scale
                        gex_ex_put += poi * g * gex_scale
                        saw_ex_0dte = True
                    saw_any = True

        if saw_any and np.isfinite(vanna_sum):
            out["vanna"] = round(vanna_sum, 2)
        if saw_any and np.isfinite(charm_sum):
            out["charm"] = round(charm_sum, 2)
        if saw_0dte and np.isfinite(gex_0dte_call - gex_0dte_put):
            out["gex_0dte"] = round(gex_0dte_call - gex_0dte_put, 2)
        if saw_ex_0dte and np.isfinite(gex_ex_call - gex_ex_put):
            out["gex_ex_0dte"] = round(gex_ex_call - gex_ex_put, 2)
        out["dte_days"] = round(min_dte_days, 4) if min_dte_days is not None else None
        out["atm_iv_pct"] = round(atm_iv_dec * 100.0, 2) if atm_iv_dec is not None else None
    except Exception as exc:
        log.debug("signed BS greeks skipped: %s", exc)
    return out


def _read_big_money_bubble(
    symbol_key: str,
    session_date: str,
    bar_start_ep: int,
    open_px: float,
    high_px: float,
    low_px: float,
    close_px: float,
) -> Tuple[Optional[str], float, Optional[str]]:
    """Read dominant institutional print/burst from synced ``data/journal/big_money.db`` for a 5m bar."""
    bm_path = Path("data") / "journal" / "big_money.db"
    if not bm_path.exists():
        return None, 0.0, None
    try:
        with sqlite3.connect(f"file:{bm_path.resolve()}?mode=ro", uri=True, timeout=2) as conn:
            row = conn.execute(
                """
                SELECT side, qty, price, bid, ask
                FROM events
                WHERE symbol = ? AND day = ? AND epoch >= ? AND epoch < ?
                ORDER BY qty DESC LIMIT 1
                """,
                (symbol_key.upper(), session_date, int(bar_start_ep), int(bar_start_ep) + 300),
            ).fetchone()
        if not row:
            return None, 0.0, None
        raw_side, qty_v, px_v, bid_v, ask_v = row
        qty = float(qty_v or 0.0)
        px = _safe_float(px_v)
        if qty <= 0 or px is None:
            return None, 0.0, None
        side_s = str(raw_side or "").upper().strip()
        if side_s not in ("BUY", "SELL"):
            ask_f, bid_f = _safe_float(ask_v), _safe_float(bid_v)
            if ask_f is not None and px >= ask_f:
                side_s = "BUY"
            elif bid_f is not None and px <= bid_f:
                side_s = "SELL"
            else:
                return None, 0.0, None
        body_hi, body_lo = max(open_px, close_px), min(open_px, close_px)
        zone = "TOP_WICK" if px > body_hi else ("BOTTOM_WICK" if px < body_lo else "BODY")
        return side_s, qty, zone
    except Exception:
        return None, 0.0, None


def _read_overnight_gap_pct(symbol_key: str, session_date: str) -> Optional[float]:
    """Read authentic opening gap % from synced ``data/journal/market_snapshot.db``.

    Returns ``None`` when the DB or row is absent (never fabricates a ``0.0`` flat open).
    """
    ms_path = Path("data") / "journal" / "market_snapshot.db"
    if not ms_path.exists():
        return None
    try:
        with sqlite3.connect(f"file:{ms_path.resolve()}?mode=ro", uri=True, timeout=2) as conn:
            row = conn.execute(
                """
                SELECT gap_pct FROM market_auctions_history
                WHERE symbol = ? AND trade_date = ? ORDER BY rowid DESC LIMIT 1
                """,
                (symbol_key.upper(), session_date),
            ).fetchone()
        val = _safe_float(row[0]) if row else None
        return round(float(val), 3) if val is not None else None
    except Exception:
        return None


def _read_option_net_premium_flow(symbol_key: str, session_date: str, db_path: Any) -> Optional[float]:
    """Compute observed option signed delta-premium flow from today's per-strike option footprints."""
    p = Path(str(db_path)) if db_path else None
    if p is None or not p.exists():
        return None
    try:
        with sqlite3.connect(f"file:{p.resolve()}?mode=ro", uri=True, timeout=3) as conn:
            rows = conn.execute(
                """
                SELECT instrument_key, SUM(delta * close)
                FROM footprint_bars_5m
                WHERE symbol = ? AND session_date = ? AND instrument_key != ?
                GROUP BY instrument_key
                """,
                (symbol_key.upper(), session_date, f"{symbol_key.upper()}-FUT"),
            ).fetchall()
        if not rows:
            return None
        total = 0.0
        for ikey, val in rows:
            if val is None:
                continue
            k_u = str(ikey).upper()
            if "-CE-" in k_u:
                total += float(val)
            elif "-PE-" in k_u:
                total -= float(val)
        return round(total, 2)
    except Exception:
        return None


def _detect_equal_extremes(bars: List[Candle], tol_pts: float) -> Tuple[List[float], List[float]]:
    """Detect clustered equal highs (EQH) / equal lows (EQL) across closed intraday bars."""
    if len(bars) < 6 or tol_pts <= 0:
        return [], []
    highs = sorted(b.high for b in bars if b.is_closed)
    lows = sorted(b.low for b in bars if b.is_closed)
    eqh: List[float] = []
    eql: List[float] = []
    # Keep top cluster highs (at least 2 distinct bars within tol_pts)
    top_h = highs[-1]
    if sum(1 for h in highs if abs(top_h - h) <= tol_pts) >= 2:
        eqh.append(round(top_h, 2))
    bot_l = lows[0]
    if sum(1 for lo in lows if abs(lo - bot_l) <= tol_pts) >= 2:
        eql.append(round(bot_l, 2))
    return eqh, eql


def _read_heavyweights_breadth(symbol_key: str) -> float:
    """Compute breadth ratio (-1.0..+1.0) from Nifty-50 heavyweights (scoped to NIFTY only)."""
    if symbol_key != "NIFTY":
        return 0.0
    cache_path = ROOT / "data" / ".cache" / "last_heavyweight_snap.json"
    if not cache_path.exists():
        return 0.0
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        rows = data.get("rows") if isinstance(data, dict) else data
        if not isinstance(rows, list) or not rows:
            return 0.0
        adv = dec = tot = 0
        for r in rows:
            if not isinstance(r, dict):
                continue
            pct = _safe_float(r.get("pct"))
            if pct is None:
                continue
            tot += 1
            if pct > 0:
                adv += 1
            elif pct < 0:
                dec += 1
        return round((adv - dec) / tot, 3) if tot > 0 else 0.0
    except Exception:
        return 0.0


def _read_intraday_futures_oi_delta(symbol_key: str, session_date: str) -> Optional[float]:
    try:
        from app.futures_buildup import futures_intraday_dir_for
        for src in ("dhan", "nse"):
            p = futures_intraday_dir_for(src) / symbol_key / f"{session_date}.csv"
            if not p.exists():
                continue
            with p.open("r", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            ois = [_safe_float(r.get("agg_oi") or r.get("oi")) for r in rows]
            ois = [v for v in ois if v is not None]
            if len(ois) >= 2:
                return round(ois[-1] - ois[0], 2)
    except Exception:
        pass
    return None


def _age_seconds_from_fetched(val: Any, now_dt: datetime) -> float:
    """Compute non-negative age in seconds from datetime, ISO string, or epoch."""
    if isinstance(val, datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        return max(0.0, (now_dt.astimezone(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds())
    if isinstance(val, (int, float)) and math.isfinite(val):
        return max(0.0, now_dt.timestamp() - float(val))
    if isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return max(0.0, (now_dt.astimezone(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds())
        except Exception:
            pass
    return 999.0


class CockpitWorkflowAdapter:
    """Builds enriched ``MarketSnapshot`` objects directly from live cockpit caches/stores."""

    def __init__(self, engine: IntradayWorkflowEngine) -> None:
        self.engine = engine
        self.wall_tracker = SyntheticWallTracker()
        self._daily_hist_cache: Dict[Tuple[str, str], Tuple[List[Candle], List[Candle], List[Candle], Optional[float]]] = {}
        self._open_iv_cache: Dict[Tuple[str, str], float] = {}
        self._sentinel_oi_miss_ts: Dict[Tuple[str, str], float] = {}
        self._last_wall_ts: Dict[Tuple[str, str], int] = {}

    def build_snapshot_from_cockpit(self, symbol: IndexSymbol | str) -> Optional[MarketSnapshot]:
        key = config.index_key(symbol.value if isinstance(symbol, IndexSymbol) else str(symbol))
        sym = IndexSymbol(key)
        spec = self.engine.config.spec_for(sym)
        now_ist = datetime.now(IST)
        now_ep = time.time()
        s_date = now_ist.date().isoformat()

        # 1. Spot & Futures prices + REAL age from orderbook_tape.last_trade_ltp_with_ts
        spot_px: Optional[float] = None
        fut_px: Optional[float] = None
        fut_age = 999.0
        try:
            from app import spot_ticker
            q = spot_ticker.latest_quote(key)
            if isinstance(q, dict):
                spot_px = _safe_float(q.get("spot") or q.get("ltp") or q.get("price"))
        except Exception:
            pass
        try:
            from app import orderbook_tape
            fut_key = orderbook_tape.fut_instrument_key(key)
            ltp_pair = orderbook_tape.last_trade_ltp_with_ts(fut_key)
            if ltp_pair is not None:
                fut_px = _safe_float(ltp_pair[0])
                fut_age = max(0.0, now_ep - float(ltp_pair[1]))
        except Exception:
            pass

        # 2. Options Context pinned to explicit expiry window (default "weekly"; NEVER latest_any_window!)
        pinned_window = str(getattr(config, "WORKFLOW_OPTIONS_WINDOW", "weekly") or "weekly").strip()
        opts = OptionsContext(is_stale=True, age_seconds=999.0, options_window=None)
        try:
            from app import live_fetcher
            rec = live_fetcher.latest(key, window=pinned_window)
            dash = rec.get("data") if isinstance(rec, dict) else rec
            if dash is not None:
                fetched_val = getattr(dash, "fetched_at", None) or (rec.get("fetched") if isinstance(rec, dict) else None)
                age_s = _age_seconds_from_fetched(fetched_val, now_ist)
                rv = getattr(dash, "view", None)
                lv = getattr(dash, "levels", None)
                if spot_px is None:
                    spot_px = _safe_float(getattr(rv, "spot", None) or getattr(lv, "spot", None))
                chain_spot = _safe_float(getattr(lv, "spot", None) or getattr(rv, "spot", None) or spot_px) or 0.0
                # Zero-safe lookup: preserve a true 0.0 book instead of treating it as missing via `or`
                rv_gex = getattr(rv, "total_net_gex", None) if rv is not None else None
                lv_gex = getattr(lv, "total_net_gex", None) if lv is not None else None
                net_gex = _safe_float(rv_gex if rv_gex is not None else lv_gex)
                gk = _compute_signed_bs_greeks(
                    getattr(dash, "contracts", None),
                    chain_spot,
                    spec.lot_size,
                    now_ist,
                    parity_fits=getattr(lv, "parity_fits", None),
                )
                # DashboardData stores atm_iv on dash.levels (NOT dash directly)
                atm_iv_raw = _safe_float(getattr(lv, "atm_iv", None) if lv is not None else None)
                atm_iv_pct = (_norm_iv_decimal(atm_iv_raw) * 100.0) if _norm_iv_decimal(atm_iv_raw) else gk["atm_iv_pct"]
                iv_chg_open = 0.0
                if atm_iv_pct is not None and atm_iv_pct > 0:
                    ok_key = (key, s_date)
                    if ok_key not in self._open_iv_cache:
                        self._open_iv_cache = {k: v for k, v in self._open_iv_cache.items() if k[1] == s_date}
                        persisted_open_iv: Optional[float] = None
                        if self.engine.store is not None:
                            try:
                                saved_st = self.engine.store.load_session_state(sym, s_date)
                                if isinstance(saved_st, dict):
                                    persisted_open_iv = _safe_float(saved_st.get("open_atm_iv"))
                            except Exception:
                                pass
                        base_iv = persisted_open_iv if (persisted_open_iv and persisted_open_iv > 0) else float(atm_iv_pct)
                        self._open_iv_cache[ok_key] = base_iv
                        if persisted_open_iv is None and self.engine.store is not None:
                            try:
                                cur_st = self.engine.store.load_session_state(sym, s_date)
                                merged = dict(cur_st) if isinstance(cur_st, dict) else {}
                                merged["open_atm_iv"] = round(base_iv, 2)
                                self.engine.store.save_session_state(sym, s_date, merged)
                            except Exception:
                                pass
                    iv_chg_open = round(float(atm_iv_pct) - self._open_iv_cache[ok_key], 2)

                # Reuse analytics.iv_skew.skew_25delta (always returns decimals)
                front_iv_pct: Optional[float] = None
                back_iv_pct: Optional[float] = None
                put_call_skew_pct: Optional[float] = None
                try:
                    from analytics.iv_skew import skew_25delta
                    sk = skew_25delta(getattr(dash, "contracts", None), float(chain_spot))
                    if isinstance(sk, dict):
                        nf = _norm_iv_decimal(_safe_float(sk.get("near_atm_iv")))
                        nb = _norm_iv_decimal(_safe_float(sk.get("next_atm_iv")))
                        front_iv_pct = round(nf * 100.0, 2) if nf else None
                        back_iv_pct = round(nb * 100.0, 2) if nb else None
                        sk_raw = _safe_float(sk.get("skew_25d"))
                        if sk_raw is not None:
                            # skew_25d is ALWAYS a decimal (put_iv - call_iv) in analytics.iv_skew
                            put_call_skew_pct = round(sk_raw * 100.0, 2)
                except Exception as exc:
                    log.debug("skew_25delta skipped for %s: %s", key, exc)

                is_exp = False
                try:
                    from data.expiry import next_monthly_expiry, next_weekly_expiry
                    # Signature is (ref: date, exchange: str = "NSE")
                    nx = (
                        next_weekly_expiry(now_ist.date(), spec.exchange)
                        if spec.has_weekly
                        else next_monthly_expiry(now_ist.date(), spec.exchange)
                    )
                    is_exp = (nx == now_ist.date())
                except Exception as exc:
                    log.debug("expiry check failed for %s: %s", key, exc)

                gex_0dte = gk["gex_0dte"] if (spec.has_weekly or is_exp) else None
                # Same-pass ex-0DTE book (never subtract mismatched rv.total_net_gex - gex_0dte!)
                all_minus_0dte = gk["gex_ex_0dte"] if (gex_0dte is not None and gk["gex_ex_0dte"] is not None) else None

                def _pos_level(v: Any) -> Optional[float]:
                    fv = _safe_float(v)
                    return fv if (fv is not None and fv > 0) else None

                oi_stale_flag = bool(getattr(lv, "oi_stale", False)) if lv is not None else False
                is_degraded_flag = bool(getattr(dash, "is_degraded", False))
                real_oi_ts = getattr(lv, "oi_timestamp", None) if lv is not None else None
                oi_ts_str = (
                    real_oi_ts.isoformat() if isinstance(real_oi_ts, datetime)
                    else str(real_oi_ts) if real_oi_ts
                    else (fetched_val.isoformat() if isinstance(fetched_val, datetime) else str(fetched_val) if fetched_val else None)
                )

                opts = OptionsContext(
                    net_gex=net_gex,
                    gex_0dte=gex_0dte,
                    all_minus_0dte_gex=all_minus_0dte,
                    net_dex=_safe_float(getattr(rv, "total_net_dex", None)),
                    gamma_flip=_pos_level(getattr(rv, "flip", None)),
                    call_wall=_pos_level(getattr(rv, "call_wall", None)),
                    put_wall=_pos_level(getattr(rv, "put_wall", None)),
                    magnet=_pos_level(getattr(rv, "magnet", None)),
                    charm_net=gk["charm"],
                    vanna_net=gk["vanna"],
                    atm_iv=round(atm_iv_pct, 2) if atm_iv_pct is not None else None,
                    iv_change_since_open=iv_chg_open,
                    front_iv=front_iv_pct,
                    back_iv=back_iv_pct,
                    put_call_skew=put_call_skew_pct,
                    dte_days=gk["dte_days"],
                    is_expiry_day=is_exp,
                    book_flip_conflict=bool(getattr(rv, "conflict", False)),
                    gex_dex_conflict=bool(getattr(rv, "dex_conflict", False)),
                    is_stale=(net_gex is None or age_s > self.engine.config.options_stale_limit_sec or oi_stale_flag or is_degraded_flag),
                    age_seconds=round(age_s, 1),
                    oi_timestamp=oi_ts_str,
                    options_window=pinned_window,
                )
        except Exception as exc:
            log.debug("live_fetcher read skipped for %s: %s", key, exc)

        if spot_px is None or spot_px <= 0:
            return None

        # 3. Closed 5m Futures Footprint bars + cells_json + prior-day VP (filter <= 15:30 cash close)
        recent_5m: List[Candle] = []
        cvd_series: List[float] = []
        latest_fp: Optional[FootprintBar] = None
        pd_vah: Optional[float] = None
        pd_poc: Optional[float] = None
        pd_val: Optional[float] = None
        pd_high: Optional[float] = None
        pd_low: Optional[float] = None
        bin_pts_fp = 5.0 if key == "NIFTY" else 20.0
        try:
            from app import footprint, orderbook_tape
            footprint.ensure_schema()
            fut_key = orderbook_tape.fut_instrument_key(key)
            bin_pts_fp = footprint.default_bin_pts(key, "FUT")
            with sqlite3.connect(str(footprint._DB_PATH), timeout=5) as conn:
                conn.row_factory = sqlite3.Row
                prev_row = conn.execute(
                    """
                    SELECT session_date FROM footprint_bars_5m
                    WHERE instrument_key = ? AND session_date < ? AND bin_pts = ?
                    GROUP BY session_date ORDER BY session_date DESC LIMIT 1
                    """,
                    (fut_key, s_date, bin_pts_fp),
                ).fetchone()
                if prev_row:
                    p_rows = conn.execute(
                        """
                        SELECT bar_ts, open, high, low, close, tot_vol
                        FROM footprint_bars_5m
                        WHERE instrument_key = ? AND session_date = ? AND bin_pts = ?
                        ORDER BY bar_ts ASC
                        """,
                        (fut_key, str(prev_row["session_date"]), bin_pts_fp),
                    ).fetchall()
                    pd_bars = [
                        Candle(
                            timestamp=datetime.fromtimestamp(int(pr["bar_ts"]), IST),
                            open=float(pr["open"]),
                            high=float(pr["high"]),
                            low=float(pr["low"]),
                            close=float(pr["close"]),
                            volume=float(pr["tot_vol"]),
                            is_closed=True,
                        )
                        for pr in p_rows
                    ]
                    if pd_bars:
                        pd_high = round(max(b.high for b in pd_bars), 2)
                        pd_low = round(min(b.low for b in pd_bars), 2)
                    pd_vah, pd_poc, pd_val = compute_prior_day_vp_from_bars(pd_bars, bin_pts_fp)

                rows = conn.execute(
                    """
                    SELECT bar_ts, open, high, low, close, bar_poc, delta, tot_vol, cvd, cells_json
                    FROM footprint_bars_5m
                    WHERE instrument_key = ? AND session_date = ? AND bin_pts = ?
                    ORDER BY bar_ts ASC
                    """,
                    (fut_key, s_date, bin_pts_fp),
                ).fetchall()
            closed_rows = []
            for r in rows:
                b_ts = int(r["bar_ts"])
                if (b_ts + 300) > int(now_ep):
                    continue
                b_dt = datetime.fromtimestamp(b_ts, IST)
                # Enforce <= 15:30 cash close cutoff on intraday footprint bars
                if (b_dt.hour, b_dt.minute) >= (15, 30):
                    continue
                closed_rows.append(r)
            for r in closed_rows[-80:]:
                bts = datetime.fromtimestamp(int(r["bar_ts"]), IST)
                recent_5m.append(
                    Candle(
                        timestamp=bts,
                        open=float(r["open"]),
                        high=float(r["high"]),
                        low=float(r["low"]),
                        close=float(r["close"]),
                        volume=float(r["tot_vol"]),
                        is_closed=True,
                    )
                )
                cvd_series.append(float(r["cvd"]))
            if closed_rows:
                last_r = closed_rows[-1]
                latest_fp = enrich_footprint_bar(
                    timestamp=to_ist_naive(datetime.fromtimestamp(int(last_r["bar_ts"]), IST)),
                    open_px=float(last_r["open"]),
                    high_px=float(last_r["high"]),
                    low_px=float(last_r["low"]),
                    close_px=float(last_r["close"]),
                    total_volume=float(last_r["tot_vol"]),
                    bar_delta=float(last_r["delta"]),
                    candle_poc=float(last_r["bar_poc"]),
                    cells_raw=last_r["cells_json"],
                    bin_pts=bin_pts_fp,
                    lot_size=spec.lot_size,
                    is_closed=True,
                )
                # Enrich with real institutional print/burst from synced big_money.db
                bm_side, bm_qty, bm_zone = _read_big_money_bubble(
                    key, s_date, int(last_r["bar_ts"]),
                    float(last_r["open"]), float(last_r["high"]),
                    float(last_r["low"]), float(last_r["close"]),
                )
                if bm_side and bm_zone and bm_qty >= float(spec.lot_size * 5):
                    from dataclasses import replace as _dc_replace
                    latest_fp = _dc_replace(
                        latest_fp,
                        big_trade_side=bm_side,
                        big_trade_qty=bm_qty,
                        big_trade_zone=bm_zone,
                    )
        except Exception as exc:
            log.debug("footprint read skipped for %s: %s", key, exc)

        # 4. Real synced sentinel.db fallback for 5m bars / PD VP / naked POCs / OI delta
        naked_pocs: List[float] = []
        sent_oi_delta: Optional[float] = None
        emp_med_range: Optional[float] = None
        try:
            from .historical_loader import (
                load_prior_session_context_from_sentinel,
                load_real_daily_bars,
                load_sentinel_5m_bars_for_day,
                resample_completed_mtf,
            )
            if not recent_5m:
                s_bars, s_cvd, sent_oi_delta = load_sentinel_5m_bars_for_day(key, s_date)
                if s_bars:
                    recent_5m = s_bars[-80:]
                    cvd_series = s_cvd[-80:]
            if pd_vah is None or pd_poc is None or pd_val is None:
                pctx = load_prior_session_context_from_sentinel(key, s_date, bin_pts_fp)
                pd_vah = pd_vah if pd_vah is not None else pctx.get("pd_vah")  # type: ignore[assignment]
                pd_poc = pd_poc if pd_poc is not None else pctx.get("pd_poc")  # type: ignore[assignment]
                pd_val = pd_val if pd_val is not None else pctx.get("pd_val")  # type: ignore[assignment]
                naked_pocs = list(pctx.get("naked_pocs") or [])  # type: ignore[arg-type]
            cache_key = (key, s_date)
            cached = self._daily_hist_cache.get(cache_key)
            if cached is None:
                raw_daily = load_real_daily_bars(key)
                m_bars, w_bars, d_bars = resample_completed_mtf(raw_daily, s_date)
                spans = sorted(b.high - b.low for b in d_bars if b.high > b.low)
                if len(spans) >= 5:
                    mid = len(spans) // 2
                    emp_med_range = round(
                        spans[mid] if len(spans) % 2 == 1 else 0.5 * (spans[mid - 1] + spans[mid]),
                        2,
                    )
                self._daily_hist_cache = {k: v for k, v in self._daily_hist_cache.items() if k[1] == s_date}
                self._daily_hist_cache[cache_key] = (m_bars, w_bars, d_bars, emp_med_range)
            else:
                m_bars, w_bars, d_bars, emp_med_range = cached
        except Exception as exc:
            log.debug("historical_loader skipped for %s: %s", key, exc)
            m_bars, w_bars, d_bars = [], [], []

        # 5. 30-min TPO & IB on Futures bars + PD levels + EQH/EQL + archetype + gap %
        dev_vpoc: Optional[float] = None
        if len(recent_5m) >= 5:
            _, dev_vpoc, _ = compute_prior_day_vp_from_bars(recent_5m, bin_pts_fp)
        eqh, eql = _detect_equal_extremes(recent_5m, max(bin_pts_fp, spec.strike_step * 0.25))
        gap_pct = _read_overnight_gap_pct(key, s_date)
        em = (spot_px * (opts.atm_iv / 100.0) / 16.0) if (opts.atm_iv and opts.atm_iv > 0) else None
        profile = ProfileLevels(
            pd_vah=pd_vah,
            pd_poc=pd_poc,
            pd_val=pd_val,
            pd_high=pd_high,
            pd_low=pd_low,
            vpoc=dev_vpoc,
            overnight_gap_pct=gap_pct,
            naked_pocs=naked_pocs,
            equal_highs=eqh,
            equal_lows=eql,
        )
        if recent_5m:
            tpo_sum = analyze_tpo_30m(
                recent_5m,
                bin_pts=bin_pts_fp,
                expected_daily_move=em,
                prior_vah=pd_vah,
                prior_val=pd_val,
            )
            profile = merge_tpo_into_profile(profile, tpo_sum)
            # Wire classify_customer_archetype at developing POC using real TPO & VP histograms
            if tpo_sum.poc is not None and dev_vpoc is not None:
                from dataclasses import replace as _dc_replace
                from .tpo30_and_ib import bucket_to_30m_bars, classify_customer_archetype
                step_b = max(0.5, float(bin_pts_fp))
                poc_bin = round(tpo_sum.poc / step_b)
                tpo_hist: Dict[int, int] = {}
                for tb in bucket_to_30m_bars(recent_5m):
                    lo_k = int(tb.low // step_b)
                    hi_k = int(tb.high // step_b)
                    for k_b in range(lo_k, hi_k + 1):
                        tpo_hist[k_b] = tpo_hist.get(k_b, 0) + 1
                vp_hist: Dict[int, float] = {}
                for b5 in recent_5m:
                    if not b5.is_closed:
                        continue
                    k_b = int(round(b5.close / step_b))
                    vp_hist[k_b] = vp_hist.get(k_b, 0.0) + max(0.0, float(b5.volume))
                tpo_peak = float(max(tpo_hist.values())) if tpo_hist else 0.0
                vp_peak = float(max(vp_hist.values())) if vp_hist else 0.0
                # Allow ±1 bin tolerance around TPO POC
                tpo_at = float(max(tpo_hist.get(poc_bin + d, 0) for d in (-1, 0, 1)))
                vp_at = float(sum(vp_hist.get(poc_bin + d, 0.0) for d in (-1, 0, 1)))
                arch = classify_customer_archetype(
                    tpo_count_at_level=tpo_at,
                    tpo_peak=tpo_peak,
                    vp_at_level=vp_at,
                    vp_peak=vp_peak,
                )
                profile = _dc_replace(profile, archetype_poc=arch)

        # Observed signed option delta-premium flow from today's per-strike option footprints
        try:
            from app import footprint as _fp_mod
            net_prem = _read_option_net_premium_flow(key, s_date, getattr(_fp_mod, "_DB_PATH", None))
            if net_prem is not None:
                from dataclasses import replace as _dc_replace
                opts = _dc_replace(opts, net_premium_flow=net_prem)
        except Exception:
            pass

        # 6. Live DOM synthetic wall events + REAL depth age + REAL slice_count + min_qty floors
        depth_tier = DepthTier.MBP_20 if spec.exchange.upper() == "NSE" else DepthTier.MBP_5
        heatmap_events: List[HeatmapWallEvent] = []
        slice_cnt = 0
        fut_depth_age: Optional[float] = None
        try:
            from app import orderbook_tape
            fut_key = orderbook_tape.fut_instrument_key(key)
            with sqlite3.connect(str(orderbook_tape._DB_PATH), timeout=3) as conn:
                row = conn.execute(
                    "SELECT COUNT(*) FROM orderbook_depth_slices WHERE instrument_key = ? AND session_date = ?",
                    (fut_key, s_date),
                ).fetchone()
                slice_cnt = int(row[0]) if row else 0
            tip = orderbook_tape.latest_orderbook_tip(key, "FUT")
            if isinstance(tip, dict):
                if tip.get("age_s") is not None:
                    fut_depth_age = float(tip["age_s"])
                lvls = int(tip.get("depth_levels") or 0)
                if lvls >= 15:
                    depth_tier = DepthTier.MBP_20
                elif lvls > 0:
                    depth_tier = DepthTier.MBP_5
                if slice_cnt == 0:
                    depth_tier = DepthTier.UNAVAILABLE
                elif slice_cnt < 500:
                    depth_tier = DepthTier.THIN

                # Accumulate prints over the full polling window (NOT just a single 1s slice!)
                wall_key = (key, s_date)
                self._last_wall_ts = {k: v for k, v in self._last_wall_ts.items() if k[1] == s_date}
                since_ep = self._last_wall_ts.get(wall_key, int(now_ep) - 60)
                if since_ep < int(now_ep) - 120:
                    since_ep = int(now_ep) - 120
                self._last_wall_ts[wall_key] = int(now_ep)
                traded_by_px: Dict[float, float] = {}
                try:
                    with sqlite3.connect(str(orderbook_tape._DB_PATH), timeout=3) as pconn:
                        p_rows = pconn.execute(
                            """
                            SELECT prints_json FROM orderbook_depth_slices
                            WHERE instrument_key = ? AND session_date = ? AND ts_epoch > ? AND ts_epoch <= ?
                            """,
                            (fut_key, s_date, since_ep, int(now_ep)),
                        ).fetchall()
                    for (pjson,) in p_rows:
                        if not pjson:
                            continue
                        for pr in (json.loads(pjson) or []):
                            p_px = _safe_float(pr.get("px"))
                            p_q = _safe_float(pr.get("qty")) or 0.0
                            if p_px is not None:
                                rp = round(p_px, 2)
                                traded_by_px[rp] = traded_by_px.get(rp, 0.0) + p_q
                except Exception:
                    for pr in (tip.get("prints") or []):
                        p_px = _safe_float(pr.get("px"))
                        p_q = _safe_float(pr.get("qty")) or 0.0
                        if p_px is not None:
                            rp = round(p_px, 2)
                            traded_by_px[rp] = traded_by_px.get(rp, 0.0) + p_q

                # Enforce real institutional minimum size floors (never alert on 1-lot orders!)
                min_ice_qty = max(float(spec.lot_size * 15), float(spec.iceberg_min_qty) * 0.25)
                min_wall_qty = max(float(spec.lot_size * 20), float(spec.stoprun_min_qty) * 0.5)
                ref_px = fut_px or _safe_float(tip.get("ltp"))
                if ref_px and ref_px > 0 and tip.get("is_live"):
                    self.wall_tracker.prune_symbol(sym, ref_px, max(500.0, spec.strike_step * 20.0))
                    for side_name, rows_key in (("BID", "bids"), ("ASK", "asks")):
                        for lvl in (tip.get(rows_key) or []):
                            px = _safe_float(lvl.get("px"))
                            qty = _safe_float(lvl.get("qty")) or 0.0
                            if px is None:
                                continue
                            ticks_away = int(round(abs(px - ref_px) / max(0.05, spec.tick_size)))
                            ev = self.wall_tracker.evaluate_depth_level(
                                symbol=sym,
                                price=px,
                                side=side_name,
                                visible_qty=qty,
                                traded_qty_at_price=traded_by_px.get(round(px, 2), 0.0),
                                ticks_away=ticks_away,
                                depth_tier=depth_tier,
                                slice_count=slice_cnt,
                                min_iceberg_qty=min_ice_qty,
                                min_wall_qty=min_wall_qty,
                            )
                            if ev is not None:
                                heatmap_events.append(ev)
        except Exception as exc:
            log.debug("orderbook_tape wall check skipped for %s: %s", key, exc)

        # 7. Flow state (VWAP/TWAP/±2σ, RelVol, CVD swings, Intraday OI delta, NIFTY-scoped breadth)
        oi_delta = _read_intraday_futures_oi_delta(key, s_date)
        if oi_delta is None:
            self._sentinel_oi_miss_ts = {k: v for k, v in self._sentinel_oi_miss_ts.items() if k[1] == s_date}
            oi_key = (key, s_date)
            last_miss = self._sentinel_oi_miss_ts.get(oi_key, 0.0)
            if sent_oi_delta is None and (now_ep - last_miss) >= 60.0:
                try:
                    from .historical_loader import load_sentinel_5m_bars_for_day
                    _, _, sent_oi_delta = load_sentinel_5m_bars_for_day(key, s_date)
                except Exception:
                    pass
                if sent_oi_delta is None:
                    self._sentinel_oi_miss_ts[oi_key] = now_ep
            oi_delta = sent_oi_delta
        breadth = _read_heavyweights_breadth(key)
        flow = compute_flow_state_from_bars(
            recent_5m,
            cvd_series,
            futures_oi_change=oi_delta,
            breadth_ratio=breadth,
        )

        return MarketSnapshot(
            symbol=sym,
            timestamp=now_ist,
            spot_price=spot_px,
            futures_price=fut_px,
            futures_feed_age_sec=round(fut_age, 2),
            futures_depth_age_sec=round(fut_depth_age, 2) if fut_depth_age is not None else None,
            depth_tier=depth_tier,
            depth_slice_count=slice_cnt,
            options=opts,
            profile=profile,
            flow=flow,
            latest_footprint=latest_fp,
            recent_5m_bars=recent_5m,
            monthly_bars=m_bars,
            weekly_bars=w_bars,
            daily_bars=d_bars,
            heatmap_events=heatmap_events,
            active_trades=(
                self.engine.store.load_open_trades(sym)
                if self.engine.store is not None
                else []
            ),
            closed_trade_r_results=(
                self.engine.store.load_closed_r_results(sym)
                if self.engine.store is not None
                else []
            ),
            empirical_median_range_pts=emp_med_range,
        )

    def refresh_symbol(self, symbol: IndexSymbol | str) -> List[NotificationEvent]:
        snap = self.build_snapshot_from_cockpit(symbol)
        if snap is None:
            return []
        return self.engine.process_snapshot(snap)

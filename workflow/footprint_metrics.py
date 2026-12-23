"""Pure footprint cell-matrix analyzer reusing app.footprint._compute_imbalances."""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.footprint import _compute_imbalances

from .models import Candle, FlowState, FootprintBar


def parse_cells(cells_raw: Any) -> Dict[float, List[int]]:
    """Parse ``cells_json`` (str or dict) into ``{price: [bid_vol, ask_vol]}``."""
    data = cells_raw
    if isinstance(cells_raw, str):
        try:
            data = json.loads(cells_raw)
        except Exception:
            return {}
    if not isinstance(data, dict):
        return {}
    out: Dict[float, List[int]] = {}
    for px_s, vals in data.items():
        try:
            px = round(float(px_s), 2)
            bv = max(0, int(vals[0]))
            av = max(0, int(vals[1]))
            out[px] = [bv, av]
        except Exception:
            continue
    return out


def _max_consecutive_run(sorted_prices: List[float], bin_pts: float) -> int:
    if not sorted_prices:
        return 0
    best = 1
    cur = 1
    tol = max(0.01, float(bin_pts) * 0.25)
    for i in range(1, len(sorted_prices)):
        if abs((sorted_prices[i] - sorted_prices[i - 1]) - float(bin_pts)) <= tol:
            cur += 1
            if cur > best:
                best = cur
        else:
            cur = 1
    return best


def enrich_footprint_bar(
    *,
    timestamp: datetime,
    open_px: float,
    high_px: float,
    low_px: float,
    close_px: float,
    total_volume: float,
    bar_delta: float,
    candle_poc: float,
    cells_raw: Any,
    bin_pts: float,
    lot_size: int,
    is_closed: bool = True,
) -> FootprintBar:
    """Build a fully populated ``FootprintBar`` from ``footprint_bars_5m`` row data."""
    cells = parse_cells(cells_raw)
    ask_v = max(0.0, 0.5 * (float(total_volume) + float(bar_delta)))
    bid_v = max(0.0, float(total_volume) - ask_v)

    top_ratio: Optional[float] = None
    bot_ratio: Optional[float] = None
    stacked_buy = 0
    stacked_sell = 0
    vol_all = False
    heavy_bid_low = False
    heavy_ask_high = False
    shrink_asks_top = False
    shrink_bids_bot = False
    tiny_beyond = False

    if cells:
        prices_asc = sorted(cells.keys())
        prices_desc = list(reversed(prices_asc))
        buy_imb, sell_imb = _compute_imbalances(cells, float(bin_pts), int(lot_size))
        stacked_buy = _max_consecutive_run(buy_imb, float(bin_pts))
        stacked_sell = _max_consecutive_run(sell_imb, float(bin_pts))

        row_tots = [cells[p][0] + cells[p][1] for p in prices_asc]
        avg_row = (sum(row_tots) / len(row_tots)) if row_tots else 0.0
        poc_vol = max(row_tots) if row_tots else 0

        # Expected grid count inside [low, high]
        if bin_pts > 0 and high_px >= low_px:
            expected_rows = int(round((high_px - low_px) / bin_pts)) + 1
            vol_all = expected_rows >= 3 and len(prices_asc) >= expected_rows and all(v > 0 for v in row_tots)

        if len(prices_desc) >= 2:
            a_top = cells[prices_desc[0]][1]
            a_2nd = cells[prices_desc[1]][1]
            top_ratio = round(a_2nd / max(1, a_top), 2) if a_2nd > 0 else 0.0
            b_bot = cells[prices_asc[0]][0]
            b_2nd = cells[prices_asc[1]][0]
            bot_ratio = round(b_2nd / max(1, b_bot), 2) if b_2nd > 0 else 0.0

            low_tot = cells[prices_asc[0]][0] + cells[prices_asc[0]][1]
            hi_tot = cells[prices_desc[0]][0] + cells[prices_desc[0]][1]
            heavy_bid_low = avg_row > 0 and b_bot >= 1.4 * max(1, cells[prices_asc[0]][1]) and low_tot >= 1.3 * avg_row
            heavy_ask_high = avg_row > 0 and cells[prices_desc[0]][0] <= a_top and hi_tot >= 1.3 * avg_row
            tiny_beyond = poc_vol > 0 and (min(low_tot, hi_tot) <= 0.15 * poc_vol)

        if len(prices_desc) >= 3:
            shrink_asks_top = (
                cells[prices_desc[0]][1] < cells[prices_desc[1]][1] < cells[prices_desc[2]][1]
            )
            shrink_bids_bot = (
                cells[prices_asc[0]][0] < cells[prices_asc[1]][0] < cells[prices_asc[2]][0]
            )

    return FootprintBar(
        timestamp=timestamp,
        open=float(open_px),
        high=float(high_px),
        low=float(low_px),
        close=float(close_px),
        total_volume=float(total_volume),
        bid_volume=bid_v,
        ask_volume=ask_v,
        bar_delta=float(bar_delta),
        candle_poc=float(candle_poc),
        top_ratio=top_ratio,
        bottom_ratio=bot_ratio,
        stacked_buy_imbalances=stacked_buy,
        stacked_sell_imbalances=stacked_sell,
        volume_at_all_prices=vol_all,
        heavy_bid_at_low=heavy_bid_low,
        heavy_ask_at_high=heavy_ask_high,
        shrinking_asks_to_top=shrink_asks_top,
        shrinking_bids_to_bottom=shrink_bids_bot,
        tiny_volume_beyond_extreme=tiny_beyond,
        is_closed=is_closed,
    )


def compute_vwap_twap_and_relvol(
    bars: List[Candle],
    *,
    local_window: int = 12,
) -> Dict[str, Optional[float]]:
    """Compute Futures VWAP, TWAP, ±1σ/±2σ bands, and relative volume strictly from closed bars."""
    closed = [b for b in bars if b.is_closed and b.volume >= 0]
    if not closed:
        return {
            "vwap": None, "twap": None,
            "vwap_upper_1sd": None, "vwap_lower_1sd": None,
            "vwap_upper_2sd": None, "vwap_lower_2sd": None,
            "relative_volume": 1.0,
        }
    tps = [(b.high + b.low + b.close) / 3.0 for b in closed]
    vols = [max(0.0, b.volume) for b in closed]
    twap = sum(tps) / len(tps)
    tot_v = sum(vols)
    if tot_v > 0:
        vwap = sum(tp * v for tp, v in zip(tps, vols)) / tot_v
        var = sum(v * (tp - vwap) ** 2 for tp, v in zip(tps, vols)) / tot_v
        sd = math.sqrt(max(0.0, var))
    else:
        vwap = twap
        sd = 0.0

    rel_vol = 1.0
    if len(vols) >= 2:
        lookback = vols[max(0, len(vols) - 1 - local_window) : -1]
        base = (sum(lookback) / len(lookback)) if lookback else 0.0
        if base > 0:
            rel_vol = round(vols[-1] / base, 2)

    bands_ready = len(closed) >= 3 and sd > 0.0
    return {
        "vwap": round(vwap, 2),
        "twap": round(twap, 2),
        "vwap_upper_1sd": round(vwap + sd, 2) if bands_ready else None,
        "vwap_lower_1sd": round(vwap - sd, 2) if bands_ready else None,
        "vwap_upper_2sd": round(vwap + 2.0 * sd, 2) if bands_ready else None,
        "vwap_lower_2sd": round(vwap - 2.0 * sd, 2) if bands_ready else None,
        "relative_volume": rel_vol,
    }


def swing_trend_pair(values: List[float], window: int = 3) -> Optional[str]:
    """Classify latest swing comparison as HH/HL/LH/LL from two half-windows."""
    if len(values) < max(4, window * 2):
        return None
    prev = values[-window * 2 : -window]
    curr = values[-window:]
    p_hi, c_hi = max(prev), max(curr)
    p_lo, c_lo = min(prev), min(curr)
    if c_hi > p_hi and c_lo >= p_lo:
        return "HH"
    if c_lo < p_lo and c_hi <= p_hi:
        return "LL"
    if c_hi < p_hi:
        return "LH"
    if c_lo > p_lo:
        return "HL"
    return None


def compute_flow_state_from_bars(
    bars: List[Candle],
    cvd_series: List[float],
    *,
    futures_oi_change: Optional[float] = None,
    breadth_ratio: float = 0.0,
) -> FlowState:
    vw = compute_vwap_twap_and_relvol(bars)
    closes = [b.close for b in bars if b.is_closed]
    return FlowState(
        vwap=vw["vwap"],
        twap=vw["twap"],
        vwap_upper_1sd=vw["vwap_upper_1sd"],
        vwap_lower_1sd=vw["vwap_lower_1sd"],
        vwap_upper_2sd=vw["vwap_upper_2sd"],
        vwap_lower_2sd=vw["vwap_lower_2sd"],
        cvd_current=float(cvd_series[-1]) if cvd_series else None,
        cvd_swing_trend=swing_trend_pair(cvd_series),
        price_swing_trend=swing_trend_pair(closes),
        futures_oi_change=futures_oi_change,
        relative_volume=float(vw["relative_volume"] or 1.0),
        breadth_ratio=float(breadth_ratio),
    )


def compute_prior_day_vp_from_bars(bars: List[Candle], bin_pts: float) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """Compute ``(pd_vah, pd_poc, pd_val)`` reusing ``analytics.volume_profile.volume_histogram``."""
    if not bars:
        return None, None, None
    try:
        from analytics.volume_profile import volume_histogram
        rows = [{"high": b.high, "low": b.low, "close": b.close, "volume": max(1.0, b.volume)} for b in bars]
        hist = volume_histogram(rows, bin_pts=float(bin_pts))
        if hist:
            return round(float(hist["vah"]), 2), round(float(hist["vpoc"]), 2), round(float(hist["val"]), 2)
    except Exception:
        pass
    return None, None, None

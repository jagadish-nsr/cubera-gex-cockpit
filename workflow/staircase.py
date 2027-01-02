"""Staircase Rule (One-Time Framing), Balance Ping-Pong Walls, and 3-Layer Radar.

Source: @Skydweller.trades 68IXpd8yOdE & 05_staircase_rule_implementation_plan.md.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence

from .models import BarSignal, Candle, RadarVerdict, TimeframeRegime


@dataclass(frozen=True)
class TimeframeState:
    regime: TimeframeRegime
    last_signal: Optional[BarSignal]
    last_step_dir: Optional[str]
    consecutive_pauses: int
    wall_high: Optional[float]
    wall_low: Optional[float]
    zone: str  # "TREND_ACTIVE" | "NEAR_TOP_WALL" | "NEAR_BOTTOM_WALL" | "MIDDLE_NO_TRADE"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "regime": self.regime.value,
            "last_signal": self.last_signal.value if self.last_signal else None,
            "last_step_dir": self.last_step_dir,
            "consecutive_pauses": self.consecutive_pauses,
            "wall_high": self.wall_high,
            "wall_low": self.wall_low,
            "zone": self.zone,
        }


@dataclass(frozen=True)
class RadarReport:
    verdict: RadarVerdict
    allowed_direction: str     # "BUYER_ONLY" | "SELLER_ONLY" | "WALLS_ONLY"
    size_multiplier: float     # 1.0 aligned, 0.5 mixed
    monthly: TimeframeState
    weekly: TimeframeState
    daily: TimeframeState
    summary: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "verdict": self.verdict.value,
            "allowed_direction": self.allowed_direction,
            "size_multiplier": self.size_multiplier,
            "monthly": self.monthly.to_dict(),
            "weekly": self.weekly.to_dict(),
            "daily": self.daily.to_dict(),
            "summary": self.summary,
        }


def _is_valid_candle(c: Candle) -> bool:
    return (
        c.is_closed
        and math.isfinite(c.open)
        and math.isfinite(c.high)
        and math.isfinite(c.low)
        and math.isfinite(c.close)
        and c.high >= c.low
    )


def classify_bar(prev: Candle, curr: Candle) -> BarSignal:
    """Classify two consecutive completed candles via strict Staircase inequalities."""
    if not prev.is_closed or not curr.is_closed:
        raise ValueError("Staircase rule requires completed (is_closed=True) candles.")
    if not _is_valid_candle(prev) or not _is_valid_candle(curr):
        raise ValueError("Staircase rule encountered non-finite or inverted OHLC values.")

    if curr.high > prev.high and curr.low > prev.low and curr.close > prev.high:
        return BarSignal.STEP_UP
    if curr.high < prev.high and curr.low < prev.low and curr.close < prev.low:
        return BarSignal.STEP_DOWN
    return BarSignal.PAUSE


def analyze_timeframe(
    candles: Sequence[Candle],
    *,
    balance_pause_threshold: int = 3,
    confirm_closes: int = 2,
    edge_pct: float = 0.15,
    current_price: Optional[float] = None,
) -> TimeframeState:
    closed = [c for c in candles if _is_valid_candle(c)]
    if len(closed) < 2:
        last_close = closed[-1] if closed else None
        return TimeframeState(
            regime=TimeframeRegime.BALANCE,
            last_signal=None,
            last_step_dir=None,
            consecutive_pauses=0,
            wall_high=last_close.high if last_close else None,
            wall_low=last_close.low if last_close else None,
            zone="MIDDLE_NO_TRADE",
        )

    last_step_dir: Optional[str] = None
    consecutive_pauses = 0
    last_signal: Optional[BarSignal] = None
    balance_start_idx = 0
    consec_above_wall = 0
    consec_below_wall = 0
    active_wall_high: Optional[float] = None
    active_wall_low: Optional[float] = None

    for idx in range(1, len(closed)):
        curr = closed[idx]
        sig = classify_bar(closed[idx - 1], curr)
        last_signal = sig

        broke_up_wall = False
        broke_dn_wall = False
        in_balance = (
            consecutive_pauses >= balance_pause_threshold
            and active_wall_high is not None
            and active_wall_low is not None
        )
        if in_balance:
            consec_above_wall = consec_above_wall + 1 if curr.close > active_wall_high else 0
            consec_below_wall = consec_below_wall + 1 if curr.close < active_wall_low else 0
            broke_up_wall = consec_above_wall >= confirm_closes
            broke_dn_wall = consec_below_wall >= confirm_closes

        step_up_exit = sig == BarSignal.STEP_UP and (not in_balance or curr.close > active_wall_high)
        step_dn_exit = sig == BarSignal.STEP_DOWN and (not in_balance or curr.close < active_wall_low)

        if step_up_exit or broke_up_wall:
            last_step_dir = "UP"
            consecutive_pauses = 0
            balance_start_idx = idx
            active_wall_high = None
            active_wall_low = None
            consec_above_wall = 0
            consec_below_wall = 0
        elif step_dn_exit or broke_dn_wall:
            last_step_dir = "DOWN"
            consecutive_pauses = 0
            balance_start_idx = idx
            active_wall_high = None
            active_wall_low = None
            consec_above_wall = 0
            consec_below_wall = 0
        else:
            if consecutive_pauses == 0:
                balance_start_idx = max(0, idx - 1)
            consecutive_pauses += 1
            if consecutive_pauses >= balance_pause_threshold and active_wall_high is None:
                window = closed[balance_start_idx : idx + 1]
                active_wall_high = max(c.high for c in window)
                active_wall_low = min(c.low for c in window)
            elif active_wall_high is not None and active_wall_low is not None:
                if curr.close <= active_wall_high:
                    active_wall_high = max(active_wall_high, curr.high)
                if curr.close >= active_wall_low:
                    active_wall_low = min(active_wall_low, curr.low)

    if consecutive_pauses == 0 and last_step_dir == "UP":
        regime = TimeframeRegime.TRENDING_UP
    elif consecutive_pauses == 0 and last_step_dir == "DOWN":
        regime = TimeframeRegime.TRENDING_DOWN
    elif consecutive_pauses >= balance_pause_threshold or last_step_dir is None:
        regime = TimeframeRegime.BALANCE
    elif last_step_dir == "UP":
        regime = TimeframeRegime.RESTING_UP
    else:
        regime = TimeframeRegime.RESTING_DOWN

    wall_high: Optional[float] = None
    wall_low: Optional[float] = None
    zone = "TREND_ACTIVE"

    if regime == TimeframeRegime.BALANCE:
        window = closed[balance_start_idx:]
        wall_high = active_wall_high if active_wall_high is not None else max(c.high for c in window)
        wall_low = active_wall_low if active_wall_low is not None else min(c.low for c in window)
        span = wall_high - wall_low
        if current_price is None or not math.isfinite(current_price):
            zone = "UNKNOWN"
        elif span <= 0:
            zone = "MIDDLE_NO_TRADE"
        elif current_price >= wall_high - edge_pct * span:
            zone = "NEAR_TOP_WALL"
        elif current_price <= wall_low + edge_pct * span:
            zone = "NEAR_BOTTOM_WALL"
        else:
            zone = "MIDDLE_NO_TRADE"

    return TimeframeState(
        regime=regime,
        last_signal=last_signal,
        last_step_dir=last_step_dir,
        consecutive_pauses=consecutive_pauses,
        wall_high=wall_high,
        wall_low=wall_low,
        zone=zone,
    )


def _coarse_sign(regime: TimeframeRegime, allow_resting: bool) -> int:
    if regime == TimeframeRegime.TRENDING_UP:
        return 1
    if regime == TimeframeRegime.TRENDING_DOWN:
        return -1
    if allow_resting and regime == TimeframeRegime.RESTING_UP:
        return 1
    if allow_resting and regime == TimeframeRegime.RESTING_DOWN:
        return -1
    return 0


def compute_radar(
    monthly: Sequence[Candle],
    weekly: Sequence[Candle],
    daily: Sequence[Candle],
    *,
    balance_pause_threshold: int = 3,
    confirm_closes: int = 2,
    edge_pct: float = 0.15,
    current_price: Optional[float] = None,
    allow_resting_alignment: bool = False,
) -> RadarReport:
    m_state = analyze_timeframe(
        monthly,
        balance_pause_threshold=balance_pause_threshold,
        confirm_closes=confirm_closes,
        edge_pct=edge_pct,
        current_price=current_price,
    )
    w_state = analyze_timeframe(
        weekly,
        balance_pause_threshold=balance_pause_threshold,
        confirm_closes=confirm_closes,
        edge_pct=edge_pct,
        current_price=current_price,
    )
    d_state = analyze_timeframe(
        daily,
        balance_pause_threshold=balance_pause_threshold,
        confirm_closes=confirm_closes,
        edge_pct=edge_pct,
        current_price=current_price,
    )

    signs = (
        _coarse_sign(m_state.regime, allow_resting_alignment),
        _coarse_sign(w_state.regime, allow_resting_alignment),
        _coarse_sign(d_state.regime, allow_resting_alignment),
    )

    if signs == (1, 1, 1):
        verdict = RadarVerdict.CLEAR_SKY
        allowed = "BUYER_ONLY"
        size_mult = 1.0
    elif signs == (-1, -1, -1):
        verdict = RadarVerdict.STORM
        allowed = "SELLER_ONLY"
        size_mult = 1.0
    else:
        verdict = RadarVerdict.MIXED_WEATHER
        allowed = "WALLS_ONLY"
        size_mult = 0.5

    summary = (
        f"Current(1M)={m_state.regime.value}, Tide(1W)={w_state.regime.value}, "
        f"Wave(1D)={d_state.regime.value} -> {verdict.value} ({allowed})"
    )
    return RadarReport(
        verdict=verdict,
        allowed_direction=allowed,
        size_multiplier=size_mult,
        monthly=m_state,
        weekly=w_state,
        daily=d_state,
        summary=summary,
    )

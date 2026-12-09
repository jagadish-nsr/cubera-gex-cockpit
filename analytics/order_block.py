"""15m order blocks from the impulse bar of a fair value gap.

Definition (agreed with FVG three-bar A, B, C):
  * A BULL FVG (A.high < C.low) → bullish OB = bar B's full range [B.low, B.high]
  * A BEAR FVG (A.low  > C.high) → bearish OB = bar B's full range [B.low, B.high]
The OB is known once C has closed (formed_ts = C.start_ts), same moment as the FVG.

Rules:
  * 15m cash bars only (never *-FUT). Minimum FVG size of one strike (shared with FVG).
  * ACTIVE until a later completed 15m bar trades into the zone (same FILLED rule as FVG).
  * Map zone only. Never a NEXT or CHASE target, never a fade recommendation by itself.
  * Positioning map, not a forecast. Do not read as resting institutional orders.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Sequence

from analytics.fvg import MIN_FVG_STEPS

_BAR_15M = timedelta(minutes=15)


def _sorted_bars(bars: Sequence[Any]) -> list[Any]:
    return sorted(bars, key=lambda b: b.start_ts)


def detect_order_blocks(bars_15m: Sequence[Any], step: float) -> list[dict[str, Any]]:
    """Every 15m OB tied to an FVG of at least ``MIN_FVG_STEPS`` × step."""
    if step <= 0:
        raise ValueError("step must be positive")
    bars = _sorted_bars(bars_15m)
    min_size = MIN_FVG_STEPS * float(step)
    out: list[dict[str, Any]] = []
    for i in range(2, len(bars)):
        a, b, c = bars[i - 2], bars[i - 1], bars[i]
        if c.start_ts - a.start_ts != 2 * _BAR_15M:
            continue
        if b.start_ts - a.start_ts != _BAR_15M:
            continue
        if a.high < c.low:
            direction = "BULL"
            fvg_low, fvg_high = float(a.high), float(c.low)
        elif a.low > c.high:
            direction = "BEAR"
            fvg_low, fvg_high = float(c.high), float(a.low)
        else:
            continue
        if fvg_high - fvg_low < min_size:
            continue
        zone_low, zone_high = float(b.low), float(b.high)
        if zone_high - zone_low < 1e-9:
            continue
        out.append({
            "direction": direction,
            "zone_low": zone_low,
            "zone_high": zone_high,
            "fvg_low": fvg_low,
            "fvg_high": fvg_high,
            "session_date": c.start_ts.strftime("%Y-%m-%d"),
            "formed_ts": c.start_ts.isoformat(),
            "impulse_ts": b.start_ts.isoformat(),
        })
    return out


def fill_ts(
    direction: str,
    zone_low: float,
    zone_high: float,
    formed_ts: datetime,
    bars_15m: Sequence[Any],
) -> str | None:
    """First completed 15m after formation that trades into the OB zone (same as FVG fill)."""
    for b in _sorted_bars(bars_15m):
        if b.start_ts <= formed_ts:
            continue
        if direction == "BULL" and b.low <= zone_high:
            return b.start_ts.isoformat()
        if direction == "BEAR" and b.high >= zone_low:
            return b.start_ts.isoformat()
    return None

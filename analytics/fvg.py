"""15m fair value gaps (three-bar imbalance) on completed cash-index bars.

Definition (three consecutive 15m bars A, B, C; B is the middle bar):
  * BULL gap: A.high < C.low  → zone [A.high, C.low]
  * BEAR gap: A.low  > C.high → zone [C.high, A.low]
The gap is known once C has closed (formed_ts = C.start_ts).

Rules (agreed 2026-12-07):
  * 15m only, cash bars only (never *-FUT).
  * Minimum size of one strike (``MIN_FVG_STEPS`` × step) so the chase list stays readable.
  * ACTIVE until a later completed 15m bar trades into the zone: BULL when low <= zone top,
    BEAR when high >= zone bottom. That is FILLED, not a sweep or run.
  * A FVG is a map zone only. It is never a NEXT or CHASE target.

Positioning map, not a forecast.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Sequence

MIN_FVG_STEPS = 1.0
_BAR_15M = timedelta(minutes=15)


def _sorted_bars(bars: Sequence[Any]) -> list[Any]:
    return sorted(bars, key=lambda b: b.start_ts)


def detect_fvgs(bars_15m: Sequence[Any], step: float) -> list[dict[str, Any]]:
    """Every 15m FVG of at least ``MIN_FVG_STEPS`` × step formed in ``bars_15m``."""
    if step <= 0:
        raise ValueError("step must be positive")
    bars = _sorted_bars(bars_15m)
    min_size = MIN_FVG_STEPS * float(step)
    out: list[dict[str, Any]] = []
    for i in range(2, len(bars)):
        a, c = bars[i - 2], bars[i]
        if c.start_ts - a.start_ts != 2 * _BAR_15M:
            continue  # a missing bar is not a gap
        if a.high < c.low:
            direction, low, high = "BULL", float(a.high), float(c.low)
        elif a.low > c.high:
            direction, low, high = "BEAR", float(c.high), float(a.low)
        else:
            continue
        if high - low < min_size:
            continue
        out.append({
            "direction": direction,
            "zone_low": low,
            "zone_high": high,
            "session_date": c.start_ts.strftime("%Y-%m-%d"),
            "formed_ts": c.start_ts.isoformat(),
        })
    return out


def fill_ts(
    direction: str,
    zone_low: float,
    zone_high: float,
    formed_ts: datetime,
    bars_15m: Sequence[Any],
) -> str | None:
    """Start time of the first completed 15m bar after formation that trades into the zone."""
    for b in _sorted_bars(bars_15m):
        if b.start_ts <= formed_ts:
            continue
        if direction == "BULL" and b.low <= zone_high:
            return b.start_ts.isoformat()
        if direction == "BEAR" and b.high >= zone_low:
            return b.start_ts.isoformat()
    return None

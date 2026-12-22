"""Synthetic Iceberg & Pulled-Wall tracker from Dhan MBP snapshots.

Explicitly models Dhan depth asymmetry (data/dhan_depth20.py):
  * NSE F&O (NIFTY, BANKNIFTY): 20-level MBP (``20L_MBP``).
  * BSE F&O (SENSEX): 5-level Full feed (``5L_MBP``), downgraded to
    ``low_confidence=True`` when thin (<500 slices, matching orderflow_insights.py).
"""

from __future__ import annotations

from typing import Dict, Optional, Tuple

from .models import DepthTier, HeatmapWallEvent, IndexSymbol


class SyntheticWallTracker:
    """Infers synthetic icebergs and pulled walls from consecutive MBP depth snapshots."""

    def __init__(
        self,
        wall_min_qty: float = 5000.0,
        iceberg_ratio: float = 3.0,
        iceberg_min_qty: float = 1000.0,
        thin_slice_threshold: int = 500,
    ) -> None:
        self.wall_min_qty = float(wall_min_qty)
        self.iceberg_ratio = float(iceberg_ratio)
        self.iceberg_min_qty = float(iceberg_min_qty)
        self.thin_slice_threshold = int(thin_slice_threshold)
        self._prev_depth: Dict[Tuple[IndexSymbol, str, float], float] = {}

    def reset_symbol(self, symbol: IndexSymbol) -> None:
        """Clear cached depth levels for ``symbol`` (e.g. on session rollover)."""
        self._prev_depth = {k: v for k, v in self._prev_depth.items() if k[0] != symbol}

    def prune_symbol(self, symbol: IndexSymbol, ref_price: float, max_dist: float) -> None:
        """Drop stale price levels far from ``ref_price`` to bound memory."""
        self._prev_depth = {
            k: v for k, v in self._prev_depth.items()
            if k[0] != symbol or abs(k[2] - ref_price) <= max_dist
        }

    def evaluate_depth_level(
        self,
        *,
        symbol: IndexSymbol,
        price: float,
        side: str,
        visible_qty: float,
        traded_qty_at_price: float,
        ticks_away: int,
        pull_near_ticks: int = 5,
        depth_tier: DepthTier = DepthTier.MBP_20,
        slice_count: int = 1000,
        min_iceberg_qty: Optional[float] = None,
        min_wall_qty: Optional[float] = None,
    ) -> Optional[HeatmapWallEvent]:
        side_u = side.upper()
        key = (symbol, side_u, round(float(price), 2))
        prev_qty = self._prev_depth.get(key, float(visible_qty))
        self._prev_depth[key] = float(visible_qty)

        eff_wall_min = self.wall_min_qty if min_wall_qty is None else float(min_wall_qty)
        eff_ice_min = self.iceberg_min_qty if min_iceberg_qty is None else float(min_iceberg_qty)

        low_conf = depth_tier in (DepthTier.MBP_5, DepthTier.THIN, DepthTier.UNAVAILABLE) or (
            slice_count < self.thin_slice_threshold
        )

        # Pulled wall: >=70% disappeared while <25% traded near price (size >= eff_wall_min)
        if (
            prev_qty >= eff_wall_min
            and visible_qty <= 0.30 * prev_qty
            and traded_qty_at_price < 0.25 * prev_qty
            and ticks_away <= pull_near_ticks
        ):
            return HeatmapWallEvent(
                price=float(price),
                side=side_u,
                visible_qty=float(prev_qty),
                traded_qty=float(traded_qty_at_price),
                status="PULLED",
                ticks_away_when_pulled=int(ticks_away),
                depth_tier=depth_tier,
                low_confidence=low_conf,
            )

        # Synthetic iceberg: heavy traded qty >= k*visible AND >= eff_ice_min while resting holds
        if (
            visible_qty > 0
            and traded_qty_at_price >= eff_ice_min
            and traded_qty_at_price >= self.iceberg_ratio * visible_qty
            and visible_qty >= 0.75 * prev_qty
        ):
            return HeatmapWallEvent(
                price=float(price),
                side=side_u,
                visible_qty=float(visible_qty),
                traded_qty=float(traded_qty_at_price),
                status="ICEBERG",
                is_persistent=True,
                depth_tier=depth_tier,
                low_confidence=low_conf,
            )

        return None

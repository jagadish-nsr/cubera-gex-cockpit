"""commentary/detectors/vwap_dynamics.py — D14 Intraday VWAP & Fair Value Dynamics Detector."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from commentary.config_loader import get_detector_config
from commentary.detectors.base import BaseDetector
from commentary.models import Event, PointInTimeView, StoryState
from commentary.session_bars import futures_basis_price


def _f(extra: dict[str, Any], candle: dict[str, Any] | None, key: str) -> float:
    for src in (extra, candle or {}):
        try:
            val = float(src.get(key) or 0.0)
        except (TypeError, ValueError, AttributeError):
            val = 0.0
        if val > 0.0:
            return val
    return 0.0


class VwapDynamicsDetector(BaseDetector):
    """Detects VWAP defenses, band extensions, and true session ±2σ touches."""

    def __init__(self):
        cfg = get_detector_config("vwap_dynamics") if "vwap_dynamics" in str(get_detector_config) else {}
        cooldown = cfg.get("cooldown_minutes", 15) if isinstance(cfg, dict) else 15
        super().__init__(name="vwap_dynamics", cooldown_minutes=cooldown)
        self._prev_side: int | None = None  # +1 above, -1 below
        self._last_test_ts: datetime | None = None
        # Rising-edge latch for true ±2σ session bands. Clears only inside ±1σ.
        self._last_2sigma_side: str | None = None

    def detect(self, pit_view: PointInTimeView, state: StoryState) -> list[Event]:
        events: list[Event] = []
        spot = pit_view.spot
        extra = pit_view.extra_facts or {}
        last_c = pit_view.candles_1m[-1] if pit_view.candles_1m else None

        # 1. Extract VWAP from extra_facts or candles_1m
        vwap = _f(extra, last_c, "session_vwap") or _f(extra, last_c, "vwap")
        if vwap <= 0.0:
            return events

        # Same basis as the VWAP: the futures close against the futures VWAP. Index spot
        # minus futures VWAP mixed two prices and flipped the sign on 6 cards on 25-Nov.
        px = futures_basis_price(pit_view)
        dist = px - vwap
        curr_side = 1 if dist >= 0 else -1

        # 2. VWAP Hold / Absorption Bounce (Spot dips to within 10 pts of VWAP and holds)
        if abs(dist) <= 12.0 and not self.is_cooling_down(pit_view.as_of, level=vwap):
            self.mark_fired(pit_view.as_of, level=vwap)
            events.append(
                Event(
                    id=f"evt_{int(pit_view.as_of.timestamp())}_VWAP_DEFENSE",
                    ts=pit_view.as_of,
                    type="VWAP_HOLD_BOUNCE",
                    facts={
                        "spot": round(spot, 1),
                        "futures_close": round(px, 1),
                        "basis": "FUT",
                        "vwap": round(vwap, 1),
                        "dist_pts": round(dist, 1),
                        "side": "SUPPORT" if dist >= 0 else "RESISTANCE",
                    },
                    magnitude_sigma=0.55,
                )
            )

        # 3. True session ±2σ touch (Sentinel bar bands). Never invent σ from spot.
        up1 = _f(extra, last_c, "vwap_sigma_1")
        up2 = _f(extra, last_c, "vwap_sigma_2")
        dn1 = _f(extra, last_c, "vwap_lower_1")
        dn2 = _f(extra, last_c, "vwap_lower_2")
        bands_ok = (
            up2 > vwap > dn2
            and up1 >= vwap
            and dn1 <= vwap
            and up2 > up1
            and dn2 < dn1
        )
        if bands_ok:
            if dn1 < px < up1:
                self._last_2sigma_side = None
            elif px >= up2:
                if self._last_2sigma_side != "UPPER" and not self.is_cooling_down(
                    pit_view.as_of, level=up2, min_distance_pts=5.0
                ):
                    self.mark_fired(pit_view.as_of, level=up2)
                    self._last_2sigma_side = "UPPER"
                    events.append(
                        Event(
                            id=f"evt_{int(pit_view.as_of.timestamp())}_VWAP_2SIGMA_UPPER",
                            ts=pit_view.as_of,
                            type="VWAP_2SIGMA_TOUCH",
                            facts={
                                "spot": round(spot, 1),
                                "futures_close": round(px, 1),
                                "basis": "FUT",
                                "vwap": round(vwap, 1),
                                "band": "UPPER",
                                "band_px": round(up2, 1),
                                "sigma_1": round(up1, 1),
                            },
                            magnitude_sigma=0.8,
                        )
                    )
                else:
                    self._last_2sigma_side = "UPPER"
            elif px <= dn2:
                if self._last_2sigma_side != "LOWER" and not self.is_cooling_down(
                    pit_view.as_of, level=dn2, min_distance_pts=5.0
                ):
                    self.mark_fired(pit_view.as_of, level=dn2)
                    self._last_2sigma_side = "LOWER"
                    events.append(
                        Event(
                            id=f"evt_{int(pit_view.as_of.timestamp())}_VWAP_2SIGMA_LOWER",
                            ts=pit_view.as_of,
                            type="VWAP_2SIGMA_TOUCH",
                            facts={
                                "spot": round(spot, 1),
                                "futures_close": round(px, 1),
                                "basis": "FUT",
                                "vwap": round(vwap, 1),
                                "band": "LOWER",
                                "band_px": round(dn2, 1),
                                "sigma_1": round(dn1, 1),
                            },
                            magnitude_sigma=0.8,
                        )
                    )
                else:
                    self._last_2sigma_side = "LOWER"

        # 4. VWAP Overextension (proxy stretch beyond ~0.7× daily σ — kept separate)
        sigma_1d = pit_view.sigma_1d
        if abs(dist) >= max(35.0, sigma_1d * 0.70):
            if not self.is_cooling_down(pit_view.as_of, level=spot):
                self.mark_fired(pit_view.as_of, level=spot)
                direction = "OVERBOUGHT" if dist > 0 else "OVERSOLD"
                events.append(
                    Event(
                        id=f"evt_{int(pit_view.as_of.timestamp())}_VWAP_STRETCH_{direction}",
                        ts=pit_view.as_of,
                        type="VWAP_BAND_EXTENSION",
                        facts={
                            "spot": round(spot, 1),
                            "futures_close": round(px, 1),
                            "basis": "FUT",
                            "vwap": round(vwap, 1),
                            "extension_pts": round(dist, 1),
                            "direction": direction,
                        },
                        magnitude_sigma=0.65,
                    )
                )

        self._prev_side = curr_side
        return events

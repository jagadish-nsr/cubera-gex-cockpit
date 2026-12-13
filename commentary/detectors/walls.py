"""commentary/detectors/walls.py — D2 OI Wall & GEX Shifts Detector."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from commentary.config_loader import get_detector_config
from commentary.detectors.base import BaseDetector
from commentary.models import Event, PointInTimeView, StoryState


# A strike this far from spot is a different book. Sensex at 74,151 with a
# 69,300 wall is that case: price did not "break" a strike four thousand
# points behind it.
_MAX_WALL_VS_SPOT = 0.02

# Break and test events need a live print. Before 09:15 IST spot is the carried-over
# prior close (25-Nov: "Put Wall Broken" at 09:14:50 with spot == prior close).
_OPEN_MIN = 9 * 60 + 15


def _clock_minute(as_of: datetime) -> int:
    return as_of.hour * 60 + as_of.minute


def _wall_near_spot(spot: float, wall: float) -> bool:
    if spot <= 0 or wall <= 0:
        return False
    return abs(wall - spot) / spot <= _MAX_WALL_VS_SPOT


class WallGexShiftDetector(BaseDetector):
    """Detects Wall tests, Wall breaks, Wall migrations, and Gamma Flip crossings."""

    def __init__(self):
        cfg = get_detector_config("walls")
        cooldown = cfg.get("cooldown_minutes", 15)
        super().__init__(name="walls_and_gex", cooldown_minutes=cooldown)
        self.wall_test_sigma_band = cfg.get("wall_test_sigma_band", 0.10)
        self._prev_call_wall: float | None = None
        self._prev_put_wall: float | None = None
        self._prev_flip: float | None = None
        self._prev_gex_sign: int | None = None
        self._tested_walls: set[float] = set()
        self._broken_walls: set[float] = set()
        # The wall the reader last saw on a card. A migration card starts from here, so
        # every "from" matches the previous card's "to" (25-Nov: 4 chains did not link).
        self._shown_cw: float | None = None
        self._shown_pw: float | None = None

    def detect(self, pit_view: PointInTimeView, state: StoryState) -> list[Event]:
        events: list[Event] = []
        spot = pit_view.spot
        cw = pit_view.call_wall
        pw = pit_view.put_wall
        flip = pit_view.gamma_flip
        gex_sign = pit_view.net_gex_sign
        sigma_1d = pit_view.sigma_1d
        test_band_pts = max(10.0, sigma_1d * self.wall_test_sigma_band)

        if self._shown_cw is None and cw:
            self._shown_cw = cw
        if self._shown_pw is None and pw:
            self._shown_pw = pw
        pre_open = _clock_minute(pit_view.as_of) < _OPEN_MIN

        # 1. Wall Migration Check (from the wall last shown, to the new wall)
        if self._shown_cw is not None and _wall_near_spot(spot, cw) and cw != self._shown_cw:
            try:
                from analytics.wall_migration import migration_character
                cw_character = migration_character(
                    old_strike=self._shown_cw, new_strike=cw, spot=spot, side="CALL",
                )
            except Exception:
                cw_character = None
            events.append(
                Event(
                    id=f"evt_{int(pit_view.as_of.timestamp())}_CW_MIGRATION",
                    ts=pit_view.as_of,
                    type="WALL_MIGRATION",
                    facts={
                        "wall_type": "CALL_WALL",
                        "old_strike": self._shown_cw,
                        "new_strike": cw,
                        "spot": spot,
                        "character": cw_character,
                        "dominance_before": getattr(pit_view, "cw_dom", None),
                        "challenger_was": getattr(pit_view, "cw_challenger", None),
                        "expiry": getattr(pit_view, "active_expiry", None),
                    },
                    magnitude_sigma=0.7,
                )
            )
            self._shown_cw = cw
        if self._shown_pw is not None and _wall_near_spot(spot, pw) and pw != self._shown_pw:
            try:
                from analytics.wall_migration import migration_character
                pw_character = migration_character(
                    old_strike=self._shown_pw, new_strike=pw, spot=spot, side="PUT",
                )
            except Exception:
                pw_character = None
            events.append(
                Event(
                    id=f"evt_{int(pit_view.as_of.timestamp())}_PW_MIGRATION",
                    ts=pit_view.as_of,
                    type="WALL_MIGRATION",
                    facts={
                        "wall_type": "PUT_WALL",
                        "old_strike": self._shown_pw,
                        "new_strike": pw,
                        "spot": spot,
                        "character": pw_character,
                        "dominance_before": getattr(pit_view, "pw_dom", None),
                        "challenger_was": getattr(pit_view, "pw_challenger", None),
                        "expiry": getattr(pit_view, "active_expiry", None),
                    },
                    magnitude_sigma=0.7,
                )
            )
            self._shown_pw = pw

        # 2. Gamma Flip Crossing Check
        if self._prev_flip is not None and flip > 0:
            if (self._prev_flip <= spot and flip > spot) or (self._prev_flip >= spot and flip < spot):
                if not self.is_cooling_down(pit_view.as_of, level=flip):
                    self.mark_fired(pit_view.as_of, level=flip)
                    events.append(
                        Event(
                            id=f"evt_{int(pit_view.as_of.timestamp())}_FLIP_CROSS",
                            ts=pit_view.as_of,
                            type="FLIP_LEVEL_CROSS",
                            facts={
                                "spot": spot,
                                "flip_level": flip,
                                "regime": "CALL_HEAVY" if gex_sign > 0 else "PUT_HEAVY",
                            },
                            magnitude_sigma=0.8,
                        )
                    )

        # 3. GEX Regime Shift Check
        if self._prev_gex_sign is not None and gex_sign != self._prev_gex_sign and gex_sign != 0:
            events.append(
                Event(
                    id=f"evt_{int(pit_view.as_of.timestamp())}_GEX_REGIME_CHANGE",
                    ts=pit_view.as_of,
                    type="REGIME_CHANGE",
                    facts={
                        "spot": spot,
                        "old_regime": "CALL_HEAVY" if self._prev_gex_sign > 0 else "PUT_HEAVY",
                        "new_regime": "CALL_HEAVY" if gex_sign > 0 else "PUT_HEAVY",
                        "flip_level": flip,
                    },
                    magnitude_sigma=0.85,
                )
            )

        # 4. Wall Test & Wall Break Checks (live prints only; none before the open)
        # Call Wall Test / Break
        if not pre_open and _wall_near_spot(spot, cw):
            dist_cw = cw - spot
            if dist_cw < -5.0:  # Spot closed above Call Wall
                if cw not in self._broken_walls and not self.is_cooling_down(pit_view.as_of, level=cw):
                    self._broken_walls.add(cw)
                    self.mark_fired(pit_view.as_of, level=cw)
                    events.append(
                        Event(
                            id=f"evt_{int(pit_view.as_of.timestamp())}_CW_BREAK",
                            ts=pit_view.as_of,
                            type="WALL_BREAK",
                            facts={"wall_type": "CALL_WALL", "strike": cw, "spot": spot, "overshoot_pts": round(abs(dist_cw), 1)},
                            magnitude_sigma=1.1,
                        )
                    )
            else:
                if dist_cw > 15.0:
                    self._broken_walls.discard(cw)

                if abs(dist_cw) <= test_band_pts and cw not in self._tested_walls:
                    if not self.is_cooling_down(pit_view.as_of, level=cw):
                        self._tested_walls.add(cw)
                        self.mark_fired(pit_view.as_of, level=cw)
                        events.append(
                            Event(
                                id=f"evt_{int(pit_view.as_of.timestamp())}_CW_TEST",
                                ts=pit_view.as_of,
                                type="WALL_TEST",
                                facts={"wall_type": "CALL_WALL", "strike": cw, "spot": spot, "dist_pts": round(abs(dist_cw), 1)},
                                magnitude_sigma=0.6,
                            )
                        )

        # Put Wall Test / Break
        if not pre_open and _wall_near_spot(spot, pw):
            dist_pw = spot - pw
            if dist_pw < -5.0:  # Spot closed below Put Wall
                if pw not in self._broken_walls and not self.is_cooling_down(pit_view.as_of, level=pw):
                    self._broken_walls.add(pw)
                    self.mark_fired(pit_view.as_of, level=pw)
                    events.append(
                        Event(
                            id=f"evt_{int(pit_view.as_of.timestamp())}_PW_BREAK",
                            ts=pit_view.as_of,
                            type="WALL_BREAK",
                            facts={"wall_type": "PUT_WALL", "strike": pw, "spot": spot, "undershoot_pts": round(abs(dist_pw), 1)},
                            magnitude_sigma=1.1,
                        )
                    )
            else:
                if dist_pw > 15.0:
                    self._broken_walls.discard(pw)

                if abs(dist_pw) <= test_band_pts and pw not in self._tested_walls:
                    if not self.is_cooling_down(pit_view.as_of, level=pw):
                        self._tested_walls.add(pw)
                        self.mark_fired(pit_view.as_of, level=pw)
                        events.append(
                            Event(
                                id=f"evt_{int(pit_view.as_of.timestamp())}_PW_TEST",
                                ts=pit_view.as_of,
                                type="WALL_TEST",
                                facts={"wall_type": "PUT_WALL", "strike": pw, "spot": spot, "dist_pts": round(abs(dist_pw), 1)},
                                magnitude_sigma=0.6,
                            )
                        )

        # Update cache tracking
        self._prev_call_wall = cw
        self._prev_put_wall = pw
        self._prev_flip = flip
        self._prev_gex_sign = gex_sign

        return events

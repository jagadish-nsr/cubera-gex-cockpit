"""tests/test_commentary_new_detectors.py — Unit tests for level-down detectors & session narrative synthesis."""

from __future__ import annotations

import datetime as dt
import pytest

from commentary.models import PointInTimeView, StoryState
from commentary.detectors.secondary_walls import SecondaryWallDetector
from commentary.detectors.pcr_flow import PcrFlowDetector
from commentary.detectors.vwap_dynamics import VwapDynamicsDetector
from commentary.detectors.sector_breadth import SectorBreadthDetector
from commentary.detectors.straddle_decay import StraddleDecayDetector
from commentary.engine import SessionCommentaryEngine

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def test_secondary_wall_detector():
    t0 = dt.datetime(2026, 10, 15, 10, 0, tzinfo=IST)
    state = StoryState(phase="morning")
    det = SecondaryWallDetector()

    pit = PointInTimeView(
        as_of=t0,
        symbol="NIFTY",
        spot=22805.0,
        prior_close=22700.0,
        atm_iv=0.14,
        expected_move_1d=120.0,
        call_wall=23000.0,
        put_wall=22600.0,
        gamma_flip=22750.0,
        max_pain=22800.0,
        net_gex_sign=1,
        extra_facts={
            "call_wall_2": 22800.0,
            "put_wall_2": 22700.0,
        },
    )

    evts = det.detect(pit, state)
    assert any(e.type == "SECONDARY_WALL_TEST" for e in evts)
    sec_evt = next(e for e in evts if e.type == "SECONDARY_WALL_TEST")
    assert sec_evt.facts["strike"] == 22800.0
    assert sec_evt.facts["wall_type"] == "SECONDARY_CALL_WALL"


def test_pcr_flow_detector():
    t0 = dt.datetime(2026, 10, 15, 10, 15, tzinfo=IST)
    state = StoryState(phase="morning")
    det = PcrFlowDetector()

    # Base reading
    pit1 = PointInTimeView(
        as_of=t0,
        symbol="NIFTY",
        spot=22850.0,
        prior_close=22700.0,
        atm_iv=0.14,
        expected_move_1d=120.0,
        call_wall=23000.0,
        put_wall=22700.0,
        gamma_flip=22800.0,
        max_pain=22850.0,
        net_gex_sign=1,
        extra_facts={"pcr": 0.95},
    )
    det.detect(pit1, state)

    # Bullish surge reading
    pit2 = PointInTimeView(
        as_of=t0 + dt.timedelta(minutes=15),
        symbol="NIFTY",
        spot=22900.0,
        prior_close=22700.0,
        atm_iv=0.14,
        expected_move_1d=120.0,
        call_wall=23000.0,
        put_wall=22700.0,
        gamma_flip=22800.0,
        max_pain=22850.0,
        net_gex_sign=1,
        extra_facts={"pcr": 1.22},
    )
    evts2 = det.detect(pit2, state)
    assert any(e.type == "PCR_SHIFT" for e in evts2)
    pcr_evt = next(e for e in evts2 if e.type == "PCR_SHIFT")
    assert pcr_evt.facts["direction"] == "BULLISH"
    assert pcr_evt.facts["new_pcr"] == 1.22


def test_vwap_dynamics_detector():
    t0 = dt.datetime(2026, 10, 15, 11, 0, tzinfo=IST)
    state = StoryState(phase="morning")
    det = VwapDynamicsDetector()

    # VWAP Defense
    pit = PointInTimeView(
        as_of=t0,
        symbol="NIFTY",
        spot=22915.0,
        prior_close=22800.0,
        atm_iv=0.14,
        expected_move_1d=120.0,
        call_wall=23000.0,
        put_wall=22700.0,
        gamma_flip=22850.0,
        max_pain=22900.0,
        net_gex_sign=1,
        extra_facts={"session_vwap": 22910.0},
    )
    evts = det.detect(pit, state)
    assert any(e.type == "VWAP_HOLD_BOUNCE" for e in evts)


def _vwap_2sigma_view(as_of, close, *, spot=None, bands=True):
    vwap = 24500.0
    up1, up2 = 24540.0, 24580.0
    dn1, dn2 = 24460.0, 24420.0
    bar = {
        "start_ts": as_of.isoformat(),
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 1000.0,
        "vwap": vwap,
    }
    extra = {"session_vwap": vwap, "vwap": vwap}
    if bands:
        bar.update(
            vwap_sigma_1=up1,
            vwap_sigma_2=up2,
            vwap_lower_1=dn1,
            vwap_lower_2=dn2,
        )
        extra.update(
            vwap_sigma_1=up1,
            vwap_sigma_2=up2,
            vwap_lower_1=dn1,
            vwap_lower_2=dn2,
        )
    return PointInTimeView(
        as_of=as_of,
        symbol="NIFTY",
        spot=float(spot if spot is not None else close),
        prior_close=24400.0,
        atm_iv=0.14,
        expected_move_1d=80.0,
        call_wall=24700.0,
        put_wall=24300.0,
        gamma_flip=24500.0,
        max_pain=24500.0,
        net_gex_sign=1,
        candles_1m=[bar],
        extra_facts=extra,
    )


def test_vwap_2sigma_no_fire_inside_bands():
    t0 = dt.datetime(2026, 12, 16, 11, 0, tzinfo=IST)
    det = VwapDynamicsDetector()
    evts = det.detect(_vwap_2sigma_view(t0, 24500.0), StoryState(phase="morning"))
    assert not any(e.type == "VWAP_2SIGMA_TOUCH" for e in evts)


def test_vwap_2sigma_fires_once_on_upper_then_latches():
    t0 = dt.datetime(2026, 12, 16, 11, 5, tzinfo=IST)
    det = VwapDynamicsDetector()
    state = StoryState(phase="morning")
    first = det.detect(_vwap_2sigma_view(t0, 24590.0), state)
    hits = [e for e in first if e.type == "VWAP_2SIGMA_TOUCH"]
    assert len(hits) == 1
    assert hits[0].facts["band"] == "UPPER"
    assert hits[0].facts["band_px"] == 24580.0
    assert hits[0].facts["basis"] == "FUT"
    # Still outside 2σ — no second fire (edge latch).
    second = det.detect(_vwap_2sigma_view(t0 + dt.timedelta(minutes=1), 24600.0), state)
    assert not any(e.type == "VWAP_2SIGMA_TOUCH" for e in second)


def test_vwap_2sigma_refires_after_return_inside_1sigma():
    t0 = dt.datetime(2026, 12, 16, 11, 10, tzinfo=IST)
    det = VwapDynamicsDetector()
    state = StoryState(phase="morning")
    assert any(
        e.type == "VWAP_2SIGMA_TOUCH"
        for e in det.detect(_vwap_2sigma_view(t0, 24590.0), state)
    )
    # Inside ±1σ (but not the 12-pt hold band) clears the latch after cooldown.
    det.detect(_vwap_2sigma_view(t0 + dt.timedelta(minutes=20), 24520.0), state)
    again = det.detect(_vwap_2sigma_view(t0 + dt.timedelta(minutes=21), 24585.0), state)
    hits = [e for e in again if e.type == "VWAP_2SIGMA_TOUCH"]
    assert len(hits) == 1
    assert hits[0].facts["band"] == "UPPER"


def test_vwap_2sigma_lower_band_mirror():
    t0 = dt.datetime(2026, 12, 16, 12, 0, tzinfo=IST)
    det = VwapDynamicsDetector()
    evts = det.detect(_vwap_2sigma_view(t0, 24410.0), StoryState(phase="midday"))
    hits = [e for e in evts if e.type == "VWAP_2SIGMA_TOUCH"]
    assert len(hits) == 1
    assert hits[0].facts["band"] == "LOWER"
    assert hits[0].facts["band_px"] == 24420.0


def test_vwap_2sigma_missing_bands_silent():
    t0 = dt.datetime(2026, 12, 16, 12, 30, tzinfo=IST)
    det = VwapDynamicsDetector()
    # Far from VWAP so proxy stretch may fire; true 2σ must not invent bands.
    evts = det.detect(_vwap_2sigma_view(t0, 24650.0, bands=False), StoryState(phase="midday"))
    assert not any(e.type == "VWAP_2SIGMA_TOUCH" for e in evts)


def test_vwap_2sigma_template_is_minimal():
    from commentary.models import Event
    from commentary.narrator.templates import render_event_template

    evt = Event(
        id="evt_test_2s",
        ts=dt.datetime(2026, 12, 16, 11, 5, tzinfo=IST),
        type="VWAP_2SIGMA_TOUCH",
        facts={
            "futures_close": 24590.0,
            "band": "UPPER",
            "band_px": 24580.0,
            "vwap": 24500.0,
            "basis": "FUT",
        },
        magnitude_sigma=0.8,
    )
    headline, body = render_event_template(evt)
    assert "VWAP 2σ" in headline
    assert "24,590" in headline or "24590" in headline.replace(",", "")
    assert "fade" in body.lower()


def test_sector_breadth_detector():
    t0 = dt.datetime(2026, 10, 15, 11, 30, tzinfo=IST)
    state = StoryState(phase="morning")
    det = SectorBreadthDetector()

    pit = PointInTimeView(
        as_of=t0,
        symbol="NIFTY",
        spot=22950.0,
        prior_close=22800.0,
        atm_iv=0.14,
        expected_move_1d=120.0,
        call_wall=23000.0,
        put_wall=22700.0,
        gamma_flip=22850.0,
        max_pain=22900.0,
        net_gex_sign=1,
        extra_facts={
            "sectors": {
                "rows": [
                    {"name": "Nifty Bank", "change_pct": 1.35},
                    {"name": "Nifty Financial Services", "change_pct": 1.15},
                    {"name": "Nifty Auto", "change_pct": 0.65},
                    {"name": "Nifty IT", "change_pct": -0.45},
                ]
            }
        },
    )
    evts = det.detect(pit, state)
    assert any(e.type == "SECTOR_LEADERSHIP" for e in evts)
    sec_evt = next(e for e in evts if e.type == "SECTOR_LEADERSHIP")
    assert sec_evt.facts["leader"] == "Nifty Bank"


def test_straddle_decay_detector():
    t0 = dt.datetime(2026, 10, 15, 12, 15, tzinfo=IST)
    state = StoryState(phase="midday")
    det = StraddleDecayDetector()

    candles_30m = [
        {"high": 22955.0, "low": 22935.0, "close": 22945.0}
        for _ in range(35)
    ]

    pit = PointInTimeView(
        as_of=t0,
        symbol="NIFTY",
        spot=22945.0,
        prior_close=22800.0,
        atm_iv=0.14,
        expected_move_1d=120.0,
        call_wall=23000.0,
        put_wall=22700.0,
        gamma_flip=22850.0,
        max_pain=22900.0,
        net_gex_sign=1,
        candles_1m=candles_30m,
        extra_facts={
            "straddle_decay": {"current_straddle": 142.0, "decay_pts": 18.0, "decay_pct": 11.2}
        },
    )
    evts = det.detect(pit, state)
    assert any(e.type in ("RANGE_COMPRESSION", "ATM_STRADDLE_DECAY") for e in evts)

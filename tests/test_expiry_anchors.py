"""Hand checks for expiry-desk synthetic anchors and the afternoon box."""
from datetime import datetime, timedelta

from app.expiry_anchors import (
    AFTERNOON_BOX_MIN_SPAN_MIN,
    afternoon_box,
    concentration_distances,
    futures_five_min,
    synthetic_pack,
    two_sided_decay,
)


def test_sensex_synthetic_hand_check():
    # Plan example: K=83500, C=120, P=40 → 83580. Spot 83520 → gap −60.
    # Use last prices (no bid/ask) so the arithmetic is the LTP identity.
    chain = [
        {"strike": 83500.0, "call_ltp": 120.0, "put_ltp": 40.0,
         "call_oi": 10, "put_oi": 8},
        {"strike": 83600.0, "call_ltp": 70.0, "put_ltp": 90.0,
         "call_oi": 12, "put_oi": 9},
    ]
    pack = synthetic_pack(chain, 83520.0)
    assert pack["k"] == 83500.0
    assert pack["forward"] == 83580.0
    assert pack["spot_gap"] == -60.0
    # 83580 is nearer 83600 than 83500.
    assert pack["atm"] == 83600.0
    assert pack["straddle"] == 160.0
    assert pack["straddle_pct"] == round(100.0 * 160.0 / 83580.0, 4)
    assert "DF≈1" in pack["df_note"]


def test_mid_preferred_over_last():
    chain = [{
        "strike": 83500.0,
        "call_ltp": 999.0, "put_ltp": 1.0,
        "call_bid": 118.0, "call_ask": 122.0,
        "put_bid": 38.0, "put_ask": 42.0,
        "call_oi": 1, "put_oi": 1,
    }]
    pack = synthetic_pack(chain, 83500.0)
    # mid call 120, mid put 40 → 83580, not the stale last.
    assert pack["forward"] == 83580.0
    assert pack["call_src"] == "mid"
    assert pack["put_src"] == "mid"


def test_missing_put_is_blank():
    chain = [{"strike": 83500.0, "call_ltp": 120.0, "put_ltp": None}]
    pack = synthetic_pack(chain, 83500.0)
    assert pack["forward"] is None
    assert pack["straddle"] is None
    assert "blank" in pack["note"]


def test_afternoon_box_needs_ninety_minutes():
    t0 = datetime(2026, 12, 17, 13, 0, 0)
    short = [
        {"ts": t0, "fwd": 83500.0},
        {"ts": t0 + timedelta(minutes=40), "fwd": 83540.0},
    ]
    blank = afternoon_box(short, t0 + timedelta(minutes=40))
    assert blank["pts"] is None
    assert str(AFTERNOON_BOX_MIN_SPAN_MIN) in blank["note"]

    long = [
        {"ts": t0, "fwd": 83500.0},
        {"ts": t0 + timedelta(minutes=50), "fwd": 83480.0},
        {"ts": t0 + timedelta(minutes=95), "fwd": 83610.0},
    ]
    box = afternoon_box(long, t0 + timedelta(minutes=95))
    assert box["pts"] == 130.0
    assert box["high"] == 83610.0
    assert box["low"] == 83480.0
    assert box["note"] == ""


def test_two_sided_decay_and_unknown():
    assert two_sided_decay(-0.10, -0.08) is True
    assert two_sided_decay(-0.10, 0.02) is False
    assert two_sided_decay(None, -0.2) is None


def test_concentration_keeps_gamma_walls_and_max_oi_apart():
    class L:
        call_wall = 83600.0
        put_wall = 83400.0

    chain = [
        {"strike": 83400.0, "call_oi": 10, "put_oi": 90},
        {"strike": 83500.0, "call_oi": 50, "put_oi": 40},
        {"strike": 83600.0, "call_oi": 80, "put_oi": 20},
    ]
    d = concentration_distances(83580.0, L(), chain)
    assert d["synth_minus_call_wall"] == -20.0
    assert d["synth_minus_put_wall"] == 180.0
    assert d["max_call_oi"] == 83600.0
    assert d["max_put_oi"] == 83400.0


def test_futures_close_vs_box():
    now = datetime(2026, 12, 17, 14, 36, 0)
    rows = [
        {"time_ist": "14:25", "price": 83510.0, "volume": 1000.0, "symbol": "SENSEX"},
        {"time_ist": "14:30", "price": 83520.0, "volume": 1400.0, "symbol": "SENSEX"},
        {"time_ist": "14:35", "price": 83640.0, "volume": 1900.0, "symbol": "SENSEX"},
    ]
    box = {"high": 83600.0, "low": 83480.0, "pts": 120.0}
    got = futures_five_min(rows, "2026-12-17", now, box)
    assert got["close"] is not None
    assert got["vs_box"] in {"above", "inside", "below"}

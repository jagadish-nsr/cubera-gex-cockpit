"""Quote-audit check: mid premium, parity-forward intrinsic, spot contrast."""

import importlib.util
from pathlib import Path

import pandas as pd

_SPEC = importlib.util.spec_from_file_location(
    "check_quote_audit",
    Path(__file__).resolve().parents[1] / "scripts" / "check_quote_audit.py")
qa = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(qa)


def _row(strike, spot, call_bid, call_ask, put_bid, put_ask,
         call_ltp=None, put_ltp=None, parity_spot=None, src="mid",
         ts="2026-11-30T04:00:00Z"):
    return {
        "timestamp_utc": ts, "date_ist": "2026-11-30",
        "spot": spot, "strike": strike, "parity_spot": parity_spot,
        "call_bid": call_bid, "call_ask": call_ask,
        "put_bid": put_bid, "put_ask": put_ask,
        "call_ltp": call_ltp if call_ltp is not None else (call_bid + call_ask) / 2,
        "put_ltp": put_ltp if put_ltp is not None else (put_bid + put_ask) / 2,
        "call_src": src, "put_src": src,
        "_stream": "oi_strikes_dhan", "_symbol": "NIFTY",
    }


def test_premium_uses_mid_for_src_mid_and_ltp_for_src_last():
    df = pd.DataFrame([
        _row(26000, 26100, 120, 130, 10, 12, call_ltp=99, put_ltp=9, src="mid"),
        _row(26000, 26100, None, None, None, None, call_ltp=99, put_ltp=9, src="last"),
    ])
    assert list(qa.premium(df, "call")) == [125.0, 99.0]
    assert list(qa.premium(df, "put")) == [11.0, 9.0]


def test_put_below_spot_intrinsic_clears_against_forward():
    # Spot 26100, forward 26116. Put at 26500 quotes 390 mid.
    # vs spot: intrinsic 400 → shortfall 10 (violation).
    # vs forward: intrinsic 384 → premium clear.
    spot, fwd, k = 26100.0, 26116.0, 26500.0
    df = pd.DataFrame([
        _row(k, spot, 5, 7, 389.4, 390.6, parity_spot=fwd),
        _row(26100, spot, 80, 82, 64, 66, parity_spot=fwd),  # ATM for carry print
    ])
    fwd_s = qa.snapshot_forward(df)
    assert list(fwd_s) == [fwd, fwd]

    px = qa.premium(df, "put")
    spot_intr = k - spot
    fwd_intr = k - fwd
    assert px.iloc[0] < spot_intr - qa.TOLERANCE_PTS
    assert px.iloc[0] >= fwd_intr - qa.TOLERANCE_PTS


def test_snapshot_forward_falls_back_to_atm_mid_parity():
    # No parity_spot column values; ATM mids imply F = 26100+80-64 = 26116.
    df = pd.DataFrame([
        _row(26100, 26100, 79, 81, 63, 65, parity_spot=None),
        _row(26150, 26100, 54, 56, 88, 90, parity_spot=None),
    ])
    fwd = qa.snapshot_forward(df)
    assert abs(fwd.iloc[0] - 26116.0) < 0.01
    assert abs(fwd.iloc[1] - 26116.0) < 0.01

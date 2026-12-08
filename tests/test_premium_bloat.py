"""Phase 1 premium-bloat: IV from mid round-trips, +2vp bump is flagged."""

from __future__ import annotations

import math

import pandas as pd
import pytest

from analytics import premium_bloat as pb
from target_engine.pricer import price as b76_price


F = 26100.0
SPOT = 26084.0          # F - S ≈ 16 pts, matches the Mon 30 Nov carry shape
T = 2.0 / 365.0
R = 0.065
SIGMA = 0.12
STRIKES = [k for k in range(25950, 26251, 50)]  # ±150 around F


def test_mid_requires_both_positive_sides():
    assert pb.mid_from_bid_ask(10.0, 11.0) == 10.5
    assert pb.mid_from_bid_ask(0.0, 11.0) is None
    assert pb.mid_from_bid_ask(10.0, 9.0) is None  # crossed


def test_parity_forward_recovers_F_from_synthetic_mids():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    cm = (chain["call_bid"] + chain["call_ask"]) / 2
    pm = (chain["put_bid"] + chain["put_ask"]) / 2
    fwd, note = pb.parity_forward_from_mids(
        chain["strike"].to_numpy(), cm.to_numpy(), pm.to_numpy(), SPOT,
    )
    assert fwd is not None
    assert abs(fwd - F) < 0.5, (fwd, note)


def test_iv_roundtrip_from_mid_on_near_atm_chain():
    """Hand check: Black-76 mid at σ=12% inverts back to 12% on every side."""
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    snap = pb.price_from_mids(chain, spot=SPOT, T=T, r=R, expiry="2099-01-06")
    assert snap.forward is not None
    assert abs(snap.forward - F) < 0.5
    passed = snap.passed
    assert len(passed) >= 10
    for s in passed:
        assert abs(s.iv - SIGMA) < 5e-4, (s.strike, s.side, s.iv)


def test_two_vol_point_bump_is_flagged():
    """Hand check: lift one put mid to σ+2vp; only that side is bumped."""
    bumped_k = 26050.0
    chain = pb.synthetic_chain(
        F, STRIKES, SIGMA, T, R,
        bump=(bumped_k, "PE", SIGMA + 0.02),
    )
    snap = pb.price_from_mids(chain, spot=SPOT, T=T, r=R)
    flags = snap.bumped
    assert len(flags) == 1, [(s.strike, s.side, s.residual_vp) for s in flags]
    assert flags[0].strike == bumped_k and flags[0].side == "PE"
    assert flags[0].residual_vp is not None
    # Invert→median float dust leaves a true +2vp residual at 1.999…
    assert flags[0].residual_vp + 1e-9 >= pb.BUMP_FLAG_VP
    assert abs(flags[0].iv - (SIGMA + 0.02)) < 5e-4
    # neighbours on the same side stay unflagged
    peers = [s for s in snap.passed if s.side == "PE" and s.strike != bumped_k]
    assert peers and all(not s.bumped for s in peers)


def test_below_forward_intrinsic_is_withheld():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    # Force the 25950 call mid far below intrinsic (deep ITM-ish relative to F).
    k = 25950.0
    idx = chain.index[chain["strike"] == k][0]
    intrinsic = math.exp(-R * T) * max(0.0, F - k)
    chain.at[idx, "call_bid"] = max(0.05, intrinsic - 20)
    chain.at[idx, "call_ask"] = max(0.10, intrinsic - 19)
    snap = pb.price_from_mids(chain, spot=SPOT, T=T, r=R)
    ce = next(s for s in snap.sides if s.strike == k and s.side == "CE")
    assert ce.gate == "below_forward_intrinsic"
    assert ce.iv is None


def test_wide_spread_is_withheld():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R, spread=0.5)
    k = 26100.0
    idx = chain.index[chain["strike"] == k][0]
    mid = b76_price(F, k, T, SIGMA, R, "CE")
    chain.at[idx, "call_bid"] = mid * 0.80
    chain.at[idx, "call_ask"] = mid * 1.20   # 40% of mid >> 15%
    snap = pb.price_from_mids(chain, spot=SPOT, T=T, r=R)
    ce = next(s for s in snap.sides if s.strike == k and s.side == "CE")
    assert ce.gate.startswith("spread")
    assert ce.iv is None


def test_zero_T_refuses():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    snap = pb.price_from_mids(chain, spot=SPOT, T=0.0, r=R)
    assert snap.forward is None
    assert "T<=0" in snap.forward_note

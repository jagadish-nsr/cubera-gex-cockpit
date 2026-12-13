"""GEX / DEX flip mechanics: constructed profiles with a single zero-crossing,
and monotone profiles that never cross (must FLAG, not fabricate)."""

import numpy as np
import pandas as pd

from gex.bs import bs_delta
from gex.flip import dex_flip_profile, gamma_flip_profile

SPOT = 100.0
LOT = 65


def _contract(strike, typ, oi, iv=0.20, T=0.05, r=0.0, q=0.0):
    return {"strike": strike, "type": typ, "oi": oi, "iv": iv, "T": T, "r": r, "q": q}


def test_single_crossing_between_put_and_call_clusters():
    # Put cluster below spot, call cluster above. The profile is call magnitude
    # minus put magnitude, so it is negative on the put wing and positive on the
    # call wing, and crosses once near spot.
    df = pd.DataFrame([
        _contract(90, "P", 5000),
        _contract(110, "C", 5000),
    ])
    res = gamma_flip_profile(df, SPOT, grid_range=0.10, grid_step=0.0025)

    assert res.flip is not None
    assert not res.flagged
    assert SPOT * 0.90 <= res.flip <= SPOT * 1.10
    # opposite signs at the extremes of the grid confirm a real crossing
    lo = res.profile["total_gex"].iloc[0]
    hi = res.profile["total_gex"].iloc[-1]
    assert lo < 0 < hi


def test_no_crossing_is_flagged_not_fabricated():
    # Calls only -> call-minus-put stays positive across the grid. No fabricated flip.
    df = pd.DataFrame([
        _contract(95, "C", 3000),
        _contract(105, "C", 3000),
    ])
    res = gamma_flip_profile(df, SPOT, grid_range=0.10, grid_step=0.0025)

    assert res.flip is None
    assert res.flagged
    assert (res.profile["total_gex"] > 0).all()


def test_dex_flip_crosses_with_put_and_call_clusters():
    """Short-put wing (low S) is +DEX; short-call wing (high S) is −DEX → one cross."""
    df = pd.DataFrame([
        _contract(90, "P", 5000),
        _contract(110, "C", 5000),
    ])
    res = dex_flip_profile(df, SPOT, contract_size=LOT, grid_range=0.10, grid_step=0.0025)

    assert res.flip is not None
    assert not res.flagged
    assert SPOT * 0.90 <= res.flip <= SPOT * 1.10
    lo = res.profile["total_dex"].iloc[0]
    hi = res.profile["total_dex"].iloc[-1]
    assert lo > 0 > hi


def test_dex_flip_hand_check_matches_inventory_formula():
    """One put + one call: profile cell equals −δ·OI·(S·0.01·lot) by hand."""
    df = pd.DataFrame([
        _contract(95, "P", 1000, iv=0.25, T=0.08),
        _contract(105, "C", 1000, iv=0.25, T=0.08),
    ])
    s_hyp = 100.0
    res = dex_flip_profile(df, SPOT, contract_size=LOT, grid_range=0.05, grid_step=0.05)
    row = res.profile.loc[np.isclose(res.profile["spot"], s_hyp)].iloc[0]

    deltas = bs_delta(
        s_hyp,
        df["strike"].to_numpy(float),
        df["T"].to_numpy(float),
        df["iv"].to_numpy(float),
        df["r"].to_numpy(float),
        df["q"].to_numpy(float),
        option_type=df["type"].to_numpy(),
    )
    scale = s_hyp * 0.01 * LOT
    hand = float((-deltas * df["oi"].to_numpy(float) * scale).sum())
    assert row["total_dex"] == hand


def test_dex_flip_no_crossing_flagged_not_fabricated():
    # Puts only under short_call_short_put → inventory stays positive. No fabricated flip.
    df = pd.DataFrame([
        _contract(95, "P", 3000),
        _contract(105, "P", 3000),
    ])
    res = dex_flip_profile(df, SPOT, contract_size=LOT, grid_range=0.10, grid_step=0.0025)

    assert res.flip is None
    assert res.flagged
    assert (res.profile["total_dex"] > 0).all()

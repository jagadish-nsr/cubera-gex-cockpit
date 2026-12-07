"""Book/flip and GEX↔DEX conflict is shared by every money lane (CLAUDE.md de-size rule).

Before this, ``regime/classify`` and the CLI knew about the conflict while Trade Ideas
and the GO desk did not, so a conflicted book could still FIRE. Hand-checkable cases:
POSITIVE means call magnitude minus put magnitude is positive, in_positive_zone is
``spot >= flip``.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from analytics import go_desk, trade_ideas
from analytics.go_desk import (
    apply_book_conflict_cap,
    build_directional_decision,
    build_structure_decision,
    build_writer_decision,
)
from app.hard_gates import assert_book_conflict_wired, gate_names, require_context
from regime.classify import (
    book_flip_conflict,
    classify,
    conflict_flags,
    gex_dex_conflict,
)
from structures.suggest import CandidateStructure


def _levels(*, spot=25650.0, flip=25400.0, regime="POSITIVE", dex=None):
    return SimpleNamespace(
        spot=spot,
        call_wall=25600.0,
        put_wall=25200.0,
        flip=flip,
        magnet=25450.0,
        regime=regime,
        total_net_dex=dex,
    )


# --- pure rules -------------------------------------------------------------


@pytest.mark.parametrize(
    "regime,in_pos,expected",
    [
        ("POSITIVE", True, False),
        ("POSITIVE", False, True),
        ("NEGATIVE", False, False),
        ("NEGATIVE", True, True),
        ("FLAT", True, False),
        ("POSITIVE", None, False),  # no flip: cannot test, never read as a conflict
    ],
)
def test_book_flip_conflict_truth_table(regime, in_pos, expected):
    assert book_flip_conflict(regime, in_pos) is expected


@pytest.mark.parametrize(
    "regime,dex,expected",
    [
        ("POSITIVE", -5.0, False),  # call-heavy with negative short-call DEX: consistent
        ("POSITIVE", 5.0, True),
        ("NEGATIVE", 5.0, False),   # put-heavy with positive short-put DEX: consistent
        ("NEGATIVE", -5.0, True),
        ("POSITIVE", 0.0, False),
        ("POSITIVE", None, False),
        ("FLAT", 5.0, False),
    ],
)
def test_gex_dex_conflict_truth_table(regime, dex, expected):
    assert gex_dex_conflict(regime, dex) is expected


def test_conflict_flags_match_classify():
    """The lane helper and the cockpit/CLI classifier agree on the same book."""
    for regime, spot, flip, dex in [
        ("POSITIVE", 5000.0, 5100.0, 1.0),
        ("POSITIVE", 5200.0, 5100.0, -1.0),
        ("NEGATIVE", 5200.0, 5100.0, -1.0),
        ("NEGATIVE", 5000.0, 5100.0, 1.0),
    ]:
        view = classify(
            spot=spot, call_wall=5300.0, put_wall=4800.0, flip=flip,
            regime=regime, total_net_gex=1.0, total_net_dex=dex,
        )
        lv = _levels(spot=spot, flip=flip, regime=regime, dex=dex)
        assert conflict_flags(lv) == (view.conflict, view.dex_conflict)


def test_conflict_flags_spot_override_changes_the_side():
    lv = _levels(spot=25650.0, flip=25400.0, regime="POSITIVE")
    assert conflict_flags(lv) == (False, False)
    # Live print below the flip while the book is POSITIVE.
    assert conflict_flags(lv, spot=25300.0) == (True, False)


def test_conflict_flags_unreadable_levels_are_not_a_guess():
    assert conflict_flags(None) == (False, False)
    assert conflict_flags(SimpleNamespace(spot=1.0)) == (False, False)  # no regime
    assert conflict_flags(_levels(regime="CALM")) == (False, False)
    assert conflict_flags(_levels(flip=None)) == (False, False)
    assert conflict_flags(_levels(flip=0.0)) == (False, False)


# --- GO desk ----------------------------------------------------------------


def test_cap_never_promotes_and_keeps_hold():
    soft: list[str] = []
    lv = _levels(regime="NEGATIVE")  # spot >= flip -> book/flip conflict
    assert apply_book_conflict_cap(
        levels=lv, state="HOLD", size="SCOUT", soft=soft, thesis="t",
    ) == ("HOLD", "SCOUT", "t")
    assert soft == ["book_flip_conflict"]

    soft = []
    state, size, _ = apply_book_conflict_cap(
        levels=lv, state="SCOUT", size="HALF", soft=soft, thesis="t",
    )
    assert (state, size) == ("SCOUT", "SCOUT")

    soft = []
    state, size, thesis = apply_book_conflict_cap(
        levels=lv, state="FIRE", size="FULL", soft=soft, thesis="t",
    )
    assert (state, size) == ("SCOUT", "SCOUT")
    assert thesis.startswith("SCOUT — book/flip conflict")


def test_cap_is_a_no_op_without_conflict():
    soft: list[str] = []
    out = apply_book_conflict_cap(
        levels=_levels(regime="POSITIVE"), state="FIRE", size="FULL", soft=soft, thesis="t",
    )
    assert out == ("FIRE", "FULL", "t")
    assert soft == []


def _idea(score=82):
    return SimpleNamespace(
        quality_score=score, side="CE", strike=25500.0, current_ltp=72.0,
        delta_approx=0.32, play_badge="CONTINUATION_BULL",
        rationale="Buyer CVD + above VWAP; call wall is map.",
        spot_invalidation=25320.0, spot_invalidation_text="Spot below 25320",
        target_1=98.0, target_2=118.0, stop_loss=55.0, risk_reward_ratio="1 : 2.5",
        p_touch_target_1=0.55, net_ev_pts=12.0, rec_id="NIFTY_CE_25500_CONT",
        entry_trigger="Signal bar close",
    )


def _directional(levels):
    return build_directional_decision(
        symbol="NIFTY", lot_size=65, strike_step=50, levels=levels,
        trade_ideas=[_idea(82)], sentinel_score=80, sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True, above_vwap=True, breadth_aligned=True, target_confluence=70,
        oi_ts="2026-11-10T10:42:00+05:30", chain_ok=True,
        confirming_types=["ABSORPTION_BULL"],
    )


def test_directional_fire_is_capped_to_scout_on_book_conflict():
    clear = _directional(_levels(regime="POSITIVE"))
    assert clear.state == "FIRE"  # same inputs, no conflict: the cap is the only difference
    assert "book_flip_conflict" not in clear.soft_flags

    conflicted = _directional(_levels(regime="NEGATIVE"))  # spot 25650 >= flip 25400
    assert conflicted.state == "SCOUT"
    assert conflicted.size_tier == "SCOUT"
    assert "book_flip_conflict" in conflicted.soft_flags
    assert conflicted.score == clear.score  # de-size does not rewrite the evidence


def test_directional_fire_is_capped_on_gex_dex_conflict():
    d = _directional(_levels(regime="POSITIVE", dex=5.0))
    assert d.state == "SCOUT"
    assert "gex_dex_conflict" in d.soft_flags
    assert "book_flip_conflict" not in d.soft_flags


def test_directional_stale_oi_stays_hold_and_records_the_conflict():
    d = build_directional_decision(
        symbol="NIFTY", lot_size=65, strike_step=50,
        levels=_levels(regime="NEGATIVE"),
        trade_ideas=[_idea(82)], sentinel_score=80, sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True, above_vwap=True, breadth_aligned=True, target_confluence=70,
        oi_ts="t", oi_stale=True, chain_ok=True, confirming_types=["ABSORPTION_BULL"],
    )
    assert d.state == "HOLD"
    assert "stale_oi" in d.hard_blocks
    assert "book_flip_conflict" in d.soft_flags


def test_structure_never_fires_on_book_conflict():
    cs = CandidateStructure(
        name="Iron condor (sell premium)",
        legs=[("SELL", "C", 25700), ("BUY", "C", 25800), ("SELL", "P", 25100), ("BUY", "P", 25000)],
        rationale="High concentration calm bucket.", risk_note="Defined risk",
        exit_by="before expiry",
    )
    d = build_structure_decision(
        symbol="NIFTY", lot_size=65, strike_step=50,
        levels=_levels(spot=25400.0, flip=25350.0, regime="NEGATIVE"),
        vol_regime="calm", structure=cs, oi_ts="t", blast_safe=True,
    )
    assert d.state != "FIRE"
    assert d.size_tier == "SCOUT"
    assert "book_flip_conflict" in d.soft_flags


def test_writer_never_fires_on_book_conflict():
    d = build_writer_decision(
        symbol="NIFTY", lot_size=65, strike_step=50,
        levels=_levels(spot=25400.0, flip=25350.0, regime="NEGATIVE"),
        vol_regime="calm", iv=15.1, rv=11.8, catalyst_clear=True, tape_ok=True,
        oi_ts="t", short_call=25700, short_put=25100,
        credit_call=18, credit_put=22, margin_est_inr=283000,
    )
    assert d.state != "FIRE"
    assert d.size_tier == "SCOUT"
    assert "book_flip_conflict" in d.soft_flags


# --- wiring guards (the 12-Nov class of bug: gate exists, caller does not use it) --


def test_gates_registered():
    names = set(gate_names())
    assert {"go_book_conflict_cap", "ideas_book_conflict_desize"} <= names
    assert require_context(
        "go_book_conflict_cap", {"regime": "POSITIVE", "flip": 25400.0, "spot": 25650.0}
    ) == []
    assert "regime" in require_context(
        "go_book_conflict_cap", {"regime": None, "flip": 25400.0, "spot": 25650.0}
    )


@pytest.mark.parametrize(
    "fn",
    [go_desk.build_directional_decision, go_desk.build_structure_decision, go_desk.build_writer_decision],
)
def test_every_go_builder_applies_the_cap(fn):
    assert_book_conflict_wired(inspect.getsource(fn), needle="apply_book_conflict_cap")


def test_ideas_apply_conflict_desize():
    assert_book_conflict_wired(
        inspect.getsource(trade_ideas.generate_trade_recommendations), needle="conflict_flags",
    )
    with pytest.raises(AssertionError):
        assert_book_conflict_wired("def f(): pass", needle="conflict_flags")

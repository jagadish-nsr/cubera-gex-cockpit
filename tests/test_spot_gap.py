"""Quote-vs-chain spot gap: walls/flip/OI sit at the chain print, the GO desk prices off the quote.

Chain refreshes every 60 s, so a healthy gap is about a minute of movement. Hand-checkable
limits (SPOT_GAP_STEPS = 2): Nifty step 50 -> 100 pts, Bank Nifty step 100 -> 200,
Sensex step 100 -> 200. The check is strict greater-than.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

import config
from analytics import go_desk
from analytics.go_desk import (
    apply_spot_gap_cap,
    build_directional_decision,
    build_structure_decision,
    build_writer_decision,
)
from app.hard_gates import assert_spot_gap_wired, gate_names, require_context
from structures.suggest import CandidateStructure


# --- the pure check ---------------------------------------------------------------


@pytest.mark.parametrize(
    "sym,chain,quote,status,gap,limit",
    [
        ("NIFTY", 24500.0, 24500.0, "ok", 0.0, 100.0),
        ("NIFTY", 24500.0, 24600.0, "ok", 100.0, 100.0),  # exactly the limit is fine
        ("NIFTY", 24500.0, 24600.5, "gap", 100.5, 100.0),
        ("NIFTY", 24500.0, 24380.0, "gap", 120.0, 100.0),  # below the chain print too
        ("BANKNIFTY", 54000.0, 54199.0, "ok", 199.0, 200.0),
        ("BANKNIFTY", 54000.0, 54250.0, "gap", 250.0, 200.0),
        ("SENSEX", 80000.0, 80150.0, "ok", 150.0, 200.0),
        ("SENSEX", 80000.0, 80300.0, "gap", 300.0, 200.0),
    ],
)
def test_gap_truth_table(sym, chain, quote, status, gap, limit):
    out = config.spot_gap_check(sym, chain, quote)
    assert out["status"] == status
    assert out["ok"] is (status == "ok")
    assert out["gap_pts"] == pytest.approx(gap)
    assert out["limit_pts"] == limit


def test_limit_follows_the_index_step_not_a_substring():
    """'NIFTY' is in 'BANKNIFTY': BANKNIFTY must get its own 100-pt step."""
    assert config.spot_gap_check("BANKNIFTY", 54000.0, 54150.0)["ok"] is True
    assert config.spot_gap_check("NIFTY", 24500.0, 24650.0)["ok"] is False  # same 150 pts


def test_missing_chain_under_a_live_quote_is_a_refusal_not_a_collapse():
    out = config.spot_gap_check("NIFTY", 0.0, 24500.0)
    assert out["status"] == "chain_missing" and out["ok"] is False


def test_no_quote_has_nothing_to_compare():
    for quote in (0.0, None):
        out = config.spot_gap_check("NIFTY", 24500.0, quote)
        assert out["status"] == "no_quote" and out["ok"] is True
    assert config.spot_gap_check("NIFTY", 0.0, 0.0)["status"] == "no_quote"


def test_unreadable_inputs_do_not_raise():
    out = config.spot_gap_check("NIFTY", "x", 24500.0)
    assert out["status"] == "chain_missing"


def test_note_is_empty_when_fine_and_names_both_prints_when_not():
    assert config.spot_gap_note(None) == ""
    assert config.spot_gap_note(config.spot_gap_check("NIFTY", 24500.0, 24510.0)) == ""
    note = config.spot_gap_note(config.spot_gap_check("NIFTY", 24500.0, 24650.0))
    assert "24650" in note and "24500" in note and "150" in note and "100" in note
    assert "missing" in config.spot_gap_note(config.spot_gap_check("NIFTY", 0.0, 24500.0))


# --- GO desk cap ------------------------------------------------------------------

_GAP = config.spot_gap_check("NIFTY", 25400.0, 25650.0)
_MISSING = config.spot_gap_check("NIFTY", 0.0, 25650.0)
_FINE = config.spot_gap_check("NIFTY", 25640.0, 25650.0)


def test_cap_never_promotes_and_keeps_hold():
    soft: list[str] = []
    assert apply_spot_gap_cap(
        spot_gap=_GAP, state="HOLD", size="SCOUT", soft=soft, thesis="t",
    ) == ("HOLD", "SCOUT", "t")
    assert soft == ["quote_chain_gap"]

    soft = []
    state, size, _ = apply_spot_gap_cap(
        spot_gap=_GAP, state="SCOUT", size="HALF", soft=soft, thesis="t",
    )
    assert (state, size) == ("SCOUT", "SCOUT")

    soft = []
    state, size, thesis = apply_spot_gap_cap(
        spot_gap=_GAP, state="FIRE", size="FULL", soft=soft, thesis="t",
    )
    assert (state, size) == ("SCOUT", "SCOUT")
    assert thesis.startswith("SCOUT — quote 25650 is 250 pts off the chain print 25400")


def test_cap_names_a_missing_chain_spot_differently():
    soft: list[str] = []
    state, _, thesis = apply_spot_gap_cap(
        spot_gap=_MISSING, state="FIRE", size="FULL", soft=soft, thesis="t",
    )
    assert state == "SCOUT" and soft == ["chain_spot_missing"]
    assert "chain spot missing" in thesis


def test_cap_is_a_no_op_when_fine_or_unchecked():
    for gap in (None, {}, _FINE):
        soft: list[str] = []
        assert apply_spot_gap_cap(
            spot_gap=gap, state="FIRE", size="FULL", soft=soft, thesis="t",
        ) == ("FIRE", "FULL", "t")
        assert soft == []


def test_cap_does_not_duplicate_the_flag():
    soft = ["quote_chain_gap"]
    apply_spot_gap_cap(spot_gap=_GAP, state="SCOUT", size="HALF", soft=soft, thesis="t")
    assert soft == ["quote_chain_gap"]


def _levels(*, spot=25650.0, flip=25400.0, regime="POSITIVE"):
    return SimpleNamespace(
        spot=spot, call_wall=25600.0, put_wall=25200.0, flip=flip, magnet=25450.0,
        regime=regime, total_net_dex=None,
    )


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


def _directional(spot_gap=None):
    return build_directional_decision(
        symbol="NIFTY", lot_size=65, strike_step=50, levels=_levels(),
        trade_ideas=[_idea(82)], sentinel_score=80, sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True, above_vwap=True, breadth_aligned=True, target_confluence=70,
        oi_ts="2026-11-10T10:42:00+05:30", chain_ok=True,
        confirming_types=["ABSORPTION_BULL"], spot_gap=spot_gap,
    )


def test_directional_fire_is_capped_by_a_gap_and_evidence_is_untouched():
    clear = _directional()
    assert clear.state == "FIRE"  # same inputs: the gap is the only difference
    assert "quote_chain_gap" not in clear.soft_flags

    gapped = _directional(_GAP)
    assert gapped.state == "SCOUT" and gapped.size_tier == "SCOUT"
    assert "quote_chain_gap" in gapped.soft_flags
    assert gapped.score == clear.score
    assert _directional(_FINE).state == "FIRE"


def test_directional_missing_chain_is_capped():
    d = _directional(_MISSING)
    assert d.state == "SCOUT" and "chain_spot_missing" in d.soft_flags


def test_directional_stale_oi_stays_hold_and_records_the_gap():
    d = build_directional_decision(
        symbol="NIFTY", lot_size=65, strike_step=50, levels=_levels(),
        trade_ideas=[_idea(82)], sentinel_score=80, sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True, above_vwap=True, breadth_aligned=True, target_confluence=70,
        oi_ts="t", oi_stale=True, chain_ok=True, confirming_types=["ABSORPTION_BULL"],
        spot_gap=_GAP,
    )
    assert d.state == "HOLD" and "stale_oi" in d.hard_blocks
    assert "quote_chain_gap" in d.soft_flags


def test_structure_and_writer_record_the_gap_and_never_fire():
    cs = CandidateStructure(
        name="Iron condor (sell premium)",
        legs=[("SELL", "C", 25700), ("BUY", "C", 25800), ("SELL", "P", 25100), ("BUY", "P", 25000)],
        rationale="High concentration calm bucket.", risk_note="Defined risk",
        exit_by="before expiry",
    )
    s = build_structure_decision(
        symbol="NIFTY", lot_size=65, strike_step=50, levels=_levels(spot=25400.0),
        vol_regime="calm", structure=cs, oi_ts="t", blast_safe=True, spot_gap=_GAP,
    )
    assert s.state != "FIRE" and s.size_tier == "SCOUT"
    assert "quote_chain_gap" in s.soft_flags

    w = build_writer_decision(
        symbol="NIFTY", lot_size=65, strike_step=50, levels=_levels(spot=25400.0),
        vol_regime="calm", iv=15.1, rv=11.8, catalyst_clear=True, tape_ok=True,
        oi_ts="t", short_call=25700, short_put=25100,
        credit_call=18, credit_put=22, margin_est_inr=283000, spot_gap=_GAP,
    )
    assert w.state != "FIRE" and w.size_tier == "SCOUT"
    assert "quote_chain_gap" in w.soft_flags


# --- web layer --------------------------------------------------------------------


def _dash(*, spot, chain_spot, source):
    return SimpleNamespace(
        levels=SimpleNamespace(spot=spot), chain_spot=chain_spot, spot_source=source,
    )


def test_pack_carries_the_gap_for_every_tab():
    import web_server as ws

    pack = ws._spot_sot_pack(_dash(spot=24650.0, chain_spot=24500.0, source="quote"), "NIFTY")
    assert pack["spot_gap_status"] == "gap" and pack["spot_gap_pts"] == 150.0

    ok = ws._spot_sot_pack(_dash(spot=24520.0, chain_spot=24500.0, source="quote"), "NIFTY")
    assert ok["spot_gap_status"] == "ok"


def test_pack_without_an_overlay_compares_nothing():
    """source=chain: the display print IS the book print, never compared with itself."""
    import web_server as ws

    pack = ws._spot_sot_pack(_dash(spot=24500.0, chain_spot=24500.0, source="chain"), "NIFTY")
    assert pack["spot_gap_status"] == "no_quote"


def test_pack_missing_chain_spot_is_loud():
    import web_server as ws

    pack = ws._spot_sot_pack(_dash(spot=24650.0, chain_spot=None, source="quote"), "NIFTY")
    assert pack["spot_gap_status"] == "chain_missing"
    assert pack["chain_spot_missing"] is True


def test_go_spot_gap_uses_the_book_prints():
    import web_server as ws

    assert ws._go_spot_gap(_dash(spot=54250.0, chain_spot=54000.0, source="quote"), "BANKNIFTY")[
        "status"
    ] == "gap"
    assert ws._go_spot_gap(_dash(spot=54150.0, chain_spot=54000.0, source="quote"), "BANKNIFTY")[
        "status"
    ] == "ok"
    assert ws._go_spot_gap(None, "NIFTY")["status"] == "no_quote"


# --- registry + wiring guards (gate exists, caller must use it) --------------------


def test_gates_registered():
    assert {"go_spot_gap_cap", "ideas_spot_gap_desize"} <= set(gate_names())
    assert require_context("go_spot_gap_cap", {"chain_spot": 24500.0, "quote_spot": 24650.0}) == []
    assert "chain_spot" in require_context("go_spot_gap_cap", {"chain_spot": None, "quote_spot": 1.0})


@pytest.mark.parametrize(
    "fn",
    [go_desk.build_directional_decision, go_desk.build_structure_decision, go_desk.build_writer_decision],
)
def test_every_go_builder_applies_the_gap_cap(fn):
    assert_spot_gap_wired(inspect.getsource(fn), needle="apply_spot_gap_cap")


def test_ideas_apply_the_gap_desize():
    from analytics import trade_ideas

    assert_spot_gap_wired(
        inspect.getsource(trade_ideas.generate_trade_recommendations), needle="SPOT_GAP_SIZE_MULT",
    )
    with pytest.raises(AssertionError):
        assert_spot_gap_wired("def f(): pass", needle="SPOT_GAP_SIZE_MULT")


def test_go_compose_passes_the_gap_to_every_builder():
    """The compose must hand the check to all three builders, not just build it."""
    import web_server as ws

    src = inspect.getsource(ws._compose_go_decision_sync)
    for builder in ("build_directional_decision(", "build_structure_decision(", "build_writer_decision("):
        assert builder in src
    assert src.count("spot_gap=spot_gap") == 3
    assert "_go_spot_gap(dash, sym)" in src


def test_publisher_checks_the_quote_against_the_chain():
    import web_server as ws

    src = inspect.getsource(ws._rec_publisher_loop)
    assert "generate_trade_recommendations(" in src
    assert_spot_gap_wired(src, needle="config.spot_gap_check(sym, chain_spot, quote_spot)")

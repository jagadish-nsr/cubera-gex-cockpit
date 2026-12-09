"""Hand-checkable tests for Decisive GO desk (Phase 0)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from analytics.go_desk import (
    FIRE_MIN,
    SCOUT_MIN,
    assess_opening_context,
    assess_structural_context,
    book_side,
    build_directional_decision,
    build_structure_decision,
    build_writer_decision,
    continuation_confirmed,
    decisive_gate,
    delta_otm_steps,
    edge_keeps_scout,
    evidence_pack_complete,
    is_continuation_key,
    nudge_strike_for_delta,
    rank_feed,
    sentinel_side_from_bias,
    sides_conflict,
    sides_same,
    state_from_score,
    working_fire_advisory,
)
from structures.suggest import CandidateStructure


@pytest.fixture(autouse=True)
def _no_live_type_suspend(monkeypatch):
    """Isolate from live sentinel.db rolling suspend / tape gaps during unit tests."""
    monkeypatch.setattr(
        "sentinel.engine.efficiency.is_signal_type_suspended",
        lambda *a, **k: False,
    )
    monkeypatch.setattr(
        "sentinel.engine.efficiency.session_tape_completeness",
        lambda **k: {
            "lookback_days": 10,
            "expected_weekdays": [],
            "present_days": [],
            "missing_weekdays": [],
            "thin_days": [],
            "complete": True,
        },
    )


def _levels(spot=25400.0, cw=25600.0, pw=25200.0, flip=25350.0, magnet=25400.0):
    return SimpleNamespace(
        spot=spot,
        call_wall=cw,
        put_wall=pw,
        flip=flip,
        magnet=magnet,
    )


def _idea(score=82, side="CE", strike=25500.0, ltp=72.0, play_badge="CONTINUATION_BULL"):
    return SimpleNamespace(
        quality_score=score,
        side=side,
        strike=strike,
        current_ltp=ltp,
        delta_approx=0.32,
        play_badge=play_badge,
        rationale="Buyer CVD + above VWAP; call wall is map.",
        spot_invalidation=25320.0,
        spot_invalidation_text="Spot below 25320",
        target_1=98.0,
        target_2=118.0,
        stop_loss=55.0,
        risk_reward_ratio="1 : 2.5",
        p_touch_target_1=0.55,
        net_ev_pts=12.0,
        rec_id="NIFTY_CE_25500_CONT",
        entry_trigger="Signal bar close",
    )


def test_state_from_score_thresholds():
    assert state_from_score(80, []) == "FIRE"
    assert state_from_score(70, []) == "SCOUT"
    assert state_from_score(50, []) == "HOLD"
    assert state_from_score(99, ["stale_oi"]) == "HOLD"


def test_decisive_gate_strips_fire_without_contracts():
    blocks = decisive_gate(
        state="FIRE",
        contracts=[],
        risk={"max_loss_inr": 1000},
        evidence=[SimpleNamespace()],  # non-empty
        context={"oi_ts": "t", "lot_size": 65},
        hard_blocks=[],
    )
    assert "missing_contracts" in blocks


def test_directional_fire_with_idea():
    # Spot outside put/call corridor so CONT+ABS confirm can reach FULL size.
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25650, cw=25600, pw=25200, flip=25400, magnet=25450),
        trade_ideas=[_idea(82)],
        sentinel_score=80,
        sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=70,
        oi_ts="2026-11-10T10:42:00+05:30",
        chain_ok=True,
        confirming_types=["ABSORPTION_BULL"],
    )
    assert d.state == "FIRE"
    assert d.mode == "directional"
    assert d.score >= FIRE_MIN
    assert d.contracts and d.contracts[0].action == "BUY"
    assert d.risk.get("max_loss_inr", 0) > 0
    assert d.evidence and all("pass" in e.to_dict() for e in d.evidence)
    assert d.context["lot_size"] == 65
    assert d.enter_rule == "NOW_CLOSE"
    assert "inside_corridor" not in d.soft_flags
    assert d.size_tier == "FULL"
    assert "continuation_unconfirmed" not in d.soft_flags
    assert d.context.get("continuation_confirmed") is True


def test_one_percent_touch_with_negative_ev_stays_scout():
    """16 Nov 09:17 STRIKE_BREAK was FIRE with touch 0.01 and EV -6.3."""
    assert edge_keeps_scout(SimpleNamespace(p_touch_target_1=0.01, net_ev_pts=-6.3))
    assert not edge_keeps_scout(SimpleNamespace(p_touch_target_1=0.55, net_ev_pts=12.0))
    assert not edge_keeps_scout(SimpleNamespace())
    idea = _idea(score=82, play_badge="STRIKE_BREAK")
    idea.p_touch_target_1 = 0.01
    idea.net_ev_pts = -6.3
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25650, cw=25600, pw=25200, flip=25400, magnet=25450),
        trade_ideas=[idea],
        sentinel_score=80,
        sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=70,
        oi_ts="2026-11-10T10:42:00+05:30",
        chain_ok=True,
        confirming_types=["ABSORPTION_BULL"],
    )
    assert d.state == "SCOUT"
    assert "improbable_negative_ev" in d.soft_flags


def test_continuation_unconfirmed_stays_scout():
    """Session 13-Nov: CONT alone → SCOUT until same-side ABS/CVD."""
    assert is_continuation_key("CONTINUATION_BULL")
    assert not continuation_confirmed("CONTINUATION_BULL", confirming_types=["CONTINUATION_BULL"])
    assert continuation_confirmed(
        "CONTINUATION_BEAR",
        confirming_types=["CVD_DIVERGENCE_BEAR"],
    )
    assert not continuation_confirmed(
        "CONTINUATION_BULL",
        confirming_types=["ABSORPTION_BULL"],
        trigger_speed="MICRO_BURST",
    )
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(),
        trade_ideas=[_idea(82)],
        sentinel_score=80,
        sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=70,
        oi_ts="2026-11-10T10:42:00+05:30",
        chain_ok=True,
        confirming_types=["CONTINUATION_BULL", "EXHAUSTION_DOWN"],
    )
    assert d.state == "SCOUT"
    assert d.size_tier == "SCOUT"
    assert "continuation_unconfirmed" in d.soft_flags
    assert d.context.get("continuation_confirmed") is False


def test_micro_burst_continuation_stays_scout_even_with_abs():
    """MICRO_BURST never unlocks FIRE even if ABS is in the recent pool."""
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(),
        trade_ideas=[],
        sentinel_score=75,
        sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=None,
        oi_ts="2026-11-13T10:13:00+05:30",
        chain_ok=True,
        chain_ltp=162.7,
        confirming_types=["ABSORPTION_BULL"],
        trigger_speed="MICRO_BURST",
    )
    assert d.state == "SCOUT"
    assert d.size_tier == "SCOUT"
    assert "continuation_unconfirmed" in d.soft_flags


def test_directional_soft_corridor_half_size():
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25400, cw=25600, pw=25200),
        trade_ideas=[_idea(82)],
        sentinel_score=78,
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=65,
        oi_ts="t",
    )
    assert "inside_corridor" in d.soft_flags
    assert d.size_tier in ("HALF", "SCOUT", "FULL")
    if d.state == "FIRE":
        assert d.size_tier == "HALF"


def test_sentinel_led_fire_when_optional_factors_missing():
    """Missing TE/breadth must not invent scores — fold weight so tape+Sentinel can FIRE."""
    d = build_directional_decision(
        symbol="SENSEX",
        lot_size=20,
        strike_step=100,
        levels=_levels(spot=82100, cw=82300, pw=81900, flip=82050, magnet=82100),
        trade_ideas=[],
        sentinel_score=82,
        sentinel_type="ABSORPTION_BEAR",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=None,
        target_confluence=None,
        oi_ts="t",
        chain_ltp=95.0,
    )
    assert d.state == "FIRE"
    assert d.score >= FIRE_MIN
    te = next(e for e in d.evidence if e.factor == "target_engine")
    br = next(e for e in d.evidence if e.factor == "breadth")
    assert te.weight == 0.0
    assert br.weight == 0.0


def test_shared_gamma_strike_soft_flag_bn_equal_walls():
    """BN 12-Nov had authentic call_wall=put_wall=60500 all session — flag, don't invent width."""
    d = build_directional_decision(
        symbol="BANKNIFTY",
        lot_size=30,
        strike_step=100,
        levels=_levels(spot=61090, cw=60500, pw=60500, flip=60630, magnet=60500),
        trade_ideas=[],
        sentinel_score=70,
        sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True,
        above_vwap=True,
        oi_ts="t",
        chain_ltp=120.0,
    )
    assert "shared_gamma_strike" in d.soft_flags
    w = build_writer_decision(
        symbol="BANKNIFTY",
        lot_size=30,
        strike_step=100,
        levels=_levels(spot=61090, cw=60500, pw=60500, flip=60630, magnet=60500),
        vol_regime="calm",
        iv=18,
        rv=12,
        catalyst_clear=True,
        oi_ts="t",
        short_call=61200,
        short_put=60800,
        margin_est_inr=150000,
    )
    assert "shared_gamma_strike" in w.soft_flags
    # Writer must not treat a collapsed wall as two-sided "beyond" geometry.
    dist_ev = next(e for e in w.evidence if e.factor == "distance_beyond_walls")
    assert dist_ev.pass_ is False


def test_shared_gamma_strike_soft_flag_sensex_equal_walls():
    """Sensex afternoon pin (e.g. 81500/81500) uses step=100 — same soft flag as BN."""
    d = build_directional_decision(
        symbol="SENSEX",
        lot_size=20,
        strike_step=100,
        levels=_levels(spot=81590, cw=81500, pw=81500, flip=81550, magnet=81500),
        trade_ideas=[],
        sentinel_score=72,
        sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True,
        above_vwap=True,
        oi_ts="t",
        chain_ltp=90.0,
    )
    assert "shared_gamma_strike" in d.soft_flags
    w = build_writer_decision(
        symbol="SENSEX",
        lot_size=20,
        strike_step=100,
        levels=_levels(spot=81590, cw=81500, pw=81500, flip=81550, magnet=81500),
        vol_regime="calm",
        iv=16,
        rv=11,
        catalyst_clear=True,
        oi_ts="t",
        short_call=81700,
        short_put=81300,
        margin_est_inr=120000,
    )
    assert "shared_gamma_strike" in w.soft_flags
    dist_ev = next(e for e in w.evidence if e.factor == "distance_beyond_walls")
    assert dist_ev.pass_ is False


def test_directional_hold_on_stale_oi():
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(),
        trade_ideas=[_idea(90)],
        sentinel_score=90,
        cvd_aligned=True,
        above_vwap=True,
        oi_ts="t",
        oi_stale=True,
    )
    assert d.state == "HOLD"
    assert "stale_oi" in d.hard_blocks


def test_sentinel_led_can_fire_when_ideas_empty_and_premium_filled():
    """12 Nov: Ideas blackout capped GO at SCOUT — sentinel-led must still reach FIRE."""
    d = build_directional_decision(
        symbol="SENSEX",
        lot_size=20,
        strike_step=100,
        levels=_levels(spot=82100, cw=82300, pw=81900, flip=82050, magnet=82100),
        trade_ideas=[],
        sentinel_score=82,
        sentinel_type="ABSORPTION_BEAR",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=60,
        oi_ts="2026-11-12T11:06:00+05:30",
        chain_ok=True,
        chain_ltp=95.0,
        sentinel_entry=82100.0,
        sentinel_target_1_pts=80.0,
        sentinel_target_2_pts=140.0,
        sentinel_invalidation=82250.0,
    )
    assert d.state == "FIRE"
    assert d.strategy_key == "ABSORPTION_BEAR"
    assert d.contracts and d.contracts[0].ltp == 95.0
    assert float(d.risk.get("max_loss_inr") or 0) > 0
    assert not d.targets.get("t1")  # no fabricated LTP×ratio premium targets
    assert d.targets.get("source") == "sentinel_spot"
    assert d.targets.get("spot_t1") == 82020.0  # entry − 80 for PE
    assert d.targets.get("spot_sl") == 82250.0
    assert d.invalidation.get("spot_level") == 82250.0
    assert "Ideas latch absent" in d.thesis or "sentinel" in d.thesis.lower()


def test_sentinel_spot_targets_helper_is_hand_checkable():
    from analytics.go_desk import sentinel_spot_targets

    pe = sentinel_spot_targets(
        side="PE", entry=62000.0, spot=61950.0, t1_pts=100.0, t2_pts=200.0, invalidation=62150.0,
    )
    assert pe["spot_t1"] == 61900.0
    assert pe["spot_t2"] == 61800.0
    assert pe["spot_sl"] == 62150.0
    assert "t1" not in pe
    ce = sentinel_spot_targets(
        side="CE", entry=25200.0, spot=25210.0, t1_pts=50.0, invalidation=25150.0,
    )
    assert ce["spot_t1"] == 25250.0
    assert ce["spot_sl"] == 25150.0
    empty = sentinel_spot_targets(side="CE", entry=0.0, spot=0.0, t1_pts=50.0)
    assert empty == {}


def test_sentinel_side_from_bias_not_type_substring():
    """EXHAUSTION_DOWN is LONG → CE; substring 'BULL' must not be required."""
    assert sentinel_side_from_bias(bias="LONG", sentinel_type="EXHAUSTION_DOWN") == "CE"
    assert sentinel_side_from_bias(bias="SHORT", sentinel_type="EXHAUSTION_UP") == "PE"
    assert sentinel_side_from_bias(sentinel_type="EXHAUSTION_DOWN") == "CE"
    assert sentinel_side_from_bias(category="BEARISH", sentinel_type="ABSORPTION_BEAR") == "PE"
    assert sentinel_side_from_bias(sentinel_type="UNKNOWN_PRINT") is None


def test_sentinel_led_exhaustion_down_stages_ce_not_pe():
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25400, cw=25600, pw=25200, flip=25350, magnet=25400),
        trade_ideas=[],
        sentinel_score=82,
        sentinel_type="EXHAUSTION_DOWN",
        sentinel_bias="LONG",
        sentinel_category="BULLISH",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=60,
        oi_ts="2026-12-02T10:00:00+05:30",
        chain_ok=True,
        chain_ltp=80.0,
        sentinel_entry=25400.0,
        sentinel_target_1_pts=60.0,
        sentinel_invalidation=25350.0,
    )
    assert d.contracts and d.contracts[0].opt_type == "CE"
    assert d.targets.get("spot_t1") == 25460.0  # LONG: entry + 60


def test_suspended_type_demotes_fire_to_scout(monkeypatch):
    monkeypatch.setattr(
        "sentinel.engine.efficiency.is_signal_type_suspended",
        lambda typ, *a, **k: str(typ).upper() == "CONTINUATION_BULL",
    )
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25650, cw=25600, pw=25200, flip=25400, magnet=25450),
        trade_ideas=[_idea(82)],
        sentinel_score=90,
        sentinel_type="CONTINUATION_BULL",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=70,
        oi_ts="2026-12-02T10:00:00+05:30",
        chain_ok=True,
        confirming_types=["ABSORPTION_BULL"],
    )
    assert d.state == "SCOUT"
    assert "sentinel_type_suspended" in d.soft_flags


def test_sentinel_led_stays_scout_without_premium():
    d = build_directional_decision(
        symbol="SENSEX",
        lot_size=20,
        strike_step=100,
        levels=_levels(spot=82100, cw=82300, pw=81900, flip=82050, magnet=82100),
        trade_ideas=[],
        sentinel_score=82,
        sentinel_type="ABSORPTION_BEAR",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=60,
        oi_ts="2026-11-12T11:06:00+05:30",
        chain_ok=True,
        chain_ltp=None,
    )
    # Score may clear FIRE_MIN, but missing risk/premium strips FIRE.
    assert d.state in ("SCOUT", "HOLD")
    assert d.state != "FIRE"
    assert "premium_unfilled" in d.soft_flags or d.risk.get("max_loss_inr") in (None, 0)


def test_vanna_without_tape_cannot_fire():
    """11 Nov: VANNA-CHARM flooded FIRE with CVD/VWAP red — must stay off FIRE."""
    d = build_directional_decision(
        symbol="SENSEX",
        lot_size=20,
        strike_step=100,
        levels=_levels(spot=82400, cw=82600, pw=82000, flip=82200, magnet=82500),
        trade_ideas=[_idea(88, play_badge="VANNA-CHARM")],
        sentinel_score=70,
        cvd_aligned=False,
        above_vwap=False,
        breadth_aligned=True,
        target_confluence=60,
        oi_ts="2026-11-11T10:00:00+05:30",
        chain_ok=True,
    )
    assert d.strategy_key == "VANNA-CHARM"
    assert d.state != "FIRE"
    assert "vanna_without_tape_confluence" in d.hard_blocks or "incomplete_evidence" in d.hard_blocks


def test_vanna_with_tape_can_still_fire():
    d = build_directional_decision(
        symbol="SENSEX",
        lot_size=20,
        strike_step=100,
        levels=_levels(spot=82400, cw=82600, pw=82000, flip=82200, magnet=82500),
        trade_ideas=[_idea(88, play_badge="VANNA-CHARM")],
        sentinel_score=80,
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=70,
        oi_ts="2026-11-11T10:00:00+05:30",
        chain_ok=True,
    )
    assert d.strategy_key == "VANNA-CHARM"
    assert d.state == "FIRE"
    assert evidence_pack_complete(d.evidence, strategy_key=d.strategy_key)


def test_structure_calm_condor_fire():
    legs = [
        ("SELL", "C", 25700),
        ("BUY", "C", 25800),
        ("SELL", "P", 25100),
        ("BUY", "P", 25000),
    ]
    cs = CandidateStructure(
        name="Iron condor (sell premium)",
        legs=legs,
        rationale="High concentration calm bucket.",
        risk_note="Defined risk",
        exit_by="before expiry",
    )
    d = build_structure_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25400, cw=25600, pw=25200, magnet=25400),
        vol_regime="calm",
        structure=cs,
        oi_ts="t",
        blast_safe=True,
    )
    assert d.mode == "structure"
    assert d.score >= SCOUT_MIN
    assert len(d.contracts) == 4
    assert d.strategy_type == "IRON_CONDOR"
    assert d.risk.get("max_loss_inr", 0) > 0


def test_writer_requires_calm_and_iv_rv():
    d = build_writer_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(),
        vol_regime="calm",
        iv=15.1,
        rv=11.8,
        catalyst_clear=True,
        tape_ok=True,
        oi_ts="t",
        short_call=25700,
        short_put=25100,
        credit_call=18,
        credit_put=22,
        margin_est_inr=283000,
    )
    assert d.mode == "writer"
    assert d.strategy_type == "NAKED_SHORT"
    assert d.score >= SCOUT_MIN
    assert any(c.action == "SELL" for c in d.contracts)


def test_writer_hold_on_high_shock():
    d = build_writer_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(),
        vol_regime="calm",
        iv=20,
        rv=12,
        catalyst_clear=False,
        oi_ts="t",
        short_call=25700,
        short_put=25100,
        margin_est_inr=100000,
    )
    assert d.state == "HOLD"
    assert "high_shock_catalyst" in d.hard_blocks


def test_rank_feed_orders_fire_first():
    a = build_directional_decision(
        symbol="NIFTY", lot_size=65, strike_step=50, levels=_levels(),
        trade_ideas=[_idea(90)], sentinel_score=90, cvd_aligned=True, above_vwap=True,
        breadth_aligned=True, target_confluence=80, oi_ts="t",
    )
    b = build_directional_decision(
        symbol="NIFTY", lot_size=65, strike_step=50, levels=_levels(),
        trade_ideas=[_idea(68)], sentinel_score=66, oi_ts="t",
    )
    ranked = rank_feed([b, a])
    assert ranked[0].score >= ranked[-1].score


def test_structure_economics_iron_condor():
    from analytics.go_desk import GoLeg, structure_economics

    legs = [
        GoLeg("SELL", "CE", 25600, ltp=38),
        GoLeg("BUY", "CE", 25700, ltp=22),
        GoLeg("SELL", "PE", 25200, ltp=41),
        GoLeg("BUY", "PE", 25100, ltp=19),
    ]
    # credit = (38-22)+(41-19) = 16+22 = 38
    econ = structure_economics(legs, lot_size=65)
    assert econ["credit_or_debit"] == 38.0
    assert econ["breakeven_high"] == 25600 + 38
    assert econ["breakeven_low"] == 25200 - 38
    assert econ["max_profit_inr"] == 38 * 65
    # wing 100; max loss = (100-38)*65
    assert econ["max_loss_inr"] == (100 - 38) * 65


def test_evaluate_trail_arms_ratchets_and_stops():
    from analytics.go_desk import evaluate_trail

    cold = evaluate_trail(entry_ltp=72, mark_ltp=80, arm_pct=0.20, lock_pct_of_entry=0.10)
    assert cold["armed"] is False
    assert cold["trail_stop"] is None

    # Default arm 20%: exact entry*1.20 must arm (premium-space compare, Bugbot float)
    at_arm = evaluate_trail(entry_ltp=72, mark_ltp=72 * 1.20)
    assert at_arm["armed"] is True
    assert at_arm["trail_stop"] == round(72 * 1.10, 2)
    vanna_exact = evaluate_trail(entry_ltp=398.3, mark_ltp=398.3 * 1.20)
    assert vanna_exact["armed"] is True
    # Explicit 30% still supported for prefs / legacy checks
    still_cold = evaluate_trail(entry_ltp=72, mark_ltp=87, arm_pct=0.30)
    assert still_cold["armed"] is False

    # Peak 120 → ratchet to max(79.2, 120*0.75)=90
    hot = evaluate_trail(
        entry_ltp=72, mark_ltp=120, peak_ltp=120, prior_stop=79.2,
        giveback_pct_from_peak=0.25,
    )
    assert hot["armed"] is True
    assert hot["trail_stop"] == 90.0

    # prior_stop keeps arm when mark is below the +30% threshold
    held = evaluate_trail(entry_ltp=72, mark_ltp=85, peak_ltp=120, prior_stop=90.0)
    assert held["armed"] is True
    assert held["trail_stop"] == 90.0
    assert held["stopped"] is True  # 85 <= 90

    # 11 Nov VANNA hand-check: entry 398.3, peak 725.8 → stop ~544.35
    vanna = evaluate_trail(
        entry_ltp=398.3, mark_ltp=240.0, peak_ltp=725.8, prior_stop=438.13,
        giveback_pct_from_peak=0.25,
    )
    assert vanna["armed"] is True
    assert vanna["trail_stop"] == round(max(398.3 * 1.10, 725.8 * 0.75, 438.13), 2)
    assert vanna["stopped"] is True


def test_update_excursion():
    from analytics.go_desk import update_excursion
    mfe, mae = update_excursion(entry_premium=72, mark_premium=90, mfe=0, mae=0)
    assert mfe == 18
    assert mae == 0
    mfe2, mae2 = update_excursion(entry_premium=72, mark_premium=60, mfe=mfe, mae=mae)
    assert mfe2 == 18
    assert mae2 == 12


def test_structure_payoff_iron_condor_hand_check():
    from analytics.go_desk import GoLeg, structure_payoff_curve

    legs = [
        GoLeg("SELL", "CE", 25600, ltp=38),
        GoLeg("BUY", "CE", 25700, ltp=22),
        GoLeg("SELL", "PE", 25200, ltp=41),
        GoLeg("BUY", "PE", 25100, ltp=19),
    ]
    # credit 38; at spot mid 25400 all OTM → pnl = +38 pts
    curve = structure_payoff_curve(legs, lot_size=65, spot=25400, strike_step=50, n_points=21)
    assert curve["credit_or_debit"] == 38.0
    mid = next(p for p in curve["points"] if abs(p["spot"] - 25400) < 1)
    assert mid["pnl_pts"] == 38.0
    assert mid["pnl_inr"] == 38 * 65
    # blow through call wing 25700+: loss = wing−credit = 62
    hi = next(p for p in curve["points"] if p["spot"] >= 25800)
    assert hi["pnl_pts"] == -(100 - 38)


def test_net_greeks_short_strangle_signs():
    from analytics.go_desk import GoLeg, net_greeks

    legs = [
        GoLeg("SELL", "CE", 25600, ltp=40),
        GoLeg("SELL", "PE", 25200, ltp=40),
    ]
    g = net_greeks(legs, spot=25400, lot_size=65, iv=0.14, dte_days=5)
    assert "net" in g
    # Short strangle near ATM-ish: delta roughly small; gamma/vega/theta negative for shorts
    assert g["net"]["gamma"] < 0
    assert g["net"]["vega"] < 0
    assert g["net"]["theta"] > 0  # short theta positive (time decay credit)


def test_build_manage_legs_flatten_and_hedge():
    from analytics.go_desk import build_manage_legs, suggest_manage_actions

    decision = {
        "id": "x",
        "mode": "writer",
        "contracts": [
            {"action": "SELL", "opt_type": "CE", "strike": 25600, "ltp": 40},
            {"action": "SELL", "opt_type": "PE", "strike": 25200, "ltp": 38},
        ],
        "risk": {"margin_est_inr": 130000, "credit_or_debit": 78},
    }
    flat = build_manage_legs(decision, "flatten", strike_step=50)
    assert flat == [
        {"action": "BUY", "opt_type": "CE", "strike": 25600, "ltp": 40},
        {"action": "BUY", "opt_type": "PE", "strike": 25200, "ltp": 38},
    ]
    hedge = build_manage_legs(decision, "hedge", strike_step=50)
    assert {"action": "BUY", "opt_type": "CE", "strike": 25650, "ltp": None} in hedge
    assert {"action": "BUY", "opt_type": "PE", "strike": 25150, "ltp": None} in hedge
    acts = suggest_manage_actions(decision, strike_step=50)
    keys = {a["action"] for a in acts}
    assert "hedge" in keys and "flatten" in keys


def test_mark_mtm_credit_decay():
    from analytics.go_desk import GoLeg, mark_mtm

    entry_legs = [
        GoLeg("SELL", "CE", 25600, ltp=40),
        GoLeg("SELL", "PE", 25200, ltp=38),
    ]
    # Entry credit 78; marks down to 20+18=38 → pnl = 78-38 = 40
    mtm = mark_mtm(
        entry_legs,
        mark_ltps={("CE", 25600.0): 20.0, ("PE", 25200.0): 18.0},
        lot_size=65,
        entry_credit=78.0,
    )
    assert mtm["pnl_pts"] == 40.0
    assert mtm["pnl_inr"] == 40 * 65


def test_multi_tf_confluence_boost():
    from analytics.go_desk import multi_tf_confluence_boost, MTF_BOOST_MAX

    cold = multi_tf_confluence_boost(side="CE", tf_leans={"1m": "NA", "5m": "NA", "15m": "NA"})
    assert cold["boost"] == 0.0
    hot = multi_tf_confluence_boost(side="CE", tf_leans={"1m": "UP", "5m": "UP", "15m": "UP"})
    assert hot["boost"] == MTF_BOOST_MAX
    assert hot["pass"] is True
    pe = multi_tf_confluence_boost(side="PE", tf_leans={"1m": "DOWN", "5m": "DOWN", "15m": "FLAT"})
    assert pe["boost"] == MTF_BOOST_MAX  # 2/2 known aligned
    conflict = multi_tf_confluence_boost(side="CE", tf_leans={"1m": "DOWN", "5m": "DOWN", "15m": "DOWN"})
    assert conflict["boost"] == 0.0


def test_scenario_whatif_short_strangle_signs():
    from analytics.go_desk import GoLeg, scenario_whatif

    legs = [
        GoLeg("SELL", "CE", 25600, ltp=40),
        GoLeg("SELL", "PE", 25200, ltp=38),
    ]
    wf = scenario_whatif(legs, spot=25400, lot_size=65, iv=0.14, dte_days=5, shocks=[-0.02, 0.0, 0.02])
    assert len(wf["scenarios"]) == 3
    mid = next(s for s in wf["scenarios"] if s["shock_pct"] == 0.0)
    # At spot, short premium still positive mark; pnl vs entry depends on model vs LTP
    assert mid["spot"] == 25400
    lo = next(s for s in wf["scenarios"] if s["shock_pct"] == -2.0)
    hi = next(s for s in wf["scenarios"] if s["shock_pct"] == 2.0)
    # Large move either way should be worse for short strangle than flat
    assert lo["pnl_inr"] <= mid["pnl_inr"] or hi["pnl_inr"] <= mid["pnl_inr"]


def test_fire_template_slice():
    from analytics.go_desk import fire_template_slice

    events = [
        {"event_type": "EMIT", "state": "FIRE", "strategy_key": "CONTINUATION_BULL", "mode": "directional"},
        {"event_type": "EMIT", "state": "FIRE", "strategy_key": "CONTINUATION_BULL", "mode": "directional"},
        {"event_type": "STAGE", "state": "FIRE", "strategy_key": "CONTINUATION_BULL", "mode": "directional"},
        {"event_type": "SKIP", "state": "FIRE", "strategy_key": "CONTINUATION_BULL", "mode": "directional"},
        {"event_type": "EMIT", "state": "SCOUT", "strategy_key": "X", "mode": "directional"},
    ]
    marked = [{"strategy_key": "CONTINUATION_BULL", "mfe": 20, "mae": 8}]
    sl = fire_template_slice(events, marked)
    assert sl["fire_emits"] == 2
    assert sl["staged"] == 1
    assert sl["skipped"] == 1
    t = sl["templates"][0]
    assert t["strategy_key"] == "CONTINUATION_BULL"
    assert t["edge_ratio"] == 2.5


def test_unusual_oi_volume_flag():
    from analytics.go_desk import unusual_oi_volume_flag
    flag = unusual_oi_volume_flag(strike=25500, oi=10000, volume=500, median_oi=2000, median_vol=100)
    assert flag["pass"] is True
    assert flag["oi_unusual"] is True
    normal = unusual_oi_volume_flag(strike=25500, oi=2100, volume=110, median_oi=2000, median_vol=100)
    assert normal["pass"] is False
    # Boundary: oi_mult default 2.5 → exactly 2.5× median passes
    edge = unusual_oi_volume_flag(strike=1, oi=2500, volume=None, median_oi=1000, median_vol=None)
    assert edge["pass"] is True
    below = unusual_oi_volume_flag(strike=1, oi=2499, volume=None, median_oi=1000, median_vol=None)
    assert below["pass"] is False


def test_book_side_and_conflict():
    assert book_side(strategy_key="CONTINUATION_BULL") == "bull"
    assert book_side(strategy_key="CONTINUATION_BEAR") == "bear"
    assert book_side(
        contracts=[{"action": "BUY", "opt_type": "CE", "strike": 25500}]
    ) == "bull"
    assert book_side(
        contracts=[{"action": "BUY", "opt_type": "PE", "strike": 25200}]
    ) == "bear"
    assert book_side(
        contracts=[
            {"action": "SELL", "opt_type": "CE", "strike": 25600},
            {"action": "BUY", "opt_type": "CE", "strike": 25700},
            {"action": "SELL", "opt_type": "PE", "strike": 25200},
            {"action": "BUY", "opt_type": "PE", "strike": 25100},
        ]
    ) == "neutral"
    assert sides_conflict("bull", "bear") is True
    assert sides_conflict("bull", "neutral") is False
    assert sides_same("bull", "bull") is True
    assert sides_same("bear", "bear") is True
    assert sides_same("bull", "bear") is False
    assert sides_same("bull", "neutral") is False


def test_working_fire_advisory_strip_softened_and_conflict():
    open_rows = [{
        "decision_id": "d_open",
        "mode": "directional",
        "strategy_key": "CONTINUATION_BULL",
        "mfe": 8,
        "mae": 2,
        "trail_armed": False,
        "decision": {
            "strategy_key": "CONTINUATION_BULL",
            "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500}],
        },
    }]
    soft = working_fire_advisory(
        strip_decision={"state": "SCOUT", "strategy_key": "CONTINUATION_BULL", "contracts": []},
        open_rows=open_rows,
    )
    assert soft is not None
    assert soft["advisory"] == "strip_softened"
    assert "manage open book" in soft["message"]

    conflict = working_fire_advisory(
        strip_decision={
            "state": "FIRE",
            "strategy_key": "CONTINUATION_BEAR",
            "contracts": [{"action": "BUY", "opt_type": "PE", "strike": 25200}],
        },
        open_rows=open_rows,
    )
    assert conflict["advisory"] == "conflict"
    assert "conflicts" in conflict["message"]

    assert working_fire_advisory(strip_decision={"state": "FIRE"}, open_rows=[]) is None


def _supply_map(lo=25350.0, hi=25450.0, mitigated=False):
    """Minimal structural_map with one unmitigated supply band around 25400."""
    return {
        "spot": 25400.0,
        "summary": "test map",
        "levels": [
            {
                "id": "supply_0",
                "label": "Supply zone",
                "side": "supply",
                "lo": lo,
                "hi": hi,
                "price": (lo + hi) / 2.0,
                "mitigated": mitigated,
            }
        ],
        "overlaps": [],
        "supply_demand": [],
    }


def test_assess_structural_ce_into_supply_soft_and_hard():
    # Spot 25400 sits in interior of 25350–25450 (tol=12.5 → interior 25362.5–25437.5).
    ctx = assess_structural_context(
        _supply_map(),
        spot=25400.0,
        side="CE",
        strike=25500.0,
        strike_step=50,
    )
    assert ctx["available"] is True
    assert "supply_overhead" in ctx["soft"]
    assert "structural_zone_conflict" in ctx["hard"]
    assert ctx["pass"] is False
    assert ctx["invalidation_level"] == 25450.0

    # Break template: soft only — no hard trap block.
    br = assess_structural_context(
        _supply_map(),
        spot=25400.0,
        side="CE",
        strike=25500.0,
        strike_step=50,
        sentinel_type="STRIKE_BREAK_BULL",
    )
    assert "supply_overhead" in br["soft"]
    assert "structural_zone_conflict" not in br["hard"]

    # Mitigated supply is ignored.
    mit = assess_structural_context(
        _supply_map(mitigated=True),
        spot=25400.0,
        side="CE",
        strike=25500.0,
        strike_step=50,
    )
    assert mit["pass"] is True
    assert mit["soft"] == []


def test_directional_hold_on_structural_zone_conflict():
    # Spot trapped in supply interior → hard HOLD (not a silent FIRE vs Home map).
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25400.0, cw=25800.0, pw=25000.0),
        trade_ideas=[_idea(90, side="CE", strike=25400.0)],
        sentinel_score=90,
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=80,
        oi_ts="t",
        structural_map=_supply_map(lo=25350.0, hi=25450.0),
        market_open=True,
    )
    assert "supply_overhead" in d.soft_flags
    assert "structural_zone_conflict" in d.hard_blocks
    assert d.state == "HOLD"
    assert any(e.factor == "structural_zones" for e in d.evidence)
    assert d.invalidation.get("structural_level") == 25450.0


def test_directional_half_on_supply_with_break_template():
    # Break template: opposing supply is soft only → size HALF, state can still FIRE.
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25400.0, cw=25800.0, pw=25000.0),
        trade_ideas=[_idea(90, side="CE", strike=25500.0, play_badge="STRIKE_BREAK")],
        sentinel_score=90,
        sentinel_type="STRIKE_BREAK_BULL",
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=80,
        oi_ts="t",
        structural_map=_supply_map(lo=25350.0, hi=25450.0),
        market_open=True,
    )
    assert "supply_overhead" in d.soft_flags
    assert "structural_zone_conflict" not in d.hard_blocks
    assert d.state == "FIRE"
    assert d.size_tier == "HALF"


def test_assess_opening_auction_plan_and_no_book():
    staged = {
        "status": "STAGED",
        "regime": "CALL_WALL_HOLD",
        "favored_play": "WATCH HOLD ABOVE CALL STRIKE",
        "side_hint": "CE",
    }
    ctx = assess_opening_context(staged, side="CE", market_open=False, mode="directional")
    assert ctx["enter_rule"] == "OPEN_AUCTION_PLAN"
    assert "auction_plan_active" in ctx["soft"]
    assert ctx["catalyst_clear"] is True

    no_book = {
        "status": "STAGED",
        "regime": "AUCTION_BALANCED",
        "favored_play": "NO BOOK TRADE",
        "side_hint": "NONE",
    }
    blocked = assess_opening_context(no_book, side="CE", market_open=False, mode="writer")
    assert blocked["catalyst_clear"] is False
    assert "opening_no_book" in blocked["soft"]
    assert "high_shock_catalyst" in blocked["hard"]


def test_opening_no_book_clears_after_opening_window():
    """7-Dec: NO BOOK TRADE (status SUPERSEDED) rode every GO stage, 09:15 to 13:41."""
    from datetime import datetime, timedelta, timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    watch = {"status": "SUPERSEDED", "favored_play": "NO BOOK TRADE", "side_hint": "NONE"}
    at_open = assess_opening_context(
        watch, side="CE", market_open=True, now=datetime(2026, 12, 7, 9, 15, 44, tzinfo=ist),
    )
    assert "opening_no_book" in at_open["soft"]
    assert at_open["catalyst_clear"] is False
    later = assess_opening_context(
        watch, side="PE", market_open=True, mode="writer",
        now=datetime(2026, 12, 7, 12, 26, 11, tzinfo=ist),
    )
    assert "opening_no_book" not in later["soft"]
    assert later["catalyst_clear"] is True
    assert "high_shock_catalyst" not in later["hard"]


def test_directional_open_auction_enter_rule():
    d = build_directional_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25000.0, cw=25600.0, pw=24400.0),
        trade_ideas=[_idea(90)],
        sentinel_score=90,
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=80,
        oi_ts="t",
        opening_watch={
            "status": "STAGED",
            "regime": "CALL_WALL_HOLD",
            "favored_play": "WATCH HOLD ABOVE CALL STRIKE",
            "side_hint": "CE",
        },
        market_open=False,
    )
    assert d.enter_rule == "OPEN_AUCTION_PLAN"
    assert "auction_plan_active" in d.soft_flags


def test_delta_pref_shifts_strike_otm():
    # Latch 25500 CE: 0.50→25500, 0.35→25550, 0.25→25600 (Nifty step 50).
    assert delta_otm_steps(0.50) == 0
    assert delta_otm_steps(0.35) == 1
    assert delta_otm_steps(0.25) == 2
    assert nudge_strike_for_delta(25500, side="CE", strike_step=50, delta_pref=0.50) == 25500
    assert nudge_strike_for_delta(25500, side="CE", strike_step=50, delta_pref=0.35) == 25550
    assert nudge_strike_for_delta(25500, side="CE", strike_step=50, delta_pref=0.25) == 25600
    assert nudge_strike_for_delta(25500, side="PE", strike_step=50, delta_pref=0.25) == 25400

    base = dict(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(spot=25000.0, cw=25600.0, pw=24400.0),
        trade_ideas=[_idea(90, side="CE", strike=25500.0)],
        sentinel_score=90,
        cvd_aligned=True,
        above_vwap=True,
        breadth_aligned=True,
        target_confluence=80,
        oi_ts="t",
        confirming_types=["ABSORPTION_BULL"],
    )
    d50 = build_directional_decision(**base, delta_pref=0.50)
    d35 = build_directional_decision(**base, delta_pref=0.35)
    d25 = build_directional_decision(**base, delta_pref=0.25)
    assert d50.contracts[0].strike == 25500
    assert d35.contracts[0].strike == 25550
    assert d25.contracts[0].strike == 25600
    assert d25.contracts[0].delta_target == 0.25


def test_writer_catalyst_from_high_shock_risk_level():
    d = build_writer_decision(
        symbol="NIFTY",
        lot_size=65,
        strike_step=50,
        levels=_levels(),
        vol_regime="calm",
        iv=20,
        rv=12,
        oi_ts="t",
        short_call=25700,
        short_put=25100,
        margin_est_inr=100000,
        catalyst_risk_level="HIGH_SHOCK",
        opening_watch={"status": "SUPERSEDED", "favored_play": "MAP ONLY", "side_hint": "NONE"},
        market_open=True,
    )
    assert d.state == "HOLD"
    assert "high_shock_catalyst" in d.hard_blocks
    assert d.context.get("catalyst_clear") is False


def _flow_db(tmp_path, monkeypatch, bars):
    """Temp sentinel.db with 1m NIFTY-FUT bars: [(HH:MM, cvd), ...] on 2026-12-07."""
    import sqlite3

    import sentinel.storage.db as sdb

    db = tmp_path / "sentinel_test.db"
    monkeypatch.setattr(sdb, "_DB_PATH", db)
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE sentinel_bars (instrument_id TEXT, timeframe TEXT, start_ts TEXT, "
        "close REAL, vwap REAL, cvd REAL)"
    )
    for hhmm, cvd in bars:
        con.execute(
            "INSERT INTO sentinel_bars VALUES ('NIFTY-FUT','1m',?,25850.0,25870.0,?)",
            (f"2026-12-07T{hhmm}:00+05:30", cvd),
        )
    con.commit()
    con.close()


def _ist(hh, mm, ss=0):
    from datetime import datetime, timedelta, timezone
    return datetime(2026, 12, 7, hh, mm, ss, tzinfo=timezone(timedelta(hours=5, minutes=30)))


BUY_PE = [{"action": "BUY", "opt_type": "PE", "strike": 25750.0}]
BUY_CE = [{"action": "BUY", "opt_type": "CE", "strike": 25750.0}]


def test_counter_flow_veto_blocks_bearish_leg_on_live_buyer_flow(tmp_path, monkeypatch):
    """7-Dec 12:26 NF BUY PE: the completed 12:25 bar had session CVD +42,027 (floor 40k)."""
    from analytics.go_desk import counter_flow_veto

    _flow_db(tmp_path, monkeypatch, [("12:24", 39_500.0), ("12:25", 42_027.1), ("12:26", 42_101.2)])
    veto = counter_flow_veto("NIFTY", BUY_PE, now=_ist(12, 26, 11))
    assert veto is not None
    assert veto["detail"] == "counter_flow_bearish_leg"
    assert veto["cvd"] == pytest.approx(42_027.1)      # 12:26 bar is not complete yet
    assert counter_flow_veto("NIFTY", BUY_CE, now=_ist(12, 26, 11)) is None


def test_counter_flow_veto_reads_only_completed_bars(tmp_path, monkeypatch):
    """At 09:15:44 no 1m bar has completed; the in-progress 09:15 bar must not be read."""
    from analytics.go_desk import counter_flow_veto, live_session_flow

    _flow_db(tmp_path, monkeypatch, [("09:15", 90_000.0)])
    assert live_session_flow("NIFTY", now=_ist(9, 15, 44)) is None
    assert counter_flow_veto("NIFTY", BUY_PE, now=_ist(9, 15, 44)) is None


def test_counter_flow_veto_ignores_stale_bar_and_mixed_legs(tmp_path, monkeypatch):
    from analytics.go_desk import counter_flow_veto, leg_direction

    _flow_db(tmp_path, monkeypatch, [("12:00", 80_000.0)])
    assert counter_flow_veto("NIFTY", BUY_PE, now=_ist(12, 30)) is None
    strangle = BUY_PE + BUY_CE
    assert leg_direction(strangle) == 0
    assert leg_direction([{"action": "SELL", "opt_type": "CE"}]) == -1
    assert leg_direction([{"action": "SELL", "opt_type": "PE"}]) == 1


def test_counter_flow_veto_blocks_bullish_leg_on_seller_flow(tmp_path, monkeypatch):
    from analytics.go_desk import counter_flow_veto

    _flow_db(tmp_path, monkeypatch, [("13:40", -45_000.0)])
    veto = counter_flow_veto("NIFTY", BUY_CE, now=_ist(13, 41, 4))
    assert veto is not None and veto["detail"] == "counter_flow_bullish_leg"
    assert counter_flow_veto("NIFTY", BUY_PE, now=_ist(13, 41, 4)) is None


def test_opening_auto_fire_blocked_is_clock_only():
    """8-Dec: plan-text NO BOOK skipped Sensex, but Nifty wall-watch still staged at 09:15."""
    from datetime import datetime, timedelta, timezone
    from analytics.go_desk import opening_auto_fire_blocked

    ist = timezone(timedelta(hours=5, minutes=30))
    assert opening_auto_fire_blocked(datetime(2026, 12, 8, 9, 15, tzinfo=ist)) is True
    assert opening_auto_fire_blocked(datetime(2026, 12, 8, 9, 29, tzinfo=ist)) is True
    assert opening_auto_fire_blocked(datetime(2026, 12, 8, 9, 30, tzinfo=ist)) is False
    # Overnight / pre-open clocks are not the opening blackout (session_closed covers them).
    assert opening_auto_fire_blocked(datetime(2026, 12, 10, 1, 40, tzinfo=ist)) is False
    assert opening_auto_fire_blocked(datetime(2026, 12, 8, 9, 0, tzinfo=ist)) is False


def test_chain_book_is_nse_scrape(monkeypatch):
    from types import SimpleNamespace
    from analytics.go_desk import chain_book_is_nse_scrape

    monkeypatch.setattr(
        "app.live_fetcher.latest",
        lambda sym: {"data": SimpleNamespace(source="nse (Dhan fallback)")},
    )
    assert chain_book_is_nse_scrape("NIFTY") is True
    monkeypatch.setattr(
        "app.live_fetcher.latest",
        lambda sym: {"data": SimpleNamespace(source="dhan")},
    )
    assert chain_book_is_nse_scrape("NIFTY") is False

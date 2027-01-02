"""Hand-checkable tests for the isolated Workflow Engine & gex.bs signed extensions."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException

from gex.bs import bs_charm, bs_delta, bs_vanna
from workflow import (
    ActiveTrade,
    BarSignal,
    Candle,
    Category,
    DepthTier,
    EngineConfig,
    FlowState,
    FootprintBar,
    IndexSymbol,
    IntradayWorkflowEngine,
    MarketSnapshot,
    OptionsContext,
    ProfileLevels,
    RadarVerdict,
    Severity,
    SyntheticWallTracker,
    TimeframeRegime,
    WorkflowStore,
    analyze_timeframe,
    analyze_tpo_30m,
    calculate_sizing,
    classify_bar,
    compute_radar,
    get_index_spec,
)
from workflow.router import create_workflow_router


def _c(ts_str: str, o: float, h: float, l: float, c: float, closed: bool = True) -> Candle:
    return Candle(datetime.fromisoformat(ts_str), o, h, l, c, volume=1000.0, is_closed=closed)


def test_index_specs_match_config_confirmed_lots():
    nifty = get_index_spec("NIFTY")
    bnf = get_index_spec("BANKNIFTY")
    sx = get_index_spec("SENSEX")
    # Never revive retired Nifty 75 / Bank Nifty 35 / Sensex 10
    assert nifty.lot_size == 65 and nifty.has_weekly is True and nifty.depth_tier_default == DepthTier.MBP_20
    assert bnf.lot_size == 30 and bnf.has_weekly is False and bnf.depth_tier_default == DepthTier.MBP_20
    assert sx.lot_size == 20 and sx.has_weekly is True and sx.depth_tier_default == DepthTier.MBP_5
    # Substring safety: BANKNIFTY must never resolve to NIFTY
    assert get_index_spec("BANKNIFTY-FUT").lot_size == 30


def test_bs_vanna_and_charm_match_finite_differences():
    S, K, T, sig, r, q = 24500.0, 24800.0, 3.0 / 365.0, 0.16, 0.068, 0.0
    eps_s = 1e-4
    fd_vanna = (
        float(bs_delta(S, K, T, sig + eps_s, r, q, "C"))
        - float(bs_delta(S, K, T, sig - eps_s, r, q, "C"))
    ) / (2.0 * eps_s)
    an_vanna = float(bs_vanna(S, K, T, sig, r, q))
    assert abs(an_vanna - fd_vanna) < 1e-4

    # Charm = -d(delta)/dT (delta change as calendar time moves forward toward expiry)
    eps_t = 1e-5
    for opt in ("C", "P"):
        fd_charm = -(
            float(bs_delta(S, K, T + eps_t, sig, r, q, opt))
            - float(bs_delta(S, K, T - eps_t, sig, r, q, opt))
        ) / (2.0 * eps_t)
        an_charm = float(bs_charm(S, K, T, sig, r, q, opt))
        assert abs(an_charm - fd_charm) < 1e-2

    # Degenerate inputs fail soft to 0.0
    assert float(bs_vanna(S, K, 0.0, sig)) == 0.0
    assert float(bs_charm(S, K, 0.0, sig)) == 0.0


def test_staircase_rule_edge_cases_and_radar():
    p = _c("2026-12-01T09:15:00", 100, 110, 95, 108)
    assert classify_bar(p, _c("2026-12-02T09:15:00", 105, 115, 100, 112)) == BarSignal.STEP_UP
    assert classify_bar(p, _c("2026-12-02T09:15:00", 100, 108, 90, 93)) == BarSignal.STEP_DOWN
    # Green candle trap (close == prior high) -> PAUSE
    assert classify_bar(p, _c("2026-12-02T09:15:00", 100, 115, 98, 110)) == BarSignal.PAUSE
    # 2-ticks-short trap -> PAUSE
    assert classify_bar(p, _c("2026-12-02T09:15:00", 100, 108, 90, 95.1)) == BarSignal.PAUSE
    # Inside & outside -> PAUSE
    assert classify_bar(p, _c("2026-12-02T09:15:00", 100, 108, 97, 105)) == BarSignal.PAUSE
    assert classify_bar(p, _c("2026-12-02T09:15:00", 100, 115, 90, 112)) == BarSignal.PAUSE
    # Forming bar raises ValueError
    with pytest.raises(ValueError):
        classify_bar(p, _c("2026-12-02T09:15:00", 105, 115, 100, 112, closed=False))

    # Balance state after 3 pauses
    bal = [
        _c("2026-12-01T09:15:00", 100, 110, 95, 108),
        _c("2026-12-02T09:15:00", 105, 115, 100, 112),  # STEP_UP
        _c("2026-12-03T09:15:00", 110, 114, 106, 109),  # PAUSE 1
        _c("2026-12-04T09:15:00", 108, 113, 105, 110),  # PAUSE 2
        _c("2026-12-05T09:15:00", 109, 112, 106, 110),  # PAUSE 3 -> BALANCE
    ]
    tf = analyze_timeframe(bal, balance_pause_threshold=3, current_price=110.0)
    assert tf.regime == TimeframeRegime.BALANCE
    assert tf.zone == "MIDDLE_NO_TRADE"

    up_seq = [
        _c("2026-12-01T09:15:00", 100, 110, 95, 108),
        _c("2026-12-02T09:15:00", 105, 120, 100, 118),
    ]
    assert compute_radar(up_seq, up_seq, up_seq).verdict == RadarVerdict.CLEAR_SKY
    assert compute_radar(up_seq, up_seq, bal).verdict == RadarVerdict.MIXED_WEATHER


def test_tpo_excludes_final_period_from_tails():
    bars = [
        _c("2026-12-18T09:20:00", 24500, 24520, 24490, 24510),
        _c("2026-12-18T10:20:00", 24510, 24520, 24490, 24505),
        # Final 15:00-15:30 spike creates single prints that must NOT count as a rejection tail
        _c("2026-12-18T15:05:00", 24505, 24580, 24505, 24575),
    ]
    summary = analyze_tpo_30m(bars, bin_pts=5.0, expected_daily_move=120.0)
    assert summary.has_tail_high is False
    assert summary.ib15_high == 24520.0
    assert summary.ib60_low == 24490.0


def test_fail_loud_when_futures_missing_and_sensex_low_confidence():
    eng = IntradayWorkflowEngine()
    snap = MarketSnapshot(
        symbol=IndexSymbol.NIFTY,
        timestamp=datetime(2026, 12, 18, 10, 30),
        spot_price=24500.0,
        futures_price=None,
        futures_feed_age_sec=0.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0),
        profile=ProfileLevels(pd_val=24450.0, pd_vah=24600.0),
        flow=FlowState(),
    )
    assert snap.has_valid_futures is False
    assert snap.basis is None
    assert snap.spot_to_futures(24400.0) is None
    events = eng.process_snapshot(snap)
    assert any(e.category == Category.HEALTH and e.severity == Severity.CRITICAL for e in events)

    tracker = SyntheticWallTracker(wall_min_qty=5000.0)
    assert tracker.evaluate_depth_level(
        symbol=IndexSymbol.SENSEX, price=80500.0, side="BID",
        visible_qty=10000.0, traded_qty_at_price=0.0, ticks_away=2,
        depth_tier=DepthTier.MBP_5, slice_count=200,
    ) is None
    ev = tracker.evaluate_depth_level(
        symbol=IndexSymbol.SENSEX, price=80500.0, side="BID",
        visible_qty=1000.0, traded_qty_at_price=100.0, ticks_away=2,
        depth_tier=DepthTier.MBP_5, slice_count=200,
    )
    assert ev is not None and ev.status == "PULLED" and ev.low_confidence is True


def test_catch_loud_room_exit_persistence_and_mc_drift():
    eng = IntradayWorkflowEngine(config=EngineConfig(monte_carlo_dd_cone_r=5.0))
    trade = ActiveTrade(
        trade_id="T1", symbol=IndexSymbol.NIFTY, side="LONG",
        entry_price=24470.0, stop_price=24440.0, lots=2,
    )

    def _snap(minute: int, hi: float, lo: float, cl: float, delta: float, rel_vol: float, rs=None):
        ts = datetime(2026, 12, 18, 10, minute)
        return MarketSnapshot(
            symbol=IndexSymbol.NIFTY,
            timestamp=ts,
            spot_price=24460.0,
            futures_price=24475.0,
            futures_feed_age_sec=0.5,
            options=OptionsContext(net_gex=5e9, gamma_flip=24400.0, put_wall=24455.0, atm_iv=14.0),
            profile=ProfileLevels(pd_val=24470.0, pd_vah=24600.0, pd_poc=24530.0),
            flow=FlowState(relative_volume=rel_vol),
            latest_footprint=FootprintBar(
                timestamp=ts, open=24465.0, high=hi, low=lo, close=cl,
                total_volume=5000.0, bid_volume=1500.0, ask_volume=3500.0, bar_delta=delta,
                candle_poc=24470.0, bottom_ratio=15.0, stacked_buy_imbalances=3,
                heavy_bid_at_low=True, is_closed=True,
            ),
            active_trades=[trade],
            closed_trade_r_results=rs or [],
        )

    # Bar 1: establishes best_favorable_price=24490 and triggers THE CATCH
    ev1 = eng.process_snapshot(_snap(35, 24490.0, 24462.0, 24482.0, 1200.0, 1.5))
    assert any(e.category == Category.SETUP for e in ev1)
    # Bar 2: heavy aligned delta, stalls (hi=24488 < 24490) -> stall=1
    eng.process_snapshot(_snap(40, 24488.0, 24470.0, 24480.0, 1100.0, 1.6))
    # Bar 3: heavy aligned delta, stalls again -> stall=2 -> CRITICAL LOUD ROOM EXIT
    ev3 = eng.process_snapshot(_snap(45, 24489.0, 24472.0, 24478.0, 1300.0, 1.7, rs=[-2.0, -2.0, -1.5]))
    assert any(e.category == Category.EXIT and e.severity == Severity.CRITICAL for e in ev3)
    assert any(e.category == Category.RISK and "EDGE_OR_REGIME_DRIFT" in e.title for e in ev3)


def test_footprint_metrics_and_vwap_relvol():
    import json
    from workflow.footprint_metrics import compute_vwap_twap_and_relvol, enrich_footprint_bar, swing_trend_pair

    cells = {
        "24520": [100, 10],     # top ask=10
        "24515": [100, 200],    # 2nd from top ask=200 -> top_ratio = 20.0
        "24510": [100, 900],    # buy imb vs 100 below
        "24505": [100, 950],    # buy imb vs 100 below
        "24500": [100, 980],    # buy imb vs 100 below (3 stacked!)
        "24495": [100, 100],
    }
    fp = enrich_footprint_bar(
        timestamp=datetime(2026, 12, 18, 10, 30),
        open_px=24500.0, high_px=24520.0, low_px=24495.0, close_px=24518.0,
        total_volume=3840.0, bar_delta=2540.0, candle_poc=24500.0,
        cells_raw=json.dumps(cells), bin_pts=5.0, lot_size=65,
    )
    assert fp.top_ratio == 20.0
    assert fp.stacked_buy_imbalances >= 3
    assert fp.volume_at_all_prices is True

    bars = [
        _c("2026-12-18T09:15:00", 100, 105, 95, 100),
        _c("2026-12-18T09:20:00", 100, 110, 98, 108),
    ]
    vw2 = compute_vwap_twap_and_relvol(bars)
    assert vw2["vwap"] is not None and vw2["vwap_upper_2sd"] is None
    bars.append(_c("2026-12-18T09:25:00", 108, 115, 104, 112))
    vw3 = compute_vwap_twap_and_relvol(bars)
    assert vw3["vwap_upper_2sd"] is not None and vw3["vwap_upper_2sd"] > vw3["vwap"]
    assert swing_trend_pair([1, 2, 3, 2, 4, 5], window=3) == "HH"
    assert swing_trend_pair([5, 4, 3, 4, 2, 1], window=3) == "LL"


def test_sizing_freeze_split_uses_confirmed_nifty_65():
    spec = get_index_spec("NIFTY")
    bnf = get_index_spec("BANKNIFTY")
    assert spec.freeze_qty == 1755  # 27 * 65
    assert bnf.freeze_qty == 600    # 20 * 30 (NSE/FAOP/77683 effective 2026-12-01)
    res = calculate_sizing(
        spec=spec,
        max_account_drawdown=500000.0,  # 1/5 budget = 100,000
        entry_price=24500.0,
        stop_price=24460.0,             # 40 pts * 65 = 2,600 / lot -> 38 lots = 2,470 qty
        instrument="FUT",
    )
    assert res["lot_size"] == 65
    assert res["risk_budget"] == 100000.0
    assert res["recommended_lots"] == 38
    assert res["total_qty"] == 2470
    # Every tranche MUST be an exact whole-lot multiple <= freeze_qty
    assert res["freeze_tranches"] == [1755, 715]
    assert all(q % 65 == 0 and q <= 1755 for q in res["freeze_tranches"])
    assert res["requires_split"] is True


def test_router_security_validation_and_wal_store(tmp_path: Path):
    from workflow.router import ReplayRequest, TradeCloseRequest, TradeRegisterRequest

    store = WorkflowStore(db_path=tmp_path / "wf.db")
    eng = IntradayWorkflowEngine(store=store)
    router = create_workflow_router(engine=eng)
    app = FastAPI()
    app.include_router(router)

    paths = set(app.openapi()["paths"].keys())
    assert "/api/workflow/state" in paths
    assert "/api/workflow/notifications" in paths
    assert "/api/workflow/stream" in paths
    assert "/api/workflow/sizing" in paths
    assert "/api/workflow/flight-plans" in paths
    assert "/api/workflow/trades" in paths
    assert "/api/workflow/replay" in paths

    ep = {r.path: r.endpoint for r in router.routes if hasattr(r, "path")}
    body = ep["/api/workflow/state"](symbol="BANKNIFTY")
    assert body["symbol"] == "BANKNIFTY"
    assert body["lot_size"] == 30
    assert body["freeze_qty"] == 600
    assert body["sign_model"] == "short_call_short_put"

    # Unknown symbol MUST fail loud with HTTP 400 (no silent NIFTY fallback)
    with pytest.raises(HTTPException) as exc_sym:
        ep["/api/workflow/state"](symbol="BTCUSDT")
    assert exc_sym.value.status_code == 400

    # Path traversal in replay db_path MUST fail with HTTP 400
    with pytest.raises(HTTPException) as exc_db:
        ep["/api/workflow/replay"](ReplayRequest(symbol="NIFTY", db_path="/tmp/evil.db"))
    assert exc_db.value.status_code == 400

    with pytest.raises(HTTPException) as exc:
        ep["/api/workflow/notifications"](symbol=None, severity="BOGUS", category=None, limit=100)
    assert exc.value.status_code == 400

    sz = ep["/api/workflow/sizing"](
        symbol="NIFTY", entry=24500.0, stop=24480.0, instrument="FUT", delta=1.0, max_dd=100000.0
    )
    assert sz["lot_size"] == 65

    tr_res = ep["/api/workflow/trades"](
        TradeRegisterRequest(
            symbol="NIFTY", trade_id="DEMO1", side="LONG",
            entry_price=24500, stop_price=24480, lots=2,
        )
    )
    assert tr_res["ok"] is True
    assert eng.get_state(IndexSymbol.NIFTY).trades_triggered_today == 1

    # Cross-symbol close MUST NOT close NIFTY's DEMO1 trade
    assert ep["/api/workflow/trades/{trade_id}/close"](
        "DEMO1", TradeCloseRequest(symbol="SENSEX", r_result=-9.0)
    )["ok"] is False
    cl_res = ep["/api/workflow/trades/{trade_id}/close"](
        "DEMO1", TradeCloseRequest(symbol="NIFTY", r_result=1.8)
    )
    assert cl_res["ok"] is True
    assert store.load_closed_r_results(IndexSymbol.NIFTY) == [1.8]


def test_review_regressions_session_clock_staircase_greeks_mc():
    from datetime import timezone
    from workflow import SessionPhase, resolve_session_phase
    from workflow.adapter import _compute_signed_bs_greeks

    # 10:00 UTC == 15:30 IST -> CLOSING_SESSION (exact boundary, never 15:30:59 AFTERNOON)
    utc_1530_ist = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    assert resolve_session_phase(utc_1530_ist, is_expiry=True) == SessionPhase.CLOSING_SESSION
    assert resolve_session_phase(utc_1530_ist, is_expiry=False) == SessionPhase.CLOSING_SESSION
    utc_1529_ist = datetime(2026, 12, 18, 9, 59, tzinfo=timezone.utc)
    assert resolve_session_phase(utc_1529_ist, is_expiry=True) == SessionPhase.AFTERNOON_CHARM_AND_CLOSE

    # Long-format contracts DataFrame-like records produce non-zero signed vanna & charm
    long_contracts = [
        {"strike": 24500.0, "type": "C", "oi": 100000, "iv": 14.5, "expiry": "2026-12-22"},
        {"strike": 24500.0, "type": "P", "oi": 120000, "iv": 15.2, "expiry": "2026-12-22"},
    ]
    gk = _compute_signed_bs_greeks(
        long_contracts, 24500.0, 65, datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
    )
    assert gk["vanna"] is not None and gk["vanna"] != 0.0
    assert gk["charm"] is not None and gk["charm"] != 0.0
    assert gk["atm_iv_pct"] == 14.5

    # Staircase balance exit: STEP_UP closing INSIDE wall_high must remain in BALANCE
    bal_plus_inside_step = [
        _c("2026-12-01T09:15:00", 100, 110, 95, 108),
        _c("2026-12-02T09:15:00", 105, 120, 100, 118),  # STEP_UP
        _c("2026-12-03T09:15:00", 115, 125, 102, 110),  # PAUSE 1 (wall_high=125, wall_low=100)
        _c("2026-12-04T09:15:00", 108, 112, 103, 107),  # PAUSE 2
        _c("2026-12-05T09:15:00", 106, 111, 104, 108),  # PAUSE 3 -> BALANCE [100, 125]
        _c("2026-12-06T09:15:00", 108, 118, 106, 116),  # STEP_UP vs prev, BUT 116 < 125 wall_high!
    ]
    tf = analyze_timeframe(bal_plus_inside_step, balance_pause_threshold=3)
    assert tf.regime == TimeframeRegime.BALANCE

    # MonteCarloMonitor switches to BOOTSTRAP_1000 when >= 10 trades exist
    eng = IntradayWorkflowEngine()
    rs = [1.5, -1.0, 2.0, -1.0, -1.0, 1.8, -1.0, 1.2, -1.0, 0.8, -1.0, 1.6]
    eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY,
        timestamp=datetime(2026, 12, 18, 10, 30),
        spot_price=24500.0,
        futures_price=24520.0,
        futures_feed_age_sec=0.5,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0),
        profile=ProfileLevels(),
        flow=FlowState(),
        closed_trade_r_results=rs,
    ))
    st = eng.get_state(IndexSymbol.NIFTY)
    assert st.mc_mode == "BOOTSTRAP_1000"
    assert st.mc_p5_dd_r is not None and st.mc_p5_dd_r > 0


def test_bucket2_detectors_and_real_historical_loader():
    from workflow.historical_loader import (
        empirical_median_daily_range,
        load_prior_session_context_from_sentinel,
        load_real_daily_bars,
        resample_completed_mtf,
    )

    # Verify real synced data loads with authentic OHLC when local data is present (skip in clean CI checkout)
    has_real_hist = (Path("data/journal/dhan_futures").exists() and Path("data/sentinel.db").exists())
    if has_real_hist:
        for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
            daily = load_real_daily_bars(sym)
            if len(daily) < 20:
                continue
            assert any(b.high > max(b.open, b.close) or b.low < min(b.open, b.close) for b in daily)
            m, w, d = resample_completed_mtf(daily, "2026-12-21")
            assert len(m) >= (2 if sym != "SENSEX" else 1) and len(w) >= 4 and len(d) >= 20
            radar = compute_radar(m, w, d)
            assert radar.verdict in (RadarVerdict.CLEAR_SKY, RadarVerdict.STORM, RadarVerdict.MIXED_WEATHER)
            assert empirical_median_daily_range(sym) is not None

        ctx = load_prior_session_context_from_sentinel("NIFTY", "2026-12-21", 5.0)
        assert ctx["pd_vah"] is not None and ctx["pd_poc"] is not None and ctx["pd_val"] is not None

    # CVD Divergence + Candle POC Drop Trap + DD Bridge Fill + FlightPlan FSM
    eng = IntradayWorkflowEngine()
    ts0 = datetime(2026, 12, 18, 10, 35)
    fp1 = FootprintBar(
        timestamp=ts0, open=24500, high=24530, low=24495, close=24510,
        total_volume=4000, bid_volume=1800, ask_volume=2200, bar_delta=400,
        candle_poc=24515, top_ratio=14.0, heavy_ask_at_high=True, is_closed=True,
    )
    eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts0, spot_price=24500.0, futures_price=24510.0,
        futures_feed_age_sec=0.5,
        options=OptionsContext(net_gex=-5e9, gamma_flip=24505.0, atm_iv=14.0),
        profile=ProfileLevels(pd_vah=24520.0, pd_val=24450.0, day_type="DOUBLE_DISTRIBUTION", single_print_zones=[(24490.0, 24510.0)]),
        flow=FlowState(price_swing_trend="LH", cvd_swing_trend="HH", vwap=24512.0),
        latest_footprint=fp1,
    ))
    ts1 = datetime(2026, 12, 18, 10, 40)
    fp2 = FootprintBar(
        timestamp=ts1, open=24510, high=24512, low=24485, close=24495,
        total_volume=5000, bid_volume=3500, ask_volume=1500, bar_delta=-2000,
        candle_poc=24500, top_ratio=2.0, is_closed=True,
    )
    # Day 1 fix: candle_poc_drop_trap is strictly location-gated (test at PD_VAH)
    ev2 = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts1, spot_price=24485.0, futures_price=24515.0,
        futures_feed_age_sec=0.5,
        options=OptionsContext(net_gex=-5e9, gamma_flip=24505.0, atm_iv=14.0),
        profile=ProfileLevels(pd_vah=24520.0, pd_val=24450.0, day_type="DOUBLE_DISTRIBUTION", single_print_zones=[(24490.0, 24510.0)]),
        flow=FlowState(price_swing_trend="LH", cvd_swing_trend="HH", vwap=24512.0),
        latest_footprint=fp2,
    ))
    titles = " | ".join(e.title for e in ev2)
    assert "Candle POC Drop Trap" in titles
    assert "Double-Dist Single-Print Bridge Filling" in titles
    assert "Unfinished Auction High" in titles

    # Empirical median range overrides config fallback in IB15 fuel check
    ev_ib = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 18, 9, 35),
        spot_price=24500.0, futures_price=24510.0, futures_feed_age_sec=0.5,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0),
        profile=ProfileLevels(ib15_high=24680.0, ib15_low=24500.0),  # 180 pts vs 294.4 -> 61% >= 55%
        flow=FlowState(),
        empirical_median_range_pts=294.4,
    ))
    assert any("empirical median" in e.title for e in ev_ib)


def test_day1_p0_hygiene_fixes_and_outcomes(tmp_path: Path):
    # 1. Edge-triggered futures stale alert + quiet-tape limit (no 60s flood)
    store = WorkflowStore(db_path=tmp_path / "wf_p0.db")
    eng = IntradayWorkflowEngine(store=store)
    s_stale_1 = MarketSnapshot(
        symbol=IndexSymbol.SENSEX, timestamp=datetime(2026, 12, 22, 10, 0),
        spot_price=83500.0, futures_price=83600.0, futures_feed_age_sec=12.0,  # OK for SENSEX (60s)!
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    )
    assert not any(e.dedupe_key == "futures_feed_stale" for e in eng.process_snapshot(s_stale_1))

    s_stale_2 = MarketSnapshot(
        symbol=IndexSymbol.SENSEX, timestamp=datetime(2026, 12, 22, 10, 1),
        spot_price=83500.0, futures_price=83600.0, futures_feed_age_sec=90.0,  # STALE (>60s), t=0s
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    )
    ev_out_1 = eng.process_snapshot(s_stale_2)
    assert not any(e.dedupe_key == "futures_feed_stale" for e in ev_out_1)
    assert eng.get_state(IndexSymbol.SENSEX).last_gate3_state == "HALTED"
    # Elapsed 90s+ (>= futures_stale_alert_delay_sec) -> emits CRITICAL ONCE!
    s_stale_3 = MarketSnapshot(
        symbol=IndexSymbol.SENSEX, timestamp=datetime(2026, 12, 22, 10, 2, 35),
        spot_price=83500.0, futures_price=83600.0, futures_feed_age_sec=185.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    )
    ev_out = eng.process_snapshot(s_stale_3)
    assert sum(1 for e in ev_out if e.dedupe_key == "futures_feed_stale") == 1
    # Still stale -> NO duplicate alert!
    s_stale_4 = MarketSnapshot(
        symbol=IndexSymbol.SENSEX, timestamp=datetime(2026, 12, 22, 10, 3, 5),
        spot_price=83500.0, futures_price=83600.0, futures_feed_age_sec=215.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    )
    assert not any(e.dedupe_key == "futures_feed_stale" for e in eng.process_snapshot(s_stale_4))
    # Recovery emits INFO once
    ev_rec = eng.process_snapshot(s_stale_1.__class__(
        symbol=IndexSymbol.SENSEX, timestamp=datetime(2026, 12, 22, 10, 3),
        spot_price=83500.0, futures_price=83600.0, futures_feed_age_sec=2.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    ))
    assert any(e.dedupe_key == "futures_feed_recovered" for e in ev_rec)

    # 2. SyntheticWallTracker rejects 1-lot fake icebergs below min_iceberg_qty
    tr = SyntheticWallTracker(wall_min_qty=5000.0, iceberg_ratio=3.0, iceberg_min_qty=1000.0)
    assert tr.evaluate_depth_level(
        symbol=IndexSymbol.BANKNIFTY, price=63300.0, side="ASK",
        visible_qty=30.0, traded_qty_at_price=120.0, ticks_away=1,
    ) is None
    assert tr.evaluate_depth_level(
        symbol=IndexSymbol.BANKNIFTY, price=63300.0, side="ASK",
        visible_qty=300.0, traded_qty_at_price=1500.0, ticks_away=1,
    ).status == "ICEBERG"

    # 3. Directional bo_blocked_charm: Call-Heavy + Charm Suppress (portfolio charm > 0) MUST allow DOWN breakouts!
    eng2 = IntradayWorkflowEngine(store=store)
    prev_b = _c("2026-12-22T09:40:00", 24520, 24525, 24480, 24490)
    fp_dn = FootprintBar(
        timestamp=datetime(2026, 12, 22, 9, 45), open=24490, high=24492, low=24450, close=24460,
        total_volume=6000, bid_volume=4500, ask_volume=1500, bar_delta=-3000, candle_poc=24470, is_closed=True,
    )
    ev_bo = eng2.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 9, 45),
        spot_price=24460.0, futures_price=24460.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, charm_net=1e8, atm_iv=14.0),  # Call-Heavy + Charm Suppress
        profile=ProfileLevels(pd_vah=24600.0, pd_val=24450.0, ib15_high=24600.0, ib15_low=24500.0),
        flow=FlowState(vwap=24520.0, relative_volume=1.5),
        latest_footprint=fp_dn,
        recent_5m_bars=[prev_b, _c("2026-12-22T09:45:00", 24490, 24492, 24450, 24460)],
    ))
    assert not any(e.dedupe_key in ("bo_blocked_charm", "bo_blocked_charm_up") for e in ev_bo)
    assert any(e.dedupe_key == "ib15_bo_DOWN" for e in ev_bo)

    # 4. Auto-seeded Flight Plans persisted & signal outcome tracked
    assert len(store.load_flight_plans(IndexSymbol.NIFTY, "2026-12-22")) >= 1
    store.record_signal_entry(
        event_id="ev1", symbol="NIFTY", session_date="2026-12-22",
        signal_ts="2026-12-22T10:00:00", dedupe_key="candle_poc_drop_trap",
        title="Test Short", direction="SHORT", entry_price=24500.0,
    )
    store.update_signal_outcomes("NIFTY", "2026-12-22", datetime(2026, 12, 22, 10, 16), 24470.0)
    out = store.load_signal_outcomes("NIFTY")
    assert out["summary"]["15m"]["n"] == 1 and out["summary"]["15m"]["avg_pts"] == 30.0


def test_review2_signal_directions_ltp_guard_eod_outcomes_and_dd_zone(tmp_path: Path):
    from datetime import date
    from workflow.models import FlightPlan

    # 1. Frozen-LTP blind spot: fresh depth heartbeat MUST NOT mask frozen LTP (>3x quiet-tape limit)
    store = WorkflowStore(db_path=tmp_path / "wf_r2.db")
    eng = IntradayWorkflowEngine(store=store)
    snap_frozen = MarketSnapshot(
        symbol=IndexSymbol.NIFTY,
        timestamp=datetime(2026, 12, 22, 10, 10),
        spot_price=24500.0,
        futures_price=24510.0,
        futures_feed_age_sec=120.0,   # frozen > max(3*20, 60) = 60s
        futures_depth_age_sec=1.0,    # depth WS still heartbeating!
        options=OptionsContext(net_gex=5e9, atm_iv=14.0),
        profile=ProfileLevels(),
        flow=FlowState(),
    )
    ev_frozen_1 = eng.process_snapshot(snap_frozen)
    assert not any(e.dedupe_key == "futures_feed_stale" for e in ev_frozen_1)
    assert eng.get_state(IndexSymbol.NIFTY).last_gate3_state == "HALTED"
    snap_frozen_2 = MarketSnapshot(
        symbol=IndexSymbol.NIFTY,
        timestamp=datetime(2026, 12, 22, 10, 11, 35),
        spot_price=24500.0,
        futures_price=24510.0,
        futures_feed_age_sec=215.0,
        futures_depth_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0),
        profile=ProfileLevels(),
        flow=FlowState(),
    )
    ev_frozen = eng.process_snapshot(snap_frozen_2)
    assert any(e.dedupe_key == "futures_feed_stale" for e in ev_frozen)
    assert eng.get_state(IndexSymbol.NIFTY).last_gate3_state == "HALTED"

    # Recovery without a new closed 5m footprint bar MUST unstick last_gate3_state
    snap_recovered = MarketSnapshot(
        symbol=IndexSymbol.NIFTY,
        timestamp=datetime(2026, 12, 22, 10, 12),
        spot_price=24500.0,
        futures_price=24512.0,
        futures_feed_age_sec=1.5,
        futures_depth_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0),
        profile=ProfileLevels(),
        flow=FlowState(),
    )
    ev_rec = eng.process_snapshot(snap_recovered)
    assert any(e.dedupe_key == "futures_feed_recovered" for e in ev_rec)
    assert eng.get_state(IndexSymbol.NIFTY).last_gate3_state == "WATCHING"

    # 2. Explicit evidence["direction"] on sweep_confirm_* (HIGH -> SHORT, LOW -> LONG) and bearish fp_trg_* (SHORT)
    eng_dir = IntradayWorkflowEngine(store=store)
    st_dir = eng_dir.get_state(IndexSymbol.NIFTY)
    st_dir.session_date = date(2026, 12, 22)
    st_dir.pre_market_completed = True
    st_dir.flight_plans = [
        FlightPlan(
            plan_id="FP_SHORT_T",
            direction="BEARISH",
            trigger_level_name="PD_VAH",
            trigger_price=24600.0,
            required_confirmation="THE_STALL",
            target_price=24500.0,
            invalidation="Close above 24650",
            status="VALIDATED",
        )
    ]
    # Drive 6 consecutive 5m bars confirming HIGH sweep @ PD_VAH and LOW sweep @ PD_VAL; trigger THE_STALL on bar 1
    confirmed_events = []
    for i in range(6):
        ts_b = datetime(2026, 12, 22, 10, 15 + 5 * i)
        if i == 0:
            fp_b = FootprintBar(
                timestamp=ts_b, open=24595.0, high=24610.0, low=24585.0, close=24590.0,
                total_volume=6000.0, bid_volume=4200.0, ask_volume=1800.0, bar_delta=-2400.0,
                candle_poc=24600.0, top_ratio=20.0, stacked_sell_imbalances=4,
                shrinking_asks_to_top=True, heavy_ask_at_high=True, is_closed=True,
            )
        else:
            fp_b = FootprintBar(
                timestamp=ts_b, open=24590.0, high=24595.0, low=24580.0, close=24588.0,
                total_volume=3000.0, bid_volume=1500.0, ask_volume=1500.0, bar_delta=-100.0,
                candle_poc=24588.0, is_closed=True,
            )
        ev_i = eng_dir.process_snapshot(MarketSnapshot(
            symbol=IndexSymbol.NIFTY, timestamp=ts_b, spot_price=24588.0, futures_price=24590.0,
            futures_feed_age_sec=1.0,
            options=OptionsContext(net_gex=5e9, atm_iv=14.0),
            profile=ProfileLevels(pd_vah=24600.0, pd_val=24450.0),
            flow=FlowState(relative_volume=1.5),
            latest_footprint=fp_b,
        ))
        confirmed_events.extend(ev_i)

    fp_trg_ev = [e for e in confirmed_events if e.dedupe_key == "fp_trg_FP_SHORT_T"]
    assert fp_trg_ev and fp_trg_ev[0].evidence["direction"] == "SHORT"
    sw_hi_ev = [e for e in confirmed_events if e.dedupe_key == "sweep_confirm_PD_VAH"]
    assert sw_hi_ev and sw_hi_ev[0].evidence["direction"] == "SHORT"

    # Verify LOW sweep -> LONG
    eng_low = IntradayWorkflowEngine(store=store)
    low_events = []
    for i in range(6):
        ts_b = datetime(2026, 12, 22, 11, 0 + 5 * i)
        if i == 0:
            fp_l = FootprintBar(
                timestamp=ts_b, open=24455.0, high=24465.0, low=24440.0, close=24460.0,
                total_volume=5000.0, bid_volume=1500.0, ask_volume=3500.0, bar_delta=2000.0,
                candle_poc=24450.0, is_closed=True,
            )
        else:
            fp_l = FootprintBar(
                timestamp=ts_b, open=24460.0, high=24468.0, low=24455.0, close=24462.0,
                total_volume=3000.0, bid_volume=1400.0, ask_volume=1600.0, bar_delta=100.0,
                candle_poc=24462.0, is_closed=True,
            )
        low_events.extend(eng_low.process_snapshot(MarketSnapshot(
            symbol=IndexSymbol.NIFTY, timestamp=ts_b, spot_price=24462.0, futures_price=24462.0,
            futures_feed_age_sec=1.0,
            options=OptionsContext(net_gex=5e9, atm_iv=14.0),
            profile=ProfileLevels(pd_vah=24600.0, pd_val=24450.0),
            flow=FlowState(relative_volume=1.3),
            latest_footprint=fp_l,
        )))
    sw_lo_ev = [e for e in low_events if e.dedupe_key == "sweep_confirm_PD_VAL"]
    assert sw_lo_ev and sw_lo_ev[0].evidence["direction"] == "LONG"

    # Verify stored outcomes recorded SHORT (not inverted LONG) for fp_trg & sweep_confirm_PD_VAH
    recorded = {r["dedupe_key"]: r["direction"] for r in store.load_signal_outcomes("NIFTY")["outcomes"]}
    assert recorded["fp_trg_FP_SHORT_T"] == "SHORT"
    assert recorded["sweep_confirm_PD_VAH"] == "SHORT"
    assert recorded["sweep_confirm_PD_VAL"] == "LONG"

    # 3. EOD EXPIRED persistence for BOTH ARMED and VALIDATED flight plans + POST_MARKET freezes ret_eod
    store_eod = WorkflowStore(db_path=tmp_path / "wf_eod.db")
    eng_eod = IntradayWorkflowEngine(store=store_eod)
    st_eod = eng_eod.get_state(IndexSymbol.NIFTY)
    st_eod.session_date = date(2026, 12, 22)
    st_eod.pre_market_completed = True
    st_eod.flight_plans = [
        FlightPlan("FP_ARM", "BULLISH", "PD_VAL", 24450.0, "THE_CATCH", 24600.0, "Close below 24400", status="ARMED"),
        FlightPlan("FP_VAL", "BEARISH", "PD_VAH", 24600.0, "THE_STALL", 24450.0, "Close above 24650", status="VALIDATED"),
    ]
    store_eod.record_signal_entry(
        event_id="eod_sig", symbol="NIFTY", session_date="2026-12-22",
        signal_ts="2026-12-22T14:00:00", dedupe_key="catch_PD_VAL",
        title="Test Long", direction="LONG", entry_price=24500.0,
    )
    # 15:35 IST = CLOSING_SESSION -> expires ARMED & VALIDATED in DB and updates ret_eod to +50
    eng_eod.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 15, 35),
        spot_price=24550.0, futures_price=24550.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0), profile=ProfileLevels(), flow=FlowState(),
    ))
    persisted_plans = {p.plan_id: p.status for p in store_eod.load_flight_plans(IndexSymbol.NIFTY, "2026-12-22")}
    assert persisted_plans["FP_ARM"] == "EXPIRED"
    assert persisted_plans["FP_VAL"] == "EXPIRED"
    # 16:00 IST = POST_MARKET -> MUST NOT overwrite ret_eod (+50) with +200
    eng_eod.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 16, 0),
        spot_price=24700.0, futures_price=24700.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0), profile=ProfileLevels(), flow=FlowState(),
    ))
    eod_row = store_eod.load_signal_outcomes("NIFTY")["outcomes"][0]
    assert eod_row["ret_eod"] == 50.0

    # 4. update_signal_outcomes: cross-date rejected, late >600s leaves ret_5m=None, no-op skips UPDATE
    store_out = WorkflowStore(db_path=tmp_path / "wf_out.db")
    store_out.record_signal_entry(
        event_id="sig_b", symbol="NIFTY", session_date="2026-12-22",
        signal_ts="2026-12-22T10:00:00", dedupe_key="stall_PD_VAH",
        title="Test Short", direction="SHORT", entry_price=24500.0,
    )
    # Cross-date ignored
    store_out.update_signal_outcomes("NIFTY", "2026-12-22", datetime(2026, 12, 23, 10, 5), 24000.0)
    r0 = store_out.load_signal_outcomes("NIFTY")["outcomes"][0]
    assert r0["ret_5m"] is None and r0["ret_eod"] is None
    # Late +12m (720s > 600s) MUST leave ret_5m=None while still updating ret_eod/mfe
    store_out.update_signal_outcomes("NIFTY", "2026-12-22", datetime(2026, 12, 22, 10, 12), 24480.0)
    r1 = store_out.load_signal_outcomes("NIFTY")["outcomes"][0]
    assert r1["ret_5m"] is None and r1["ret_eod"] == 20.0
    # Unchanged price/horizons skips WAL write (updated_at unchanged)
    with store_out._conn() as conn:
        ts_before = conn.execute("SELECT updated_ts FROM workflow_signal_outcomes WHERE event_id = 'sig_b'").fetchone()[0]
    store_out.update_signal_outcomes("NIFTY", "2026-12-22", datetime(2026, 12, 22, 10, 13), 24480.0)
    with store_out._conn() as conn:
        ts_after = conn.execute("SELECT updated_ts FROM workflow_signal_outcomes WHERE event_id = 'sig_b'").fetchone()[0]
    assert ts_after == ts_before

    # 5. Put-Heavy x Charm Support (net_gex < 0, charm_net < 0) blocks DOWN breaks & allows UP breaks
    eng_put = IntradayWorkflowEngine(store=store_out)
    prev_up = _c("2026-12-22T09:40:00", 24595, 24615, 24590, 24610)
    fp_up = FootprintBar(
        timestamp=datetime(2026, 12, 22, 9, 45), open=24590, high=24630, low=24588, close=24620,
        total_volume=6000, bid_volume=1500, ask_volume=4500, bar_delta=3000, candle_poc=24610, is_closed=True,
    )
    ev_up = eng_put.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 9, 45),
        spot_price=24620.0, futures_price=24620.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, charm_net=-1e8, atm_iv=14.0),  # Put-Heavy + Charm Support
        profile=ProfileLevels(pd_vah=24650.0, pd_val=24450.0, ib15_high=24600.0, ib15_low=24500.0),
        flow=FlowState(vwap=24560.0, relative_volume=1.5),
        latest_footprint=fp_up,
        recent_5m_bars=[prev_up, _c("2026-12-22T09:45:00", 24590, 24630, 24588, 24620)],
    ))
    assert not any(e.dedupe_key in ("bo_blocked_charm_up", "bo_blocked_charm_dn") for e in ev_up)
    assert any(e.dedupe_key == "ib15_bo_UP" for e in ev_up)

    eng_put_dn = IntradayWorkflowEngine(store=WorkflowStore(db_path=tmp_path / "wf_put_dn.db"))
    prev_dn = _c("2026-12-22T09:40:00", 24520, 24525, 24480, 24490)
    fp_dn = FootprintBar(
        timestamp=datetime(2026, 12, 22, 9, 45), open=24490, high=24492, low=24450, close=24460,
        total_volume=6000, bid_volume=4500, ask_volume=1500, bar_delta=-3000, candle_poc=24470, is_closed=True,
    )
    ev_dn_blk = eng_put_dn.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 9, 45),
        spot_price=24460.0, futures_price=24460.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, charm_net=-1e8, atm_iv=14.0),  # Put-Heavy + Charm Support blocks DOWN
        profile=ProfileLevels(pd_vah=24650.0, pd_val=24450.0, ib15_high=24600.0, ib15_low=24500.0),
        flow=FlowState(vwap=24520.0, relative_volume=1.5),
        latest_footprint=fp_dn,
        recent_5m_bars=[prev_dn, _c("2026-12-22T09:45:00", 24490, 24492, 24450, 24460)],
    ))
    assert any(e.dedupe_key == "bo_blocked_charm_dn" for e in ev_dn_blk)
    assert any(e.dedupe_key == "ib15_bo_DOWN" for e in ev_dn_blk)

    # Call-Heavy + Charm Suppress (net_gex > 0, charm_net > 0) blocks UP breaks
    eng_call_up = IntradayWorkflowEngine(store=WorkflowStore(db_path=tmp_path / "wf_call_up.db"))
    ev_up_blk = eng_call_up.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 9, 45),
        spot_price=24620.0, futures_price=24620.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, charm_net=1e8, atm_iv=14.0),
        profile=ProfileLevels(pd_vah=24650.0, pd_val=24450.0, ib15_high=24600.0, ib15_low=24500.0),
        flow=FlowState(vwap=24560.0, relative_volume=1.5),
        latest_footprint=fp_up,
        recent_5m_bars=[prev_up, _c("2026-12-22T09:45:00", 24590, 24630, 24588, 24620)],
    ))
    assert any(e.dedupe_key == "bo_blocked_charm_up" for e in ev_up_blk)
    assert any(e.dedupe_key == "ib15_bo_UP" for e in ev_up_blk)

    # 6. dd_bridge_fill resets when jumping between zones or leaving DOUBLE_DISTRIBUTION
    eng_dd = IntradayWorkflowEngine(store=store_out)
    zones = [(24490.0, 24510.0), (24560.0, 24580.0)]
    def _dd_bar(minute: int, close_px: float, day_type: str = "DOUBLE_DISTRIBUTION"):
        ts_d = datetime(2026, 12, 22, 10, minute)
        return eng_dd.process_snapshot(MarketSnapshot(
            symbol=IndexSymbol.NIFTY, timestamp=ts_d, spot_price=close_px, futures_price=close_px,
            futures_feed_age_sec=1.0,
            options=OptionsContext(net_gex=5e9, atm_iv=14.0),
            profile=ProfileLevels(day_type=day_type, single_print_zones=zones),
            flow=FlowState(),
            latest_footprint=FootprintBar(
                timestamp=ts_d, open=close_px, high=close_px + 5, low=close_px - 5, close=close_px,
                total_volume=3000, bid_volume=1500, ask_volume=1500, bar_delta=0, candle_poc=close_px, is_closed=True,
            ),
        ))

    ev_z1 = _dd_bar(20, 24500.0)  # Zone A -> bar 1
    assert not any(e.dedupe_key == "dd_bridge_fill" for e in ev_z1)
    ev_z2 = _dd_bar(25, 24570.0)  # Jumped to Zone B -> MUST reset to bar 1 (no alert!)
    assert not any(e.dedupe_key == "dd_bridge_fill" for e in ev_z2)
    assert eng_dd.get_state(IndexSymbol.NIFTY).bridge_fill_bars == 1
    assert eng_dd.get_state(IndexSymbol.NIFTY).bridge_fill_zone == (24560.0, 24580.0)
    ev_z2b = _dd_bar(30, 24572.0)  # Zone B bar 2 -> NOW alerts!
    assert any(e.dedupe_key == "dd_bridge_fill" for e in ev_z2b)
    _dd_bar(35, 24572.0, day_type="NORMAL")  # Left DD -> resets counters
    assert eng_dd.get_state(IndexSymbol.NIFTY).bridge_fill_bars == 0
    assert eng_dd.get_state(IndexSymbol.NIFTY).bridge_fill_zone is None


def test_stage5a_0dte_gex_offhours_options_stale_recovered_pair_and_open_drive(tmp_path: Path):
    from datetime import timedelta, timezone
    from gex.bs import bs_gamma
    from workflow.adapter import _compute_signed_bs_greeks

    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime(2026, 12, 22, 11, 30, tzinfo=ist)
    spot = 25500.0
    lot = 65
    rows = [
        # 0DTE rows (today = 2026-12-22)
        {"strike": 25500.0, "type": "C", "oi": 2000, "iv": 15.0, "expiry": "2026-12-22"},
        {"strike": 25500.0, "type": "P", "oi": 1000, "iv": 15.0, "expiry": "2026-12-22"},
        # Next-week row MUST be excluded from gex_0dte
        {"strike": 25500.0, "type": "P", "oi": 99999, "iv": 15.0, "expiry": "2026-12-29"},
    ]
    gk = _compute_signed_bs_greeks(rows, spot, lot, now_ist)
    assert gk["gex_0dte"] is not None
    # Hand-verify exact gex.core scaling with 365.25 day count (matching gex.levels)
    t_yrs = (datetime(2026, 12, 22, 15, 30, tzinfo=ist) - now_ist).total_seconds() / (365.25 * 86400.0)
    g = float(bs_gamma(spot, 25500.0, t_yrs, 0.15, r=0.0, q=0.0))
    expected_0dte = round((2000 - 1000) * g * (spot * spot * 0.01 * lot), 2)
    assert abs(gk["gex_0dte"] - expected_0dte) < 0.1
    assert gk["gex_0dte"] > 0  # call-heavy

    # 2. options_feed_stale silenced outside market hours, edge-triggered during ACTIVE_AUCTION
    store = WorkflowStore(db_path=tmp_path / "wf_5a.db")
    eng = IntradayWorkflowEngine(store=store)
    for hh in (7, 18):
        ev_off = eng.process_snapshot(MarketSnapshot(
            symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, hh, 0),
            spot_price=25500.0, futures_price=25510.0, futures_feed_age_sec=1.0,
            options=OptionsContext(net_gex=None, is_stale=True, age_seconds=5000.0),
            profile=ProfileLevels(), flow=FlowState(),
        ))
        assert not any(e.dedupe_key == "options_feed_stale" for e in ev_off)
    ev_on1 = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 10, 30),
        spot_price=25500.0, futures_price=25510.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=None, is_stale=True, age_seconds=500.0),
        profile=ProfileLevels(), flow=FlowState(),
    ))
    ev_on2 = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 10, 46),  # past 900s cooldown
        spot_price=25500.0, futures_price=25510.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=None, is_stale=True, age_seconds=1400.0),
        profile=ProfileLevels(), flow=FlowState(),
    ))
    assert sum(1 for e in ev_on1 if e.dedupe_key == "options_feed_stale") == 1
    assert sum(1 for e in ev_on2 if e.dedupe_key == "options_feed_stale") == 0

    # 3. futures_feed_recovered suppressed if paired stale alert was cooled down (not emitted)
    eng_f = IntradayWorkflowEngine(store=store)
    def _fsnap(m: int, age: float):
        return MarketSnapshot(
            symbol=IndexSymbol.SENSEX, timestamp=datetime(2026, 12, 22, 10, m),
            spot_price=83000.0, futures_price=83100.0, futures_feed_age_sec=age,
            options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
        )
    # First stale tick halts immediately without alerting; >= 90s elapsed emits CRITICAL
    assert not any(e.dedupe_key == "futures_feed_stale" for e in eng_f.process_snapshot(_fsnap(0, 90.0)))
    assert not any(e.dedupe_key == "futures_feed_stale" for e in eng_f.process_snapshot(_fsnap(1, 150.0)))  # only 60s elapsed
    assert any(e.dedupe_key == "futures_feed_stale" for e in eng_f.process_snapshot(_fsnap(2, 210.0)))      # 120s elapsed -> CRITICAL
    assert any(e.dedupe_key == "futures_feed_recovered" for e in eng_f.process_snapshot(_fsnap(3, 2.0)))
    # Second outage 1 min later is within 300s stale cooldown -> neither stale nor orphan recovered fires!
    assert not any(e.dedupe_key == "futures_feed_stale" for e in eng_f.process_snapshot(_fsnap(4, 95.0)))
    assert not any(e.dedupe_key == "futures_feed_stale" for e in eng_f.process_snapshot(_fsnap(6, 215.0)))
    assert not any(e.dedupe_key == "futures_feed_recovered" for e in eng_f.process_snapshot(_fsnap(7, 2.0)))

    # 4. IB15 wide fuel distinguishes OPEN_DRIVE_DOWN when open is near IB15 high with negative CVD
    eng_od = IntradayWorkflowEngine(store=store)
    ev_od = eng_od.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.BANKNIFTY, timestamp=datetime(2026, 12, 22, 9, 35),
        spot_price=63400.0, futures_price=63400.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0),
        profile=ProfileLevels(ib15_high=64070.0, ib15_low=63400.0),  # 670 pts vs 755 -> 89%
        flow=FlowState(cvd_current=-15000.0),
        recent_5m_bars=[_c("2026-12-22T09:15:00", 64065.0, 64070.0, 63700.0, 63750.0)],
        empirical_median_range_pts=755.0,
    ))
    ib_ev = [e for e in ev_od if e.dedupe_key == "ib15_wide_fuel"]
    assert ib_ev and ib_ev[0].evidence["drive_mode"] == "OPEN_DRIVE_DOWN"
    assert "OPEN DRIVE DOWN" in ib_ev[0].title


def test_audit_critical_high_fixes(tmp_path: Path):
    from datetime import timedelta, timezone
    from workflow.adapter import _compute_signed_bs_greeks
    from workflow.tpo30_and_ib import _is_final_period_ist, TPO30Summary, merge_tpo_into_profile

    ist = timezone(timedelta(hours=5, minutes=30))

    # 1. Post-15:30 expiry-day: NO 60s blowup -> gex_0dte is None, ex-0DTE still computed cleanly
    after_close = datetime(2026, 12, 22, 15, 35, tzinfo=ist)
    rows_exp = [
        {"strike": 25500.0, "type": "C", "oi": 5000, "iv": float("nan"), "implied_volatility": 15.0, "expiry": "2026-12-22"},
        {"strike": 25500.0, "type": "C", "oi": 2000, "iv": 16.0, "expiry": "2026-12-29"},
        {"strike": 25500.0, "type": "P", "oi": 1000, "iv": 16.0, "expiry": "2026-12-29"},
    ]
    gk_post = _compute_signed_bs_greeks(rows_exp, 25500.0, 65, after_close)
    assert gk_post["gex_0dte"] is None
    assert gk_post["gex_ex_0dte"] is not None and gk_post["gex_ex_0dte"] > 0

    # 2. A7: _is_final_period_ist excludes 14:45-15:30 30m brackets (since 14:45 bracket runs through 15:15)
    assert _is_final_period_ist(datetime(2026, 12, 22, 14, 44)) is False
    assert _is_final_period_ist(datetime(2026, 12, 22, 14, 45)) is True
    assert _is_final_period_ist(datetime(2026, 12, 22, 15, 0)) is True
    assert _is_final_period_ist(datetime(2026, 12, 22, 15, 25)) is True

    # 3. merge_tpo_into_profile preserves two_period_accept_above/below
    prof = merge_tpo_into_profile(
        ProfileLevels(),
        TPO30Summary(
            poc=None, vah=None, val=None, ib15_high=None, ib15_low=None,
            ib60_high=None, ib60_low=None, single_print_zones=[],
            poor_highs=[], poor_lows=[], has_tail_high=False, has_tail_low=False,
            day_type="NORMAL", period_count=4, two_period_accept_above=True, two_period_accept_below=False,
        ),
    )
    assert prof.two_period_accept_above is True and prof.two_period_accept_below is False

    # 4. ib15_wide_fuel rejects late bars[0] or missing cvd_current=None
    store = WorkflowStore(db_path=tmp_path / "wf_aud.db")
    eng_late = IntradayWorkflowEngine(store=store)
    ev_late = eng_late.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.BANKNIFTY, timestamp=datetime(2026, 12, 22, 11, 0),
        spot_price=63400.0, futures_price=63400.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0),
        profile=ProfileLevels(ib15_high=64070.0, ib15_low=63400.0),
        flow=FlowState(cvd_current=-15000.0),
        recent_5m_bars=[_c("2026-12-22T10:00:00", 64065.0, 64070.0, 63700.0, 63750.0)],
        empirical_median_range_pts=755.0,
    ))
    assert [e for e in ev_late if e.dedupe_key == "ib15_wide_fuel"][0].evidence["drive_mode"] == "NEUTRAL"

    eng_nocvd = IntradayWorkflowEngine(store=store)
    ev_nocvd = eng_nocvd.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.BANKNIFTY, timestamp=datetime(2026, 12, 22, 9, 35),
        spot_price=63400.0, futures_price=63400.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0),
        profile=ProfileLevels(ib15_high=64070.0, ib15_low=63400.0),
        flow=FlowState(cvd_current=None),
        recent_5m_bars=[_c("2026-12-22T09:15:00", 64065.0, 64070.0, 63700.0, 63750.0)],
        empirical_median_range_pts=755.0,
    ))
    assert [e for e in ev_nocvd if e.dedupe_key == "ib15_wide_fuel"][0].evidence["drive_mode"] == "NEUTRAL"

    # 5. Multi-trade highest-severity exit verdict preserved & entry_time reloaded from store
    t1_entry = datetime(2026, 12, 22, 10, 0)
    t1 = ActiveTrade("T1", IndexSymbol.NIFTY, "LONG", 25500.0, 25450.0, lots=1, entry_time=t1_entry, bars_stalled_with_heavy_flow=1, best_favorable_price=25520.0)
    t2 = ActiveTrade("T2", IndexSymbol.NIFTY, "SHORT", 25500.0, 25550.0, lots=1, entry_time=t1_entry)
    store.upsert_trade(t1, "2026-12-22", status="OPEN")
    reloaded = store.load_open_trades(IndexSymbol.NIFTY)[0]
    assert reloaded.entry_time == t1_entry

    eng_ex = IntradayWorkflowEngine(store=store)
    eng_ex.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 10, 20),
        spot_price=25510.0, futures_price=25510.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0), profile=ProfileLevels(),
        flow=FlowState(relative_volume=1.5),
        latest_footprint=FootprintBar(
            timestamp=datetime(2026, 12, 22, 10, 20), open=25505.0, high=25515.0, low=25500.0, close=25510.0,
            total_volume=5000.0, bid_volume=1500.0, ask_volume=3500.0, bar_delta=2000.0, candle_poc=25510.0, is_closed=True,
        ),
        active_trades=[t1, t2],
    ))
    assert eng_ex.get_state(IndexSymbol.NIFTY).last_exit_verdict == "LOUD_ROOM_EXIT"

    # 6. options_feed_stale silenced on expiry CLOSING_SESSION & emits options_feed_recovered on recovery
    eng_opt = IntradayWorkflowEngine(store=store)
    ev_close_exp = eng_opt.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 22, 15, 33),
        spot_price=25500.0, futures_price=25500.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=None, is_expiry_day=True, is_stale=True, age_seconds=400.0),
        profile=ProfileLevels(), flow=FlowState(),
    ))
    assert not any(e.dedupe_key == "options_feed_stale" for e in ev_close_exp)
    ev_o_bad = eng_opt.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 23, 10, 0),
        spot_price=25500.0, futures_price=25500.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=None, is_stale=True, age_seconds=400.0),
        profile=ProfileLevels(), flow=FlowState(),
    ))
    ev_o_ok = eng_opt.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 23, 10, 1),
        spot_price=25500.0, futures_price=25500.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=14.0, is_stale=False, age_seconds=10.0),
        profile=ProfileLevels(), flow=FlowState(),
    ))
    assert any(e.dedupe_key == "options_feed_stale" for e in ev_o_bad)
    assert any(e.dedupe_key == "options_feed_recovered" for e in ev_o_ok)

    # 7. SyntheticWallTracker.prune_symbol removes far price levels
    tr = SyntheticWallTracker()
    tr.evaluate_depth_level(symbol=IndexSymbol.NIFTY, price=25500.0, side="BID", visible_qty=1000.0, traded_qty_at_price=0.0, ticks_away=1)
    tr.evaluate_depth_level(symbol=IndexSymbol.NIFTY, price=24000.0, side="BID", visible_qty=1000.0, traded_qty_at_price=0.0, ticks_away=100)
    tr.prune_symbol(IndexSymbol.NIFTY, 25500.0, 500.0)
    assert (IndexSymbol.NIFTY, "BID", 25500.0) in tr._prev_depth
    assert (IndexSymbol.NIFTY, "BID", 24000.0) not in tr._prev_depth


def test_unblocked_prod_feeds_and_missing_detectors(tmp_path: Path):
    from workflow.adapter import (
        _detect_equal_extremes,
        _read_big_money_bubble,
        _read_option_net_premium_flow,
        _read_overnight_gap_pct,
    )

    # 1. Real synced prod DB readers return authentic values when present (skip DB assertions in clean CI)
    if Path("data/journal/market_snapshot.db").exists():
        gap = _read_overnight_gap_pct("SENSEX", "2026-12-22")
        assert gap is None or isinstance(gap, float)
    if Path("data/journal/orderflow_tape.db").exists():
        prem = _read_option_net_premium_flow("NIFTY", "2026-12-22", Path("data/journal/orderflow_tape.db"))
        assert prem is None or prem != 0.0
    if Path("data/journal/big_money.db").exists():
        import sqlite3
        with sqlite3.connect("file:data/journal/big_money.db?mode=ro", uri=True) as conn:
            ep_row = conn.execute(
                "SELECT epoch, price FROM events WHERE symbol='NIFTY' AND day='2026-12-22' AND side IN ('BUY','SELL') ORDER BY qty DESC LIMIT 1"
            ).fetchone()
        if ep_row:
            b_ep, b_px = int(ep_row[0]), float(ep_row[1])
            sd, qt, zn = _read_big_money_bubble("NIFTY", "2026-12-22", b_ep - 10, b_px - 5, b_px + 20, b_px - 20, b_px - 2)
            assert sd in ("BUY", "SELL") and qt > 0 and zn in ("TOP_WICK", "BOTTOM_WICK", "BODY")

    # 2. Equal extremes detector finds EQH / EQL clusters
    bars_eq = [
        _c("2026-12-22T09:15:00", 25500, 25550, 25450, 25510),
        _c("2026-12-22T09:20:00", 25510, 25548, 25452, 25520),
        _c("2026-12-22T09:25:00", 25520, 25530, 25480, 25500),
        _c("2026-12-22T09:30:00", 25500, 25525, 25475, 25505),
        _c("2026-12-22T09:35:00", 25505, 25535, 25490, 25515),
        _c("2026-12-22T09:40:00", 25515, 25540, 25485, 25520),
    ]
    eqh, eql = _detect_equal_extremes(bars_eq, 5.0)
    assert eqh == [25550.0] and eql == [25450.0]

    # 3. flip_momentum_up, iv_unit_stretch, stop_run_cvd_spike, ib15_retest_UP, +Vanna SHORT headwind
    store = WorkflowStore(db_path=tmp_path / "wf_det.db")
    eng = IntradayWorkflowEngine(store=store)
    ts0 = datetime(2026, 12, 22, 10, 30)
    eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts0, spot_price=25490.0, futures_price=25490.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, gamma_flip=25500.0, call_wall=25600.0, vanna_net=1e6, atm_iv=16.0, iv_change_since_open=-2.0),
        profile=ProfileLevels(ib15_high=25480.0, ib15_low=25420.0, pd_high=25600.0),
        flow=FlowState(vwap=25470.0, relative_volume=1.0),
        latest_footprint=FootprintBar(
            timestamp=ts0, open=25485.0, high=25495.0, low=25482.0, close=25492.0,
            total_volume=3000.0, bid_volume=1400.0, ask_volume=1600.0, bar_delta=200.0,
            candle_poc=25490.0, is_closed=True,
        ),
    ))
    ts1 = datetime(2026, 12, 22, 10, 35)
    t_short = ActiveTrade("TS1", IndexSymbol.NIFTY, "SHORT", 25500.0, 25560.0, lots=1)
    ev1 = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts1, spot_price=25520.0, futures_price=25520.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, gamma_flip=25500.0, call_wall=25600.0, vanna_net=1e6, atm_iv=16.0, iv_change_since_open=-2.0),
        profile=ProfileLevels(ib15_high=25480.0, ib15_low=25420.0, pd_high=25600.0),
        flow=FlowState(vwap=25470.0, relative_volume=0.75, cvd_spike_only_at_break=True),
        recent_5m_bars=[
            _c("2026-12-22T10:30:00", 25485, 25495, 25482, 25492),
            _c("2026-12-22T10:35:00", 25492, 25525, 25490, 25520),
        ],
        latest_footprint=FootprintBar(
            timestamp=ts1, open=25492.0, high=25525.0, low=25490.0, close=25520.0,
            total_volume=2000.0, bid_volume=500.0, ask_volume=1500.0, bar_delta=1000.0,
            candle_poc=25510.0, is_closed=True,
        ),
        active_trades=[t_short],
    ))
    keys = {e.dedupe_key for e in ev1}
    assert "stop_run_cvd_spike" in keys
    assert "flip_momentum_up" in keys
    assert [e for e in ev1 if e.dedupe_key == "flip_momentum_up"][0].evidence["direction"] == "LONG"
    assert "iv_unit_stretch_ABOVE" in keys
    assert "ib15_retest_UP" in keys
    assert eng.get_state(IndexSymbol.NIFTY).last_exit_verdict == "OPT_HEADWIND_CAUTION"


def test_dec23_24_fixes_archetype_fp_collision_and_holiday(tmp_path: Path):
    from datetime import date
    from workflow.tpo30_and_ib import analyze_tpo_30m, bucket_to_30m_bars, classify_customer_archetype

    # 1. classify_customer_archetype called with exact keyword args (matches adapter.py!)
    bars = [
        _c("2026-12-24T09:15:00", 25400, 25440, 25390, 25420),
        _c("2026-12-24T09:45:00", 25420, 25450, 25410, 25430),
        _c("2026-12-24T10:15:00", 25430, 25460, 25415, 25425),
        _c("2026-12-24T10:45:00", 25425, 25445, 25410, 25435),
    ]
    tpo_sum = analyze_tpo_30m(bars, bin_pts=5.0, expected_daily_move=180.0)
    assert tpo_sum.poc is not None
    step_b = 5.0
    poc_bin = round(tpo_sum.poc / step_b)
    tpo_hist: dict[int, int] = {}
    for tb in bucket_to_30m_bars(bars):
        for k_b in range(int(tb.low // step_b), int(tb.high // step_b) + 1):
            tpo_hist[k_b] = tpo_hist.get(k_b, 0) + 1
    vp_hist: dict[int, float] = {}
    for b5 in bars:
        k_b = int(round(b5.close / step_b))
        vp_hist[k_b] = vp_hist.get(k_b, 0.0) + b5.volume
    arch = classify_customer_archetype(
        tpo_count_at_level=float(max(tpo_hist.get(poc_bin + d, 0) for d in (-1, 0, 1))),
        tpo_peak=float(max(tpo_hist.values())),
        vp_at_level=float(sum(vp_hist.get(poc_bin + d, 0.0) for d in (-1, 0, 1))),
        vp_peak=float(max(vp_hist.values())),
    )
    assert arch in ("REGULARS", "RUSH", "CAMPER", "BIG_SPENDER")

    # 2. Same-strike Call Wall == Put Wall collision -> FP1 falls back to PD VAL, FP3 to PD VAH
    store = WorkflowStore(db_path=tmp_path / "wf_col.db")
    eng = IntradayWorkflowEngine(store=store)
    eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.BANKNIFTY,
        timestamp=datetime(2026, 12, 24, 8, 50),
        spot_price=62640.0,
        futures_price=62640.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, call_wall=62640.0, put_wall=62640.0, gamma_flip=62400.0, atm_iv=13.5),
        profile=ProfileLevels(pd_val=62300.0, pd_vah=62980.0, pd_poc=62600.0),
        flow=FlowState(),
    ))
    fps = {p.plan_id: p for p in eng.get_state(IndexSymbol.BANKNIFTY).flight_plans}
    assert fps["BANKNIFTY-FP1"].trigger_price == 62300.0
    assert fps["BANKNIFTY-FP3"].trigger_price == 62980.0
    assert fps["BANKNIFTY-FP1"].trigger_price != fps["BANKNIFTY-FP3"].trigger_price

    # 3. Exchange holiday (2026-12-25 Christmas) skips PRE_MARKET Flight Plan seeding
    from data.holidays import is_trading_day
    if not is_trading_day(date(2026, 12, 25)):
        eng_hol = IntradayWorkflowEngine(store=store)
        eng_hol.process_snapshot(MarketSnapshot(
            symbol=IndexSymbol.NIFTY,
            timestamp=datetime(2026, 12, 25, 8, 50),
            spot_price=25300.0,
            futures_price=25300.0,
            futures_feed_age_sec=1.0,
            options=OptionsContext(net_gex=1e9, call_wall=25500.0, put_wall=25100.0, atm_iv=11.0),
            profile=ProfileLevels(pd_val=25200.0, pd_vah=25400.0),
            flow=FlowState(),
        ))
        assert eng_hol.get_state(IndexSymbol.NIFTY).flight_plans == []


def test_flight_plan_trigger_mapping_drop_trap_and_flip_break(tmp_path: Path):
    from datetime import date
    from workflow.models import FlightPlan

    store = WorkflowStore(db_path=tmp_path / "wf_fpt.db")

    # 1. FP3 (BEARISH reversal) triggers on candle_poc_drop_trap with trigger_reason logged
    eng = IntradayWorkflowEngine(store=store)
    st = eng.get_state(IndexSymbol.NIFTY)
    st.session_date = date(2026, 12, 28)
    st.pre_market_completed = True
    st.flight_plans = [
        FlightPlan("NF-FP3", "BEARISH", "PD VAH", 25600.0, "Drop trap or Stall", 25450.0, "Close > 25620", status="VALIDATED"),
        FlightPlan("NF-FP1", "BULLISH", "PD VAL", 25400.0, "Catch or Sweep", 25550.0, "Close < 25380", status="VALIDATED"),
    ]
    ts0 = datetime(2026, 12, 28, 10, 30)
    eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts0, spot_price=25595.0, futures_price=25595.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0),
        profile=ProfileLevels(pd_vah=25600.0, pd_val=25400.0),
        flow=FlowState(vwap=25550.0, relative_volume=1.3),
        latest_footprint=FootprintBar(
            timestamp=ts0, open=25585.0, high=25610.0, low=25580.0, close=25602.0,
            total_volume=4000.0, bid_volume=1800.0, ask_volume=2200.0, bar_delta=400.0,
            candle_poc=25598.0, top_ratio=12.0, heavy_ask_at_high=True, is_closed=True,
        ),
    ))
    ts1 = datetime(2026, 12, 28, 10, 35)
    ev1 = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts1, spot_price=25590.0, futures_price=25590.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0),
        profile=ProfileLevels(pd_vah=25600.0, pd_val=25400.0),
        flow=FlowState(vwap=25550.0, relative_volume=1.3),
        latest_footprint=FootprintBar(
            timestamp=ts1, open=25602.0, high=25604.0, low=25582.0, close=25588.0,
            total_volume=5000.0, bid_volume=3400.0, ask_volume=1600.0, bar_delta=-1800.0,
            candle_poc=25592.0, is_closed=True,
        ),
    ))
    fp3_ev = [e for e in ev1 if e.dedupe_key == "fp_trg_NF-FP3"]
    assert fp3_ev and fp3_ev[0].evidence["trigger_reason"] == "candle_poc_drop_trap"
    # FP1 (BULLISH) must NOT trigger on bearish candle_poc_drop_trap
    assert not any(e.dedupe_key == "fp_trg_NF-FP1" for e in ev1)

    # 2. FP4 (BEARISH breakdown) triggers on flip_momentum_down
    eng2 = IntradayWorkflowEngine(store=store)
    st2 = eng2.get_state(IndexSymbol.NIFTY)
    st2.session_date = date(2026, 12, 28)
    st2.pre_market_completed = True
    st2.flight_plans = [
        FlightPlan("NF-FP4", "BEARISH", "Balance Flip Break", 25500.0, "Flip break", 25400.0, "Reclaim 25500", status="VALIDATED"),
    ]
    ts2 = datetime(2026, 12, 28, 11, 0)
    eng2.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts2, spot_price=25510.0, futures_price=25510.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, gamma_flip=25500.0, put_wall=25400.0, atm_iv=14.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.3),
        latest_footprint=FootprintBar(
            timestamp=ts2, open=25508.0, high=25515.0, low=25505.0, close=25510.0,
            total_volume=3000.0, bid_volume=1500.0, ask_volume=1500.0, bar_delta=0.0,
            candle_poc=25510.0, is_closed=True,
        ),
    ))
    ts3 = datetime(2026, 12, 28, 11, 5)
    ev3 = eng2.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts3, spot_price=25485.0, futures_price=25485.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, gamma_flip=25500.0, put_wall=25400.0, atm_iv=14.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.5),
        latest_footprint=FootprintBar(
            timestamp=ts3, open=25510.0, high=25512.0, low=25480.0, close=25485.0,
            total_volume=6000.0, bid_volume=4500.0, ask_volume=1500.0, bar_delta=-3000.0,
            candle_poc=25490.0, is_closed=True,
        ),
    ))
    fp4_ev = [e for e in ev3 if e.dedupe_key == "fp_trg_NF-FP4"]
    assert fp4_ev and fp4_ev[0].evidence["trigger_reason"] == "flip_momentum_down"


def test_flight_plan_composite_pk_migration_and_flip_wall_room_guard(tmp_path: Path):
    import sqlite3
    from workflow.models import FlightPlan

    # 1. Legacy single-PK table migrates safely preserving rows & allowing same plan_id across dates
    dbp = tmp_path / "legacy_fp.db"
    with sqlite3.connect(str(dbp)) as conn:
        conn.execute(
            """
            CREATE TABLE workflow_flight_plans (
                plan_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                session_date TEXT NOT NULL,
                direction TEXT NOT NULL,
                trigger_level_name TEXT NOT NULL,
                trigger_price REAL NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_ts TEXT NOT NULL
            )
            """
        )
        p_old = FlightPlan("NIFTY-FP1", "BULLISH", "PD VAL", 25300.0, "Catch", 25400.0, "Below 25285", status="EXPIRED")
        conn.execute(
            "INSERT INTO workflow_flight_plans VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("NIFTY-FP1", "NIFTY", "2026-12-30", "BULLISH", "PD VAL", 25300.0, "EXPIRED", __import__("json").dumps(p_old.to_dict()), "2026-12-30T15:30:00+00:00"),
        )
        conn.commit()

    store = WorkflowStore(db_path=dbp)
    p_new = FlightPlan("NIFTY-FP1", "BULLISH", "PD VAL", 25450.0, "Catch", 25550.0, "Below 25435", status="ARMED")
    store.upsert_flight_plan(IndexSymbol.NIFTY, "2026-12-31", p_new)
    d30 = store.load_flight_plans(IndexSymbol.NIFTY, "2026-12-30")
    d31 = store.load_flight_plans(IndexSymbol.NIFTY, "2026-12-31")
    assert len(d30) == 1 and d30[0].status == "EXPIRED" and d30[0].trigger_price == 25300.0
    assert len(d31) == 1 and d31[0].status == "ARMED" and d31[0].trigger_price == 25450.0

    # 2. flip_momentum_down MUST NOT fire when already below/at Put Wall
    eng = IntradayWorkflowEngine(store=store)
    ts0 = datetime(2026, 12, 31, 10, 0)
    eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts0, spot_price=25510.0, futures_price=25510.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, gamma_flip=25500.0, put_wall=25495.0, call_wall=25520.0, atm_iv=14.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.3),
        latest_footprint=FootprintBar(
            timestamp=ts0, open=25508.0, high=25515.0, low=25505.0, close=25510.0,
            total_volume=3000.0, bid_volume=1500.0, ask_volume=1500.0, bar_delta=0.0, candle_poc=25510.0, is_closed=True,
        ),
    ))
    ts1 = datetime(2026, 12, 31, 10, 5)
    ev_blk = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts1, spot_price=25490.0, futures_price=25490.0,  # BELOW Put Wall 25495!
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, gamma_flip=25500.0, put_wall=25495.0, call_wall=25520.0, atm_iv=14.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.5),
        latest_footprint=FootprintBar(
            timestamp=ts1, open=25510.0, high=25512.0, low=25485.0, close=25490.0,
            total_volume=6000.0, bid_volume=4500.0, ask_volume=1500.0, bar_delta=-3000.0, candle_poc=25495.0, is_closed=True,
        ),
    ))
    assert not any(e.dedupe_key == "flip_momentum_down" for e in ev_blk)

    # 3. flip_momentum_up MUST NOT fire when already at/above Call Wall
    eng_u = IntradayWorkflowEngine(store=store)
    eng_u.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts0, spot_price=25490.0, futures_price=25490.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, gamma_flip=25500.0, call_wall=25515.0, atm_iv=14.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.3),
        latest_footprint=FootprintBar(
            timestamp=ts0, open=25488.0, high=25495.0, low=25485.0, close=25490.0,
            total_volume=3000.0, bid_volume=1500.0, ask_volume=1500.0, bar_delta=0.0, candle_poc=25490.0, is_closed=True,
        ),
    ))
    ev_u_blk = eng_u.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts1, spot_price=25520.0, futures_price=25520.0,  # ABOVE Call Wall 25515!
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, gamma_flip=25500.0, call_wall=25515.0, atm_iv=14.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.5),
        latest_footprint=FootprintBar(
            timestamp=ts1, open=25490.0, high=25525.0, low=25488.0, close=25520.0,
            total_volume=6000.0, bid_volume=1500.0, ask_volume=4500.0, bar_delta=3000.0, candle_poc=25510.0, is_closed=True,
        ),
    ))
    assert not any(e.dedupe_key == "flip_momentum_up" for e in ev_u_blk)


def test_jan02_eval_fixes_weekend_silence_sweep_drift_fp_expiry_and_flip_chase(tmp_path: Path):
    from datetime import date
    from workflow.models import FlightPlan

    store = WorkflowStore(db_path=tmp_path / "wf_jan02.db")

    # 1. Weekend (Saturday 2027-01-02) emits ZERO workflow alerts across all phases
    eng_wk = IntradayWorkflowEngine(store=store)
    for hh, mm in ((9, 5), (9, 30), (11, 0), (14, 15)):
        ev_wk = eng_wk.process_snapshot(MarketSnapshot(
            symbol=IndexSymbol.NIFTY,
            timestamp=datetime(2027, 1, 2, hh, mm),
            spot_price=25350.0, futures_price=None, futures_feed_age_sec=999.0,
            options=OptionsContext(net_gex=None, atm_iv=None),
            profile=ProfileLevels(), flow=FlowState(),
        ))
        assert ev_wk == []

    # 2. Single-tick transient stale hiccup halts immediately then clears silently without CRITICAL/recovered pair
    eng_st = IntradayWorkflowEngine(store=store)
    ev_s1 = eng_st.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.BANKNIFTY, timestamp=datetime(2026, 12, 31, 9, 41),
        spot_price=62800.0, futures_price=62850.0,
        futures_feed_age_sec=12.0, futures_depth_age_sec=26.0,  # >20s limit, single tick
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    ))
    assert not any(e.dedupe_key == "futures_feed_stale" for e in ev_s1)
    assert eng_st.get_state(IndexSymbol.BANKNIFTY).last_gate3_state == "HALTED"
    ev_s2 = eng_st.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.BANKNIFTY, timestamp=datetime(2026, 12, 31, 9, 42),
        spot_price=62800.0, futures_price=62855.0,
        futures_feed_age_sec=1.0, futures_depth_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    ))
    assert not any(e.dedupe_key == "futures_feed_recovered" for e in ev_s2)
    assert eng_st.get_state(IndexSymbol.BANKNIFTY).last_gate3_state == "WATCHING"

    # 3. Sweep hold takes truly 6 closed bars (no bar-1 double count) AND skips overextended confirmation
    eng_sw = IntradayWorkflowEngine(store=store)
    st_sw = eng_sw.get_state(IndexSymbol.NIFTY)
    st_sw.session_date = date(2026, 12, 31)
    st_sw.pre_market_completed = True
    st_sw.flight_plans = [
        FlightPlan("NIFTY-FP3", "BEARISH", "PD VAH", 25400.0, "Sweep", 25337.5, "Above 25437.5", status="VALIDATED"),
    ]
    sw_events = []
    for i in range(6):
        ts_b = datetime(2026, 12, 31, 13, 5 + 5 * i)
        if i == 0:
            fp_b = FootprintBar(
                timestamp=ts_b, open=25395.0, high=25408.0, low=25388.0, close=25392.0,
                total_volume=3000.0, bid_volume=2000.0, ask_volume=1000.0, bar_delta=-1000.0,
                candle_poc=25396.0, is_closed=True,
            )
            px = 25392.0
        else:
            # Drifts down to 25303.5 (96.5 pts below PD_VAH 25400, already past target 25337.5!)
            px = 25390.0 if i < 5 else 25303.5
            fp_b = FootprintBar(
                timestamp=ts_b, open=px + 2.0, high=px + 5.0, low=px - 2.0, close=px,
                total_volume=2000.0, bid_volume=1200.0, ask_volume=800.0, bar_delta=-400.0,
                candle_poc=px, is_closed=True,
            )
        ev_i = eng_sw.process_snapshot(MarketSnapshot(
            symbol=IndexSymbol.NIFTY, timestamp=ts_b, spot_price=px, futures_price=px,
            futures_feed_age_sec=1.0,
            options=OptionsContext(net_gex=1e9, atm_iv=13.0),
            profile=ProfileLevels(pd_vah=25400.0, pd_val=25315.0),
            flow=FlowState(relative_volume=1.2), latest_footprint=fp_b,
        ))
        sw_events.extend(ev_i)
        if i < 5:
            assert not any(e.dedupe_key == "sweep_confirm_PD_VAH" for e in ev_i)
    assert not any(e.dedupe_key == "sweep_confirm_PD_VAH" for e in sw_events)
    assert any(e.dedupe_key == "sweep_extended_PD_VAH" for e in sw_events)
    assert not any(e.dedupe_key == "fp_trg_NIFTY-FP3" for e in sw_events)
    assert st_sw.flight_plans[0].status == "EXPIRED"

    # 4. flip_momentum_down blocks overextended flush (>75 pts below Flip on SENSEX) & flip jumps
    eng_fl = IntradayWorkflowEngine(store=store)
    ts0 = datetime(2026, 12, 31, 9, 35)
    eng_fl.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.SENSEX, timestamp=ts0, spot_price=81700.0, futures_price=81700.0,
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, gamma_flip=81690.0, put_wall=81400.0, atm_iv=14.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.3),
        latest_footprint=FootprintBar(
            timestamp=ts0, open=81695.0, high=81710.0, low=81690.0, close=81700.0,
            total_volume=3000.0, bid_volume=1500.0, ask_volume=1500.0, bar_delta=0.0, candle_poc=81700.0, is_closed=True,
        ),
    ))
    ts1 = datetime(2026, 12, 31, 9, 40)
    ev_chase = eng_fl.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.SENSEX, timestamp=ts1, spot_price=81580.0, futures_price=81580.0,  # -110 pts below flip!
        futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, gamma_flip=81690.0, put_wall=81400.0, atm_iv=14.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.5),
        latest_footprint=FootprintBar(
            timestamp=ts1, open=81700.0, high=81705.0, low=81575.0, close=81580.0,
            total_volume=6000.0, bid_volume=4500.0, ask_volume=1500.0, bar_delta=-3000.0, candle_poc=81610.0, is_closed=True,
        ),
    ))
    assert not any(e.dedupe_key == "flip_momentum_down" for e in ev_chase)


def test_pr24_review_fixes_wal_ltp_window_lock_cooldown_holiday_failclosed(tmp_path: Path, monkeypatch):
    import json as _json
    import sqlite3
    import app.orderbook_tape as obt
    import workflow.adapter as wfa
    from workflow.router import create_workflow_router

    # 1. Missing overnight gap DB/row returns None (never 0.0 flat open)
    assert wfa._read_overnight_gap_pct("SENSEX", "2099-01-01") is None

    # 2. last_trade_ltp_with_ts() falls back to SQLite WAL using the LAST REAL PRINT (ignoring carried-LTP ticks!)
    wal_db = tmp_path / "ob_wal.db"
    with sqlite3.connect(str(wal_db)) as conn:
        conn.execute(
            """
            CREATE TABLE orderbook_depth_slices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                instrument_key TEXT NOT NULL,
                symbol TEXT NOT NULL,
                session_date TEXT NOT NULL,
                ts_epoch INTEGER NOT NULL,
                time_ist TEXT NOT NULL,
                depth_levels INTEGER NOT NULL DEFAULT 5,
                ltp REAL,
                best_bid REAL,
                best_ask REAL,
                tot_buy_qty INTEGER,
                tot_sell_qty INTEGER,
                bids_json TEXT NOT NULL,
                asks_json TEXT NOT NULL,
                prints_json TEXT NOT NULL DEFAULT '[]'
            )
            """
        )
        # Real print at 1798699995, followed by a carried-LTP depth tick 180s later with empty prints_json
        conn.execute(
            """
            INSERT INTO orderbook_depth_slices
            (instrument_key, symbol, session_date, ts_epoch, time_ist, ltp, bids_json, asks_json, prints_json)
            VALUES ('NIFTY-FUT', 'NIFTY', '2026-12-31', 1798700000, '10:00', 25345.5, '[]', '[]', '[{"ts_epoch": 1798699995, "px": 25345.5, "qty": 65}]')
            """
        )
        conn.execute(
            """
            INSERT INTO orderbook_depth_slices
            (instrument_key, symbol, session_date, ts_epoch, time_ist, ltp, bids_json, asks_json, prints_json)
            VALUES ('NIFTY-FUT', 'NIFTY', '2026-12-31', 1798700175, '10:03', 25345.5, '[]', '[]', '[]')
            """
        )
        conn.commit()
    monkeypatch.setattr(obt, "_DB_PATH", wal_db)
    monkeypatch.setattr(obt, "_LAST_TRADE_LTP", {})
    assert obt.last_trade_ltp_with_ts("NIFTY-FUT") == (25345.5, 1798699995)

    # 3. GET /api/workflow/state is read-only (no refresh mutation); POST /refresh surfaces 503 + is_last_good
    store = WorkflowStore(db_path=tmp_path / "wf_api.db")
    eng = IntradayWorkflowEngine(store=store)
    eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 10, 15),
        spot_price=25300.0, futures_price=25310.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=0.0, atm_iv=13.0, options_window="weekly"),
        profile=ProfileLevels(), flow=FlowState(),
    ))

    class _FailingAdapter:
        def __init__(self):
            self.calls = 0

        def refresh_symbol(self, sym):
            self.calls += 1
            raise RuntimeError("boom_dhan_timeout")

    bad_adapter = _FailingAdapter()
    router = create_workflow_router(engine=eng, adapter=bad_adapter)
    get_state_fn = next(r.endpoint for r in router.routes if getattr(r, "path", "") == "/api/workflow/state")
    refresh_fn = next(r.endpoint for r in router.routes if getattr(r, "path", "") == "/api/workflow/refresh")

    body = get_state_fn(symbol="NIFTY")
    assert bad_adapter.calls == 0  # GET never mutates engine!
    assert body["options"]["net_gex"] == 0.0  # true 0.0 preserved
    assert body["options"]["options_window"] == "weekly"

    r_post = refresh_fn(symbol="NIFTY")
    assert r_post.status_code == 503
    assert bad_adapter.calls == 1
    pb = _json.loads(r_post.body.decode("utf-8"))
    assert "boom_dhan_timeout" in pb["error"]
    assert pb["state"]["data_stale"] is True and pb["state"]["is_last_good"] is True

    # 4. Restart restores last_fp_ts so the same closed 5m bar does NOT re-evaluate
    store_rst = WorkflowStore(db_path=tmp_path / "wf_rst.db")
    eng_a = IntradayWorkflowEngine(store=store_rst)
    ts_bar = datetime(2026, 12, 31, 10, 20)
    fp_bar = FootprintBar(
        timestamp=ts_bar, open=25300.0, high=25315.0, low=25295.0, close=25305.0,
        total_volume=3000.0, bid_volume=1000.0, ask_volume=2000.0, bar_delta=1000.0,
        candle_poc=25305.0, is_closed=True,
    )
    eng_a.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts_bar, spot_price=25305.0, futures_price=25305.0,
        futures_feed_age_sec=1.0, options=OptionsContext(net_gex=5e9, atm_iv=13.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.2), latest_footprint=fp_bar,
    ))
    eng_b = IntradayWorkflowEngine(store=store_rst)
    eng_b.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts_bar, spot_price=25305.0, futures_price=25305.0,
        futures_feed_age_sec=1.0, options=OptionsContext(net_gex=5e9, atm_iv=13.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.2), latest_footprint=fp_bar,
    ))
    assert eng_b.get_state(IndexSymbol.NIFTY).last_fp_ts == ts_bar

    # 5. flip_momentum_down is WARNING (watch-only) and no longer gated by net_gex < 0
    eng_fl = IntradayWorkflowEngine(store=WorkflowStore(db_path=tmp_path / "wf_fl_w.db"))
    t0 = datetime(2026, 12, 31, 10, 0)
    t1 = datetime(2026, 12, 31, 10, 5)
    eng_fl.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=t0, spot_price=25505.0, futures_price=25505.0,
        futures_feed_age_sec=1.0, options=OptionsContext(net_gex=5e9, gamma_flip=25500.0, put_wall=25400.0, atm_iv=13.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.3),
        latest_footprint=FootprintBar(
            timestamp=t0, open=25502.0, high=25510.0, low=25500.0, close=25505.0,
            total_volume=3000.0, bid_volume=1500.0, ask_volume=1500.0, bar_delta=0.0, candle_poc=25505.0, is_closed=True,
        ),
    ))
    evs_fl = eng_fl.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=t1, spot_price=25488.0, futures_price=25488.0,
        futures_feed_age_sec=1.0, options=OptionsContext(net_gex=5e9, gamma_flip=25500.0, put_wall=25400.0, atm_iv=13.0),
        profile=ProfileLevels(), flow=FlowState(relative_volume=1.5),
        latest_footprint=FootprintBar(
            timestamp=t1, open=25505.0, high=25506.0, low=25485.0, close=25488.0,
            total_volume=6000.0, bid_volume=4500.0, ask_volume=1500.0, bar_delta=-3000.0, candle_poc=25492.0, is_closed=True,
        ),
    ))
    fm_ev = [e for e in evs_fl if e.dedupe_key == "flip_momentum_down"]
    assert fm_ev and fm_ev[0].severity == Severity.WARNING

    # 6. Holiday calendar exception fails closed (zero alerts emitted)
    import data.holidays as dh
    def _boom(_d):
        raise RuntimeError("calendar unavailable")
    monkeypatch.setattr(dh, "is_trading_day", _boom)
    eng_h = IntradayWorkflowEngine(store=WorkflowStore(db_path=tmp_path / "wf_hol.db"))
    assert eng_h.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 10, 0),
        spot_price=25500.0, futures_price=None, futures_feed_age_sec=999.0,
        options=OptionsContext(net_gex=None, is_stale=True), profile=ProfileLevels(), flow=FlowState(),
    )) == []


def test_pr24_addendum_a1_a7_and_followups(tmp_path: Path):
    import math
    from datetime import date, timedelta, timezone
    from types import SimpleNamespace
    from workflow.adapter import _compute_signed_bs_greeks
    from workflow.models import FlightPlan, get_index_spec
    from workflow.router import create_workflow_router
    from workflow.tpo30_and_ib import bucket_to_30m_bars

    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime(2026, 12, 22, 11, 0, tzinfo=ist)
    exp_d = date(2026, 12, 22)

    # A1 + A2: date-keyed parity_fits implied carry ln(F/S)/T (no clamp) + missing-IV median fill
    rows = [
        {"strike": 25500.0, "type": "C", "oi": 1000, "iv": 15.0, "expiry": "2026-12-22"},
        {"strike": 25500.0, "type": "P", "oi": 2000, "iv": None, "expiry": "2026-12-22"},  # filled from 15.0!
    ]
    gk = _compute_signed_bs_greeks(
        rows, 25500.0, 65, now_ist,
        parity_fits={exp_d: SimpleNamespace(forward=25550.0, flagged=False, r=0.99)},
    )
    # Because PE (2000) > CE (1000) and PE missing IV was filled from median 15.0, 0DTE GEX MUST be negative!
    assert gk["gex_0dte"] is not None and gk["gex_0dte"] < 0
    # Verify carry used ln(25550/25500)/T rather than slope fit r=0.99 or fallback 0.068
    from gex.bs import bs_gamma
    t_yrs = (datetime(2026, 12, 22, 15, 30, tzinfo=ist) - now_ist).total_seconds() / (365.25 * 86400.0)
    r_imp = math.log(25550.0 / 25500.0) / max(t_yrs, 1e-6)
    g = float(bs_gamma(25500.0, 25500.0, t_yrs, 0.15, r=r_imp, q=0.0))
    expected = round((1000 - 2000) * g * (25500.0 * 25500.0 * 0.01 * 65), 2)
    assert abs(gk["gex_0dte"] - expected) < 0.5

    # A4: Stale options omit CALL_WALL/PUT_WALL/GAMMA_FLIP from named levels
    from workflow.detectors import OrderFlowAndWallEngine
    snap_stale = MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 10, 0),
        spot_price=25500.0, futures_price=25510.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, call_wall=25500.0, put_wall=25400.0, gamma_flip=25450.0, is_stale=True),
        profile=ProfileLevels(pd_vah=25700.0), flow=FlowState(),
    )
    lvls = OrderFlowAndWallEngine()._named_levels(snap_stale)
    assert "CALL_WALL" not in lvls and "PUT_WALL" not in lvls and "GAMMA_FLIP" not in lvls
    assert "PD_VAH" in lvls

    # A5: FP2 ("Break & Hold") stays ARMED when market opens far below trigger
    eng_fp = IntradayWorkflowEngine(store=WorkflowStore(db_path=tmp_path / "wf_a5.db"))
    st_fp = eng_fp.get_state(IndexSymbol.NIFTY)
    st_fp.session_date = date(2026, 12, 31)
    st_fp.pre_market_completed = True
    st_fp.flight_plans = [
        FlightPlan("NIFTY-FP2", "BULLISH", "PD VAH Break & Hold", 25400.0, "Break", 25500.0, "Below 25360", status="ARMED"),
        FlightPlan("NIFTY-FP4", "BEARISH", "Balance Flip Break", 25400.0, "Break", 25300.0, "Above 25440", status="ARMED"),
    ]
    eng_fp.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 9, 20),
        spot_price=25280.0, futures_price=25280.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    ))
    assert st_fp.flight_plans[0].status == "ARMED"
    eng_fp.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 9, 25),
        spot_price=25520.0, futures_price=25520.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    ))
    assert st_fp.flight_plans[1].status == "ARMED"

    # A6: Exit monitor checks stop_price FIRST (never SMOKE_BREAK_HOLD after stop traded through!)
    eng_ex = IntradayWorkflowEngine(store=WorkflowStore(db_path=tmp_path / "wf_a6.db"))
    tr = ActiveTrade("T_STOP", IndexSymbol.NIFTY, "LONG", 25500.0, 25480.0, lots=1)
    eng_ex.register_trade(tr, "2026-12-31")
    evs_ex = eng_ex.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 10, 30),
        spot_price=25485.0, futures_price=25485.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(),
        flow=FlowState(relative_volume=0.5),
        latest_footprint=FootprintBar(
            timestamp=datetime(2026, 12, 31, 10, 30), open=25495.0, high=25498.0, low=25475.0, close=25485.0,
            total_volume=1000.0, bid_volume=400.0, ask_volume=600.0, bar_delta=200.0, candle_poc=25488.0, is_closed=True,
        ),
    ))
    assert any(e.dedupe_key == "stop_hit_T_STOP" for e in evs_ex)
    assert not any(e.dedupe_key == "smoke_break_T_STOP" for e in evs_ex)
    assert eng_ex.get_state(IndexSymbol.NIFTY).active_trades["T_STOP"].last_exit_verdict == "STOP_BREACHED_EXIT"

    # A7: Unfinished trailing 30m TPO bracket (<6 5m bars) is marked is_closed=False
    bars_stub = [_c("2026-12-31T09:15:00", 25400, 25420, 25395, 25410), _c("2026-12-31T09:45:00", 25410, 25430, 25405, 25425)]
    b30 = bucket_to_30m_bars(bars_stub)
    assert b30[0].is_closed is True and b30[-1].is_closed is False

    # Follow-ups: unknown symbol raises, spot_to_futures(0.0) -> None, GET /notifications merges mem + SQLite
    import pytest as _pt
    with _pt.raises(ValueError):
        get_index_spec("UNKNOWN_IDX")
    assert snap_stale.spot_to_futures(0.0) is None

    st_merge = WorkflowStore(db_path=tmp_path / "wf_merge.db")
    eng_m1 = IntradayWorkflowEngine(store=st_merge)
    eng_m1.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 9, 20),
        spot_price=25400.0, futures_price=25405.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    ))
    eng_m2 = IntradayWorkflowEngine(store=st_merge)
    eng_m2.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 10, 30),
        spot_price=25410.0, futures_price=25415.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(), flow=FlowState(),
    ))
    rt = create_workflow_router(engine=eng_m2)
    notif_fn = next(r.endpoint for r in rt.routes if getattr(r, "path", "") == "/api/workflow/notifications")
    res = notif_fn(symbol="NIFTY", severity=None, category=None, limit=50)
    phases_seen = {e["dedupe_key"] for e in res["events"]}
    assert "phase_OPEN_AND_IB" in phases_seen and "phase_ACTIVE_AUCTION" in phases_seen
    # Verify newest-first sorting uses canonical "timestamp" key (not missing "ts")
    assert res["events"][0]["dedupe_key"] == "phase_ACTIVE_AUCTION"

    # Re-review checks:
    # (a) Flagged parity fit drops that expiry (not 0.068 fallback); all flagged uses r=0.0
    gk_flag = _compute_signed_bs_greeks(
        [
            {"strike": 25500.0, "type": "C", "oi": 1000, "iv": 15.0, "expiry": "2026-12-22"},
            {"strike": 25500.0, "type": "C", "oi": 1000, "iv": 15.0, "expiry": "2026-12-29"},
        ],
        25500.0, 65, now_ist,
        parity_fits={
            exp_d: SimpleNamespace(forward=25550.0, flagged=True, r=0.0),
            date(2026, 12, 29): SimpleNamespace(forward=25580.0, flagged=False, r=0.05),
        },
    )
    assert gk_flag["gex_0dte"] is None and gk_flag["gex_ex_0dte"] is not None

    # (b) SHORT stop breach triggers STOP_BREACHED_EXIT first
    eng_sh = IntradayWorkflowEngine(store=WorkflowStore(db_path=tmp_path / "wf_short_stop.db"))
    tr_s = ActiveTrade("T_S_STOP", IndexSymbol.NIFTY, "SHORT", 25500.0, 25520.0, lots=1)
    eng_sh.register_trade(tr_s, "2026-12-31")
    evs_sh = eng_sh.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 10, 35),
        spot_price=25515.0, futures_price=25515.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=1e9, atm_iv=13.0), profile=ProfileLevels(),
        flow=FlowState(relative_volume=0.5),
        latest_footprint=FootprintBar(
            timestamp=datetime(2026, 12, 31, 10, 35), open=25505.0, high=25525.0, low=25502.0, close=25515.0,
            total_volume=1000.0, bid_volume=600.0, ask_volume=400.0, bar_delta=-200.0, candle_poc=25510.0, is_closed=True,
        ),
    ))
    assert any(e.dedupe_key == "stop_hit_T_S_STOP" for e in evs_sh)
    assert not any(e.dedupe_key == "smoke_break_T_S_STOP" for e in evs_sh)

    # (c) Unfinished 30m TPO stub does NOT enter analyze_tpo_30m()
    from workflow.tpo30_and_ib import analyze_tpo_30m
    only_stub = [_c("2026-12-31T09:15:00", 25400, 25420, 25395, 25410)]
    assert analyze_tpo_30m(only_stub, bin_pts=5.0).period_count == 0

    # (d) Staircase balance returns zone="UNKNOWN" when current_price=None (never falls back to last daily close)
    from workflow.staircase import analyze_timeframe
    bal_bars = [
        _c(f"2026-12-{10 + i:02d}T15:30:00", 25000, 25100, 24900, 25000) for i in range(6)
    ]
    assert analyze_timeframe(bal_bars, current_price=None).zone == "UNKNOWN"


def test_pr24_remaining_cash_close_tpo_0dte_wal_and_stale_div(tmp_path: Path, monkeypatch):
    import math
    from datetime import date, timedelta, timezone
    from types import SimpleNamespace

    import numpy as np
    import pandas as pd

    import app.orderbook_tape as obt
    from gex.bs import bs_gamma
    from workflow.adapter import _compute_signed_bs_greeks
    from workflow.tpo30_and_ib import analyze_tpo_30m, bucket_to_30m_bars

    # Cash-close bracket 15:15-15:30 completes at 3 closed 5m bars, including a late high.
    day_bars = []
    t0 = datetime(2026, 12, 18, 9, 15)
    px = 24500.0
    while t0 <= datetime(2026, 12, 18, 15, 25):
        hi = 24680.0 if (t0.hour, t0.minute) >= (15, 15) else px + 20.0
        day_bars.append(_c(t0.isoformat(), px, hi, px - 10.0, px + 5.0))
        t0 = t0 + timedelta(minutes=5)
    b30 = bucket_to_30m_bars(day_bars)
    assert b30[-1].timestamp.hour == 15 and b30[-1].timestamp.minute == 15
    assert b30[-1].is_closed is True
    assert b30[-1].high == 24680.0
    summ = analyze_tpo_30m(day_bars, bin_pts=5.0, expected_daily_move=120.0)
    assert summ.period_count == 13
    developing_close = day_bars[:-1]  # last closed bar is 15:20; cash-close still developing
    assert bucket_to_30m_bars(developing_close)[-1].is_closed is False
    assert analyze_tpo_30m(developing_close, bin_pts=5.0).period_count == 12

    # Empty parity fits use production r=0, never 0.068.
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime(2026, 12, 22, 11, 0, tzinfo=ist)
    t_yrs = (datetime(2026, 12, 22, 15, 30, tzinfo=ist) - now_ist).total_seconds() / (365.25 * 86400.0)
    rows = [
        {"strike": 25500.0, "type": "C", "oi": 1000, "iv": 0.15, "expiry": "2026-12-22"},
        {"strike": 25500.0, "type": "P", "oi": 2000, "iv": 0.15, "expiry": "2026-12-22"},
    ]
    gk_empty = _compute_signed_bs_greeks(rows, 25500.0, 65, now_ist, parity_fits={})
    g0 = float(bs_gamma(25500.0, 25500.0, t_yrs, 0.15, r=0.0, q=0.0))
    expected_r0 = round((1000 - 2000) * g0 * (25500.0 * 25500.0 * 0.01 * 65), 2)
    assert gk_empty["gex_0dte"] is not None
    assert abs(gk_empty["gex_0dte"] - expected_r0) < 0.5
    g068 = float(bs_gamma(25500.0, 25500.0, t_yrs, 0.15, r=0.068, q=0.0))
    expected_068 = round((1000 - 2000) * g068 * (25500.0 * 25500.0 * 0.01 * 65), 2)
    assert abs(gk_empty["gex_0dte"] - expected_068) > 1.0

    # Live-shaped chain: missing IV with no mid is dropped after production fill, never median-filled.
    fetched = now_ist - timedelta(seconds=30)
    t_prod = (datetime(2026, 12, 22, 15, 30, tzinfo=ist) - fetched).total_seconds() / (365.25 * 86400.0)
    live_rows = []
    for k, coi, poi, civ, piv, cmid, pmid in [
        (25450.0, 800.0, 1200.0, 0.16, 0.17, 80.0, 55.0),
        (25500.0, 1000.0, 2000.0, 0.15, None, 60.0, np.nan),
        (25550.0, 1500.0, 900.0, 0.15, 0.16, 40.0, 85.0),
    ]:
        live_rows.append({"expiry": date(2026, 12, 22), "strike": k, "type": "C", "oi": coi, "iv": civ, "mid": cmid, "T": t_prod})
        live_rows.append({"expiry": date(2026, 12, 22), "strike": k, "type": "P", "oi": poi, "iv": piv, "mid": pmid, "T": t_prod})
    df_live = pd.DataFrame(live_rows)
    fits = {date(2026, 12, 22): SimpleNamespace(forward=25489.52, flagged=False)}
    gk_drop = _compute_signed_bs_greeks(df_live, 25500.0, 65, now_ist, parity_fits=fits)
    r_imp = math.log(25489.52 / 25500.0) / max(t_prod, 1e-6)
    scale = 25500.0 * 25500.0 * 0.01 * 65
    call_mag = 0.0
    put_mag = 0.0
    for rec in live_rows:
        if rec["type"] == "P" and rec["strike"] == 25500.0:
            continue  # missing IV and missing mid -> excluded
        g = float(bs_gamma(25500.0, rec["strike"], rec["T"], rec["iv"], r=r_imp, q=0.0))
        mag = rec["oi"] * g * scale
        if rec["type"] == "C":
            call_mag += mag
        else:
            put_mag += mag
    assert gk_drop["gex_0dte"] is not None
    assert abs(gk_drop["gex_0dte"] - round(call_mag - put_mag, 2)) < 1.0

    # Serve WAL sees a sub-lot real print timestamp (same as ingest memory).
    wal_db = tmp_path / "ob_sublot.db"
    monkeypatch.setattr(obt, "_DB_PATH", wal_db)
    monkeypatch.setattr(obt, "_SCHEMA_READY", False)
    obt._LAST_TRADE_LTP.clear()
    obt._PENDING_PRINTS.clear()
    obt._PENDING_DB_ROWS.clear()
    obt.ensure_schema()
    trade_ts = 1798700000
    obt.record_trade_print("NIFTY-FUT", "NIFTY", ltp=25300.0, ltq=10, lot_size=65, epoch=trade_ts)
    obt.record_depth_tick(
        "NIFTY-FUT", "NIFTY",
        bids=[{"px": 25299.5, "qty": 65}], asks=[{"px": 25300.5, "qty": 65}],
        ltp=25300.0, epoch=trade_ts + 1,
    )
    obt.flush_pending()
    obt._LAST_TRADE_LTP.clear()
    pair = obt.last_trade_ltp_with_ts("NIFTY-FUT")
    assert pair == (25300.0, trade_ts)

    # Cross-index divergence ignores a stale opposite-sign book.
    eng = IntradayWorkflowEngine(store=WorkflowStore(db_path=tmp_path / "wf_div.db"))
    eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=datetime(2026, 12, 31, 10, 30),
        spot_price=25500.0, futures_price=25510.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=5e9, atm_iv=14.0, is_stale=False),
        profile=ProfileLevels(), flow=FlowState(),
    ))
    evs = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.BANKNIFTY, timestamp=datetime(2026, 12, 31, 10, 30),
        spot_price=52000.0, futures_price=52020.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, atm_iv=14.0, is_stale=True),
        profile=ProfileLevels(), flow=FlowState(),
    ))
    assert not any(e.dedupe_key == "cross_index_gex_div" for e in evs)
    evs_live = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.BANKNIFTY, timestamp=datetime(2026, 12, 31, 10, 35),
        spot_price=52000.0, futures_price=52020.0, futures_feed_age_sec=1.0,
        options=OptionsContext(net_gex=-5e9, atm_iv=14.0, is_stale=False),
        profile=ProfileLevels(), flow=FlowState(),
    ))
    assert any(e.dedupe_key == "cross_index_gex_div" for e in evs_live)

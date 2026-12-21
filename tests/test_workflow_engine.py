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

    # Verify real synced data loads with authentic OHLC (no fabricated wicks)
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        daily = load_real_daily_bars(sym)
        assert len(daily) >= 20, f"expected >=20 real daily bars for {sym}, got {len(daily)}"
        # At least some days have real wicks beyond open/close
        assert any(b.high > max(b.open, b.close) or b.low < min(b.open, b.close) for b in daily)
        m, w, d = resample_completed_mtf(daily, "2026-12-21")
        # NIFTY/BANKNIFTY have dhan_futures back to Sep 2026 (>=2 completed months); SENSEX starts Nov 2026 (1 completed month)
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
        profile=ProfileLevels(pd_vah=24520.0, pd_val=24450.0, single_print_zones=[(24490.0, 24510.0)]),
        flow=FlowState(price_swing_trend="LH", cvd_swing_trend="HH", vwap=24512.0),
        latest_footprint=fp1,
    ))
    ts1 = datetime(2026, 12, 18, 10, 40)
    fp2 = FootprintBar(
        timestamp=ts1, open=24510, high=24512, low=24485, close=24495,
        total_volume=5000, bid_volume=3500, ask_volume=1500, bar_delta=-2000,
        candle_poc=24500, top_ratio=2.0, is_closed=True,
    )
    ev2 = eng.process_snapshot(MarketSnapshot(
        symbol=IndexSymbol.NIFTY, timestamp=ts1, spot_price=24485.0, futures_price=24495.0,
        futures_feed_age_sec=0.5,
        options=OptionsContext(net_gex=-5e9, gamma_flip=24505.0, atm_iv=14.0),
        profile=ProfileLevels(pd_vah=24520.0, pd_val=24450.0, single_print_zones=[(24490.0, 24510.0)]),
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

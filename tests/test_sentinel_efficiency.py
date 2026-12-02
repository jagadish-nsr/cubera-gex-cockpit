"""tests/test_sentinel_efficiency.py — Unit tests for Sentinel Signal Efficiency Analytics & Retention."""

from datetime import datetime, timezone, timedelta
import pytest

from sentinel.models import SentinelSignal, SignalOutcome
from sentinel.storage.db import save_signal, save_outcome, ensure_sentinel_schema, purge_old_sentinel_data, clear_sentinel_data
from sentinel.engine.efficiency import (
    clear_suspend_caches,
    compute_signal_efficiency,
    session_tape_completeness,
    suspended_signal_types,
    _SUSPEND_FAIL_CLOSED_FALLBACK,
)


@pytest.fixture(autouse=True)
def setup_db():
    ensure_sentinel_schema()
    clear_suspend_caches()
    yield
    clear_suspend_caches()


def test_signal_efficiency_empty():
    """Empty database returns zeroed summary without raising exceptions."""
    clear_sentinel_data("TEST-FUT")
    rep = compute_signal_efficiency("TEST-FUT", period_type="daily")
    assert rep.total_signals == 0
    assert rep.overall_hit_rate == 0.0
    assert rep.timeline == []


def test_signal_efficiency_aggregations():
    """Verify daily and weekly hit rate, edge ratio, and expectancy aggregations."""
    clear_sentinel_data("TEST-EFF")
    base_ts = datetime(2026, 10, 5, 10, 0, 0, tzinfo=timezone.utc)

    # 1. Bullish winner signal
    sig1 = SentinelSignal(
        event_id="sig_test_1",
        instrument_id="TEST-EFF",
        timeframe="1m",
        bar_start_ts=base_ts,
        type="CONTINUATION_BULL",
        category="BULLISH",
        bias="LONG",
        score=80,
        confidence="HIGH",
        rvol_tod=2.5,
        delta=5000.0,
        delta_ratio=0.3,
        oi_change=10000,
        context_tags=["ABOVE_VWAP"],
        insight_text="Test bull",
        invalidation_level=24000.0,
        gex_alignment="CONFIRMED_AT_WALL",
    )
    save_signal(sig1)
    out1 = SignalOutcome(
        event_id="sig_test_1",
        instrument_id="TEST-EFF",
        signal_type="CONTINUATION_BULL",
        entry_price=24025.0,
        invalidation_level=24000.0,
        ret_1m_pts=15.0,
        ret_3m_pts=25.0,
        ret_5m_pts=30.0,
        ret_15m_pts=35.0,
        ret_30m_pts=40.0,
        mfe_pts=45.0,
        mae_pts=5.0,
        stopped_out=False,
        target_hit=True,
    )
    save_outcome(out1)

    # 2. Bearish stopped-out signal
    sig2 = SentinelSignal(
        event_id="sig_test_2",
        instrument_id="TEST-EFF",
        timeframe="1m",
        bar_start_ts=base_ts + timedelta(minutes=15),
        type="ABSORPTION_BEAR",
        category="BEARISH",
        bias="SHORT",
        score=75,
        confidence="HIGH",
        rvol_tod=3.0,
        delta=-4000.0,
        delta_ratio=-0.25,
        oi_change=-5000,
        context_tags=["NEAR_CALL_WALL"],
        insight_text="Test bear",
        invalidation_level=24100.0,
        gex_alignment="NEUTRAL",
    )
    save_signal(sig2)
    out2 = SignalOutcome(
        event_id="sig_test_2",
        instrument_id="TEST-EFF",
        signal_type="ABSORPTION_BEAR",
        entry_price=24075.0,
        invalidation_level=24100.0,
        ret_1m_pts=-10.0,
        ret_3m_pts=-20.0,
        ret_5m_pts=-25.0,
        ret_15m_pts=-30.0,
        ret_30m_pts=-30.0,
        mfe_pts=5.0,
        mae_pts=30.0,
        stopped_out=True,
        target_hit=False,
    )
    save_outcome(out2)

    # Compute daily report
    rep = compute_signal_efficiency("TEST-EFF", period_type="daily")
    assert rep.total_signals == 2
    assert rep.overall_hit_rate == 50.0
    assert rep.overall_stop_rate == 50.0
    assert rep.overall_avg_mfe == 25.0   # (45 + 5) / 2
    assert rep.overall_avg_mae == 17.5   # (5 + 30) / 2
    assert rep.overall_edge_ratio == 1.43 # 25 / 17.5
    assert rep.expectancy_curve["+5m"] == 2.5 # (30 - 25) / 2

    # Verify breakdowns
    assert len(rep.by_type) == 2
    bull_item = next(b for b in rep.by_type if b.label == "CONTINUATION_BULL")
    assert bull_item.hit_rate_pct == 100.0
    assert bull_item.avg_mfe_pts == 45.0

    # Compute weekly report
    rep_w = compute_signal_efficiency("TEST-EFF", period_type="weekly")
    assert rep_w.total_signals == 2
    assert len(rep_w.timeline) == 1

    # Cleanup
    clear_sentinel_data("TEST-EFF")


def test_purge_old_sentinel_data():
    """Verify retention purge function executes successfully."""
    res = purge_old_sentinel_data(bars_1m_days=9999, bars_5m_days=9999, signals_days=9999)
    assert "bars_1m" in res
    assert "bars_other" in res
    assert "bars_5m" in res
    assert "signals" in res
    assert "outcomes" in res


def test_calculate_model_calibration_and_expectancy():
    """Verify Target Engine calibration alpha and Black-76 options expectancy curve calculations."""
    from sentinel.engine.efficiency import calculate_model_calibration_and_expectancy, SignalEfficiencyReport, CategoryBreakdown

    rep = SignalEfficiencyReport(
        instrument_id="NIFTY-FUT",
        period_type="daily",
        total_signals=10,
        overall_hit_rate=65.0,
        overall_stop_rate=35.0,
        overall_avg_mfe=38.0,
        overall_avg_mae=20.0,
        overall_edge_ratio=1.9,
        expectancy_curve={"+1m": 4.0, "+3m": 8.0, "+5m": 12.0, "+15m": 18.0, "+30m": 25.0},
        by_type=[
            CategoryBreakdown(label="CONTINUATION_BULL", total_signals=5, target_hits=4, hit_rate_pct=80.0, avg_mfe_pts=45.0, avg_mae_pts=15.0, edge_ratio=3.0)
        ],
        by_alignment=[
            CategoryBreakdown(label="CONFIRMED_AT_WALL", total_signals=6, target_hits=5, hit_rate_pct=83.3, avg_mfe_pts=42.0, avg_mae_pts=16.0, edge_ratio=2.6)
        ],
    )

    calib = calculate_model_calibration_and_expectancy(rep, spot=24000.0, atm_iv=0.14, dte_days=5.0)

    assert "sigma_h" in calib
    assert calib["sigma_h"] > 0
    assert "theoretical_p_touch" in calib
    assert 0 < calib["theoretical_p_touch"] < 100
    assert "calibration_alpha" in calib
    assert calib["atm_strike"] == 24000
    assert calib["atm_call_entry"] > 0

    assert len(calib["by_type_calibration"]) == 1
    assert calib["by_type_calibration"][0]["label"] == "CONTINUATION_BULL"
    assert "alpha" in calib["by_type_calibration"][0]

    assert len(calib["options_expectancy_curve"]) == 5
    first_pt = calib["options_expectancy_curve"][0]
    assert first_pt["horizon"] == "+1m"
    assert first_pt["index_ret_pts"] == 4.0
    assert first_pt["opt_ret_pts"] > 0
    assert first_pt["delta_pnl"] == 2.0  # 0.5 * 4.0


def test_suspended_signal_types_requires_toxic_confirmed_cohort():
    """Hand-check: 12 confirmed ≥70 losers with avg ret5 < −10 → type suspended."""
    clear_sentinel_data("TEST-SUSPEND")
    base = datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(
        hour=10, minute=0, second=0, microsecond=0,
    )
    for i in range(12):
        eid = f"sig_sus_{i}"
        sig = SentinelSignal(
            event_id=eid,
            instrument_id="TEST-SUSPEND",
            timeframe="1m",
            bar_start_ts=base.replace(minute=i),
            type="CONTINUATION_BULL",
            category="BULLISH",
            bias="LONG",
            score=80,
            confidence="HIGH",
            rvol_tod=2.0,
            delta=1000.0,
            delta_ratio=0.3,
            oi_change=0,
            context_tags=["ABOVE_VWAP"],
            insight_text="suspend test",
            invalidation_level=24000.0,
            trigger_speed="CONFIRMED_BAR",
            gex_alignment="NEUTRAL",
        )
        save_signal(sig)
        save_outcome(SignalOutcome(
            event_id=eid,
            instrument_id="TEST-SUSPEND",
            signal_type="CONTINUATION_BULL",
            entry_price=24100.0,
            invalidation_level=24000.0,
            ret_5m_pts=-50.0,
            mfe_pts=5.0,
            mae_pts=60.0,
            stopped_out=True,
            target_hit=False,
        ))
    suspended = suspended_signal_types("TEST-SUSPEND", lookback_days=2, min_n=12)
    assert "CONTINUATION_BULL" in suspended

    # Barely-negative with decent hit rate must not suspend.
    clear_sentinel_data("TEST-SUSPEND2")
    for i in range(12):
        eid = f"sig_ok_{i}"
        hit = i < 6
        sig = SentinelSignal(
            event_id=eid,
            instrument_id="TEST-SUSPEND2",
            timeframe="1m",
            bar_start_ts=base.replace(minute=i),
            type="ABSORPTION_BEAR",
            category="BEARISH",
            bias="SHORT",
            score=90,
            confidence="HIGH",
            rvol_tod=2.0,
            delta=-1000.0,
            delta_ratio=-0.3,
            oi_change=0,
            context_tags=["NEAR_CALL_WALL"],
            insight_text="ok",
            invalidation_level=24200.0,
            trigger_speed="CONFIRMED_BAR",
            gex_alignment="CONFIRMED_AT_WALL",
        )
        save_signal(sig)
        save_outcome(SignalOutcome(
            event_id=eid,
            instrument_id="TEST-SUSPEND2",
            signal_type="ABSORPTION_BEAR",
            entry_price=24100.0,
            invalidation_level=24200.0,
            ret_5m_pts=-4.0,
            mfe_pts=40.0,
            mae_pts=20.0,
            stopped_out=not hit,
            target_hit=hit,
        ))
    assert "ABSORPTION_BEAR" not in suspended_signal_types(
        "TEST-SUSPEND2", lookback_days=2, min_n=12,
    )


def test_session_tape_completeness_shape():
    pack = session_tape_completeness(lookback_days=10)
    assert "missing_weekdays" in pack
    assert "present_days" in pack
    assert "complete" in pack


def test_suspended_signal_types_fail_closed_on_db_error(monkeypatch):
    """DB failure must not invent an empty clear set (would re-open toxic FIRE)."""
    clear_suspend_caches()

    def _boom(*a, **k):
        raise RuntimeError("db locked")

    monkeypatch.setattr("sentinel.engine.efficiency._get_read_conn", _boom)
    out = suspended_signal_types(lookback_days=2, min_n=12)
    assert out == _SUSPEND_FAIL_CLOSED_FALLBACK
    assert "CONTINUATION_BULL" in out


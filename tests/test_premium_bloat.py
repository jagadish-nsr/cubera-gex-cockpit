"""Premium-bloat Phases 1–2: IV roundtrip, bump flag, gates, raw components."""

from __future__ import annotations

import math
from datetime import date, datetime, timezone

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
    assert flags[0].residual_vp + 1e-9 >= pb.BUMP_FLAG_VP
    assert abs(flags[0].iv - (SIGMA + 0.02)) < 5e-4
    peers = [s for s in snap.passed if s.side == "PE" and s.strike != bumped_k]
    assert peers and all(not s.bumped for s in peers)


def test_below_forward_intrinsic_is_withheld():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    k = 25950.0
    idx = chain.index[chain["strike"] == k][0]
    intrinsic = math.exp(-R * T) * max(0.0, F - k)
    chain.at[idx, "call_bid"] = max(0.05, intrinsic - 20)
    chain.at[idx, "call_ask"] = max(0.10, intrinsic - 19)
    chain.at[idx, "call_ltp"] = (chain.at[idx, "call_bid"] + chain.at[idx, "call_ask"]) / 2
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
    chain.at[idx, "call_ask"] = mid * 1.20
    snap = pb.price_from_mids(chain, spot=SPOT, T=T, r=R)
    ce = next(s for s in snap.sides if s.strike == k and s.side == "CE")
    assert ce.gate.startswith("spread")
    assert ce.iv is None


def test_zero_T_refuses():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    snap = pb.price_from_mids(chain, spot=SPOT, T=0.0, r=R)
    assert snap.forward is None
    assert snap.snapshot_gate == "T<=0"
    assert "T<=0" in snap.forward_note


# ---- Phase 2 ---------------------------------------------------------------

def test_inputs_log_exposes_lot_T_F_r_q_timestamp():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    snap = pb.price_from_mids(
        chain, spot=SPOT, T=T, r=R, expiry="2099-01-06",
        symbol="NIFTY", timestamp_utc="2026-12-07T07:42:50Z",
    )
    log = snap.inputs_log()
    assert log["symbol"] == "NIFTY"
    assert log["lot_size"] == 65
    assert log["timestamp_utc"] == "2026-12-07T07:42:50Z"
    assert log["T"] == T
    assert log["r"] == R
    assert log["forward"] is not None
    assert abs(log["forward"] - F) < 0.5
    assert log["q"] is not None
    assert log["carry_pts"] is not None
    assert abs(log["carry_pts"] - (F - SPOT)) < 0.5
    assert log["snapshot_gate"] == "PASS"
    assert log["components"] is not None


def test_lot_size_for_indices_are_current_lots():
    assert pb.lot_size_for("NIFTY") == 65
    assert pb.lot_size_for("BANKNIFTY") == 30
    assert pb.lot_size_for("SENSEX") == 20
    # index_key falls through to a KeyError on INDICES for unknown names
    with pytest.raises(KeyError):
        pb.lot_size_for("NOT_AN_INDEX")


def test_ltp_far_from_mid_is_withheld():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    k = 26100.0
    idx = chain.index[chain["strike"] == k][0]
    mid = (chain.at[idx, "call_bid"] + chain.at[idx, "call_ask"]) / 2
    chain.at[idx, "call_ltp"] = mid * 1.25  # 25% off mid
    snap = pb.price_from_mids(chain, spot=SPOT, T=T, r=R)
    ce = next(s for s in snap.sides if s.strike == k and s.side == "CE")
    assert ce.gate.startswith("ltp_vs_mid")
    assert ce.iv is None


def test_low_oi_is_withheld():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R, oi=500.0)
    k = 26100.0
    idx = chain.index[chain["strike"] == k][0]
    chain.at[idx, "call_oi"] = 10.0  # below MIN_OI_LOTS
    snap = pb.price_from_mids(chain, spot=SPOT, T=T, r=R)
    ce = next(s for s in snap.sides if s.strike == k and s.side == "CE")
    assert ce.gate.startswith("oi ")
    assert ce.iv is None


def test_stale_snapshot_withholds_all_sides():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    snap = pb.price_from_mids(
        chain, spot=SPOT, T=T, r=R, age_s=pb.MAX_AGE_S + 30,
    )
    assert snap.snapshot_gate.startswith("stale")
    assert snap.passed == []
    assert all(s.gate.startswith("snapshot:") for s in snap.sides)


def test_calendar_T_mismatch_refuses():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    # Claim T is 2 days but calendar says ~20 days.
    snap = pb.price_from_mids(
        chain, spot=SPOT, T=T, r=R, T_calendar=20.0 / 365.0,
    )
    assert snap.snapshot_gate.startswith("T_mismatch")
    assert snap.passed == []


def test_T_from_dates_and_age_seconds():
    assert abs(pb.T_from_dates(date(2026, 12, 7), date(2026, 12, 8)) - 1 / 365) < 1e-12
    assert abs(pb.T_from_dates(date(2026, 12, 7), date(2026, 12, 7)) - 1 / 365) < 1e-12
    with pytest.raises(ValueError):
        pb.T_from_dates(date(2026, 12, 8), date(2026, 12, 7))
    then = datetime(2026, 12, 7, 7, 42, 50, tzinfo=timezone.utc)
    now = datetime(2026, 12, 7, 7, 43, 50, tzinfo=timezone.utc)
    assert pb.age_seconds("2026-12-07T07:42:50Z", now) == 60.0


def test_raw_components_atm_iv_straddle_skew_and_vrp():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    snap = pb.price_from_mids(
        chain, spot=SPOT, T=T, r=R, forecast_rv=0.10,
    )
    c = snap.components
    assert c is not None
    assert c.atm_iv is not None and abs(c.atm_iv - SIGMA) < 5e-4
    assert c.atm_straddle_mid is not None and c.atm_straddle_mid > 0
    assert c.atm_skew_vp is not None and abs(c.atm_skew_vp) < 0.1  # flat surface
    assert c.vrp_gate == "PASS"
    assert c.vrp is not None and abs(c.vrp - SIGMA / 0.10) < 1e-3


def test_vrp_withheld_when_rv_not_supplied():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    snap = pb.price_from_mids(chain, spot=SPOT, T=T, r=R)
    assert snap.components is not None
    assert snap.components.vrp is None
    assert snap.components.vrp_gate == "rv_not_supplied"
    # Must not invent the realized_vol 0.15 fallback
    assert snap.components.forecast_rv is None


# ---- Phase 3 ---------------------------------------------------------------

def _snap_at(sigma: float, ts: str, rv: float = 0.10) -> pb.PricingSnapshot:
    chain = pb.synthetic_chain(F, STRIKES, sigma, T, R)
    return pb.price_from_mids(
        chain, spot=SPOT, T=T, r=R, forecast_rv=rv,
        symbol="NIFTY", timestamp_utc=ts, expiry="2099-01-06",
    )


def test_dte_and_tod_buckets():
    assert pb.dte_bucket(0) == "0d"
    assert pb.dte_bucket(2 / 365) == "1-2d"
    assert pb.dte_bucket(5 / 365) == "3-7d"
    # 07:42 UTC = 13:12 IST → mid session
    assert pb.tod_bucket("2026-12-07T07:42:50Z") == "mid"
    # 03:50 UTC = 09:20 IST → open
    assert pb.tod_bucket("2026-12-07T03:50:00Z") == "open"
    assert pb.tod_bucket("2026-12-07T02:00:00Z") == "off"


def test_percentile_rank_hand_check():
    hist = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert pb.percentile_rank(1.0, hist) == 10.0   # 0 below + 0.5 tie / 5
    assert pb.percentile_rank(5.0, hist) == 90.0
    assert pb.percentile_rank(3.0, hist) == 50.0
    assert pb.percentile_rank(6.0, hist) == 100.0
    assert pb.percentile_rank(0.0, hist) == 0.0


def test_band_for_edges():
    assert pb.band_for(None) == "WITHHELD"
    assert pb.band_for(0) == "CHEAP"
    assert pb.band_for(19.9) == "CHEAP"
    assert pb.band_for(50) == "FAIR"
    assert pb.band_for(80) == "BLOATED"
    assert pb.band_for(100) == "BLOATED"


def test_thin_history_withholds_score():
    hist = pb.BloatHistory()
    snap = _snap_at(SIGMA, "2026-12-07T07:42:50Z")
    report = pb.score_levels(snap, hist, levels={"ATM": 26100.0})
    atm = next(lv for lv in report.levels if lv.level == "ATM")
    assert atm.band == "WITHHELD"
    assert "thin_history" in atm.gate
    assert atm.score is None


def test_rich_vrp_scores_bloated_after_enough_history():
    """Hand check: 25 flat-σ prints, then one rich print → high percentile."""
    hist = pb.BloatHistory()
    # Mid-session IST stamps so every observation shares tod=mid, dte=1-2d.
    base = datetime(2026, 12, 1, 7, 0, 0, tzinfo=timezone.utc)
    for i in range(pb.MIN_HISTORY + 5):
        ts = (base.replace(day=1 + (i % 5), minute=i % 60)).strftime(
            "%Y-%m-%dT07:%M:00Z")
        # Keep hour=7 so tod stays mid; vary minutes only via replace carefully
        ts = f"2026-12-0{1 + (i % 5)}T07:{i % 60:02d}:00Z"
        snap = _snap_at(SIGMA, ts, rv=0.12)   # VRP = 0.12/0.12 = 1.0
        hist.observe(snap)

    # Rich: IV 18% vs RV 10% → VRP 1.8, well above the flat 1.0 history
    rich = _snap_at(0.18, "2026-12-07T07:42:50Z", rv=0.10)
    report = pb.score_levels(rich, hist, levels={"ATM": 26100.0})
    atm = next(lv for lv in report.levels if lv.level == "ATM")
    assert atm.score is not None
    assert atm.score >= 80.0, (atm.score, atm.components)
    assert atm.band == "BLOATED"
    assert atm.gate == "PASS"
    assert atm.history_depth >= pb.MIN_HISTORY


def test_levels_roll_up_uses_supplied_strikes_and_withholds_missing():
    hist = pb.BloatHistory()
    base_snaps = []
    for i in range(pb.MIN_HISTORY):
        ts = f"2026-12-0{1 + (i % 5)}T07:{i % 60:02d}:00Z"
        s = _snap_at(SIGMA, ts, rv=0.12)
        hist.observe(s)
        base_snaps.append(s)
    snap = _snap_at(SIGMA, "2026-12-07T07:42:50Z", rv=0.12)
    report = pb.score_levels(
        snap, hist,
        levels={
            "ATM": 26100.0,
            "call_wall": 26200.0,
            "put_wall": 26000.0,
            # magnet omitted → WITHHELD
            "max_pain": 26050.0,
        },
    )
    by = {lv.level: lv for lv in report.levels}
    assert by["ATM"].strike == 26100.0
    assert by["call_wall"].strike == 26200.0
    assert by["put_wall"].strike == 26000.0
    assert by["max_pain"].strike == 26050.0
    assert by["magnet"].band == "WITHHELD"
    assert by["magnet"].gate == "strike_not_supplied"
    # With flat history, scores that clear the depth gate sit near mid-pack
    for name in ("ATM", "call_wall", "put_wall", "max_pain"):
        assert by[name].band != "WITHHELD" or "thin_history" in by[name].gate


def test_failed_snapshot_gate_withholds_all_levels():
    chain = pb.synthetic_chain(F, STRIKES, SIGMA, T, R)
    snap = pb.price_from_mids(
        chain, spot=SPOT, T=T, r=R, age_s=pb.MAX_AGE_S + 10,
        timestamp_utc="2026-12-07T07:42:50Z",
    )
    report = pb.score_levels(snap, pb.BloatHistory(), levels={"ATM": 26100.0})
    assert report.score_gate.startswith("snapshot:")
    assert all(lv.band == "WITHHELD" for lv in report.levels)


def test_record_flag_appends_after_scoring_not_before():
    hist = pb.BloatHistory()
    for i in range(pb.MIN_HISTORY):
        hist.observe(_snap_at(SIGMA, f"2026-12-01T07:{i % 60:02d}:00Z", rv=0.12))
    before = len(hist.book)
    rich = _snap_at(0.18, "2026-12-07T07:42:50Z", rv=0.10)
    pb.score_levels(rich, hist, levels={"ATM": 26100.0}, record=True)
    assert len(hist.book) == before + 1


def test_as_table_renders_headers():
    hist = pb.BloatHistory()
    snap = _snap_at(SIGMA, "2026-12-07T07:42:50Z")
    text = pb.score_levels(snap, hist, levels={"ATM": 26100.0}).as_table()
    assert "LEVEL" in text and "ATM" in text and "WITHHELD" in text


# ---- Phase 4 ---------------------------------------------------------------

def test_realized_vol_to_expiry_hand_check():
    # +1% arithmetic ≈ log-return ln(1.01); RV = |ln| / sqrt(T)
    spot_t, spot_e, T = 26000.0, 26260.0, 1 / 365.0
    rv = pb.realized_vol_to_expiry(spot_t, spot_e, T)
    expected = abs(math.log(spot_e / spot_t)) / math.sqrt(T)
    assert abs(rv - expected) < 1e-12
    with pytest.raises(ValueError):
        pb.realized_vol_to_expiry(26000.0, 26260.0, 0.0)
    assert rv != 0.15


def test_straddle_pnl_pts_hand_check():
    # Paid 100, spot moved 150 → long straddle +50
    assert pb.straddle_pnl_pts(100.0, 26000.0, 26150.0) == 50.0
    assert pb.straddle_pnl_pts(100.0, 26000.0, 25900.0) == 0.0


def test_validate_outcomes_low_power_and_monotonic_claim():
    # Thin sample → claim_ok False
    thin = [
        pb.ScoredOutcome("t1", 90.0, "BLOATED", 0.20, 0.10, 0.10, -20.0, T),
        pb.ScoredOutcome("t2", 10.0, "CHEAP", 0.10, 0.12, -0.02, 30.0, T),
    ]
    vr = pb.validate_outcomes(thin)
    assert vr.claim_ok is False
    assert "LOW POWER" in vr.power_note
    assert vr.n_scored == 2

    # Enough rows with rising IV−RV by score → claim_ok True
    rows = []
    for i in range(pb.MIN_VALIDATION_N):
        # score and iv-rv both rise with i
        score = 10.0 + i * (80.0 / (pb.MIN_VALIDATION_N - 1))
        iv_rv = -0.05 + i * (0.15 / (pb.MIN_VALIDATION_N - 1))
        band = pb.band_for(score)
        rows.append(pb.ScoredOutcome(
            f"t{i}", score, band, 0.15, 0.15 - iv_rv, iv_rv, None, T,
        ))
    vr2 = pb.validate_outcomes(rows)
    assert vr2.n_scored == pb.MIN_VALIDATION_N
    assert vr2.monotonic_deciles is True
    assert vr2.claim_ok is True
    text = vr2.as_text()
    assert "BAND" in text and "decile" in text


def test_collect_outcomes_skips_withheld():
    rows = [
        {"score": None, "band": "WITHHELD", "atm_iv": 0.1,
         "spot_t": 26000, "spot_expiry": 26100, "T": T},
        {"score": 70.0, "band": "RICH", "atm_iv": 0.20,
         "spot_t": 26000, "spot_expiry": 26050, "T": T, "straddle_mid": 80.0},
    ]
    out = pb.collect_outcomes(rows)
    assert len(out) == 1
    assert out[0].band == "RICH"
    assert out[0].straddle_pnl is not None


# ---- Phase 5 ---------------------------------------------------------------

def test_report_script_disclaimer_and_main_no_files(tmp_path):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "report_premium_bloat",
        Path(__file__).resolve().parents[1] / "scripts" / "report_premium_bloat.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert "DECISION-SUPPORT" in mod.DISCLAIMER
    assert "Not financial advice" in mod.DISCLAIMER
    # Empty journal root → exit 1, no crash
    rc = mod.main(["--root", str(tmp_path), "--symbol", "NIFTY", "--since", "2099-01-01"])
    assert rc == 1


def test_wide_from_contracts_and_report_payload():
    from datetime import date
    rows = []
    for k in STRIKES:
        for typ, side in (("CE", "call"), ("PE", "put")):
            mid = b76_price(F, k, T, SIGMA, R, side)
            rows.append({
                "expiry": date(2099, 1, 6), "strike": k, "type": typ,
                "mid": mid, "bid": mid - 0.25, "ask": mid + 0.25,
                "oi": 500.0, "T": T,
            })
    wide, t_out, exp = pb.wide_from_contracts(pd.DataFrame(rows))
    assert wide is not None and not wide.empty
    assert abs(t_out - T) < 1e-12
    assert exp == "2099-01-06"
    snap = pb.price_from_mids(wide, spot=SPOT, T=t_out, r=R, expiry=exp,
                              timestamp_utc="2026-12-07T07:42:50Z")
    report = pb.score_levels(snap, pb.BloatHistory(), levels={"ATM": 26100.0})
    payload = pb.report_payload(report, research=True)
    assert payload["research"] is True
    assert payload["claim_ok"] is False
    assert "disclaimer" in payload
    assert any(lv["level"] == "ATM" for lv in payload["levels"])

"""GO efficiency ledger spine tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def tmp_go_eff_db(tmp_path, monkeypatch):
    import data.journal.go_efficiency as ge
    import data.journal.store as paper
    monkeypatch.setattr(ge, "_DB_PATH", tmp_path / "go_efficiency.db")
    monkeypatch.setattr(paper, "_DB_PATH", tmp_path / "paper.db")
    # Marks are refused outside the continuous session; these runs must not depend on the clock.
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    ge._LAST_EMIT_FP.clear()
    ge.ensure_schema()
    yield


def test_record_emit_stage_skip_and_summarize():
    from data.journal.go_efficiency import record_event, summarize

    decision = {
        "id": "d1",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 82,
        "strategy_key": "CONTINUATION_BULL",
    }
    e1 = record_event("EMIT", decision)
    e2 = record_event("STAGE", decision, trade_id="pt_test")
    e3 = record_event("SKIP", {**decision, "id": "d2", "state": "FIRE"})
    assert e1 is not None and e1.startswith("ge_")
    assert e2 is not None and e2.startswith("ge_")
    assert e3 is not None and e3.startswith("ge_")

    summary = summarize("NIFTY")
    assert summary["counts"]["EMIT"] == 1
    assert summary["counts"]["STAGE"] == 1
    assert summary["counts"]["SKIP"] == 1
    assert summary["emit_by_state"]["FIRE"] == 1
    assert summary["stage_rate_vs_fire_emit"] == 1.0


def test_emit_dedupes_identical_board_across_poll_uuids():
    """Hand-check: same strikes/state/strategy → one EMIT despite new decision ids."""
    from data.journal.go_efficiency import emit_fingerprint, record_event, summarize

    base = {
        "symbol": "SENSEX",
        "mode": "directional",
        "state": "FIRE",
        "score": 81.9,
        "strategy_key": "VANNA-CHARM",
        "contracts": [
            {"action": "BUY", "opt_type": "CE", "strike": 82500, "ltp": 120},
        ],
    }
    a = {**base, "id": "uuid-aaa", "score": 81.2}
    b = {**base, "id": "uuid-bbb", "score": 83.7}  # same 5-pt bucket
    assert emit_fingerprint(a) == emit_fingerprint(b)
    assert record_event("EMIT", a) is not None
    assert record_event("EMIT", b) is None  # flood suppressed
    assert record_event("EMIT", {**b, "score": 88.0}) is not None  # new bucket
    assert summarize("SENSEX")["counts"]["EMIT"] == 2


def test_invalid_event_type_raises():
    from data.journal.go_efficiency import record_event
    with pytest.raises(ValueError):
        record_event("BOGUS", {"id": "x", "symbol": "NIFTY", "mode": "directional", "state": "HOLD"})


def test_stage_opens_row_and_mark_updates_mfe_mae():
    from data.journal.go_efficiency import record_event, mark_open, list_open, summarize

    decision = {
        "id": "d_trail",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 88,
        "strategy_key": "CONTINUATION_BULL",
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500, "ltp": 72}],
        "context": {"spot": 25480},
        "risk": {"credit_or_debit": -72},
    }
    record_event("STAGE", decision, trade_id="pt_1")
    opens = list_open("NIFTY")
    assert len(opens) == 1
    assert opens[0]["entry_premium"] == -72
    assert opens[0]["mfe"] == 0

    # Favorable long below trail arm (+20%): LTP 72 → 80; pnl = 8
    upd = mark_open("d_trail", mark_premium=-80.0, mark_spot=25550)
    assert upd["mfe"] == 8.0
    assert upd["mae"] == 0.0
    assert upd["status"] == "OPEN"
    assert upd["trail_armed"] is False

    # Adverse: LTP 54 → mark −54; pnl = −18
    upd2 = mark_open("d_trail", mark_premium=-54.0)
    assert upd2["mae"] == 18.0
    assert upd2["mfe"] == 8.0
    assert upd2["status"] == "OPEN"

    summary = summarize("NIFTY")
    assert summary["open_positions"] == 1
    assert summary["avg_mfe"] == 8.0
    assert summary["avg_mae"] == 18.0


def test_sticky_trail_arms_and_stops():
    from data.journal.go_efficiency import record_event, mark_open

    decision = {
        "id": "d_arm",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 90,
        "strategy_key": "CONTINUATION_BULL",
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500, "ltp": 72}],
        "risk": {"credit_or_debit": -72},
        "context": {"spot": 25480},
    }
    record_event("STAGE", decision, trade_id="pt_2")

    # Arm at +20% LTP: abs 72 → 87
    armed = mark_open("d_arm", mark_premium=-87.0)
    assert armed["trail_armed"] is True
    assert armed["trail_stop"] == round(72 * 1.10, 2)
    assert armed["status"] == "OPEN"
    assert armed["mfe"] == 15.0

    # Sticky: drop below trail stop abs 78 < 79.2 — settle at stop, not gap mark
    stopped = mark_open("d_arm", mark_premium=-78.0)
    assert stopped["trail_armed"] is True
    assert stopped["status"] == "TRAIL_STOP"
    assert stopped["mark_premium"] == -round(72 * 1.10, 2)


def test_trail_ratchets_and_fills_at_stop_not_gap_through():
    """11 Nov VANNA: MFE +328 then gap-through stop must not settle at 241."""
    from data.journal.go_efficiency import record_event, mark_open

    decision = {
        "id": "d_vanna_trail",
        "symbol": "SENSEX",
        "mode": "directional",
        "state": "FIRE",
        "score": 85,
        "strategy_key": "VANNA-CHARM",
        "contracts": [{"action": "BUY", "opt_type": "PE", "strike": 82000, "ltp": 398.3}],
        "risk": {"credit_or_debit": -398.3},
        "context": {"spot": 82200, "lot_size": 20},
    }
    record_event("STAGE", decision, trade_id="pt_vanna")

    # Arm at exact +20% (premium-space compare)
    armed = mark_open("d_vanna_trail", mark_premium=-(398.3 * 1.20))
    assert armed["trail_armed"] is True
    floor = round(398.3 * 1.10, 2)
    assert armed["trail_stop"] == floor

    # Peak MFE +327.5 → abs peak 725.8; ratchet stop to 725.8*0.75
    peak_mark = -(398.3 + 327.5)
    peaked = mark_open("d_vanna_trail", mark_premium=peak_mark)
    assert peaked["status"] == "OPEN"
    assert peaked["mfe"] == 327.5
    ratcheted = round(max(floor, 725.8 * 0.75), 2)
    assert peaked["trail_stop"] == ratcheted

    # Gap-through to 240 — settle at ratcheted stop, not 240
    stopped = mark_open("d_vanna_trail", mark_premium=-240.0)
    assert stopped["status"] == "TRAIL_STOP"
    assert stopped["mark_premium"] == -ratcheted
    # Long: entry −398.3 → exit −ratcheted → positive gross
    assert stopped["gross_pnl_inr"] is not None
    assert stopped["gross_pnl_inr"] > 0
    assert stopped["net_pnl_inr"] > 0


def test_summarize_process_and_mode_slices():
    from data.journal.go_efficiency import record_event, summarize

    decision = {
        "id": "d_proc",
        "symbol": "NIFTY",
        "mode": "structure",
        "state": "FIRE",
        "score": 80,
        "strategy_key": "IRON_CONDOR",
        "evidence": [{"factor": "corridor", "pass": True}],
        "soft_flags": ["lunch_chop"],
        "contracts": [],
        "risk": {"credit_or_debit": 40},
        "context": {"spot": 25400},
    }
    record_event("EMIT", decision)
    record_event("STAGE", decision, trade_id="pt_p")
    summary = summarize("NIFTY")
    assert summary["by_mode"]["structure"]["EMIT"] == 1
    assert summary["by_mode"]["structure"]["STAGE"] == 1
    assert summary["by_strategy_key"].get("IRON_CONDOR") == 1
    assert summary["lunch_emit_count"] == 1
    assert summary["lunch_stage_count"] == 1
    assert summary["process"]["median_emit_to_stage_sec"] is not None
    assert summary["process"]["evidence_complete_pct"] == 100.0
    assert summary["by_hour"]
    assert summary["by_dow"]
    # Hour bucket has FIRE count for the emit
    hour_vals = list(summary["by_hour"].values())
    assert any(v.get("FIRE", 0) >= 1 for v in hour_vals)
    assert any(v.get("STAGE", 0) >= 1 for v in hour_vals)


def test_settle_pnl_long_debit_hand_check():
    """Nifty lot 65, 1-leg long CE: entry −72 → exit −80.

    Gross pts = −72 − (−80) = 8
    Gross ₹  = 8 × 65 = 520
    Brokerage = 20 × 2 = 40
    Slippage  = 0.5 × 1 × 65 = 32.5  (full round-trip)
    Net ₹     = 520 − 40 − 32.5 = 447.5
    """
    from data.journal.go_efficiency import settle_pnl

    s = settle_pnl(
        entry_premium=-72.0,
        exit_premium=-80.0,
        lot_size=65,
        n_legs=1,
    )
    assert s["gross_pts"] == 8.0
    assert s["gross_pnl_inr"] == 520.0
    assert s["brokerage_cost"] == 40.0
    assert s["slippage_cost"] == 32.5
    assert s["net_pnl_inr"] == 447.5


def test_settle_pnl_short_credit_hand_check():
    """Bank Nifty lot 30, 2-leg credit: entry +40 → exit +25 (buyback cheaper).

    Gross pts = 40 − 25 = 15
    Gross ₹  = 15 × 30 = 450
    Brokerage = 40
    Slippage  = 0.5 × 2 × 30 = 30
    Net ₹     = 450 − 40 − 30 = 380
    """
    from data.journal.go_efficiency import settle_pnl

    s = settle_pnl(
        entry_premium=40.0,
        exit_premium=25.0,
        lot_size=30,
        n_legs=2,
    )
    assert s["gross_pts"] == 15.0
    assert s["gross_pnl_inr"] == 450.0
    assert s["brokerage_cost"] == 40.0
    assert s["slippage_cost"] == 30.0
    assert s["net_pnl_inr"] == 380.0


def test_close_open_settles_and_summarize_pnl():
    from data.journal.go_efficiency import (
        record_event,
        mark_open,
        close_open,
        list_open,
        summarize,
    )

    decision = {
        "id": "d_pnl",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 85,
        "strategy_key": "CONTINUATION_BULL",
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500, "ltp": 72}],
        "risk": {"credit_or_debit": -72},
        "context": {"spot": 25480, "lot_size": 65},
    }
    record_event("STAGE", decision, trade_id="pt_pnl")
    opens = list_open("NIFTY")
    assert opens[0]["lot_size"] == 65
    assert opens[0]["unrealized_pnl_inr"] == 0.0

    mark_open("d_pnl", mark_premium=-80.0, mark_spot=25520)
    opens = list_open("NIFTY")
    assert opens[0]["unrealized_pnl_inr"] == 520.0  # 8 pts × 65

    settled = close_open(
        "d_pnl",
        exit_premium=-80.0,
        exit_spot=25520,
        exit_reason="MANUAL",
    )
    assert settled is not None
    assert settled["gross_pnl_inr"] == 520.0
    assert settled["net_pnl_inr"] == 447.5
    assert settled["brokerage_cost"] == 40.0
    assert settled["slippage_cost"] == 32.5
    assert list_open("NIFTY") == []

    summary = summarize("NIFTY")
    assert summary["open_positions"] == 0
    assert summary["pnl"]["closed_count"] == 1
    assert summary["pnl"]["wins"] == 1
    assert summary["pnl"]["win_rate"] == 1.0
    assert summary["pnl"]["net_pnl_inr"] == 447.5
    assert summary["pnl"]["gross_pnl_inr"] == 520.0


def test_session_end_closes_open_orphans():
    from datetime import datetime, timezone, timedelta
    from data.journal.go_efficiency import (
        record_event,
        list_open,
        close_all_open_at_session_end,
        _SESSION_END_CLOSED_DATE,
    )
    import data.journal.go_efficiency as ge

    ge._SESSION_END_CLOSED_DATE = None
    decision = {
        "id": "d_eod",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 88,
        "strategy_key": "EXHAUSTION_DOWN",
        "contracts": [{"action": "BUY", "opt_type": "PE", "strike": 25200, "ltp": 100}],
        "risk": {"credit_or_debit": -100},
        "context": {"spot": 25250, "lot_size": 65},
    }
    record_event("STAGE", decision, trade_id="pt_eod")
    assert len(list_open("NIFTY")) == 1

    ist = timezone(timedelta(hours=5, minutes=30))
    after_close = datetime(2026, 11, 19, 15, 45, tzinfo=ist)
    closed = close_all_open_at_session_end(now=after_close)
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "SESSION_END"
    assert list_open("NIFTY") == []
    # Idempotent same day
    assert close_all_open_at_session_end(now=after_close) == []


def test_trail_stop_auto_settles_pnl():
    from data.journal.go_efficiency import record_event, mark_open, summarize

    decision = {
        "id": "d_trail_pnl",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 90,
        "strategy_key": "CONTINUATION_BULL",
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500, "ltp": 72}],
        "risk": {"credit_or_debit": -72},
        "context": {"spot": 25480, "lot_size": 65},
    }
    record_event("STAGE", decision, trade_id="pt_tp")
    mark_open("d_trail_pnl", mark_premium=-94.0)  # arm
    stopped = mark_open("d_trail_pnl", mark_premium=-78.0)
    assert stopped["status"] == "TRAIL_STOP"
    # Fill at stop 79.2 (not gap mark 78): gross 7.2 × 65 = 468; net 468 − 40 − 32.5 = 395.5
    assert stopped["mark_premium"] == -79.2
    assert stopped["gross_pnl_inr"] == 468.0
    assert stopped["net_pnl_inr"] == 395.5

    summary = summarize("NIFTY")
    assert summary["pnl"]["closed_count"] == 1
    assert summary["pnl"]["net_pnl_inr"] == 395.5


def test_trail_stop_closes_the_paper_row(tmp_path):
    """A trail that only updates go_open left the paper ledger OPEN on 16 Nov."""
    from data.journal.go_efficiency import record_event, mark_open
    from data.journal.store import get_trade, open_trade

    paper = open_trade(
        symbol="NIFTY",
        strategy_name="STRIKE_BREAK",
        legs=[{"action": "BUY", "type": "CE", "strike": 25450, "ltp": 46.53}],
        entry_spot=25280.0,
        entry_levels={"spot": 25280.0},
        entry_regime={"book": "call-heavy"},
        entry_net_premium=-46.53,
        lot_size=65,
    )
    decision = {
        "id": "d_paper_trail",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 88,
        "strategy_key": "STRIKE_BREAK",
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25450, "ltp": 46.53}],
        "risk": {"credit_or_debit": -46.53},
        "context": {"spot": 25280, "lot_size": 65},
    }
    record_event("STAGE", decision, trade_id=paper.trade_id)
    armed = mark_open("d_paper_trail", mark_premium=-(46.53 * 1.20))
    assert armed["status"] == "OPEN"
    assert get_trade(paper.trade_id).status == "OPEN"
    stopped = mark_open("d_paper_trail", mark_premium=-40.0)
    assert stopped["status"] == "TRAIL_STOP"
    closed = get_trade(paper.trade_id)
    assert closed.status == "CLOSED"
    assert closed.exit_reason == "TRAIL_STOP"
    assert closed.exit_net_premium == -round(46.53 * 1.10, 2)


def test_session_efficiency_slice_today():
    from data.journal.go_efficiency import record_event, close_open, summarize

    base = {
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 85,
        "strategy_key": "CONTINUATION_BULL",
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500, "ltp": 72}],
        "risk": {"credit_or_debit": -72},
        "context": {"spot": 25480, "lot_size": 65},
    }
    for i in range(3):
        # Distinct strikes so EMIT fingerprint dedupe does not collapse the board
        d = {
            **base,
            "id": f"d_sess_{i}",
            "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500 + i * 50, "ltp": 72}],
        }
        record_event("EMIT", d)
        record_event("STAGE", d, trade_id=f"pt_sess_{i}")
        close_open(f"d_sess_{i}", exit_premium=-80.0, exit_reason="TEST")

    summary = summarize("NIFTY")
    sess = summary["session"]
    assert sess["date"]
    assert sess["counts"]["EMIT"] >= 3
    assert sess["counts"]["STAGE"] >= 3
    assert sess["emit_fire"] >= 3
    assert sess["pnl"]["closed_count"] >= 3
    assert sess["pnl"]["net_pnl_inr"] == 447.5 * 3
    assert sess["pnl"]["win_rate"] == 1.0
    assert sess["verdict"] == "paper_edge_positive"
    assert "net-positive" in sess["line"]
    assert sess["stage_rate_vs_fire_emit"] == 1.0


def test_directional_pre_trail_hard_stop_caps_bleed():
    """25-Nov: 13:11 Sensex VOL_DISPERSION bled −57% with no stop before trail armed."""
    from data.journal.go_efficiency import record_event, mark_open, list_open

    decision = {
        "id": "d_hard_stop",
        "symbol": "SENSEX",
        "mode": "directional",
        "state": "FIRE",
        "score": 85,
        "strategy_key": "VOL_DISPERSION",
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 83500, "ltp": 500}],
        "context": {"spot": 83515, "lot_size": 20},
        "risk": {"credit_or_debit": -500},
    }
    record_event("STAGE", decision, trade_id="pt_hard_stop")

    # −20% drop (500 → 400): stays OPEN
    u1 = mark_open("d_hard_stop", mark_premium=-400.0, mark_spot=83400)
    assert u1["status"] == "OPEN"

    # −44% drop (500 → 280): breaches 35% hard stop → settled at −325 (not −280)
    u2 = mark_open("d_hard_stop", mark_premium=-280.0, mark_spot=83200)
    assert u2["status"] == "CLOSED"
    assert u2["exit_reason"] == "HARD_STOP"
    assert u2["mark_premium"] == -325.0
    # Gross = (-500 - (-325)) * 20 = -3500; brokerage 40 + slippage 10 = -3550
    assert u2["net_pnl_inr"] == -3550.0
    assert list_open("SENSEX") == []


def test_never_armed_time_stop_after_45m():
    """2-Dec: never-armed directionals bled to SESSION_END — flatten at mark after 45m."""
    from datetime import datetime, timezone, timedelta
    import sqlite3
    from data.journal import go_efficiency as ge
    from data.journal.go_efficiency import record_event, mark_open, list_open

    decision = {
        "id": "d_time_stop",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 82,
        "strategy_key": "MOMENTUM_BEAR",
        "contracts": [{"action": "BUY", "opt_type": "PE", "strike": 25200, "ltp": 100}],
        "context": {"spot": 25300, "lot_size": 65},
        "risk": {"credit_or_debit": -100},
    }
    record_event("STAGE", decision, trade_id="pt_time_stop")

    ist = timezone(timedelta(hours=5, minutes=30))
    opened = datetime(2026, 12, 2, 11, 0, tzinfo=ist)
    mark_at = datetime(2026, 12, 2, 11, 50, tzinfo=ist)  # 50m later, before 14:45
    conn = sqlite3.connect(str(ge._DB_PATH))
    try:
        conn.execute(
            "UPDATE go_open SET opened_at = ? WHERE decision_id = ?",
            (opened.isoformat(timespec="seconds"), "d_time_stop"),
        )
        conn.commit()
    finally:
        conn.close()

    # −10% (not hard-stop): age gate flattens at live mark
    closed = mark_open("d_time_stop", mark_premium=-90.0, mark_spot=25280, now=mark_at)
    assert closed["status"] == "CLOSED"
    assert closed["exit_reason"] == "TIME_STOP"
    assert closed["mark_premium"] == -90.0
    assert closed["trail"]["time_stop"] is True
    assert list_open("NIFTY") == []


def test_never_armed_time_stop_at_1445_cutoff():
    """Late never-armed books flatten at 14:45 even if age < 45m."""
    from datetime import datetime, timezone, timedelta
    import sqlite3
    from data.journal import go_efficiency as ge
    from data.journal.go_efficiency import record_event, mark_open

    decision = {
        "id": "d_cutoff",
        "symbol": "SENSEX",
        "mode": "directional",
        "state": "FIRE",
        "score": 80,
        "strategy_key": "ABSORPTION_BEAR",
        "contracts": [{"action": "BUY", "opt_type": "PE", "strike": 84000, "ltp": 200}],
        "context": {"spot": 84100, "lot_size": 20},
        "risk": {"credit_or_debit": -200},
    }
    record_event("STAGE", decision, trade_id="pt_cutoff")

    ist = timezone(timedelta(hours=5, minutes=30))
    opened = datetime(2026, 12, 2, 14, 20, tzinfo=ist)  # 30m age at cutoff
    mark_at = datetime(2026, 12, 2, 14, 45, tzinfo=ist)
    conn = sqlite3.connect(str(ge._DB_PATH))
    try:
        conn.execute(
            "UPDATE go_open SET opened_at = ? WHERE decision_id = ?",
            (opened.isoformat(timespec="seconds"), "d_cutoff"),
        )
        conn.commit()
    finally:
        conn.close()

    closed = mark_open("d_cutoff", mark_premium=-185.0, mark_spot=84050, now=mark_at)
    assert closed["status"] == "CLOSED"
    assert closed["exit_reason"] == "TIME_STOP"
    assert closed["mark_premium"] == -185.0


def test_mfe_stall_stop_before_hard_stop():
    """2-Dec losers peaked 12–23% MFE then bled — stall flattens at mark before −35%."""
    from datetime import datetime, timezone, timedelta
    import sqlite3
    from data.journal import go_efficiency as ge
    from data.journal.go_efficiency import record_event, mark_open, list_open

    decision = {
        "id": "d_stall",
        "symbol": "SENSEX",
        "mode": "directional",
        "state": "FIRE",
        "score": 84,
        "strategy_key": "MOMENTUM_BEAR",
        "contracts": [{"action": "BUY", "opt_type": "PE", "strike": 83400, "ltp": 100}],
        "context": {"spot": 83500, "lot_size": 20},
        "risk": {"credit_or_debit": -100},
    }
    record_event("STAGE", decision, trade_id="pt_stall")

    ist = timezone(timedelta(hours=5, minutes=30))
    opened = datetime(2026, 12, 2, 11, 0, tzinfo=ist)
    peak_at = datetime(2026, 12, 2, 11, 20, tzinfo=ist)
    stall_at = datetime(2026, 12, 2, 11, 25, tzinfo=ist)
    conn = sqlite3.connect(str(ge._DB_PATH))
    try:
        conn.execute(
            "UPDATE go_open SET opened_at = ? WHERE decision_id = ?",
            (opened.isoformat(timespec="seconds"), "d_stall"),
        )
        conn.commit()
    finally:
        conn.close()

    peaked = mark_open("d_stall", mark_premium=-115.0, mark_spot=83300, now=peak_at)
    assert peaked["status"] == "OPEN"
    assert peaked["mfe"] == 15.0
    assert peaked["trail_armed"] is False

    # Gave back most of the +15 MFE (fav now 2 ≤ 15*0.25) → STALL_STOP at live mark
    stalled = mark_open("d_stall", mark_premium=-102.0, mark_spot=83450, now=stall_at)
    assert stalled["status"] == "CLOSED"
    assert stalled["exit_reason"] == "STALL_STOP"
    assert stalled["mark_premium"] == -102.0
    assert stalled["trail"]["stall_stop"] is True
    assert list_open("SENSEX") == []


def test_same_side_cooldown_after_close():
    """Post-close 90m same-side cooldown blocks midday PE re-stack after morning win."""
    from datetime import datetime, timezone, timedelta
    from data.journal.go_efficiency import (
        record_event, mark_open, same_side_cooldown_hit, list_open,
    )

    decision = {
        "id": "d_cool_am",
        "symbol": "SENSEX",
        "mode": "directional",
        "state": "FIRE",
        "score": 88,
        "strategy_key": "ABSORPTION_BEAR",
        "contracts": [{"action": "BUY", "opt_type": "PE", "strike": 84000, "ltp": 100}],
        "context": {"spot": 84100, "lot_size": 20},
        "risk": {"credit_or_debit": -100},
    }
    record_event("STAGE", decision, trade_id="pt_cool_am")

    ist = timezone(timedelta(hours=5, minutes=30))
    # Arm + trail-stop so closed_at is set today
    mark_open(
        "d_cool_am",
        mark_premium=-120.0,
        now=datetime(2026, 12, 2, 10, 0, tzinfo=ist),
    )
    stopped = mark_open(
        "d_cool_am",
        mark_premium=-105.0,
        now=datetime(2026, 12, 2, 10, 15, tzinfo=ist),
    )
    assert stopped["status"] == "TRAIL_STOP"
    assert list_open("SENSEX") == []

    hit = same_side_cooldown_hit(
        "SENSEX", "bear", now=datetime(2026, 12, 2, 11, 10, tzinfo=ist)
    )
    assert hit is not None
    assert hit["side"] == "bear"
    assert hit["exit_reason"] == "TRAIL_STOP"

    # Past 90m → clear
    assert same_side_cooldown_hit(
        "SENSEX", "bear", now=datetime(2026, 12, 2, 12, 0, tzinfo=ist)
    ) is None
    # Opposite side never blocked by bear close
    assert same_side_cooldown_hit(
        "SENSEX", "bull", now=datetime(2026, 12, 2, 11, 10, tzinfo=ist)
    ) is None


def test_rotate_stop_excluded_from_same_side_cooldown():
    """Bugbot: ROTATE_STOP frees the slot — must not start the 90m re-stack cooldown."""
    from datetime import datetime, timezone, timedelta
    from data.journal.go_efficiency import (
        record_event, close_open, same_side_cooldown_hit, list_open,
    )

    decision = {
        "id": "d_rot_cool",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 80,
        "strategy_key": "CONTINUATION_BEAR",
        "contracts": [{"action": "BUY", "opt_type": "PE", "strike": 25200, "ltp": 80}],
        "context": {"spot": 25300, "lot_size": 65},
        "risk": {"credit_or_debit": -80},
    }
    record_event("STAGE", decision, trade_id="pt_rot_cool")
    ist = timezone(timedelta(hours=5, minutes=30))
    closed = close_open(
        "d_rot_cool",
        status="CLOSED",
        exit_premium=-70.0,
        exit_reason="ROTATE_STOP",
        closed_at=datetime(2026, 12, 2, 11, 30, tzinfo=ist).isoformat(timespec="seconds"),
    )
    assert closed["exit_reason"] == "ROTATE_STOP"
    assert list_open("NIFTY") == []

    # Within 90m of the rotate close — still no cooldown (ROTATE excluded).
    assert same_side_cooldown_hit(
        "NIFTY", "bear", now=datetime(2026, 12, 2, 12, 0, tzinfo=ist)
    ) is None


def test_rotate_budget_caps_and_cools_after_rotate():
    """3-Dec Sensex: iceberg fades rotated nine times — cap at 2/day + 20m cool-off."""
    from datetime import datetime, timezone, timedelta
    from data.journal import go_efficiency as go_eff

    ist = timezone(timedelta(hours=5, minutes=30))
    t0 = datetime(2026, 12, 3, 9, 30, tzinfo=ist)

    def _stage_and_rotate(i: int, when: datetime) -> None:
        decision = {
            "id": f"d_rot_cap_{i}",
            "symbol": "SENSEX",
            "mode": "directional",
            "state": "FIRE",
            "score": 80,
            "strategy_key": "ICEBERG_FADE",
            "contracts": [{"action": "BUY", "opt_type": "PE", "strike": 84000, "ltp": 100}],
            "context": {"spot": 84100, "lot_size": 20},
            "risk": {"credit_or_debit": -100},
        }
        go_eff.record_event("STAGE", decision, trade_id=f"pt_rot_cap_{i}")
        go_eff.close_open(
            f"d_rot_cap_{i}",
            status="CLOSED",
            exit_premium=-90.0,
            exit_reason="ROTATE_STOP",
            closed_at=when.isoformat(timespec="seconds"),
        )

    assert go_eff.rotate_budget("SENSEX", now=t0)["ok"] is True
    _stage_and_rotate(1, t0)
    cool = go_eff.rotate_budget("SENSEX", now=t0 + timedelta(minutes=5))
    assert cool["ok"] is False and cool["reason"] == "rotate_cooldown"
    assert go_eff.rotate_budget("SENSEX", now=t0 + timedelta(minutes=25))["ok"] is True
    _stage_and_rotate(2, t0 + timedelta(minutes=25))
    capped = go_eff.rotate_budget("SENSEX", now=t0 + timedelta(minutes=50))
    assert capped["ok"] is False and capped["reason"] == "rotate_cap"


def test_open_is_yieldable_needs_hold_before_underwater_rotate():
    """Underwater alone must not yield a brand-new open (3-Dec 1-minute thrash)."""
    from datetime import datetime, timezone, timedelta
    from data.journal.go_efficiency import open_is_yieldable

    ist = timezone(timedelta(hours=5, minutes=30))
    opened = datetime(2026, 12, 3, 9, 40, tzinfo=ist)
    row = {
        "mode": "directional",
        "trail_armed": False,
        "entry_premium": -100.0,
        "mark_premium": -80.0,  # underwater for long debit
        "mae": 0.0,
        "opened_at": opened.isoformat(timespec="seconds"),
    }
    assert open_is_yieldable(row, now=opened + timedelta(minutes=2)) is False
    assert open_is_yieldable(row, now=opened + timedelta(minutes=6)) is True
    assert open_is_yieldable(row, now=opened + timedelta(minutes=35)) is True


def test_recommendations_expire_active_at_session_end(tmp_path, monkeypatch):
    """25-Nov: ACTIVE recs must expire after F&O close (15:40 IST), once per day."""
    from datetime import datetime, timezone, timedelta
    import data.journal.recommendations_store as rs

    ist = timezone(timedelta(hours=5, minutes=30))
    db = tmp_path / "recs.db"
    monkeypatch.setattr(rs, "_DB_PATH", db)
    monkeypatch.setattr(rs, "_REC_SESSION_END_DATE", None)
    rs._SCHEMA_READY_PATHS.clear()
    rs.ensure_schema()

    with rs._get_write_conn() as conn:
        conn.execute(
            """
            INSERT INTO recommendation_records (
                rec_id, symbol, side, strike, option_symbol, play_type, play_badge,
                triggered_at, initial_spot, initial_ltp, initial_score, current_score,
                conviction_tier, target_1, target_1_spot, target_2, target_2_spot,
                stop_loss, spot_invalidation, spot_invalidation_text, risk_reward_ratio,
                entry_trigger, rationale, catalyst_tags_json, status, payload_json
            ) VALUES (
                'r1', 'NIFTY', 'CE', 25800, 'NIFTY25800CE', 'MOMENTUM', 'MOM',
                '2026-11-25 11:00:00', 25800, 120, 80, 80,
                'HIGH', 150, 25900, 180, 26000,
                90, 25700, 'Below 25700', '1:2',
                'Break', 'Test', '[]', 'ACTIVE', '{}'
            )
            """
        )
        conn.commit()

    # Before 15:40 IST -> no-op
    assert rs.expire_active_at_session_end(now=datetime(2026, 11, 25, 15, 20, tzinfo=ist)) == 0
    # After 15:40 IST -> expires r1
    assert rs.expire_active_at_session_end(now=datetime(2026, 11, 25, 15, 41, tzinfo=ist)) == 1
    # Second call same day -> no-op
    assert rs.expire_active_at_session_end(now=datetime(2026, 11, 25, 15, 45, tzinfo=ist)) == 0



def test_evidence_complete_pct_requires_actual_pass():
    """A pack with pass:false must not inflate evidence_complete_pct."""
    from data.journal.go_efficiency import record_event, summarize

    bad = {
        "id": "d_bad_ev",
        "symbol": "NIFTY",
        "mode": "directional",
        "state": "FIRE",
        "score": 80,
        "strategy_key": "MOMENTUM",
        "evidence": [
            {"factor": "sentinel_or_idea", "pass": False, "weight": 2.0},
            {"factor": "corridor", "pass": True, "weight": 1.0},
        ],
        "soft_flags": [],
        "contracts": [],
        "risk": {},
        "context": {},
    }
    record_event("EMIT", bad)
    summary = summarize("NIFTY")
    assert summary["process"]["evidence_complete_pct"] == 0.0


# --- MFE capture (plan 1.1): did we keep what the position showed? -----------------------


def _crow(entry, exit_, mfe):
    return {"entry_premium": entry, "exit_premium": exit_, "mfe": mfe}


def test_capture_stats_hand_checked_table():
    """Entry -100 is a long debit paying 100. realised = entry - exit, same as mark_open.

    A mfe 40, exit -124: realised 24, capture 0.6.      B mfe 20, exit -110: 10, 0.5.
    G short credit entry +50, mfe 20, exit +35: realised 15, capture 0.75.
    C mfe 30, exit -80: realised -20 after a 30% peak -> round trip, given back 50.
    D mfe 0, exit -70: realised -30 with no green mark -> never green (wrong entry).
    E mfe 5, exit -90: realised -10 after a 5% blip -> neither (below the 10% bar).
    F still open (no exit) is not counted.
    """
    from data.journal.go_efficiency import ROUND_TRIP_MFE_PCT, capture_stats

    assert ROUND_TRIP_MFE_PCT == 0.10
    out = capture_stats([
        _crow(-100, -124, 40), _crow(-100, -110, 20), _crow(50, 35, 20),
        _crow(-100, -80, 30), _crow(-100, -70, 0), _crow(-100, -90, 5),
        _crow(-100, None, 12),
    ])
    assert out["closed_with_exit"] == 6
    assert out["winners_with_mfe"] == 3
    assert out["median_capture_ratio"] == 0.6                 # ratios 0.5, 0.6, 0.75
    assert out["avg_capture_ratio"] == pytest.approx(0.617, abs=1e-3)
    assert out["round_trips"] == 1
    assert out["never_green"] == 1
    # (16 + 10 + 5 + 50 + 15) / 5 over the five rows with MFE > 0
    assert out["avg_given_back_pts"] == 19.2


def test_capture_stats_empty_and_unreadable_rows_are_none_not_zero():
    from data.journal.go_efficiency import capture_stats

    for rows in (None, [], [{"entry_premium": None, "exit_premium": None, "mfe": 3}], [{}]):
        out = capture_stats(rows)
        assert out["closed_with_exit"] == 0
        assert out["median_capture_ratio"] is None
        assert out["avg_given_back_pts"] is None
        assert out["round_trips"] == 0 and out["never_green"] == 0


def test_capture_ratio_above_one_is_reported_not_clamped():
    """A manual exit better than any mark would otherwise look like a perfect 1.0."""
    from data.journal.go_efficiency import capture_stats

    assert capture_stats([_crow(-100, -130, 20)])["median_capture_ratio"] == 1.5


def test_scorecard_reports_capture_from_the_real_ledger():
    """Stage -> mark to a +25 peak -> close at +20: capture 0.8, shown overall and for today."""
    from data.journal.go_efficiency import close_open, mark_open, record_event, summarize

    decision = {
        "id": "d_cap", "symbol": "NIFTY", "mode": "structure", "state": "FIRE", "score": 80,
        "strategy_key": "STRUCTURE",
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500, "ltp": 100}],
        "risk": {"credit_or_debit": -100}, "context": {"spot": 25480, "lot_size": 65},
    }
    record_event("STAGE", decision, trade_id="pt_cap")
    assert mark_open("d_cap", mark_premium=-125.0)["mfe"] == 25.0
    close_open("d_cap", exit_premium=-120.0, exit_reason="MANUAL")

    summary = summarize("NIFTY")
    for cap in (summary["capture"], summary["session"]["capture"]):
        assert cap["closed_with_exit"] == 1
        assert cap["median_capture_ratio"] == 0.8      # realised 20 / peak 25
        assert cap["avg_given_back_pts"] == 5.0        # 25 - 20
        assert cap["round_trips"] == 0 and cap["never_green"] == 0

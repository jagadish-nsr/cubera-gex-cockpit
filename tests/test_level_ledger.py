"""Hand-checkable tests: adjacent rejects, sweep vs run, POC ledger state, ladder."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from analytics.level_ledger import (
    build_ladder,
    chase_direction,
    classify_mitigation,
    origin_for_kind,
)
from analytics.strike_reject_sr import OhlcBar, detect_strike_sr

IST = timezone(timedelta(hours=5, minutes=30))
STEP = 50.0


def _ts(h: int, m: int, day: str = "2026-12-03") -> datetime:
    return datetime.fromisoformat(f"{day}T{h:02d}:{m:02d}:00+05:30")


def _bar(ts, o, h, l, c) -> OhlcBar:
    return OhlcBar(start_ts=ts, open=o, high=h, low=l, close=c)


# ── adjacent 15m rejects now count ──────────────────────────────────────────

def test_adjacent_15m_rejects_promote():
    bars_15, bars_5 = [], []
    t0 = _ts(9, 15)
    px = 25950.0
    for i in range(26):
        ts = t0 + timedelta(minutes=15 * i)
        o, c = px, px - 8
        h, l = max(o, c) + 5, min(o, c) - 5
        confirm = None
        if (ts.hour, ts.minute) == (11, 15):
            o, h, l, c = 25794.0, 25818.0, 25789.0, 25790.0
            confirm = 1
        elif (ts.hour, ts.minute) == (11, 30):  # adjacent to 11:15
            o, h, l, c = 25790.0, 25812.0, 25786.0, 25788.0
            confirm = 1
        bars_15.append(_bar(ts, o, h, l, c))
        for j in range(3):
            ts5 = ts + timedelta(minutes=5 * j)
            if confirm == j:
                bars_5.append(_bar(ts5, 25790.0, 25810.0, 25785.0, 25788.0))
            else:
                bars_5.append(_bar(ts5, o, h, l, c))
        px = c
    levels = detect_strike_sr("NIFTY", bars_5, bars_15, spot=25780.0, strike_step=50)
    hit = [lv for lv in levels if lv.strike == 25800 and lv.kind == "upper"]
    assert hit and hit[0].reject_count >= 2
    gaps = [r.ts for r in hit[0].rejects]
    assert (gaps[1] - gaps[0]) == timedelta(minutes=15)


# ── classify_mitigation ─────────────────────────────────────────────────────

def test_touch_stays_active():
    # level 25800 approached from below; high exactly on the level, close below
    bars = [_bar(_ts(10, 0), 25780, 25800, 25775, 25790)]
    assert classify_mitigation(25800, "BELOW", bars, STEP) is None


def test_sweep_needs_no_strike_step_wick_one_point_through_close_back():
    bars = [_bar(_ts(10, 0), 25780, 25801, 25775, 25795)]
    res = classify_mitigation(25800, "BELOW", bars, STEP)
    assert res and res["status"] == "swept"


def test_sweep_wick_less_than_a_strike_close_back_is_swept():
    # wick 30 pts through (< 50-pt step), close back below → SWEPT (not run)
    bars = [_bar(_ts(10, 0), 25780, 25830, 25775, 25790)]
    res = classify_mitigation(25800, "BELOW", bars, STEP)
    assert res and res["status"] == "swept"


def test_swept_wick_far_through_close_back():
    bars = [_bar(_ts(10, 0), 25780, 25852, 25775, 25795)]
    res = classify_mitigation(25800, "BELOW", bars, STEP)
    assert res and res["status"] == "swept"


def test_wick_through_close_inside_one_strike_is_possible_run_pending():
    # wick to 25830 (through 25800), close 25810: between level and 25850 → RUN? pending
    bars = [_bar(_ts(10, 0), 25790, 25830, 25785, 25810)]
    res = classify_mitigation(25800, "BELOW", bars, STEP)
    assert res and res["status"] == "pending"
    assert res["ts"] == _ts(10, 0).isoformat()


def test_pending_confirmed_by_close_one_strike_beyond():
    bars = [
        _bar(_ts(10, 0), 25790, 25830, 25785, 25810),  # possible RUN
        _bar(_ts(10, 15), 25810, 25860, 25805, 25852),  # closes 52 ≥ 25850 → RUN
    ]
    res = classify_mitigation(25800, "BELOW", bars, STEP)
    assert res["status"] == "run" and res["ts"] == _ts(10, 15).isoformat()


def test_pending_resolves_to_swept_when_close_back_on_origin_side():
    bars = [
        _bar(_ts(10, 0), 25790, 25830, 25785, 25810),  # possible RUN
        _bar(_ts(10, 15), 25810, 25812, 25780, 25795),  # closes back ≤ 25800 → SWEPT
    ]
    res = classify_mitigation(25800, "BELOW", bars, STEP)
    assert res["status"] == "swept" and res["ts"] == _ts(10, 15).isoformat()


def test_pending_stays_pending_while_inside_band():
    bars = [
        _bar(_ts(10, 0), 25790, 25830, 25785, 25810),
        _bar(_ts(10, 15), 25810, 25820, 25805, 25815),  # still between level and step
    ]
    res = classify_mitigation(25800, "BELOW", bars, STEP)
    assert res["status"] == "pending" and res["ts"] == _ts(10, 0).isoformat()


def test_pending_mirror_for_origin_above():
    bars = [_bar(_ts(10, 0), 25820, 25825, 25790, 25790)]  # wick below 25800, close 25790 inside
    assert classify_mitigation(25800, "ABOVE", bars, STEP)["status"] == "pending"
    confirm = bars + [_bar(_ts(10, 15), 25790, 25795, 25740, 25748)]  # ≤ 25750 → RUN
    assert classify_mitigation(25800, "ABOVE", confirm, STEP)["status"] == "run"


def test_run_close_one_strike_beyond():
    bars = [_bar(_ts(10, 0), 25790, 25860, 25785, 25851)]
    res = classify_mitigation(25800, "BELOW", bars, STEP)
    assert res and res["status"] == "run"


def test_wick_through_close_between_level_and_step_is_pending_not_run():
    bars = [_bar(_ts(10, 0), 25790, 25860, 25785, 25820)]
    res = classify_mitigation(25800, "BELOW", bars, STEP)
    assert res["status"] == "pending"


def test_origin_above_mirrors():
    swept = [_bar(_ts(10, 0), 25820, 25825, 25748, 25805)]
    assert classify_mitigation(25800, "ABOVE", swept, STEP)["status"] == "swept"
    run = [_bar(_ts(10, 0), 25820, 25825, 25740, 25749)]
    assert classify_mitigation(25800, "ABOVE", run, STEP)["status"] == "run"


def test_bars_at_or_before_anchor_are_ignored():
    bars = [_bar(_ts(10, 0), 25790, 25860, 25785, 25851)]
    assert classify_mitigation(25800, "BELOW", bars, STEP, after_ts=_ts(10, 0)) is None
    assert classify_mitigation(25800, "BELOW", bars, STEP, after_ts=_ts(9, 45))["status"] == "run"


def test_first_event_wins():
    bars = [
        _bar(_ts(10, 0), 25780, 25852, 25775, 25795),  # swept
        _bar(_ts(10, 15), 25790, 25870, 25785, 25860),  # would be run
    ]
    assert classify_mitigation(25800, "BELOW", bars, STEP)["status"] == "swept"


def test_origin_and_chase_direction():
    assert origin_for_kind("upper") == "BELOW"
    assert origin_for_kind("lower") == "ABOVE"
    assert chase_direction("BELOW", "run") == "UP"
    assert chase_direction("BELOW", "swept") == "DOWN"
    assert chase_direction("ABOVE", "run") == "DOWN"
    assert chase_direction("ABOVE", "swept") == "UP"
    assert chase_direction("ABOVE", "active") is None
    with pytest.raises(ValueError):
        classify_mitigation(25800, "SIDEWAYS", [], STEP)


# ── ladder (pure) ───────────────────────────────────────────────────────────

def test_ladder_next_targets_and_chase_after_run():
    today = "2026-12-03"
    sr = [
        {"strike": 25900, "kind": "upper", "side": "R", "tier": "GOLD", "reject_count": 3,
         "status": "active", "session_date": "2026-12-02"},
        {"strike": 25700, "kind": "lower", "side": "S", "tier": "PROMOTE", "reject_count": 2,
         "status": "active", "session_date": today},
        {"strike": 25800, "kind": "upper", "side": "R", "tier": "PROMOTE", "reject_count": 2,
         "status": "run", "session_date": today, "invalidate_ts": f"{today}T11:15:00+05:30"},
    ]
    pocs = [
        {"level_type": "VPOC", "price": 25950.0, "status": "active", "origin": "BELOW",
         "session_date": "2026-12-02", "basis": 60.0},
        {"level_type": "TPO_POC", "price": 25760.0, "status": "developing", "origin": None,
         "session_date": today},
    ]
    sr[1]["reject_times"] = ["10:00", "10:15"]
    lad = build_ladder(25810.0, STEP, sr, pocs, today=today)
    sr_item = next(it for it in lad["items"] if it["price"] == 25700)
    assert sr_item["reject_times"] == ["10:00", "10:15"]
    assert sr_item["carried"] is False
    assert next(it for it in lad["items"] if it["price"] == 25900)["carried"] is True
    prices = [it["price"] for it in lad["items"]]
    assert prices == sorted(prices, reverse=True)
    assert lad["next_above"]["price"] == 25900  # developing POC / mitigated never targets
    assert lad["next_below"]["price"] == 25700
    # 25800 upper level RUN (origin BELOW) → chase UP → next active above spot
    assert lad["chase"]["direction"] == "UP"
    assert lad["chase"]["target"]["price"] == 25900
    assert "RUN of 25800" in lad["chase"]["because"]
    above = next(it for it in lad["items"] if it["price"] == 25900)
    assert above["distance_steps"] == 1.8


def test_ladder_hides_old_mitigations_keeps_active():
    today = "2026-12-03"
    pocs = [
        {"level_type": "VPOC", "price": 25500.0, "status": "run", "origin": "BELOW",
         "session_date": "2026-11-28", "mitigated_ts": "2026-11-30T10:00:00+05:30"},
        {"level_type": "TPO_POC", "price": 25600.0, "status": "active", "origin": "BELOW",
         "session_date": "2026-12-02"},
    ]
    lad = build_ladder(25700.0, STEP, [], pocs, today=today)
    assert [it["price"] for it in lad["items"]] == [25600.0]
    assert lad["chase"] is None


# ── POC ledger persistence ──────────────────────────────────────────────────

@pytest.fixture
def store(tmp_path, monkeypatch):
    import data.journal.strike_sr_store as s

    monkeypatch.setattr(s, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(s, "_SCHEMA_READY", False)
    s.ensure_schema()
    return s


def test_poc_developing_then_sealed_active_and_not_overwritten(store):
    store.upsert_developing_poc(symbol="NIFTY", level_type="TPO_POC",
                                session_date="2026-12-02", price=25750.0)
    store.upsert_developing_poc(symbol="NIFTY", level_type="TPO_POC",
                                session_date="2026-12-02", price=25760.0)
    row = store.list_pocs("NIFTY")[0]
    assert row["status"] == "developing" and row["price"] == 25760.0

    assert store.seal_poc(symbol="NIFTY", level_type="TPO_POC", session_date="2026-12-02",
                          price=25765.0, origin="BELOW", anchor_ts="2026-12-03T09:20:00+05:30")
    row = store.list_pocs("NIFTY")[0]
    assert row["status"] == "active" and row["price"] == 25765.0 and row["origin"] == "BELOW"

    # Second seal / later developing writes must not disturb an ACTIVE POC.
    assert not store.seal_poc(symbol="NIFTY", level_type="TPO_POC", session_date="2026-12-02",
                              price=1.0, origin="ABOVE", anchor_ts="x")
    store.upsert_developing_poc(symbol="NIFTY", level_type="TPO_POC",
                                session_date="2026-12-02", price=2.0)
    row = store.list_pocs("NIFTY")[0]
    assert row["price"] == 25765.0 and row["status"] == "active"


def test_poc_pending_flag_then_confirm_clears_flag(store, monkeypatch):
    import analytics.level_ledger as ll

    store.seal_poc(symbol="NIFTY", level_type="VPOC", session_date="2026-12-02",
                   price=25850.0, origin="BELOW", anchor_ts="2026-12-03T09:20:00+05:30")
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    possible = [_bar(_ts(9, 30), 25820, 25870, 25815, 25860)]  # through 25850, close 25860 inside 25900
    assert ll.apply_poc_mitigation("NIFTY", possible) == []
    row = store.list_pocs("NIFTY")[0]
    assert row["status"] == "active" and row["pending_run_ts"] == _ts(9, 30).isoformat()

    confirmed = possible + [_bar(_ts(9, 45), 25860, 25910, 25855, 25905)]
    ev = ll.apply_poc_mitigation("NIFTY", confirmed)
    assert ev and ev[0]["status"] == "run"
    row = store.list_pocs("NIFTY")[0]
    assert row["status"] == "run" and row["pending_run_ts"] is None


def test_level_pending_flag_set_and_cleared(store, monkeypatch):
    import analytics.strike_sr_live as live

    prior = "2026-12-02"
    store.upsert_level({
        "symbol": "NIFTY", "strike": 25800, "kind": "upper", "side": "R", "tier": "PROMOTE",
        "reject_count": 2, "session_date": prior, "status": "active",
        "meta": {"reject_ts_iso": [f"{prior}T10:00:00+05:30", f"{prior}T10:15:00+05:30"]},
    })
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    today = "2026-12-03"
    possible = [_bar(_ts(9, 30, today), 25790, 25830, 25785, 25810)]
    assert live._apply_breaks("NIFTY", possible) == 0
    lv = store.list_active_levels("NIFTY", session_date=prior)[0]
    assert lv["status"] == "active" and lv["pending_run_ts"] == _ts(9, 30, today).isoformat()
    # pending flag shows on the ladder
    item = next(it for it in build_ladder(25780.0, STEP, [lv], [], today=today)["items"])
    assert item["pending_run_ts"] == lv["pending_run_ts"]
    # close back → SWEPT, flag cleared by the status change
    back = possible + [_bar(_ts(9, 45, today), 25810, 25812, 25780, 25795)]
    assert live._apply_breaks("NIFTY", back) == 1
    assert store.list_active_levels("NIFTY", session_date=None) == []  # SWEPT is no longer ACTIVE
    row = store.list_active_levels("NIFTY", session_date=prior)[0]
    assert row["status"] == "swept" and row["pending_run_ts"] is None


def test_poc_mitigation_persists_across_calls(store, monkeypatch):
    import analytics.level_ledger as ll

    store.seal_poc(symbol="NIFTY", level_type="VPOC", session_date="2026-12-02",
                   price=25850.0, origin="BELOW", anchor_ts="2026-12-03T09:20:00+05:30",
                   raw_price=25910.0, basis=60.0)
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    quiet = [_bar(_ts(9, 30), 25800, 25840, 25790, 25820)]
    assert ll.apply_poc_mitigation("NIFTY", quiet) == []
    assert store.list_pocs("NIFTY")[0]["status"] == "active"

    run = quiet + [_bar(_ts(9, 45), 25820, 25910, 25815, 25902)]
    ev = ll.apply_poc_mitigation("NIFTY", run)
    assert ev and ev[0]["status"] == "run"
    row = store.list_pocs("NIFTY")[0]
    assert row["status"] == "run" and row["mitigated_ts"].startswith("2026-12-03T09:45")
    # mitigated POCs are not re-evaluated
    assert ll.apply_poc_mitigation("NIFTY", run) == []


def test_active_sr_level_carries_and_mitigated_not_resurrected(store, monkeypatch):
    """Prior-session ACTIVE level is listed today; terminal status survives re-detect."""
    import analytics.strike_sr_live as live

    prior = "2026-12-02"
    store.upsert_level({
        "symbol": "NIFTY", "strike": 25800, "kind": "upper", "side": "R", "tier": "PROMOTE",
        "reject_count": 2, "session_date": prior, "status": "active",
        "meta": {"reject_ts_iso": [f"{prior}T10:00:00+05:30", f"{prior}T10:15:00+05:30"]},
    })
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    today = "2026-12-03"
    b15 = [_bar(_ts(9, 30, today), 25790, 25852, 25780, 25795)]  # swept
    assert live._apply_breaks("NIFTY", b15) == 1
    lv = store.list_active_levels("NIFTY", session_date=prior)[0]
    assert lv["status"] == "swept"
    assert lv["invalidate_ts"].startswith(f"{today}T09:30")
    # no longer in the ACTIVE carry list
    assert store.list_active_levels("NIFTY", session_date=None) == []

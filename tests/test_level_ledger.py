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


# ── Bugbot round: counted rejects, carried mitigation, developing POCs, basis ──

def _chain_bars(slots):
    """26 cash 15m bars (+3 5m each); a wick-only upper reject of 25800 at each (h, m) slot."""
    bars_15, bars_5 = [], []
    t0 = _ts(9, 15)
    px = 25950.0
    for i in range(26):
        ts = t0 + timedelta(minutes=15 * i)
        o, c = px, px - 8
        h, l = max(o, c) + 5, min(o, c) - 5
        confirm = None
        if (ts.hour, ts.minute) in slots:
            o, h, l, c = 25794.0, 25818.0, 25789.0, 25790.0
            confirm = 1
        bars_15.append(_bar(ts, o, h, l, c))
        for j in range(3):
            ts5 = ts + timedelta(minutes=5 * j)
            if confirm == j:
                bars_5.append(_bar(ts5, 25790.0, 25810.0, 25785.0, 25788.0))
            else:
                bars_5.append(_bar(ts5, o, h, l, c))
        px = c
    return bars_5, bars_15


def _seed_level(store, strike, session_date, times):
    store.upsert_level({
        "symbol": "NIFTY", "strike": strike, "kind": "upper", "side": "R", "tier": "PROMOTE",
        "reject_count": len(times), "session_date": session_date, "status": "active",
        "meta": {"reject_ts_iso": [f"{session_date}T{t}:00+05:30" for t in times]},
    })


def test_counted_third_reject_extends_level_instead_of_sweeping_it(store, monkeypatch):
    import analytics.strike_sr_live as live

    day = "2026-12-03"
    b5, b15 = _chain_bars({(11, 15), (11, 30), (11, 45)})
    levels = detect_strike_sr("NIFTY", b5, b15, spot=25780.0, strike_step=50)
    lv = next(x for x in levels if x.strike == 25800 and x.kind == "upper")
    assert lv.reject_count == 3 and lv.tier == "GOLD"
    _seed_level(store, 25800, day, ["11:15", "11:30"])  # stored when only 2 rejects existed
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)

    counted = {(lv.strike, lv.kind, lv.session_date): max(r.ts for r in lv.rejects)}
    assert live._apply_breaks("NIFTY", b15, counted) == 0
    assert store.list_active_levels("NIFTY", session_date=day)[0]["status"] == "active"

    # Without the detector's counted rejects the 3rd reject bar (high 25818 > 25800, close
    # back below) reads as a sweep: exactly the bug this guards against.
    assert live._apply_breaks("NIFTY", b15) == 1


def test_wick_bar_that_is_not_a_counted_reject_still_sweeps(store, monkeypatch):
    import analytics.strike_sr_live as live

    day = "2026-12-03"
    b5, b15 = _chain_bars({(11, 15), (11, 30)})
    levels = detect_strike_sr("NIFTY", b5, b15, spot=25780.0, strike_step=50)
    lv = next(x for x in levels if x.strike == 25800 and x.kind == "upper")
    _seed_level(store, 25800, day, ["11:15", "11:30"])
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    counted = {(lv.strike, lv.kind, lv.session_date): max(r.ts for r in lv.rejects)}
    # a later 15m wick through 25800 closing back, with no 5m confirm -> not a counted reject
    # (15:15 is the last in-session bar; a 16:00 bar would be post-close and ignored)
    later = [b for b in b15 if b.start_ts != _ts(15, 15)] + [
        _bar(_ts(15, 15), 25790, 25815, 25785, 25795)
    ]
    assert live._apply_breaks("NIFTY", later, counted) == 1
    assert store.list_active_levels("NIFTY", session_date=None) == []


def test_carried_level_swept_today_still_shows_and_drives_chase(store, monkeypatch):
    import analytics.strike_sr_live as live

    monkeypatch.setattr(store, "_now_ist", lambda: datetime(2026, 12, 3, 11, 0, tzinfo=IST))
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    prior, today = "2026-12-02", "2026-12-03"
    _seed_level(store, 25800, prior, ["10:00", "10:15"])
    _seed_level(store, 25900, prior, ["10:00", "10:15"])
    # 25900 was swept YESTERDAY: not shown today.
    store.mark_status("NIFTY", 25900, "upper", prior, "swept",
                      invalidate_ts=f"{prior}T14:00:00+05:30")
    # 25800 (formed yesterday) is swept TODAY.
    swept = [_bar(_ts(9, 30, today), 25790, 25852, 25780, 25795)]
    assert live._apply_breaks("NIFTY", swept) == 1

    rows = store.list_display_levels("NIFTY")
    assert [(r["strike"], r["status"]) for r in rows] == [(25800.0, "swept")]
    lad = build_ladder(25780.0, STEP, rows, [], today=today)
    assert [(it["price"], it["status"]) for it in lad["items"]] == [(25800.0, "swept")]
    assert lad["chase"]["direction"] == "DOWN"  # origin BELOW + SWEPT -> back down


def test_stale_developing_pocs_hidden_and_dropped(store, monkeypatch):
    import analytics.level_ledger as ll

    today = "2026-12-07"
    store.upsert_developing_poc(symbol="NIFTY", level_type="TPO_POC",
                                session_date="2026-12-04", price=25700.0)  # never sealed
    store.upsert_developing_poc(symbol="NIFTY", level_type="TPO_POC",
                                session_date=today, price=25710.0)  # written from stale bars
    lad = build_ladder(25700.0, STEP, [], store.list_pocs("NIFTY"), today=today)
    assert [it["price"] for it in lad["items"]] == [25710.0]  # past developing row hidden

    monkeypatch.setattr(ll, "_today_cash_closes", lambda sym, today=None: [])
    monkeypatch.setattr("analytics.structural_tape.prior_futures_day", lambda s, t: None)
    monkeypatch.setattr(ll, "_vpoc_for_day", lambda *a, **k: None)
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    ll.capture_pocs("NIFTY", 25700.0, today=today)
    assert store.list_pocs("NIFTY") == []  # nothing is developing without today's bars


def test_delete_developing_never_touches_sealed_rows(store):
    store.seal_poc(symbol="NIFTY", level_type="TPO_POC", session_date="2026-12-04",
                   price=25760.0, origin="BELOW", anchor_ts="2026-12-04T15:30:00+05:30")
    assert store.delete_developing_poc("NIFTY", "TPO_POC", "2026-12-04") == 0
    assert store.delete_stale_developing_pocs("NIFTY", "2026-12-07") == 0
    assert store.list_pocs("NIFTY")[0]["status"] == "active"


def test_today_cash_closes_ignores_prior_session_bars(monkeypatch):
    from types import SimpleNamespace

    import analytics.level_ledger as ll

    bars = [
        SimpleNamespace(start_ts=_ts(10, 0, "2026-12-04"), close=25700.0, incomplete=False),
        SimpleNamespace(start_ts=_ts(10, 1, "2026-12-07"), close=25710.0, incomplete=False),
    ]
    monkeypatch.setattr("sentinel.storage.db.list_recent_bars", lambda *a, **k: bars)
    assert ll._today_cash_closes("NIFTY", "2026-12-07") == [25710.0]
    assert ll._today_cash_closes("NIFTY", "2026-12-08") == []


def test_prior_poc_anchored_at_prior_close_and_origin_from_prior_close(store, monkeypatch):
    import pandas as pd

    import analytics.level_ledger as ll

    prior, today = "2026-12-04", "2026-12-07"
    cf = pd.DataFrame({"time_ist": ["15:28", "15:29"], "close": [25725.0, 25720.0]})
    monkeypatch.setattr(ll, "_cash_frame", lambda s, d: cf)
    monkeypatch.setattr(ll, "_tpo_poc", lambda closes, sym: 25760.0)
    monkeypatch.setattr(ll, "_today_cash_closes", lambda s, t=None: [])
    monkeypatch.setattr(ll, "_vpoc_for_day", lambda *a, **k: None)
    monkeypatch.setattr("analytics.structural_tape.prior_futures_day", lambda s, t: prior)
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)

    ll.capture_pocs("NIFTY", 25900.0, today=today)  # spot has already gapped above the POC
    row = store.list_pocs("NIFTY")[0]
    # POC sat ABOVE the prior close -> origin BELOW, regardless of today's spot.
    assert row["status"] == "active" and row["origin"] == "BELOW"
    assert row["anchor_ts"] == f"{prior}T15:30:00+05:30"
    # Today's first candle opens through it and closes >= one strike beyond: RUN is recorded.
    gap_open = [_bar(_ts(9, 15, today), 25850, 25880, 25840, 25870)]
    ev = ll.apply_poc_mitigation("NIFTY", gap_open)
    assert ev and ev[0]["status"] == "run"


def test_today_basis_uses_cash_at_futures_minute_not_live_spot(monkeypatch):
    import pandas as pd

    import analytics.level_ledger as ll

    today = datetime.now(IST).strftime("%Y-%m-%d")
    fut = pd.DataFrame({"time_ist": ["11:49", "11:50"], "close": [26000.0, 26005.0]})
    cash = pd.DataFrame({
        "time_ist": ["11:49", "11:50", "11:55", "12:00"],
        "close": [25938.0, 25940.0, 25990.0, 26040.0],  # spot ran 100 pts since the futures bar
    })
    monkeypatch.setattr("analytics.structural_tape.load_futures_bars", lambda s, d: fut)
    monkeypatch.setattr(ll, "_cash_frame", lambda s, d: cash)
    assert ll._day_basis("NIFTY", today) == pytest.approx(65.0)  # 26005 - 25940, not -35


def test_today_basis_none_when_futures_tape_is_stale(monkeypatch):
    import pandas as pd

    import analytics.level_ledger as ll

    today = datetime.now(IST).strftime("%Y-%m-%d")
    fut = pd.DataFrame({"time_ist": ["09:30", "10:00"], "close": [26000.0, 26005.0]})
    cash = pd.DataFrame({
        "time_ist": ["09:30", "10:00", "12:00"], "close": [25938.0, 25940.0, 26040.0],
    })
    monkeypatch.setattr("analytics.structural_tape.load_futures_bars", lambda s, d: fut)
    monkeypatch.setattr(ll, "_cash_frame", lambda s, d: cash)
    assert ll._day_basis("NIFTY", today) is None  # futures 2h behind cash -> stale profile
    assert ll.day_basis_status("NIFTY", today) == (None, "unavailable")


def test_day_basis_status_rejected_when_gap_exceeds_max_frac(monkeypatch):
    import pandas as pd

    import analytics.level_ledger as ll

    day = "2026-12-10"
    # ~5% basis >> BASIS_MAX_FRAC (2%)
    fut = pd.DataFrame({"time_ist": ["15:20", "15:25"], "close": [27300.0, 27300.0]})
    cash = pd.DataFrame({"time_ist": ["15:20", "15:25"], "close": [26000.0, 26000.0]})
    monkeypatch.setattr("analytics.structural_tape.load_futures_bars", lambda s, d: fut)
    monkeypatch.setattr(ll, "_cash_frame", lambda s, d: cash)
    basis, status = ll.day_basis_status("NIFTY", day)
    assert basis is None and status == "rejected"
    assert ll._day_basis("NIFTY", day) is None


def test_ladder_side_label_follows_current_spot():
    row = {"strike": 25800, "kind": "upper", "side": "R", "tier": "PROMOTE", "reject_count": 2,
           "status": "active", "session_date": "2026-12-03"}
    lad = build_ladder(25900.0, STEP, [row], [], today="2026-12-03")
    it = lad["items"][0]
    assert it["side"] == "S" and it["label"].startswith("S×2")
    assert build_ladder(25700.0, STEP, [row], [], today="2026-12-03")["items"][0]["side"] == "R"


def test_unchecked_days_skips_weekends_and_lists_missing_trading_days():
    from analytics.level_ledger import unchecked_days

    covered = {"2026-12-01", "2026-12-03"}
    # Wed 12-02 has no bars; Thu 12-03 is covered; today (Fri 12-04) is never listed.
    assert unchecked_days("2026-12-01", "2026-12-04", covered) == ["2026-12-02"]
    # Fri -> Mon: the weekend is not a trading day.
    assert unchecked_days("2026-12-04", "2026-12-07", {"2026-12-04"}) == []
    # include_anchor=False ignores the anchor day itself (sealed POC anchored at its close).
    assert unchecked_days("2026-12-02", "2026-12-03", set(), include_anchor=False) == []
    assert unchecked_days("2026-12-02", "2026-12-03", set()) == ["2026-12-02"]


def test_ladder_flags_items_carried_over_unseen_days():
    today = "2026-12-04"
    sr = [{"strike": 25800, "kind": "upper", "side": "R", "tier": "PROMOTE", "reject_count": 2,
           "status": "active", "session_date": "2026-12-01"}]
    pocs = [{"level_type": "VPOC", "price": 25600.0, "status": "active", "origin": "ABOVE",
             "session_date": "2026-12-03"}]
    lad = build_ladder(25700.0, STEP, sr, pocs, today=today,
                       covered_days={"2026-12-01", "2026-12-03"})
    by = {it["type"]: it for it in lad["items"]}
    assert by["SR"]["unverified"] and by["SR"]["unchecked_days"] == ["2026-12-02"]
    assert by["VPOC"]["unverified"] is False  # POC sealed 12-03 close; nothing unseen since
    # covered_days=None skips the check entirely (pure callers).
    assert "unverified" not in build_ladder(25700.0, STEP, sr, [], today=today)["items"][0]


def test_covered_session_days_needs_near_full_day(monkeypatch):
    import sqlite3

    import analytics.level_ledger as ll

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE sentinel_bars (instrument_id TEXT, timeframe TEXT, start_ts TEXT)")
    for i in range(25):
        conn.execute("INSERT INTO sentinel_bars VALUES ('NIFTY','15m',?)",
                     (f"2026-12-02T{9 + (15 + 15 * i) // 60:02d}:{(15 + 15 * i) % 60:02d}:00+05:30",))
    for i in range(5):  # partial day
        conn.execute("INSERT INTO sentinel_bars VALUES ('NIFTY','15m',?)",
                     (f"2026-12-03T09:{15 + i:02d}:00+05:30",))
    monkeypatch.setattr("sentinel.storage.db._get_read_conn", lambda: conn)
    assert ll.covered_session_days("NIFTY") == {"2026-12-02"}


def test_mitigation_bars_merge_stored_sessions_with_today(monkeypatch):
    from types import SimpleNamespace

    import analytics.strike_sr_live as live

    def stored(ts, close):
        return SimpleNamespace(start_ts=ts, open=close, high=close + 1, low=close - 1,
                               close=close, incomplete=False)

    hist = [stored(_ts(15, 0, "2026-12-02"), 100.0), stored(_ts(9, 15, "2026-12-03"), 200.0)]
    monkeypatch.setattr("sentinel.storage.db.list_recent_bars", lambda *a, **k: hist)
    today = [_bar(_ts(9, 15, "2026-12-03"), 300, 301, 299, 300.0)]  # today's bar overrides
    out = live._mitigation_bars("NIFTY", today)
    assert [(b.start_ts, b.close) for b in out] == [
        (_ts(15, 0, "2026-12-02"), 100.0), (_ts(9, 15, "2026-12-03"), 300.0),
    ]


# ── session hours: only 09:15 .. 15:30 bars can mitigate ─────────────────────

def test_in_session_window_is_0915_to_1530_exclusive():
    from analytics.level_ledger import in_session, session_bars

    assert not in_session(_ts(9, 0))      # pre-open call auction bucket
    assert not in_session(_ts(9, 14))
    assert in_session(_ts(9, 15))         # first continuous bar
    assert in_session(_ts(15, 15))        # last 15m bar
    assert not in_session(_ts(15, 30))    # post-close
    bars = [_bar(_ts(9, 0), 1, 1, 1, 1), _bar(_ts(9, 15), 1, 1, 1, 1), _bar(_ts(15, 30), 1, 1, 1, 1)]
    assert [b.start_ts for b in session_bars(bars)] == [_ts(9, 15)]


def test_pre_open_bar_never_mitigates_but_0915_bar_does():
    # Level 25850 approached from below. The 09:00 bucket wicks through and closes back.
    pre_open = _bar(_ts(9, 0, "2026-12-04"), 25820, 25870, 25815, 25830)
    assert classify_mitigation(25850.0, "BELOW", [pre_open], STEP) is None
    first = _bar(_ts(9, 15, "2026-12-04"), 25820, 25870, 25815, 25830)
    res = classify_mitigation(25850.0, "BELOW", [pre_open, first], STEP)
    assert res and res["status"] == "swept" and res["ts"].startswith("2026-12-04T09:15")
    # a post-close bucket cannot run it either
    late = _bar(_ts(15, 30, "2026-12-04"), 25900, 25960, 25890, 25950)
    assert classify_mitigation(25850.0, "BELOW", [late], STEP) is None


def test_poc_scan_skips_pre_open_bucket(store, monkeypatch):
    import analytics.level_ledger as ll

    store.seal_poc(symbol="NIFTY", level_type="VPOC", session_date="2026-12-03",
                   price=25850.0, origin="BELOW", anchor_ts="2026-12-03T15:30:00+05:30")
    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    pre = [_bar(_ts(9, 0, "2026-12-04"), 25820, 25870, 25815, 25830)]
    assert ll.apply_poc_mitigation("NIFTY", pre) == []
    assert store.list_pocs("NIFTY")[0]["status"] == "active"
    ev = ll.apply_poc_mitigation("NIFTY", pre + [_bar(_ts(9, 15, "2026-12-04"), 25820, 25870, 25815, 25830)])
    assert ev and ev[0]["status"] == "swept"
    assert store.list_pocs("NIFTY")[0]["mitigated_ts"].startswith("2026-12-04T09:15")


def test_heal_reopens_out_of_session_mitigation_and_rescans(store, monkeypatch):
    import analytics.level_ledger as ll

    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    for lt, px in (("VPOC", 25850.0), ("TPO_POC", 25900.0)):
        store.seal_poc(symbol="NIFTY", level_type=lt, session_date="2026-12-03",
                       price=px, origin="BELOW", anchor_ts="2026-12-03T15:30:00+05:30")
    rows = {r["level_type"]: r for r in store.list_pocs("NIFTY")}
    # legacy damage: VPOC swept by the 09:00 bucket; TPO_POC properly swept at 09:30
    store.mark_poc(int(rows["VPOC"]["id"]), "swept", "2026-12-04T09:00:00+05:30")
    store.mark_poc(int(rows["TPO_POC"]["id"]), "swept", "2026-12-04T09:30:00+05:30")

    healed = ll.heal_out_of_session_poc_mitigations("NIFTY")
    assert [h["type"] for h in healed] == ["VPOC"]
    now = {r["level_type"]: r for r in store.list_pocs("NIFTY")}
    assert now["VPOC"]["status"] == "active" and now["VPOC"]["mitigated_ts"] is None
    assert now["TPO_POC"]["status"] == "swept"  # session-stamped rows are untouched
    assert ll.heal_out_of_session_poc_mitigations("NIFTY") == []  # idempotent

    # the normal scan then re-decides it from session bars only: quiet session -> stays ACTIVE
    quiet = [_bar(_ts(9, 0, "2026-12-04"), 25820, 25870, 25815, 25830),
             _bar(_ts(9, 15, "2026-12-04"), 25800, 25830, 25790, 25820)]
    assert ll.apply_poc_mitigation("NIFTY", quiet) == []
    assert {r["level_type"]: r["status"] for r in store.list_pocs("NIFTY")}["VPOC"] == "active"


def test_heal_reopens_out_of_session_level_mitigation(store, monkeypatch):
    import analytics.level_ledger as ll
    import analytics.strike_sr_live as live

    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    prior, today = "2026-12-03", "2026-12-04"
    _seed_level(store, 25800, prior, ["10:00", "10:15"])
    store.mark_status("NIFTY", 25800, "upper", prior, "swept",
                      invalidate_ts=f"{today}T09:00:00+05:30")  # pre-open bucket
    # a second level properly swept at 09:30 stays terminal
    _seed_level(store, 25750, prior, ["11:00", "11:15"])
    store.mark_status("NIFTY", 25750, "upper", prior, "swept",
                      invalidate_ts=f"{today}T09:30:00+05:30")

    healed = ll.heal_out_of_session_level_mitigations("NIFTY")
    assert [(h["strike"], h["was"]) for h in healed] == [(25800.0, "swept")]
    by_strike = {float(lv["strike"]): lv for lv in store.list_mitigated_levels("NIFTY")
                 + store.list_active_levels("NIFTY", include_broken_today=False, session_date=None)}
    assert by_strike[25800.0]["status"] == "active" and by_strike[25800.0]["invalidate_ts"] is None
    assert by_strike[25750.0]["status"] == "swept"
    assert ll.heal_out_of_session_level_mitigations("NIFTY") == []  # idempotent

    # quiet session bars: _apply_breaks heals then leaves the reopened level ACTIVE
    quiet = [_bar(_ts(9, 0, today), 25790, 25815, 25785, 25795),
             _bar(_ts(9, 15, today), 25780, 25795, 25770, 25785)]
    assert live._apply_breaks("NIFTY", quiet) == 0
    assert store.list_active_levels("NIFTY", session_date=prior)[0]["strike"] == 25800.0


def test_pre_open_bar_excluded_from_detector_and_fvg_inputs():
    """evaluate_symbol_cash_sr filters 09:00 before detect_strike_sr / detect_fvgs."""
    from analytics.level_ledger import session_bars

    day = "2026-12-04"
    raw = [
        _bar(_ts(9, 0, day), 25790, 25815, 25785, 25795),
        _bar(_ts(9, 15, day), 25780, 25795, 25770, 25785),
        _bar(_ts(9, 30, day), 25785, 25800, 25775, 25790),
    ]
    kept = session_bars(raw)
    assert [b.start_ts for b in kept] == [_ts(9, 15, day), _ts(9, 30, day)]
    # the same helper the live path uses: a lone 09:00 bar must not reach the detector
    assert session_bars([_bar(_ts(9, 0, day), 1, 1, 1, 1)]) == []

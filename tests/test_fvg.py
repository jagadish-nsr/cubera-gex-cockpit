"""Hand-checkable tests: 15m FVG detection, FILLED rule, store, ladder map-only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from analytics.fvg import detect_fvgs, fill_ts
from analytics.level_ledger import build_ladder
from analytics.strike_reject_sr import OhlcBar

IST = timezone(timedelta(hours=5, minutes=30))
STEP = 50.0
DAY = "2026-12-07"


def _ts(h: int, m: int) -> datetime:
    return datetime.fromisoformat(f"{DAY}T{h:02d}:{m:02d}:00+05:30")


def _bar(h: int, m: int, o: float, hi: float, lo: float, c: float) -> OhlcBar:
    return OhlcBar(start_ts=_ts(h, m), open=o, high=hi, low=lo, close=c)


# ── detection ───────────────────────────────────────────────────────────────

def test_bull_gap_zone_is_a_high_to_c_low():
    bars = [
        _bar(10, 0, 25780, 25800, 25770, 25795),  # A: high 25800
        _bar(10, 15, 25795, 25880, 25790, 25870),  # B: impulse
        _bar(10, 30, 25860, 25880, 25860, 25875),  # C: low 25860 > A.high
    ]
    out = detect_fvgs(bars, STEP)
    assert len(out) == 1
    z = out[0]
    assert z["direction"] == "BULL"
    assert (z["zone_low"], z["zone_high"]) == (25800.0, 25860.0)
    assert z["formed_ts"] == _ts(10, 30).isoformat()
    assert z["session_date"] == DAY


def test_bear_gap_zone_is_c_high_to_a_low():
    bars = [
        _bar(11, 0, 25900, 25910, 25890, 25895),  # A: low 25890
        _bar(11, 15, 25880, 25885, 25820, 25825),  # B: impulse down
        _bar(11, 30, 25830, 25835, 25820, 25828),  # C: high 25835 < A.low 25890
    ]
    out = detect_fvgs(bars, STEP)
    assert len(out) == 1
    assert out[0]["direction"] == "BEAR"
    assert (out[0]["zone_low"], out[0]["zone_high"]) == (25835.0, 25890.0)


def test_gap_below_one_strike_is_ignored():
    bars = [
        _bar(10, 0, 25780, 25800, 25770, 25795),
        _bar(10, 15, 25795, 25840, 25790, 25835),
        _bar(10, 30, 25830, 25845, 25830, 25840),  # low 25830 → gap 30 < 50
    ]
    assert detect_fvgs(bars, STEP) == []


def test_missing_bar_is_not_a_gap():
    # A at 10:00, C at 10:45 (10:15 and 10:30 missing) — not three consecutive 15m bars
    bars = [
        _bar(10, 0, 25780, 25800, 25770, 25795),
        _bar(10, 45, 25860, 25880, 25860, 25875),
    ]
    assert detect_fvgs(bars, STEP) == []


def test_no_gap_when_ranges_overlap():
    bars = [
        _bar(10, 0, 25780, 25820, 25770, 25795),
        _bar(10, 15, 25795, 25840, 25790, 25830),
        _bar(10, 30, 25810, 25850, 25805, 25845),  # C.low 25805 < A.high 25820
    ]
    assert detect_fvgs(bars, STEP) == []


# ── FILLED rule ─────────────────────────────────────────────────────────────

def test_bull_filled_when_a_later_bar_trades_into_zone_top():
    formed = _ts(10, 30)
    later = [
        _bar(10, 45, 25870, 25880, 25862, 25872),  # low 25862 > zone high 25860 → no
        _bar(11, 0, 25872, 25874, 25858, 25860),  # low 25858 ≤ 25860 → fill
    ]
    assert fill_ts("BULL", 25800.0, 25860.0, formed, later) == _ts(11, 0).isoformat()


def test_bull_not_filled_by_bars_before_formation():
    formed = _ts(10, 30)
    earlier = [_bar(10, 15, 25850, 25855, 25790, 25800)]  # trades into zone, but before formation
    assert fill_ts("BULL", 25800.0, 25860.0, formed, earlier) is None


def test_bear_filled_when_high_reaches_zone_bottom():
    formed = _ts(11, 30)
    later = [_bar(11, 45, 25840, 25855, 25835, 25850)]  # high 25855 ≥ zone low 25835
    assert fill_ts("BEAR", 25835.0, 25890.0, formed, later) == _ts(11, 45).isoformat()


# ── store ───────────────────────────────────────────────────────────────────

@pytest.fixture
def store(tmp_path, monkeypatch):
    import data.journal.strike_sr_store as s

    monkeypatch.setattr(s, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(s, "_SCHEMA_READY", False)
    s.ensure_schema()
    return s


def test_store_upsert_is_idempotent_and_filled_state_is_kept(store):
    kw = dict(symbol="NIFTY", direction="BULL", zone_low=25800.0, zone_high=25860.0,
              session_date=DAY, formed_ts=_ts(10, 30).isoformat())
    store.upsert_fvg(**kw)
    store.upsert_fvg(**kw)  # re-detection on the next cycle
    rows = store.list_fvgs("NIFTY")
    assert len(rows) == 1 and rows[0]["status"] == "active"

    store.mark_fvg_filled(int(rows[0]["id"]), _ts(11, 0).isoformat())
    store.upsert_fvg(**kw)  # still detected in the window: must stay FILLED
    rows = store.list_fvgs("NIFTY")
    assert rows[0]["status"] == "filled"
    assert rows[0]["filled_ts"] == _ts(11, 0).isoformat()
    assert store.list_fvgs("NIFTY", statuses=("active",)) == []


def test_apply_fvgs_records_then_marks_filled(store, monkeypatch):
    import analytics.strike_sr_live as live

    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    bars = [
        _bar(10, 0, 25780, 25800, 25770, 25795),
        _bar(10, 15, 25795, 25880, 25790, 25870),
        _bar(10, 30, 25860, 25880, 25860, 25875),
    ]
    assert live._apply_fvgs("NIFTY", bars) == 0
    assert [r["status"] for r in store.list_fvgs("NIFTY")] == ["active"]

    bars += [_bar(10, 45, 25870, 25872, 25855, 25858)]  # trades into 25860 top
    assert live._apply_fvgs("NIFTY", bars) == 1
    assert store.list_fvgs("NIFTY")[0]["status"] == "filled"


# ── ladder: map-only ────────────────────────────────────────────────────────

def _fvg(status: str, lo: float, hi: float, filled_ts: str | None = None) -> dict:
    return {
        "direction": "BULL", "zone_low": lo, "zone_high": hi, "status": status,
        "session_date": DAY, "formed_ts": _ts(10, 30).isoformat(), "filled_ts": filled_ts,
    }


def test_fvg_shows_as_zone_but_never_a_next_or_chase_target():
    today = DAY
    fvgs = [_fvg("active", 25900.0, 25930.0)]  # zone just above spot
    sr = [{"strike": 25950, "kind": "upper", "side": "R", "tier": "PROMOTE", "reject_count": 2,
           "status": "active", "session_date": today}]
    lad = build_ladder(25800.0, STEP, sr, [], today=today, fvg_rows=fvgs)
    fvg_item = next(it for it in lad["items"] if it["type"] == "FVG")
    assert fvg_item["zone_low"] == 25900.0 and fvg_item["zone_high"] == 25930.0
    assert fvg_item["price"] == 25915.0
    assert lad["next_above"]["type"] == "SR"  # the zone at 25915 is closer but not a target
    assert lad["next_above"]["price"] == 25950


def test_filled_fvg_only_shows_on_the_day_it_filled():
    today = DAY
    old = _fvg("filled", 25700.0, 25720.0, filled_ts="2026-12-04T11:00:00+05:30")
    new = _fvg("filled", 25900.0, 25930.0, filled_ts=f"{today}T10:45:00+05:30")
    lad = build_ladder(25800.0, STEP, [], [], today=today, fvg_rows=[old, new])
    prices = [it["price"] for it in lad["items"] if it["type"] == "FVG"]
    assert prices == [25915.0]
    assert lad["chase"] is None

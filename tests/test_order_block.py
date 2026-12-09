"""Hand-checkable tests: 15m OB detection, FILLED rule, store, ladder map-only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from analytics.level_ledger import build_ladder
from analytics.order_block import detect_order_blocks, fill_ts
from analytics.strike_reject_sr import OhlcBar

IST = timezone(timedelta(hours=5, minutes=30))
STEP = 50.0
DAY = "2026-12-07"


def _ts(h: int, m: int) -> datetime:
    return datetime.fromisoformat(f"{DAY}T{h:02d}:{m:02d}:00+05:30")


def _bar(h: int, m: int, o: float, hi: float, lo: float, c: float) -> OhlcBar:
    return OhlcBar(start_ts=_ts(h, m), open=o, high=hi, low=lo, close=c)


def test_bull_ob_is_impulse_bar_b_range():
    bars = [
        _bar(10, 0, 25780, 25800, 25770, 25795),  # A
        _bar(10, 15, 25795, 25880, 25790, 25870),  # B impulse → OB
        _bar(10, 30, 25860, 25880, 25860, 25875),  # C forms FVG
    ]
    out = detect_order_blocks(bars, STEP)
    assert len(out) == 1
    z = out[0]
    assert z["direction"] == "BULL"
    assert (z["zone_low"], z["zone_high"]) == (25790.0, 25880.0)
    assert z["formed_ts"] == _ts(10, 30).isoformat()
    assert z["impulse_ts"] == _ts(10, 15).isoformat()
    assert (z["fvg_low"], z["fvg_high"]) == (25800.0, 25860.0)


def test_bear_ob_is_impulse_bar_b_range():
    bars = [
        _bar(11, 0, 25900, 25910, 25890, 25895),
        _bar(11, 15, 25880, 25885, 25820, 25825),
        _bar(11, 30, 25830, 25835, 25820, 25828),
    ]
    out = detect_order_blocks(bars, STEP)
    assert len(out) == 1
    assert out[0]["direction"] == "BEAR"
    assert (out[0]["zone_low"], out[0]["zone_high"]) == (25820.0, 25885.0)


def test_ob_ignored_when_fvg_below_one_strike():
    bars = [
        _bar(10, 0, 25780, 25800, 25770, 25795),
        _bar(10, 15, 25795, 25840, 25790, 25835),
        _bar(10, 30, 25830, 25845, 25830, 25840),  # gap 30 < 50
    ]
    assert detect_order_blocks(bars, STEP) == []


def test_bull_ob_filled_when_later_bar_trades_into_zone():
    formed = _ts(10, 30)
    later = [
        _bar(10, 45, 25890, 25900, 25885, 25895),  # above OB high 25880
        _bar(11, 0, 25870, 25875, 25860, 25865),  # low 25860 ≤ 25880 → fill
    ]
    assert fill_ts("BULL", 25790.0, 25880.0, formed, later) == _ts(11, 0).isoformat()


def test_bear_ob_filled_when_high_reaches_zone():
    formed = _ts(11, 30)
    later = [_bar(11, 45, 25840, 25855, 25835, 25850)]  # high ≥ zone_low 25820
    assert fill_ts("BEAR", 25820.0, 25885.0, formed, later) == _ts(11, 45).isoformat()


@pytest.fixture
def store(tmp_path, monkeypatch):
    import data.journal.strike_sr_store as s

    monkeypatch.setattr(s, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(s, "_SCHEMA_READY", False)
    s.ensure_schema()
    return s


def test_store_upsert_ob_idempotent_keeps_filled(store):
    kw = dict(
        symbol="NIFTY", direction="BULL", zone_low=25790.0, zone_high=25880.0,
        session_date=DAY, formed_ts=_ts(10, 30).isoformat(), impulse_ts=_ts(10, 15).isoformat(),
    )
    store.upsert_ob(**kw)
    store.upsert_ob(**kw)
    rows = store.list_obs("NIFTY")
    assert len(rows) == 1 and rows[0]["status"] == "active"
    store.mark_ob_filled(int(rows[0]["id"]), _ts(11, 0).isoformat())
    store.upsert_ob(**kw)
    assert store.list_obs("NIFTY")[0]["status"] == "filled"
    assert store.list_obs("NIFTY", statuses=("active",)) == []


def test_apply_obs_records_then_marks_filled(store, monkeypatch):
    import analytics.strike_sr_live as live

    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    bars = [
        _bar(10, 0, 25780, 25800, 25770, 25795),
        _bar(10, 15, 25795, 25880, 25790, 25870),
        _bar(10, 30, 25860, 25880, 25860, 25875),
    ]
    assert live._apply_obs("NIFTY", bars) == 0
    assert [r["status"] for r in store.list_obs("NIFTY")] == ["active"]
    bars += [_bar(10, 45, 25870, 25872, 25855, 25858)]
    assert live._apply_obs("NIFTY", bars) == 1
    assert store.list_obs("NIFTY")[0]["status"] == "filled"


def _ob(status: str, lo: float, hi: float, filled_ts: str | None = None) -> dict:
    return {
        "direction": "BULL", "zone_low": lo, "zone_high": hi, "status": status,
        "session_date": DAY, "formed_ts": _ts(10, 30).isoformat(), "filled_ts": filled_ts,
    }


def test_ob_shows_as_zone_but_never_next_or_chase():
    today = DAY
    obs = [_ob("active", 25900.0, 25940.0)]
    sr = [{"strike": 25950, "kind": "upper", "side": "R", "tier": "PROMOTE", "reject_count": 2,
           "status": "active", "session_date": today}]
    lad = build_ladder(25800.0, STEP, sr, [], today=today, ob_rows=obs)
    ob_item = next(it for it in lad["items"] if it["type"] == "OB")
    assert (ob_item["zone_low"], ob_item["zone_high"]) == (25900.0, 25940.0)
    assert lad["next_above"]["type"] == "SR"
    assert lad["next_above"]["price"] == 25950


def test_filled_ob_only_shows_on_fill_day():
    today = DAY
    old = _ob("filled", 25700.0, 25740.0, filled_ts="2026-12-04T11:00:00+05:30")
    new = _ob("filled", 25900.0, 25940.0, filled_ts=f"{today}T10:45:00+05:30")
    lad = build_ladder(25800.0, STEP, [], [], today=today, ob_rows=[old, new])
    prices = [it["price"] for it in lad["items"] if it["type"] == "OB"]
    assert prices == [25920.0]


def test_sr_label_tags_45m_reject_tfs():
    today = DAY
    sr = [{
        "strike": 25950, "kind": "upper", "side": "R", "tier": "PROMOTE", "reject_count": 2,
        "status": "active", "session_date": today,
        "meta": {"reject_tfs": ["45m", "45m"]},
    }]
    lad = build_ladder(25800.0, STEP, sr, [], today=today)
    assert "45m" in lad["items"][0]["label"]

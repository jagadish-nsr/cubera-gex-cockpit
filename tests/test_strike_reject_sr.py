"""Hand-checkable tests for wick-only MTF strike S/R detection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from analytics.strike_reject_sr import (
    OhlcBar,
    detect_strike_sr,
    level_broken_by_path,
    resample_ohlc,
    wick_reject_kind,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _ts(h: int, m: int, day: str = "2026-12-03") -> datetime:
    return datetime.fromisoformat(f"{day}T{h:02d}:{m:02d}:00+05:30")


def _bar(ts: datetime, o: float, h: float, l: float, c: float) -> OhlcBar:
    return OhlcBar(start_ts=ts, open=o, high=h, low=l, close=c)


def test_wick_only_upper_and_rejects_body_cross():
    # Wick to 25800, body fully below
    assert wick_reject_kind(_bar(_ts(11, 15), 25794, 25818, 25789, 25790), 25800) == "upper"
    # Body opens above strike — not a wick reject
    assert wick_reject_kind(_bar(_ts(9, 45), 25820, 25840, 25752, 25796), 25800) is None
    # Lower wick only
    assert wick_reject_kind(_bar(_ts(10, 0), 25760, 25780, 25700, 25755), 25700) == "lower"


def test_promote_two_spaced_wick_rejects_with_5m_confirm():
    """Synthetic: two upper rejects at 25800 spaced by ≥2 intervening 15m bars."""
    # Build 15m grid 09:15..15:15 with DOWN stack closes, and two wick rejects
    bars_15: list[OhlcBar] = []
    bars_5: list[OhlcBar] = []
    # Seed a falling close series for EMA DOWN
    t0 = _ts(9, 15)
    px = 25950.0
    for i in range(26):
        ts = t0 + timedelta(minutes=15 * i)
        o = px
        c = px - 8
        h, l = max(o, c) + 5, min(o, c) - 5
        # Inject rejects at 11:15 (index of 11:15 from 09:15 = 8) and 13:30 (index 17)
        if ts.hour == 11 and ts.minute == 15:
            o, h, l, c = 25794.0, 25818.0, 25789.0, 25790.0
        elif ts.hour == 13 and ts.minute == 30:
            o, h, l, c = 25748.0, 25800.0, 25730.0, 25795.0
        bars_15.append(_bar(ts, o, h, l, c))
        # three 5m bars inside each 15m
        for j in range(3):
            ts5 = ts + timedelta(minutes=5 * j)
            if (ts.hour == 11 and ts.minute == 15 and j == 1) or (
                ts.hour == 13 and ts.minute == 30 and j == 2
            ):
                bars_5.append(_bar(ts5, 25790.0, 25810.0, 25785.0, 25788.0))
            else:
                bars_5.append(_bar(ts5, o, h, l, c))
        px = c

    levels = detect_strike_sr("NIFTY", bars_5, bars_15, spot=25780.0, strike_step=50)
    hit = [lv for lv in levels if lv.strike == 25800 and lv.kind == "upper"]
    assert hit, f"expected 25800 promote, got {[lv.strike for lv in levels]}"
    assert hit[0].reject_count >= 2
    assert hit[0].tier in ("PROMOTE", "GOLD", "GOLD+")
    assert hit[0].side == "R"


def test_gold_plus_after_two_strike_pullback():
    bars_15: list[OhlcBar] = []
    bars_5: list[OhlcBar] = []
    t0 = _ts(9, 15)
    px = 25900.0
    for i in range(24):
        ts = t0 + timedelta(minutes=15 * i)
        o, c = px, px - 10
        h, l = max(o, c) + 4, min(o, c) - 4
        if ts.hour == 10 and ts.minute == 0:
            o, h, l, c = 25790.0, 25805.0, 25780.0, 25785.0  # reject #1
        elif ts.hour == 12 and ts.minute == 0:
            o, h, l, c = 25690.0, 25802.0, 25680.0, 25695.0  # reject #2 after deep pullback
        bars_15.append(_bar(ts, o, h, l, c))
        for j in range(3):
            ts5 = ts + timedelta(minutes=5 * j)
            if ts.hour == 10 and ts.minute == 0 and j == 0:
                bars_5.append(_bar(ts5, 25790.0, 25805.0, 25780.0, 25785.0))
            elif ts.hour == 12 and ts.minute == 0 and j == 0:
                bars_5.append(_bar(ts5, 25690.0, 25802.0, 25680.0, 25695.0))
            elif ts.hour == 11 and j == 0:
                # deep pullback path between rejects (≥2 steps below 25800)
                bars_5.append(_bar(ts5, 25690.0, 25700.0, 25670.0, 25680.0))
            else:
                bars_5.append(_bar(ts5, o, max(h, o), min(l, c), c))
        px = c

    levels = detect_strike_sr("NIFTY", bars_5, bars_15, spot=25700.0, strike_step=50)
    hit = [lv for lv in levels if lv.strike == 25800]
    assert hit and hit[0].tier == "GOLD+"
    assert hit[0].max_pullback_steps >= 2.0


def test_invalidation_resets_chain_before_second_reject():
    bars_15: list[OhlcBar] = []
    bars_5: list[OhlcBar] = []
    t0 = _ts(9, 15)
    px = 25900.0
    for i in range(20):
        ts = t0 + timedelta(minutes=15 * i)
        o, c = px, px - 8
        h, l = max(o, c) + 3, min(o, c) - 3
        if ts.hour == 10 and ts.minute == 0:
            o, h, l, c = 25790.0, 25805.0, 25780.0, 25785.0
        elif ts.hour == 12 and ts.minute == 0:
            o, h, l, c = 25790.0, 25805.0, 25780.0, 25785.0
        bars_15.append(_bar(ts, o, h, l, c))
        for j in range(3):
            ts5 = ts + timedelta(minutes=5 * j)
            if ts.hour == 10 and ts.minute == 0 and j == 0:
                bars_5.append(_bar(ts5, 25790.0, 25805.0, 25780.0, 25785.0))
            elif ts.hour == 11 and j == 0:
                # opposite 1-strike cross above 25800
                bars_5.append(_bar(ts5, 25840.0, 25860.0, 25830.0, 25850.0))
            elif ts.hour == 12 and ts.minute == 0 and j == 0:
                bars_5.append(_bar(ts5, 25790.0, 25805.0, 25780.0, 25785.0))
            else:
                bars_5.append(_bar(ts5, o, h, l, c))
        px = c

    levels = detect_strike_sr("NIFTY", bars_5, bars_15, spot=25780.0, strike_step=50)
    hit = [lv for lv in levels if lv.strike == 25800]
    # After void, only one reject remains in chain → no promote
    assert not hit


def test_level_broken_by_path():
    from analytics.strike_reject_sr import CountedReject, StrikeSrLevel

    lv = StrikeSrLevel(
        symbol="NIFTY",
        strike=25800.0,
        kind="upper",
        side="R",
        tier="PROMOTE",
        reject_count=2,
        rejects=[
            CountedReject(
                ts=_ts(11, 15),
                kind="upper",
                trend="DOWN",
                confirm_5m_ts=_ts(11, 20),
                ohlc=(25790, 25810, 25780, 25785),
            )
        ],
    )
    path = [_bar(_ts(12, 0), 25840, 25860, 25830, 25850)]
    assert level_broken_by_path(lv, path, strike_step=50) is True


def test_resample_ohlc_5m():
    bars = [_bar(_ts(9, 15 + i), 100 + i, 101 + i, 99 + i, 100.5 + i) for i in range(10)]
    out = resample_ohlc(bars, 5)
    assert out[0].start_ts == _ts(9, 15)
    assert out[0].open == bars[0].open
    assert out[0].close == bars[4].close


def test_fut_symbol_rejected():
    import pytest

    with pytest.raises(ValueError):
        detect_strike_sr("NIFTY-FUT", [], [])


def _bar1m(ts: datetime) -> "Bar":
    from sentinel.models import Bar

    return Bar(
        instrument_id="NIFTY",
        timeframe="1m",
        start_ts=ts,
        open=25700.0,
        high=25710.0,
        low=25690.0,
        close=25705.0,
        volume_units=100,
        volume_lots=1.0,
        buy_vol_est=60.0,
        sell_vol_est=40.0,
        delta=20.0,
        delta_ratio=0.2,
        delta_quality=1.0,
        cvd=20.0,
        vwap=25700.0,
        vwap_sigma_1=25710.0,
        vwap_sigma_2=25720.0,
        vwap_lower_1=25690.0,
        vwap_lower_2=25680.0,
        oi=0,
        delta_oi=0,
    )


def test_aggregate_bars_marks_incomplete_partial_bucket():
    """Partial HTF buckets must be incomplete so cash S/R never evaluates forming tips."""
    from sentinel.engine.aggregator import aggregate_bars

    base = datetime(2026, 12, 3, 9, 15, tzinfo=IST)
    bars_1m = [_bar1m(base + timedelta(minutes=i)) for i in range(3)]
    out = aggregate_bars(bars_1m, target_minutes=5)
    assert len(out) == 1
    assert out[0].incomplete is True

    bars_1m.extend(_bar1m(base + timedelta(minutes=i)) for i in range(3, 5))
    out2 = aggregate_bars(bars_1m, target_minutes=5)
    assert len(out2) == 1
    assert out2[0].incomplete is False


def test_store_clears_invalidate_on_repromote_and_hhmm(tmp_path, monkeypatch):
    import data.journal.strike_sr_store as store

    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(store, "_SCHEMA_READY", False)
    store.ensure_schema()
    today = datetime.now(IST).strftime("%Y-%m-%d")
    store.upsert_level(
        {
            "symbol": "NIFTY",
            "strike": 25700,
            "kind": "lower",
            "side": "S",
            "tier": "PROMOTE",
            "reject_count": 2,
            "session_date": today,
            "status": "broken",
            "invalidate_ts": f"{today}T12:30:00+05:30",
            "meta": {
                "reject_ts_iso": [f"{today}T10:00:00+05:30", f"{today}T12:00:00+05:30"],
                "reject_times_hhmm": ["10:00", "12:00"],
            },
        }
    )
    store.upsert_level(
        {
            "symbol": "NIFTY",
            "strike": 25700,
            "kind": "lower",
            "side": "S",
            "tier": "GOLD",
            "reject_count": 3,
            "session_date": today,
            "status": "active",
            "invalidate_ts": None,
            "meta": {
                "reject_ts_iso": [
                    f"{today}T10:00:00+05:30",
                    f"{today}T12:00:00+05:30",
                    f"{today}T14:00:00+05:30",
                ],
                "reject_times_hhmm": ["10:00", "12:00", "14:00"],
            },
        }
    )
    lv = store.list_active_levels("NIFTY", session_date="today", include_broken_today=False)[0]
    assert lv["status"] == "active"
    assert lv["invalidate_ts"] is None
    assert lv["reject_times"] == ["10:00", "12:00", "14:00"]
    ui = store.cockpit_payload("NIFTY", spot=25750)
    assert ui["supports"][0]["reject_times"] == ["10:00", "12:00", "14:00"]

"""Hand-checkable tests for wick-only MTF strike S/R detection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from analytics.strike_reject_sr import (
    OhlcBar,
    _dedupe_levels_prefer_15m,
    aggregate_session_bars,
    detect_strike_sr,
    level_broken_by_path,
    mitigation_after_ts,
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
    """Synthetic: two upper rejects at 25800 (gap not required; adjacent covered in test_level_ledger)."""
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


def test_fade_levels_one_strike_against_and_two_step_target():
    from analytics.strike_sr_ideas import levels_for_fade, opt_side_for_level

    r = {"strike": 25800.0, "kind": "upper", "side": "R"}
    s = {"strike": 25600.0, "kind": "lower", "side": "S"}
    assert opt_side_for_level(r) == "PE"
    assert opt_side_for_level(s) == "CE"
    rl = levels_for_fade(r, spot=25780.0, step=50)
    assert rl["spot_invalidation"] == 25850.0  # +1 strike against
    assert rl["spot_target"] == 25700.0  # −2 steps
    sl = levels_for_fade(s, spot=25620.0, step=50)
    assert sl["spot_invalidation"] == 25550.0
    assert sl["spot_target"] == 25700.0


def test_mint_idea_opens_paper_when_near(tmp_path, monkeypatch):
    import data.journal.strike_sr_store as sr_store
    import data.journal.store as journal_store
    import analytics.strike_sr_ideas as ideas

    monkeypatch.setattr(sr_store, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(sr_store, "_SCHEMA_READY", False)
    monkeypatch.setattr(journal_store, "_DB_PATH", tmp_path / "paper.db")
    journal_store.ensure_schema()
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr(ideas, "_resolve_option_ltp", lambda *a, **k: 42.0)
    monkeypatch.setattr(ideas, "_expiry_tag", lambda *a, **k: "04DEC2026")
    monkeypatch.setattr(ideas, "_now_ist", lambda: datetime.now(IST).replace(hour=11, minute=0))
    monkeypatch.setattr(
        "data.journal.store.paper_entry_block",
        lambda *a, **k: "",
    )
    ideas._AUTO_PAPER_CACHE = None
    ideas._AUTO_PAPER_CACHE_AT = 0.0
    ideas.set_auto_paper_enabled(True)

    today = datetime.now(IST).strftime("%Y-%m-%d")
    level = {
        "symbol": "NIFTY",
        "strike": 25800.0,
        "kind": "upper",
        "side": "R",
        "tier": "GOLD",
        "status": "active",
        "session_date": today,
        "reject_count": 3,
    }
    idea = ideas.mint_idea_for_level(level, spot=25790.0)
    assert idea is not None
    assert idea["opt_type"] == "PE"
    assert idea["spot_invalidation"] == 25850.0
    assert idea["max_loss_inr"] == round(42.0 * 65, 2)
    assert idea.get("paper_trade_id")
    open_rows = journal_store.list_open_trades("NIFTY")
    assert any(t.exit_by == ideas.EXIT_BY for t in open_rows)
    metrics = ideas.efficiency_metrics("NIFTY", session_date=today)
    assert metrics["open"] >= 1


def test_active_idea_freezes_entry_on_remint(tmp_path, monkeypatch):
    """Efficiency study: first fill stays frozen; later remints only refresh marks."""
    import data.journal.strike_sr_store as sr_store
    import data.journal.store as journal_store
    import analytics.strike_sr_ideas as ideas

    monkeypatch.setattr(sr_store, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(sr_store, "_SCHEMA_READY", False)
    monkeypatch.setattr(journal_store, "_DB_PATH", tmp_path / "paper.db")
    journal_store.ensure_schema()
    monkeypatch.setattr(
        "data.journal.store.paper_entry_block",
        lambda *a, **k: "",
    )
    prices = {"ltp": 40.0}
    monkeypatch.setattr(ideas, "_resolve_option_ltp", lambda *a, **k: prices["ltp"])
    monkeypatch.setattr(ideas, "_expiry_tag", lambda *a, **k: "04DEC2026")
    monkeypatch.setattr(ideas, "_now_ist", lambda: datetime.now(IST).replace(hour=11, minute=0))
    ideas._AUTO_PAPER_CACHE = None
    ideas._AUTO_PAPER_CACHE_AT = 0.0
    ideas.set_auto_paper_enabled(True)

    today = datetime.now(IST).strftime("%Y-%m-%d")
    level = {
        "symbol": "NIFTY",
        "strike": 25800.0,
        "kind": "upper",
        "side": "R",
        "tier": "GOLD",
        "status": "active",
        "session_date": today,
        "reject_count": 3,
    }
    first = ideas.mint_idea_for_level(level, spot=25790.0)
    assert first is not None
    assert first["option_entry"] == 40.0
    frozen_tgt = first["spot_target"]
    frozen_inval = first["spot_invalidation"]
    paper_id = first.get("paper_trade_id")

    prices["ltp"] = 55.0
    level["tier"] = "GOLD+"
    level["reject_count"] = 4
    second = ideas.mint_idea_for_level(level, spot=25770.0)
    assert second is not None
    assert second["option_entry"] == 40.0
    assert second["option_target"] == first["option_target"]
    assert second["spot_target"] == frozen_tgt
    assert second["spot_invalidation"] == frozen_inval
    assert second.get("paper_trade_id") == paper_id
    assert second["current_ltp"] == 55.0
    assert second["pnl_pts"] == 15.0
    assert second["tier"] == "GOLD"
    meta = second.get("meta") or {}
    assert meta.get("reject_count") == 3
    assert meta.get("tier_now") == "GOLD+"
    assert meta.get("reject_count_now") == 4


def test_upsert_idea_conflict_keeps_frozen_fill(tmp_path, monkeypatch):
    """Concurrent first-mint race: second upsert must not overwrite the fill."""
    import data.journal.strike_sr_store as sr_store

    monkeypatch.setattr(sr_store, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(sr_store, "_SCHEMA_READY", False)
    today = datetime.now(IST).strftime("%Y-%m-%d")
    base = {
        "idea_id": f"sri_{today.replace('-', '')}_NIFTY_25800_upper",
        "symbol": "NIFTY",
        "sr_strike": 25800.0,
        "kind": "upper",
        "sr_side": "R",
        "tier": "PROMOTE",
        "opt_type": "PE",
        "opt_strike": 25800.0,
        "status": "ACTIVE",
        "session_date": today,
        "spot_entry": 25790.0,
        "spot_target": 25700.0,
        "spot_invalidation": 25850.0,
        "option_entry": 40.0,
        "option_target": 60.0,
        "option_sl": 20.0,
        "max_loss_inr": 2600.0,
        "lot_size": 65,
        "meta": {"reject_count": 2},
    }
    sr_store.upsert_idea(base)
    raced = dict(base)
    raced.update({
        "tier": "GOLD",
        "option_entry": 99.0,
        "option_target": 150.0,
        "spot_target": 25600.0,
        "spot_invalidation": 25900.0,
        "current_ltp": 45.0,
        "meta": {"reject_count": 3},
    })
    sr_store.upsert_idea(raced)
    got = sr_store.get_idea(base["idea_id"])
    assert got is not None
    assert got["option_entry"] == 40.0
    assert got["spot_target"] == 25700.0
    assert got["spot_invalidation"] == 25850.0
    assert got["tier"] == "PROMOTE"
    assert got["current_ltp"] == 45.0
    assert (got.get("meta") or {}).get("reject_count") == 3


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


def _ideas_env(tmp_path, monkeypatch, *, hh=13, mm=0, ltp=1000.0):
    import data.journal.strike_sr_store as sr_store
    import data.journal.store as journal_store
    import analytics.strike_sr_ideas as ideas

    monkeypatch.setattr(sr_store, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(sr_store, "_SCHEMA_READY", False)
    monkeypatch.setattr(journal_store, "_DB_PATH", tmp_path / "paper.db")
    journal_store.ensure_schema()
    monkeypatch.setattr("data.journal.store.paper_entry_block", lambda *a, **k: "")
    prices = {"ltp": ltp}
    monkeypatch.setattr(ideas, "_resolve_option_ltp", lambda *a, **k: prices["ltp"])
    monkeypatch.setattr(ideas, "_expiry_tag", lambda *a, **k: "30DEC2026")
    monkeypatch.setattr(ideas, "_now_ist", lambda: datetime.now(IST).replace(hour=hh, minute=mm))
    ideas._AUTO_PAPER_CACHE = None
    ideas._AUTO_PAPER_CACHE_AT = 0.0
    ideas.set_auto_paper_enabled(False)
    return ideas, sr_store, prices


def _bn_level(strike, kind, tier="PROMOTE"):
    return {
        "symbol": "BANKNIFTY",
        "strike": strike,
        "kind": kind,
        "side": "R" if kind == "upper" else "S",
        "tier": tier,
        "status": "active",
        "session_date": datetime.now(IST).strftime("%Y-%m-%d"),
        "reject_count": 2,
    }


def test_no_new_idea_inside_mint_cutoff(tmp_path, monkeypatch):
    """7-Dec: BN 64100 R minted at 15:30:00 and was left ACTIVE overnight."""
    ideas, _, _ = _ideas_env(tmp_path, monkeypatch, hh=15, mm=25)
    assert ideas.mint_block_reason("BANKNIFTY", 64100.0, "PE") == "after_mint_cutoff"
    assert ideas.mint_idea_for_level(_bn_level(64100.0, "upper"), spot=64090.0) is None
    ideas2, _, _ = _ideas_env(tmp_path, monkeypatch, hh=15, mm=24)
    assert ideas2.mint_block_reason("BANKNIFTY", 64100.0, "PE") is None


def test_no_opposite_idea_inside_one_strike_box(tmp_path, monkeypatch):
    """7-Dec 13:00 BN: 63800 S CE and 63900 R PE with spot 63825 = a long strangle."""
    ideas, _, _ = _ideas_env(tmp_path, monkeypatch)
    first = ideas.mint_idea_for_level(_bn_level(63800.0, "lower", "GOLD+"), spot=63825.0)
    assert first is not None and first["opt_type"] == "CE"
    assert ideas.mint_idea_for_level(_bn_level(63900.0, "upper"), spot=63825.0) is None
    assert ideas.mint_block_reason("BANKNIFTY", 63900.0, "PE") == "opposite_idea_in_box"
    # Two strikes away is a separate level, not the same box.
    assert ideas.mint_block_reason("BANKNIFTY", 64000.0, "PE") is None


def test_spot_leg_target_books_seen_premium_not_option_target(tmp_path, monkeypatch):
    """Spot reaches its 2-strike target while the CE is below 1.5x entry: book the LTP."""
    ideas, sr_store, prices = _ideas_env(tmp_path, monkeypatch, ltp=100.0)
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr("sentinel.storage.db.list_recent_bars", lambda *a, **k: [])
    idea = ideas.mint_idea_for_level(_bn_level(63800.0, "lower"), spot=63810.0)
    assert idea["option_target"] == 150.0 and idea["spot_target"] == 64000.0
    prices["ltp"] = 132.0
    events = ideas.evaluate_ideas_lifecycle("BANKNIFTY", spot=64005.0)
    assert events == [{
        "idea_id": idea["idea_id"],
        "status": "TARGET_HIT",
        "exit_price": 132.0,
        "target_leg": "spot",
        "exit_basis": "observed",
    }]
    closed = sr_store.get_idea(idea["idea_id"])
    assert closed["exit_price"] == 132.0
    assert closed["meta"]["exit_basis"] == "observed"
    assert closed["meta"]["target_leg"] == "spot"


def test_missed_premium_keeps_last_real_mark_for_spot_leg_fill(tmp_path, monkeypatch):
    """Two passes with no option price must not reset the mark to the entry premium."""
    ideas, sr_store, prices = _ideas_env(tmp_path, monkeypatch, ltp=100.0)
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr("sentinel.storage.db.list_recent_bars", lambda *a, **k: [])
    idea = ideas.mint_idea_for_level(_bn_level(63800.0, "lower"), spot=63810.0)
    prices["ltp"] = 120.0
    assert ideas.evaluate_ideas_lifecycle("BANKNIFTY", spot=63900.0) == []
    prices["ltp"] = None
    assert ideas.evaluate_ideas_lifecycle("BANKNIFTY", spot=63910.0) == []
    assert ideas.evaluate_ideas_lifecycle("BANKNIFTY", spot=63920.0) == []
    row = sr_store.get_idea(idea["idea_id"])
    assert row["current_ltp"] == 120.0 and row["pnl_pts"] == 20.0
    assert row["current_spot"] == 63920.0
    events = ideas.evaluate_ideas_lifecycle("BANKNIFTY", spot=64005.0)
    assert events[0]["exit_price"] == 120.0 and events[0]["target_leg"] == "spot"


def _late_attach_idea(tmp_path, monkeypatch, *, hh):
    import data.journal.store as journal_store

    ideas, sr_store, prices = _ideas_env(tmp_path, monkeypatch, hh=13, ltp=100.0)
    idea = ideas.mint_idea_for_level(_bn_level(63800.0, "lower"), spot=63810.0)
    assert idea and not idea.get("paper_trade_id")  # auto paper was off at mint
    ideas.set_auto_paper_enabled(True)
    monkeypatch.setattr(ideas, "_now_ist", lambda: datetime.now(IST).replace(hour=hh, minute=26 if hh == 15 else 0))
    prices["ltp"] = 130.0
    ideas.mint_idea_for_level(_bn_level(63800.0, "lower"), spot=63840.0)
    return idea, [t for t in journal_store.list_open_trades("BANKNIFTY") if t.exit_by == ideas.EXIT_BY]


def test_late_paper_attach_fills_at_the_current_premium(tmp_path, monkeypatch):
    _, trades = _late_attach_idea(tmp_path, monkeypatch, hh=14)
    assert len(trades) == 1
    assert trades[0].legs[0]["ltp"] == 130.0  # not the 100.0 minted at 13:00
    assert trades[0].entry_spot == 63840.0


def test_late_paper_attach_refused_inside_mint_cutoff(tmp_path, monkeypatch):
    idea, trades = _late_attach_idea(tmp_path, monkeypatch, hh=15)
    assert trades == []


def test_spot_inval_prefers_last_mark_over_assumed_sl(tmp_path, monkeypatch):
    """No live LTP at invalidation: book the prior mark, not the stop level."""
    ideas, sr_store, prices = _ideas_env(tmp_path, monkeypatch, hh=13, mm=0, ltp=100.0)
    # Store created_ts must match the ideas clock — wall-clock evening runs would
    # mint "now" and then skip a 13:05 bar as before the idea.
    monkeypatch.setattr(sr_store, "_now_ist", lambda: datetime.now(IST).replace(hour=13, minute=0))
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    idea = ideas.mint_idea_for_level(_bn_level(64000.0, "upper"), spot=63990.0)
    assert idea["opt_type"] == "PE" and idea["spot_invalidation"] == 64100.0
    prices["ltp"] = 88.0
    assert ideas.evaluate_ideas_lifecycle("BANKNIFTY", spot=63950.0) == []
    assert sr_store.get_idea(idea["idea_id"])["current_ltp"] == 88.0
    prices["ltp"] = None
    # 5m close above the 1-strike-against level after mint (same calendar day as the idea)
    day = idea["session_date"]
    bars = [_bar(_ts(13, 5, day), 64050, 64120, 64040, 64110)]
    monkeypatch.setattr("sentinel.storage.db.list_recent_bars", lambda *a, **k: bars)
    events = ideas.evaluate_ideas_lifecycle("BANKNIFTY", spot=64120.0)
    assert events == [{
        "idea_id": idea["idea_id"],
        "status": "INVALIDATED",
        "exit_price": 88.0,
        "exit_basis": "last_mark",
    }]
    closed = sr_store.get_idea(idea["idea_id"])
    assert closed["exit_price"] == 88.0
    assert closed["meta"]["exit_basis"] == "last_mark"
    assert closed["exit_price"] != closed["option_sl"]


# ── 45m aggregation + dual-TF rejects ───────────────────────────────────────

def test_mitigation_after_ts_skips_45m_bucket_interior():
    """45m reject ts is bucket open; mitigation must start after the last 15m child."""
    t = _ts(11, 30)
    assert mitigation_after_ts(t, "15m") == t
    assert mitigation_after_ts(t, "45m") == _ts(12, 0)


def test_aggregate_session_45m_from_complete_15m_buckets():
    """09:15+09:30+09:45 → one 45m at 09:15; incomplete tip dropped."""
    bars = [
        _bar(_ts(9, 15), 100, 110, 95, 105),
        _bar(_ts(9, 30), 105, 120, 100, 115),
        _bar(_ts(9, 45), 115, 118, 112, 116),
        _bar(_ts(10, 0), 116, 117, 114, 115),  # incomplete 10:00 bucket alone
        _bar(_ts(10, 15), 115, 116, 113, 114),
    ]
    out = aggregate_session_bars(bars, 45)
    assert len(out) == 1
    b = out[0]
    assert b.start_ts == _ts(9, 15)
    assert (b.open, b.high, b.low, b.close) == (100.0, 120.0, 95.0, 116.0)


def test_dedupe_levels_keeps_15m_when_both_tfs_promoted():
    from analytics.strike_reject_sr import CountedReject, StrikeSrLevel

    def _lv(tf: str) -> StrikeSrLevel:
        r = CountedReject(
            ts=_ts(10, 0), kind="upper", trend="DOWN", confirm_5m_ts=_ts(10, 0),
            ohlc=(1, 2, 3, 4), timeframe=tf,
        )
        r2 = CountedReject(
            ts=_ts(11, 0), kind="upper", trend="DOWN", confirm_5m_ts=_ts(11, 0),
            ohlc=(1, 2, 3, 4), timeframe=tf,
        )
        return StrikeSrLevel(
            symbol="NIFTY", strike=25800.0, kind="upper", side="R", tier="PROMOTE",
            reject_count=2, rejects=[r, r2], session_date="2026-12-03",
        )

    kept = _dedupe_levels_prefer_15m([_lv("15m"), _lv("45m")])
    assert len(kept) == 1
    assert all(r.timeframe == "15m" for r in kept[0].rejects)


def _session_grid_below_void(n: int = 26, *, start: float = 25770.0) -> tuple[list[OhlcBar], list[OhlcBar]]:
    """Slow fall under 25850 so a 25800 upper chain is not voided between rejects."""
    bars_15: list[OhlcBar] = []
    bars_5: list[OhlcBar] = []
    t0 = _ts(9, 15)
    px = start
    for i in range(n):
        ts = t0 + timedelta(minutes=15 * i)
        o, c = px, px - 2
        # Cap path highs strictly below strike+step (25850) except when tests patch rejects.
        h, l = min(max(o, c) + 3, 25840.0), min(o, c) - 5
        bars_15.append(_bar(ts, o, h, l, c))
        for j in range(3):
            bars_5.append(_bar(ts + timedelta(minutes=5 * j), o, h, l, c))
        px = c
    return bars_15, bars_5


def _patch_15(bars_15: list[OhlcBar], h: int, m: int, o: float, hi: float, lo: float, c: float) -> None:
    for i, b in enumerate(bars_15):
        if b.start_ts.hour == h and b.start_ts.minute == m:
            bars_15[i] = _bar(b.start_ts, o, hi, lo, c)
            return
    raise AssertionError(f"no 15m bar at {h:02d}:{m:02d}")


def test_45m_standalone_pops_without_15m_child_wick():
    """45m aggregate can wick a strike even when no child 15m is wick-only (Sensex 12:15 case).

    Two such 45m buckets → PROMOTE on the 45m path alone. No 5m/15m confirm required.
    """
    bars_15, bars_5 = _session_grid_below_void(26)
    # 45m @ 10:00: high comes from 10:15 body that closes above 25800 (not a 15m wick).
    _patch_15(bars_15, 10, 0, 25770, 25785, 25760, 25775)
    _patch_15(bars_15, 10, 15, 25775, 25818, 25770, 25810)  # body through 25800
    _patch_15(bars_15, 10, 30, 25805, 25812, 25790, 25795)  # close back below → 45m body below
    # 45m @ 13:00: same pattern
    _patch_15(bars_15, 13, 0, 25740, 25755, 25730, 25745)
    _patch_15(bars_15, 13, 15, 25745, 25810, 25735, 25805)  # body through
    _patch_15(bars_15, 13, 30, 25800, 25805, 25750, 25755)

    # Sanity: no child 15m is an upper wick at 25800
    from analytics.strike_reject_sr import wick_reject_kind
    assert all(wick_reject_kind(b, 25800) != "upper" for b in bars_15)

    levels = detect_strike_sr("NIFTY", bars_5, bars_15, spot=25760.0, strike_step=50)
    hit = [lv for lv in levels if lv.strike == 25800 and lv.kind == "upper"]
    assert hit, (
        "expected 45m-only promote, got "
        f"{[(lv.strike, [r.timeframe for r in lv.rejects]) for lv in levels]}"
    )
    assert hit[0].reject_count >= 2
    assert all(r.timeframe == "45m" for r in hit[0].rejects)
    assert "tfs=45m" in hit[0].notes


def test_mixed_15m_and_45m_rejects_do_not_form_one_chain():
    """One 15m + one 45m at the same strike must not PROMOTE (chains are same-TF only)."""
    bars_15, bars_5 = _session_grid_below_void(26)
    # Single 15m reject with 5m confirm at 10:00.
    # 10:30 closes above 25800 so the 10:00 45m bucket body crosses (no 45m there).
    _patch_15(bars_15, 10, 0, 25790, 25818, 25780, 25788)
    _patch_15(bars_15, 10, 15, 25788, 25795, 25780, 25790)
    _patch_15(bars_15, 10, 30, 25790, 25820, 25785, 25810)
    for i, b in enumerate(bars_5):
        if b.start_ts == _ts(10, 5):
            bars_5[i] = _bar(b.start_ts, 25790, 25810, 25785, 25788)
            break
    # Single later 45m standalone — alone not enough; must not combine with the 15m.
    _patch_15(bars_15, 13, 0, 25740, 25755, 25730, 25745)
    _patch_15(bars_15, 13, 15, 25745, 25810, 25735, 25805)
    _patch_15(bars_15, 13, 30, 25800, 25805, 25750, 25755)

    levels = detect_strike_sr("NIFTY", bars_5, bars_15, spot=25760.0, strike_step=50)
    hit = [lv for lv in levels if lv.strike == 25800 and lv.kind == "upper"]
    assert hit == [], f"mixed TF must not promote, got {hit}"


def test_45m_level_dropped_when_15m_already_promoted_same_strike():
    """Two 15m and two 45m at the same strike → keep the 15m recommendation only."""
    bars_15, bars_5 = _session_grid_below_void(26)
    # Two 15m rejects with 5m confirms
    _patch_15(bars_15, 10, 0, 25790, 25818, 25780, 25788)
    _patch_15(bars_15, 11, 0, 25770, 25810, 25760, 25775)
    for i, b in enumerate(bars_5):
        if b.start_ts in (_ts(10, 5), _ts(11, 5)):
            bars_5[i] = _bar(b.start_ts, 25780, 25808, 25775, 25782)
    # Two 45m standalones (10:00 bucket already has wick via 10:00 patch; add 13:00)
    _patch_15(bars_15, 10, 15, 25775, 25805, 25770, 25802)  # body through → 45m wick
    _patch_15(bars_15, 10, 30, 25800, 25805, 25785, 25790)
    _patch_15(bars_15, 13, 0, 25740, 25755, 25730, 25745)
    _patch_15(bars_15, 13, 15, 25745, 25810, 25735, 25805)
    _patch_15(bars_15, 13, 30, 25800, 25805, 25750, 25755)

    levels = detect_strike_sr("NIFTY", bars_5, bars_15, spot=25760.0, strike_step=50)
    hit = [lv for lv in levels if lv.strike == 25800 and lv.kind == "upper"]
    assert len(hit) == 1
    assert all(r.timeframe == "15m" for r in hit[0].rejects)


def test_include_45m_false_skips_htf_path():
    bars_15, bars_5 = _session_grid_below_void(26)
    _patch_15(bars_15, 10, 0, 25770, 25785, 25760, 25775)
    _patch_15(bars_15, 10, 15, 25775, 25818, 25770, 25810)
    _patch_15(bars_15, 10, 30, 25805, 25812, 25790, 25795)
    _patch_15(bars_15, 13, 0, 25740, 25755, 25730, 25745)
    _patch_15(bars_15, 13, 15, 25745, 25810, 25735, 25805)
    _patch_15(bars_15, 13, 30, 25800, 25805, 25750, 25755)
    levels = detect_strike_sr(
        "NIFTY", bars_5, bars_15, spot=25760.0, strike_step=50, include_45m=False,
    )
    assert not any(lv.strike == 25800 for lv in levels)

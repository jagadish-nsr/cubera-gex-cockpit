"""Hand-checkable tests for 5-minute Footprint Candles, persistence, raw replay, and API."""

from __future__ import annotations

import asyncio
import csv
import json

from tests.test_web_server_endpoints import asgi_request


def test_footprint_aggressor_dedup_poc_cvd_and_imbalances(tmp_path, monkeypatch):
    import app.footprint as fp

    monkeypatch.setattr(fp, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(fp, "_SCHEMA_READY", False)
    fp._BARS.clear()
    fp._LAST_VOL.clear()
    fp._LAST_LTP.clear()
    fp._LAST_DIR.clear()
    fp._LAST_FLUSH.clear()

    # Bar 1: 10:15 IST (epoch multiple of 300) -> 1700023500
    t0 = 1700023500.0
    # Tick 1: first tick uses ltq=130 (2 NIFTY lots), cumulative volume=130, ltp=25460 <= bid -> Bid vol
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25460.0, ltq=130, volume=130, bid=25460.0, ask=25460.5, epoch=t0 + 5,
    )
    # Duplicate quote with SAME cumulative volume=130 -> must NOT double count
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25460.0, ltq=130, volume=130, bid=25460.0, ask=25460.5, epoch=t0 + 6,
    )
    # Tick 2: volume jumps +325 (5 lots) at 25465 >= ask -> Ask vol -> 325 >= 3 * 130? (325 < 390)
    # Let's make Ask vol at 25465 = 650 (10 lots) -> 650 >= 3 * 130 (390) and >= 3 * 65 (195) -> Buy Imb!
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25465.0, ltq=650, volume=780, bid=25464.5, ask=25465.0, epoch=t0 + 20,
    )

    # Bar 2: 5m later -> rollover persists Bar 1 and starts Bar 2
    t1 = t0 + 300.0
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25470.0, ltq=195, volume=975, bid=25469.5, ask=25470.0, epoch=t1 + 10,
    )
    fp.flush_footprint("NIFTY-FUT")

    # Clear memory to verify SQLite WAL persistence (EXTERNAL serve parity)
    fp._BARS.clear()
    payload = fp.get_footprint_payload("NIFTY", instrument="FUT", bin_pts=5.0, n_bars=10, day=fp._ist_dt(t0).strftime("%Y-%m-%d"))
    assert payload["source"] == "sqlite_wal"
    assert len(payload["bars"]) == 2
    b1, b2 = payload["bars"]
    assert b1["cells"]["25460"] == [130, 0]
    assert b1["cells"]["25465"] == [0, 650]
    assert b1["bar_poc"] == 25465.0
    assert b1["delta"] == 520
    assert b1["tot_vol"] == 780
    assert b1["cvd"] == 520
    assert 25465.0 in b1["buy_imbalances"]
    assert b2["delta"] == 195
    assert b2["cvd"] == 715


def test_footprint_raw_csv_replay_and_endpoint(tmp_path, monkeypatch):
    import app.footprint as fp

    monkeypatch.setattr(fp, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(fp, "_RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(fp, "_SCHEMA_READY", False)
    fp._BARS.clear()

    raw_dir = tmp_path / "raw" / "BANKNIFTY"
    raw_dir.mkdir(parents=True)
    day = "2026-12-11"
    t0 = 1700023500
    with open(raw_dir / f"{day}.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["epoch", "time_ist", "symbol", "roll", "ltp", "ltq", "volume", "bid", "ask"])
        w.writeheader()
        w.writerow({"epoch": t0 + 1, "time_ist": "10:15:01", "symbol": "BANKNIFTY", "roll": "near", "ltp": 54180.0, "ltq": 60, "volume": 60, "bid": 54179.0, "ask": 54180.0})
        w.writerow({"epoch": t0 + 5, "time_ist": "10:15:05", "symbol": "BANKNIFTY", "roll": "near", "ltp": 54182.0, "ltq": 90, "volume": 150, "bid": 54182.0, "ask": 54183.0})
        # Next-month roll must be ignored so near & next don't mix
        w.writerow({"epoch": t0 + 6, "time_ist": "10:15:06", "symbol": "BANKNIFTY", "roll": "next", "ltp": 54500.0, "ltq": 300, "volume": 300, "bid": 54499.0, "ask": 54500.0})

    bars = fp.hydrate_from_big_money_raw("BANKNIFTY", day, bin_pts=20.0)
    assert len(bars) == 1
    assert bars[0]["tot_vol"] == 150
    assert bars[0]["cells"]["54180"] == [90, 60]  # 60 at ask, 90 at bid -> delta = -30
    assert bars[0]["delta"] == -30

    status, _, body = asyncio.run(asgi_request("GET", f"/api/footprint-5m?symbol=BANKNIFTY&instrument=FUT&day={day}"))
    assert status == 200
    data = json.loads(body.decode("utf-8"))
    assert data["symbol"] == "BANKNIFTY"
    assert data["lot_size"] == 30
    assert data["bin_pts"] == 20.0
    assert data["source"] == "raw_csv_replay"
    assert data["is_live"] is False
    assert len(data["bars"]) == 1


def test_footprint_live_and_stale_flags(tmp_path, monkeypatch):
    import time
    from datetime import datetime
    import app.footprint as fp

    monkeypatch.setattr(fp, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(fp, "_SCHEMA_READY", False)
    fp._BARS.clear()
    fp._LAST_VOL.clear()
    fp._LAST_LTP.clear()
    fp._LAST_DIR.clear()
    fp._LAST_FLUSH.clear()
    fp._LAST_TICK_EP.clear()

    today = datetime.now(fp.IST).strftime("%Y-%m-%d")
    now = time.time()
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25460.0, ltq=65, volume=65, bid=25459.5, ask=25460.0, epoch=now - 2.0,
    )
    tip_live = fp.latest_footprint_tip("NIFTY", "FUT", bin_pts=5.0)
    assert tip_live is not None and tip_live["is_live"] is True
    assert tip_live["session_date"] == today and tip_live["prefill"] is False
    assert fp.get_footprint_payload("NIFTY", instrument="FUT", day=today)["is_live"] is True

    # Age the last tick epoch past 30s -> must mark is_live=False (stale)
    fp._LAST_TICK_EP[("NIFTY-FUT", today, 5.0)] = now - 60.0
    tip_stale = fp.latest_footprint_tip("NIFTY", "FUT", bin_pts=5.0)
    assert tip_stale is not None and tip_stale["is_live"] is False and tip_stale["age_s"] >= 59
    assert fp.get_footprint_payload("NIFTY", instrument="FUT", day=today)["is_live"] is False


def test_footprint_last_session_prefill_and_tip_stays_today(tmp_path, monkeypatch):
    """Cold start paints yesterday from WAL; tips remain today-only (no session mix on server)."""
    from datetime import datetime, timedelta
    import app.footprint as fp

    monkeypatch.setattr(fp, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(fp, "_RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(fp, "_SCHEMA_READY", False)
    fp._BARS.clear()
    fp._LAST_VOL.clear()
    fp._LAST_LTP.clear()
    fp._LAST_DIR.clear()
    fp._LAST_FLUSH.clear()
    fp._LAST_TICK_EP.clear()

    today = datetime.now(fp.IST).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    # Seed yesterday bars via record + force session_date by writing through flush path
    # Use a fixed epoch that falls on yesterday IST.
    y_dt = datetime.fromisoformat(yesterday).replace(hour=10, minute=15, tzinfo=fp.IST)
    t0 = y_dt.timestamp()
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25460.0, ltq=65, volume=65, bid=25459.5, ask=25460.0, epoch=t0 + 5,
    )
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25465.0, ltq=130, volume=195, bid=25464.5, ask=25465.0, epoch=t0 + 20,
    )
    fp.flush_footprint("NIFTY-FUT")
    # Clear memory so HTTP path must use WAL / last-session fallback
    fp._BARS.clear()
    fp._LAST_TICK_EP.clear()

    payload = fp.get_footprint_payload("NIFTY", instrument="FUT", bin_pts=5.0, n_bars=10)
    assert payload["prefill"] is True
    assert payload["is_live"] is False
    assert payload["session_date"] == yesterday
    assert payload["source"] == "sqlite_wal"
    assert len(payload["bars"]) >= 1

    # Explicit day=today with empty today must NOT silently return yesterday when day is forced
    empty_today = fp.get_footprint_payload(
        "NIFTY", instrument="FUT", bin_pts=5.0, n_bars=10, day=today.isoformat(),
    )
    assert empty_today["session_date"] == today.isoformat()
    assert empty_today["bars"] == []
    assert empty_today["prefill"] is False

    # Tips never broadcast last-session prefill
    tip = fp.latest_footprint_tip("NIFTY", "FUT", bin_pts=5.0)
    assert tip is None

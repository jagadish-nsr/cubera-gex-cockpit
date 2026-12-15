"""Hand-checkable tests for heatmap/footprint insights + persisted levels."""

from __future__ import annotations

import asyncio
import json

from tests.test_web_server_endpoints import asgi_request


def _seed_tape(tmp_path, monkeypatch, day: str = "2026-12-14"):
    import app.footprint as fp
    import app.orderbook_tape as ob
    import app.orderflow_insights as ofi

    db = tmp_path / "orderflow_tape.db"
    monkeypatch.setattr(fp, "_DB_PATH", db)
    monkeypatch.setattr(ob, "_DB_PATH", db)
    monkeypatch.setattr(ofi, "_DB_PATH", db)
    monkeypatch.setattr(fp, "_SCHEMA_READY", False)
    monkeypatch.setattr(ob, "_SCHEMA_READY", False)
    monkeypatch.setattr(ofi, "_SCHEMA_READY", False)
    fp._BARS.clear()
    fp._LAST_VOL.clear()
    fp._LAST_LTP.clear()
    fp._LAST_DIR.clear()
    fp._LAST_FLUSH.clear()
    ob._RINGS.clear()
    ob._LAST_SLICE_TS.clear()
    ob._PENDING_PRINTS.clear()
    ob._PENDING_DB_ROWS.clear()
    ob._LATEST_DOM.clear()
    return fp, ob, ofi, day


def test_insights_detect_imbalance_stack_poc_and_bid_stack(tmp_path, monkeypatch):
    fp, ob, ofi, day = _seed_tape(tmp_path, monkeypatch)

    # Two footprint bars with the same buy imbalance at 25900 (Ask@25900 >= 3 * Bid@25895)
    # Bar epoch: use fixed IST-aligned multiples of 300.
    t0 = 1765683900.0  # arbitrary 5m boundary
    # Bid vol at 25895 = 65 (1 lot), Ask vol at 25900 = 390 (6 lots) → buy imb @ 25900
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25895.0, ltq=65, volume=65, bid=25895.0, ask=25895.5, epoch=t0 + 5,
    )
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25900.0, ltq=390, volume=455, bid=25899.5, ask=25900.0, epoch=t0 + 20,
    )
    t1 = t0 + 300.0
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25895.0, ltq=65, volume=520, bid=25895.0, ask=25895.5, epoch=t1 + 5,
    )
    fp.record_footprint_tick(
        "NIFTY-FUT", "NIFTY",
        ltp=25900.0, ltq=390, volume=910, bid=25899.5, ask=25900.0, epoch=t1 + 20,
    )
    # Force session_date on persist via finalize flush
    fp.flush_footprint("NIFTY-FUT")

    # Patch session_date on written bars if wall-clock day differs from fixture day
    # Re-read and recompute with explicit day from bar timestamps.
    from datetime import datetime, timezone, timedelta
    IST = timezone(timedelta(hours=5, minutes=30))
    day = datetime.fromtimestamp(t0, IST).strftime("%Y-%m-%d")

    # Depth: persistent bid stack at 25890 across enough slices
    for i in range(20):
        ob.record_depth_tick(
            "NIFTY-FUT", "NIFTY",
            bids=[{"px": 25890.0, "qty": 500, "orders": 3}, {"px": 25889.5, "qty": 100, "orders": 1}],
            asks=[{"px": 25891.0, "qty": 80, "orders": 1}],
            ltp=25890.5,
            tot_buy_qty=2000,
            tot_sell_qty=400,
            depth_levels=5,
            epoch=t0 + 60 + i,
            persist=True,
        )
    ob.flush_pending()

    # Lower thresholds for the small synthetic tape
    monkeypatch.setattr(ofi, "_MIN_DEPTH_SLICES", 5)
    monkeypatch.setattr(ofi, "_MIN_FP_BARS", 2)
    monkeypatch.setattr(ofi, "_STACK_HIT_FRAC", 0.3)
    monkeypatch.setattr(ofi, "_IMB_BAR_HITS", 2)

    payload = ofi.compute_and_persist_insights("NIFTY", day=day, persist=True)
    types = {i["insight_type"] for i in payload["insights"]}
    levels = set(payload["levels"])

    assert "FP_BUY_IMBALANCE_STACK" in types
    assert 25900.0 in levels
    assert "FP_SESSION_POC" in types
    assert "HM_BID_STACK" in types
    assert 25890.0 in levels

    buy_stack = next(i for i in payload["insights"] if i["insight_type"] == "FP_BUY_IMBALANCE_STACK")
    assert buy_stack["time_first"]
    assert buy_stack["time_last"]
    assert buy_stack["time_ist"]

    # Recent-first by last occurrence
    times = [
        i.get("occurred_at") or i.get("time_last") or i.get("time_ist") or ""
        for i in payload["insights"]
    ]
    assert times == sorted(times, reverse=True)
    assert all(i.get("occurred_at") for i in payload["insights"])

    # Persistence round-trip
    stored = ofi._read_persisted("NIFTY", day, "NIFTY-FUT")
    assert any(r["insight_type"] == "FP_BUY_IMBALANCE_STACK" and r["level"] == 25900.0 for r in stored)
    assert all("level" in r and r["level"] is not None for r in stored)
    assert all(r.get("time_ist") or r.get("time_last") for r in stored)
    assert payload["coverage"]["footprint_bars"] >= 2
    assert payload["coverage"]["depth_slices"] >= 10


def test_insights_api_all_three_symbols(tmp_path, monkeypatch):
    fp, ob, ofi, _ = _seed_tape(tmp_path, monkeypatch)
    monkeypatch.setattr(ofi, "_MIN_DEPTH_SLICES", 1)
    monkeypatch.setattr(ofi, "_MIN_FP_BARS", 1)
    monkeypatch.setattr(ofi, "_STACK_HIT_FRAC", 0.05)
    monkeypatch.setattr(ofi, "_IMB_BAR_HITS", 1)

    t0 = 1765683900.0
    day = __import__("datetime").datetime.fromtimestamp(
        t0, __import__("datetime").timezone(__import__("datetime").timedelta(hours=5, minutes=30))
    ).strftime("%Y-%m-%d")

    for sym, ikey, lot, px in (
        ("NIFTY", "NIFTY-FUT", 65, 25900.0),
        ("BANKNIFTY", "BANKNIFTY-FUT", 30, 59000.0),
        ("SENSEX", "SENSEX-FUT", 20, 84500.0),
    ):
        fp.record_footprint_tick(
            ikey, sym,
            ltp=px, ltq=lot * 4, volume=lot * 4, bid=px - 0.5, ask=px, epoch=t0 + 10,
        )
        fp.flush_footprint(ikey)
        for i in range(15):
            ob.record_depth_tick(
                ikey, sym,
                bids=[{"px": px - 1.0, "qty": lot * 10, "orders": 2}],
                asks=[{"px": px + 1.0, "qty": lot * 2, "orders": 1}],
                ltp=px,
                tot_buy_qty=lot * 20,
                tot_sell_qty=lot * 5,
                epoch=t0 + 30 + i,
                persist=True,
            )
        ob.flush_pending()

    status, _, body = asyncio.run(
        asgi_request("GET", f"/api/orderflow-insights?all_symbols=1&day={day}&refresh=1")
    )
    assert status == 200
    data = json.loads(body.decode("utf-8"))
    assert set(data["symbols"]) == {"NIFTY", "BANKNIFTY", "SENSEX"}
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        assert sym in data["by_symbol"]
        pack = data["by_symbol"][sym]
        assert pack["instrument_key"].endswith("-FUT")
        assert isinstance(pack["levels"], list)

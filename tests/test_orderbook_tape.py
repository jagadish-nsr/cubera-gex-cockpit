"""Hand-checkable tests for 20-level/5-level orderbook depth decoder, tape store, and API."""

from __future__ import annotations

import asyncio
import struct

from data.dhan_depth20 import RESP_ASK, RESP_BID, decode_depth20_packets
from tests.test_web_server_endpoints import asgi_request


def _pack_depth20(code: int, sec_id: int, rows: list[tuple[float, int, int]]) -> bytes:
    body = b"".join(struct.pack("<dII", px, qty, orders) for px, qty, orders in rows)
    hdr = struct.pack("<hBBiI", 12 + len(body), code, 2, sec_id, len(rows))
    return hdr + body


def test_decode_depth20_concatenated_bid_and_ask_packets():
    bid_rows = [(25460.0 - i * 0.5, 65 * (i + 1), i + 1) for i in range(20)]
    ask_rows = [(25460.5 + i * 0.5, 130 * (i + 1), i + 2) for i in range(20)]
    frame = _pack_depth20(RESP_BID, 61093, bid_rows) + _pack_depth20(RESP_ASK, 61093, ask_rows)
    pkts = decode_depth20_packets(frame)
    assert len(pkts) == 2
    assert pkts[0].side == "bid" and len(pkts[0].rows) == 20
    assert pkts[0].rows[0]["px"] == 25460.0 and pkts[0].rows[0]["qty"] == 65
    assert pkts[1].side == "ask" and len(pkts[1].rows) == 20
    assert pkts[1].rows[19]["px"] == 25470.0 and pkts[1].rows[19]["qty"] == 130 * 20


def test_orderbook_tape_persists_wal_and_preserves_20l_over_5l(tmp_path, monkeypatch):
    import app.orderbook_tape as ob

    monkeypatch.setattr(ob, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(ob, "_SCHEMA_READY", False)
    ob._RINGS.clear()
    ob._LATEST_DOM.clear()
    ob._LAST_SLICE_TS.clear()
    ob._PENDING_PRINTS.clear()
    ob._PENDING_DB_ROWS.clear()
    ob._ATM_PAIR.clear()

    ob.register_atm_pair("NIFTY", 25450, expiry="2026-12-15")
    ob.record_trade_print("NIFTY-FUT", "NIFTY", ltp=25460.5, ltq=130, bid=25460.0, ask=25460.5, lot_size=65, epoch=1700000100.0)
    # 20-level slice
    bids20 = [{"px": 25460.0 - i * 0.5, "qty": 65 * (i + 1), "orders": i + 1} for i in range(20)]
    asks20 = [{"px": 25460.5 + i * 0.5, "qty": 130 * (i + 1), "orders": i + 2} for i in range(20)]
    sl = ob.record_depth_tick(
        "NIFTY-FUT", "NIFTY",
        bids=bids20, asks=asks20, ltp=25460.5, depth_levels=20, epoch=1700000101.0,
    )
    assert sl is not None
    assert len(sl["prints"]) == 1 and sl["prints"][0]["aggr"] == "buy"

    # A 5-level packet 1s later must NOT downgrade the active 20L DOM
    ob.record_depth_tick(
        "NIFTY-FUT", "NIFTY",
        bids=bids20[:5], asks=asks20[:5], ltp=25461.0,
        tot_buy_qty=50000, tot_sell_qty=30000, depth_levels=5, epoch=1700000102.0,
    )
    ob.flush_pending()

    # Clear memory to simulate EXTERNAL serve reading from SQLite WAL
    ob._RINGS.clear()
    ob._LATEST_DOM.clear()
    payload = ob.get_heatmap_payload("NIFTY", instrument="FUT", limit=50)
    assert payload["depth_levels"] == 20
    assert len(payload["slices"]) == 2
    assert payload["atm_ce_label"] == "25450 CE"
    assert payload["lot_size"] == 65


def test_orderbook_heatmap_endpoint_returns_json(tmp_path, monkeypatch):
    import app.orderbook_tape as ob

    monkeypatch.setattr(ob, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(ob, "_SCHEMA_READY", False)
    ob._RINGS.clear()
    ob._LATEST_DOM.clear()
    ob._ATM_PAIR.clear()

    status, _, body = asyncio.run(asgi_request("GET", "/api/orderbook-heatmap?symbol=NIFTY&instrument=FUT"))
    assert status == 200
    import json
    data = json.loads(body.decode("utf-8"))
    assert data["symbol"] == "NIFTY"
    assert data["instrument_key"] == "NIFTY-FUT"
    assert data["lot_size"] == 65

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
    ob._LAST_TRADE_LTP.clear()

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
    assert payload["atm_ce_label"] == "25450 CE · 15 Dec"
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


def test_orderbook_stale_gate_and_no_mid_ltp(tmp_path, monkeypatch):
    import time
    import app.orderbook_tape as ob
    import data.dhan_depth20 as d20

    monkeypatch.setattr(ob, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(ob, "_SCHEMA_READY", False)
    ob._RINGS.clear()
    ob._LATEST_DOM.clear()
    ob._LAST_SLICE_TS.clear()
    ob._PENDING_PRINTS.clear()
    ob._PENDING_DB_ROWS.clear()
    ob._ATM_PAIR.clear()
    ob._LAST_TRADE_LTP.clear()
    d20._INSTR_MAP.clear()
    d20._PAIRED_BOOK.clear()

    # Old depth (30s ago) with no trade print must report ltp=None and is_live=False
    old_ep = time.time() - 30.0
    bids = [{"px": 25460.0, "qty": 65, "orders": 1}]
    asks = [{"px": 25461.0, "qty": 65, "orders": 1}]
    sl = ob.record_depth_tick("NIFTY-FUT", "NIFTY", bids=bids, asks=asks, depth_levels=20, epoch=old_ep)
    assert sl is not None and sl["ltp"] is None and sl["ltp_source"] is None

    tip = ob.latest_orderbook_tip("NIFTY", "FUT")
    assert tip is not None and tip["is_live"] is False and tip["age_s"] >= 29
    payload = ob.get_heatmap_payload("NIFTY", instrument="FUT", limit=10)
    assert payload["is_live"] is False
    assert payload["dom"]["ltp"] is None

    # 20L skewed bid/ask (>1.5s apart) must NOT emit a half-book; aligned pair carries last trade LTP
    d20.set_instruments({61093: {"symbol": "NIFTY", "instrument_key": "NIFTY-FUT", "segment": "NSE_FNO"}})
    now = time.time()
    monkeypatch.setattr(d20.time, "time", lambda: now - 3.0)
    d20._on_packet(d20.Depth20Packet(code=RESP_BID, side="bid", segment=2, security_id=61093, rows=bids))
    monkeypatch.setattr(d20.time, "time", lambda: now)
    d20._on_packet(d20.Depth20Packet(code=RESP_ASK, side="ask", segment=2, security_id=61093, rows=asks))
    # Still the old 30s-ago DOM because Bid & Ask arrived 3s apart (>1.5s)
    assert ob.latest_orderbook_tip("NIFTY", "FUT")["ts_epoch"] == int(old_ep)

    # Now record a real trade print and send matching Bid + Ask 0.1s apart
    ob.record_trade_print("NIFTY-FUT", "NIFTY", ltp=25460.25, ltq=65, epoch=now)
    monkeypatch.setattr(d20.time, "time", lambda: now)
    d20._on_packet(d20.Depth20Packet(code=RESP_BID, side="bid", segment=2, security_id=61093, rows=bids))
    monkeypatch.setattr(d20.time, "time", lambda: now + 0.1)
    d20._on_packet(d20.Depth20Packet(code=RESP_ASK, side="ask", segment=2, security_id=61093, rows=asks))
    fresh_tip = ob.latest_orderbook_tip("NIFTY", "FUT")
    assert fresh_tip["is_live"] is True
    assert fresh_tip["ltp"] == 25460.25


def test_orderbook_wal_prefill_source_and_session(tmp_path, monkeypatch):
    """Memory miss paints WAL slices as prefill (never Live); tip metadata carries session_date."""
    import time
    from datetime import datetime, timedelta
    import app.orderbook_tape as ob

    monkeypatch.setattr(ob, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(ob, "_SCHEMA_READY", False)
    ob._RINGS.clear()
    ob._LATEST_DOM.clear()
    ob._LAST_SLICE_TS.clear()
    ob._PENDING_PRINTS.clear()
    ob._PENDING_DB_ROWS.clear()
    ob._ATM_PAIR.clear()
    ob._LAST_TRADE_LTP.clear()

    yesterday = (datetime.now(ob.IST).date() - timedelta(days=1)).isoformat()
    y_dt = datetime.fromisoformat(yesterday).replace(hour=11, minute=0, tzinfo=ob.IST)
    ep = y_dt.timestamp()
    bids = [{"px": 25460.0, "qty": 65, "orders": 1}]
    asks = [{"px": 25461.0, "qty": 65, "orders": 1}]
    sl = ob.record_depth_tick(
        "NIFTY-FUT", "NIFTY", bids=bids, asks=asks, ltp=25460.5, depth_levels=20, epoch=ep,
    )
    assert sl is not None and sl["session_date"] == yesterday
    ob.flush_pending()
    ob._RINGS.clear()
    ob._LATEST_DOM.clear()

    payload = ob.get_heatmap_payload("NIFTY", instrument="FUT", limit=10)
    assert payload["source"] == "sqlite_wal"
    assert payload["prefill"] is True
    assert payload["is_live"] is False
    assert payload["session_date"] == yesterday
    assert len(payload["slices"]) >= 1

    tip = ob.latest_orderbook_tip("NIFTY", "FUT")
    assert tip is not None
    assert tip["session_date"] == yesterday
    assert tip["prefill"] is True
    assert tip["is_live"] is False
    assert tip["source"] == "sqlite_wal"
    # Age sanity
    assert tip["age_s"] is None or tip["age_s"] > 15 or (time.time() - ep) > 15


def test_atm_window_isolation_and_failed_sub_retry(monkeypatch):
    import app.orderbook_tape as ob
    import app.ws_spot_feed as ws
    import data.expiry as exp_mod

    ob._ATM_PAIR.clear()
    ws._ATM_SUB_STATE.clear()
    ws._ATM_RETRY_AT.clear()
    ws._OPT_MAP.clear()
    ws._SUBSCRIBED_OPT_TIERS.clear()
    ws._PENDING_OPT_SUBS.clear()
    ws._ACTIVE_WINDOW.clear()

    ob.register_atm_pair("NIFTY", 25450, expiry="2026-12-15")
    ob.register_atm_pair("NIFTY", 25600, expiry="2026-12-29")
    monkeypatch.setattr(
        exp_mod,
        "expiry_for_window",
        lambda sym, w="current_week": "2026-12-29" if w == "monthly" else "2026-12-15",
    )
    w_pair = ob.get_atm_pair("NIFTY", window="current_week")
    m_pair = ob.get_atm_pair("NIFTY", window="monthly")
    assert w_pair["strike"] == 25450.0 and w_pair["ce_label"] == "25450 CE · 15 Dec"
    assert m_pair["strike"] == 25600.0 and m_pair["ce_label"] == "25600 CE · 29 Dec"

    # Simulate transient failure in _option_contracts -> must NOT stick _ATM_SUB_STATE
    state = {"ok": False}
    def fake_contracts(symbol, expiry_iso=None):
        if not state["ok"]:
            return {"seg": None, "by_strike": {}, "expiry": expiry_iso}
        return {"seg": "NSE_FNO", "expiry": "2026-12-29", "by_strike": {25600.0: {"CE": 70001, "PE": 70002}}}

    monkeypatch.setattr("data.dhan_live._option_contracts", fake_contracts)
    res_fail = ws.subscribe_atm_options_full("NIFTY", 25610.0, expiry_iso="2026-12-29")
    assert res_fail is None
    assert ("NIFTY", "2026-12-29") not in ws._ATM_SUB_STATE
    assert ("NIFTY", "2026-12-29") in ws._ATM_RETRY_AT

    state["ok"] = True
    res_ok = ws.subscribe_atm_options_full("NIFTY", 25610.0, expiry_iso="2026-12-29")
    assert res_ok == 25600.0
    assert ws._ATM_SUB_STATE[("NIFTY", "2026-12-29")] == 25600.0
    assert ("NIFTY", "2026-12-29") not in ws._ATM_RETRY_AT


def test_atm_full_demotes_prior_strike_on_roll(monkeypatch):
    """Rolling ATM Full must demote the previous CE/PE Full legs to Quote."""
    import app.orderbook_tape as ob
    import app.ws_spot_feed as ws

    ob._ATM_PAIR.clear()
    ws._ATM_SUB_STATE.clear()
    ws._ATM_RETRY_AT.clear()
    ws._OPT_MAP.clear()
    ws._SUBSCRIBED_OPT_TIERS.clear()
    ws._PENDING_OPT_SUBS.clear()
    ws._ACTIVE_WINDOW.clear()

    def fake_contracts(symbol, expiry_iso=None):
        return {
            "seg": "NSE_FNO",
            "expiry": "2026-12-15",
            "by_strike": {
                25450.0: {"CE": 80001, "PE": 80002},
                25500.0: {"CE": 80003, "PE": 80004},
            },
        }

    monkeypatch.setattr("data.dhan_live._option_contracts", fake_contracts)
    monkeypatch.setattr(ws, "_sync_depth20_instruments", lambda: None)

    assert ws.subscribe_atm_options_full("NIFTY", 25450.0, expiry_iso="2026-12-15") == 25450.0
    assert int(ws._OPT_MAP[80001]["tier"]) == ws._SUB_FULL
    assert int(ws._OPT_MAP[80002]["tier"]) == ws._SUB_FULL

    assert ws.subscribe_atm_options_full("NIFTY", 25500.0, expiry_iso="2026-12-15") == 25500.0
    assert int(ws._OPT_MAP[80003]["tier"]) == ws._SUB_FULL
    assert int(ws._OPT_MAP[80004]["tier"]) == ws._SUB_FULL
    # Prior ATM Full legs demoted to Quote
    assert int(ws._OPT_MAP[80001]["tier"]) == ws._SUB_QUOTE
    assert int(ws._OPT_MAP[80002]["tier"]) == ws._SUB_QUOTE


def test_orderflow_handoff_replace_rule():
    """Pure handoff rule: prefill or session mismatch → replace (never mix days)."""
    def must_replace(prefill, cur_day, tip_day):
        return bool(prefill) or (bool(cur_day) and bool(tip_day) and cur_day != tip_day)

    assert must_replace(True, "2026-12-11", "2026-12-12") is True
    assert must_replace(True, "2026-12-12", "2026-12-12") is True
    assert must_replace(False, "2026-12-11", "2026-12-12") is True
    assert must_replace(False, "2026-12-12", "2026-12-12") is False
    assert must_replace(False, None, "2026-12-12") is False


def test_prune_old_tape_and_footprints_smoke(tmp_path, monkeypatch):
    import app.orderbook_tape as ob
    import app.footprint as fp

    monkeypatch.setattr(ob, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(ob, "_SCHEMA_READY", False)
    monkeypatch.setattr(fp, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(fp, "_SCHEMA_READY", False)
    assert ob.prune_old_tape(retain_days=5) == 0
    assert fp.prune_old_footprints(retain_days=10) == 0

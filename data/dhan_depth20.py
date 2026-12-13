"""DhanHQ 20-Level Market Depth (Level 3) WebSocket client & binary decoder.

Available on the Dhan Standard Data API plan for **NSE Equity & F&O** (up to 50
instruments per connection). BSE F&O (``SENSEX``) is not covered by ``twentydepth``
and stays on the 5-level ``Full`` feed in ``app/ws_spot_feed.py``.

Binary layout (little-endian, per DhanHQ 20-Level Depth docs; verify live with
``scripts/dhan_depth20_probe.py``):
  * 12-byte header: ``<hBBiI``
      - msg_len (i16 @0) · resp_code (u8 @2: 41=Bid, 51=Ask) · segment (u8 @3)
      - security_id (i32 @4) · n_rows (u32 @8)
  * N rows × 16 bytes: ``<dII``
      - price (f64 @0) · qty (u32 @8) · orders (u32 @12)

Decision-support only. Token/clientId never logged.
"""

from __future__ import annotations

import json
import logging
import struct
import threading
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)

DEPTH20_URL = "wss://depth-api-feed.dhan.co/twentydepth"
REQ_DEPTH20 = 23
RESP_BID = 41
RESP_ASK = 51
_HDR_LEN = 12
_ROW_LEN = 16
_MAX_ROWS = 200
_MAX_SIDE_SKEW_S = 1.5

_STOP = threading.Event()
_RECONNECT = threading.Event()
_THREAD: threading.Thread | None = None
_THREAD_LOCK = threading.Lock()
_MAP_LOCK = threading.RLock()

# security_id -> {symbol, instrument_key, segment}
_INSTR_MAP: dict[int, dict] = {}
# security_id -> {"bids": [...], "asks": [...], "bid_ts": float, "ask_ts": float}
_PAIRED_BOOK: dict[int, dict] = {}
_STATUS: dict = {
    "connected": False,
    "error": None,
    "packets": 0,
    "last_epoch": None,
}


@dataclass
class Depth20Packet:
    code: int              # 41 = Bid, 51 = Ask
    side: str              # "bid" | "ask"
    segment: int
    security_id: int
    rows: list[dict]       # [{"px": float, "qty": int, "orders": int}, ...]


def decode_depth20_packets(frame: bytes) -> list[Depth20Packet]:
    """Decode one WebSocket binary frame containing 1 or more 20-level depth packets."""
    if not frame or len(frame) < _HDR_LEN:
        return []
    out: list[Depth20Packet] = []
    pos = 0
    total = len(frame)
    while pos + _HDR_LEN <= total:
        try:
            msg_len, code, seg, sec_id, n_rows = struct.unpack_from("<hBBiI", frame, pos)
        except struct.error:
            break
        if code not in (RESP_BID, RESP_ASK) or n_rows > _MAX_ROWS:
            break
        body_bytes = int(n_rows) * _ROW_LEN
        pkt_end = pos + _HDR_LEN + body_bytes
        if msg_len >= _HDR_LEN + body_bytes and pos + msg_len <= total:
            next_pos = pos + msg_len
        elif pkt_end <= total:
            next_pos = pkt_end
        else:
            break
        rows: list[dict] = []
        row_off = pos + _HDR_LEN
        for i in range(int(n_rows)):
            px, qty, orders = struct.unpack_from("<dII", frame, row_off + i * _ROW_LEN)
            if px > 0 and qty > 0 and px == px:
                rows.append({"px": round(float(px), 2), "qty": int(qty), "orders": int(orders)})
        out.append(Depth20Packet(
            code=code,
            side="bid" if code == RESP_BID else "ask",
            segment=int(seg),
            security_id=int(sec_id),
            rows=rows,
        ))
        pos = next_pos
    return out


def set_instruments(mapping: dict[int, dict]) -> None:
    """Update the NSE F&O instrument map (futures + active ATM options, <=50).

    Triggers reconnect when the subscribed security_id set changes.
    """
    nse_only = {
        int(sid): dict(meta)
        for sid, meta in (mapping or {}).items()
        if str(meta.get("segment") or "").upper() == "NSE_FNO"
    }
    if len(nse_only) > 50:
        nse_only = dict(list(nse_only.items())[:50])
    with _MAP_LOCK:
        changed = set(nse_only.keys()) != set(_INSTR_MAP.keys())
        _INSTR_MAP.clear()
        _INSTR_MAP.update(nse_only)
        for dead in [k for k in _PAIRED_BOOK if k not in nse_only]:
            _PAIRED_BOOK.pop(dead, None)
    if changed and _THREAD is not None and _THREAD.is_alive():
        _RECONNECT.set()


def _on_packet(pkt: Depth20Packet) -> None:
    with _MAP_LOCK:
        meta = _INSTR_MAP.get(pkt.security_id)
    if not meta:
        return
    now = time.time()
    with _MAP_LOCK:
        book = _PAIRED_BOOK.setdefault(
            pkt.security_id,
            {"bids": [], "asks": [], "bid_ts": 0.0, "ask_ts": 0.0},
        )
        if pkt.side == "bid":
            book["bids"] = pkt.rows
            book["bid_ts"] = now
        else:
            book["asks"] = pkt.rows
            book["ask_ts"] = now
        bids = list(book["bids"])
        asks = list(book["asks"])
        bid_ts = float(book.get("bid_ts") or 0.0)
        ask_ts = float(book.get("ask_ts") or 0.0)

    # Depth20 delivers Bid (41) and Ask (51) in separate packets: wait until both
    # halves have arrived closely together before emitting a paired snapshot so
    # half-books or skewed pairs never paint false imbalance.
    if not bids or not asks or bid_ts <= 0 or ask_ts <= 0:
        return
    if abs(bid_ts - ask_ts) > _MAX_SIDE_SKEW_S:
        return
    try:
        from app.orderbook_tape import last_trade_ltp, record_depth_tick

        ikey = meta["instrument_key"]
        record_depth_tick(
            ikey,
            meta["symbol"],
            ltp=last_trade_ltp(ikey),
            bids=bids,
            asks=asks,
            depth_levels=20,
            epoch=max(bid_ts, ask_ts),
        )
    except Exception:
        log.debug("dhan_depth20 record_depth_tick failed", exc_info=True)


def _run() -> None:
    import config
    import websocket
    from data.dhan import _secret, token_status

    fast_drops = 0
    while not _STOP.is_set():
        if not config.is_market_open():
            _STATUS["connected"] = False
            _STATUS["error"] = "20-level depth asleep (outside 09:15–15:30 IST)"
            _STOP.wait(15)
            continue
        with _MAP_LOCK:
            instr = [
                {"ExchangeSegment": m["segment"], "SecurityId": str(sid)}
                for sid, m in _INSTR_MAP.items()
            ]
        if not instr:
            _STATUS["connected"] = False
            _STATUS["error"] = "no NSE_FNO instruments queued"
            _STOP.wait(5)
            continue

        token = _secret("DHAN_ACCESS_TOKEN", ".dhan_token")
        client = _secret("DHAN_CLIENT_ID", ".dhan_client_id")
        if not token or not client:
            _STATUS["connected"] = False
            _STATUS["error"] = "missing Dhan credentials"
            _RECONNECT.wait(30)
            _RECONNECT.clear()
            continue
        ts = token_status()
        if ts.get("expired") is True and not ts.get("malformed"):
            _STATUS["connected"] = False
            _STATUS["error"] = "Dhan token expired"
            _RECONNECT.wait(30)
            _RECONNECT.clear()
            continue

        conn_started = time.monotonic()
        ws = None
        try:
            url = f"{DEPTH20_URL}?token={token}&clientId={client}&authType=2"
            ws = websocket.create_connection(url, timeout=12)
            ws.send(json.dumps({
                "RequestCode": REQ_DEPTH20,
                "InstrumentCount": len(instr),
                "InstrumentList": instr,
            }))
            _STATUS["connected"] = True
            _STATUS["error"] = None
            ws.settimeout(1.0)
            while not _STOP.is_set():
                if _RECONNECT.is_set() or not config.is_market_open():
                    break
                try:
                    opcode, frame = ws.recv_data()
                except websocket.WebSocketTimeoutException:
                    continue
                except Exception:
                    break
                if opcode == websocket.ABNF.OPCODE_CLOSE:
                    break
                if isinstance(frame, (bytes, bytearray)):
                    pkts = decode_depth20_packets(bytes(frame))
                    for pkt in pkts:
                        _on_packet(pkt)
                        _STATUS["packets"] += 1
                        _STATUS["last_epoch"] = int(time.time())
        except Exception as exc:
            sc = getattr(exc, "status_code", None)
            _STATUS["connected"] = False
            _STATUS["error"] = f"depth20 HTTP {sc}" if sc else f"depth20 {type(exc).__name__}"
        finally:
            _STATUS["connected"] = False
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

        if not _STOP.is_set():
            if _RECONNECT.is_set():
                fast_drops = 0
                _RECONNECT.clear()
            else:
                alive_s = time.monotonic() - conn_started
                fast_drops = 0 if alive_s >= 15.0 else fast_drops + 1
                backoff_s = (5, 15, 30, 60)[min(fast_drops, 3)]
                _RECONNECT.wait(backoff_s)
                _RECONNECT.clear()


def ensure_running() -> None:
    """Start the 20-level NSE depth thread in the feed-owning process (idempotent)."""
    from sentinel.storage.db import sentinel_writes_allowed

    if not sentinel_writes_allowed():
        return
    global _THREAD
    with _THREAD_LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        _STOP.clear()
        _RECONNECT.clear()
        _THREAD = threading.Thread(target=_run, name="dhan-depth20", daemon=True)
        _THREAD.start()


def stop() -> None:
    _STOP.set()
    _RECONNECT.set()


def request_reconnect() -> None:
    _RECONNECT.set()


def get_status() -> dict:
    last = _STATUS.get("last_epoch")
    return {
        "connected": bool(_STATUS.get("connected")),
        "error": _STATUS.get("error"),
        "packets": int(_STATUS.get("packets") or 0),
        "last_age_s": round(time.time() - last, 1) if last else None,
        "n_instruments": len(_INSTR_MAP),
    }

"""WebSocket-powered spot + near-futures tick feed — replaces the 3s REST poll with exchange-push
real-time ticks for NIFTY, BANKNIFTY and SENSEX.

Architecture
────────────
One persistent background thread opens a single Dhan v2 WebSocket (``wss://api-feed.dhan.co``)
when ``config.is_spot_ingest_open`` (cash pre-open ~09:00 → FNO close). It subscribes to:
  • Index spot underlyings  → IDX_I segment  (NIFTY:13, BANKNIFTY:25, SENSEX:51) — Quote tier
    from pre-open so discovery has a live print by ~09:08
  • Near-month index futures → NSE_FNO / BSE_FNO — Full tier only after ``is_market_open`` (09:15)
    (futures are dark in the cash auction; do not mix with spot ingest)

Quote packets do **not** carry OI on Dhan v2 (OI lives on Full code 8 / OI-only code 5).
Subscribing futures at Quote left Sentinel ``oi_fresh=False`` after five flat bars and
blocked CONTINUATION signals — seen live on Fri 2026-11-06 and Muhurat 2026-11-08.

Every decoded packet is written into ``app.spot_ticker._STORE`` via
``spot_ticker.push_ws_tick()``.  The REST poller in ``spot_ticker._loop`` keeps running as the
*fallback*: when the socket is live the REST value is just a background warmup; when the socket
drops the REST value stays fresh.

Data flow (outside → in)
────────────────────────
  Exchange → wss (binary Quote/Full/OI) → _decode_packet() → push_ws_tick()
                                                               ↓
                                              _STORE[symbol]["ohlc"]  ← spot fields (IDX_I ticks)
                                              _STORE[symbol]["fut"]   ← futures price/OI (FNO ticks)
                                              _STORE[symbol]["quote"] ← _compile_quote() result
                                              _STORE[symbol]["ws_at"] ← epoch of last WS tick

VIX:  India VIX (IDX_I:21) is also subscribed; its LTP is patched into the current ohlc["vix"]
      dict without overwriting the OHLC fields that came from the NIFTY/BANKNIFTY/SENSEX ticks.

Status / health
───────────────
``get_status()`` returns a small dict the dashboard can surface: ws_connected, ws_symbol_ticks,
last_tick_age_s.  ``is_ws_live()`` returns True when the socket is connected AND a tick arrived
in the last 10 seconds.

Lifecycle
─────────
``ensure_running()`` is idempotent — safe to call on every Streamlit repaint; the thread is
started once per process. The thread reconnects automatically after any drop (a 24h token expiry
or a network hiccup).  ``stop()`` asks it to exit cleanly.

Constraints
───────────
• Credentials (token, clientId) are NEVER logged — the WS URL is masked in the status output.
• The ``IDX_I`` WebSocket Quote tier delivers LTP + OHLC + prev_close for index spots — verified
  live 2026-10-08 (see the inline probe: ``python scripts/dhan_ws_probe.py``).
• Outside market hours (09:15–15:30 IST on weekdays) the socket connects fine but trade ticks
  stop; ``is_ws_live()`` returns False after 10s of silence, letting the REST poller take over.
"""

from __future__ import annotations

import json
import logging
import struct
import threading
import time
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

# ── Dhan WebSocket constants ────────────────────────────────────────────────────────────────────
_FEED_URL = "wss://api-feed.dhan.co"
_SUB_QUOTE = 17                        # v2 subscribe code for Quote tier (LTP + LTQ + OHLC)
_SUB_FULL = 21                         # v2 subscribe code for Full tier (adds OI + depth)
_RESP_TICKER = 2                       # v2 receive code for a Ticker packet (LTP only)
_RESP_QUOTE = 4                        # v2 receive code for a Quote packet
_RESP_OI = 5                           # v2 receive code for an OI-only packet
_RESP_FULL = 8                         # v2 receive code for a Full packet
_HEADER_LEN = 8                        # bytes in the fixed header
_DEPTH_OFF = 62                        # Full packet: depth level 1 starts here
_DEPTH_LEVEL = 20

# Index spot security IDs on IDX_I segment
_SPOT_SCRIPS: dict[str, int] = {
    "NIFTY":     13,
    "BANKNIFTY": 25,
    "SENSEX":    51,
}
_VIX_SCRIP = 21           # India VIX — IDX_I
_IDX_SEG = "IDX_I"

# ── Process-global state ────────────────────────────────────────────────────────────────────────
_STATUS: dict = {
    "ws_connected": False,
    "ws_error": None,
    "ws_symbol_ticks": {},     # symbol → int tick count
    "last_tick_epoch": None,
    "last_idx_tick_epoch": None,
    "started_at": None,
    "silent_reconnects": 0,    # sockets dropped by the frame-silence watchdog this process
    "last_silent_reconnect_epoch": None,
    "idx_silent_reconnects": 0,  # sockets dropped because IDX_I went silent while FUT/OPT kept ticking
    "last_idx_silent_reconnect_epoch": None,
    # Tick-age watchdog (connected but no ticks) — distinct from frame-silence reconnects.
    "stale_feed_reconnects": 0,
    "last_stale_feed_reconnect_epoch": None,
    # Armed while tick age exceeds FEED_STALE so recovery can force FUT charts sync.
    "feed_recovery_armed": False,
    "last_feed_recovery_heal_epoch": None,
    "feed_recovery_attempts": 0,
    "feed_recovery_in_flight": False,
}
# A socket that stays open but stops delivering frames (half-open TCP, upstream stall) never
# raises, so the read loop would sit on its 1 s timeout forever. In the continuous session the
# three index spots alone tick many times a second, so a minute of silence is a dead feed.
FRAME_SILENCE_RECONNECT_S = 60.0
# 24-Dec: IDX_I cash ticks stopped at 12:39 while FUT/OPT kept ticking, so the
# global frame-silence watchdog never fired and all 3 cash 1m bar streams went
# dark for the rest of the day. Reconnect if IDX_I is silent for 45s in session.
IDX_SILENCE_RECONNECT_S = 45.0
# Each reconnect also drops the FUT/OPT ticks Sentinel bars on. If Dhan's cash feed stays dark,
# one reconnect per 5 min bounds the churn; readiness keeps the stale spot loud meanwhile.
IDX_SILENCE_COOLDOWN_S = 300.0
_LAST_IDX_MONO: float = 0.0
_LAST_IDX_RECONNECT_MONO: float | None = None
# Connected-but-silent tick watchdog (CI-0030). Above FEED_STALE_S (30s) so brief gaps
# do not churn; cooldown stops reconnect storms while readiness stays fail-loud.
STALE_FEED_SILENCE_S = 60.0
STALE_FEED_COOLDOWN_S = 120.0
# After FEED_DOWN clears, force charts sync per FUT until tip healed or budget spent.
FEED_RECOVERY_HEAL_COOLDOWN_S = 180.0
FEED_RECOVERY_TRAIL_OK = 3
FEED_RECOVERY_RETRY_BUDGET = 3
_FEED_RECOVERY_INSTRUMENTS: tuple[tuple[str, str], ...] = (
    ("NIFTY-FUT", "NIFTY"),
    ("BANKNIFTY-FUT", "BANKNIFTY"),
    ("SENSEX-FUT", "SENSEX"),
)
_STOP = threading.Event()
_RECONNECT = threading.Event()
_THREAD: threading.Thread | None = None
_THREAD_LOCK = threading.Lock()

# Map FNO-segment security_id → {symbol, expiry} for futures ticks
# Populated lazily once per session day by _resolve_futures_map()
_FUT_MAP: dict[int, dict] = {}          # security_id → {symbol, expiry, segment}
_FUT_MAP_DAY: str | None = None         # "YYYY-MM-DD" when the map was resolved
_FUT_MAP_LOCK = threading.Lock()

# Map FNO-segment security_id → {symbol, strike, side, expiry, segment} for options ticks
_OPT_MAP: dict[int, dict] = {}          # security_id → {symbol, strike, side, expiry, segment, tier}
_OPT_MAP_LOCK = threading.Lock()
_SUBSCRIBED_OPT_TIERS: dict[int, int] = {}
_PENDING_OPT_SUBS: list[tuple[int, dict]] = []
_ATM_SUB_STATE: dict[tuple[str, str], float] = {}   # (symbol, expiry_iso) -> last resolved ATM strike
_ATM_RETRY_AT: dict[tuple[str, str], float] = {}    # (symbol, expiry_iso) -> epoch cooldown on failed subscribe
_ACTIVE_WINDOW: dict[str, str] = {}                 # symbol -> active cockpit window
_ATM_RETRY_COOLDOWN_S = 15.0

IST = timezone(timedelta(hours=5, minutes=30))


def _sync_depth20_instruments(fut_map: dict[int, dict] | None = None) -> None:
    """Push active NSE_FNO futures + ATM Full-tier options into dhan_depth20."""
    try:
        from data.dhan_depth20 import set_instruments
        from app.orderbook_tape import fut_instrument_key, opt_instrument_key

        fmap = fut_map if fut_map is not None else _FUT_MAP
        mapping: dict[int, dict] = {}
        for sid, info in (fmap or {}).items():
            if str(info.get("segment") or "").upper() == "NSE_FNO":
                mapping[int(sid)] = {
                    "symbol": info["symbol"],
                    "instrument_key": fut_instrument_key(info["symbol"]),
                    "segment": info["segment"],
                }
        with _OPT_MAP_LOCK:
            for sid, info in _OPT_MAP.items():
                if int(info.get("tier") or _SUB_QUOTE) == _SUB_FULL and str(info.get("segment") or "").upper() == "NSE_FNO":
                    mapping[int(sid)] = {
                        "symbol": info["symbol"],
                        "instrument_key": opt_instrument_key(
                            info["symbol"], info["strike"], info["side"], expiry=info.get("expiry")
                        ),
                        "segment": info["segment"],
                    }
        set_instruments(mapping)
    except Exception:
        pass


def subscribe_options(
    symbol: str,
    strikes,
    expiry_iso: str | None = None,
    *,
    tier: int = _SUB_QUOTE,
) -> list[int]:
    """Dynamically register and subscribe option contracts on the WebSocket feed.
    Resolves security IDs from the cached scrip master for the given symbol and strikes.
    Thread-safe; queues subscriptions for the running WS loop."""
    try:
        from data.dhan_live import _option_contracts
        c = _option_contracts(symbol, expiry_iso)
        if not c.get("seg") or not c.get("by_strike"):
            return []

        seg = c["seg"]
        want_tier = int(tier)
        added_ids = []
        with _OPT_MAP_LOCK:
            for k in strikes:
                pair = c["by_strike"].get(float(k)) or {}
                for side in ("CE", "PE"):
                    sid = pair.get(side)
                    if sid:
                        sid_i = int(sid)
                        _OPT_MAP[sid_i] = {
                            "symbol": symbol.upper(),
                            "strike": float(k),
                            "side": side,
                            "expiry": c.get("expiry"),
                            "segment": seg,
                            "tier": want_tier,
                        }
                        cur_tier = _SUBSCRIBED_OPT_TIERS.get(sid_i)
                        if cur_tier is None or (want_tier == _SUB_FULL and cur_tier != _SUB_FULL):
                            _PENDING_OPT_SUBS.append((want_tier, {"ExchangeSegment": seg, "SecurityId": str(sid_i)}))
                            added_ids.append(sid_i)
        if want_tier == _SUB_FULL:
            _sync_depth20_instruments()
        return added_ids
    except Exception:
        return []


def _expiry_for_window_safe(symbol: str, window: str | None) -> str:
    try:
        from data.expiry import expiry_for_window
        return expiry_for_window(symbol, window or "current_week") or ""
    except Exception:
        return ""


def set_active_window(symbol: str, window: str | None = None) -> str:
    """Align ATM Full-tier option subscriptions to the UI's active calculation window."""
    import config

    sym = config.index_key(symbol)
    win = str(window or "current_week").strip().lower() or "current_week"
    prev = _ACTIVE_WINDOW.get(sym)
    _ACTIVE_WINDOW[sym] = win
    exp = _expiry_for_window_safe(sym, win)
    state_key = (sym, exp)
    if (prev != win or state_key not in _ATM_SUB_STATE) and config.is_market_open():
        try:
            from app.spot_ticker import latest_quote
            q = latest_quote(sym) or {}
            spot = q.get("spot")
            if spot and float(spot) > 0:
                subscribe_atm_options_full(sym, float(spot), expiry_iso=exp or None, window=win)
        except Exception:
            pass
    return exp


def subscribe_atm_options_full(
    symbol: str,
    spot: float,
    expiry_iso: str | None = None,
    *,
    window: str | None = None,
) -> float | None:
    """Subscribe the ATM CE + PE pair at Full tier (5-level depth + ltq + bid/ask)."""
    if not spot or float(spot) <= 0:
        return None
    sym = symbol.upper()
    exp = str(expiry_iso or "")
    try:
        import config
        from data.dhan_live import _option_contracts
        from app.orderbook_tape import register_atm_pair

        sym = config.index_key(symbol)
        win = str(window or _ACTIVE_WINDOW.get(sym) or "current_week").strip().lower()
        if not exp:
            exp = _expiry_for_window_safe(sym, win)
        c = _option_contracts(sym, exp or None)
        by_k = c.get("by_strike") or {}
        resolved_exp = str(c.get("expiry") or exp or "")
        state_key = (sym, resolved_exp)
        if not by_k:
            _ATM_RETRY_AT[(sym, exp)] = time.time() + _ATM_RETRY_COOLDOWN_S
            _ATM_RETRY_AT[state_key] = time.time() + _ATM_RETRY_COOLDOWN_S
            return None
        strikes = sorted(float(k) for k in by_k.keys())
        atm = min(strikes, key=lambda k: abs(k - float(spot)))
        subscribe_options(sym, [atm], expiry_iso=resolved_exp or None, tier=_SUB_FULL)
        pair = by_k.get(float(atm)) or {}
        leg_ids = [int(pair[s]) for s in ("CE", "PE") if pair.get(s)]
        with _OPT_MAP_LOCK:
            subscribed_ok = bool(leg_ids) and all(
                sid in _OPT_MAP and int(_OPT_MAP[sid].get("tier") or _SUB_QUOTE) == _SUB_FULL
                for sid in leg_ids
            )
        if not subscribed_ok:
            _ATM_RETRY_AT[(sym, exp)] = time.time() + _ATM_RETRY_COOLDOWN_S
            _ATM_RETRY_AT[state_key] = time.time() + _ATM_RETRY_COOLDOWN_S
            return None
        # Hard-bound Full options: demote prior ATM Full legs for this symbol to Quote.
        _demote_stale_full_options(sym, keep_sids=set(leg_ids))
        _ATM_SUB_STATE[state_key] = atm
        if exp:
            _ATM_SUB_STATE[(sym, exp)] = atm
        _ATM_RETRY_AT.pop(state_key, None)
        _ATM_RETRY_AT.pop((sym, exp), None)
        register_atm_pair(sym, atm, expiry=resolved_exp or None)
        return atm
    except Exception:
        _ATM_RETRY_AT[(sym, exp)] = time.time() + _ATM_RETRY_COOLDOWN_S
        return None


def _demote_stale_full_options(symbol: str, *, keep_sids: set[int]) -> int:
    """Downgrade Full-tier option legs for ``symbol`` that are not in ``keep_sids`` to Quote.

    Keeps ATM Full subscription count bounded (~2 per index) when spot rolls to a new strike.
    """
    sym = str(symbol or "").upper()
    demoted = 0
    with _OPT_MAP_LOCK:
        for sid, info in list(_OPT_MAP.items()):
            if str(info.get("symbol") or "").upper() != sym:
                continue
            if int(info.get("tier") or _SUB_QUOTE) != _SUB_FULL:
                continue
            if int(sid) in keep_sids:
                continue
            info["tier"] = _SUB_QUOTE
            seg = info.get("segment")
            if seg:
                _PENDING_OPT_SUBS.append(
                    (_SUB_QUOTE, {"ExchangeSegment": seg, "SecurityId": str(sid)})
                )
            _SUBSCRIBED_OPT_TIERS.pop(int(sid), None)
            demoted += 1
    if demoted:
        try:
            _sync_depth20_instruments()
        except Exception:
            pass
    return demoted


# ── Packet decoder (same binary layout as data/dhan_feed.decode_packet) ─────────────────────────

def _decode_packet(frame: bytes) -> dict | None:
    """Decode a Dhan v2 Ticker / Quote / OI / Full binary packet.

    Offsets match ``data.dhan_feed.decode_packet`` (locked by tests/test_dhan_feed.py).
    Quote has no OI; Full carries OI at offset 34; OI-only (code 5) carries OI at offset 8.
    """
    if not frame or len(frame) < _HEADER_LEN:
        return None
    code = frame[0]
    if code not in (_RESP_TICKER, _RESP_QUOTE, _RESP_OI, _RESP_FULL):
        return None
    try:
        sec = struct.unpack_from("<I", frame, 4)[0]
        out: dict = {"code": code, "security_id": sec}

        if code == _RESP_OI:
            if len(frame) >= 12:
                out["oi"] = struct.unpack_from("<i", frame, 8)[0]
            return out

        if len(frame) < 12:
            return out
        out["ltp"] = struct.unpack_from("<f", frame, 8)[0]

        if code == _RESP_TICKER:
            return out

        if len(frame) < 34:
            return out
        out["ltq"] = struct.unpack_from("<h", frame, 12)[0]
        out["ltt"] = struct.unpack_from("<i", frame, 14)[0]
        out["atp"] = struct.unpack_from("<f", frame, 18)[0]
        out["volume"] = struct.unpack_from("<i", frame, 22)[0]
        out["sell_qty"] = struct.unpack_from("<i", frame, 26)[0]
        out["buy_qty"] = struct.unpack_from("<i", frame, 30)[0]
        tot_depth = out["buy_qty"] + out["sell_qty"]
        out["depth_imbalance"] = (
            round((out["buy_qty"] - out["sell_qty"]) / max(1, tot_depth), 4) if tot_depth > 0 else 0.0
        )

        if code == _RESP_QUOTE and len(frame) >= 50:
            # OHLC: open @34, close(prev_close) @38, high @42, low @46
            out["open"], out["prev_close"], out["high"], out["low"] = struct.unpack_from("<4f", frame, 34)
        elif code == _RESP_FULL and len(frame) >= 62:
            out["oi"] = struct.unpack_from("<i", frame, 34)[0]
            out["open"], out["prev_close"], out["high"], out["low"] = struct.unpack_from("<4f", frame, 46)
            bids: list[dict] = []
            asks: list[dict] = []
            for lvl in range(5):
                off = _DEPTH_OFF + lvl * _DEPTH_LEVEL
                if len(frame) < off + _DEPTH_LEVEL:
                    break
                b_qty, a_qty, b_ord, a_ord, b_px, a_px = struct.unpack_from("<iiHHff", frame, off)
                if b_px > 0 and b_qty > 0:
                    bids.append({"px": round(float(b_px), 2), "qty": int(b_qty), "orders": int(b_ord)})
                if a_px > 0 and a_qty > 0:
                    asks.append({"px": round(float(a_px), 2), "qty": int(a_qty), "orders": int(a_ord)})
            if bids:
                out["bid"] = float(bids[0]["px"])
                out["bids"] = bids
            if asks:
                out["ask"] = float(asks[0]["px"])
                out["asks"] = asks
        return out
    except struct.error:
        return None


# Back-compat alias for any caller/test still using the old name.
_decode_quote = _decode_packet


# ── Futures contract resolver ────────────────────────────────────────────────────────────────────

def _resolve_futures_map(symbols=("NIFTY", "BANKNIFTY", "SENSEX")) -> dict[int, dict]:
    """Build security_id → {symbol, expiry, segment} for the NEAR futures of each symbol,
    resolved from the scrip master.  Cached per session day."""
    global _FUT_MAP, _FUT_MAP_DAY
    today = datetime.now(IST).date().isoformat()
    with _FUT_MAP_LOCK:
        if _FUT_MAP_DAY == today and _FUT_MAP:
            return _FUT_MAP
        try:
            from data.dhan import load_scrip_master
            import pandas as pd
            from datetime import date
            df = load_scrip_master()
            if df is None:
                log.error(
                    "futures map empty: scrip master unavailable (no today cache, "
                    "download failed, no stale fallback) — Full FUT / orderbook / footprint dark"
                )
                _STATUS["ws_error"] = "scrip master unavailable — futures not subscribed"
                return {}
            out: dict[int, dict] = {}
            for sym in symbols:
                f = df[
                    (df["SEM_INSTRUMENT_NAME"] == "FUTIDX") &
                    (df["SEM_TRADING_SYMBOL"].astype(str).str.upper().str.startswith(sym.upper() + "-"))
                ].copy()
                f["exp"] = pd.to_datetime(f["SEM_EXPIRY_DATE"], errors="coerce")
                f = f[f["exp"].dt.date >= date.today()].sort_values("exp")
                if not f.empty:
                    r = f.iloc[0]
                    seg = f"{str(r['SEM_EXM_EXCH_ID']).upper()}_FNO"
                    out[int(r["SEM_SMST_SECURITY_ID"])] = {
                        "symbol": sym,
                        "expiry": r["exp"].date().isoformat(),
                        "segment": seg,
                    }
            if not out:
                log.error(
                    "futures map empty after scrip filter for %s — Full FUT / orderbook / footprint dark",
                    ",".join(symbols),
                )
                _STATUS["ws_error"] = "futures map empty — check scrip master FUTIDX rows"
            else:
                log.info(
                    "futures map resolved: %s",
                    {v["symbol"]: {"sid": sid, "expiry": v["expiry"], "seg": v["segment"]}
                     for sid, v in out.items()},
                )
            _FUT_MAP = out
            _FUT_MAP_DAY = today
            return out
        except Exception:  # noqa: BLE001
            log.exception("futures map resolve failed")
            return {}


def warm_futures_map(symbols=("NIFTY", "BANKNIFTY", "SENSEX")) -> dict[int, dict]:
    """Pre-open / checklist warm: pull scrip master and resolve the futures map now.

    14 Dec: first resolve waited until ~09:53 tip re-arm → orderbook/footprint dark.
    Idempotent per IST day via ``_resolve_futures_map`` cache.
    """
    return _resolve_futures_map(symbols)


def _build_instrument_list(spot_ids: dict[str, int], fut_map: dict[int, dict]) -> list[dict]:
    """One flat subscription list: IDX_I spots (+ VIX) + FNO futures + active FNO options."""
    instr = [{"ExchangeSegment": _IDX_SEG, "SecurityId": str(sid)}
             for sid in list(spot_ids.values()) + [_VIX_SCRIP]]
    instr += [{"ExchangeSegment": c["segment"], "SecurityId": str(sid)}
              for sid, c in fut_map.items()]
    with _OPT_MAP_LOCK:
        for sid, c in _OPT_MAP.items():
            instr.append({"ExchangeSegment": c["segment"], "SecurityId": str(sid)})
    return instr


# ── Tick handlers ─────────────────────────────────────────────────────────────────────────────────

def _handle_spot_tick(pkt: dict, spot_ids: dict[str, int]) -> None:
    """Push a spot IDX_I tick into spot_ticker._STORE."""
    import app.spot_ticker as _st

    sec = pkt["security_id"]
    ltp = pkt.get("ltp")
    if ltp is None or ltp <= 0:
        return

    # VIX tick — patch vix sub-dict across all symbols
    if sec == _VIX_SCRIP:
        open_px = pkt.get("open") or ltp
        chg = (ltp - open_px) if open_px else 0.0
        pct = (chg / open_px * 100.0) if open_px else 0.0
        vix_dict = {"last": ltp, "change": chg, "pct_change": pct}
        for sym in spot_ids:
            rec = _st._STORE.get(sym)
            if rec and rec.get("ohlc"):
                rec["ohlc"]["vix"] = vix_dict
        return

    sym = next((k for k, v in spot_ids.items() if v == sec), None)
    if sym is None:
        return

    import config as _cfg

    existing_ohlc = (_st._STORE.get(sym) or {}).get("ohlc") or {}
    prev_close = pkt.get("prev_close") or existing_ohlc.get("prev_close")
    raw_open = pkt.get("open")
    try:
        pkt_open = float(raw_open) if raw_open is not None else 0.0
    except (TypeError, ValueError):
        pkt_open = 0.0
    try:
        existing_open = float(existing_ohlc.get("open") or 0.0)
    except (TypeError, ValueError):
        existing_open = 0.0
    # Never invent day-open from LTP during cash pre-open (09:00–09:15).
    if pkt_open > 0:
        open_px = pkt_open
    elif existing_open > 0:
        open_px = existing_open
    elif _cfg.is_market_open():
        open_px = ltp
    else:
        open_px = 0.0
    high_px = pkt.get("high") or existing_ohlc.get("high")
    low_px = pkt.get("low") or existing_ohlc.get("low")

    if high_px is not None and ltp > high_px:
        high_px = ltp
    if low_px is not None and ltp < low_px:
        low_px = ltp

    ohlc = {
        "ltp":        ltp,
        "open":       open_px,
        "high":       high_px or ltp,
        "low":        low_px or ltp,
        "prev_close": prev_close or ltp,
        "as_of":      datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
    }
    # Preserve existing VIX so it's not wiped on next spot tick
    if existing_ohlc.get("vix"):
        ohlc["vix"] = existing_ohlc["vix"]

    global _LAST_IDX_MONO
    _st.push_ws_tick(sym, ohlc=ohlc)
    _STATUS["ws_symbol_ticks"][sym] = _STATUS["ws_symbol_ticks"].get(sym, 0) + 1
    _STATUS["last_tick_epoch"] = int(time.time())
    _STATUS["last_idx_tick_epoch"] = int(time.time())
    _LAST_IDX_MONO = time.monotonic()

    # Cash-index bars for strike S/R (never futures tape).
    try:
        from sentinel.feed.live import push_cash_tick_to_sentinel
        push_cash_tick_to_sentinel(
            {
                "ltp": float(ltp),
                "ltt": pkt.get("ltt"),
                "volume": pkt.get("volume"),
                "ltq": pkt.get("ltq") or 1,
            },
            sym,
        )
    except Exception:
        log.warning("cash tick → sentinel failed for %s", sym, exc_info=True)

    # Keep ATM option legs subscribed at Full tier when spot crosses a strike step
    if _cfg.is_market_open():
        win = _ACTIVE_WINDOW.get(sym, "current_week")
        exp = _expiry_for_window_safe(sym, win)
        state_key = (sym, exp)
        prev_atm = _ATM_SUB_STATE.get(state_key)
        step = float(_cfg.strike_step_for(sym))
        if prev_atm is None or abs(float(ltp) - prev_atm) >= (step * 0.6):
            if time.time() >= _ATM_RETRY_AT.get(state_key, 0.0):
                subscribe_atm_options_full(sym, float(ltp), expiry_iso=exp or None, window=win)


def _handle_fut_tick(pkt: dict, fut_map: dict[int, dict]) -> None:
    """Push a near-futures tick into spot_ticker._STORE.

    Full packets carry LTP + OI. OI-only packets (code 5) update OI on the
    last known LTP so Sentinel's aggregator keeps ``oi_fresh`` true.
    """
    import app.spot_ticker as _st

    sec = pkt["security_id"]
    info = fut_map.get(sec)
    if info is None:
        return

    sym = info["symbol"]
    existing_rec = _st._STORE.get(sym) or {}
    existing_ohlc = existing_rec.get("ohlc") or {}
    existing_fut = existing_rec.get("fut") or {}

    ltp = pkt.get("ltp")
    oi_only = pkt.get("code") == _RESP_OI or (ltp is None or ltp <= 0)
    if oi_only:
        oi = pkt.get("oi")
        if not oi:
            return
        ltp = existing_fut.get("price")
        if ltp is None or ltp <= 0:
            return
        fut = dict(existing_fut)
        fut["oi"] = oi
        fut["symbol"] = sym
        fut["expiry"] = info["expiry"]
        _st.push_ws_tick(sym, fut=fut)
        _STATUS["ws_symbol_ticks"][f"{sym}-FUT"] = _STATUS["ws_symbol_ticks"].get(f"{sym}-FUT", 0) + 1
        _STATUS["last_tick_epoch"] = int(time.time())
        try:
            from sentinel.feed.live import push_live_tick_to_sentinel
            push_live_tick_to_sentinel({**pkt, "ltp": ltp, "oi": oi, "oi_only": True}, sym)
        except Exception:
            pass
        return

    spot = existing_ohlc.get("ltp") or ltp
    fut_open = pkt.get("open") or existing_fut.get("open") or ltp
    chg = (ltp - fut_open) if fut_open else 0.0

    fut = {
        "symbol":  sym,
        "expiry":  info["expiry"],
        "price":   ltp,
        "open":    fut_open,
        "change":  chg,
        "oi":      pkt.get("oi") or existing_fut.get("oi"),
        "volume":  pkt.get("volume") or existing_fut.get("volume"),
        "spot":    spot,
    }
    _st.push_ws_tick(sym, fut=fut)
    _STATUS["ws_symbol_ticks"][f"{sym}-FUT"] = _STATUS["ws_symbol_ticks"].get(f"{sym}-FUT", 0) + 1
    _STATUS["last_tick_epoch"] = int(time.time())

    # Forward live tick directly to OrderFlow Sentinel
    try:
        from sentinel.feed.live import push_live_tick_to_sentinel
        push_live_tick_to_sentinel(pkt, sym)
    except Exception:
        pass

    # Forward Full-tier depth + LTQ print to Orderbook Heatmap
    if pkt.get("code") == _RESP_FULL:
        try:
            from data.dhan_feed import ltt_to_epoch
            from app.orderbook_tape import fut_instrument_key, record_depth_tick, record_trade_print

            fkey = fut_instrument_key(sym)
            ep = ltt_to_epoch(pkt.get("ltt"))
            record_trade_print(
                fkey, sym, ltp=ltp, ltq=pkt.get("ltq"),
                bid=pkt.get("bid"), ask=pkt.get("ask"), epoch=ep,
            )
            if pkt.get("bids") or pkt.get("asks"):
                record_depth_tick(
                    fkey, sym,
                    bids=pkt.get("bids"), asks=pkt.get("asks"),
                    ltp=ltp, tot_buy_qty=pkt.get("buy_qty"), tot_sell_qty=pkt.get("sell_qty"),
                    depth_levels=5, epoch=ep,
                )
            from app.footprint import record_footprint_tick
            record_footprint_tick(
                fkey, sym,
                ltp=ltp, ltq=pkt.get("ltq"), volume=pkt.get("volume"),
                bid=pkt.get("bid"), ask=pkt.get("ask"), epoch=ep,
            )
        except Exception:
            log.warning("orderflow/footprint fut forward failed for %s", sym, exc_info=True)


def _handle_opt_tick(pkt: dict, info: dict) -> None:
    """Push an option contract tick into spot_ticker._STORE_OPTIONS."""
    import app.spot_ticker as _st
    _st.push_ws_option_tick(info["symbol"], info["strike"], info["side"], pkt)
    opt_key = f"{info['symbol']}-{int(info['strike'])}-{info['side']}"
    _STATUS["ws_symbol_ticks"][opt_key] = _STATUS["ws_symbol_ticks"].get(opt_key, 0) + 1
    _STATUS["last_tick_epoch"] = int(time.time())

    if pkt.get("code") == _RESP_FULL and pkt.get("ltp"):
        try:
            from data.dhan_feed import ltt_to_epoch
            from app.orderbook_tape import opt_instrument_key, record_depth_tick, record_trade_print

            sym = info["symbol"]
            okey = opt_instrument_key(sym, info["strike"], info["side"], expiry=info.get("expiry"))
            ep = ltt_to_epoch(pkt.get("ltt"))
            record_trade_print(
                okey, sym, ltp=pkt.get("ltp"), ltq=pkt.get("ltq"),
                bid=pkt.get("bid"), ask=pkt.get("ask"), epoch=ep,
            )
            if pkt.get("bids") or pkt.get("asks"):
                record_depth_tick(
                    okey, sym,
                    bids=pkt.get("bids"), asks=pkt.get("asks"),
                    ltp=pkt.get("ltp"), tot_buy_qty=pkt.get("buy_qty"), tot_sell_qty=pkt.get("sell_qty"),
                    depth_levels=5, epoch=ep,
                )
            from app.footprint import record_footprint_tick
            record_footprint_tick(
                okey, sym,
                ltp=pkt.get("ltp"), ltq=pkt.get("ltq"), volume=pkt.get("volume"),
                bid=pkt.get("bid"), ask=pkt.get("ask"), epoch=ep,
            )
        except Exception:
            log.warning("orderflow/footprint opt forward failed for %s", opt_key, exc_info=True)


def frame_silence_exceeded(
    last_frame_mono: float,
    now_mono: float,
    *,
    session_open: bool,
    limit_s: float = FRAME_SILENCE_RECONNECT_S,
) -> bool:
    """True when the continuous session is open and no data frame arrived for ``limit_s``.

    Off-session silence is normal (the exchange sends nothing), so it never trips.
    """
    return bool(session_open) and (now_mono - last_frame_mono) >= float(limit_s)


def idx_silence_exceeded(
    last_idx_mono: float,
    now_mono: float,
    *,
    session_open: bool,
    limit_s: float = IDX_SILENCE_RECONNECT_S,
    last_reconnect_mono: float | None = None,
    cooldown_s: float = IDX_SILENCE_COOLDOWN_S,
) -> bool:
    """True when the continuous session is open and no IDX_I cash tick arrived for ``limit_s``.

    Catches partial upstream stalls where FNO futures/options keep ticking on the
    same socket while cash index spots (NIFTY/BANKNIFTY/SENSEX) go dark (24-Dec).
    Within ``cooldown_s`` of the previous IDX-silence reconnect it stays False.
    """
    if last_reconnect_mono is not None and (now_mono - last_reconnect_mono) < float(cooldown_s):
        return False
    return bool(session_open) and (now_mono - last_idx_mono) >= float(limit_s)


# ── Main WS run loop ─────────────────────────────────────────────────────────────────────────────

def _run(symbols: tuple[str, ...]) -> None:
    """Background daemon thread: connect → subscribe → decode → push. Reconnects on any drop."""
    global _LAST_IDX_RECONNECT_MONO
    import websocket  # websocket-client

    spot_ids = {k: v for k, v in _SPOT_SCRIPS.items() if k in symbols}
    _STATUS["started_at"] = time.time()
    fast_drops = 0

    while not _STOP.is_set():
        # Re-resolve futures map each reconnect attempt (handles daily roll)
        fut_map = _resolve_futures_map(symbols)
        all_instr = _build_instrument_list(spot_ids, fut_map)

        if not all_instr:
            _STATUS["ws_error"] = "no instruments resolved — retrying in 30s"
            _STATUS["ws_connected"] = False
            _STOP.wait(30)
            continue

        with _OPT_MAP_LOCK:
            for it in all_instr:
                if it["ExchangeSegment"] in ("NSE_FNO", "BSE_FNO"):
                    try:
                        sid_i = int(it["SecurityId"])
                        if sid_i in _OPT_MAP:
                            _SUBSCRIBED_OPT_TIERS[sid_i] = int(_OPT_MAP[sid_i].get("tier") or _SUB_QUOTE)
                    except Exception:
                        pass

        import config
        # Spot/VIX from cash pre-open (09:00). Continuous FnO (09:15) is separate.
        if not config.is_spot_ingest_open():
            _STATUS["ws_connected"] = False
            _STATUS["ws_error"] = "Spot ingest asleep (pre-open 09:00 – FNO close)"
            _STOP.wait(15)
            continue

        continuous_open = config.is_market_open()

        try:
            from data.dhan import _secret, token_status
            token = _secret("DHAN_ACCESS_TOKEN", ".dhan_token")
            client = _secret("DHAN_CLIENT_ID", ".dhan_client_id")
            if not token or not client:
                _STATUS["ws_error"] = "missing Dhan credentials — retrying in 30s"
                _STATUS["ws_connected"] = False
                _RECONNECT.wait(30)
                _RECONNECT.clear()
                continue
            ts = token_status()
            if ts.get("expired") is True and not ts.get("malformed"):
                _STATUS["ws_error"] = "Dhan token expired — retrying in 30s"
                _STATUS["ws_connected"] = False
                _RECONNECT.wait(30)
                _RECONNECT.clear()
                continue

            url = f"{_FEED_URL}?version=2&token={token}&clientId={client}&authType=2"
            ws = websocket.create_connection(url, timeout=12)
        except RuntimeError as e:
            _STATUS["ws_error"] = str(e)
            _STATUS["ws_connected"] = False
            _RECONNECT.wait(30)
            _RECONNECT.clear()
            continue
        except Exception as e:  # noqa: BLE001
            status_code = getattr(e, "status_code", None)
            _STATUS["ws_error"] = (
                f"connect: HTTP {status_code}" if status_code else f"connect: {type(e).__name__}"
            )
            _STATUS["ws_connected"] = False
            wait_s = 30 if status_code in (401, 403, 429) else 5
            _RECONNECT.wait(wait_s)
            _RECONNECT.clear()
            continue

        # Spots / VIX on Quote from 09:00. Futures Full + FNO options only after
        # continuous open (09:15) — futures are dark in the cash auction.
        fut_sec_set = set(fut_map.keys())
        fut_instr = [it for it in all_instr if int(it["SecurityId"]) in fut_sec_set]
        spot_quote_instr = [
            {"ExchangeSegment": _IDX_SEG, "SecurityId": str(sid)}
            for sid in list(spot_ids.values()) + [_VIX_SCRIP]
        ]
        with _OPT_MAP_LOCK:
            opt_quote_instr = [
                {"ExchangeSegment": c["segment"], "SecurityId": str(sid)}
                for sid, c in _OPT_MAP.items() if int(c.get("tier") or _SUB_QUOTE) == _SUB_QUOTE
            ] if continuous_open else []
            opt_full_instr = [
                {"ExchangeSegment": c["segment"], "SecurityId": str(sid)}
                for sid, c in _OPT_MAP.items() if int(c.get("tier") or _SUB_QUOTE) == _SUB_FULL
            ] if continuous_open else []
        quote_instr = spot_quote_instr + opt_quote_instr
        full_instr = fut_instr + opt_full_instr
        fno_subscribed = False

        try:
            if quote_instr:
                ws.send(json.dumps({
                    "RequestCode": _SUB_QUOTE,
                    "InstrumentCount": len(quote_instr),
                    "InstrumentList": quote_instr,
                }))
            if continuous_open and full_instr:
                ws.send(json.dumps({
                    "RequestCode": _SUB_FULL,
                    "InstrumentCount": len(full_instr),
                    "InstrumentList": full_instr,
                }))
                fno_subscribed = True
                _sync_depth20_instruments(fut_map)
        except Exception as e:  # noqa: BLE001
            _STATUS["ws_error"] = f"subscribe: {type(e).__name__}"
            _STATUS["ws_connected"] = False
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass
            _STOP.wait(5)
            continue

        _STATUS["ws_connected"] = True
        _STATUS["ws_error"] = (
            None if continuous_open else "Pre-open: index spot/VIX only (futures from 09:15)"
        )
        conn_started = time.monotonic()
        last_frame_mono = conn_started
        open_since_mono: float | None = None  # first moment this connection saw the session open
        ws.settimeout(1.0)

        spot_sec_set = set(spot_ids.values()) | {_VIX_SCRIP}
        conn_mono = time.monotonic()

        try:
            while not _STOP.is_set():
                if _RECONNECT.is_set():
                    _STATUS["ws_error"] = "Reconnecting after token refresh"
                    break
                if not config.is_spot_ingest_open():
                    _STATUS["ws_error"] = "Spot ingest asleep (pre-open 09:00 – FNO close)"
                    break

                # Silence counts only from when the session opened on this connection, so a
                # quiet pre-open auction cannot trip the watchdog at 09:15.
                session_open = config.is_market_open()
                if session_open and open_since_mono is None:
                    open_since_mono = time.monotonic()
                now_mono = time.monotonic()
                silence_from = max(last_frame_mono, open_since_mono or 0.0)
                if frame_silence_exceeded(
                    silence_from, now_mono, session_open=session_open,
                ):
                    quiet_s = now_mono - silence_from
                    _STATUS["silent_reconnects"] = int(_STATUS.get("silent_reconnects") or 0) + 1
                    _STATUS["last_silent_reconnect_epoch"] = int(time.time())
                    _STATUS["ws_error"] = f"Silent socket: no frames for {quiet_s:.0f}s, reconnecting"
                    log.warning(
                        "Dhan feed silent for %.0fs in the continuous session (reconnect #%d)",
                        quiet_s, _STATUS["silent_reconnects"],
                    )
                    break

                idx_silence_from = max(_LAST_IDX_MONO, conn_mono, open_since_mono or 0.0)
                if idx_silence_exceeded(
                    idx_silence_from, now_mono, session_open=session_open,
                    last_reconnect_mono=_LAST_IDX_RECONNECT_MONO,
                ):
                    _LAST_IDX_RECONNECT_MONO = now_mono
                    idx_quiet_s = now_mono - idx_silence_from
                    _STATUS["idx_silent_reconnects"] = int(_STATUS.get("idx_silent_reconnects") or 0) + 1
                    _STATUS["last_idx_silent_reconnect_epoch"] = int(time.time())
                    _STATUS["ws_error"] = f"Silent IDX_I: no cash index ticks for {idx_quiet_s:.0f}s, reconnecting"
                    log.warning(
                        "Dhan IDX_I cash feed silent for %.0fs while socket open (reconnect #%d)",
                        idx_quiet_s, _STATUS["idx_silent_reconnects"],
                    )
                    break

                # Connected in the auction: add futures/options once continuous open hits.
                if not fno_subscribed and config.is_market_open():
                    try:
                        with _OPT_MAP_LOCK:
                            late_opt_q = [
                                {"ExchangeSegment": c["segment"], "SecurityId": str(sid)}
                                for sid, c in _OPT_MAP.items() if int(c.get("tier") or _SUB_QUOTE) == _SUB_QUOTE
                            ]
                            late_opt_f = [
                                {"ExchangeSegment": c["segment"], "SecurityId": str(sid)}
                                for sid, c in _OPT_MAP.items() if int(c.get("tier") or _SUB_QUOTE) == _SUB_FULL
                            ]
                        if late_opt_q:
                            ws.send(json.dumps({
                                "RequestCode": _SUB_QUOTE,
                                "InstrumentCount": len(late_opt_q),
                                "InstrumentList": late_opt_q,
                            }))
                        late_full = fut_instr + late_opt_f
                        if late_full:
                            ws.send(json.dumps({
                                "RequestCode": _SUB_FULL,
                                "InstrumentCount": len(late_full),
                                "InstrumentList": late_full,
                            }))
                        _sync_depth20_instruments(fut_map)
                        fno_subscribed = True
                        _STATUS["ws_error"] = None
                    except Exception as e:  # noqa: BLE001
                        _STATUS["ws_error"] = f"fno-subscribe: {type(e).__name__}"
                        break

                # Process dynamic option subscriptions only in continuous session
                if config.is_market_open() and _PENDING_OPT_SUBS:
                    with _OPT_MAP_LOCK:
                        pending = list(_PENDING_OPT_SUBS)
                        _PENDING_OPT_SUBS.clear()
                    by_tier: dict[int, list[dict]] = {}
                    for sub_tier, item in pending:
                        by_tier.setdefault(int(sub_tier), []).append(item)
                    for sub_tier, to_sub in by_tier.items():
                        try:
                            ws.send(json.dumps({
                                "RequestCode": sub_tier,
                                "InstrumentCount": len(to_sub),
                                "InstrumentList": to_sub,
                            }))
                            for item in to_sub:
                                _SUBSCRIBED_OPT_TIERS[int(item["SecurityId"])] = sub_tier
                        except Exception:
                            pass
                elif _PENDING_OPT_SUBS and not config.is_market_open():
                    # Do not drain the queue before 09:15 — retry after continuous open.
                    pass

                try:
                    opcode, frame = ws.recv_data()
                except websocket.WebSocketTimeoutException:
                    continue
                except Exception:  # noqa: BLE001
                    break

                if opcode == websocket.ABNF.OPCODE_CLOSE:
                    break

                last_frame_mono = time.monotonic()

                if not isinstance(frame, (bytes, bytearray)) or len(frame) < _HEADER_LEN:
                    continue

                pkt = _decode_packet(bytes(frame))
                if pkt is None:
                    continue

                sec = pkt.get("security_id", 0)
                if sec in spot_sec_set:
                    if pkt.get("ltp"):
                        _handle_spot_tick(pkt, spot_ids)
                elif fno_subscribed and sec in fut_map:
                    _handle_fut_tick(pkt, fut_map)
                elif fno_subscribed and sec in _OPT_MAP:
                    if pkt.get("ltp"):
                        _handle_opt_tick(pkt, _OPT_MAP[sec])

        except Exception:  # noqa: BLE001
            pass
        finally:
            _STATUS["ws_connected"] = False
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

        if not _STOP.is_set():
            # Token refresh reconnects immediately; otherwise ramp backoff on rapid server closes.
            if _RECONNECT.is_set():
                fast_drops = 0
                _RECONNECT.clear()
            else:
                alive_s = time.monotonic() - conn_started
                fast_drops = 0 if alive_s >= 15.0 else (fast_drops + 1)
                backoff_s = (3, 8, 18, 30)[min(fast_drops, 3)]
                _RECONNECT.wait(backoff_s)
                if _RECONNECT.is_set():
                    fast_drops = 0
                    _RECONNECT.clear()


# ── Public API ───────────────────────────────────────────────────────────────────────────────────

def _this_process_owns_feed() -> bool:
    """Ingest (or a combined process) owns the Dhan socket. EXTERNAL serve must not open a second one."""
    from sentinel.storage.db import sentinel_writes_allowed
    return sentinel_writes_allowed()


def ensure_running(symbols: tuple[str, ...] = ("NIFTY", "BANKNIFTY", "SENSEX")) -> None:
    """Start the WS feed thread if it isn't already alive. Idempotent — safe on every Streamlit
    repaint. The thread is a daemon so it dies when the process exits.

    A read-only serve process returns without starting. On 1 Dec that process
    opened its own socket, received the futures ticks, and then failed every
    sentinel write, so the tape and the idea VWAP never landed.
    """
    global _THREAD
    if not _this_process_owns_feed():
        return
    # Warm scrip master + futures map before the first reconnect so Full FUT
    # subscribe is not blocked on a cold CDN/TLS hit at 09:15.
    try:
        warm_futures_map(symbols)
    except Exception:  # noqa: BLE001
        log.exception("pre-start futures map warm failed")
    with _THREAD_LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        _STOP.clear()
        _RECONNECT.clear()
        _THREAD = threading.Thread(
            target=_run,
            args=(symbols,),
            name="ws-spot-feed",
            daemon=True,
        )
        _THREAD.start()
    try:
        from data.dhan_depth20 import ensure_running as _d20_run
        _d20_run()
    except Exception:
        pass


def stop() -> None:
    """Ask the WS feed thread to exit cleanly. Safe to call multiple times."""
    _STOP.set()
    _RECONNECT.set()  # wake any reconnect wait
    try:
        from data.dhan_depth20 import stop as _d20_stop
        _d20_stop()
    except Exception:
        pass


def request_reconnect(reason: str = "token_refresh") -> None:
    """Drop the open socket so the loop reconnects with a fresh token.

    Safe when the feed is not running — starts the thread so the next connect
    reads the token from disk. Does not tear the process down.
    """
    _RECONNECT.set()
    try:
        from data.dhan_depth20 import request_reconnect as _d20_reconn
        _d20_reconn()
    except Exception:
        pass
    _STATUS["ws_error"] = f"Reconnect requested ({reason})"
    if _THREAD is None or not _THREAD.is_alive():
        # Do not start a socket in a process that does not own the feed.
        # Ingest reads the token from disk on its own reconnect.
        if not _this_process_owns_feed():
            return
        ensure_running()


def reconnect_if_silent(
    now: float | None = None,
    *,
    silence_s: float = STALE_FEED_SILENCE_S,
    cooldown_s: float = STALE_FEED_COOLDOWN_S,
) -> bool:
    """Reconnect a connected-but-silent socket during market hours (CI-0030).

    Never marks the feed live. If ticks do not resume, readiness stays FEED_DOWN
    with feed_age_*. Returns True when a reconnect was requested.
    """
    import config

    if not _this_process_owns_feed():
        return False
    if not config.is_market_open():
        return False
    if not _STATUS.get("ws_connected"):
        return False
    last = _STATUS.get("last_tick_epoch")
    if last is None:
        return False
    wall = float(now if now is not None else time.time())
    age = wall - float(last)
    if age <= float(silence_s):
        return False
    prev = _STATUS.get("last_stale_feed_reconnect_epoch")
    if prev is not None and (wall - float(prev)) < float(cooldown_s):
        return False
    _STATUS["last_stale_feed_reconnect_epoch"] = wall
    _STATUS["stale_feed_reconnects"] = int(_STATUS.get("stale_feed_reconnects") or 0) + 1
    _STATUS["feed_recovery_armed"] = True
    log.warning(
        "stale_feed watchdog: connected but silent age=%.0fs — request_reconnect",
        age,
    )
    request_reconnect("stale_feed")
    return True


def maybe_heal_tapes_after_feed_recovery(
    now: float | None = None,
    *,
    stale_arm_s: float = 30.0,
    cooldown_s: float = FEED_RECOVERY_HEAL_COOLDOWN_S,
    trail_ok: int = FEED_RECOVERY_TRAIL_OK,
    retry_budget: int = FEED_RECOVERY_RETRY_BUDGET,
) -> bool:
    """After FEED_DOWN clears, force charts sync per FUT until tip healed (14-Dec).

    Arms while tick age exceeds ``stale_arm_s`` (FEED_STALE_S). When ticks are
    live again, schedules ``sync_live_session(force=True)`` for NF/BN/SX-FUT.
    Stays armed until every FUT has a measured trailing gap &lt; ``trail_ok``, or
    ``retry_budget`` attempts are exhausted (fail loud). Cooldown stamps only
    after that outcome — never on schedule alone (Bugbot).
    """
    import config

    if not _this_process_owns_feed():
        return False
    if not config.is_market_open(include_fno_extended=True):
        return False
    wall = float(now if now is not None else time.time())
    last = _STATUS.get("last_tick_epoch")
    age = (wall - float(last)) if last is not None else None
    if age is not None and age > float(stale_arm_s):
        _STATUS["feed_recovery_armed"] = True
        _STATUS["feed_recovery_attempts"] = 0
        return False
    if not _STATUS.get("feed_recovery_armed"):
        return False
    if not is_ws_live(max_silence_s=min(15.0, float(stale_arm_s))):
        return False
    if _STATUS.get("feed_recovery_in_flight"):
        return False
    prev = _STATUS.get("last_feed_recovery_heal_epoch")
    if prev is not None and (wall - float(prev)) < float(cooldown_s):
        return False
    attempts = int(_STATUS.get("feed_recovery_attempts") or 0) + 1
    _STATUS["feed_recovery_attempts"] = attempts
    _STATUS["feed_recovery_in_flight"] = True
    log.warning(
        "feed recovered — scheduling forced FUT charts sync (attempt %d/%d)",
        attempts, retry_budget,
    )
    try:
        from app.obs import event
        event(
            "feed.recovery_tape_heal",
            level="WARNING",
            ok=True,
            workflow="sentinel",
            attempt=attempts,
            message="post-FEED_DOWN forced charts sync scheduled",
        )
    except Exception:
        pass

    def _run() -> None:
        all_healed = True
        try:
            from sentinel.feed.live import (
                sync_live_sentinel_if_needed,
                trailing_1m_gap_minutes,
            )
            from sentinel.storage.db import list_recent_bars
        except Exception:
            log.exception("feed recovery heal: sentinel import failed")
            _STATUS["feed_recovery_in_flight"] = False
            # Keep armed so the next beat can retry.
            return
        for iid, sym in _FEED_RECOVERY_INSTRUMENTS:
            try:
                ok = sync_live_sentinel_if_needed(iid, sym, force=True)
                trail = None
                try:
                    bars = list_recent_bars(
                        iid, timeframe="1m", limit=30,
                        session_only=True, _auto_populate=False,
                    )
                    trail = trailing_1m_gap_minutes(bars) if bars else None
                except Exception:
                    trail = None
                # Measured tip only — trail None is fail-loud (Bugbot).
                healed = bool(ok) and trail is not None and int(trail) < int(trail_ok)
                if not healed:
                    all_healed = False
                log.warning(
                    "feed recovery sync %s ok=%s trailing_gap=%s healed=%s",
                    iid, ok, trail, healed,
                )
                try:
                    from app.obs import event
                    event(
                        "feed.recovery_sync",
                        level="INFO" if healed else "WARNING",
                        ok=healed,
                        workflow="sentinel",
                        symbol=sym,
                        instrument_id=iid,
                        trailing_gap_min=trail,
                        message=(
                            "charts sync after FEED_DOWN"
                            if healed
                            else "charts sync incomplete after FEED_DOWN"
                        ),
                    )
                except Exception:
                    pass
            except Exception:
                all_healed = False
                log.exception("feed recovery sync failed for %s", iid)

        _STATUS["feed_recovery_in_flight"] = False
        if all_healed:
            _STATUS["feed_recovery_armed"] = False
            _STATUS["last_feed_recovery_heal_epoch"] = time.time()
            _STATUS["feed_recovery_attempts"] = 0
            log.warning("feed recovery tape heal complete (all FUT tips ok)")
            return
        if attempts >= int(retry_budget):
            _STATUS["feed_recovery_armed"] = False
            _STATUS["last_feed_recovery_heal_epoch"] = time.time()
            _STATUS["feed_recovery_attempts"] = 0
            log.error(
                "feed recovery tape heal exhausted %d attempts — fail loud "
                "(silence resync may continue)",
                attempts,
            )
            try:
                from app.obs import event
                event(
                    "feed.recovery_tape_heal_exhausted",
                    level="ERROR",
                    ok=False,
                    workflow="sentinel",
                    attempt=attempts,
                    message="post-FEED_DOWN charts heal budget spent; tip still thin",
                )
            except Exception:
                pass
            return
        # Keep armed; stamp a short cool via last_heal so we do not spin every beat.
        _STATUS["last_feed_recovery_heal_epoch"] = time.time()
        log.warning(
            "feed recovery incomplete — stay armed for retry %d/%d after cool",
            attempts + 1, retry_budget,
        )

    threading.Thread(
        target=_run, name="feed-recovery-tape-heal", daemon=True,
    ).start()
    return True


def is_ws_live(max_silence_s: float = 10.0) -> bool:
    """True when the socket is connected AND a tick arrived within ``max_silence_s`` seconds
    (trade ticks stop outside 09:15–15:30 IST, so we detect market-hours gap)."""
    last = _STATUS.get("last_tick_epoch")
    if last is None:
        return False
    return _STATUS.get("ws_connected", False) and (time.time() - last) < max_silence_s


def get_status() -> dict:
    """Snapshot of feed health for the dashboard status bar."""
    last = _STATUS.get("last_tick_epoch")
    ticks = dict(_STATUS.get("ws_symbol_ticks", {}))
    fut_ticks = {k: v for k, v in ticks.items() if str(k).endswith("-FUT")}
    return {
        "ws_connected": _STATUS.get("ws_connected", False),
        "ws_error": _STATUS.get("ws_error"),
        "ws_symbol_ticks": ticks,
        "fut_map_n": len(_FUT_MAP),
        "fut_tick_keys": sorted(fut_ticks.keys()),
        "last_tick_age_s": round(time.time() - last, 1) if last else None,
        "is_live": is_ws_live(),
        "silent_reconnects": int(_STATUS.get("silent_reconnects") or 0),
        "last_silent_reconnect_epoch": _STATUS.get("last_silent_reconnect_epoch"),
        "idx_silent_reconnects": int(_STATUS.get("idx_silent_reconnects") or 0),
        "last_idx_silent_reconnect_epoch": _STATUS.get("last_idx_silent_reconnect_epoch"),
        "last_idx_tick_epoch": _STATUS.get("last_idx_tick_epoch"),
        "stale_feed_reconnects": int(_STATUS.get("stale_feed_reconnects") or 0),
        "last_stale_feed_reconnect_epoch": _STATUS.get("last_stale_feed_reconnect_epoch"),
        "feed_recovery_armed": bool(_STATUS.get("feed_recovery_armed")),
        "last_feed_recovery_heal_epoch": _STATUS.get("last_feed_recovery_heal_epoch"),
        "feed_recovery_attempts": int(_STATUS.get("feed_recovery_attempts") or 0),
        "feed_recovery_in_flight": bool(_STATUS.get("feed_recovery_in_flight")),
    }

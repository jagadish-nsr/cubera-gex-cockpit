"""data/pre_post_market.py — Pre-Open & Post-Market Microstructure Data Pipeline.

Implements:
1. Pre-Open Session Discovery (09:00–09:15 IST):
   - Adaptive 3s retry starting at 09:07:30 IST until equilibrium price is discovered (09:08:00–09:12:00)
   - Opening Gap calculation (points & percentage vs previous close)
   - Pre-Bell Option MTM shock pricing & Gamma Wall breach diagnosis
   - Morning Chime Bell audio trigger
2. Post-Market Session Analysis (15:30–16:00 IST):
   - F&O Extended Session monitoring (15:30–15:40 IST)
   - Cash Closing Auction Session (CAS) 30-min VWAP settlement capture
   - Distance of the official settle to the nearer gamma strike. That distance is a location, not a hedge score.
   - Settlement divergence versus the 15:30 continuous close
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import textwrap
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
DB_PATH = Path("data/journal/market_snapshot.db")
_DB_LOCK = threading.Lock()

# In-memory session caches
_PRE_MARKET_CACHE: dict[str, dict] = {}     # symbol -> pre-market state dict
_POST_MARKET_CACHE: dict[str, dict] = {}    # symbol -> post-market state dict
_CHIME_TRIGGERED_DAYS: set[tuple[str, str]] = set()  # (symbol, "YYYY-MM-DD")
_BOOK_WARNED: set[tuple[str, str, str]] = set()  # (symbol, "YYYY-MM-DD", reason): log once
_CACHE_LOCK = threading.Lock()
_PM_THREADS: dict[str, threading.Thread] = {}
_POST_THREADS: dict[str, threading.Thread] = {}
_POST_POLL_START_MIN = 15 * 60 + 30
_POST_POLL_END_MIN = 16 * 60 + 10
_PM_SCHEMA_READY_PATHS: set[str] = set()


def _get_db_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.row_factory = sqlite3.Row
    return conn


def init_pre_post_db() -> None:
    """Initialize persistent pre/post-market auction registry table."""
    path_key = str(DB_PATH.resolve())
    with _DB_LOCK:
        with _get_db_conn() as conn:
            _init_pre_post_on_conn(conn)
        _PM_SCHEMA_READY_PATHS.add(path_key)


def _init_pre_post_db_once() -> None:
    path_key = str(DB_PATH.resolve())
    if path_key in _PM_SCHEMA_READY_PATHS and DB_PATH.exists():
        return
    init_pre_post_db()


def _init_pre_post_on_conn(conn: sqlite3.Connection) -> None:
    if True:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS market_auctions_history (
                trade_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                phase_code TEXT,
                is_discovered INTEGER DEFAULT 0,
                discovered_spot REAL,
                prev_close REAL,
                gap_pts REAL,
                gap_pct REAL,
                gap_regime TEXT,
                regime_badge TEXT,
                regime_color TEXT,
                regime_briefing TEXT,
                favored_play TEXT,
                gap_fill_status TEXT DEFAULT 'UNFILLED',
                discovered_at TEXT,
                straddle_shock_pct REAL,
                atm_straddle_prev REAL,
                atm_straddle_projected REAL,
                option_shocks_json TEXT,
                post_market_settled INTEGER DEFAULT 0,
                settlement_spot REAL,
                last_continuous_spot REAL,
                settlement_divergence_pts REAL,
                pin_efficiency_pct REAL,
                pin_target_wall TEXT,
                settled_at TEXT,
                closing_cvd REAL,
                orderflow_bias TEXT,
                status_text TEXT,
                updated_at TEXT,
                day_range TEXT,
                net_change_pts REAL,
                net_change_pct REAL,
                next_key_levels TEXT,
                institutional_wrap TEXT,
                PRIMARY KEY (trade_date, symbol)
            )
        """)
        for col, col_type in [
            ("day_range", "TEXT"),
            ("net_change_pts", "REAL"),
            ("net_change_pct", "REAL"),
            ("next_key_levels", "TEXT"),
            ("institutional_wrap", "TEXT"),
            ("open_source", "TEXT"),
            ("opening_watch_json", "TEXT"),
            ("path_json", "TEXT"),
            ("thesis_outcome", "TEXT"),
            ("path_mfe_pts", "REAL"),
            ("path_mae_pts", "REAL"),
            ("path_efficiency_pct", "REAL"),
            ("path_scored_at", "TEXT"),
            ("path_score_detail_json", "TEXT"),
        ]:
            try:
                conn.execute(f"ALTER TABLE market_auctions_history ADD COLUMN {col} {col_type}")
            except Exception:
                pass
        conn.execute("CREATE INDEX IF NOT EXISTS idx_auctions_date_sym ON market_auctions_history(trade_date, symbol)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS premarket_path_events (
                trade_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                seq INTEGER NOT NULL,
                ts_ist TEXT,
                checkpoint TEXT NOT NULL,
                spot REAL,
                spot_vs_open_pts REAL,
                spot_vs_flip_pts REAL,
                spot_vs_cw_pts REAL,
                spot_vs_pw_pts REAL,
                gap_fill TEXT,
                inside_5m_envelope INTEGER,
                thesis_state TEXT,
                note TEXT,
                PRIMARY KEY (trade_date, symbol, seq)
            )
        """)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_pm_path_ckpt "
            "ON premarket_path_events(trade_date, symbol, checkpoint)"
        )
        conn.commit()


def save_opening_watch(symbol: str, watch: dict, trade_date: str | None = None) -> None:
    """Persist the first STAGED opening watch. Never overwrite after SUPERSEDED."""
    if not watch or not isinstance(watch, dict):
        return
    if str(watch.get("status") or "") != "STAGED":
        return
    try:
        _init_pre_post_db_once()
        sym = symbol.upper().strip()
        t_date = trade_date or datetime.now(IST).strftime("%Y-%m-%d")
        payload = json.dumps(watch)
        with _DB_LOCK, _get_db_conn() as conn:
            row = conn.execute(
                "SELECT opening_watch_json FROM market_auctions_history WHERE trade_date = ? AND symbol = ?",
                (t_date, sym),
            ).fetchone()
            if row is not None:
                existing = row["opening_watch_json"] if "opening_watch_json" in row.keys() else None
                if existing:
                    return  # first lock wins
                conn.execute(
                    "UPDATE market_auctions_history SET opening_watch_json = ?, updated_at = ? "
                    "WHERE trade_date = ? AND symbol = ?",
                    (payload, datetime.now(timezone.utc).isoformat(), t_date, sym),
                )
            else:
                conn.execute(
                    "INSERT INTO market_auctions_history (trade_date, symbol, opening_watch_json, updated_at, is_discovered) "
                    "VALUES (?, ?, ?, ?, 1)",
                    (t_date, sym, payload, datetime.now(timezone.utc).isoformat()),
                )
            conn.commit()
    except Exception as e:
        log.debug("Failed to save opening watch for %s: %s", symbol, e)


def persist_opening_watch_from_state(symbol: str, state: dict) -> dict | None:
    """Build + lock the first STAGED watch at discovery for every index.

    HTTP attach only runs for the desk's active symbol, so BN/Sensex used to
    discover without an opening_watch_json. Call this from the discovery path.
    """
    if not state or not isinstance(state, dict):
        return None
    if not (state.get("is_discovered") and float(state.get("discovered_spot") or 0) > 0):
        return None
    try:
        from analytics.pre_open_watch import build_pre_open_watch
        from analytics.premarket_path import reseal_discovery, seal_discovery
        watch = build_pre_open_watch(state, symbol=symbol, market_open=False)
        if watch.get("status") == "STAGED":
            save_opening_watch(symbol, watch, trade_date=state.get("date"))
        try:
            sealed = seal_discovery(symbol, state)
            # LTP → dhan-open upgrade: first seal was idempotent; rewrite DISCOVERY.
            if sealed is None:
                reseal_discovery(symbol, state)
        except Exception as seal_exc:
            log.debug("seal_discovery skipped for %s: %s", symbol, seal_exc)
        return watch
    except Exception as exc:
        log.debug("persist_opening_watch_from_state skipped for %s: %s", symbol, exc)
        return None


def save_pre_market_state(symbol: str, state: dict, shocks: dict | None = None) -> None:
    """Persist discovered pre-market equilibrium state into SQLite."""
    try:
        _init_pre_post_db_once()
        sym = symbol.upper().strip()
        trade_date = state.get("date") or datetime.now(IST).strftime("%Y-%m-%d")
        now_iso = datetime.now(timezone.utc).isoformat()

        straddle_shock = None
        straddle_prev = None
        straddle_proj = None
        shocks_json = None
        if shocks:
            straddle_shock = shocks.get("straddle_shock_pct")
            straddle_prev = shocks.get("atm_straddle_prev")
            straddle_proj = shocks.get("atm_straddle_projected")
            strikes = shocks.get("projected_strikes")
            if strikes:
                shocks_json = json.dumps(strikes)

        with _DB_LOCK, _get_db_conn() as conn:
            existing = conn.execute(
                "SELECT * FROM market_auctions_history WHERE trade_date = ? AND symbol = ?",
                (trade_date, sym),
            ).fetchone()
            ex = dict(existing) if existing else {}

            conn.execute("""
                INSERT OR REPLACE INTO market_auctions_history (
                    trade_date, symbol, phase_code, is_discovered, discovered_spot,
                    prev_close, gap_pts, gap_pct, gap_regime, regime_badge,
                    regime_color, regime_briefing, favored_play, gap_fill_status,
                    discovered_at, straddle_shock_pct, atm_straddle_prev, atm_straddle_projected,
                    option_shocks_json, post_market_settled, settlement_spot, last_continuous_spot,
                    settlement_divergence_pts, pin_efficiency_pct, pin_target_wall, settled_at,
                    closing_cvd, orderflow_bias, status_text, updated_at, open_source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                trade_date,
                sym,
                state.get("phase_code") or ex.get("phase_code"),
                1 if state.get("is_discovered") else (ex.get("is_discovered") or 0),
                state.get("discovered_spot") or ex.get("discovered_spot"),
                state.get("prev_close") or ex.get("prev_close"),
                state.get("gap_pts") if state.get("gap_pts") is not None else ex.get("gap_pts"),
                state.get("gap_pct") if state.get("gap_pct") is not None else ex.get("gap_pct"),
                state.get("gap_regime") or ex.get("gap_regime"),
                state.get("regime_badge") or ex.get("regime_badge"),
                state.get("regime_color") or ex.get("regime_color"),
                state.get("regime_briefing") or ex.get("regime_briefing"),
                state.get("favored_play") or ex.get("favored_play"),
                state.get("gap_fill_status") or ex.get("gap_fill_status") or "UNFILLED",
                state.get("discovered_at") or ex.get("discovered_at"),
                straddle_shock if straddle_shock is not None else ex.get("straddle_shock_pct"),
                straddle_prev if straddle_prev is not None else ex.get("atm_straddle_prev"),
                straddle_proj if straddle_proj is not None else ex.get("atm_straddle_projected"),
                shocks_json if shocks_json is not None else ex.get("option_shocks_json"),
                ex.get("post_market_settled", 0),
                ex.get("settlement_spot"),
                ex.get("last_continuous_spot"),
                ex.get("settlement_divergence_pts"),
                ex.get("pin_efficiency_pct"),
                ex.get("pin_target_wall"),
                ex.get("settled_at"),
                ex.get("closing_cvd"),
                ex.get("orderflow_bias"),
                state.get("status_text") or ex.get("status_text"),
                now_iso,
                state.get("open_source") or ex.get("open_source"),
            ))
            conn.commit()
    except Exception as e:
        log.debug(f"Failed to save pre-market state for {symbol}: {e}")


def shocks_usable(payload: dict | None) -> bool:
    """True when the ATM straddle matrix has a real prior print and at least one strike row.

    Zero / None / empty list are not usable. The card used to treat ``[]`` as present,
    wipe the table body, and leave the badge at "—".
    """
    if not payload or not isinstance(payload, dict):
        return False
    try:
        prev = float(payload.get("atm_straddle_prev") or 0.0)
    except (TypeError, ValueError):
        return False
    strikes = payload.get("projected_strikes")
    return prev > 0 and isinstance(strikes, list) and len(strikes) > 0


def sealed_shocks_from_record(rec: dict | None) -> dict | None:
    """Pull the first sealed Black-76 matrix from an auction row, or None."""
    if not rec:
        return None
    strikes = rec.get("projected_strikes")
    if not isinstance(strikes, list) or not strikes:
        raw = rec.get("option_shocks_json")
        if raw:
            try:
                strikes = json.loads(raw) if isinstance(raw, str) else raw
            except Exception:
                strikes = []
    payload = {
        "straddle_shock_pct": rec.get("straddle_shock_pct"),
        "atm_straddle_prev": rec.get("atm_straddle_prev"),
        "atm_straddle_projected": rec.get("atm_straddle_projected"),
        "projected_strikes": strikes if isinstance(strikes, list) else [],
        "shocks_sealed": True,
    }
    return payload if shocks_usable(payload) else None


def apply_sealed_shocks(state: dict, trade_date: str | None = None) -> dict:
    """Fill missing shocks on a discovered state from the sealed auction row.

    Discovery poller and mid-session IV gaps used to return a state with no matrix.
    The cockpit then redrew an empty table. First seal wins; this never invents.
    """
    if not state or not isinstance(state, dict):
        return state
    if shocks_usable(state):
        return state
    if not state.get("is_discovered"):
        return state
    try:
        rec = get_persisted_auction_record(
            str(state.get("symbol") or "NIFTY"),
            trade_date or state.get("date"),
        )
    except Exception:
        return state
    sealed = sealed_shocks_from_record(rec)
    if sealed is None:
        return state
    state["atm_straddle_prev"] = sealed["atm_straddle_prev"]
    state["atm_straddle_projected"] = sealed["atm_straddle_projected"]
    state["straddle_shock_pct"] = sealed["straddle_shock_pct"]
    state["projected_strikes"] = list(sealed["projected_strikes"])
    state["shocks_sealed"] = True
    return state


def _option_shocks_journal_path(symbol: str, trade_date: str) -> Path:
    return Path("data/journal/option_shocks") / f"{trade_date}_{symbol.upper()}.json"


def write_option_shocks_journal(symbol: str, shocks: dict, trade_date: str | None = None) -> Path | None:
    """First-write journal file for cross-ref. Never overwrites a sealed day."""
    if not shocks_usable(shocks):
        return None
    try:
        sym = symbol.upper().strip()
        t_date = trade_date or datetime.now(IST).strftime("%Y-%m-%d")
        path = _option_shocks_journal_path(sym, t_date)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            return path
        payload = {
            "symbol": sym,
            "trade_date": t_date,
            "sealed_at": datetime.now(timezone.utc).isoformat(),
            "atm_straddle_prev": shocks.get("atm_straddle_prev"),
            "atm_straddle_projected": shocks.get("atm_straddle_projected"),
            "straddle_shock_pct": shocks.get("straddle_shock_pct"),
            "atm_strike": shocks.get("atm_strike"),
            "discovered_spot": shocks.get("discovered_spot"),
            "prev_close": shocks.get("prev_close"),
            "gap_pts": shocks.get("gap_pts"),
            "narrative": shocks.get("narrative"),
            "projected_strikes": list(shocks.get("projected_strikes") or []),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)
        return path
    except Exception as e:
        log.debug("option shocks journal failed for %s: %s", symbol, e)
        return None


def save_option_shocks(symbol: str, shocks: dict, trade_date: str | None = None) -> None:
    """Persist Black-76 option shocks into the auction row, cache, and journal file.

    First usable seal wins (COALESCE / journal no-overwrite). Empty payloads are
    refused. Discovery used to skip save when IV was not passed on the poller path;
    the auction UPDATE alone also silently no-oped when the row was not yet written.
    """
    if not shocks_usable(shocks):
        return
    try:
        _init_pre_post_db_once()
        sym = symbol.upper().strip()
        t_date = trade_date or datetime.now(IST).strftime("%Y-%m-%d")
        now_iso = datetime.now(timezone.utc).isoformat()

        straddle_shock = shocks.get("straddle_shock_pct")
        straddle_prev = shocks.get("atm_straddle_prev")
        straddle_proj = shocks.get("atm_straddle_projected")
        strikes = list(shocks.get("projected_strikes") or [])
        shocks_json = json.dumps(strikes)

        with _DB_LOCK, _get_db_conn() as conn:
            cur = conn.execute("""
                UPDATE market_auctions_history
                SET straddle_shock_pct = COALESCE(?, straddle_shock_pct),
                    atm_straddle_prev = COALESCE(?, atm_straddle_prev),
                    atm_straddle_projected = COALESCE(?, atm_straddle_projected),
                    option_shocks_json = COALESCE(?, option_shocks_json),
                    updated_at = ?
                WHERE trade_date = ? AND symbol = ?
            """, (straddle_shock, straddle_prev, straddle_proj, shocks_json, now_iso, t_date, sym))
            if cur.rowcount == 0:
                # Auction row not sealed yet (attach raced ahead of save_pre_market_state).
                conn.execute("""
                    INSERT INTO market_auctions_history (
                        trade_date, symbol, is_discovered, straddle_shock_pct,
                        atm_straddle_prev, atm_straddle_projected, option_shocks_json,
                        updated_at, gap_fill_status
                    ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, 'UNFILLED')
                """, (t_date, sym, straddle_shock, straddle_prev, straddle_proj, shocks_json, now_iso))
            conn.commit()

        with _CACHE_LOCK:
            cached = _PRE_MARKET_CACHE.get(sym)
            if cached and cached.get("date") == t_date and not shocks_usable(cached):
                cached["straddle_shock_pct"] = straddle_shock
                cached["atm_straddle_prev"] = straddle_prev
                cached["atm_straddle_projected"] = straddle_proj
                cached["projected_strikes"] = strikes
                cached["shocks_sealed"] = True

        write_option_shocks_journal(sym, shocks, trade_date=t_date)
    except Exception as e:
        log.debug(f"Failed to save option shocks for {symbol}: {e}")


def update_gap_fill_status(symbol: str, status: str, trade_date: str | None = None) -> None:
    """Update dynamic gap fill status in DB and memory cache."""
    try:
        _init_pre_post_db_once()
        sym = symbol.upper().strip()
        t_date = trade_date or datetime.now(IST).strftime("%Y-%m-%d")
        now_iso = datetime.now(timezone.utc).isoformat()

        with _DB_LOCK, _get_db_conn() as conn:
            conn.execute("""
                UPDATE market_auctions_history
                SET gap_fill_status = ?, updated_at = ?
                WHERE trade_date = ? AND symbol = ?
            """, (status, now_iso, t_date, sym))
            conn.commit()

        with _CACHE_LOCK:
            cached = _PRE_MARKET_CACHE.get(sym)
            if cached and cached.get("date") == t_date:
                cached["gap_fill_status"] = status
    except Exception as e:
        log.debug(f"Failed to update gap fill status: {e}")


def save_post_market_state(symbol: str, state: dict) -> None:
    """Persist post-market settlement & pinning scorecard into SQLite."""
    try:
        _init_pre_post_db_once()
        sym = symbol.upper().strip()
        trade_date = state.get("date") or datetime.now(IST).strftime("%Y-%m-%d")
        now_iso = datetime.now(timezone.utc).isoformat()

        with _DB_LOCK, _get_db_conn() as conn:
            existing = conn.execute(
                "SELECT * FROM market_auctions_history WHERE trade_date = ? AND symbol = ?",
                (trade_date, sym),
            ).fetchone()

            if existing:
                conn.execute("""
                    UPDATE market_auctions_history
                    SET post_market_settled = 1,
                        settlement_spot = ?,
                        last_continuous_spot = ?,
                        settlement_divergence_pts = ?,
                        pin_efficiency_pct = ?,
                        pin_target_wall = ?,
                        settled_at = ?,
                        closing_cvd = ?,
                        orderflow_bias = ?,
                        status_text = ?,
                        day_range = COALESCE(?, day_range),
                        net_change_pts = COALESCE(?, net_change_pts),
                        net_change_pct = COALESCE(?, net_change_pct),
                        next_key_levels = COALESCE(?, next_key_levels),
                        institutional_wrap = COALESCE(?, institutional_wrap),
                        updated_at = ?
                    WHERE trade_date = ? AND symbol = ?
                """, (
                    state.get("settlement_spot"),
                    state.get("last_continuous_spot"),
                    state.get("settlement_divergence_pts"),
                    state.get("pin_efficiency_pct"),
                    state.get("pin_target_wall"),
                    state.get("settled_at"),
                    state.get("closing_cvd"),
                    state.get("orderflow_bias"),
                    state.get("status_text"),
                    state.get("day_range"),
                    state.get("net_change_pts"),
                    state.get("net_change_pct"),
                    state.get("next_key_levels"),
                    state.get("institutional_wrap"),
                    now_iso,
                    trade_date,
                    sym,
                ))
            else:
                conn.execute("""
                    INSERT INTO market_auctions_history (
                        trade_date, symbol, post_market_settled, settlement_spot,
                        last_continuous_spot, settlement_divergence_pts, pin_efficiency_pct,
                        pin_target_wall, settled_at, closing_cvd, orderflow_bias,
                        status_text, day_range, net_change_pts, net_change_pct,
                        next_key_levels, institutional_wrap, updated_at
                    ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    trade_date,
                    sym,
                    state.get("settlement_spot"),
                    state.get("last_continuous_spot"),
                    state.get("settlement_divergence_pts"),
                    state.get("pin_efficiency_pct"),
                    state.get("pin_target_wall"),
                    state.get("settled_at"),
                    state.get("closing_cvd"),
                    state.get("orderflow_bias"),
                    state.get("status_text"),
                    state.get("day_range"),
                    state.get("net_change_pts"),
                    state.get("net_change_pct"),
                    state.get("next_key_levels"),
                    state.get("institutional_wrap"),
                    now_iso,
                ))
            conn.commit()
        try:
            from analytics.premarket_path import score_path
            score_path(sym, trade_date)
        except Exception as score_exc:
            log.debug("score_path after settle skipped for %s: %s", sym, score_exc)
    except Exception as e:
        log.debug(f"Failed to save post-market state for {symbol}: {e}")


def get_persisted_auction_record(symbol: str, trade_date: str | None = None) -> dict | None:
    """Retrieve persisted auction record for symbol and date from SQLite."""
    try:
        _init_pre_post_db_once()
        sym = symbol.upper().strip()
        t_date = trade_date or datetime.now(IST).strftime("%Y-%m-%d")

        with _DB_LOCK, _get_db_conn() as conn:
            row = conn.execute(
                "SELECT * FROM market_auctions_history WHERE trade_date = ? AND symbol = ?",
                (t_date, sym),
            ).fetchone()
            if not row and trade_date is None:
                row = conn.execute(
                    "SELECT * FROM market_auctions_history WHERE symbol = ? ORDER BY trade_date DESC LIMIT 1",
                    (sym,),
                ).fetchone()
            if not row:
                return None

            d = dict(row)
            if d.get("option_shocks_json"):
                try:
                    d["projected_strikes"] = json.loads(d["option_shocks_json"])
                except Exception:
                    d["projected_strikes"] = []
            else:
                d["projected_strikes"] = []
            return d
    except Exception as e:
        log.debug(f"Failed to read persisted auction record for {symbol}: {e}")
        return None


_PM_POLL_START_MIN = 8 * 60 + 50
_PM_POLL_END_MIN = 9 * 60 + 22
_PM_POLL_HARD_END_MIN = 9 * 60 + 30  # stay awake until discovered, never past this
_MORNING_BRIEFING_MIN = 6 * 60 + 30
_LTP_OPEN_SOURCES = frozenset({"dhan-ltp", "spot-ltp", "ws-ltp", "spot-open"})
# A WS-store open further than this from the live print is not the day open.
_STORE_OPEN_MAX_DEVIATION = 0.005


def _cash_open_has_passed(now: datetime) -> bool:
    """True once today's continuous session has started. Auction poll owns pre-open."""
    from data.session_calendar import clock_for, is_live_session_day

    if not is_live_session_day(now.date()):
        return False
    clock = clock_for(now.date())
    return now.hour * 60 + now.minute >= clock.open_min


def _matching_lock_min(now: datetime) -> int:
    """Earliest minute the indicative/matched print may be locked (regular: 09:08)."""
    from data.session_calendar import clock_for

    clock = clock_for(now.date())
    return clock.discovery_min + 1


def _as_of_is_today(as_of: str | None, today: date) -> bool:
    return bool(as_of) and str(as_of)[:10] == today.isoformat()


def _store_live_print(symbol: str, today: date) -> tuple[float, float, float, str]:
    """Return (open, ltp, prior_close, as_of) from spot_ticker when the print is live today.

    A live WebSocket tick may arrive before Dhan stamps today's as_of — trust LTP only
    then, not a stale prior-session open left in the merged OHLC dict.
    """
    try:
        from app.spot_ticker import _STORE, _ws_is_live_for
        rec = _STORE.get(symbol.upper()) or {}
        ohlc = rec.get("ohlc") or {}
        quote = rec.get("quote") or {}
        as_of = str(ohlc.get("as_of") or quote.get("as_of") or "")
        ws_live = _ws_is_live_for(symbol.upper())
        if not _as_of_is_today(as_of, today) and not ws_live:
            return 0.0, 0.0, 0.0, ""
        ltp = float(ohlc.get("ltp") or quote.get("ltp") or quote.get("spot") or 0.0)
        prev = float(ohlc.get("prev_close") or quote.get("prev_close") or 0.0)
        if _as_of_is_today(as_of, today):
            open_px = float(ohlc.get("open") or quote.get("open") or 0.0)
            return open_px, ltp, prev, as_of
        # Live WS, prior as_of: LTP only.
        return 0.0, ltp, prev, datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return 0.0, 0.0, 0.0, ""


PREOPEN_TAPE_DIR = Path("data/journal/preopen_tape")
_TAPE_WINDOW = (8 * 60 + 50, 9 * 60 + 25)  # IST minute-of-day, inclusive start / exclusive end


def _tape_sample(
    symbol: str,
    now: datetime,
    ohlc: dict | None,
    print_px: float,
    prev_close: float,
    open_source: str,
    as_of: str,
) -> None:
    """Read-only pre-open tape: one JSON line per poll. Never changes discovery.

    Records what each source said at each poll so the 09:08 provisional print can be
    compared with the official day-open on the next live session (Nov 23 flip case).
    Fails silent — logging must never block the poller.
    """
    try:
        mins = now.hour * 60 + now.minute
        if not (_TAPE_WINDOW[0] <= mins < _TAPE_WINDOW[1]):
            return
        from app.spot_ticker import _STORE, _ws_is_live_for
        rec = _STORE.get(symbol) or {}
        s_ohlc = rec.get("ohlc") or {}
        s_quote = rec.get("quote") or {}
        ws_at = rec.get("ws_at")
        row = {
            "ts": now.isoformat(timespec="milliseconds"),
            "symbol": symbol,
            "print_px": round(float(print_px or 0.0), 2),
            "prev_close": round(float(prev_close or 0.0), 2),
            "open_source": open_source or "",
            "as_of": str(as_of or ""),
            "dhan_open": (ohlc or {}).get("open"),
            "dhan_ltp": (ohlc or {}).get("ltp"),
            "dhan_prev": (ohlc or {}).get("prev_close"),
            "dhan_as_of": (ohlc or {}).get("as_of"),
            "store_open": s_ohlc.get("open"),
            "store_ltp": s_ohlc.get("ltp"),
            "store_prev": s_ohlc.get("prev_close"),
            "store_as_of": s_ohlc.get("as_of"),
            "store_quote_ltp": s_quote.get("ltp") or s_quote.get("spot"),
            "ws_live": bool(_ws_is_live_for(symbol)),
            "ws_at_age_s": round(time.time() - float(ws_at), 1) if ws_at else None,
        }
        PREOPEN_TAPE_DIR.mkdir(parents=True, exist_ok=True)
        path = PREOPEN_TAPE_DIR / f"{now.strftime('%Y-%m-%d')}_{symbol}.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except Exception as exc:  # noqa: BLE001 — tape is observability only
        log.debug("preopen tape skipped for %s: %s", symbol, exc)


def _looks_like_clock(text: str) -> bool:
    """True for HH:MM:SS or HH:MM — reject tz crumbs like '04+00:00'."""
    import re
    s = str(text or "").strip()
    return bool(re.fullmatch(r"\d{2}:\d{2}(:\d{2})?", s))


def _discovery_clock(as_of: str, now: datetime) -> str:
    """HH:MM:SS for discovered_at. Never slice raw as_of (Sensex '04+00:00')."""
    import re
    raw = str(as_of or "").strip()
    if _looks_like_clock(raw):
        return raw if raw.count(":") == 2 else f"{raw}:00"
    # Drop trailing tz offset (+05:30 / -00:00) before extracting the clock.
    cleaned = re.sub(r"[+-]\d{2}:?\d{2}$", "", raw).strip()
    m = re.search(r"(\d{2}):(\d{2}):(\d{2})", cleaned)
    if m:
        return f"{m.group(1)}:{m.group(2)}:{m.group(3)}"
    m2 = re.search(r"(\d{2}):(\d{2})\b", cleaned)
    if m2:
        return f"{m2.group(1)}:{m2.group(2)}:00"
    return now.strftime("%H:%M:%S")


def _resolve_discovery_print(
    symbol: str,
    now: datetime,
    ohlc: dict | None,
    fallback_prev: float = 0.0,
) -> tuple[float, float, str, str]:
    """Pick the indicative open print and prior close.

    Priority after matching (~09:08): dhan day-open → dhan LTP → spot-ticker open →
    live WS/spot LTP. Before matching, only a positive day-open locks.
    Returns (print_px, prev_close, open_source, as_of).
    """
    today = now.date()
    now_mins = now.hour * 60 + now.minute
    lock_min = _matching_lock_min(now)
    after_match = now_mins >= lock_min

    open_px = float((ohlc or {}).get("open") or 0.0)
    ltp = float((ohlc or {}).get("ltp") or 0.0)
    prev = float((ohlc or {}).get("prev_close") or (ohlc or {}).get("close") or 0.0)
    as_of = str((ohlc or {}).get("as_of") or "")

    if open_px > 0:
        return open_px, (prev or fallback_prev), "dhan-open", as_of
    if after_match and ltp > 0:
        return ltp, (prev or fallback_prev), "dhan-ltp", as_of

    store_open, store_ltp, store_prev, store_as_of = _store_live_print(symbol, today)
    if store_open > 0 and store_ltp > 0 and (
        abs(store_open - store_ltp) / store_ltp > _STORE_OPEN_MAX_DEVIATION
    ):
        # Before the official open the WS packet's open field is a constant that does
        # not track the auction (23 and 25 Nov: Nifty 25,368.00 and Bank Nifty
        # 62,656.65 against live prints 1-2% away; the pre-open tape has every poll).
        # An open that far from the live print is not an open. Fall through to LTP.
        log_key = (symbol.upper(), today.isoformat(), f"store-open:{store_open:.2f}")
        with _CACHE_LOCK:
            first_log = log_key not in _BOOK_WARNED
            _BOOK_WARNED.add(log_key)
        if first_log:
            log.info(
                "%s store open %.2f ignored: %.2f%% from live print %.2f",
                symbol.upper(), store_open,
                100.0 * abs(store_open - store_ltp) / store_ltp, store_ltp,
            )
        store_open = 0.0
    if after_match and store_open > 0:
        return store_open, (store_prev or prev or fallback_prev), "spot-open", store_as_of or as_of
    if after_match and store_ltp > 0:
        try:
            from app.spot_ticker import _ws_is_live_for
            src = "ws-ltp" if _ws_is_live_for(symbol.upper()) else "spot-ltp"
        except Exception:
            src = "spot-ltp"
        return store_ltp, (store_prev or prev or fallback_prev), src, store_as_of or as_of

    return 0.0, (prev or fallback_prev), "", as_of


def _prints_for_opening_gap(symbol: str, now: datetime) -> tuple[float, float] | None:
    """Today's open and the prior session's last price, from books already in memory.

    The auction poll is the one that calls Dhan. This only reads the quote and
    the snapshot. A previous close that is a copy of today's print is refused.
    When the snapshot is still the prior session, that session's spot is its close.
    After the cash open, a today's LTP may stand in when day-open is still dark
    (Nov 12: Dhan open stayed 0 until ~09:22 while tape was live).
    """
    from data.market_snapshot import as_of_datetime, get_snapshot, prev_close_copied_from_spot

    today = now.date()
    open_px = 0.0
    prior = 0.0
    ltp_fallback = 0.0
    try:
        from app.spot_ticker import _STORE
        ohlc = (_STORE.get(symbol.upper()) or {}).get("ohlc") or {}
        as_of = str(ohlc.get("as_of") or "")
        if as_of[:10] == today.isoformat():
            op = float(ohlc.get("open") or 0.0)
            if op > 0:
                open_px = op
            pc = float(ohlc.get("prev_close") or 0.0)
            ltp = float(ohlc.get("ltp") or op or 0.0)
            if ltp > 0:
                ltp_fallback = ltp
            if pc > 0 and ltp > 0 and not prev_close_copied_from_spot(pc, ltp):
                prior = pc
    except Exception:
        pass

    snap = get_snapshot(symbol) or {}
    snap_dt = as_of_datetime(snap.get("as_of"))
    snap_day = snap_dt.date() if snap_dt else None
    if open_px <= 0 and snap_day == today:
        op = float(snap.get("open") or 0.0)
        if op > 0:
            open_px = op
        if ltp_fallback <= 0:
            spot = float(snap.get("spot") or 0.0)
            if spot > 0:
                ltp_fallback = spot
    if prior <= 0:
        if snap_day == today:
            pc = float(snap.get("prev_close") or 0.0)
            spot = float(snap.get("spot") or open_px or ltp_fallback or 0.0)
            if pc > 0 and spot > 0 and not prev_close_copied_from_spot(pc, spot):
                prior = pc
        elif snap_day is not None and snap_day < today:
            last = float(snap.get("spot") or 0.0)
            if last > 0:
                prior = last
    if open_px <= 0 and ltp_fallback > 0 and _cash_open_has_passed(now):
        open_px = ltp_fallback
    if open_px <= 0 or prior <= 0:
        return None
    return round(open_px, 2), round(prior, 2)


def _apply_missed_open(state: dict, symbol: str, now: datetime) -> dict:
    """Record the opening gap from the day print when the 09:08 poll never discovered one.

    Leaves the state alone before 09:15, and when either print is missing.
    """
    if state.get("is_discovered") or not _cash_open_has_passed(now):
        return state
    prints = _prints_for_opening_gap(symbol, now)
    if prints is None:
        return state
    disc_spot, p_close = prints
    gap_pts = round(disc_spot - p_close, 2)
    gap_pct = round((gap_pts / p_close) * 100.0, 2) if p_close > 0 else 0.0
    cw_val = float(state.get("call_wall") or 0.0)
    pw_val = float(state.get("put_wall") or 0.0)
    flip_val = float(state.get("gamma_flip") or 0.0)
    raw_net = state.get("net_gex")
    if raw_net is None:
        try:
            from data.market_snapshot import get_snapshot
            raw_net = (get_snapshot(symbol) or {}).get("net_gex")
        except Exception:
            raw_net = None
    try:
        net_gex_val = float(raw_net) if raw_net is not None else None
    except (TypeError, ValueError):
        net_gex_val = None
    gap_cls = classify_opening_gap(
        gap_pts, gap_pct, disc_spot, cw_val, pw_val, flip_val, net_gex_val,
        strike_step=config.strike_step_for(symbol),
    )
    state["is_discovered"] = True
    state["discovered_spot"] = disc_spot
    state["prev_close"] = p_close
    state["gap_pts"] = gap_pts
    state["gap_pct"] = gap_pct
    state["gap_fill_status"] = "UNFILLED"
    state["gap_regime"] = gap_cls.get("regime", "AUCTION_BALANCED")
    state["favored_play"] = gap_cls.get("favored_play", "MAP ONLY")
    state["regime_badge"] = gap_cls.get("badge", "")
    state["regime_color"] = gap_cls.get("color", "")
    state["regime_briefing"] = gap_cls.get("briefing", "")
    state["discovered_at"] = "09:15:00"
    state["open_source"] = "day-print"
    state["status_text"] = (
        f"Open taken from the day print: ₹{disc_spot:,.1f} ({gap_pts:+.1f} pts / {gap_pct:+.2f}%). "
        "The 09:08 auction poll did not record a price."
    )
    state["_polled_at"] = time.time()
    try:
        save_pre_market_state(symbol.upper(), state)
    except Exception as exc:
        log.debug("missed-open save failed for %s: %s", symbol, exc)
    try:
        persist_opening_watch_from_state(symbol.upper(), state)
    except Exception as exc:
        log.debug("missed-open opening watch skipped for %s: %s", symbol, exc)
    with _CACHE_LOCK:
        _PRE_MARKET_CACHE[symbol.upper()] = state
    return state


def _symbol_discovered_today(symbol: str, today_str: str) -> bool:
    with _CACHE_LOCK:
        cached = _PRE_MARKET_CACHE.get(symbol.upper())
        if cached and cached.get("date") == today_str and cached.get("is_discovered"):
            return True
    rec = get_persisted_auction_record(symbol.upper(), today_str)
    return bool(rec and rec.get("is_discovered"))


def pre_market_poller_asleep(now: datetime | None = None) -> bool:
    """True outside the session's pre-open poll window. Briefing does not wake this poller.

    Stays awake past the soft end (09:22) until today's open is discovered, but never
    past the hard end (09:30). Nov 12 locked only when day-open finally appeared ~09:22.
    """
    from data.session_calendar import clock_for, is_live_session_day

    now_ist = now or datetime.now(IST)
    if not is_live_session_day(now_ist.date()):
        return True
    clock = clock_for(now_ist.date())
    # Regular: 08:50–09:22 soft / 09:30 hard. Muhurat: 15 min before pre-open through open+7.
    poll_start = (
        _PM_POLL_START_MIN
        if clock.kind == "regular"
        else max(0, clock.preopen_min - 15)
    )
    soft_end = (
        _PM_POLL_END_MIN
        if clock.kind == "regular"
        else clock.open_min + 7
    )
    hard_end = (
        _PM_POLL_HARD_END_MIN
        if clock.kind == "regular"
        else clock.open_min + 15
    )
    t_min = now_ist.hour * 60 + now_ist.minute
    if t_min < poll_start or t_min >= hard_end:
        return True
    if t_min < soft_end:
        return False
    today_str = now_ist.strftime("%Y-%m-%d")
    return all(_symbol_discovered_today(sym, today_str) for sym in ("NIFTY", "BANKNIFTY", "SENSEX"))


def prior_close_book_line(
    prev_close: float,
    call_wall: float = 0.0,
    put_wall: float = 0.0,
    flip: float = 0.0,
    session_label: str = "",
) -> str:
    """Where that session's close sits on the frozen book. A location, not a forecast."""
    if prev_close <= 0:
        return "Previous NSE close is unavailable on the snapshot."
    label = f"{session_label} close" if session_label else "Previous NSE close"
    parts = [f"{label} ₹{prev_close:,.0f}"]
    if flip > 0:
        side = "above" if prev_close >= flip else "below"
        parts.append(f"sits {abs(prev_close - flip):,.0f} pts {side} the flip ₹{flip:,.0f}")
    if call_wall > 0:
        parts.append(f"{prev_close - call_wall:+,.0f} pts versus the call-gamma strike ₹{call_wall:,.0f}")
    if put_wall > 0:
        parts.append(f"{prev_close - put_wall:+,.0f} pts versus the put-gamma strike ₹{put_wall:,.0f}")
    if len(parts) == 1:
        return parts[0] + "."
    return parts[0] + " " + ", ".join(parts[1:]) + "."


def stamp_morning_briefing(state: dict) -> dict:
    """Prior-session book line. Does not set a discovered open and does not call Dhan."""
    if not state:
        return state
    prev = float(state.get("prev_close") or 0.0)
    cw = float(state.get("call_wall") or 0.0)
    pw = float(state.get("put_wall") or 0.0)
    flip = float(state.get("gamma_flip") or 0.0)
    if state.get("snapshot_stale"):
        expected = state.get("expected_session_label") or "last session"
        stamp = str(state.get("oi_as_of_display") or "").strip()
        if stamp:
            line = f"Snapshot {stamp} is not the {expected} close. The close is not shown."
        else:
            line = f"The snapshot has no timestamp, so it is not shown as the {expected} close."
        oi_bit = ""
    else:
        line = prior_close_book_line(
            prev, cw, pw, flip, session_label=str(state.get("snapshot_session_label") or ""),
        )
        oi = str(state.get("oi_as_of_display") or "").strip()
        oi_bit = f" OI as of {oi}." if oi else " OI timestamp is missing on the snapshot."
    fii_bias = state.get("fii_bias") or "NEUTRAL"
    try:
        fii_net = int(state.get("fii_net_fut") or 0)
    except (TypeError, ValueError):
        fii_net = 0
    try:
        cvd = float(state.get("prior_session_cvd") or 0.0)
    except (TypeError, ValueError):
        cvd = 0.0
    of_bias = state.get("prior_session_orderflow") or "Neutral"
    text = (
        f"{line} FII {fii_bias} ({fii_net:+d} fut). "
        f"Prior-session CVD {cvd:+,.0f} ({of_bias})."
        f"{oi_bit}"
    )
    state["is_morning_briefing"] = True
    state["is_discovered"] = False
    state["discovered_spot"] = None
    state["status_text"] = text
    state["regime_briefing"] = text
    state["regime_badge"] = "PRIOR-SESSION BOOK"
    state["favored_play"] = "MAP ONLY"
    return state


def get_current_session_phase(now: datetime | None = None) -> tuple[str, str, int]:
    """Return (phase_code, phase_label, minutes_until_next) for current IST time.

    Phase codes (regular clock shown; Muhurat shifts the same codes to 14:05–15:40):
    - 'PRE_MARKET_SETUP' local prior-session book, no broker poll
    - 'PRE_MARKET_ENTRY' pre-open order collection
    - 'PRE_MARKET_DISCOVERY' equilibrium discovery until continuous open
    - 'REGULAR_SESSION' continuous session to cash close
    - 'CAS_AND_FNO_EXTENDED' cash CAS / F&O extension to fno close
    - 'POST_MARKET_SETTLEMENT' post-close settlement
    - 'OFF_HOURS' before briefing, after post-close, or non-session days
    """
    from data.session_calendar import clock_for, is_live_session_day

    now_ist = now or datetime.now(IST)
    if not is_live_session_day(now_ist.date()):
        try:
            from data.holidays import get_holiday_name
            h_name = get_holiday_name(now_ist.date())
        except Exception:
            h_name = None
        if h_name:
            label = f"Exchange Closed ({h_name})"
        elif now_ist.weekday() >= 5:
            label = "Exchange Closed (Weekend)"
        else:
            label = "Exchange Closed (Holiday)"
        return ("OFF_HOURS", label, 0)

    clock = clock_for(now_ist.date())
    t_min = now_ist.hour * 60 + now_ist.minute
    t_sec = now_ist.second
    tag = "Muhurat " if clock.kind == "muhurat" else ""

    def _hm(mins: int) -> str:
        return f"{mins // 60:02d}:{mins % 60:02d}"

    if t_min < clock.briefing_min:
        mins_left = clock.briefing_min - t_min
        if clock.kind == "muhurat":
            return ("OFF_HOURS", f"{clock.label} briefing at {_hm(clock.briefing_min)}", mins_left)
        return ("OFF_HOURS", "Morning briefing at 06:30", mins_left)
    elif t_min < clock.preopen_min:
        mins_left = clock.preopen_min - t_min
        return (
            "PRE_MARKET_SETUP",
            f"{tag}Prior-session book ({_hm(clock.briefing_min)}–{_hm(clock.preopen_min)})",
            mins_left,
        )
    elif clock.kind == "regular" and (
        t_min < clock.discovery_min or (t_min == clock.discovery_min and t_sec < 30)
    ):
        return (
            "PRE_MARKET_ENTRY",
            f"Pre-Open Order Collection ({_hm(clock.preopen_min)}–{_hm(clock.discovery_min + 1)})",
            clock.discovery_min + 1 - t_min,
        )
    elif clock.kind == "muhurat" and t_min < clock.discovery_min:
        return (
            "PRE_MARKET_ENTRY",
            f"Muhurat Pre-Open Order Collection ({_hm(clock.preopen_min)}–{_hm(clock.discovery_min)})",
            clock.discovery_min - t_min,
        )
    elif t_min < clock.open_min:
        return (
            "PRE_MARKET_DISCOVERY",
            f"{tag}Pre-Open Equilibrium Discovery Active",
            clock.open_min - t_min,
        )
    elif t_min < clock.cash_close_min:
        label = (
            f"{tag}Live Market Session"
            if clock.kind == "muhurat"
            else "Live Regular Market Session"
        )
        return ("REGULAR_SESSION", label, clock.cash_close_min - t_min)
    elif t_min < clock.fno_close_min:
        return (
            "CAS_AND_FNO_EXTENDED",
            f"{tag}Cash CAS Auction & F&O Session (to {_hm(clock.fno_close_min)})",
            clock.fno_close_min - t_min,
        )
    elif t_min < clock.post_close_min:
        return ("POST_MARKET_SETTLEMENT", "Post-Close Settlement Session", clock.post_close_min - t_min)
    else:
        return ("OFF_HOURS", "Market Closed", 0)


def get_pre_market_state(
    symbol: str = "NIFTY",
    force_refresh: bool = False,
    now: datetime | None = None,
) -> dict:
    """Retrieve or poll pre-open equilibrium discovery state for symbol.

    Adaptive 3s retry runs between 09:07:30 and 09:15:00 IST until discovered.
    """
    now_ist = now or datetime.now(IST)
    today_str = now_ist.strftime("%Y-%m-%d")
    ckey = (symbol.upper(), today_str)

    # Never call _apply_missed_open or update_gap_fill_status while holding
    # _CACHE_LOCK: both take the same non-reentrant lock (and the latter does
    # SQLite I/O). Same-thread wait stalled the event loop on 2026-11-03 and
    # again on 2026-11-05 at 09:13–09:14 IST.
    fresh_cached: dict | None = None
    gap_fill_to_persist: str | None = None
    discovered_cached: dict | None = None
    upgrade_from_ltp: dict | None = None
    with _CACHE_LOCK:
        cached = _PRE_MARKET_CACHE.get(symbol.upper())
        if cached and cached.get("date") == today_str:
            # Already locked: never rebuild from a force_refresh tick (that was rewriting
            # discovered_at up to the 09:22 soft end). Only gap-fill / open-upgrade run.
            if cached.get("is_discovered"):
                if cached.get("gap_fill_status") != "FILLED":
                    try:
                        from app.spot_ticker import _STORE
                        ohlc_now = (_STORE.get(symbol.upper()) or {}).get("ohlc") or {}
                        cur_low = float(ohlc_now.get("low") or cached.get("discovered_spot") or 0.0)
                        cur_high = float(ohlc_now.get("high") or cached.get("discovered_spot") or 0.0)
                        p_c = float(cached.get("prev_close") or 0.0)
                        g_pts = float(cached.get("gap_pts") or 0.0)
                        if g_pts > 0 and cur_low > 0 and cur_low <= p_c:
                            cached["gap_fill_status"] = "FILLED"
                            gap_fill_to_persist = "FILLED"
                        elif g_pts < 0 and cur_high > 0 and cur_high >= p_c:
                            cached["gap_fill_status"] = "FILLED"
                            gap_fill_to_persist = "FILLED"
                    except Exception:
                        pass
                src = str(cached.get("open_source") or "")
                if force_refresh and src in _LTP_OPEN_SOURCES:
                    upgrade_from_ltp = dict(cached)
                else:
                    discovered_cached = cached
            elif not force_refresh and (time.time() - cached.get("_polled_at", 0)) < 2.8:
                # Discovery in progress but checked less than 2.8s ago.
                # A morning-briefing stub must not outlive 09:00, when the cash auction starts.
                phase_now, _, _ = get_current_session_phase(now_ist)
                if not (cached.get("is_morning_briefing") and phase_now != "PRE_MARKET_SETUP"):
                    fresh_cached = cached
    if discovered_cached is not None:
        if gap_fill_to_persist is not None:
            update_gap_fill_status(symbol.upper(), gap_fill_to_persist, today_str)
        # Cache can lose the matrix after an LTP→open upgrade; restore the sealed seal.
        # If the first discovery poll had no published IV yet, keep trying on later polls
        # so the matrix is sealed without waiting for a cockpit HTTP hit.
        apply_sealed_shocks(discovered_cached, today_str)
        if not shocks_usable(discovered_cached):
            attach_pre_market_shocks(discovered_cached)
        return discovered_cached
    if fresh_cached is not None:
        return _apply_missed_open(fresh_cached, symbol, now_ist)

    # Check persistent DB if not in memory
    if not force_refresh:
        persisted = get_persisted_auction_record(symbol.upper(), today_str)
        if persisted and persisted.get("is_discovered"):
            disc_spot = float(persisted.get("discovered_spot") or 0.0)
            p_close = float(persisted.get("prev_close") or 0.0)
            g_pts = float(persisted.get("gap_pts") or 0.0)
            g_pct = float(persisted.get("gap_pct") or 0.0)
            g_fill = persisted.get("gap_fill_status") or "UNFILLED"
            try:
                from app.spot_ticker import _STORE
                ohlc_now = (_STORE.get(symbol.upper()) or {}).get("ohlc") or {}
                cur_low = float(ohlc_now.get("low") or disc_spot or 0.0)
                cur_high = float(ohlc_now.get("high") or disc_spot or 0.0)
                if g_fill != "FILLED":
                    if g_pts > 0 and cur_low > 0 and cur_low <= p_close:
                        g_fill = "FILLED"
                        update_gap_fill_status(symbol.upper(), "FILLED", today_str)
                    elif g_pts < 0 and cur_high > 0 and cur_high >= p_close:
                        g_fill = "FILLED"
                        update_gap_fill_status(symbol.upper(), "FILLED", today_str)
            except Exception:
                pass

            p_code, p_label, _ = get_current_session_phase(now_ist)
            rehydrated = {
                "symbol": symbol.upper(),
                "date": today_str,
                "phase_code": p_code,
                "phase_label": p_label,
                "is_pre_market": p_code in ("PRE_MARKET_ENTRY", "PRE_MARKET_DISCOVERY"),
                "is_discovered": True,
                "discovered_spot": disc_spot,
                "prev_close": p_close,
                "gap_pts": g_pts,
                "gap_pct": g_pct,
                "gap_fill_status": g_fill,
                "gap_regime": persisted.get("gap_regime") or "AUCTION_BALANCED",
                "favored_play": persisted.get("favored_play") or "MAP ONLY",
                "regime_badge": persisted.get("regime_badge") or "⚖️ FLAT OPEN",
                "regime_color": persisted.get("regime_color") or "var(--spark)",
                "regime_briefing": persisted.get("regime_briefing") or "",
                "discovered_at": persisted.get("discovered_at") or "09:08:15",
                "status_text": persisted.get("status_text") or f"Equilibrium Discovered: ₹{disc_spot:,.1f}",
                "straddle_shock_pct": persisted.get("straddle_shock_pct"),
                "atm_straddle_prev": persisted.get("atm_straddle_prev"),
                "atm_straddle_projected": persisted.get("atm_straddle_projected"),
                "projected_strikes": list(persisted.get("projected_strikes") or []),
                "shocks_sealed": shocks_usable(persisted),
                "_polled_at": time.time(),
            }
            with _CACHE_LOCK:
                _PRE_MARKET_CACHE[symbol.upper()] = rehydrated
            return rehydrated

    phase_code, phase_label, _ = get_current_session_phase(now_ist)

    # The morning book is the last completed session, not whichever row is local.
    if phase_code == "PRE_MARKET_SETUP":
        from data.market_snapshot import offmarket_book_clock, resolve_offmarket_snapshot
        snap = resolve_offmarket_snapshot(symbol, now_ist) or {}
        clock = offmarket_book_clock(snap, now_ist)
    else:
        from data.market_snapshot import get_snapshot
        snap = get_snapshot(symbol) or {}
        clock = None
    session_spot = float(snap.get("spot") or 0.0)
    reference_close = float(snap.get("prev_close") or 0.0)
    fallback_spot = session_spot or reference_close
    # The snapshot spot is the last price of the session that published the book.
    # prev_close on that row is the close before that session (Friday on a Monday book).
    # Quote it only when as_of is that last session.
    book_ok = bool(clock and clock["matches_last_session"] and session_spot > 0)
    if phase_code == "PRE_MARKET_SETUP":
        prev_close_val = session_spot if book_ok else 0.0
    else:
        prev_close_val = reference_close or session_spot
    session_day = clock["snapshot_session"] if clock else None
    expected_day = clock["expected_session"] if clock else None
    # A stale/poisoned book must not drive walls or the book sign either.
    if phase_code == "PRE_MARKET_SETUP" and not book_ok:
        cw_val = 0.0
        pw_val = 0.0
        flip_val = 0.0
        net_gex_raw = None
    else:
        cw_val = float(snap.get("call_wall") or 0.0)
        pw_val = float(snap.get("put_wall") or 0.0)
        flip_val = float(snap.get("gamma_flip") or 0.0)
        net_gex_raw = snap.get("net_gex")

    # Which book the walls come from. The stored row is the last session's close.
    # After 09:07 the chain publisher has the live book for today's series, which
    # is the same book the dashboard shows from 09:15. Prefer it. A stored book of
    # an expired chain (zero gamma) is not a book at all: say so, do not quote it.
    book_source = "prior-session" if (cw_val > 0 or pw_val > 0 or flip_val > 0) else "unavailable"
    book_note = ""
    book_spot = 0.0
    book_as_of = str(snap.get("as_of") or "")
    live_book = None if phase_code == "PRE_MARKET_SETUP" else _published_book(symbol, now_ist)
    if live_book is not None:
        cw_val = live_book["call_wall"]
        pw_val = live_book["put_wall"]
        flip_val = live_book["gamma_flip"]
        net_gex_raw = live_book["net_gex"]
        book_source = "live-chain"
        book_as_of = live_book["as_of"]
        book_spot = float(live_book.get("spot") or 0.0)
    else:
        from data.market_snapshot import book_degenerate_reason
        degenerate = book_degenerate_reason(cw_val, pw_val, flip_val, net_gex_raw, session_spot)
        if degenerate:
            warn_key = (symbol.upper(), today_str, degenerate)
            with _CACHE_LOCK:
                first_warning = warn_key not in _BOOK_WARNED
                _BOOK_WARNED.add(warn_key)
            if first_warning:
                log.warning(
                    "%s stored book refused for the %s card: %s (walls %.0f/%.0f flip %.0f). "
                    "No live chain book yet.",
                    symbol.upper(), phase_code, degenerate, cw_val, pw_val, flip_val,
                )
            cw_val = pw_val = flip_val = 0.0
            net_gex_raw = None
            book_source = "unavailable"
            book_note = degenerate
    try:
        net_gex_val = float(net_gex_raw) if net_gex_raw is not None else None
    except (TypeError, ValueError):
        net_gex_val = None

    # Extract institutional FII positioning
    fii_bias = "NEUTRAL"
    fii_net_fut = 0
    try:
        from analytics.trade_ideas import compute_fii_positioning_context
        fii_info = compute_fii_positioning_context()
        fii_bias = fii_info.get("fii_bias", "NEUTRAL")
        fii_net_fut = fii_info.get("net_fut", 0)
    except Exception:
        pass

    # Extract prior session closing CVD
    prior_cvd = None
    prior_of_bias = "No recorded session tape"
    try:
        from sentinel.storage.db import ensure_historical_daily_cvd
        hist = ensure_historical_daily_cvd(f"{symbol.upper()}-FUT", symbol=symbol, days=2)
        if hist:
            prior_rec = hist[-2] if len(hist) >= 2 and hist[-1].get("trade_date") == today_str else hist[-1]
            prior_cvd = float(prior_rec.get("closing_cvd", 0.0))
            if prior_cvd > 0:
                prior_of_bias = "Bullish Accumulation (+)"
            elif prior_cvd < 0:
                prior_of_bias = "Bearish Distribution (-)"
            else:
                prior_of_bias = "Neutral"
    except Exception:
        pass

    state = {
        "symbol": symbol.upper(),
        "date": today_str,
        "phase_code": phase_code,
        "phase_label": phase_label,
        "is_pre_market": phase_code in ("PRE_MARKET_ENTRY", "PRE_MARKET_DISCOVERY"),
        "is_discovered": False,
        "discovered_spot": fallback_spot,
        "prev_close": prev_close_val,
        "call_wall": cw_val,
        "put_wall": pw_val,
        "gamma_flip": flip_val,
        "net_gex": net_gex_val,
        "book_source": book_source,
        "book_note": book_note,
        "book_as_of": book_as_of,
        "fii_bias": fii_bias,
        "fii_net_fut": fii_net_fut,
        "prior_session_cvd": prior_cvd,
        "prior_session_orderflow": prior_of_bias,
        "gap_pts": 0.0,
        "gap_pct": 0.0,
        "gap_fill_status": "UNFILLED",
        "gap_regime": "AUCTION_BALANCED",
        "favored_play": "MAP ONLY",
        "regime_badge": "⚖️ AWAITING OPEN",
        "regime_color": "var(--spark)",
        "discovered_at": None,
        "oi_as_of": str(snap.get("as_of") or ""),
        "oi_as_of_display": (clock or {}).get("stamp") or "",
        "snapshot_session": session_day.isoformat() if session_day else "",
        "snapshot_session_label": session_day.strftime("%d-%m-%Y") if session_day else "",
        "expected_session": expected_day.isoformat() if expected_day else "",
        "expected_session_label": expected_day.strftime("%d-%m-%Y") if expected_day else "",
        "snapshot_stale": bool(phase_code == "PRE_MARKET_SETUP" and not book_ok),
        "prior_reference_close": reference_close,
        "session_close": session_spot if book_ok else 0.0,
        "is_morning_briefing": phase_code == "PRE_MARKET_SETUP",
        "status_text": (
            f"Pre-Market Setup · FII: {fii_bias} ({fii_net_fut:+d} fut) · Walls: {cw_val:,.0f} / {pw_val:,.0f}"
            if cw_val > 0 and pw_val > 0
            else f"Pre-Market Setup · FII: {fii_bias} ({fii_net_fut:+d} fut)"
        ),
        "_polled_at": time.time(),
    }
    if phase_code == "PRE_MARKET_SETUP":
        stamp_morning_briefing(state)

    # HTTP/WS readers never hit Dhan. A background poller (force_refresh=True) is the ingest.
    # PRE_MARKET_SETUP is local snapshot only, even if a caller asks for a refresh.
    if phase_code == "PRE_MARKET_SETUP":
        with _CACHE_LOCK:
            _PRE_MARKET_CACHE[symbol.upper()] = state
        return state

    if not force_refresh:
        # Keep the poller armed through REGULAR_SESSION until discovery (or hard end).
        if phase_code in ("PRE_MARKET_ENTRY", "PRE_MARKET_DISCOVERY", "REGULAR_SESSION"):
            if not _symbol_discovered_today(symbol.upper(), today_str):
                try:
                    ensure_pre_market_poller(symbol)
                except Exception:
                    pass
        apply_state: dict | None = None
        with _CACHE_LOCK:
            existing = _PRE_MARKET_CACHE.get(symbol.upper())
            if existing and existing.get("date") == today_str:
                existing["phase_code"] = phase_code
                existing["phase_label"] = phase_label
                existing["is_pre_market"] = phase_code in ("PRE_MARKET_ENTRY", "PRE_MARKET_DISCOVERY")
                apply_state = existing
            else:
                _PRE_MARKET_CACHE[symbol.upper()] = state
                apply_state = state
        return _apply_missed_open(apply_state, symbol, now_ist)

    if phase_code == "PRE_MARKET_ENTRY":
        state["status_text"] = (
            f"Pre-Open Auction Collection (09:00–09:08) · FII: {fii_bias} ({fii_net_fut:+d} fut) · Matching at ~09:08:00"
        )

    try:
        from data.dhan_live import fetch_index_ohlc
        skip_c = (phase_code in ("PRE_MARKET_DISCOVERY", "PRE_MARKET_ENTRY") or force_refresh)
        ohlc = fetch_index_ohlc(symbol.upper(), timeout=4, skip_cache=skip_c)
        print_px, prev_close, open_source, as_of = _resolve_discovery_print(
            symbol.upper(), now_ist, ohlc, fallback_prev=float(fallback_spot or 0.0),
        )
        _tape_sample(symbol.upper(), now_ist, ohlc, print_px, prev_close, open_source, as_of)
        now_mins = now_ist.hour * 60 + now_ist.minute
        lock_min = _matching_lock_min(now_ist)
        is_disc = (
            print_px > 0
            and (abs(print_px - prev_close) > 0.01 or now_mins >= lock_min)
        )

        # Upgrade an earlier LTP lock once Dhan finally publishes day-open.
        if upgrade_from_ltp is not None and open_source == "dhan-open" and print_px > 0:
            state = dict(upgrade_from_ltp)
            is_disc = True
        elif upgrade_from_ltp is not None and not (open_source == "dhan-open" and print_px > 0):
            if gap_fill_to_persist is not None:
                update_gap_fill_status(symbol.upper(), gap_fill_to_persist, today_str)
            return upgrade_from_ltp

        if is_disc:
            disc_spot = round(print_px, 2)
            p_close = round(float(prev_close or fallback_spot or 0.0), 2)
            gap_pts = round(disc_spot - p_close, 2) if p_close > 0 else 0.0
            gap_pct = round((gap_pts / p_close) * 100.0, 2) if p_close > 0 else 0.0

            high_px = float((ohlc or {}).get("high") or (ohlc or {}).get("ltp") or print_px)
            low_px = float((ohlc or {}).get("low") or (ohlc or {}).get("ltp") or print_px)
            if gap_pts > 0:
                is_filled = (low_px <= p_close)
            elif gap_pts < 0:
                is_filled = (high_px >= p_close)
            else:
                is_filled = True

            gap_cls = classify_opening_gap(
                gap_pts, gap_pct, disc_spot, cw_val, pw_val, flip_val, net_gex_val,
                strike_step=config.strike_step_for(symbol),
            )

            prior_src = str((upgrade_from_ltp or {}).get("open_source") or "")
            keep_discovered_at = (
                upgrade_from_ltp is not None
                and prior_src in _LTP_OPEN_SOURCES
                and open_source == "dhan-open"
            )

            state["is_discovered"] = True
            state["discovered_spot"] = disc_spot
            state["prev_close"] = p_close
            # An LTP → day-open upgrade copies the first lock. Carry the book the
            # regime was just classified on, or reseal reads the first lock's walls.
            state["call_wall"] = cw_val
            state["put_wall"] = pw_val
            state["gamma_flip"] = flip_val
            state["net_gex"] = net_gex_val
            state["book_source"] = book_source
            state["book_note"] = book_note or (
                _book_spot_note(book_spot, disc_spot) if book_source == "live-chain" else ""
            )
            state["book_as_of"] = book_as_of
            state["gap_pts"] = gap_pts
            state["gap_pct"] = gap_pct
            state["gap_fill_status"] = "FILLED" if is_filled else "UNFILLED"
            state["gap_regime"] = gap_cls.get("regime", "AUCTION_BALANCED")
            state["favored_play"] = gap_cls.get("favored_play", "")
            state["regime_badge"] = gap_cls.get("badge", "")
            state["regime_color"] = gap_cls.get("color", "")
            state["regime_briefing"] = gap_cls.get("briefing", "")
            if keep_discovered_at and _looks_like_clock(str(upgrade_from_ltp.get("discovered_at") or "")):
                state["discovered_at"] = str(upgrade_from_ltp["discovered_at"])
            else:
                state["discovered_at"] = _discovery_clock(as_of, now_ist)
            state["open_source"] = open_source
            state["status_text"] = (
                f"Equilibrium Discovered: ₹{disc_spot:,.1f} ({gap_pts:+.1f} pts / {gap_pct:+.2f}%)"
                + (f" via {open_source}" if open_source else "")
            )

            chime_key = (symbol.upper(), today_str)
            with _CACHE_LOCK:
                if chime_key not in _CHIME_TRIGGERED_DAYS:
                    state["should_play_chime"] = True

            save_pre_market_state(symbol.upper(), state)
            persist_opening_watch_from_state(symbol.upper(), state)
            if keep_discovered_at:
                log.info(
                    "Pre-market %s upgraded %s → dhan-open @ ₹%.2f (first lock %s)",
                    symbol.upper(), prior_src, disc_spot, state.get("discovered_at"),
                )
            else:
                log.info(
                    "Pre-market %s discovered via %s @ ₹%.2f (gap %+.1f / %+.2f%%)",
                    symbol.upper(), open_source or "unknown", disc_spot, gap_pts, gap_pct,
                )
        else:
            dhan_open = float((ohlc or {}).get("open") or 0.0)
            dhan_ltp = float((ohlc or {}).get("ltp") or 0.0)
            if now_mins >= lock_min:
                log.info(
                    "Pre-market %s still dark after matching (dhan open=%.2f ltp=%.2f source=%s)",
                    symbol.upper(), dhan_open, dhan_ltp, open_source or "none",
                )
            state["status_text"] = "Awaiting Equilibrium Auction Matching (09:08)..."
            if phase_code == "PRE_MARKET_ENTRY":
                state["regime_badge"] = "PRE-OPEN COLLECTION"
            elif phase_code == "PRE_MARKET_DISCOVERY":
                state["regime_badge"] = "EQUILIBRIUM DISCOVERY"
            elif phase_code == "REGULAR_SESSION":
                state["regime_badge"] = "AWAITING DAY OPEN"
    except Exception as e:
        log.info("Pre-market poll failed for %s: %s", symbol, e)

    if not state.get("is_discovered"):
        state = _apply_missed_open(state, symbol, now_ist)
    if state.get("is_discovered"):
        state = attach_pre_market_shocks(state)
    with _CACHE_LOCK:
        _PRE_MARKET_CACHE[symbol.upper()] = state
    return state


def ensure_pre_market_poller(symbol: str = "NIFTY") -> None:
    """One daemon per index: Dhan OHLC poll 08:50–09:20 IST. Never called on the HTTP path's clock."""
    sym = symbol.upper().strip()
    with _CACHE_LOCK:
        t = _PM_THREADS.get(sym)
        if t is not None and t.is_alive():
            return
        t = threading.Thread(target=_pre_market_loop, args=(sym,), daemon=True, name=f"pm-{sym}")
        _PM_THREADS[sym] = t
        t.start()


def ensure_pre_market_pollers() -> None:
    for s in ("NIFTY", "BANKNIFTY", "SENSEX"):
        ensure_pre_market_poller(s)
    try:
        from analytics.premarket_path import ensure_path_pollers
        ensure_path_pollers()
    except Exception as exc:
        log.debug("path pollers: %s", exc)
    try:
        from analytics.pre_open_digest import ensure_digest_sealer
        ensure_digest_sealer()
    except Exception as exc:
        log.warning("pre-open digest sealer did not start: %s", exc)
    ensure_session_housekeeper()


_HOUSEKEEPER: threading.Thread | None = None
_HOUSEKEEPING_INTERVAL_S = 300.0


def session_housekeeping_tick(now: datetime | None = None) -> dict:
    """Settle what an earlier session left OPEN. Runs at boot and every 5 min, any day.

    The 15:40–16:10 session-end sweeps miss rows when ingest is down then, and a weekend has
    no post-market window at all (13-Nov rows were still OPEN at Monday's pre-open).
    """
    now = now or datetime.now(IST)
    out = {"go": 0, "recs": 0, "paper": 0, "sr_ideas": 0}
    try:
        from data.journal import go_efficiency as go_eff
        out["go"] = len(go_eff.close_stale_open(now=now))
    except Exception as exc:
        log.warning("housekeeping: stale GO close failed: %s", exc)
    try:
        from data.journal import recommendations_store as rec_store
        out["recs"] = rec_store.expire_stale_active(now=now)
    except Exception as exc:
        log.warning("housekeeping: stale recommendation expiry failed: %s", exc)
    try:
        from data.journal import paper_settlement
        out["paper"] = len(paper_settlement.settle_open_paper(now=now))
    except Exception as exc:
        log.warning("housekeeping: paper settlement failed: %s", exc)
    try:
        from analytics.strike_sr_ideas import settle_unfilled_ideas
        out["sr_ideas"] = len(settle_unfilled_ideas(now=now))
    except Exception as exc:
        log.warning("housekeeping: Strike S/R unfilled-idea settlement failed: %s", exc)
    return out


def _housekeeping_loop() -> None:
    while True:
        session_housekeeping_tick()
        time.sleep(_HOUSEKEEPING_INTERVAL_S)


def ensure_session_housekeeper() -> None:
    global _HOUSEKEEPER
    with _CACHE_LOCK:
        if _HOUSEKEEPER is not None and _HOUSEKEEPER.is_alive():
            return
        _HOUSEKEEPER = threading.Thread(target=_housekeeping_loop, daemon=True, name="session-housekeeper")
        _HOUSEKEEPER.start()


def _pre_market_loop(symbol: str) -> None:
    while True:
        now = datetime.now(IST)
        if pre_market_poller_asleep(now):
            time.sleep(20.0)
            continue
        try:
            get_pre_market_state(symbol, force_refresh=True, now=now)
        except Exception as exc:
            log.debug("pre-market poller %s: %s", symbol, exc)
        time.sleep(3.0)


def post_market_poller_asleep(now: datetime | None = None) -> bool:
    """True outside cash-close→post window on a live session day (regular or Muhurat)."""
    now_ist = now or datetime.now(IST)
    from data.session_calendar import clock_for, is_live_session_day

    if not is_live_session_day(now_ist.date()):
        return True
    clock = clock_for(now_ist.date())
    mins = now_ist.hour * 60 + now_ist.minute
    # Regular: 15:30–16:10. Same span from cash close through post_close+10 on Muhurat.
    start = clock.cash_close_min
    end = clock.post_close_min + 10
    return mins < start or mins >= end


def ensure_post_market_poller(symbol: str = "NIFTY") -> None:
    """One daemon per index: settle ingest 15:30–16:10 IST."""
    sym = symbol.upper().strip()
    with _CACHE_LOCK:
        t = _POST_THREADS.get(sym)
        if t is not None and t.is_alive():
            return
        t = threading.Thread(target=_post_market_loop, args=(sym,), daemon=True, name=f"post-{sym}")
        _POST_THREADS[sym] = t
        t.start()


def ensure_post_market_pollers() -> None:
    for s in ("NIFTY", "BANKNIFTY", "SENSEX"):
        ensure_post_market_poller(s)


def _post_market_loop(symbol: str) -> None:
    while True:
        now = datetime.now(IST)
        if post_market_poller_asleep(now):
            time.sleep(30.0)
            continue
        try:
            get_post_market_state(symbol, force_refresh=True, now=now)
        except Exception as exc:
            log.debug("post-market poller %s: %s", symbol, exc)
        # Once per day after F&O close: settle leftover OPEN staged GOs and
        # expire leftover ACTIVE recommendations.
        # Run from the Nifty poller only so the three indices do not race.
        if symbol.upper() == "NIFTY":
            try:
                from data.journal import go_efficiency as go_eff
                go_eff.close_all_open_at_session_end(now=now)
            except Exception as exc:
                log.debug("go session-end close: %s", exc)
            try:
                from data.journal import recommendations_store as rec_store
                rec_store.expire_active_at_session_end(now=now)
            except Exception as exc:
                log.debug("rec session-end expire: %s", exc)
            try:
                from analytics.watch_episode import expire_active_at_session_end as expire_watches
                expire_watches(now=now)
            except Exception as exc:
                log.debug("watch session-end expire: %s", exc)
            try:
                from data.journal import paper_settlement
                paper_settlement.settle_open_paper(now=now)
            except Exception as exc:
                log.warning("paper session-end settlement: %s", exc)
        time.sleep(30.0)


def attach_pre_market_shocks(state: dict, contracts_df: Any = None, dte_days: float | None = None, atm_iv: float | None = None) -> dict:
    """Black-76 ATM-band shocks onto a discovered pre-open state. No network.

    First usable seal wins and is frozen for the session — a mid-day IV miss must not
    blank the card. The discovery poller calls this without IV; resolve ATM IV + DTE
    from the published chain/pickle so the matrix is sealed without waiting for a
    cockpit HTTP poll. A 3-day or 14% stand-in is not a shock.
    """
    if not state or not state.get("is_discovered"):
        return state
    apply_sealed_shocks(state)
    if shocks_usable(state):
        return state
    sym = str(state.get("symbol") or "NIFTY")
    pub = None
    if contracts_df is None or dte_days is None or atm_iv is None:
        pub = _published_dash(sym)
    if contracts_df is None and pub is not None:
        contracts_df = getattr(pub, "contracts", None)
    if dte_days is None or atm_iv is None:
        resolved_iv, resolved_dte = _iv_dte_from_dash(pub)
        if atm_iv is None:
            atm_iv = resolved_iv
        if dte_days is None:
            dte_days = resolved_dte
    if dte_days is None or atm_iv is None:
        return state
    try:
        if float(atm_iv) <= 0 or float(dte_days) < 0:
            return state
    except (TypeError, ValueError):
        return state
    disc = float(state.get("discovered_spot") or 0.0)
    prev = float(state.get("prev_close") or 0.0)
    if disc <= 0 or prev <= 0:
        return state
    try:
        shocks = calculate_pre_market_option_shocks(
            discovered_spot=disc,
            prev_close=prev,
            contracts_df=contracts_df,
            symbol=sym,
            dte_days=dte_days,
            atm_iv=atm_iv,
        )
        if not shocks_usable(shocks):
            return apply_sealed_shocks(state)
        state["atm_straddle_prev"] = shocks.get("atm_straddle_prev")
        state["atm_straddle_projected"] = shocks.get("atm_straddle_projected")
        state["straddle_shock_pct"] = shocks.get("straddle_shock_pct")
        state["projected_strikes"] = list(shocks.get("projected_strikes") or [])
        state["shocks_sealed"] = True
        save_option_shocks(sym, shocks, trade_date=state.get("date"))
    except Exception as exc:
        log.debug("pre-market shocks failed: %s", exc)
        apply_sealed_shocks(state)
    return state


def _published_dash(symbol: str):
    """In-memory chain publisher first, ingest pickle second. No network."""
    try:
        from app.live_fetcher import latest as chain_latest
        pub = chain_latest(symbol, "current_week") or chain_latest(symbol)
        dash = pub.get("data") if pub else None
        if dash is not None:
            return dash
    except Exception:
        pass
    try:
        import pickle
        p = Path("data/journal") / f"latest_snap_{symbol.upper()}.pkl"
        if p.exists():
            with open(p, "rb") as f:
                wrap = pickle.load(f)
            return wrap.get("data") if isinstance(wrap, dict) else wrap
    except Exception:
        pass
    return None


def _iv_dte_from_dash(dash: Any) -> tuple[float | None, float | None]:
    """ATM IV (decimal) and DTE from a published dash. No inventing."""
    if dash is None:
        return None, None
    atm_iv = None
    dte_days = None
    try:
        lv = getattr(dash, "levels", None)
        raw_iv = getattr(lv, "atm_iv", None) if lv is not None else None
        if raw_iv is not None and float(raw_iv) > 0.01:
            atm_iv = float(raw_iv)
    except (TypeError, ValueError):
        atm_iv = None
    try:
        raw_dte = getattr(dash, "dte_now", None)
        if raw_dte is not None and float(raw_dte) >= 0:
            dte_days = float(raw_dte)
    except (TypeError, ValueError):
        dte_days = None
    if dte_days is None:
        try:
            expiries = getattr(dash, "expiries", None) or []
            if expiries:
                near = expiries[0]
                exp_date = near.date() if hasattr(near, "date") else near
                today = datetime.now(IST).date()
                diff = (exp_date - today).days
                if diff >= 0:
                    dte_days = float(diff)
        except Exception:
            dte_days = None
    return atm_iv, dte_days


def _contracts_from_published(symbol: str):
    dash = _published_dash(symbol)
    return getattr(dash, "contracts", None) if dash is not None else None


def _published_book(symbol: str, now_ist: datetime) -> dict | None:
    """Today's live chain book (walls, flip, net GEX), or None when it is not usable.

    Same publisher the dashboard reads, in memory first and the ingest pickle second.
    Refused when degraded, OI stale, published on another IST day, missing a wall or
    flip, or carrying a zero-gamma book (an expired series).
    """
    from data.market_snapshot import book_degenerate_reason

    pub = None
    try:
        from app.live_fetcher import latest as chain_latest
        pub = chain_latest(symbol, "current_week") or chain_latest(symbol)
    except Exception:
        pub = None
    data = pub.get("data") if pub else None
    fetched = pub.get("fetched") if pub else None
    if data is None:
        try:
            import pickle
            p = Path("data/journal") / f"latest_snap_{symbol.upper()}.pkl"
            if p.exists():
                with open(p, "rb") as f:
                    wrap = pickle.load(f)
                if isinstance(wrap, dict):
                    data = wrap.get("data")
                    fetched = wrap.get("fetched_at") or wrap.get("fetched")
        except Exception:
            data = None
    if data is None or bool(getattr(data, "is_degraded", False)):
        return None
    lv = getattr(data, "levels", None)
    if lv is None or bool(getattr(lv, "oi_stale", False)):
        return None
    if fetched is None or not hasattr(fetched, "astimezone"):
        return None
    try:
        fetched_ist = fetched.astimezone(IST)
        if fetched_ist.date() != now_ist.astimezone(IST).date():
            return None
        cw = float(getattr(lv, "call_wall", 0.0) or 0.0)
        pw = float(getattr(lv, "put_wall", 0.0) or 0.0)
        flip = float(getattr(lv, "flip", 0.0) or 0.0)
        net_raw = getattr(lv, "total_net_gex", None)
        net = None if net_raw is None else float(net_raw)
        spot = float(getattr(lv, "spot", 0.0) or 0.0)
    except (TypeError, ValueError):
        return None
    if cw <= 0 or pw <= 0 or flip <= 0 or net is None:
        return None
    if book_degenerate_reason(cw, pw, flip, net, spot):
        return None
    return {
        "call_wall": cw,
        "put_wall": pw,
        "gamma_flip": flip,
        "net_gex": net,
        "spot": spot,
        "as_of": fetched_ist.isoformat(timespec="seconds"),
    }


# A chain book computed this far from the open print was priced at the prior close.
_BOOK_SPOT_STALE_FRAC = 0.0025


def _book_spot_note(book_spot: float, open_px: float) -> str:
    """Say so when the walls were computed at a spot the open has since left.

    Gamma peaks move with spot. 25 Nov Sensex: the 09:07 chain (spot 82,436) had walls
    83,000 / 81,500; once it repriced at the 83,437 open they were 84,000 / 83,000.
    """
    if book_spot <= 0 or open_px <= 0:
        return ""
    if abs(book_spot - open_px) / open_px <= _BOOK_SPOT_STALE_FRAC:
        return ""
    return (
        f"Chain book was computed at spot {book_spot:,.0f}, the open is {open_px:,.0f}. "
        "Walls and flip can shift once the chain reprices at the open."
    )


def acknowledge_pre_market_chime(symbol: str = "NIFTY") -> None:
    """Mark morning chime bell as played for today so it does not repeat."""
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    with _CACHE_LOCK:
        _CHIME_TRIGGERED_DAYS.add((symbol.upper(), today_str))
        cached = _PRE_MARKET_CACHE.get(symbol.upper())
        if cached:
            cached["should_play_chime"] = False


def _book_label(net_gex: float | None) -> str:
    """Call-heavy only when call-gamma magnitude exceeds put-gamma magnitude."""
    if net_gex is None:
        return "book sign unavailable"
    if net_gex > 0:
        return "call-heavy"
    if net_gex < 0:
        return "put-heavy"
    return "balanced"


def _book_sentence(net_gex: float | None) -> str:
    if net_gex is None:
        return ""
    if net_gex > 0:
        return "Call gamma is larger than put gamma. "
    if net_gex < 0:
        return "Put gamma is larger than call gamma. "
    return "Call and put gamma magnitudes are equal. "


def settle_vs_gamma_strikes(
    settle: float,
    call_wall: float,
    put_wall: float,
    step: float,
) -> dict:
    """How close the official settle printed to the nearer gamma strike.

    The stored column names stay pin_efficiency_pct and pin_target_wall so older
    rows still load. The number is closeness, not a claim that a strike was defended.
    """
    candidates: list[tuple[float, str]] = []
    if call_wall > 0:
        candidates.append((abs(settle - call_wall), f"{call_wall:,.0f} call-gamma"))
    if put_wall > 0:
        candidates.append((abs(settle - put_wall), f"{put_wall:,.0f} put-gamma"))
    if settle <= 0 or not candidates or step <= 0:
        return {
            "pin_efficiency_pct": None,
            "pin_target_wall": "",
            "settle_distance_pts": None,
            "settle_note": "No gamma strike on the book for this close.",
        }
    dist = min(item[0] for item in candidates)
    names = [name for gap, name in candidates if gap == dist]
    name = " and ".join(names)
    closeness = max(0.0, 100.0 - (dist / step) * 100.0)
    return {
        "pin_efficiency_pct": round(closeness, 1),
        "pin_target_wall": name,
        "settle_distance_pts": round(dist, 1),
        "settle_note": (
            f"Official settle is {dist:,.1f} pts from the {name} {'strikes' if len(names) > 1 else 'strike'}. "
            "That distance is a location, not a pin."
        ),
    }


def classify_opening_gap(
    gap_pts: float,
    gap_pct: float,
    spot: float,
    call_wall: float = 0.0,
    put_wall: float = 0.0,
    flip: float = 0.0,
    net_gex: float | None = None,
    strike_step: float | int | None = None,
) -> dict:
    """Locate the opening print on the book.

    The flip argument is a price. Spot above that price is a location.
    Call-heavy is net_gex > 0 only. A strike is not a floor.
    Missing net_gex is unavailable; exact 0 is balanced.

    Wall breach / cascade labels require a same-direction gap of at least
    ±0.15% and clearance of at least one listed strike step beyond the wall.
    A thin print (open barely through the wall — e.g. BN 23-Nov +12 pts on
    a 100-pt step) is SHORT_GAMMA / PUT test, not CE/PE structure staging.
    A flat or opposite-direction open that merely sits through a gamma strike
    is map location (AUCTION_BALANCED / MODERATE_DRIFT), not a squeeze or
    cascade — those ids feed CE/PE structure staging.
    """
    above_balance = flip > 0 and spot >= flip
    book = _book_label(net_gex)
    book_line = _book_sentence(net_gex)
    flip_txt = f"₹{flip:,.0f}" if flip else "unavailable"
    wall_note = ""

    try:
        step = float(strike_step) if strike_step is not None else 50.0
    except (TypeError, ValueError):
        step = 50.0
    if step <= 0:
        step = 50.0
    # One listed step beyond the wall. Thin prints inside that band are wall tests.
    clear_buf = max(step, 25.0)

    # No walls and no flip means no book (expired series, chain not published).
    # Reading the gap against a placeholder strike is how 25 Nov quoted a "shared
    # gamma strike" at the prior close. Report the gap and nothing about gamma.
    if call_wall <= 0 and put_wall <= 0 and flip <= 0:
        return {
            "regime": "BOOK_UNAVAILABLE",
            "badge": "⚠️ NO USABLE BOOK",
            "color": "var(--warn)",
            "briefing": (
                f"Opening gap of {gap_pts:+.1f} pts ({gap_pct:+.2f}%) at ₹{spot:,.0f}. "
                "No usable gamma book yet (expired series or the chain has not published). "
                "There is no wall, balance or book sign to read the open against."
            ),
            "favored_play": "MAP ONLY — NO BOOK",
            "gap_pts": gap_pts,
            "gap_pct": gap_pct,
        }

    through_call = call_wall > 0 and spot >= call_wall + clear_buf
    at_call = call_wall > 0 and (call_wall - 15.0) <= spot < (call_wall + clear_buf)
    through_put = put_wall > 0 and spot <= put_wall - clear_buf
    at_put = put_wall > 0 and (put_wall - clear_buf) < spot <= (put_wall + 15.0)
    # Same strike for call and put gamma — GO soft-flags this; never invent squeeze/cascade.
    shared_gamma = call_wall > 0 and put_wall > 0 and abs(call_wall - put_wall) < 1.0

    if through_call and gap_pct >= 0.15 and not shared_gamma:
        regime = "CALL_WALL_BREACH_SQUEEZE"
        badge = "🚀 OPEN ABOVE CALL-GAMMA STRIKE"
        color = "var(--go)"
        briefing = (
            f"Indicative open at ₹{spot:,.0f} is above the call-gamma strike (₹{call_wall:,.0f}). "
            f"That is a location on the book ({book}; balance {flip_txt}). It is not a dealer squeeze."
        )
        favored_play = "WATCH HOLD ABOVE CALL STRIKE"
    elif at_call or (through_call and shared_gamma and gap_pct >= 0.15):
        regime = "SHORT_GAMMA_WALL_TEST"
        thin = call_wall > 0 and spot >= call_wall + 10.0 and spot < call_wall + clear_buf
        if shared_gamma:
            badge = "⚖️ SHARED GAMMA STRIKE"
            color = "var(--warn)"
            briefing = (
                f"Indicative open at ₹{spot:,.0f} vs shared call/put-gamma ₹{call_wall:,.0f}. "
                f"Book is {book} (balance {flip_txt}). One strike is not a squeeze or a cascade."
            )
            favored_play = "WATCH THE SHARED GAMMA STRIKE"
        elif thin:
            badge = "⚠️ THIN CALL-GAMMA CLEARANCE"
            color = "var(--warn)"
            briefing = (
                f"Indicative open at ₹{spot:,.0f} is only "
                f"{spot - call_wall:.0f} pts through call-gamma ₹{call_wall:,.0f} "
                f"(clearance needs ≥{clear_buf:.0f} pts / one strike step). "
                f"Book is {book} (balance {flip_txt}). Thin clearance is a wall test, not a hold-above structure."
            )
            favored_play = "WATCH THE CALL STRIKE"
        else:
            badge = "🚨 AT CALL-GAMMA STRIKE"
            color = "var(--warn)"
            briefing = (
                f"Indicative open at ₹{spot:,.0f} is at the call-gamma strike (₹{call_wall:,.0f}). "
                f"Book is {book} (balance {flip_txt}). A touch is not a squeeze."
            )
            favored_play = "WATCH THE CALL STRIKE"
    elif through_put and gap_pct <= -0.15 and not shared_gamma:
        regime = "PUT_WALL_BREAKDOWN_CASCADE"
        badge = "🔴 OPEN BELOW PUT-GAMMA STRIKE"
        color = "var(--stop)"
        briefing = (
            f"Indicative open at ₹{spot:,.0f} is below the put-gamma strike (₹{put_wall:,.0f}). "
            f"Book is {book} (balance {flip_txt}). It is not a cascade and not a floor that failed."
        )
        favored_play = "WATCH HOLD BELOW PUT STRIKE"
    elif at_put or (through_put and shared_gamma and gap_pct <= -0.15):
        regime = "PUT_WALL_BREAKDOWN_TEST"
        thin = put_wall > 0 and spot <= put_wall - 10.0 and spot > put_wall - clear_buf
        if shared_gamma:
            badge = "⚖️ SHARED GAMMA STRIKE"
            color = "var(--stop)"
            briefing = (
                f"Indicative open at ₹{spot:,.0f} vs shared call/put-gamma ₹{put_wall:,.0f}. "
                f"Book is {book} (balance {flip_txt}). One strike is not a cascade."
            )
            favored_play = "WATCH THE SHARED GAMMA STRIKE"
        elif thin:
            badge = "⚠️ THIN PUT-GAMMA CLEARANCE"
            color = "var(--stop)"
            briefing = (
                f"Indicative open at ₹{spot:,.0f} is only "
                f"{put_wall - spot:.0f} pts through put-gamma ₹{put_wall:,.0f} "
                f"(clearance needs ≥{clear_buf:.0f} pts / one strike step). "
                f"Book is {book} (balance {flip_txt}). Thin clearance is a wall test, not a hold-below structure."
            )
            favored_play = "WATCH THE PUT STRIKE"
        else:
            badge = "⚠️ AT PUT-GAMMA STRIKE"
            color = "var(--stop)"
            briefing = (
                f"Indicative open at ₹{spot:,.0f} is at the put-gamma strike (₹{put_wall:,.0f}). "
                f"Book is {book} (balance {flip_txt}). A touch is not a defense."
            )
            favored_play = "WATCH THE PUT STRIKE"
    elif through_call:
        # Above call-gamma without an upside gap — map only.
        wall_note = (
            f" Open sits above call-gamma ₹{call_wall:,.0f} — location only, not a squeeze."
        )
        regime = ""
    elif through_put:
        wall_note = (
            f" Open sits below put-gamma ₹{put_wall:,.0f} — location only, not a cascade."
        )
        regime = ""
    else:
        # Barely through the wall without enough gap for a wall-test label — still map note.
        if call_wall > 0 and spot >= call_wall + 10.0 and spot < call_wall + clear_buf:
            wall_note = (
                f" Open sits thinly through call-gamma ₹{call_wall:,.0f} "
                f"(+{spot - call_wall:.0f} pts) — location only, not a squeeze."
            )
        elif put_wall > 0 and spot <= put_wall - 10.0 and spot > put_wall - clear_buf:
            wall_note = (
                f" Open sits thinly through put-gamma ₹{put_wall:,.0f} "
                f"(-{put_wall - spot:.0f} pts) — location only, not a cascade."
            )
        regime = ""

    if regime:
        return {
            "regime": regime,
            "badge": badge,
            "color": color,
            "briefing": briefing,
            "favored_play": favored_play,
            "gap_pts": gap_pts,
            "gap_pct": gap_pct,
        }

    if gap_pct >= 0.40:
        if above_balance and call_wall > 0 and spot < call_wall - 35.0:
            regime = "GAP_UP_INTO_POS_GAMMA"
            badge = "⚖️ GAP UP, ABOVE THE BALANCE"
            color = "var(--go)"
            briefing = (
                f"Opening gap of {gap_pts:+.1f} pts ({gap_pct:+.2f}%) with spot above the call−put balance ({flip_txt}). "
                f"Book is {book}. {book_line}That is a location, not a gap fade."
            )
            favored_play = "MAP ONLY — NO FADE"
        else:
            regime = "GAP_UP_RUNAWAY"
            badge = "🚀 GAP UP"
            color = "var(--go)"
            briefing = (
                f"Opening gap of {gap_pts:+.1f} pts ({gap_pct:+.2f}%). "
                f"Book is {book} (balance {flip_txt}). The gap is a print, not a dealer chase."
            )
            favored_play = "WATCH THE GAP"
    elif gap_pct <= -0.40:
        if above_balance and put_wall > 0 and spot > put_wall + 30.0:
            regime = "GAP_DOWN_INTO_POS_GAMMA"
            badge = "⚖️ GAP DOWN, ABOVE THE BALANCE"
            color = "var(--warn)"
            briefing = (
                f"Opening gap of {gap_pts:+.1f} pts ({gap_pct:+.2f}%) with spot still above the call−put balance ({flip_txt}). "
                f"Book is {book}. {book_line}A print above the balance is not a bounce."
            )
            favored_play = "MAP ONLY — NO BOUNCE"
        else:
            regime = "GAP_DOWN_TRAP"
            badge = "🔴 GAP DOWN"
            color = "var(--stop)"
            briefing = (
                f"Opening gap of {gap_pts:+.1f} pts ({gap_pct:+.2f}%). "
                f"Book is {book} (balance {flip_txt}). The gap is a print, not a cascade."
            )
            favored_play = "WATCH THE GAP"
    elif abs(gap_pct) <= 0.15:
        regime = "AUCTION_BALANCED"
        badge = "⚖️ FLAT OPEN"
        color = "var(--spark)"
        briefing = (
            f"Flat open ({gap_pts:+.1f} pts / {gap_pct:+.2f}%). "
            f"Book is {book} (balance {flip_txt}). No book-balance trade."
        )
        favored_play = "NO BOOK TRADE"
    else:
        regime = "MODERATE_DRIFT"
        badge = "📈 MODERATE GAP" if gap_pct > 0 else "📉 MODERATE GAP"
        color = "var(--ink)"
        briefing = (
            f"Moderate opening gap of {gap_pts:+.1f} pts ({gap_pct:+.2f}%). "
            f"Book is {book} (balance {flip_txt})."
        )
        favored_play = "MAP ONLY"

    if wall_note:
        briefing = f"{briefing}{wall_note}"

    return {
        "regime": regime,
        "badge": badge,
        "color": color,
        "briefing": briefing,
        "favored_play": favored_play,
        "gap_pts": gap_pts,
        "gap_pct": gap_pct,
    }


def estimate_pre_bell_option_ltps(
    discovered_spot: float,
    prev_spot: float,
    candidate_strikes: list[dict],
) -> list[dict]:
    """Model synthetic opening Option LTPs prior to 09:15:00 bell using delta MTM shock."""
    d_spot = discovered_spot - prev_spot
    results = []

    for c in candidate_strikes:
        strike = float(c.get("strike", 0))
        side = str(c.get("side", "CE")).upper()
        prev_ltp = float(c.get("prev_ltp", 0) or c.get("current_ltp", 0))
        delta = float(c.get("delta", 0.50 if side == "CE" else -0.50))

        # First-order delta price adjustment with gamma curvature buffer
        gamma_est = 0.0015
        model_shock = (delta * d_spot) + (0.5 * gamma_est * (d_spot ** 2) if side == "CE" else -0.5 * gamma_est * (d_spot ** 2))
        est_open_ltp = round(max(prev_ltp + model_shock, 0.5), 1)

        # Intrinsic floor
        if side == "CE":
            intrinsic = max(0.0, discovered_spot - strike)
        else:
            intrinsic = max(0.0, strike - discovered_spot)
        est_open_ltp = max(est_open_ltp, round(intrinsic + 0.5, 1))

        chg_ltp = round(est_open_ltp - prev_ltp, 1)
        chg_pct = round((chg_ltp / prev_ltp) * 100.0, 1) if prev_ltp > 0 else 0.0

        results.append({
            "strike": strike,
            "side": side,
            "prev_ltp": prev_ltp,
            "est_open_ltp": est_open_ltp,
            "chg_ltp": chg_ltp,
            "chg_pct": chg_pct,
            "delta": delta,
        })

    return results


def calculate_pre_market_option_shocks(
    discovered_spot: float,
    prev_close: float,
    contracts_df: Any = None,
    symbol: str = "NIFTY",
    dte_days: float | None = None,
    atm_iv: float | None = None,
) -> dict:
    """Calculate institutional pre-market option repricing and straddle shocks using Black-76.

    Reprices candidate strikes around ATM at the discovered opening equilibrium price S_disc,
    accounting for gap jump volatility adjustment, delta/gamma expansion, and theta overnight decay.
    """
    from target_engine.pricer import reprice, greeks
    from target_engine.iv_forecast import forecast_iv

    if dte_days is None or atm_iv is None:
        return {
            "atm_strike": None,
            "atm_straddle_prev": None,
            "atm_straddle_projected": None,
            "straddle_shock_pct": None,
            "projected_strikes": [],
        }
    try:
        if float(atm_iv) <= 0 or float(dte_days) < 0:
            raise ValueError("missing iv or dte")
    except (TypeError, ValueError):
        return {
            "atm_strike": None,
            "atm_straddle_prev": None,
            "atm_straddle_projected": None,
            "straddle_shock_pct": None,
            "projected_strikes": [],
        }

    sym_u = symbol.upper()
    step = 50 if sym_u == "NIFTY" else (100 if sym_u in ("BANKNIFTY", "SENSEX") else 50)
    gap_pts = round(discovered_spot - prev_close, 2)
    gap_pct = round((gap_pts / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

    T_prev = max(float(dte_days) / 365.0, 1.0 / 365.0)
    # Overnight decay ~ 0.5 trading day
    T_open = max(1e-4, T_prev - (0.5 / 252.0))

    atm_k = round(discovered_spot / step) * step
    strikes = [atm_k + i * step for i in range(-3, 4)]

    # Overnight gap jump vol adjustment
    move_pct = gap_pts / prev_close if prev_close > 0 else 0.0
    try:
        iv_proj_ce = forecast_iv(
            "bull" if gap_pts > 0 else "bear", 15, atm_iv, spot_move_pct=move_pct,
        ).iv_at_horizon
        iv_proj_pe = forecast_iv(
            "bear" if gap_pts < 0 else "bull", 15, atm_iv, spot_move_pct=move_pct,
        ).iv_at_horizon
    except Exception:
        iv_proj_ce = atm_iv
        iv_proj_pe = atm_iv

    projected_strikes = []
    atm_ce_prev = 0.0
    atm_ce_proj = 0.0
    atm_pe_prev = 0.0
    atm_pe_proj = 0.0

    # Build contracts lookup if available
    contracts_map: dict[tuple[str, float], float] = {}
    if contracts_df is not None and hasattr(contracts_df, "itertuples"):
        for row in contracts_df.itertuples(index=False):
            t = "CE" if str(getattr(row, "type", "")).upper().startswith("C") else "PE"
            k = float(getattr(row, "strike", 0.0))
            px = float(getattr(row, "close", 0.0) or getattr(row, "ltp", 0.0) or 0.0)
            contracts_map[(t, k)] = px

    for k in strikes:
        for opt in ("CE", "PE"):
            # 1. Previous close price
            prev_px = contracts_map.get((opt, k), 0.0)
            if prev_px <= 0.0:
                prev_px = reprice(prev_close, k, T_prev, atm_iv, r=0.065, option_type=opt)

            # 2. Projected opening price
            iv_opt = iv_proj_ce if opt == "CE" else iv_proj_pe
            proj_px = reprice(discovered_spot, k, T_open, iv_opt, r=0.065, option_type=opt)

            # Intrinsic floor
            intrinsic = max(0.0, (discovered_spot - k) if opt == "CE" else (k - discovered_spot))
            proj_px = max(proj_px, intrinsic)

            prev_px = max(round(prev_px, 1), 0.5)
            proj_px = max(round(proj_px, 1), 0.5)
            shock_pts = round(proj_px - prev_px, 1)
            shock_pct = round((shock_pts / prev_px) * 100.0, 1) if prev_px > 0 else 0.0

            opt_greeks = greeks(discovered_spot, k, T_open, iv_opt, r=0.065, option_type=opt)

            item = {
                "strike": k,
                "side": opt,
                "prev_ltp": prev_px,
                "projected_open_ltp": proj_px,
                "shock_pts": shock_pts,
                "shock_pct": shock_pct,
                "delta": round(opt_greeks.delta, 2),
                "is_atm": (k == atm_k),
            }
            projected_strikes.append(item)

            if k == atm_k:
                if opt == "CE":
                    atm_ce_prev = prev_px
                    atm_ce_proj = proj_px
                else:
                    atm_pe_prev = prev_px
                    atm_pe_proj = proj_px

    straddle_prev = round(atm_ce_prev + atm_pe_prev, 1)
    straddle_proj = round(atm_ce_proj + atm_pe_proj, 1)
    straddle_shock_pct = round(((straddle_proj - straddle_prev) / straddle_prev) * 100.0, 1) if straddle_prev > 0 else 0.0

    if gap_pts > 0:
        ce_pct = ((atm_ce_proj - atm_ce_prev) / max(atm_ce_prev, 1.0)) * 100.0
        pe_pct = ((atm_pe_proj - atm_pe_prev) / max(atm_pe_prev, 1.0)) * 100.0
        narrative = (
            f"Pre-open gap-up of {gap_pts:+.1f} pts ({gap_pct:+.2f}%) induces {ce_pct:+.0f}% "
            f"expansion on ATM {atm_k:,.0f} CE, while ATM PE deflates {pe_pct:+.0f}%. "
            f"Straddle moves {straddle_shock_pct:+.1f}%."
        )
    elif gap_pts < 0:
        ce_pct = ((atm_ce_proj - atm_ce_prev) / max(atm_ce_prev, 1.0)) * 100.0
        pe_pct = ((atm_pe_proj - atm_pe_prev) / max(atm_pe_prev, 1.0)) * 100.0
        narrative = (
            f"Pre-open gap-down of {gap_pts:+.1f} pts ({gap_pct:+.2f}%) triggers {pe_pct:+.0f}% "
            f"surge in ATM {atm_k:,.0f} PE, with Call crush of {ce_pct:+.0f}%. "
            f"Straddle moves {straddle_shock_pct:+.1f}%."
        )
    else:
        narrative = "Balanced auction discovery with flat overnight straddle delta impact."

    res = {
        "discovered_spot": discovered_spot,
        "prev_close": prev_close,
        "gap_pts": gap_pts,
        "gap_pct": gap_pct,
        "atm_strike": atm_k,
        "projected_strikes": projected_strikes,
        "atm_straddle_prev": straddle_prev,
        "atm_straddle_projected": straddle_proj,
        "straddle_shock_pct": straddle_shock_pct,
        "narrative": narrative,
    }
    # Persistence is the caller's job (attach_pre_market_shocks / commentary) so a
    # historical replay cannot seal today's auction row by accident.
    return res


def _with_measured_settle(state: dict, symbol: str) -> dict:
    """Replace the stamped 100% / Call Wall placeholder with the distance to a gamma strike."""
    pct = state.get("pin_efficiency_pct")
    wall = (state.get("pin_target_wall") or "").strip()
    try:
        pct_f = None if pct is None else float(pct)
    except (TypeError, ValueError):
        pct_f = None
    levels = state.get("next_key_levels") or ""
    stamped = pct_f == 100.0 and wall in ("", "Call Wall", "Put Wall")
    abbreviated = " CW" in levels or " PW" in levels
    if not stamped and not abbreviated:
        return state
    from data.market_snapshot import format_ist_stamp, get_snapshot, snapshot_session_date
    snap = get_snapshot(symbol) or {}
    book_day = snapshot_session_date(snap)
    settle_day = None
    try:
        settle_day = datetime.strptime(str(state.get("date") or ""), "%Y-%m-%d").date()
    except ValueError:
        settle_day = None
    if book_day != settle_day:
        stamp = format_ist_stamp(snap.get("as_of")) or "has no timestamp"
        label = settle_day.strftime("%d-%m-%Y") if settle_day else "that session"
        state["settle_note"] = (
            f"Snapshot {stamp} is not the {label} book. Distance to the gamma strikes is not shown."
        )
        return state
    call_wall = float(snap.get("call_wall") or 0.0)
    put_wall = float(snap.get("put_wall") or 0.0)
    if stamped:
        near = settle_vs_gamma_strikes(
            float(state.get("settlement_spot") or 0.0),
            call_wall,
            put_wall,
            float(config.strike_step_for(symbol)),
        )
        state["pin_efficiency_pct"] = near["pin_efficiency_pct"]
        state["pin_target_wall"] = near["pin_target_wall"]
        state["settle_distance_pts"] = near["settle_distance_pts"]
        state["settle_note"] = near["settle_note"]
        if not state.get("institutional_wrap"):
            state["institutional_wrap"] = near["settle_note"]
    if call_wall > 0 and put_wall > 0 and (not levels or abbreviated):
        state["next_key_levels"] = f"₹{call_wall:,.0f} call-gamma / ₹{put_wall:,.0f} put-gamma"
    return state


def get_post_market_state(
    symbol: str = "NIFTY",
    force_refresh: bool = False,
    now: datetime | None = None,
    session_date: str | None = None,
) -> dict:
    """Retrieve the official close, the cash-auction drift, and the distance to the nearer gamma strike."""
    now_ist = now or datetime.now(IST)
    today_str = now_ist.strftime("%Y-%m-%d")
    target_date = session_date or today_str

    # 1. Historical or specific prior session requested
    if target_date != today_str:
        persisted = get_persisted_auction_record(symbol.upper(), target_date)
        if persisted and (persisted.get("post_market_settled") or persisted.get("settlement_spot")):
            s_spot = float(persisted.get("settlement_spot") or 0.0)
            p_close = float(persisted.get("prev_close") or s_spot)
            net_pts = float(persisted.get("net_change_pts") or (round(s_spot - p_close, 1) if p_close > 0 else 0.0))
            net_pct = float(persisted.get("net_change_pct") or (round((net_pts / p_close) * 100.0, 2) if p_close > 0 else 0.0))
            return _with_measured_settle({
                "symbol": symbol.upper(),
                "date": target_date,
                "is_post_market": True,
                "post_market_settled": bool(persisted.get("post_market_settled", 1)),
                "settlement_spot": s_spot,
                "last_continuous_spot": float(persisted.get("last_continuous_spot") or s_spot),
                "settlement_divergence_pts": float(persisted.get("settlement_divergence_pts") or 0.0),
                "pin_efficiency_pct": persisted.get("pin_efficiency_pct"),
                "pin_target_wall": persisted.get("pin_target_wall") or "",
                "settle_note": persisted.get("settle_note") or "",
                "settled_at": persisted.get("settled_at") or "15:40:00",
                "closing_cvd": float(persisted.get("closing_cvd") or 0.0),
                "orderflow_bias": persisted.get("orderflow_bias") or "",
                "status_text": (
                    "Session Concluded · Final Settlement Reconciled"
                    if any(k in (persisted.get("status_text") or "") for k in ("Equilibrium Discovered", "Pre-Market", "Pre-Open", "Pre-Open Auction"))
                    else (persisted.get("status_text") or "Session Concluded · Final Settlement Reconciled")
                ),
                "day_range": persisted.get("day_range") or "",
                "net_change_pts": net_pts,
                "net_change_pct": net_pct,
                "next_key_levels": persisted.get("next_key_levels") or "",
                "institutional_wrap": persisted.get("institutional_wrap") or "",
            }, symbol)

    t_min = now_ist.hour * 60 + now_ist.minute
    # Laxmi Pujan stays is_holiday for expiry roll-back; Muhurat is still a live day.
    from data.session_calendar import clock_for, is_live_session_day
    clock = clock_for(now_ist.date())
    is_live_today = is_live_session_day(now_ist.date())
    is_post = (t_min >= clock.cash_close_min) or (not is_live_today)

    with _CACHE_LOCK:
        cached = _POST_MARKET_CACHE.get(symbol.upper())
        if cached and cached.get("date") == today_str and not force_refresh:
            # A daytime unsettled stub must not block settle after 15:30.
            if not (is_post and not cached.get("post_market_settled")):
                return cached

    from data.market_snapshot import (
        format_ist_stamp,
        get_snapshot,
        last_completed_session_date,
        snapshot_session_date,
    )
    snap = get_snapshot(symbol) or {}
    snap_spot = float(snap.get("spot") or 0.0)
    snap_prev_close = float(snap.get("prev_close") or 0.0)
    book_day = snapshot_session_date(snap)
    fallback_spot = snap_spot if snap_spot > 0 else snap_prev_close

    if not is_post:
        state = {
            "symbol": symbol.upper(),
            "date": today_str,
            "is_post_market": False,
            "post_market_settled": False,
            "settlement_spot": fallback_spot,
            "last_continuous_spot": fallback_spot,
            "settlement_divergence_pts": 0.0,
            "pin_efficiency_pct": None,
            "pin_target_wall": "",
            "settle_note": "Settlement prints after the close. No closeness is measured yet.",
            "settled_at": None,
            "status_text": "Active Trading Session · Settlement at 15:40 IST",
            "day_range": "",
            "net_change_pts": 0.0,
            "net_change_pct": 0.0,
            "next_key_levels": "",
        }
        with _CACHE_LOCK:
            _POST_MARKET_CACHE[symbol.upper()] = state
        return state

    persisted = get_persisted_auction_record(symbol.upper(), today_str) if not force_refresh else None
    if persisted and persisted.get("post_market_settled"):
        p_settle = float(persisted.get("settlement_spot") or 0.0)
        p_prev = float(persisted.get("prev_close") or 0.0)
        # Avoid stale clone where settlement was erroneously set to prev_close when authentic spot is different
        same_book = book_day is not None and book_day.isoformat() == today_str
        is_stale_clone = (
            same_book and snap_spot > 0 and p_prev > 0
            and abs(p_settle - p_prev) < 0.01 and abs(snap_spot - p_prev) > 0.05
        )
        if not is_stale_clone:
                snap_hi = float(snap.get("high") or 0.0) if same_book else 0.0
                snap_lo = float(snap.get("low") or 0.0) if same_book else 0.0
                calc_range = f"₹{snap_hi:,.1f} / ₹{snap_lo:,.1f}" if snap_hi > 0 and snap_lo > 0 else ""
                calc_net_pts = round(p_settle - p_prev, 1) if p_prev > 0 else 0.0
                calc_net_pct = round((calc_net_pts / p_prev) * 100.0, 2) if p_prev > 0 else 0.0
                rehydrated = {
                    "symbol": symbol.upper(),
                    "date": today_str,
                    "is_post_market": True,
                    "post_market_settled": True,
                    "settlement_spot": p_settle,
                    "last_continuous_spot": float(persisted.get("last_continuous_spot") or p_settle),
                    "settlement_divergence_pts": float(persisted.get("settlement_divergence_pts") or 0.0),
                    "pin_efficiency_pct": persisted.get("pin_efficiency_pct"),
                    "pin_target_wall": persisted.get("pin_target_wall") or "",
                    "settle_note": persisted.get("settle_note") or "",
                    "settled_at": persisted.get("settled_at") or "15:40:00",
                    "closing_cvd": float(persisted.get("closing_cvd") or 0.0),
                    "orderflow_bias": persisted.get("orderflow_bias") or "",
                    "status_text": persisted.get("status_text") or "Session Concluded · Final Settlement Reconciled",
                    "day_range": persisted.get("day_range") or calc_range,
                    "net_change_pts": float(persisted.get("net_change_pts") or calc_net_pts),
                    "net_change_pct": float(persisted.get("net_change_pct") or calc_net_pct),
                    "next_key_levels": persisted.get("next_key_levels") or "",
                    "institutional_wrap": persisted.get("institutional_wrap") or "",
                }
                rehydrated = _with_measured_settle(rehydrated, symbol)
                with _CACHE_LOCK:
                    _POST_MARKET_CACHE[symbol.upper()] = rehydrated
                return rehydrated

    settle_px = snap_spot if snap_spot > 0 else fallback_spot
    cont_px = settle_px
    live_print = False

    if is_post and (15 * 60 + 30 <= t_min <= 16 * 60 + 5) and is_live_today:
        try:
            from data.dhan_live import fetch_index_ohlc
            ohlc = fetch_index_ohlc(symbol.upper(), timeout=4)
            if ohlc:
                ltp = float(ohlc.get("ltp") or ohlc.get("close") or 0.0)
                if ltp > 0:
                    live_print = True
                    settle_px = round(ltp, 2)
                    cont_px = round(ltp, 2)
        except Exception as e:
            log.debug(f"Post-market poll failed: {e}")

    # The morning cache stores the session last in prev_close. That is the
    # close being described at 06:30, not the reference for this session's
    # net change. Use the auction record, then prev_close on a row whose
    # as_of is this session.
    settle_day = last_completed_session_date(now_ist)
    book_matches = book_day is not None and book_day == settle_day
    persisted_rec = get_persisted_auction_record(symbol.upper(), today_str) or {}
    prev_close_ref = float(persisted_rec.get("prev_close") or 0.0)
    if prev_close_ref <= 0 and book_matches:
        prev_close_ref = snap_prev_close
    if not book_matches and not live_print:
        settle_px = 0.0
        cont_px = 0.0
        prev_close_ref = 0.0

    net_pts = round(settle_px - prev_close_ref, 1) if prev_close_ref > 0 and settle_px > 0 else 0.0
    net_pct = round((net_pts / prev_close_ref) * 100.0, 2) if prev_close_ref > 0 and settle_px > 0 else 0.0
    hi = float(snap.get("high") or 0.0) if book_matches else 0.0
    lo = float(snap.get("low") or 0.0) if book_matches else 0.0
    cw = float(snap.get("call_wall") or 0.0) if book_matches else 0.0
    pw = float(snap.get("put_wall") or 0.0) if book_matches else 0.0
    d_range = f"₹{hi:,.1f} / ₹{lo:,.1f}" if hi > 0 and lo > 0 else ""
    key_lvls = (
        f"₹{cw:,.0f} call-gamma / ₹{pw:,.0f} put-gamma" if cw > 0 and pw > 0 else ""
    )
    near = settle_vs_gamma_strikes(
        settle_px, cw, pw, float(config.strike_step_for(symbol)),
    )

    state = {
        "symbol": symbol.upper(),
        "date": today_str,
        "is_post_market": True,
        "post_market_settled": bool(settle_px > 0),
        "settlement_spot": settle_px,
        "last_continuous_spot": cont_px,
        "settlement_divergence_pts": round(settle_px - cont_px, 2),
        "pin_efficiency_pct": near["pin_efficiency_pct"],
        "pin_target_wall": near["pin_target_wall"],
        "settle_distance_pts": near["settle_distance_pts"],
        "settle_note": near["settle_note"],
        "institutional_wrap": near["settle_note"],
        "settled_at": "15:40:00",
        "status_text": (
            "Session Concluded · Final Settlement Reconciled"
            if book_matches or settle_px > 0
            else (
                f"Snapshot {format_ist_stamp(snap.get('as_of')) or 'has no timestamp'} "
                f"is not the {settle_day.strftime('%d-%m-%Y')} session. Net change is not shown."
            )
        ),
        "prev_close": prev_close_ref,
        "day_range": d_range,
        "net_change_pts": net_pts,
        "net_change_pct": net_pct,
        "next_key_levels": key_lvls,
    }

    try:
        from sentinel.storage.db import record_daily_closing_cvd
        cvd_rec = record_daily_closing_cvd(f"{symbol.upper()}-FUT", symbol=symbol.upper(), trade_date=today_str)
        if cvd_rec:
            state["closing_cvd"] = cvd_rec["closing_cvd"]
            state["buy_volume"] = cvd_rec["buy_volume"]
            state["sell_volume"] = cvd_rec["sell_volume"]
            state["orderflow_bias"] = "Institutional Net Buyers (+)" if cvd_rec["closing_cvd"] > 0 else "Institutional Net Sellers (-)"
    except Exception as e:
        log.debug(f"Post-market CVD recording failed: {e}")

    with _CACHE_LOCK:
        _POST_MARKET_CACHE[symbol.upper()] = state
    try:
        if is_post and state.get("settlement_spot", 0) > 0:
            save_post_market_state(symbol.upper(), state)
    except Exception as e:
        log.debug(f"Failed to persist post-market state: {e}")
    return state


def is_contract_expired(rec_dict: dict, ref_date: date | None = None) -> bool:
    """Check if recommendation contract has expired (today > contract expiry).

    Bookmarked cards stay active until user explicitly unpins them OR crosses expiry date.
    """
    today = ref_date or datetime.now(IST).date()
    payload = rec_dict.get("payload_json")
    if isinstance(payload, str):
        try:
            import json
            payload = json.loads(payload)
        except Exception:
            payload = {}
    elif not isinstance(payload, dict):
        payload = {}

    # 1. Direct expiry field in payload (e.g. '2026-10-13')
    exp_str = payload.get("expiry") or rec_dict.get("expiry")
    if exp_str:
        try:
            clean_exp = str(exp_str)[:10]
            exp_d = datetime.strptime(clean_exp, "%Y-%m-%d").date()
            return today > exp_d
        except Exception:
            pass

    # 2. Extract from option symbol string: e.g. "NIFTY 13 OCT 22700 CE" or "NIFTY26OCT22700CE"
    opt_sym = str(rec_dict.get("option_symbol") or rec_dict.get("symbol") or payload.get("option_symbol") or payload.get("symbol") or "")
    parts = opt_sym.split()
    if len(parts) >= 3:
        # Format: "NIFTY 13 OCT 22700 CE"
        try:
            day_str = parts[1]
            mon_str = parts[2].upper()
            curr_year = today.year
            dt = datetime.strptime(f"{day_str} {mon_str} {curr_year}", "%d %b %Y").date()
            return today > dt
        except Exception:
            pass

    # Default: not expired
    return False


def is_recently_triggered(triggered_at_str: str, max_age_seconds: float = 600.0) -> bool:
    """Return True if recommendation timestamp was within max_age_seconds (default 10 mins)."""
    if not triggered_at_str or not isinstance(triggered_at_str, str):
        return False
    try:
        clean_str = triggered_at_str.strip().replace("T", " ")[:19]
        dt = datetime.strptime(clean_str, "%Y-%m-%d %H:%M:%S")
        dt_ist = dt.replace(tzinfo=IST)
        now_ist = datetime.now(IST)
        diff_sec = (now_ist - dt_ist).total_seconds()
        return 0 <= diff_sec <= max_age_seconds
    except Exception:
        return False


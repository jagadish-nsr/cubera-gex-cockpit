"""sentinel/storage/db.py — OrderFlow Sentinel SQLite Database Ledger.

Implements Sentinel §10:
  - SQLite WAL mode for non-blocking concurrent reads & writes
  - Tables:
      * sentinel_bars: 1m & 5m historical candle flow
      * sentinel_signals: Real-time signals with scoring and context tags
      * signal_outcomes: Forward-return evaluations (+1m, +3m, +5m, +15m MFE/MAE)
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Callable

IST = timezone(timedelta(hours=5, minutes=30))

from sentinel.models import Bar, SentinelSignal, SignalOutcome
from sentinel.engine.aggregator import lot_size_for_instrument

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
_DB_PATH = ROOT / "data" / "sentinel.db"
_WRITE_LOCK = threading.Lock()
_SCHEMA_READY_PATHS: set[str] = set()


class SentinelReadOnlyError(RuntimeError):
    """Raised when EXTERNAL serve / chaos tries to write the Sentinel ledger."""


def sentinel_writes_allowed() -> bool:
    """False on EXTERNAL serve or chaos — ingest (or combined) owns the ledger."""
    if os.environ.get("COCKPIT_INGEST_EXTERNAL", "").strip() == "1":
        return False
    role = os.environ.get("COCKPIT_ROLE", "").strip().lower()
    if role in ("serve", "chaos"):
        return False
    return True


def _assert_writes_allowed(op: str) -> None:
    if sentinel_writes_allowed():
        return
    raise SentinelReadOnlyError(
        f"Sentinel write refused ({op}): COCKPIT_INGEST_EXTERNAL / "
        f"COCKPIT_ROLE=serve|chaos — ingest owns data/sentinel.db"
    )


def _get_write_conn() -> sqlite3.Connection:
    _assert_writes_allowed("connect")
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    path_key = str(_DB_PATH.resolve())
    existed = _DB_PATH.exists()
    conn = sqlite3.connect(str(_DB_PATH), check_same_thread=False)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    if existed and path_key in _SCHEMA_READY_PATHS:
        return conn
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sentinel_bars (
            instrument_id    TEXT NOT NULL,
            timeframe        TEXT NOT NULL,
            start_ts         TEXT NOT NULL,
            open             REAL NOT NULL,
            high             REAL NOT NULL,
            low              REAL NOT NULL,
            close            REAL NOT NULL,
            volume_units     INTEGER NOT NULL,
            delta            REAL NOT NULL,
            delta_ratio      REAL NOT NULL,
            cvd              REAL NOT NULL,
            vwap             REAL NOT NULL,
            vwap_sigma_1     REAL NOT NULL,
            vwap_sigma_2     REAL NOT NULL,
            vwap_lower_1     REAL NOT NULL,
            vwap_lower_2     REAL NOT NULL,
            oi               INTEGER NOT NULL,
            delta_oi         INTEGER NOT NULL,
            PRIMARY KEY (instrument_id, timeframe, start_ts)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sentinel_signals (
            event_id            TEXT PRIMARY KEY,
            instrument_id       TEXT NOT NULL,
            timeframe           TEXT NOT NULL,
            bar_start_ts        TEXT NOT NULL,
            type                TEXT NOT NULL,
            category            TEXT NOT NULL,
            bias                TEXT NOT NULL,
            score               INTEGER NOT NULL,
            confidence          TEXT NOT NULL,
            rvol_tod            REAL NOT NULL,
            delta               REAL NOT NULL,
            delta_ratio         REAL NOT NULL,
            oi_change           INTEGER NOT NULL,
            context_tags_json   TEXT NOT NULL,
            insight_text        TEXT NOT NULL,
            invalidation_level  REAL NOT NULL,
            rule_set_version    TEXT NOT NULL,
            status              TEXT NOT NULL,
            gex_alignment       TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS signal_outcomes (
            event_id            TEXT PRIMARY KEY,
            instrument_id       TEXT NOT NULL,
            signal_type         TEXT NOT NULL,
            entry_price         REAL NOT NULL,
            invalidation_level  REAL NOT NULL,
            ret_1m_pts          REAL,
            ret_3m_pts          REAL,
            ret_5m_pts          REAL,
            ret_15m_pts         REAL,
            ret_30m_pts         REAL,
            mfe_pts             REAL NOT NULL DEFAULT 0.0,
            mae_pts             REAL NOT NULL DEFAULT 0.0,
            stopped_out         INTEGER NOT NULL DEFAULT 0,
            target_hit          INTEGER NOT NULL DEFAULT 0,
            evaluated_at        TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sentinel_daily_cvd (
            trade_date       TEXT NOT NULL,
            instrument_id    TEXT NOT NULL,
            symbol           TEXT NOT NULL,
            closing_cvd      REAL NOT NULL,
            buy_volume       INTEGER NOT NULL,
            sell_volume      INTEGER NOT NULL,
            total_volume     INTEGER NOT NULL,
            net_delta        REAL NOT NULL,
            closing_price    REAL NOT NULL,
            vwap             REAL NOT NULL,
            updated_at       TEXT NOT NULL,
            PRIMARY KEY (trade_date, instrument_id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_bars_ts ON sentinel_bars (instrument_id, timeframe, start_ts DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_signals_ts ON sentinel_signals (instrument_id, bar_start_ts DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_signals_all_ts ON sentinel_signals (bar_start_ts DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_daily_cvd ON sentinel_daily_cvd (instrument_id, trade_date DESC)
    """)
    # Automatic column migrations for new metrics & actionable signal parameters
    try:
        conn.execute("ALTER TABLE sentinel_bars ADD COLUMN depth_imbalance REAL DEFAULT 0.0")
    except sqlite3.OperationalError:
        pass
    for col_def in [
        ("entry_price", "REAL DEFAULT 0.0"),
        ("target_1_pts", "REAL DEFAULT 0.0"),
        ("target_2_pts", "REAL DEFAULT 0.0"),
        ("risk_reward_ratio", "REAL DEFAULT 0.0"),
        ("actionable_play", "TEXT DEFAULT ''"),
        ("trigger_speed", "TEXT DEFAULT 'CONFIRMED_BAR'"),
    ]:
        try:
            conn.execute(f"ALTER TABLE sentinel_signals ADD COLUMN {col_def[0]} {col_def[1]}")
        except sqlite3.OperationalError:
            pass
    conn.commit()
    _SCHEMA_READY_PATHS.add(path_key)
    return conn


def _get_read_conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not _DB_PATH.exists() and sentinel_writes_allowed():
        ensure_sentinel_schema()
    uri = f"file:{_DB_PATH}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=3.0)
        conn.execute("PRAGMA busy_timeout = 3000;")
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.OperationalError:
        if sentinel_writes_allowed():
            ensure_sentinel_schema()
        conn = sqlite3.connect(str(_DB_PATH), check_same_thread=False, timeout=3.0)
        conn.execute("PRAGMA busy_timeout = 3000;")
        conn.row_factory = sqlite3.Row
        return conn



def ensure_sentinel_schema() -> None:
    with _WRITE_LOCK:
        _SCHEMA_READY_PATHS.discard(str(_DB_PATH.resolve()))
        conn = _get_write_conn()
        conn.close()


def save_bar(bar: Bar) -> None:
    """Save or update a completed Bar."""
    with _WRITE_LOCK:
        conn = _get_write_conn()
        try:
            conn.execute("""
                INSERT OR REPLACE INTO sentinel_bars (
                    instrument_id, timeframe, start_ts, open, high, low, close,
                    volume_units, delta, delta_ratio, cvd, vwap,
                    vwap_sigma_1, vwap_sigma_2, vwap_lower_1, vwap_lower_2,
                    oi, delta_oi, depth_imbalance
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                bar.instrument_id, bar.timeframe, bar.start_ts.isoformat(),
                bar.open, bar.high, bar.low, bar.close,
                bar.volume_units, bar.delta, bar.delta_ratio, bar.cvd,
                bar.vwap, bar.vwap_sigma_1, bar.vwap_sigma_2, bar.vwap_lower_1, bar.vwap_lower_2,
                bar.oi, bar.delta_oi, getattr(bar, "depth_imbalance", 0.0),
            ))
            conn.commit()
        finally:
            conn.close()


_SIGNAL_LISTENERS: list[Callable[[SentinelSignal], Any]] = []
_RECOMMENDATIONS_ENABLED: bool = False


def register_signal_listener(listener: Callable[[SentinelSignal], Any]) -> None:
    """Register a callback to be invoked whenever an orderflow signal is generated/saved."""
    if listener not in _SIGNAL_LISTENERS:
        _SIGNAL_LISTENERS.append(listener)


def unregister_signal_listener(listener: Callable[[SentinelSignal], Any]) -> None:
    """Unregister a signal listener."""
    if listener in _SIGNAL_LISTENERS:
        _SIGNAL_LISTENERS.remove(listener)


def dispatch_signal_event(sig: SentinelSignal) -> None:
    """Dispatch newly generated signal to all registered reactive listeners."""
    for fn in list(_SIGNAL_LISTENERS):
        try:
            fn(sig)
        except Exception as e:
            log.warning("Signal listener error in %s: %s", getattr(fn, "__name__", fn), e, exc_info=True)


def _default_recommendation_handler(sig: SentinelSignal) -> None:
    """Reactive event handler: orderflow signal generation triggers trade recommendation engine.

    Gated strictly on live market hours and explicit live feed opt-in to prevent historical
    replays, demo feeds, or session backfill syncs from minting trade recommendations or
    auto-opening paper trades.
    """
    if not _RECOMMENDATIONS_ENABLED:
        return
    try:
        import config
        if not config.is_market_open():
            log.debug("Market closed. Skipping reactive recommendation trigger for %s", getattr(sig, "event_id", ""))
            return
        from analytics.sentinel_recommendations import on_sentinel_signal
        on_sentinel_signal(sig)
    except Exception as e:
        log.debug("Auto-trigger recommendation engine error for %s: %s", getattr(sig, "event_id", ""), e)


def enable_recommendation_listener() -> None:
    """Explicit opt-in: enable reactive trade recommendations from the live feed."""
    global _RECOMMENDATIONS_ENABLED
    _RECOMMENDATIONS_ENABLED = True
    if _default_recommendation_handler not in _SIGNAL_LISTENERS:
        register_signal_listener(_default_recommendation_handler)


def disable_recommendation_listener() -> None:
    """Disable reactive trade recommendations."""
    global _RECOMMENDATIONS_ENABLED
    _RECOMMENDATIONS_ENABLED = False
    unregister_signal_listener(_default_recommendation_handler)


def is_recommendation_listener_enabled() -> bool:
    """Check if reactive recommendation listener is currently active."""
    return _RECOMMENDATIONS_ENABLED


def save_signal(sig: SentinelSignal, *, emit_recommendations: bool = True) -> None:
    """Save an emitted SentinelSignal.

    emit_recommendations=False for session sync / history backfill so those paths
    persist the tape without minting trade recommendations or paper trades.
    """
    with _WRITE_LOCK:
        conn = _get_write_conn()
        try:
            status_val = "ACTIVE" if sig.status in ("NEW", "", None) else sig.status
            conn.execute("""
                INSERT OR REPLACE INTO sentinel_signals (
                    event_id, instrument_id, timeframe, bar_start_ts, type,
                    category, bias, score, confidence, rvol_tod,
                    delta, delta_ratio, oi_change, context_tags_json,
                    insight_text, invalidation_level, rule_set_version,
                    status, gex_alignment, entry_price, target_1_pts,
                    target_2_pts, risk_reward_ratio, actionable_play, trigger_speed
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                sig.event_id, sig.instrument_id, sig.timeframe, sig.bar_start_ts.isoformat(),
                sig.type, sig.category, sig.bias, sig.score, sig.confidence, sig.rvol_tod,
                sig.delta, sig.delta_ratio, sig.oi_change, json.dumps(sig.context_tags),
                sig.insight_text, sig.invalidation_level, sig.rule_set_version,
                status_val, sig.gex_alignment,
                getattr(sig, "entry_price", 0.0),
                getattr(sig, "target_1_pts", 0.0),
                getattr(sig, "target_2_pts", 0.0),
                getattr(sig, "risk_reward_ratio", 0.0),
                getattr(sig, "actionable_play", ""),
                getattr(sig, "trigger_speed", "CONFIRMED_BAR"),
            ))
            conn.commit()
        finally:
            conn.close()

    if emit_recommendations:
        dispatch_signal_event(sig)


def list_recent_bars(
    instrument_id: str,
    timeframe: str = "1m",
    limit: int = 120,
    session_only: bool = True,
    _auto_populate: bool = True,
) -> list[Bar]:
    """Retrieve recent bars in chronological order (oldest first).

    When session_only=True (default for OrderFlow CVD & intraday microstructure),
    restricts bars strictly to the single active trading session date, preventing
    prior-day bars from bleeding into or corrupting the current session.
    """
    conn = _get_read_conn()
    now_ist = datetime.now(IST)
    now_max = (now_ist + timedelta(minutes=2)).isoformat()
    today_str = now_ist.strftime("%Y-%m-%d")
    try:
        from data.session_calendar import clock_for, is_live_session_day
        clock = clock_for(now_ist.date())
        is_today_trading = is_live_session_day(now_ist.date())
        t_min = now_ist.hour * 60 + now_ist.minute
        is_active_market_day = is_today_trading and (
            clock.briefing_min <= t_min <= clock.post_close_min + 15
        )
    except Exception:
        is_today_trading = now_ist.weekday() < 5
        m_open = now_ist.replace(hour=9, minute=0, second=0, microsecond=0)
        m_close = now_ist.replace(hour=15, minute=45, second=0, microsecond=0)
        is_active_market_day = is_today_trading and (m_open <= now_ist <= m_close)

    try:
        if session_only:
            is_test_db = (_DB_PATH.name != "sentinel.db")
            if is_active_market_day:
                today_exists = conn.execute("""
                    SELECT 1 FROM sentinel_bars
                    WHERE instrument_id = ? AND start_ts >= ? AND start_ts < ? AND start_ts <= ? LIMIT 1
                """, (instrument_id, today_str, f"{today_str}\uffff", now_max)).fetchone()

                if today_exists:
                    target_date = today_str
                elif is_test_db:
                    # In test environments with mocked historical dates, isolate to the test session date
                    latest_row = conn.execute("""
                        SELECT substr(start_ts, 1, 10) AS dt
                        FROM sentinel_bars
                        WHERE instrument_id = ? AND start_ts <= ?
                        ORDER BY start_ts DESC LIMIT 1
                    """, (instrument_id, now_max)).fetchone()
                    target_date = latest_row["dt"] if latest_row and latest_row["dt"] else today_str
                elif _auto_populate and sentinel_writes_allowed():
                    # Today's bars not generated/synced yet: attempt live sync then EOD snapshot.
                    # Zero-Fabrication Contract: never generate synthetic bars here.
                    try:
                        conn.close()
                        from sentinel.feed.history import ensure_sentinel_session_data
                        ensure_sentinel_session_data(instrument_id)
                        conn = _get_read_conn()
                    except Exception:
                        conn = _get_read_conn()
                    target_date = today_str
                else:
                    target_date = today_str
            else:
                # Market closed: dynamically isolate to the newest completed session present up to now_max
                latest_row = conn.execute("""
                    SELECT substr(start_ts, 1, 10) AS dt
                    FROM sentinel_bars
                    WHERE instrument_id = ? AND start_ts <= ?
                    ORDER BY start_ts DESC LIMIT 1
                """, (instrument_id, now_max)).fetchone()
                target_date = latest_row["dt"] if latest_row and latest_row["dt"] else None
                if not target_date and _auto_populate and sentinel_writes_allowed():
                    try:
                        conn.close()
                        from sentinel.feed.demo import seed_sentinel_demo_if_needed
                        seed_sentinel_demo_if_needed(instrument_id)
                        conn = _get_read_conn()
                        latest_row = conn.execute("""
                            SELECT substr(start_ts, 1, 10) AS dt
                            FROM sentinel_bars
                            WHERE instrument_id = ? AND start_ts <= ?
                            ORDER BY start_ts DESC LIMIT 1
                        """, (instrument_id, now_max)).fetchone()
                        target_date = latest_row["dt"] if latest_row and latest_row["dt"] else None
                    except Exception:
                        conn = _get_read_conn()

            if target_date:
                rows = conn.execute("""
                    SELECT * FROM sentinel_bars
                    WHERE instrument_id = ? AND timeframe = ? AND start_ts >= ? AND start_ts < ? AND start_ts <= ?
                    ORDER BY start_ts DESC LIMIT ?
                """, (instrument_id, timeframe, target_date, f"{target_date}\uffff", now_max, limit)).fetchall()
            else:
                rows = []
        else:
            rows = conn.execute("""
                SELECT * FROM sentinel_bars
                WHERE instrument_id = ? AND timeframe = ? AND start_ts <= ?
                ORDER BY start_ts DESC LIMIT ?
            """, (instrument_id, timeframe, now_max, limit)).fetchall()

        bars = []
        oi_flat = 0
        prev_oi = 0
        # Reconstruct oi_fresh from consecutive flat OI (column not stored).
        # Same 5-bar gate as BarAggregator / candle sync.
        _OI_FLAT_GATE = 5
        for r in reversed(rows):
            keys = r.keys()
            oi_val = int(r["oi"] or 0)
            if oi_val > 0 and prev_oi > 0 and oi_val == prev_oi:
                oi_flat += 1
            elif oi_val > 0:
                oi_flat = 0
            if oi_val > 0:
                prev_oi = oi_val
            bars.append(Bar(
                instrument_id=r["instrument_id"],
                timeframe=r["timeframe"],
                start_ts=datetime.fromisoformat(r["start_ts"]),
                open=r["open"], high=r["high"], low=r["low"], close=r["close"],
                volume_units=r["volume_units"],
                volume_lots=round(
                    r["volume_units"] / lot_size_for_instrument(r["instrument_id"]), 1,
                ),
                buy_vol_est=round((r["volume_units"] + r["delta"]) / 2.0, 1),
                sell_vol_est=round((r["volume_units"] - r["delta"]) / 2.0, 1),
                delta=r["delta"], delta_ratio=r["delta_ratio"], delta_quality=1.0,
                cvd=r["cvd"], vwap=r["vwap"],
                vwap_sigma_1=r["vwap_sigma_1"], vwap_sigma_2=r["vwap_sigma_2"],
                vwap_lower_1=r["vwap_lower_1"], vwap_lower_2=r["vwap_lower_2"],
                oi=oi_val, delta_oi=r["delta_oi"],
                oi_fresh=oi_flat < _OI_FLAT_GATE,
                depth_imbalance=r["depth_imbalance"] if "depth_imbalance" in keys else 0.0,
            ))

        # If higher timeframe bars (e.g. 3m, 5m, 15m) were requested but none stored yet, dynamically synthesize from 1m bars
        if not bars and timeframe.endswith("m") and timeframe != "1m":
            try:
                target_min = int(timeframe.rstrip("m"))
                from sentinel.engine.aggregator import aggregate_bars
                bars_1m = list_recent_bars(instrument_id, timeframe="1m", limit=limit * target_min, session_only=session_only, _auto_populate=_auto_populate)
                if bars_1m:
                    bars_agg = aggregate_bars(bars_1m, target_minutes=target_min)
                    try:
                        for b in bars_agg:
                            save_bar(b)
                    except Exception:
                        pass
                    return bars_agg[-limit:]
            except Exception:
                pass

        return bars
    finally:
        conn.close()


def _session_date_for_query(
    conn: sqlite3.Connection,
    instrument_id: str | None,
    *,
    ts_column: str = "start_ts",
    table: str = "sentinel_bars",
) -> str | None:
    """Active or newest completed session date (IST), or None if empty."""
    now_ist = datetime.now(IST)
    now_max = (now_ist + timedelta(minutes=2)).isoformat()
    today_str = now_ist.strftime("%Y-%m-%d")
    try:
        from data.session_calendar import clock_for, is_live_session_day
        clock = clock_for(now_ist.date())
        is_today_trading = is_live_session_day(now_ist.date())
        t_min = now_ist.hour * 60 + now_ist.minute
        is_active_market_day = is_today_trading and (
            clock.briefing_min <= t_min <= clock.post_close_min + 15
        )
    except Exception:
        is_today_trading = now_ist.weekday() < 5
        m_open = now_ist.replace(hour=9, minute=0, second=0, microsecond=0)
        m_close = now_ist.replace(hour=15, minute=45, second=0, microsecond=0)
        is_active_market_day = is_today_trading and (m_open <= now_ist <= m_close)

    id_clause = "instrument_id = ? AND " if instrument_id else ""
    id_args: tuple = (instrument_id,) if instrument_id else ()

    if is_active_market_day:
        today_exists = conn.execute(
            f"SELECT 1 FROM {table} WHERE {id_clause}{ts_column} >= ? AND {ts_column} < ? AND {ts_column} <= ? LIMIT 1",
            (*id_args, today_str, f"{today_str}\uffff", now_max),
        ).fetchone()
        if today_exists:
            return today_str
        is_test_db = (_DB_PATH.name != "sentinel.db")
        if is_test_db:
            latest_row = conn.execute(
                f"SELECT substr({ts_column}, 1, 10) AS dt FROM {table} "
                f"WHERE {id_clause}{ts_column} <= ? ORDER BY {ts_column} DESC LIMIT 1",
                (*id_args, now_max),
            ).fetchone()
            return latest_row["dt"] if latest_row and latest_row["dt"] else today_str
        return today_str

    latest_row = conn.execute(
        f"SELECT substr({ts_column}, 1, 10) AS dt FROM {table} "
        f"WHERE {id_clause}{ts_column} <= ? ORDER BY {ts_column} DESC LIMIT 1",
        (*id_args, now_max),
    ).fetchone()
    return latest_row["dt"] if latest_row and latest_row["dt"] else None


def list_recent_signals(
    instrument_id: str | None = None,
    limit: int = 50,
    session_only: bool = True,
) -> list[SentinelSignal]:
    """Retrieve recent signals, newest first.

    session_only=True (default) isolates to the active / newest completed
    session so a multi-day ledger cannot bleed into the live tape.
    """
    conn = _get_read_conn()
    try:
        now_max = (datetime.now(IST) + timedelta(minutes=2)).isoformat()
        if session_only:
            # Prefer bars for the session date so a quiet open (bars, no
            # signals yet) does not fall back to yesterday's signal tape.
            target_date = _session_date_for_query(
                conn, instrument_id,
                ts_column="start_ts", table="sentinel_bars",
            )
            if not target_date:
                target_date = _session_date_for_query(
                    conn, instrument_id,
                    ts_column="bar_start_ts", table="sentinel_signals",
                )
            if not target_date:
                rows = []
            elif instrument_id:
                rows = conn.execute("""
                    SELECT * FROM sentinel_signals
                    WHERE instrument_id = ? AND bar_start_ts >= ? AND bar_start_ts < ? AND bar_start_ts <= ?
                    ORDER BY bar_start_ts DESC LIMIT ?
                """, (instrument_id, target_date, f"{target_date}\uffff", now_max, limit)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT * FROM sentinel_signals
                    WHERE bar_start_ts >= ? AND bar_start_ts < ? AND bar_start_ts <= ?
                    ORDER BY bar_start_ts DESC LIMIT ?
                """, (target_date, f"{target_date}\uffff", now_max, limit)).fetchall()
        elif instrument_id:
            rows = conn.execute("""
                SELECT * FROM sentinel_signals
                WHERE instrument_id = ? AND bar_start_ts <= ?
                ORDER BY bar_start_ts DESC LIMIT ?
            """, (instrument_id, now_max, limit)).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM sentinel_signals
                WHERE bar_start_ts <= ?
                ORDER BY bar_start_ts DESC LIMIT ?
            """, (now_max, limit)).fetchall()

        signals = []
        for r in rows:
            keys = r.keys()
            signals.append(SentinelSignal(
                event_id=r["event_id"],
                instrument_id=r["instrument_id"],
                timeframe=r["timeframe"],
                bar_start_ts=datetime.fromisoformat(r["bar_start_ts"]),
                type=r["type"],
                category=r["category"],
                bias=r["bias"],
                score=r["score"],
                confidence=r["confidence"],
                rvol_tod=r["rvol_tod"],
                delta=r["delta"],
                delta_ratio=r["delta_ratio"],
                oi_change=r["oi_change"],
                context_tags=json.loads(r["context_tags_json"]),
                insight_text=r["insight_text"],
                invalidation_level=r["invalidation_level"],
                entry_price=r["entry_price"] if "entry_price" in keys else 0.0,
                target_1_pts=r["target_1_pts"] if "target_1_pts" in keys else 0.0,
                target_2_pts=r["target_2_pts"] if "target_2_pts" in keys else 0.0,
                risk_reward_ratio=r["risk_reward_ratio"] if "risk_reward_ratio" in keys else 0.0,
                actionable_play=r["actionable_play"] if "actionable_play" in keys else "",
                trigger_speed=r["trigger_speed"] if "trigger_speed" in keys else "CONFIRMED_BAR",
                rule_set_version=r["rule_set_version"],
                status=r["status"],
                gex_alignment=r["gex_alignment"],
            ))
        return signals
    finally:
        conn.close()


def save_outcome(outcome: SignalOutcome) -> None:
    """Save or update a SignalOutcome evaluation."""
    with _WRITE_LOCK:
        conn = _get_write_conn()
        try:
            conn.execute("""
                INSERT OR REPLACE INTO signal_outcomes (
                    event_id, instrument_id, signal_type, entry_price, invalidation_level,
                    ret_1m_pts, ret_3m_pts, ret_5m_pts, ret_15m_pts, ret_30m_pts,
                    mfe_pts, mae_pts, stopped_out, target_hit, evaluated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                outcome.event_id, outcome.instrument_id, outcome.signal_type,
                outcome.entry_price, outcome.invalidation_level,
                outcome.ret_1m_pts, outcome.ret_3m_pts, outcome.ret_5m_pts,
                outcome.ret_15m_pts, outcome.ret_30m_pts,
                outcome.mfe_pts, outcome.mae_pts,
                1 if outcome.stopped_out else 0,
                1 if outcome.target_hit else 0,
                outcome.evaluated_at.isoformat() if outcome.evaluated_at else None,
            ))
            status_val = outcome.status if getattr(outcome, "status", None) else (
                "TARGET_HIT" if outcome.target_hit else ("INVALIDATED" if outcome.stopped_out else "ACTIVE")
            )
            conn.execute("UPDATE sentinel_signals SET status = ? WHERE event_id = ?", (status_val, outcome.event_id))
            conn.commit()
        finally:
            conn.close()


def list_recent_outcomes(instrument_id: str | None = None, limit: int = 50) -> list[SignalOutcome]:
    """Retrieve recent signal outcomes, newest first."""
    conn = _get_read_conn()
    try:
        if instrument_id:
            rows = conn.execute("""
                SELECT * FROM signal_outcomes
                WHERE instrument_id = ?
                ORDER BY evaluated_at DESC LIMIT ?
            """, (instrument_id, limit)).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM signal_outcomes
                ORDER BY evaluated_at DESC LIMIT ?
            """, (limit,)).fetchall()

        outcomes = []
        for r in rows:
            eval_at = datetime.fromisoformat(r["evaluated_at"]) if r["evaluated_at"] else None
            stopped = bool(r["stopped_out"])
            thit = bool(r["target_hit"])
            st_val = "TARGET_HIT" if thit else ("INVALIDATED" if stopped else "ACTIVE")
            outcomes.append(SignalOutcome(
                event_id=r["event_id"],
                instrument_id=r["instrument_id"],
                signal_type=r["signal_type"],
                entry_price=r["entry_price"],
                invalidation_level=r["invalidation_level"],
                ret_1m_pts=r["ret_1m_pts"],
                ret_3m_pts=r["ret_3m_pts"],
                ret_5m_pts=r["ret_5m_pts"],
                ret_15m_pts=r["ret_15m_pts"],
                ret_30m_pts=r["ret_30m_pts"],
                mfe_pts=r["mfe_pts"],
                mae_pts=r["mae_pts"],
                stopped_out=stopped,
                target_hit=thit,
                status=st_val,
                evaluated_at=eval_at,
            ))
        return outcomes
    finally:
        conn.close()


def clear_sentinel_data(instrument_id: str | None = None) -> None:
    """Clear bars, signals, and outcomes for an instrument or all if None."""
    with _WRITE_LOCK:
        conn = _get_write_conn()
        try:
            if instrument_id:
                conn.execute("DELETE FROM sentinel_bars WHERE instrument_id = ?", (instrument_id,))
                conn.execute("DELETE FROM sentinel_signals WHERE instrument_id = ?", (instrument_id,))
                conn.execute("DELETE FROM signal_outcomes WHERE instrument_id = ?", (instrument_id,))
            else:
                conn.execute("DELETE FROM sentinel_bars")
                conn.execute("DELETE FROM sentinel_signals")
                conn.execute("DELETE FROM signal_outcomes")
            conn.commit()
        finally:
            conn.close()


def purge_old_sentinel_data(
    bars_1m_days: int = 60,
    bars_5m_days: int = 180,
    signals_days: int = 365,
    *,
    archive: bool = True,
    archive_root: Path | None = None,
) -> dict[str, int]:
    """Archive and purge historical sentinel data older than retention limits.

    Defaults match docs/signal-efficiency-guide.md:
      1m (and other non-5m TFs) → 60d; 5m → 180d; signals → 365d.
    Outcomes orphaned by signal purge are archived and removed.

    Returns dict with count of deleted rows per category:
      {'bars_1m': int, 'bars_other': int, 'bars_5m': int, 'signals': int, 'outcomes': int}
    """
    with _WRITE_LOCK:
        conn = _get_write_conn()
        try:
            if archive:
                from app.archive_manager import archive_query_by_date, archive_table_rows_by_date

                archive_query_by_date(
                    conn,
                    category="sentinel",
                    table="sentinel_bars",
                    date_col="start_ts",
                    where_sql="timeframe = '1m' AND start_ts < date('now', ?)",
                    params=(f"-{bars_1m_days} days",),
                    archive_root=archive_root,
                )
                archive_query_by_date(
                    conn,
                    category="sentinel",
                    table="sentinel_bars",
                    date_col="start_ts",
                    where_sql="timeframe NOT IN ('1m', '5m') AND start_ts < date('now', ?)",
                    params=(f"-{bars_1m_days} days",),
                    archive_root=archive_root,
                )
                archive_query_by_date(
                    conn,
                    category="sentinel",
                    table="sentinel_bars",
                    date_col="start_ts",
                    where_sql="timeframe = '5m' AND start_ts < date('now', ?)",
                    params=(f"-{bars_5m_days} days",),
                    archive_root=archive_root,
                )
                archive_query_by_date(
                    conn,
                    category="sentinel",
                    table="sentinel_signals",
                    date_col="bar_start_ts",
                    where_sql="bar_start_ts < date('now', ?)",
                    params=(f"-{signals_days} days",),
                    archive_root=archive_root,
                )
                out_cols = [str(r[1]) for r in conn.execute('PRAGMA table_info("signal_outcomes")').fetchall()]
                out_col_sql = ", ".join(f'o."{c}"' for c in out_cols)
                out_rows = conn.execute(
                    f"""
                    SELECT {out_col_sql}, COALESCE(substr(s.bar_start_ts, 1, 10), 'orphaned') AS arch_day
                    FROM signal_outcomes o
                    LEFT JOIN sentinel_signals s ON o.event_id = s.event_id
                    WHERE s.bar_start_ts < date('now', ?)
                       OR o.event_id NOT IN (SELECT event_id FROM sentinel_signals)
                    """,
                    (f"-{signals_days} days",),
                ).fetchall()
                if out_rows:
                    grouped_out: dict[str, list[tuple]] = {}
                    for r in out_rows:
                        day_key = str(r[-1] or "orphaned")
                        grouped_out.setdefault(day_key, []).append(tuple(r[:-1]))
                    archive_table_rows_by_date(
                        conn,
                        category="sentinel",
                        table="signal_outcomes",
                        rows_by_date=grouped_out,
                        columns=out_cols,
                        archive_root=archive_root,
                    )

            c1 = conn.execute(
                "DELETE FROM sentinel_bars WHERE timeframe = '1m' AND start_ts < date('now', ?)",
                (f"-{bars_1m_days} days",),
            ).rowcount
            # 3m / 15m and any other non-5m aggregate share the 1m window.
            c_other = conn.execute(
                "DELETE FROM sentinel_bars WHERE timeframe NOT IN ('1m', '5m') "
                "AND start_ts < date('now', ?)",
                (f"-{bars_1m_days} days",),
            ).rowcount
            c2 = conn.execute(
                "DELETE FROM sentinel_bars WHERE timeframe = '5m' AND start_ts < date('now', ?)",
                (f"-{bars_5m_days} days",),
            ).rowcount
            c3 = conn.execute(
                "DELETE FROM sentinel_signals WHERE bar_start_ts < date('now', ?)",
                (f"-{signals_days} days",),
            ).rowcount
            c4 = conn.execute(
                "DELETE FROM signal_outcomes WHERE event_id NOT IN (SELECT event_id FROM sentinel_signals)"
            ).rowcount
            conn.commit()
            return {
                "bars_1m": c1,
                "bars_other": c_other,
                "bars_5m": c2,
                "signals": c3,
                "outcomes": c4,
            }
        finally:
            conn.close()


def purge_future_anomaly_bars() -> int:
    """Purge any bars or signals with timestamps in the future beyond 2 minutes."""
    with _WRITE_LOCK:
        conn = _get_write_conn()
        now_max = (datetime.now(IST) + timedelta(minutes=2)).isoformat()
        try:
            c1 = conn.execute("DELETE FROM sentinel_bars WHERE start_ts > ?", (now_max,)).rowcount
            c2 = conn.execute("DELETE FROM sentinel_signals WHERE bar_start_ts > ?", (now_max,)).rowcount
            conn.commit()
            return c1 + c2
        finally:
            conn.close()


def save_daily_cvd(record: dict) -> None:
    """Save or update a daily closing CVD ledger record."""
    with _WRITE_LOCK:
        conn = _get_write_conn()
        try:
            now_iso = datetime.now(IST).isoformat()
            conn.execute("""
                INSERT OR REPLACE INTO sentinel_daily_cvd (
                    trade_date, instrument_id, symbol, closing_cvd,
                    buy_volume, sell_volume, total_volume, net_delta,
                    closing_price, vwap, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (
                record["trade_date"],
                record["instrument_id"],
                record.get("symbol") or record["instrument_id"].split("-")[0],
                float(record["closing_cvd"]),
                int(record.get("buy_volume", 0)),
                int(record.get("sell_volume", 0)),
                int(record.get("total_volume", 0)),
                float(record.get("net_delta", 0.0)),
                float(record.get("closing_price", 0.0)),
                float(record.get("vwap", 0.0)),
                record.get("updated_at") or now_iso,
            ))
            conn.commit()
        finally:
            conn.close()


def list_daily_cvd(instrument_id: str = "NIFTY-FUT", limit: int = 10) -> list[dict]:
    """Retrieve daily closing CVD records ordered chronologically (oldest first)."""
    conn = _get_read_conn()
    try:
        rows = conn.execute("""
            SELECT * FROM sentinel_daily_cvd
            WHERE instrument_id = ?
            ORDER BY trade_date DESC LIMIT ?
        """, (instrument_id, limit)).fetchall()
        result = []
        for r in reversed(rows):
            result.append({
                "trade_date": r["trade_date"],
                "instrument_id": r["instrument_id"],
                "symbol": r["symbol"],
                "closing_cvd": r["closing_cvd"],
                "buy_volume": r["buy_volume"],
                "sell_volume": r["sell_volume"],
                "total_volume": r["total_volume"],
                "net_delta": r["net_delta"],
                "closing_price": r["closing_price"],
                "vwap": r["vwap"],
                "updated_at": r["updated_at"],
            })
        return result
    finally:
        conn.close()


def record_daily_closing_cvd(
    instrument_id: str = "NIFTY-FUT",
    symbol: str | None = None,
    trade_date: str | None = None,
) -> dict | None:
    """Extract and persist the session closing CVD, buyer and seller volume from sentinel_bars."""
    sym = symbol or instrument_id.split("-")[0]
    conn = _get_read_conn()
    try:
        if not trade_date:
            row = conn.execute("""
                SELECT substr(start_ts, 1, 10) AS dt
                FROM sentinel_bars
                WHERE instrument_id = ?
                ORDER BY start_ts DESC LIMIT 1
            """, (instrument_id,)).fetchone()
            if not row or not row["dt"]:
                return None
            trade_date = row["dt"]

        prefix = f"{trade_date}%"
        rows = conn.execute("""
            SELECT * FROM sentinel_bars
            WHERE instrument_id = ? AND timeframe = '1m' AND start_ts LIKE ?
            ORDER BY start_ts ASC
        """, (instrument_id, prefix)).fetchall()

        if not rows:
            return None

        last_b = rows[-1]
        closing_cvd = float(last_b["cvd"])
        total_vol = sum(int(r["volume_units"]) for r in rows)
        net_delta = round(sum(float(r["delta"]) for r in rows), 1)

        buy_vol = int(round(sum(float(r["volume_units"] + r["delta"]) / 2.0 for r in rows)))
        sell_vol = int(round(sum(float(r["volume_units"] - r["delta"]) / 2.0 for r in rows)))
        closing_px = float(last_b["close"])
        vwap_val = float(last_b["vwap"])

        rec = {
            "trade_date": trade_date,
            "instrument_id": instrument_id,
            "symbol": sym,
            "closing_cvd": closing_cvd,
            "buy_volume": buy_vol,
            "sell_volume": sell_vol,
            "total_volume": total_vol,
            "net_delta": net_delta,
            "closing_price": closing_px,
            "vwap": vwap_val,
            "updated_at": datetime.now(IST).isoformat(),
        }
    finally:
        conn.close()

    save_daily_cvd(rec)
    return rec


def _hashed_daily_signature(trade_date: str) -> tuple[int, float, float]:
    """The retired date-hash filler. Used only to recognise and delete those rows."""
    day_hash = sum(ord(c) for c in trade_date)
    base_vol = 50000 + (day_hash % 30000)
    sign = 1 if (day_hash % 2 == 0) else -1
    ratio = (0.05 + ((day_hash % 25) / 100.0)) * sign
    delta = round(base_vol * ratio, 1)
    ref_px = 22600.0 + ((day_hash % 300) - 150)
    return base_vol, delta, ref_px


def _purge_hashed_daily_cvd(instrument_id: str) -> int:
    """Delete daily rows that match the retired date-hash filler."""
    conn = _get_write_conn()
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT trade_date, total_volume, closing_cvd, closing_price FROM sentinel_daily_cvd WHERE instrument_id = ?",
            (instrument_id,),
        ).fetchall()
        doomed = []
        for row in rows:
            base_vol, delta, ref_px = _hashed_daily_signature(str(row["trade_date"]))
            try:
                vol = int(row["total_volume"] or 0)
                cvd = float(row["closing_cvd"] or 0.0)
                px = float(row["closing_price"] or 0.0)
            except (TypeError, ValueError):
                continue
            if vol == base_vol and abs(cvd - delta) < 0.05 and abs(px - ref_px) < 0.05:
                doomed.append(row["trade_date"])
        for trade_date in doomed:
            conn.execute(
                "DELETE FROM sentinel_daily_cvd WHERE instrument_id = ? AND trade_date = ?",
                (instrument_id, trade_date),
            )
        if doomed:
            conn.commit()
            log.info("Purged %s date-hash CVD rows for %s", len(doomed), instrument_id)
        return len(doomed)
    finally:
        conn.close()


def _bar_backed_dates(instrument_id: str, limit: int | None = None) -> list[str]:
    """Distinct session dates that have 1m bars, oldest first."""
    sql = """
        SELECT DISTINCT substr(start_ts, 1, 10) AS trade_date
        FROM sentinel_bars
        WHERE instrument_id = ? AND timeframe = '1m' AND start_ts IS NOT NULL
        ORDER BY trade_date DESC
    """
    params: list[Any] = [instrument_id]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    conn = _get_read_conn()
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    dates = [str(r["trade_date"]) for r in rows if r["trade_date"]]
    dates.reverse()
    return dates


def _split_recorded_volume(total_volume: int, dprice: float, close_px: float) -> tuple[float, int, int]:
    """Buy and sell shares of a recorded futures volume.

    The session journal stores the day's volume and the close-to-close
    change. It does not store an aggressor print, so the split follows the
    sign and size of that change. A day that has 1m bars keeps the tape.
    """
    scale = max(100.0, close_px * 0.0075)
    ratio = max(-0.45, min(0.45, dprice / scale))
    delta = round(total_volume * ratio, 1)
    buy = int(round((total_volume + delta) / 2.0))
    sell = int(round((total_volume - delta) / 2.0))
    return delta, buy, sell


def _journal_futures_dirs(symbol: str) -> list[Path]:
    sym = (symbol or "").upper()
    return [
        ROOT / "data" / "journal" / "futures" / sym,
        ROOT / "data" / "journal" / "futures_intraday_dhan" / sym,
    ]


def _index_lot(symbol: str) -> int:
    try:
        import config
        return int(config.get_index(symbol).lot_size)
    except Exception:
        return 65


def _backfill_daily_cvd_from_journal(instrument_id: str, symbol: str, protected_dates: set[str]) -> set[str]:
    """Write daily rows from recorded futures journal files.

    A date in ``protected_dates`` already has a 1m tape and is left alone.
    Every other journal day is rewritten from that file so a leftover row
    cannot stand in for the session.
    """
    import csv

    sym = symbol.upper()
    eod_dir, dhan_dir = _journal_futures_dirs(sym)
    written: set[str] = set()

    if eod_dir.exists():
        for fpath in reversed(sorted(eod_dir.glob("*.csv"))):
            d_str = fpath.stem
            if d_str in protected_dates:
                continue
            try:
                with open(fpath, "r", encoding="utf-8") as handle:
                    for row in csv.DictReader(handle):
                        tot_vol = int(float(row.get("agg_vol") or row.get("near_vol") or 0))
                        if tot_vol <= 0:
                            continue
                        dprice = float(row.get("dprice") or 0.0)
                        close_px = float(row.get("close") or row.get("spot") or 0.0)
                        delta, buy, sell = _split_recorded_volume(tot_vol, dprice, close_px)
                        save_daily_cvd({
                            "trade_date": d_str,
                            "instrument_id": instrument_id,
                            "symbol": sym,
                            "closing_cvd": delta,
                            "buy_volume": buy,
                            "sell_volume": sell,
                            "total_volume": tot_vol,
                            "net_delta": delta,
                            "closing_price": close_px,
                            "vwap": round(close_px - (dprice * 0.3), 1),
                            "updated_at": datetime.now(IST).isoformat(),
                        })
                        written.add(d_str)
                        break
            except Exception as exc:
                log.debug("Failed to parse historical futures CSV %s: %s", fpath, exc)

    if dhan_dir.exists():
        lot_size = _index_lot(sym)
        for fpath in reversed(sorted(dhan_dir.glob("*.csv"))):
            d_str = fpath.stem
            if d_str in protected_dates or d_str in written:
                continue
            try:
                with open(fpath, "r", encoding="utf-8") as handle:
                    reader = list(csv.DictReader(handle))
                if not reader:
                    continue
                last_row = reader[-1]
                raw_vol = float(last_row.get("agg_vol") or last_row.get("volume") or 0.0)
                tot_vol = int(round(raw_vol / float(lot_size))) if raw_vol > 500000 else int(raw_vol)
                if tot_vol <= 0:
                    continue
                close_px = float(last_row.get("price") or last_row.get("spot") or 0.0)
                dprice = float(last_row.get("change") or 0.0)
                delta, buy, sell = _split_recorded_volume(tot_vol, dprice, close_px)
                save_daily_cvd({
                    "trade_date": d_str,
                    "instrument_id": instrument_id,
                    "symbol": sym,
                    "closing_cvd": delta,
                    "buy_volume": buy,
                    "sell_volume": sell,
                    "total_volume": tot_vol,
                    "net_delta": delta,
                    "closing_price": close_px,
                    "vwap": round(close_px - (dprice * 0.3), 1),
                    "updated_at": datetime.now(IST).isoformat(),
                })
                written.add(d_str)
            except Exception as exc:
                log.debug("Failed to parse dhan futures intraday CSV %s: %s", fpath, exc)
    return written


def ensure_historical_daily_cvd(
    instrument_id: str = "NIFTY-FUT",
    symbol: str = "NIFTY",
    days: int = 10,
) -> list[dict]:
    """Last `days` closing CVD rows.

    A day with 1m bars uses that tape. A day that only has a futures journal
    file uses that file's recorded volume, split by the day's price change.
    Dates are never invented to pad the window out to ten.

    EXTERNAL serve is read-only: return rows already on disk (no purge/backfill).
    """
    if not sentinel_writes_allowed():
        return list_daily_cvd(instrument_id, limit=int(days))
    ensure_sentinel_schema()
    sym = symbol or instrument_id.split("-")[0]
    _purge_hashed_daily_cvd(instrument_id)
    bar_dates = _bar_backed_dates(instrument_id)
    for trade_date in bar_dates:
        record_daily_closing_cvd(instrument_id, symbol=sym, trade_date=trade_date)
    journal_dates = _backfill_daily_cvd_from_journal(instrument_id, sym, set(bar_dates))
    keep = set(bar_dates) | journal_dates
    recorded = [
        row for row in list_daily_cvd(instrument_id, limit=500)
        if row["trade_date"] in keep
    ]
    return recorded[-int(days):]

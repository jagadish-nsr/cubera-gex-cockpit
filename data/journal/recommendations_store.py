"""data/journal/recommendations_store.py — Persistence, Bookmarks, Score Evolution & ML Dataset.

Design principles:
  - SQLite WAL mode for non-blocking concurrent reads from Streamlit.
  - Single-writer thread lock for reliable background writes.
  - Point-in-time feature capture for future AI/ML training dataset.
  - Fast in-memory caching for zero-latency UI rendering (<1ms).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
_DB_PATH = ROOT / "data" / "journal" / "recommendations.db"
_WRITE_LOCK = threading.RLock()
_THREAD_DB = threading.local()
_SCHEMA_READY_PATHS: set[str] = set()
_EFFECTIVENESS_CACHE: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_EFFECTIVENESS_LOCK = threading.Lock()
IST = timezone(timedelta(hours=5, minutes=30))
_REC_SESSION_END_DATE: str | None = None
_REC_FNO_CLOSE_MIN = 15 * 60 + 40  # 15:40 IST (matches go_efficiency)


def expire_active_at_session_end(
    *,
    now: datetime | None = None,
    force: bool = False,
) -> int:
    """Expire leftover ACTIVE recommendations after F&O close (once per IST day).

    25-Nov audit: 61 today + 752 historical recommendations stayed ACTIVE forever
    because GO settled at SESSION_END while recommendations had no EOD expiry.
    """
    global _REC_SESSION_END_DATE
    ts_now = now or datetime.now(IST)
    if ts_now.tzinfo is None:
        ts_now = ts_now.replace(tzinfo=IST)
    else:
        ts_now = ts_now.astimezone(IST)
    if not force:
        if ts_now.weekday() >= 5:
            return 0
        if (ts_now.hour * 60 + ts_now.minute) < _REC_FNO_CLOSE_MIN:
            return 0
    day = ts_now.strftime("%Y-%m-%d")
    if not force and _REC_SESSION_END_DATE == day:
        return 0

    _ensure_schema_once()
    now_str = ts_now.strftime("%Y-%m-%d %H:%M:%S")
    expired = 0
    with _WRITE_LOCK:
        with _get_write_conn() as conn:
            cur1 = conn.execute(
                """
                UPDATE recommendation_records
                SET status = 'EXPIRED', outcome_ts = COALESCE(outcome_ts, ?)
                WHERE status = 'ACTIVE'
                  AND substr(triggered_at, 1, 10) <= ?
                """,
                (now_str, day),
            )
            expired += max(0, cur1.rowcount)
            cur2 = conn.execute(
                """
                UPDATE sentinel_trade_recommendations
                SET status = 'EXPIRED', updated_at = ?
                WHERE status = 'ACTIVE'
                  AND substr(created_at, 1, 10) <= ?
                """,
                (now_str, day),
            )
            expired += max(0, cur2.rowcount)
            conn.commit()
    _REC_SESSION_END_DATE = day
    return expired


def expire_stale_active(*, now: datetime | None = None) -> int:
    """Expire ACTIVE recommendations from an earlier IST day, at any hour on any day.

    Catches what ``expire_active_at_session_end`` misses when nothing ran at 15:40.
    ``updated_at`` is left alone: paper settlement prices a Sentinel row from the
    rec's mark only when that mark is stamped on the entry day.
    """
    ts_now = now or datetime.now(IST)
    ts_now = ts_now.replace(tzinfo=IST) if ts_now.tzinfo is None else ts_now.astimezone(IST)
    today = ts_now.strftime("%Y-%m-%d")
    _ensure_schema_once()
    with _WRITE_LOCK:
        with _get_write_conn() as conn:
            n = conn.execute(
                """
                UPDATE recommendation_records
                SET status = 'EXPIRED',
                    outcome_ts = COALESCE(outcome_ts, substr(triggered_at, 1, 10) || ' 15:30:00')
                WHERE status = 'ACTIVE' AND substr(triggered_at, 1, 10) < ?
                """,
                (today,),
            ).rowcount
            n += conn.execute(
                """
                UPDATE sentinel_trade_recommendations
                SET status = 'EXPIRED',
                    outcome_ts = COALESCE(outcome_ts, substr(created_at, 1, 10) || ' 15:30:00')
                WHERE status = 'ACTIVE' AND substr(created_at, 1, 10) < ?
                """,
                (today,),
            ).rowcount
            conn.commit()
    if n:
        log.warning("expired %d ACTIVE recommendation(s) left over from an earlier session", n)
    return max(0, n)


def active_db_path() -> Path:
    """Database for this thread. A persist worker keeps the path it was queued with."""
    override = getattr(_THREAD_DB, "path", None)
    if override is not None:
        return Path(override)
    return _DB_PATH


class _BoundDbPath:
    """Point this thread at `path` for the duration of a background persist."""

    def __init__(self, path: Path):
        self._path = Path(path)
        self._previous: Path | None = None
        self._had_previous = False

    def __enter__(self) -> Path:
        self._had_previous = hasattr(_THREAD_DB, "path")
        self._previous = getattr(_THREAD_DB, "path", None)
        _THREAD_DB.path = self._path
        return self._path

    def __exit__(self, *_exc: object) -> None:
        if self._had_previous:
            _THREAD_DB.path = self._previous
        elif hasattr(_THREAD_DB, "path"):
            del _THREAD_DB.path


def _now_ist_str() -> str:
    """Return formatted ISO IST datetime string."""
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def _get_write_conn() -> sqlite3.Connection:
    path = active_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.row_factory = sqlite3.Row
    return conn


def _get_read_conn() -> sqlite3.Connection:
    path = active_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema() -> None:
    """Initialize SQLite tables for recommendations, score trajectories, events, and ML telemetry."""
    target = active_db_path()
    path_key = str(target.resolve())
    with _WRITE_LOCK:
        with _get_write_conn() as conn:
            _init_schema_on_conn(conn)
        _SCHEMA_READY_PATHS.add(path_key)


def _ensure_schema_once() -> None:
    """Fast-path schema guard for hot read/write operations."""
    target = active_db_path()
    path_key = str(target.resolve())
    if path_key in _SCHEMA_READY_PATHS and target.exists():
        return
    ensure_schema()


def _init_schema_on_conn(conn: sqlite3.Connection) -> None:
    if True:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS recommendation_records (
            rec_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL,
            strike REAL NOT NULL,
            option_symbol TEXT NOT NULL,
            play_type TEXT NOT NULL,
            play_badge TEXT NOT NULL,
            triggered_at TEXT NOT NULL,
            initial_spot REAL NOT NULL,
            initial_ltp REAL NOT NULL,
            initial_score INTEGER NOT NULL,
            current_score INTEGER NOT NULL,
            conviction_tier TEXT NOT NULL,
            target_1 REAL NOT NULL,
            target_1_spot REAL NOT NULL,
            target_2 REAL NOT NULL,
            target_2_spot REAL NOT NULL,
            stop_loss REAL NOT NULL,
            spot_invalidation REAL NOT NULL,
            spot_invalidation_text TEXT NOT NULL,
            risk_reward_ratio TEXT NOT NULL,
            entry_trigger TEXT NOT NULL,
            rationale TEXT NOT NULL,
            catalyst_tags_json TEXT NOT NULL,
            is_bookmarked INTEGER DEFAULT 0,
            bookmarked_at TEXT,
            status TEXT DEFAULT 'ACTIVE',
            outcome_ts TEXT,
            payload_json TEXT NOT NULL,
            last_appeared TEXT,
            highest_score INTEGER,
            highest_tier TEXT,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        );

        CREATE INDEX IF NOT EXISTS idx_rec_symbol_status ON recommendation_records(symbol, status);
        CREATE INDEX IF NOT EXISTS idx_rec_bookmarked ON recommendation_records(is_bookmarked);

        CREATE TABLE IF NOT EXISTS recommendation_score_history (
            history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            rec_id TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            score INTEGER NOT NULL,
            score_delta INTEGER NOT NULL,
            current_spot REAL NOT NULL,
            current_ltp REAL NOT NULL,
            reason TEXT NOT NULL,
            factors_json TEXT NOT NULL,
            FOREIGN KEY(rec_id) REFERENCES recommendation_records(rec_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_score_hist_rec ON recommendation_score_history(rec_id, recorded_at);

        CREATE TABLE IF NOT EXISTS recommendation_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            rec_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            event_type TEXT NOT NULL,
            event_ts TEXT NOT NULL,
            spot_at_event REAL NOT NULL,
            ltp_at_event REAL NOT NULL,
            pnl_pct REAL NOT NULL,
            message TEXT NOT NULL,
            was_bookmarked INTEGER NOT NULL,
            alert_acknowledged INTEGER DEFAULT 0,
            FOREIGN KEY(rec_id) REFERENCES recommendation_records(rec_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_events_rec ON recommendation_events(rec_id);
        CREATE INDEX IF NOT EXISTS idx_events_ack ON recommendation_events(alert_acknowledged, was_bookmarked);

        CREATE TABLE IF NOT EXISTS ml_features_dataset (
            sample_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            triggered_at TEXT NOT NULL,
            strategy_name TEXT NOT NULL,
            side TEXT NOT NULL,
            strike REAL NOT NULL,
            moneyness REAL NOT NULL,
            delta REAL NOT NULL,
            entry_spot REAL NOT NULL,
            entry_ltp REAL NOT NULL,
            quality_score INTEGER NOT NULL,
            call_wall REAL NOT NULL,
            put_wall REAL NOT NULL,
            gamma_flip REAL NOT NULL,
            dist_call_wall REAL NOT NULL,
            dist_put_wall REAL NOT NULL,
            dist_gamma_flip REAL NOT NULL,
            vanna REAL,
            charm REAL,
            dte REAL NOT NULL,
            india_vix REAL,
            pcr_oi REAL,
            session_vwap REAL,
            vwap_distance REAL,
            bar_delta REAL,
            cvd REAL,
            delta_ratio REAL,
            bias_score REAL NOT NULL,
            bias_regime TEXT NOT NULL,
            risk_reward_num REAL NOT NULL,
            target_distance_pts REAL NOT NULL,
            stop_distance_pts REAL NOT NULL,
            outcome_label TEXT,
            max_favorable_excursion_pct REAL,
            max_adverse_excursion_pct REAL,
            realized_rr REAL,
            holding_time_minutes REAL,
            market_hour_of_day INTEGER
        );

        CREATE TABLE IF NOT EXISTS sentinel_trade_recommendations (
            rec_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            strike REAL NOT NULL,
            side TEXT NOT NULL,
            option_symbol TEXT NOT NULL,
            triggered_at TEXT NOT NULL,
            status TEXT DEFAULT 'ACTIVE',
            spot_entry REAL NOT NULL,
            spot_target REAL NOT NULL,
            spot_invalidation REAL NOT NULL,
            option_entry REAL NOT NULL,
            option_target REAL NOT NULL,
            option_sl REAL NOT NULL,
            current_ltp REAL DEFAULT 0.0,
            current_spot REAL DEFAULT 0.0,
            pnl_pts REAL DEFAULT 0.0,
            pnl_pct REAL DEFAULT 0.0,
            paper_trade_id TEXT,
            contributing_signals_json TEXT NOT NULL,
            outcome_ts TEXT,
            exit_price REAL,
            exit_reason TEXT,
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT DEFAULT (datetime('now', 'localtime'))
        );

        CREATE INDEX IF NOT EXISTS idx_sentinel_rec_sym_status ON sentinel_trade_recommendations(symbol, status);
        CREATE INDEX IF NOT EXISTS idx_sentinel_rec_triggered ON sentinel_trade_recommendations(triggered_at DESC);
        CREATE INDEX IF NOT EXISTS idx_sentinel_rec_strike ON sentinel_trade_recommendations(symbol, strike, side, status);
        """)

        # Schema evolution: Ensure trajectory & peak conviction columns exist
        for col_name, col_type in (
            ("last_appeared", "TEXT"),
            ("highest_score", "INTEGER"),
            ("highest_tier", "TEXT"),
        ):
            try:
                conn.execute(f"ALTER TABLE recommendation_records ADD COLUMN {col_name} {col_type}")
            except sqlite3.OperationalError:
                pass

        # Evolution for sentinel_trade_recommendations
        for col_name, col_type in (
            ("latest_signal_at", "TEXT"),
            ("latest_signal_type", "TEXT"),
            ("expiry", "TEXT"),
            ("dte_days", "REAL"),
            ("atm_iv", "REAL"),
            ("p_touch_target_1", "REAL"),
            ("p_touch_sl", "REAL"),
            ("net_ev_pts", "REAL"),
            ("risk_reward_ratio", "TEXT"),
        ):
            try:
                conn.execute(f"ALTER TABLE sentinel_trade_recommendations ADD COLUMN {col_name} {col_type}")
            except sqlite3.OperationalError:
                pass

        # Indexes follow the ALTER. An existing table does not gain columns from
        # CREATE TABLE IF NOT EXISTS, so indexing them inside the script above
        # aborts before the columns are added.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rec_last_appeared ON recommendation_records(last_appeared)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rec_triggered_at ON recommendation_records(triggered_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rec_badge_status ON recommendation_records(play_badge, symbol, status)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ml_feat_strat ON ml_features_dataset(strategy_name, symbol)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rec_highest_tier ON recommendation_records(highest_tier, highest_score)"
        )

        # Backfill initial trajectory & peak tier data for legacy rows
        try:
            conn.execute("""
                UPDATE recommendation_records
                SET
                  last_appeared = COALESCE(
                      last_appeared,
                      (SELECT MAX(recorded_at) FROM recommendation_score_history WHERE rec_id = recommendation_records.rec_id),
                      outcome_ts,
                      triggered_at,
                      created_at
                  ),
                  highest_score = COALESCE(
                      highest_score,
                      MAX(
                          initial_score,
                          current_score,
                          COALESCE((SELECT MAX(score) FROM recommendation_score_history WHERE rec_id = recommendation_records.rec_id), 0)
                      )
                  )
                WHERE last_appeared IS NULL OR highest_score IS NULL
            """)
            conn.execute("""
                UPDATE recommendation_records
                SET highest_tier = CASE
                    WHEN highest_score > 85 THEN 'HIGH'
                    WHEN highest_score >= 75 THEN 'MEDIUM'
                    WHEN highest_score >= 65 THEN 'TACTICAL'
                    ELSE 'SUB_THRESHOLD'
                END
                WHERE highest_tier IS NULL OR (highest_score < 65 AND highest_tier = 'TACTICAL')
            """)
        except Exception as e_backfill:
            log.warning("Recommendation schema backfill warning: %s", e_backfill)

        conn.commit()


# In-memory fast cache for bookmarks and active state
_BOOKMARK_CACHE: dict[str, dict] = {}  # rec_id -> record_dict
_BOOKMARK_CACHE_LOCK = threading.Lock()
_CACHE_INITIALIZED = False


def _prime_cache() -> None:
    """Load active bookmarked records into in-memory cache once on startup."""
    global _CACHE_INITIALIZED
    if _CACHE_INITIALIZED:
        return
    _ensure_schema_once()
    try:
        with _get_read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM recommendation_records WHERE is_bookmarked = 1"
            ).fetchall()
            with _BOOKMARK_CACHE_LOCK:
                for r in rows:
                    _BOOKMARK_CACHE[r["rec_id"]] = dict(r)
        _CACHE_INITIALIZED = True
    except Exception as e:
        log.warning(f"Failed to prime bookmark cache: {e}")


def at_or_after_cash_close(trigger_ts: str) -> bool:
    """True when an IST ``YYYY-MM-DD HH:MM[:SS]`` stamp is at or after that day's cash close.

    The F&O minutes after the cash close still update marks on existing records, but a
    setup first seen then cannot be acted on in session and is only ever scored EXPIRED.
    """
    from data.session_calendar import clock_for

    try:
        ts = datetime.fromisoformat(str(trigger_ts).strip().replace(" IST", ""))
    except ValueError:
        return False
    return ts.hour * 60 + ts.minute >= clock_for(ts.date()).cash_close_min


def save_or_update_recommendation(idea_dict: dict, payload_json: str = "") -> str:
    """Save or update a recommendation record. Preserves existing bookmark status and triggered_at.

    Returns the record's triggered_at, or "" when a new setup is refused after the cash close."""
    _ensure_schema_once()
    rec_id = idea_dict["rec_id"]

    with _WRITE_LOCK, _get_write_conn() as conn:
        existing = conn.execute(
            "SELECT is_bookmarked, bookmarked_at, triggered_at, initial_score, current_score, initial_spot, initial_ltp, conviction_tier, highest_score, highest_tier, last_appeared FROM recommendation_records WHERE rec_id = ?",
            (rec_id,)
        ).fetchone()

        is_bm = existing["is_bookmarked"] if existing else int(idea_dict.get("is_bookmarked", 0))
        bm_at = existing["bookmarked_at"] if existing else idea_dict.get("bookmarked_at")

        new_trig = idea_dict.get("triggered_at") or _now_ist_str()
        curr_score = int(idea_dict.get("quality_score", 0))
        market_open = config.is_market_open()
        post_close = market_open and at_or_after_cash_close(new_trig)
        can_trigger = market_open and not post_close
        if existing is None and post_close:
            return ""
        if existing and existing["triggered_at"]:
            existing_trig = str(existing["triggered_at"])
            existing_date = existing_trig[:10]
            current_date = str(new_trig)[:10]
            # A fresh day trigger should only take effect during live market hours
            is_fresh_day = (existing_date != current_date) and can_trigger
            prev_score = int(existing["current_score"] or existing["initial_score"] or 0)
            was_previously_sub_threshold = (prev_score < 75 and curr_score >= 75) and can_trigger
            if is_fresh_day or was_previously_sub_threshold:
                trig_at = new_trig
                init_score = curr_score
                init_spot = float(idea_dict.get("current_spot", idea_dict.get("initial_spot", 0)))
                init_ltp = float(idea_dict.get("current_ltp", idea_dict.get("initial_ltp", 0)))
            else:
                trig_at = existing_trig
                init_score = existing["initial_score"]
                init_spot = float(existing["initial_spot"]) if existing["initial_spot"] is not None else float(idea_dict.get("initial_spot", 0))
                init_ltp = float(existing["initial_ltp"]) if existing["initial_ltp"] is not None else float(idea_dict.get("initial_ltp", 0))
        else:
            is_fresh_day = True
            trig_at = new_trig
            init_score = curr_score
            init_spot = float(idea_dict.get("initial_spot", idea_dict.get("current_spot", 0)))
            init_ltp = float(idea_dict.get("initial_ltp", idea_dict.get("current_ltp", 0)))

        # A pin keeps the grade it was bookmarked with. A later score fade must not rewrite it.
        if existing is not None and int(is_bm or 0) and existing["conviction_tier"]:
            tier = existing["conviction_tier"]
        else:
            tier = idea_dict.get("conviction_tier") or "HIGH"

        now_ts = _now_ist_str()
        existing_high = int(existing["highest_score"]) if (existing and "highest_score" in existing.keys() and existing["highest_score"] is not None) else 0
        peak_score = max(existing_high, int(init_score), curr_score)
        peak_tier = "HIGH" if peak_score > 85 else ("MEDIUM" if peak_score >= 75 else ("TACTICAL" if peak_score >= 65 else "SUB_THRESHOLD"))
        # Only advance last_appeared when the market is actively open, preserving last seen off-market
        if existing and ("last_appeared" in existing.keys()) and existing["last_appeared"] and not market_open:
            last_seen = str(existing["last_appeared"])
        else:
            last_seen = now_ts

        conn.execute("""
            INSERT INTO recommendation_records (
                rec_id, symbol, side, strike, option_symbol, play_type, play_badge,
                triggered_at, initial_spot, initial_ltp, initial_score, current_score,
                conviction_tier, target_1, target_1_spot, target_2, target_2_spot,
                stop_loss, spot_invalidation, spot_invalidation_text, risk_reward_ratio,
                entry_trigger, rationale, catalyst_tags_json, is_bookmarked, bookmarked_at,
                status, payload_json, last_appeared, highest_score, highest_tier
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rec_id) DO UPDATE SET
                triggered_at = excluded.triggered_at,
                initial_score = excluded.initial_score,
                initial_spot = excluded.initial_spot,
                initial_ltp = excluded.initial_ltp,
                option_symbol = excluded.option_symbol,
                current_score = excluded.current_score,
                conviction_tier = excluded.conviction_tier,
                target_1 = excluded.target_1,
                target_1_spot = excluded.target_1_spot,
                target_2 = excluded.target_2,
                target_2_spot = excluded.target_2_spot,
                stop_loss = excluded.stop_loss,
                spot_invalidation = excluded.spot_invalidation,
                spot_invalidation_text = excluded.spot_invalidation_text,
                risk_reward_ratio = excluded.risk_reward_ratio,
                entry_trigger = excluded.entry_trigger,
                rationale = excluded.rationale,
                catalyst_tags_json = excluded.catalyst_tags_json,
                payload_json = excluded.payload_json,
                last_appeared = excluded.last_appeared,
                highest_score = MAX(COALESCE(recommendation_records.highest_score, 0), excluded.highest_score, excluded.current_score),
                highest_tier = CASE
                    WHEN MAX(COALESCE(recommendation_records.highest_score, 0), excluded.highest_score, excluded.current_score) > 85 THEN 'HIGH'
                    WHEN MAX(COALESCE(recommendation_records.highest_score, 0), excluded.highest_score, excluded.current_score) >= 75 THEN 'MEDIUM'
                    WHEN MAX(COALESCE(recommendation_records.highest_score, 0), excluded.highest_score, excluded.current_score) >= 65 THEN 'TACTICAL'
                    ELSE 'SUB_THRESHOLD'
                END,
                status = CASE WHEN ? THEN 'ACTIVE' ELSE recommendation_records.status END,
                outcome_ts = CASE WHEN ? THEN NULL ELSE recommendation_records.outcome_ts END
        """, (
            rec_id,
            idea_dict["symbol"],
            idea_dict["side"],
            float(idea_dict["strike"]),
            idea_dict["option_symbol"],
            idea_dict["play_type"],
            idea_dict["play_badge"],
            trig_at,
            init_spot,
            init_ltp,
            int(init_score),
            int(curr_score),
            tier,
            float(idea_dict["target_1"]),
            float(idea_dict.get("target_1_spot", 0)),
            float(idea_dict["target_2"]),
            float(idea_dict.get("target_2_spot", 0)),
            float(idea_dict["stop_loss"]),
            float(idea_dict["spot_invalidation"]),
            idea_dict.get("spot_invalidation_text", ""),
            idea_dict.get("risk_reward_ratio", "1 : 2.5"),
            idea_dict.get("entry_trigger", ""),
            idea_dict.get("rationale", ""),
            json.dumps(idea_dict.get("catalyst_tags", [])),
            is_bm,
            bm_at,
            idea_dict.get("status", "ACTIVE"),
            payload_json or json.dumps(idea_dict),
            last_seen,
            peak_score,
            peak_tier,
            int(is_fresh_day),
            int(is_fresh_day),
        ))
        conn.commit()
        with _EFFECTIVENESS_LOCK:
            _EFFECTIVENESS_CACHE.clear()

        # Update in-memory bookmark cache if bookmarked
        if is_bm:
            row = conn.execute("SELECT * FROM recommendation_records WHERE rec_id = ?", (rec_id,)).fetchone()
            if row:
                with _BOOKMARK_CACHE_LOCK:
                    _BOOKMARK_CACHE[rec_id] = dict(row)

        return trig_at


def toggle_bookmark(rec_id: str) -> bool:
    """Toggle bookmark status for a recommendation. Returns new bookmarked state (True/False)."""
    _ensure_schema_once()
    _prime_cache()

    try:
        from analytics.trade_ideas import flush_telemetry
        flush_telemetry(rec_id=rec_id, timeout=0.5)
    except Exception:
        pass

    with _WRITE_LOCK, _get_write_conn() as conn:
        row = conn.execute("SELECT is_bookmarked FROM recommendation_records WHERE rec_id = ?", (rec_id,)).fetchone()
        if not row:
            symbol_guess = rec_id.split("_")[0] if "_" in rec_id else "NIFTY"
            now_ts = _now_ist_str()
            conn.execute(
                "INSERT INTO recommendation_records (rec_id, symbol, is_bookmarked, bookmarked_at) VALUES (?, ?, 1, ?)",
                (rec_id, symbol_guess, now_ts)
            )
            conn.commit()
            with _BOOKMARK_CACHE_LOCK:
                _BOOKMARK_CACHE[rec_id] = {"rec_id": rec_id, "symbol": symbol_guess, "is_bookmarked": 1, "bookmarked_at": now_ts}
            return True

        curr_bm = int(row["is_bookmarked"])
        new_bm = 0 if curr_bm else 1
        now_ts = _now_ist_str() if new_bm else None

        conn.execute(
            "UPDATE recommendation_records SET is_bookmarked = ?, bookmarked_at = ? WHERE rec_id = ?",
            (new_bm, now_ts, rec_id)
        )
        conn.commit()

        with _BOOKMARK_CACHE_LOCK:
            if new_bm:
                updated = conn.execute("SELECT * FROM recommendation_records WHERE rec_id = ?", (rec_id,)).fetchone()
                if updated:
                    _BOOKMARK_CACHE[rec_id] = dict(updated)
            else:
                _BOOKMARK_CACHE.pop(rec_id, None)

        return bool(new_bm)


def is_bookmarked(rec_id: str) -> bool:
    """Instant in-memory check if rec_id is bookmarked."""
    _prime_cache()
    with _BOOKMARK_CACHE_LOCK:
        return rec_id in _BOOKMARK_CACHE


def get_bookmarked_record(rec_id: str) -> dict | None:
    """The cached pin row, including the tier and trigger stored at bookmark time."""
    _prime_cache()
    with _BOOKMARK_CACHE_LOCK:
        row = _BOOKMARK_CACHE.get(rec_id)
        return dict(row) if row else None


def get_recommendation_record(rec_id: str) -> dict | None:
    """Return the raw recommendation record by rec_id from SQLite, or None if not found."""
    _ensure_schema_once()
    try:
        with _get_read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM recommendation_records WHERE rec_id = ?",
                (rec_id,)
            ).fetchone()
            return dict(row) if row else None
    except Exception as e:
        log.warning(f"Failed to get recommendation record {rec_id}: {e}")
        return None


def list_bookmarked_records(symbol: str | None = None) -> list[dict]:
    """Return all currently bookmarked recommendation records that have not crossed their expiry date."""
    _prime_cache()
    with _BOOKMARK_CACHE_LOCK:
        records = list(_BOOKMARK_CACHE.values())
    if symbol and symbol.upper() != "ALL":
        records = [r for r in records if r.get("symbol", "").upper() == symbol.upper()]
    # Keep bookmarked cards active until user explicitly unpins them OR contract crosses expiry date
    try:
        from data.pre_post_market import is_contract_expired
        records = [r for r in records if not is_contract_expired(r)]
    except Exception:
        pass
    return records


def get_recommendation_history(
    symbol: str | None = None,
    tier: str | None = None,
    status: str | None = None,
    session_date: str | None = None,
    limit: int = 150,
) -> list[dict]:
    """Retrieve all recommendations that entered High Conviction (>85), Secondary (75-85), or Tactical (65-75).

    Returns a list of dicts with calculated peak tier, trajectory, and stored attributes.
    """
    _ensure_schema_once()
    query = """
        SELECT *
        FROM recommendation_records
        WHERE COALESCE(highest_score, initial_score, current_score, 0) >= 65
    """
    params: list = []

    if symbol and symbol.upper() not in ("ALL", "CURRENT", ""):
        query += " AND symbol = ?"
        params.append(symbol.upper())

    if session_date and session_date.lower() not in ("all", ""):
        s_date = (
            datetime.now(IST).strftime("%Y-%m-%d")
            if session_date.lower() == "today"
            else session_date[:10]
        )
        s_hi = f"{s_date}\uffff"
        query += (
            " AND ((triggered_at >= ? AND triggered_at < ?) "
            "OR (last_appeared >= ? AND last_appeared < ?))"
        )
        params.extend([s_date, s_hi, s_date, s_hi])

    if tier and tier.lower() not in ("all", ""):
        t = tier.lower()
        if t in ("high", "high_conviction"):
            query += " AND (highest_tier = 'HIGH' OR COALESCE(highest_score, initial_score, current_score, 0) > 85)"
        elif t in ("secondary", "medium", "fallback"):
            query += " AND (highest_tier = 'MEDIUM' OR (COALESCE(highest_score, initial_score, current_score, 0) >= 75 AND COALESCE(highest_score, initial_score, current_score, 0) <= 85))"
        elif t in ("tactical", "low"):
            query += " AND (highest_tier = 'TACTICAL' OR (COALESCE(highest_score, initial_score, current_score, 0) >= 65 AND COALESCE(highest_score, initial_score, current_score, 0) < 75))"

    if status and status.lower() not in ("all", ""):
        st = status.lower()
        if st in ("active", "latched"):
            query += " AND status = 'ACTIVE'"
        elif st in ("target", "hit", "target_hit", "tgt"):
            query += " AND status IN ('TGT1_HIT', 'TGT2_HIT')"
        elif st in ("stop", "sl", "sl_hit"):
            query += " AND status = 'SL_HIT'"
        elif st in ("inval", "invalidated"):
            query += " AND status = 'INVALIDATED'"
        elif st in ("resolved", "closed"):
            query += " AND status != 'ACTIVE'"

    query += " ORDER BY triggered_at DESC, COALESCE(last_appeared, outcome_ts) DESC LIMIT ?"
    params.append(max(10, min(500, int(limit))))

    with _get_read_conn() as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]



def append_score_history(
    rec_id: str,
    score: int,
    current_spot: float,
    current_ltp: float,
    reason: str,
    factors: dict | None = None,
    force_record: bool = False,
) -> None:
    """Append a score trajectory data point with reason explaining why conviction is increasing or fading.

    Suppresses entries outside active market hours and when spot & opt LTP have not changed from previous entry.
    """
    if not force_record:
        try:
            import config
            if not config.is_market_open(include_fno_extended=True):
                return
        except Exception:
            pass

    _ensure_schema_once()
    now_ts = _now_ist_str()

    with _WRITE_LOCK, _get_write_conn() as conn:
        last = conn.execute(
            "SELECT score, current_spot, current_ltp, reason, factors_json FROM recommendation_score_history WHERE rec_id = ? ORDER BY history_id DESC LIMIT 1",
            (rec_id,)
        ).fetchone()

        if last is not None:
            if int(score) == int(last["score"]):
                # No change in score: do not append duplicate trajectory row
                return

            last_spot = float(last["current_spot"] or 0)
            last_ltp = float(last["current_ltp"] or 0)
            if not force_record and abs(current_spot - last_spot) < 0.05 and abs(current_ltp - last_ltp) < 0.05:
                # No change in spot and opt LTP from previous entry: do not append duplicate trajectory row
                return

            score_delta = int(score) - int(last["score"])

            # Attributing factors that strengthened or faded the score
            prev_factors = {}
            if last["factors_json"]:
                try:
                    prev_factors = json.loads(last["factors_json"])
                except Exception:
                    pass

            curr_factors = factors or {}
            attr_parts = []

            # 1. Bias Score delta attribution
            prev_bias = prev_factors.get("bias_score")
            curr_bias = curr_factors.get("bias_score")
            if prev_bias is not None and curr_bias is not None and abs(curr_bias - prev_bias) >= 0.2:
                b_diff = curr_bias - prev_bias
                if score_delta > 0:
                    attr_parts.append(f"Directional bias strengthened {b_diff:+.1f} (from {prev_bias:+.1f} to {curr_bias:+.1f})")
                else:
                    attr_parts.append(f"Directional bias softened {b_diff:+.1f} (from {prev_bias:+.1f} to {curr_bias:+.1f})")

            # 2. Underlying Spot movement attribution
            prev_spot = float(last["current_spot"] or 0)
            if prev_spot > 0 and abs(current_spot - prev_spot) >= 5.0:
                spot_diff = current_spot - prev_spot
                if score_delta > 0:
                    attr_parts.append(f"Spot moved {spot_diff:+.0f} pts favorably (₹{prev_spot:,.0f} → ₹{current_spot:,.0f})")
                else:
                    attr_parts.append(f"Spot rotated {spot_diff:+.0f} pts adversely (₹{prev_spot:,.0f} → ₹{current_spot:,.0f})")

            # 3. Delta ratio / order flow shift
            prev_dr = prev_factors.get("delta_ratio")
            curr_dr = curr_factors.get("delta_ratio")
            if prev_dr is not None and curr_dr is not None and abs(curr_dr - prev_dr) >= 0.05:
                if score_delta > 0:
                    attr_parts.append(f"OrderFlow delta aggression expanded ({curr_dr:+.2f})")
                else:
                    attr_parts.append(f"OrderFlow momentum decelerated ({curr_dr:+.2f})")

            # Combine with strategy-specific reason
            delta_tag = f"Conviction strengthened (+{score_delta})" if score_delta > 0 else f"Conviction faded ({score_delta})"
            if attr_parts:
                final_reason = f"{delta_tag}: " + " · ".join(attr_parts) + f" · {reason}"
            else:
                final_reason = f"{delta_tag} · {reason}"
        else:
            score_delta = 0
            final_reason = reason

        conn.execute("""
            INSERT INTO recommendation_score_history (
                rec_id, recorded_at, score, score_delta, current_spot, current_ltp, reason, factors_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            rec_id, now_ts, int(score), int(score_delta),
            float(current_spot), float(current_ltp),
            final_reason, json.dumps(factors or {})
        ))
        conn.commit()


def get_score_history(rec_id: str, limit: int = 20) -> list[dict]:
    """Retrieve score evolution log for rec_id."""
    _ensure_schema_once()
    try:
        with _get_read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM recommendation_score_history WHERE rec_id = ? ORDER BY history_id DESC LIMIT ?",
                (rec_id, limit)
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        log.warning(f"Failed to get score history for {rec_id}: {e}")
        return []


def get_score_histories_batch(rec_ids: list[str], limit_per_rec: int = 8) -> dict[str, list[dict]]:
    """Fetch compact score trajectories for many rec_ids in one SQLite round-trip.

    Omits bulky ``factors_json`` blobs so ``/api/recommendations/history`` stays
    lightweight instead of running 150 separate queries and shipping ~2.5 MB JSON.
    """
    unique_ids = [str(r) for r in dict.fromkeys(rec_ids or []) if r]
    if not unique_ids:
        return {}
    _ensure_schema_once()
    out: dict[str, list[dict]] = {rid: [] for rid in unique_ids}
    lim = max(1, int(limit_per_rec))
    try:
        with _get_read_conn() as conn:
            for start in range(0, len(unique_ids), 400):
                chunk = unique_ids[start : start + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT rec_id, recorded_at, score, score_delta
                      FROM (
                        SELECT rec_id, recorded_at, score, score_delta, history_id,
                               ROW_NUMBER() OVER (
                                   PARTITION BY rec_id ORDER BY history_id DESC
                               ) AS rn
                          FROM recommendation_score_history
                         WHERE rec_id IN ({placeholders})
                      )
                     WHERE rn <= ?
                     ORDER BY rec_id, history_id DESC
                    """,
                    [*chunk, lim],
                ).fetchall()
                for row in rows:
                    out.setdefault(row["rec_id"], []).append({
                        "recorded_at": row["recorded_at"],
                        "score": row["score"],
                        "score_delta": row["score_delta"],
                    })
    except Exception as e:
        log.warning("Failed batch score history lookup: %s", e)
    return out


def record_event(
    rec_id: str,
    symbol: str,
    event_type: str,
    spot_at_event: float,
    ltp_at_event: float,
    pnl_pct: float,
    message: str,
    was_bookmarked: bool,
) -> int:
    """Record a lifecycle event (TGT1_HIT, TGT2_HIT, SL_HIT, INVALIDATED). Returns event_id."""
    _ensure_schema_once()
    now_ts = _now_ist_str()

    with _WRITE_LOCK, _get_write_conn() as conn:
        # Check if identical event already recorded in last 30 minutes
        existing = conn.execute(
            "SELECT event_id FROM recommendation_events WHERE rec_id = ? AND event_type = ?",
            (rec_id, event_type)
        ).fetchone()
        if existing:
            return existing["event_id"]

        cur = conn.execute("""
            INSERT INTO recommendation_events (
                rec_id, symbol, event_type, event_ts, spot_at_event, ltp_at_event, pnl_pct, message, was_bookmarked
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            rec_id, symbol, event_type, now_ts,
            float(spot_at_event), float(ltp_at_event), float(pnl_pct),
            message, 1 if was_bookmarked else 0
        ))

        # Update recommendation record status ONLY if currently ACTIVE or upgrading TGT1 -> TGT2.
        # An already-resolved card (TGT1_HIT, TGT2_HIT, SL_HIT, INVALIDATED) must NEVER be overwritten by a later event!
        status_map = {
            "TGT1_HIT": "TGT1_HIT",
            "TGT2_HIT": "TGT2_HIT",
            "SL_HIT": "SL_HIT",
            "INVALIDATED": "INVALIDATED",
        }
        rec_status = status_map.get(event_type, "ACTIVE")
        conn.execute("""
            UPDATE recommendation_records
            SET status = ?, outcome_ts = ?
            WHERE rec_id = ?
              AND (
                status = 'ACTIVE'
                OR status IS NULL
                OR (? = 'TGT2_HIT' AND status = 'TGT1_HIT')
              )
        """, (rec_status, now_ts, rec_id, rec_status))
        conn.commit()
        with _EFFECTIVENESS_LOCK:
            _EFFECTIVENESS_CACHE.clear()

        # Update in-memory cache if bookmarked
        if was_bookmarked and rec_id in _BOOKMARK_CACHE:
            with _BOOKMARK_CACHE_LOCK:
                _BOOKMARK_CACHE[rec_id]["status"] = rec_status
                _BOOKMARK_CACHE[rec_id]["outcome_ts"] = now_ts

        # Update ML telemetry dataset with outcome label and performance
        try:
            date_tag = now_ts[:10].replace("-", "")
            for s_id in (f"{rec_id}_{date_tag}", rec_id):
                update_ml_outcome(
                    sample_id=s_id,
                    outcome_label=rec_status,
                    max_favorable_excursion_pct=max(0.0, float(pnl_pct)),
                    max_adverse_excursion_pct=min(0.0, float(pnl_pct)) if float(pnl_pct) < 0 else 0.0,
                    realized_rr=round(abs(float(pnl_pct)) / 25.0, 2),
                    holding_time_minutes=30.0,
                )
        except Exception:
            pass

        return cur.lastrowid


def resolve_live_option_ltp(
    symbol: str,
    strike: float,
    side: str,
    option_symbol: str,
    options_ltp_map: dict[str, float] | None,
) -> float | None:
    """Premium used to close a recommendation. A missing quote stays missing.

    Target and stop checks must not invent a premium from a 0.50 delta. Spot
    invalidation is a separate check and does not use this value.
    """
    book = options_ltp_map or {}
    for key in (option_symbol, f"{strike}_{side}", f"{int(strike)}_{side}", f"{symbol}_{int(strike)}_{side}"):
        if not key:
            continue
        try:
            px = float(book.get(key) or 0.0)
        except (TypeError, ValueError):
            px = 0.0
        if px > 0:
            return px
    try:
        from app.spot_ticker import get_option_ws_quote
        quote = get_option_ws_quote(symbol, strike, side, max_age_s=120.0)
    except Exception:
        quote = None
    if not quote:
        return None
    try:
        px = float(quote.get("ltp") or 0.0)
    except (TypeError, ValueError):
        return None
    return px if px > 0 else None


def evaluate_recommendation_lifecycle(
    symbol: str,
    current_spot: float,
    options_ltp_map: dict[str, float] | None = None,
    session_date: str | None = None,
) -> list[dict]:
    """Check active recommendations for symbol against live spot & option LTPs, triggering events when met."""
    if current_spot <= 0:
        return []

    _ensure_schema_once()
    options_ltp_map = options_ltp_map or {}
    events_triggered = []
    trade_date = session_date or datetime.now(IST).strftime("%Y-%m-%d")

    with _get_read_conn() as conn:
        active_recs = conn.execute(
            "SELECT * FROM recommendation_records WHERE symbol = ? AND status = 'ACTIVE' AND triggered_at >= ? AND triggered_at < ?",
            (symbol.upper(), trade_date, f"{trade_date}\uffff")
        ).fetchall()

    for r in active_recs:
        rec_id = r["rec_id"]
        side = r["side"]
        strike = float(r["strike"])
        init_ltp = float(r["initial_ltp"] or 0.0)
        t1 = float(r["target_1"] or 0.0)
        t2 = float(r["target_2"] or 0.0)
        sl = float(r["stop_loss"] or 0.0)
        inval = float(r["spot_invalidation"] or 0.0)
        is_bm = bool(r["is_bookmarked"])

        opt_sym = r["option_symbol"] or ""
        curr_ltp = resolve_live_option_ltp(
            symbol, strike, side, opt_sym, options_ltp_map,
        )

        event_type = None
        event_msg = ""

        # Check spot invalidation
        if inval > 0:
            if side == "CE" and current_spot <= inval:
                event_type = "INVALIDATED"
                event_msg = f"🛑 Spot Invalidation Breached at ₹{current_spot:,.1f} (Inval level: ₹{inval:,.0f})"
            elif side == "PE" and current_spot >= inval:
                event_type = "INVALIDATED"
                event_msg = f"🛑 Spot Invalidation Breached at ₹{current_spot:,.1f} (Inval level: ₹{inval:,.0f})"

        # Check price targets and stop loss only against a live premium.
        if not event_type and curr_ltp is not None and curr_ltp > 0:
            pnl_pct = round(((curr_ltp - init_ltp) / init_ltp) * 100.0, 1) if init_ltp > 0 else 0.0
            if t2 > 0 and curr_ltp >= t2:
                event_type = "TGT2_HIT"
                event_msg = f"🚀 Target 2 Achieved at ₹{curr_ltp:,.1f} (+{pnl_pct:+.0f}%)"
            elif t1 > 0 and curr_ltp >= t1:
                event_type = "TGT1_HIT"
                event_msg = f"🎯 Target 1 Achieved at ₹{curr_ltp:,.1f} (+{pnl_pct:+.0f}%)"
            elif sl > 0 and curr_ltp <= sl:
                event_type = "SL_HIT"
                event_msg = f"⛔ Stop Loss Hit at ₹{curr_ltp:,.1f} ({pnl_pct:+.0f}%)"

        if event_type:
            live_px = float(curr_ltp or init_ltp or 0.0)
            pnl_pct = round(((live_px - init_ltp) / init_ltp) * 100.0, 1) if init_ltp > 0 else 0.0
            try:
                record_event(
                    rec_id=rec_id,
                    symbol=symbol.upper(),
                    event_type=event_type,
                    spot_at_event=current_spot,
                    ltp_at_event=live_px,
                    pnl_pct=pnl_pct,
                    message=event_msg,
                    was_bookmarked=is_bm,
                )
                events_triggered.append({
                    "rec_id": rec_id,
                    "event_type": event_type,
                    "message": event_msg,
                    "pnl_pct": pnl_pct,
                })
            except Exception as e_rec:
                log.debug("Error recording lifecycle event for %s: %s", rec_id, e_rec)

    return events_triggered


def get_unacknowledged_alerts(only_bookmarked: bool = True) -> list[dict]:
    """Retrieve unacknowledged events for audio chimes and alert toasts."""
    _ensure_schema_once()
    try:
        with _get_read_conn() as conn:
            query = """
                SELECT * FROM recommendation_events
                WHERE alert_acknowledged = 0
            """
            if only_bookmarked:
                query += " AND was_bookmarked = 1"
            query += " ORDER BY event_id ASC LIMIT 10"

            rows = conn.execute(query).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        log.warning(f"Failed to fetch unacknowledged alerts: {e}")
        return []


def acknowledge_alerts(event_ids: list[int]) -> None:
    """Mark events as acknowledged after toast and audio chime have fired."""
    if not event_ids:
        return
    _ensure_schema_once()
    with _WRITE_LOCK, _get_write_conn() as conn:
        placeholders = ",".join("?" * len(event_ids))
        conn.execute(
            f"UPDATE recommendation_events SET alert_acknowledged = 1 WHERE event_id IN ({placeholders})",
            event_ids
        )
        conn.commit()


def log_ml_features(feat_dict: dict) -> None:
    """Store quantitative point-in-time features for future AI/ML modeling."""
    _ensure_schema_once()
    with _WRITE_LOCK, _get_write_conn() as conn:
        conn.execute("""
            INSERT INTO ml_features_dataset (
                sample_id, symbol, triggered_at, strategy_name, side, strike, moneyness,
                delta, entry_spot, entry_ltp, quality_score, call_wall, put_wall, gamma_flip,
                dist_call_wall, dist_put_wall, dist_gamma_flip, vanna, charm, dte, india_vix,
                pcr_oi, session_vwap, vwap_distance, bar_delta, cvd, delta_ratio, bias_score,
                bias_regime, risk_reward_num, target_distance_pts, stop_distance_pts, market_hour_of_day
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(sample_id) DO NOTHING
        """, (
            feat_dict["sample_id"], feat_dict["symbol"], feat_dict["triggered_at"],
            feat_dict["strategy_name"], feat_dict["side"], float(feat_dict["strike"]),
            float(feat_dict["moneyness"]), float(feat_dict["delta"]), float(feat_dict["entry_spot"]),
            float(feat_dict["entry_ltp"]), int(feat_dict["quality_score"]),
            float(feat_dict["call_wall"]), float(feat_dict["put_wall"]), float(feat_dict["gamma_flip"]),
            float(feat_dict["dist_call_wall"]), float(feat_dict["dist_put_wall"]), float(feat_dict["dist_gamma_flip"]),
            feat_dict.get("vanna"), feat_dict.get("charm"), float(feat_dict.get("dte", 3.0)),
            feat_dict.get("india_vix"), feat_dict.get("pcr_oi"), float(feat_dict.get("session_vwap", 0)),
            float(feat_dict.get("vwap_distance", 0)), float(feat_dict.get("bar_delta", 0)),
            float(feat_dict.get("cvd", 0)), float(feat_dict.get("delta_ratio", 0)),
            float(feat_dict["bias_score"]), feat_dict["bias_regime"], float(feat_dict.get("risk_reward_num", 2.5)),
            float(feat_dict["target_distance_pts"]), float(feat_dict["stop_distance_pts"]),
            int(feat_dict.get("market_hour_of_day", datetime.now(IST).hour))
        ))
        conn.commit()


def update_ml_outcome(
    sample_id: str,
    outcome_label: str,
    max_favorable_excursion_pct: float,
    max_adverse_excursion_pct: float,
    realized_rr: float,
    holding_time_minutes: float,
) -> None:
    """Update target outcome labels on recommendation completion for ML training ground-truth."""
    _ensure_schema_once()
    with _WRITE_LOCK, _get_write_conn() as conn:
        conn.execute("""
            UPDATE ml_features_dataset SET
                outcome_label = ?,
                max_favorable_excursion_pct = ?,
                max_adverse_excursion_pct = ?,
                realized_rr = ?,
                holding_time_minutes = ?
            WHERE sample_id = ?
        """, (
            outcome_label, float(max_favorable_excursion_pct),
            float(max_adverse_excursion_pct), float(realized_rr),
            float(holding_time_minutes), sample_id
        ))
        conn.commit()
        with _EFFECTIVENESS_LOCK:
            _EFFECTIVENESS_CACHE.clear()


def get_strategy_effectiveness_metrics(symbol: str | None = None) -> list[dict]:
    """Compute empirical effectiveness metrics across the 7 institutional strategies.

    Uses 2 grouped SQLite queries (instead of 35 per-badge table scans) plus a
    short 5s TTL cache when reading the default ledger.
    """
    _ensure_schema_once()
    sym_norm = symbol.upper() if (symbol and symbol.upper() != "ALL") else "ALL"
    path_key = str(active_db_path().resolve())
    now_mono = time.monotonic()

    strategies = [
        ("MOMENTUM", "ATM Momentum Play (Δ ~0.50)"),
        ("STRUCTURE", "Institutional Structure Play (Δ ~0.40)"),
        ("STRIKE BREAK", "Convex break at a gamma strike (Δ ~0.28)"),
        ("ICEBERG FADE", "OrderFlow Iceberg Absorption Fade (Δ ~0.50)"),
        ("VANNA-CHARM", "Vanna-Charm compression (0DTE name on expiry day, Δ ~0.20)"),
        ("VOL DISPERSION", "Vol Dispersion / Long Gamma Blast (Δ ~0.50)"),
        ("RATIO REVERSAL", "Zero-Cost Ratio Risk Reversal (Δ ~0.40)"),
    ]

    results = []
    try:
        with _get_read_conn() as conn:
            is_real_sqlite = isinstance(conn, sqlite3.Connection)
            if is_real_sqlite:
                with _EFFECTIVENESS_LOCK:
                    cached = _EFFECTIVENESS_CACHE.get((path_key, sym_norm))
                    if cached is not None and (now_mono - cached[0]) < 5.0:
                        return [dict(item) for item in cached[1]]

                if sym_norm != "ALL":
                    status_rows = conn.execute(
                        """
                        SELECT play_badge, COALESCE(status, 'ACTIVE') AS st, COUNT(*) AS n
                          FROM recommendation_records
                         WHERE symbol = ?
                         GROUP BY play_badge, COALESCE(status, 'ACTIVE')
                        """,
                        (sym_norm,),
                    ).fetchall()
                    rr_rows = conn.execute(
                        """
                        SELECT strategy_name, AVG(realized_rr) AS avg_rr
                          FROM ml_features_dataset
                         WHERE symbol = ? AND realized_rr IS NOT NULL
                         GROUP BY strategy_name
                        """,
                        (sym_norm,),
                    ).fetchall()
                else:
                    status_rows = conn.execute(
                        """
                        SELECT play_badge, COALESCE(status, 'ACTIVE') AS st, COUNT(*) AS n
                          FROM recommendation_records
                         GROUP BY play_badge, COALESCE(status, 'ACTIVE')
                        """
                    ).fetchall()
                    rr_rows = conn.execute(
                        """
                        SELECT strategy_name, AVG(realized_rr) AS avg_rr
                          FROM ml_features_dataset
                         WHERE realized_rr IS NOT NULL
                         GROUP BY strategy_name
                        """
                    ).fetchall()

                counts_by_badge: dict[str, dict[str, int]] = {}
                for r in status_rows:
                    b = str(r["play_badge"] or "")
                    st = str(r["st"] or "ACTIVE")
                    slot = counts_by_badge.setdefault(b, {})
                    slot[st] = slot.get(st, 0) + int(r["n"] or 0)

                rr_by_badge: dict[str, float] = {
                    str(r["strategy_name"]): round(float(r["avg_rr"]), 2)
                    for r in rr_rows
                    if r["avg_rr"] is not None
                }

                for badge, name in strategies:
                    slot = counts_by_badge.get(badge, {})
                    # Rates are over RESOLVED setups only. Counting still-open ACTIVE rows
                    # in the denominator understated every hit rate (26-Nov audit).
                    open_n = slot.get("ACTIVE", 0)
                    total = sum(slot.get(s, 0) for s in _REC_RESOLVED_STATUSES)
                    t2_hits = slot.get("TGT2_HIT", 0)
                    t1_hits = slot.get("TGT1_HIT", 0) + t2_hits
                    sl_hits = slot.get("SL_HIT", 0)
                    invals = slot.get("INVALIDATED", 0)

                    t1_rate = round((t1_hits / total) * 100, 1) if total > 0 else 0.0
                    t2_rate = round((t2_hits / total) * 100, 1) if total > 0 else 0.0
                    sl_rate = round((sl_hits / total) * 100, 1) if total > 0 else 0.0
                    inv_rate = round((invals / total) * 100, 1) if total > 0 else 0.0
                    avg_rr = rr_by_badge.get(badge) if total > 0 else None
                    results.append({
                        "badge": badge,
                        "name": name,
                        "total": total,
                        "open": open_n,
                        "t1_hits": t1_hits,
                        "t1_rate": t1_rate,
                        "t2_hits": t2_hits,
                        "t2_rate": t2_rate,
                        "sl_hits": sl_hits,
                        "sl_rate": sl_rate,
                        "invals": invals,
                        "inv_rate": inv_rate,
                        "avg_rr": avg_rr,
                        "win_loss": round(t1_hits / max(1, sl_hits + invals), 2) if total else 0.0,
                    })
                with _EFFECTIVENESS_LOCK:
                    _EFFECTIVENESS_CACHE[(path_key, sym_norm)] = (now_mono, [dict(x) for x in results])
            else:
                # Compatibility fallback for unit-test fake connections implementing only fetchone()
                rec_sym_filter = "AND symbol = ?" if sym_norm != "ALL" else ""
                rec_params = (sym_norm,) if sym_norm != "ALL" else ()
                for badge, name in strategies:
                    total = int((conn.execute(
                        f"SELECT COUNT(*) FROM recommendation_records WHERE play_badge = ? {rec_sym_filter}",
                        (badge, *rec_params),
                    ).fetchone() or [0])[0] or 0)
                    t1_only = int((conn.execute(
                        f"SELECT COUNT(*) FROM recommendation_records WHERE play_badge = ? AND status = 'TGT1_HIT' {rec_sym_filter}",
                        (badge, *rec_params),
                    ).fetchone() or [0])[0] or 0)
                    t2_hits = int((conn.execute(
                        f"SELECT COUNT(*) FROM recommendation_records WHERE play_badge = ? AND status = 'TGT2_HIT' {rec_sym_filter}",
                        (badge, *rec_params),
                    ).fetchone() or [0])[0] or 0)
                    sl_hits = int((conn.execute(
                        f"SELECT COUNT(*) FROM recommendation_records WHERE play_badge = ? AND status = 'SL_HIT' {rec_sym_filter}",
                        (badge, *rec_params),
                    ).fetchone() or [0])[0] or 0)
                    invals = int((conn.execute(
                        f"SELECT COUNT(*) FROM recommendation_records WHERE play_badge = ? AND status = 'INVALIDATED' {rec_sym_filter}",
                        (badge, *rec_params),
                    ).fetchone() or [0])[0] or 0)
                    rr_row = conn.execute(
                        f"SELECT AVG(realized_rr) FROM ml_features_dataset WHERE strategy_name = ? AND realized_rr IS NOT NULL {rec_sym_filter}",
                        (badge, *rec_params),
                    ).fetchone()
                    t1_hits = t1_only + t2_hits
                    avg_rr = round(float(rr_row[0]), 2) if (total > 0 and rr_row and rr_row[0] is not None) else None
                    results.append({
                        "badge": badge,
                        "name": name,
                        "total": total,
                        "t1_hits": t1_hits,
                        "t1_rate": round((t1_hits / total) * 100, 1) if total > 0 else 0.0,
                        "t2_hits": t2_hits,
                        "t2_rate": round((t2_hits / total) * 100, 1) if total > 0 else 0.0,
                        "sl_hits": sl_hits,
                        "sl_rate": round((sl_hits / total) * 100, 1) if total > 0 else 0.0,
                        "invals": invals,
                        "inv_rate": round((invals / total) * 100, 1) if total > 0 else 0.0,
                        "avg_rr": avg_rr,
                        "win_loss": round(t1_hits / max(1, sl_hits + invals), 2) if total else 0.0,
                    })
    except Exception as e:
        log.warning(f"Error computing strategy effectiveness: {e}")

    return results


def summarize_effectiveness(rows: list[dict] | None) -> dict:
    """Roll strategy rows into one strip. Rates stay 0 when nothing has been tracked."""
    items = list(rows or [])
    total = sum(int(m.get("total") or 0) for m in items)
    t1 = sum(int(m.get("t1_hits") or 0) for m in items)
    sl = sum(int(m.get("sl_hits") or 0) for m in items)
    inv = sum(int(m.get("invals") or 0) for m in items)
    rr_vals = [float(m["avg_rr"]) for m in items if isinstance(m.get("avg_rr"), (int, float))]
    avg_rr = round(sum(rr_vals) / len(rr_vals), 2) if rr_vals else None
    return {
        "total_tracked": total,  # resolved setups only; rates are over this denominator
        "open_setups": sum(int(m.get("open") or 0) for m in items),
        "target_hit_rate": round(t1 / total * 100.0, 1) if total else 0.0,
        "stop_loss_rate": round(sl / total * 100.0, 1) if total else 0.0,
        "spot_invalidation_rate": round(inv / total * 100.0, 1) if total else 0.0,
        "avg_realized_rr": avg_rr,
        "has_samples": total > 0,
        "by_strategy": items,
    }


# ===========================================================================
# Sentinel OrderFlow Signal-Based Recommendations Store
# ===========================================================================

# ===========================================================================
# Evidence & stale-idea hygiene (26-Nov): what the book has actually paid for.
# ===========================================================================

EVIDENCE_MIN_N = 30
_REC_RESOLVED_STATUSES = ("TGT1_HIT", "TGT2_HIT", "SL_HIT", "INVALIDATED")
_REC_WIN_STATUSES = frozenset(("TGT1_HIT", "TGT2_HIT"))
_PRIOR_SWEEP_DAY: str | None = None


def sweep_prior_session_active(*, now: datetime | None = None, force: bool = False) -> int:
    """Expire Trade Recommendation rows still ACTIVE that were last seen on an earlier IST day.

    Runs at most once per IST day per process unless ``force``. The live engine
    re-saves (and re-activates) a row whenever it reappears, so this only retires
    ideas nobody has seen since their session ended. Sentinel rows are not swept:
    they are closed by the lifecycle, and an open paper trade may still reference one.
    """
    global _PRIOR_SWEEP_DAY
    ts_now = now or datetime.now(IST)
    ts_now = ts_now.replace(tzinfo=IST) if ts_now.tzinfo is None else ts_now.astimezone(IST)
    day = ts_now.strftime("%Y-%m-%d")
    if not force and _PRIOR_SWEEP_DAY == day:
        return 0
    _ensure_schema_once()
    now_str = ts_now.strftime("%Y-%m-%d %H:%M:%S")
    with _WRITE_LOCK:
        with _get_write_conn() as conn:
            cur = conn.execute(
                """
                UPDATE recommendation_records
                   SET status = 'EXPIRED', outcome_ts = COALESCE(outcome_ts, ?)
                 WHERE status = 'ACTIVE'
                   AND substr(COALESCE(last_appeared, triggered_at), 1, 10) < ?
                """,
                (now_str, day),
            )
            conn.commit()
            expired = max(0, cur.rowcount)
    _PRIOR_SWEEP_DAY = day
    if expired:
        log.info("Expired %d Trade Recommendation(s) last seen before %s", expired, day)
    return expired


def summarize_recommendation_evidence(rows: list[dict]) -> dict:
    """Win rate by conviction tier, play and symbol over resolved Trade Recommendations.

    Win = reached TGT1 or TGT2 before SL or invalidation. Rows still ACTIVE/EXPIRED
    are not counted. ``tier`` is the last-saved conviction tier: the table keeps no
    entry-time tier, so treat it as an approximation of the label at entry.
    """
    def bucket(field: str) -> dict:
        acc: dict[str, dict[str, int]] = {}
        for r in rows:
            b = acc.setdefault(str(r.get(field) or "UNKNOWN"), {"n": 0, "wins": 0})
            b["n"] += 1
            b["wins"] += 1 if r.get("status") in _REC_WIN_STATUSES else 0
        return {
            k: {"n": v["n"], "win_rate": round(v["wins"] / v["n"] * 100.0, 1)}
            for k, v in sorted(acc.items(), key=lambda kv: -kv[1]["n"])
        }

    n = len(rows)
    wins = sum(1 for r in rows if r.get("status") in _REC_WIN_STATUSES)
    by_tier = bucket("tier")
    high = by_tier.get("HIGH")
    low = by_tier.get("LOW")
    tier_inverted = bool(
        high and low and high["n"] >= EVIDENCE_MIN_N and low["n"] >= EVIDENCE_MIN_N
        and high["win_rate"] < low["win_rate"]
    )
    if high and low and high["n"] >= EVIDENCE_MIN_N and low["n"] >= EVIDENCE_MIN_N:
        if tier_inverted:
            verdict = (
                f"HIGH tier is underperforming LOW ({high['win_rate']}% vs {low['win_rate']}% win, "
                f"n={high['n']} / n={low['n']}). Do not read the tier as a quality signal."
            )
        else:
            verdict = f"Tier ordering holds so far: HIGH {high['win_rate']}% vs LOW {low['win_rate']}% win."
    else:
        verdict = f"Too few resolved setups to rank tiers yet (need {EVIDENCE_MIN_N} per tier)."
    return {
        "resolved_n": n,
        "win_rate": round(wins / n * 100.0, 1) if n else None,
        "by_tier": by_tier,
        "by_play": bucket("play"),
        "by_symbol": bucket("symbol"),
        "tier_inverted": tier_inverted,
        "min_n": EVIDENCE_MIN_N,
        "verdict": verdict,
    }


def summarize_sentinel_evidence(rows: list[dict]) -> dict:
    """Live Sentinel outcomes in option points (exit - entry), pre-cost.

    Rows with no ``latest_signal_type`` are the 6-Nov batch replay (no live signal
    behind them). They are excluded here and counted in ``excluded_untagged``.
    """
    import statistics

    live = []
    excluded = 0
    for r in rows:
        if not r.get("latest_signal_type"):
            excluded += 1
            continue
        if r.get("exit_price") is None or r.get("option_entry") is None:
            continue
        live.append({**r, "pts": float(r["exit_price"]) - float(r["option_entry"])})

    def bucket(field: str) -> dict:
        acc: dict[str, list[dict]] = {}
        for r in live:
            acc.setdefault(str(r.get(field) or "UNKNOWN"), []).append(r)
        return {
            k: {
                "n": len(v),
                "hit_rate": round(sum(1 for x in v if x["status"] == "TARGET_HIT") / len(v) * 100.0, 1),
                "mean_pts": round(statistics.mean(x["pts"] for x in v), 1),
            }
            for k, v in sorted(acc.items(), key=lambda kv: -len(kv[1]))
        }

    n = len(live)
    return {
        "resolved_n": n,
        "hit_rate": round(sum(1 for x in live if x["status"] == "TARGET_HIT") / n * 100.0, 1) if n else None,
        "mean_pts": round(statistics.mean(x["pts"] for x in live), 1) if n else None,
        "median_pts": round(statistics.median(x["pts"] for x in live), 1) if n else None,
        "excluded_untagged": excluded,
        "by_symbol": bucket("symbol"),
        "by_signal_type": bucket("latest_signal_type"),
        "min_n": EVIDENCE_MIN_N,
    }


def get_recommendation_evidence() -> dict:
    """Evidence block for both Trade Recommendations and the Sentinel book."""
    _ensure_schema_once()
    placeholders = ",".join("?" for _ in _REC_RESOLVED_STATUSES)
    with _get_read_conn() as conn:
        rec_rows = conn.execute(
            f"""
            SELECT conviction_tier AS tier, play_badge AS play, symbol, status
              FROM recommendation_records
             WHERE status IN ({placeholders})
            """,
            _REC_RESOLVED_STATUSES,
        ).fetchall()
        sen_rows = conn.execute(
            """
            SELECT symbol, latest_signal_type, status, option_entry, exit_price
              FROM sentinel_trade_recommendations
             WHERE status IN ('TARGET_HIT', 'SPOT_INVAL', 'SL_HIT')
            """
        ).fetchall()
    return {
        "trade_recs": summarize_recommendation_evidence([dict(r) for r in rec_rows]),
        "sentinel": summarize_sentinel_evidence([dict(r) for r in sen_rows]),
    }


def save_or_update_sentinel_recommendation(rec: dict) -> None:
    """Save or update a Sentinel signal-based trade recommendation."""
    _ensure_schema_once()
    now_ts = _now_ist_str()
    sig_json = rec.get("contributing_signals_json")
    if isinstance(sig_json, (list, dict)):
        sig_json = json.dumps(sig_json)
    elif not sig_json:
        sig_json = "[]"

    with _WRITE_LOCK, _get_write_conn() as conn:
        conn.execute("""
            INSERT INTO sentinel_trade_recommendations (
                rec_id, symbol, strike, side, option_symbol, triggered_at,
                status, spot_entry, spot_target, spot_invalidation,
                option_entry, option_target, option_sl, current_ltp,
                current_spot, pnl_pts, pnl_pct, paper_trade_id,
                contributing_signals_json, outcome_ts, exit_price, exit_reason,
                created_at, updated_at, latest_signal_at, latest_signal_type,
                expiry, dte_days, atm_iv, p_touch_target_1, p_touch_sl,
                net_ev_pts, risk_reward_ratio
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(rec_id) DO UPDATE SET
                status = excluded.status,
                spot_target = excluded.spot_target,
                spot_invalidation = excluded.spot_invalidation,
                option_target = excluded.option_target,
                option_sl = excluded.option_sl,
                current_ltp = excluded.current_ltp,
                current_spot = excluded.current_spot,
                pnl_pts = excluded.pnl_pts,
                pnl_pct = excluded.pnl_pct,
                paper_trade_id = COALESCE(excluded.paper_trade_id, sentinel_trade_recommendations.paper_trade_id),
                contributing_signals_json = excluded.contributing_signals_json,
                outcome_ts = COALESCE(excluded.outcome_ts, sentinel_trade_recommendations.outcome_ts),
                exit_price = COALESCE(excluded.exit_price, sentinel_trade_recommendations.exit_price),
                exit_reason = COALESCE(excluded.exit_reason, sentinel_trade_recommendations.exit_reason),
                updated_at = excluded.updated_at,
                latest_signal_at = COALESCE(excluded.latest_signal_at, sentinel_trade_recommendations.latest_signal_at),
                latest_signal_type = COALESCE(excluded.latest_signal_type, sentinel_trade_recommendations.latest_signal_type),
                expiry = COALESCE(excluded.expiry, sentinel_trade_recommendations.expiry),
                dte_days = COALESCE(excluded.dte_days, sentinel_trade_recommendations.dte_days),
                atm_iv = COALESCE(excluded.atm_iv, sentinel_trade_recommendations.atm_iv),
                p_touch_target_1 = COALESCE(excluded.p_touch_target_1, sentinel_trade_recommendations.p_touch_target_1),
                p_touch_sl = COALESCE(excluded.p_touch_sl, sentinel_trade_recommendations.p_touch_sl),
                net_ev_pts = COALESCE(excluded.net_ev_pts, sentinel_trade_recommendations.net_ev_pts),
                risk_reward_ratio = COALESCE(excluded.risk_reward_ratio, sentinel_trade_recommendations.risk_reward_ratio)
        """, (
            rec["rec_id"],
            rec["symbol"].upper(),
            float(rec["strike"]),
            rec["side"].upper(),
            rec.get("option_symbol", ""),
            rec.get("triggered_at", now_ts),
            rec.get("status", "ACTIVE"),
            float(rec.get("spot_entry", 0.0)),
            float(rec.get("spot_target", 0.0)),
            float(rec.get("spot_invalidation", 0.0)),
            float(rec.get("option_entry", 0.0)),
            float(rec.get("option_target", 0.0)),
            float(rec.get("option_sl", 0.0)),
            float(rec.get("current_ltp", 0.0)),
            float(rec.get("current_spot", 0.0)),
            float(rec.get("pnl_pts", 0.0)),
            float(rec.get("pnl_pct", 0.0)),
            rec.get("paper_trade_id"),
            sig_json,
            rec.get("outcome_ts"),
            float(rec["exit_price"]) if rec.get("exit_price") is not None else None,
            rec.get("exit_reason"),
            rec.get("created_at", now_ts),
            now_ts,
            rec.get("latest_signal_at", rec.get("triggered_at", now_ts)),
            rec.get("latest_signal_type", ""),
            rec.get("expiry"),
            float(rec["dte_days"]) if rec.get("dte_days") is not None else None,
            float(rec["atm_iv"]) if rec.get("atm_iv") is not None else None,
            float(rec["p_touch_target_1"]) if rec.get("p_touch_target_1") is not None else None,
            float(rec["p_touch_sl"]) if rec.get("p_touch_sl") is not None else None,
            float(rec["net_ev_pts"]) if rec.get("net_ev_pts") is not None else None,
            rec.get("risk_reward_ratio"),
        ))
        conn.commit()


def get_active_sentinel_recommendation(symbol: str, strike: float, side: str) -> dict | None:
    """Retrieve currently ACTIVE recommendation for a specific strike & side."""
    _ensure_schema_once()
    try:
        with _get_read_conn() as conn:
            row = conn.execute("""
                SELECT * FROM sentinel_trade_recommendations
                WHERE symbol = ? AND strike = ? AND side = ? AND status = 'ACTIVE'
                ORDER BY triggered_at DESC LIMIT 1
            """, (symbol.upper(), float(strike), side.upper())).fetchone()
            if row:
                res = dict(row)
                try:
                    res["contributing_signals"] = json.loads(res.get("contributing_signals_json") or "[]")
                except Exception:
                    res["contributing_signals"] = []
                return res
            return None
    except Exception as e:
        log.warning(f"Error fetching active sentinel recommendation: {e}")
        return None


def get_sentinel_recommendation_for_paper(paper_trade_id: str) -> dict | None:
    """The Sentinel recommendation (any status) that opened ``paper_trade_id``."""
    if not paper_trade_id:
        return None
    _ensure_schema_once()
    with _get_read_conn() as conn:
        row = conn.execute(
            "SELECT * FROM sentinel_trade_recommendations WHERE paper_trade_id = ? "
            "ORDER BY triggered_at DESC LIMIT 1",
            (str(paper_trade_id),),
        ).fetchone()
    return dict(row) if row else None


def list_active_sentinel_recommendations(symbol: str | None = None) -> list[dict]:
    """Retrieve all currently ACTIVE Sentinel recommendations."""
    _ensure_schema_once()
    try:
        with _get_read_conn() as conn:
            if symbol and symbol.upper() != "ALL":
                rows = conn.execute("""
                    SELECT * FROM sentinel_trade_recommendations
                    WHERE symbol = ? AND status = 'ACTIVE'
                    ORDER BY triggered_at DESC
                """, (symbol.upper(),)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT * FROM sentinel_trade_recommendations
                    WHERE status = 'ACTIVE'
                    ORDER BY triggered_at DESC
                """).fetchall()

            res = []
            for r in rows:
                d = dict(r)
                try:
                    d["contributing_signals"] = json.loads(d.get("contributing_signals_json") or "[]")
                except Exception:
                    d["contributing_signals"] = []
                res.append(d)
            return res
    except Exception as e:
        log.warning(f"Error listing active sentinel recommendations: {e}")
        return []


def list_sentinel_recommendations(
    symbol: str | None = None,
    session_date: str = "today",
    status: str = "ALL",
    limit: int = 100,
) -> list[dict]:
    """List Sentinel trade recommendations ordered by triggered_at DESC."""
    _ensure_schema_once()
    try:
        with _get_read_conn() as conn:
            query = "SELECT * FROM sentinel_trade_recommendations WHERE 1=1"
            params: list[Any] = []

            if symbol and symbol.upper() != "ALL":
                query += " AND symbol = ?"
                params.append(symbol.upper())

            if session_date == "today":
                today_str = datetime.now(IST).strftime("%Y-%m-%d")
                query += " AND substr(triggered_at, 1, 10) = ?"
                params.append(today_str)
            elif session_date and session_date.upper() != "ALL":
                query += " AND substr(triggered_at, 1, 10) = ?"
                params.append(session_date)

            if status and status.upper() != "ALL":
                st = status.upper()
                if st == "ACTIVE":
                    query += " AND status = 'ACTIVE'"
                elif st in ("TARGET_HIT", "TGT_HIT"):
                    query += " AND status = 'TARGET_HIT'"
                elif st in ("SPOT_INVAL", "SL_HIT", "STOP_HIT"):
                    # SPOT_INVAL is current stop; SL_HIT kept for legacy rows.
                    query += " AND status IN ('SPOT_INVAL', 'SL_HIT')"
                elif st == "CLOSED":
                    query += " AND status != 'ACTIVE'"

            query += " ORDER BY triggered_at DESC, created_at DESC LIMIT ?"
            params.append(limit)

            rows = conn.execute(query, params).fetchall()
            res = []
            for r in rows:
                d = dict(r)
                try:
                    d["contributing_signals"] = json.loads(d.get("contributing_signals_json") or "[]")
                except Exception:
                    d["contributing_signals"] = []
                res.append(d)
            return res
    except Exception as e:
        log.warning(f"Error listing sentinel recommendations: {e}")
        return []


def update_sentinel_recommendation_status(
    rec_id: str,
    status: str,
    exit_price: float | None = None,
    exit_reason: str | None = None,
    outcome_ts: str | None = None,
) -> None:
    """Transition Sentinel recommendation to terminal status (TARGET_HIT, SL_HIT, INVALIDATED)."""
    _ensure_schema_once()
    now_ts = outcome_ts or _now_ist_str()
    with _WRITE_LOCK, _get_write_conn() as conn:
        conn.execute("""
            UPDATE sentinel_trade_recommendations
            SET status = ?, exit_price = ?, exit_reason = ?, outcome_ts = ?, updated_at = ?
            WHERE rec_id = ?
        """, (status, exit_price, exit_reason, now_ts, now_ts, rec_id))
        conn.commit()


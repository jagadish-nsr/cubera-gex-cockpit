"""SQLite persistence for cash-index strike S/R levels (multi-day)."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
_DB_PATH = ROOT / "data" / "journal" / "strike_sr.db"
_WRITE_LOCK = threading.RLock()
_SCHEMA_READY = False
IST = timezone(timedelta(hours=5, minutes=30))
RETAIN_SESSIONS = 10


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_DB_PATH), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def ensure_schema() -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with _WRITE_LOCK:
        if _SCHEMA_READY:
            return
        with _conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strike_sr_levels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    strike REAL NOT NULL,
                    kind TEXT NOT NULL,
                    side TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    reject_count INTEGER NOT NULL,
                    reject_ts_json TEXT NOT NULL,
                    max_pullback_steps REAL NOT NULL DEFAULT 0,
                    session_date TEXT NOT NULL,
                    status TEXT NOT NULL,
                    notes_json TEXT NOT NULL DEFAULT '[]',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    promoted_ts TEXT,
                    last_seen_ts TEXT NOT NULL,
                    invalidate_ts TEXT,
                    UNIQUE(symbol, strike, kind, session_date)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strike_sr_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    symbol TEXT NOT NULL,
                    strike REAL NOT NULL,
                    tier TEXT NOT NULL,
                    side TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_ts TEXT NOT NULL,
                    acked INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strike_sr_ideas (
                    idea_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    sr_strike REAL NOT NULL,
                    kind TEXT NOT NULL,
                    sr_side TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    opt_type TEXT NOT NULL,
                    opt_strike REAL NOT NULL,
                    status TEXT NOT NULL,
                    session_date TEXT NOT NULL,
                    spot_entry REAL NOT NULL,
                    spot_target REAL NOT NULL,
                    spot_invalidation REAL NOT NULL,
                    option_entry REAL NOT NULL,
                    option_target REAL NOT NULL,
                    option_sl REAL NOT NULL,
                    max_loss_inr REAL NOT NULL DEFAULT 0,
                    lot_size INTEGER NOT NULL DEFAULT 0,
                    expiry TEXT NOT NULL DEFAULT '',
                    paper_trade_id TEXT,
                    current_ltp REAL DEFAULT 0,
                    current_spot REAL DEFAULT 0,
                    pnl_pts REAL DEFAULT 0,
                    exit_price REAL,
                    exit_reason TEXT,
                    outcome_ts TEXT,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_ts TEXT NOT NULL,
                    updated_ts TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_strike_sr_sym_status "
                "ON strike_sr_levels(symbol, status, session_date DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_strike_sr_ideas_sym "
                "ON strike_sr_ideas(symbol, session_date, status)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strike_sr_prefs (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_ts TEXT NOT NULL
                )
                """
            )
            _create_poc_table(conn)
            _create_fvg_table(conn)
            _create_ob_table(conn)
            _create_structural_tables(conn)
            _ensure_column(conn, "strike_sr_levels", "pending_run_ts", "TEXT")
            _ensure_column(conn, "strike_sr_pocs", "pending_run_ts", "TEXT")
            conn.commit()
        _SCHEMA_READY = True


def _create_fvg_table(conn: sqlite3.Connection) -> None:
    """15m fair value gaps: ACTIVE until a later 15m bar trades into the zone (FILLED)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS strike_sr_fvgs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            direction TEXT NOT NULL,
            zone_low REAL NOT NULL,
            zone_high REAL NOT NULL,
            session_date TEXT NOT NULL,
            formed_ts TEXT NOT NULL,
            status TEXT NOT NULL,
            filled_ts TEXT,
            created_ts TEXT NOT NULL,
            updated_ts TEXT NOT NULL,
            UNIQUE(symbol, direction, formed_ts)
        )
        """
    )


def _create_ob_table(conn: sqlite3.Connection) -> None:
    """15m order blocks (impulse bar of an FVG): ACTIVE until traded into (FILLED)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS strike_sr_obs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            direction TEXT NOT NULL,
            zone_low REAL NOT NULL,
            zone_high REAL NOT NULL,
            session_date TEXT NOT NULL,
            formed_ts TEXT NOT NULL,
            impulse_ts TEXT,
            status TEXT NOT NULL,
            filled_ts TEXT,
            created_ts TEXT NOT NULL,
            updated_ts TEXT NOT NULL,
            UNIQUE(symbol, direction, formed_ts)
        )
        """
    )


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, decl: str) -> None:
    """Additive migration for DBs created before a column existed."""
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def _create_poc_table(conn: sqlite3.Connection) -> None:
    """Stateful POC ledger: developing → active (sealed) → swept | run."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS strike_sr_pocs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            level_type TEXT NOT NULL,
            session_date TEXT NOT NULL,
            price REAL NOT NULL,
            raw_price REAL,
            basis REAL,
            origin TEXT,
            status TEXT NOT NULL,
            anchor_ts TEXT,
            mitigated_ts TEXT,
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_ts TEXT NOT NULL,
            updated_ts TEXT NOT NULL,
            UNIQUE(symbol, level_type, session_date)
        )
        """
    )


def _create_structural_tables(conn: sqlite3.Connection) -> None:
    """Stateful TPO/VP structural levels (10-session chase carry-over) + daily snapshots."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS structural_levels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            level_type TEXT NOT NULL,
            session_date TEXT NOT NULL,
            price REAL NOT NULL,
            raw_price REAL,
            basis REAL,
            origin TEXT,
            status TEXT NOT NULL,
            target_eligible INTEGER NOT NULL DEFAULT 1,
            anchor_ts TEXT,
            mitigated_ts TEXT,
            pending_run_ts TEXT,
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_ts TEXT NOT NULL,
            updated_ts TEXT NOT NULL,
            UNIQUE(symbol, level_type, session_date)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_structural_levels_sym "
        "ON structural_levels(symbol, status, session_date DESC)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS structural_daily_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            session_date TEXT NOT NULL,
            spot REAL,
            basis REAL,
            inside_tpo_va INTEGER,
            inside_vp_va INTEGER,
            tpo_shape TEXT,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_ts TEXT NOT NULL,
            updated_ts TEXT NOT NULL,
            UNIQUE(symbol, session_date)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_structural_daily_sym "
        "ON structural_daily_snapshots(symbol, session_date DESC)"
    )


def _ensure_prefs_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS strike_sr_prefs (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_ts TEXT NOT NULL
        )
        """
    )


def get_pref(key: str, default: Any = None) -> Any:
    ensure_schema()
    with _conn() as conn:
        _ensure_prefs_table(conn)
        row = conn.execute(
            "SELECT value_json FROM strike_sr_prefs WHERE key=?", (key,)
        ).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row[0])
    except json.JSONDecodeError:
        return default


def set_pref(key: str, value: Any) -> None:
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            _ensure_prefs_table(conn)
            conn.execute(
                """
                INSERT INTO strike_sr_prefs (key, value_json, updated_ts)
                VALUES (?,?,?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json=excluded.value_json,
                    updated_ts=excluded.updated_ts
                """,
                (key, json.dumps(value), _now_ist().isoformat()),
            )
            conn.commit()


def _now_ist() -> datetime:
    return datetime.now(IST)


def upsert_level(level: dict[str, Any]) -> None:
    """Insert or update a promoted level for (symbol, strike, kind, session_date)."""
    ensure_schema()
    now = _now_ist().isoformat()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                """
                INSERT INTO strike_sr_levels (
                    symbol, strike, kind, side, tier, reject_count, reject_ts_json,
                    max_pullback_steps, session_date, status, notes_json, meta_json,
                    promoted_ts, last_seen_ts, invalidate_ts
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(symbol, strike, kind, session_date) DO UPDATE SET
                    side=excluded.side,
                    tier=excluded.tier,
                    reject_count=excluded.reject_count,
                    reject_ts_json=excluded.reject_ts_json,
                    max_pullback_steps=excluded.max_pullback_steps,
                    status=excluded.status,
                    notes_json=excluded.notes_json,
                    meta_json=excluded.meta_json,
                    last_seen_ts=excluded.last_seen_ts,
                    invalidate_ts=excluded.invalidate_ts
                """,
                (
                    level["symbol"],
                    float(level["strike"]),
                    level["kind"],
                    level["side"],
                    level["tier"],
                    int(level["reject_count"]),
                    json.dumps(
                        (level.get("meta") or {}).get("reject_ts_iso")
                        or level.get("reject_ts")
                        or level.get("reject_times")
                        or []
                    ),
                    float(level.get("max_pullback_steps") or 0),
                    level["session_date"],
                    level.get("status") or "active",
                    json.dumps(level.get("notes") or []),
                    json.dumps(level.get("meta") or {}),
                    level.get("promoted_ts") or now,
                    now,
                    level.get("invalidate_ts"),  # None clears prior break stamp on re-promote
                ),
            )
            conn.commit()


def mark_status(
    symbol: str,
    strike: float,
    kind: str,
    session_date: str,
    status: str,
    *,
    invalidate_ts: str | None = None,
) -> None:
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                """
                UPDATE strike_sr_levels
                SET status=?, invalidate_ts=COALESCE(?, invalidate_ts), last_seen_ts=?,
                    pending_run_ts=NULL
                WHERE symbol=? AND strike=? AND kind=? AND session_date=?
                """,
                (
                    status,
                    invalidate_ts,
                    _now_ist().isoformat(),
                    symbol,
                    float(strike),
                    kind,
                    session_date,
                ),
            )
            conn.commit()


TERMINAL_STATUSES = ("swept", "run", "broken", "invalidated", "expired")


def upsert_developing_poc(
    *,
    symbol: str,
    level_type: str,
    session_date: str,
    price: float,
    raw_price: float | None = None,
    basis: float | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Today's moving POC. Never touches a row that has already been sealed."""
    ensure_schema()
    now = _now_ist().isoformat()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                """
                INSERT INTO strike_sr_pocs (
                    symbol, level_type, session_date, price, raw_price, basis,
                    status, meta_json, created_ts, updated_ts
                ) VALUES (?,?,?,?,?,?, 'developing', ?,?,?)
                ON CONFLICT(symbol, level_type, session_date) DO UPDATE SET
                    price=excluded.price, raw_price=excluded.raw_price,
                    basis=excluded.basis, meta_json=excluded.meta_json,
                    updated_ts=excluded.updated_ts
                WHERE strike_sr_pocs.status='developing'
                """,
                (
                    symbol, level_type, session_date, float(price),
                    None if raw_price is None else float(raw_price),
                    None if basis is None else float(basis),
                    json.dumps(meta or {}), now, now,
                ),
            )
            conn.commit()


def seal_poc(
    *,
    symbol: str,
    level_type: str,
    session_date: str,
    price: float,
    origin: str,
    anchor_ts: str,
    raw_price: float | None = None,
    basis: float | None = None,
    meta: dict[str, Any] | None = None,
) -> bool:
    """Finished session's POC becomes ACTIVE. No-op if already active/mitigated.

    Returns True when a row was inserted or promoted from ``developing``.
    """
    ensure_schema()
    now = _now_ist().isoformat()
    with _WRITE_LOCK:
        with _conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO strike_sr_pocs (
                    symbol, level_type, session_date, price, raw_price, basis,
                    origin, status, anchor_ts, meta_json, created_ts, updated_ts
                ) VALUES (?,?,?,?,?,?,?, 'active', ?,?,?,?)
                ON CONFLICT(symbol, level_type, session_date) DO UPDATE SET
                    price=excluded.price, raw_price=excluded.raw_price,
                    basis=excluded.basis, origin=excluded.origin,
                    status='active', anchor_ts=excluded.anchor_ts,
                    meta_json=excluded.meta_json, updated_ts=excluded.updated_ts
                WHERE strike_sr_pocs.status='developing'
                """,
                (
                    symbol, level_type, session_date, float(price),
                    None if raw_price is None else float(raw_price),
                    None if basis is None else float(basis),
                    origin, anchor_ts, json.dumps(meta or {}), now, now,
                ),
            )
            conn.commit()
            return cur.rowcount > 0


def delete_developing_poc(symbol: str, level_type: str, session_date: str) -> int:
    """Drop a DEVELOPING (never sealed) POC row. Sealed/mitigated rows are never touched."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            cur = conn.execute(
                "DELETE FROM strike_sr_pocs WHERE symbol=? AND level_type=? "
                "AND session_date=? AND status='developing'",
                (symbol, level_type, session_date),
            )
            conn.commit()
            return cur.rowcount


def delete_stale_developing_pocs(symbol: str, today: str) -> int:
    """Drop DEVELOPING POCs from a past session that never got sealed.

    A developing row only means something on its own day. Left in place it would read
    as a forming POC with stale data.
    """
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            cur = conn.execute(
                "DELETE FROM strike_sr_pocs WHERE symbol=? AND status='developing' "
                "AND session_date<?",
                (symbol, today),
            )
            conn.commit()
            return cur.rowcount


def mark_poc(poc_id: int, status: str, mitigated_ts: str | None = None) -> None:
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "UPDATE strike_sr_pocs SET status=?, mitigated_ts=COALESCE(?, mitigated_ts), "
                "pending_run_ts=NULL, updated_ts=? WHERE id=?",
                (status, mitigated_ts, _now_ist().isoformat(), int(poc_id)),
            )
            conn.commit()


def reopen_poc(poc_id: int) -> None:
    """Put a swept/run POC back to ACTIVE (clears the mitigation stamp). Used by the heal that
    undoes a mitigation recorded from an out-of-session bar; the next scan re-decides it."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "UPDATE strike_sr_pocs SET status='active', mitigated_ts=NULL, "
                "pending_run_ts=NULL, updated_ts=? WHERE id=?",
                (_now_ist().isoformat(), int(poc_id)),
            )
            conn.commit()


def reopen_level(symbol: str, strike: float, kind: str, session_date: str) -> None:
    """Put a swept/run level back to ACTIVE (clears the mitigation stamp). Same heal as reopen_poc."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                """
                UPDATE strike_sr_levels
                SET status='active', invalidate_ts=NULL, pending_run_ts=NULL, last_seen_ts=?
                WHERE symbol=? AND strike=? AND kind=? AND session_date=?
                  AND status IN ('swept', 'run')
                """,
                (_now_ist().isoformat(), symbol, float(strike), kind, session_date),
            )
            conn.commit()


def list_mitigated_levels(symbol: str, *, statuses: tuple[str, ...] = ("swept", "run")) -> list[dict[str, Any]]:
    """Swept/run levels for the heal that reopens out-of-session mitigations."""
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    if not statuses:
        return []
    q = ",".join("?" * len(statuses))
    with _conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM strike_sr_levels WHERE symbol=? AND status IN ({q}) "
            "ORDER BY session_date DESC, strike DESC",
            (sym, *statuses),
        ).fetchall()
    return [_row_to_level(r) for r in rows]


def set_level_pending(
    symbol: str, strike: float, kind: str, session_date: str, pending_ts: str | None
) -> None:
    """Flag (or clear, with None) a possible RUN on an ACTIVE level. Status is untouched."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "UPDATE strike_sr_levels SET pending_run_ts=? "
                "WHERE symbol=? AND strike=? AND kind=? AND session_date=? AND status='active'",
                (pending_ts, symbol, float(strike), kind, session_date),
            )
            conn.commit()


def set_poc_pending(poc_id: int, pending_ts: str | None) -> None:
    """Flag (or clear) a possible RUN on an ACTIVE POC. Status is untouched."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "UPDATE strike_sr_pocs SET pending_run_ts=?, updated_ts=? "
                "WHERE id=? AND status='active'",
                (pending_ts, _now_ist().isoformat(), int(poc_id)),
            )
            conn.commit()


def upsert_fvg(
    *,
    symbol: str,
    direction: str,
    zone_low: float,
    zone_high: float,
    session_date: str,
    formed_ts: str,
) -> None:
    """Record a formed FVG once. Re-detection on later cycles is a no-op (keeps FILLED state)."""
    ensure_schema()
    now = _now_ist().isoformat()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO strike_sr_fvgs (
                    symbol, direction, zone_low, zone_high, session_date, formed_ts,
                    status, created_ts, updated_ts
                ) VALUES (?,?,?,?,?,?, 'active', ?,?)
                """,
                (symbol, direction, float(zone_low), float(zone_high), session_date,
                 formed_ts, now, now),
            )
            conn.commit()


def mark_fvg_filled(fvg_id: int, filled_ts: str) -> None:
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "UPDATE strike_sr_fvgs SET status='filled', filled_ts=?, updated_ts=? "
                "WHERE id=? AND status='active'",
                (filled_ts, _now_ist().isoformat(), int(fvg_id)),
            )
            conn.commit()


def list_fvgs(symbol: str, *, statuses: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    with _conn() as conn:
        if statuses:
            q = ",".join("?" * len(statuses))
            rows = conn.execute(
                f"SELECT * FROM strike_sr_fvgs WHERE symbol=? AND status IN ({q}) "
                "ORDER BY session_date DESC, formed_ts DESC",
                (sym, *statuses),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM strike_sr_fvgs WHERE symbol=? "
                "ORDER BY session_date DESC, formed_ts DESC",
                (sym,),
            ).fetchall()
    return [dict(r) for r in rows]


def upsert_ob(
    *,
    symbol: str,
    direction: str,
    zone_low: float,
    zone_high: float,
    session_date: str,
    formed_ts: str,
    impulse_ts: str | None = None,
) -> None:
    """Record a formed OB once. Re-detection keeps FILLED state (INSERT OR IGNORE)."""
    ensure_schema()
    now = _now_ist().isoformat()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO strike_sr_obs (
                    symbol, direction, zone_low, zone_high, session_date, formed_ts,
                    impulse_ts, status, created_ts, updated_ts
                ) VALUES (?,?,?,?,?,?,?, 'active', ?,?)
                """,
                (symbol, direction, float(zone_low), float(zone_high), session_date,
                 formed_ts, impulse_ts, now, now),
            )
            conn.commit()


def mark_ob_filled(ob_id: int, filled_ts: str) -> None:
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "UPDATE strike_sr_obs SET status='filled', filled_ts=?, updated_ts=? "
                "WHERE id=? AND status='active'",
                (filled_ts, _now_ist().isoformat(), int(ob_id)),
            )
            conn.commit()


def list_obs(symbol: str, *, statuses: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    with _conn() as conn:
        if statuses:
            q = ",".join("?" * len(statuses))
            rows = conn.execute(
                f"SELECT * FROM strike_sr_obs WHERE symbol=? AND status IN ({q}) "
                "ORDER BY session_date DESC, formed_ts DESC",
                (sym, *statuses),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM strike_sr_obs WHERE symbol=? "
                "ORDER BY session_date DESC, formed_ts DESC",
                (sym,),
            ).fetchall()
    return [dict(r) for r in rows]


def list_pocs(symbol: str, *, statuses: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    with _conn() as conn:
        if statuses:
            q = ",".join("?" * len(statuses))
            rows = conn.execute(
                f"SELECT * FROM strike_sr_pocs WHERE symbol=? AND status IN ({q}) "
                "ORDER BY session_date DESC, level_type",
                (sym, *statuses),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM strike_sr_pocs WHERE symbol=? ORDER BY session_date DESC, level_type",
                (sym,),
            ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except json.JSONDecodeError:
            d["meta"] = {}
        out.append(d)
    return out


# ── Structural Map levels (10-session chase ledger) & daily archive ──────────


def upsert_developing_structural_level(
    *,
    symbol: str,
    level_type: str,
    session_date: str,
    price: float,
    target_eligible: bool = True,
    raw_price: float | None = None,
    basis: float | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Today's developing TPO/VP structural level. Never overwrites a sealed row."""
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    now = _now_ist().isoformat()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                """
                INSERT INTO structural_levels (
                    symbol, level_type, session_date, price, raw_price, basis,
                    status, target_eligible, meta_json, created_ts, updated_ts
                ) VALUES (?,?,?,?,?,?, 'developing', ?,?,?,?)
                ON CONFLICT(symbol, level_type, session_date) DO UPDATE SET
                    price=excluded.price,
                    raw_price=excluded.raw_price,
                    basis=excluded.basis,
                    target_eligible=excluded.target_eligible,
                    meta_json=excluded.meta_json,
                    updated_ts=excluded.updated_ts
                WHERE structural_levels.status='developing'
                """,
                (
                    sym, level_type, session_date, float(price),
                    None if raw_price is None else float(raw_price),
                    None if basis is None else float(basis),
                    1 if target_eligible else 0,
                    json.dumps(meta or {}), now, now,
                ),
            )
            conn.commit()


def seal_structural_level(
    *,
    symbol: str,
    level_type: str,
    session_date: str,
    price: float,
    origin: str,
    anchor_ts: str,
    target_eligible: bool = True,
    raw_price: float | None = None,
    basis: float | None = None,
    meta: dict[str, Any] | None = None,
) -> bool:
    """Finished session's TPO/VP level becomes ACTIVE. No-op if already active/mitigated."""
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    now = _now_ist().isoformat()
    with _WRITE_LOCK:
        with _conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO structural_levels (
                    symbol, level_type, session_date, price, raw_price, basis,
                    origin, status, target_eligible, anchor_ts, meta_json, created_ts, updated_ts
                ) VALUES (?,?,?,?,?,?,?, 'active', ?,?,?,?,?)
                ON CONFLICT(symbol, level_type, session_date) DO UPDATE SET
                    price=excluded.price,
                    raw_price=excluded.raw_price,
                    basis=excluded.basis,
                    origin=excluded.origin,
                    status='active',
                    target_eligible=excluded.target_eligible,
                    anchor_ts=excluded.anchor_ts,
                    meta_json=excluded.meta_json,
                    updated_ts=excluded.updated_ts
                WHERE structural_levels.status='developing'
                """,
                (
                    sym, level_type, session_date, float(price),
                    None if raw_price is None else float(raw_price),
                    None if basis is None else float(basis),
                    origin, 1 if target_eligible else 0, anchor_ts,
                    json.dumps(meta or {}), now, now,
                ),
            )
            conn.commit()
            return cur.rowcount > 0


def delete_developing_structural_level(symbol: str, level_type: str, session_date: str) -> int:
    """Drop a DEVELOPING structural level if its source disappeared (sealed rows untouched)."""
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    with _WRITE_LOCK:
        with _conn() as conn:
            cur = conn.execute(
                "DELETE FROM structural_levels WHERE symbol=? AND level_type=? "
                "AND session_date=? AND status='developing'",
                (sym, level_type, session_date),
            )
            conn.commit()
            return cur.rowcount


def delete_stale_developing_structural_levels(symbol: str, today: str) -> int:
    """Drop DEVELOPING structural levels from past dates that never got sealed."""
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    with _WRITE_LOCK:
        with _conn() as conn:
            cur = conn.execute(
                "DELETE FROM structural_levels WHERE symbol=? AND status='developing' "
                "AND session_date<?",
                (sym, today),
            )
            conn.commit()
            return cur.rowcount


def mark_structural_level(row_id: int, status: str, mitigated_ts: str | None = None) -> None:
    """Transition an ACTIVE structural level to 'swept' or 'run'."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "UPDATE structural_levels SET status=?, mitigated_ts=COALESCE(?, mitigated_ts), "
                "pending_run_ts=NULL, updated_ts=? WHERE id=?",
                (status, mitigated_ts, _now_ist().isoformat(), int(row_id)),
            )
            conn.commit()


def set_structural_level_pending(row_id: int, pending_ts: str | None) -> None:
    """Flag or clear pending RUN? on an ACTIVE structural level."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "UPDATE structural_levels SET pending_run_ts=?, updated_ts=? "
                "WHERE id=? AND status='active'",
                (pending_ts, _now_ist().isoformat(), int(row_id)),
            )
            conn.commit()


def reopen_structural_level(row_id: int) -> None:
    """Reopen a structural level mitigated outside the cash session."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                "UPDATE structural_levels SET status='active', mitigated_ts=NULL, "
                "pending_run_ts=NULL, updated_ts=? WHERE id=?",
                (_now_ist().isoformat(), int(row_id)),
            )
            conn.commit()


def list_structural_levels(
    symbol: str, *, statuses: tuple[str, ...] | None = None
) -> list[dict[str, Any]]:
    """List persisted TPO/VP structural levels for ``symbol``."""
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    with _conn() as conn:
        if statuses:
            q = ",".join("?" * len(statuses))
            rows = conn.execute(
                f"SELECT * FROM structural_levels WHERE symbol=? AND status IN ({q}) "
                "ORDER BY session_date DESC, level_type",
                (sym, *statuses),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM structural_levels WHERE symbol=? ORDER BY session_date DESC, level_type",
                (sym,),
            ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["target_eligible"] = bool(d.get("target_eligible", 1))
        try:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        except json.JSONDecodeError:
            d["meta"] = {}
        out.append(d)
    return out


def upsert_structural_daily_snapshot(
    *,
    symbol: str,
    session_date: str,
    spot: float | None = None,
    basis: float | None = None,
    inside_tpo_va: bool | None = None,
    inside_vp_va: bool | None = None,
    tpo_shape: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    """Persist permanent daily snapshot of Structural Map data points (TPO + VP + GEX + marks)."""
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    now = _now_ist().isoformat()
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                """
                INSERT INTO structural_daily_snapshots (
                    symbol, session_date, spot, basis, inside_tpo_va, inside_vp_va,
                    tpo_shape, payload_json, created_ts, updated_ts
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(symbol, session_date) DO UPDATE SET
                    spot=COALESCE(excluded.spot, structural_daily_snapshots.spot),
                    basis=COALESCE(excluded.basis, structural_daily_snapshots.basis),
                    inside_tpo_va=COALESCE(excluded.inside_tpo_va, structural_daily_snapshots.inside_tpo_va),
                    inside_vp_va=COALESCE(excluded.inside_vp_va, structural_daily_snapshots.inside_vp_va),
                    tpo_shape=COALESCE(excluded.tpo_shape, structural_daily_snapshots.tpo_shape),
                    payload_json=excluded.payload_json,
                    updated_ts=excluded.updated_ts
                """,
                (
                    sym,
                    session_date,
                    None if spot is None else float(spot),
                    None if basis is None else float(basis),
                    None if inside_tpo_va is None else (1 if inside_tpo_va else 0),
                    None if inside_vp_va is None else (1 if inside_vp_va else 0),
                    tpo_shape,
                    json.dumps(payload or {}),
                    now,
                    now,
                ),
            )
            conn.commit()


def list_structural_daily_snapshots(symbol: str, *, limit: int = 30) -> list[dict[str, Any]]:
    """Read archived daily Structural Map snapshots, newest session first."""
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    with _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM structural_daily_snapshots WHERE symbol=? "
            "ORDER BY session_date DESC LIMIT ?",
            (sym, int(limit)),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for flag in ("inside_tpo_va", "inside_vp_va"):
            if d.get(flag) is not None:
                d[flag] = bool(d[flag])
        try:
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
        except json.JSONDecodeError:
            d["payload"] = {}
        out.append(d)
    return out


def record_alert(
    *,
    symbol: str,
    strike: float,
    tier: str,
    side: str,
    message: str,
    event_id: str | None = None,
) -> str:
    ensure_schema()
    eid = event_id or f"sr_{symbol}_{int(strike)}_{tier}_{_now_ist().strftime('%Y%m%d%H%M%S')}"
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO strike_sr_alerts
                    (event_id, symbol, strike, tier, side, message, created_ts, acked)
                VALUES (?,?,?,?,?,?,?,0)
                """,
                (eid, symbol, float(strike), tier, side, message, _now_ist().isoformat()),
            )
            conn.commit()
    return eid


def list_active_levels(
    symbol: str,
    *,
    include_broken_today: bool = True,
    session_date: str | None = "today",
) -> list[dict[str, Any]]:
    """List levels for cockpit / break checks.

    ``session_date``:
      - ``"today"`` (default): only today's rows (active + optional broken today)
      - ``None``: all dates (used to expire stale prior-day actives)
      - explicit ``YYYY-MM-DD``: that session only
    """
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    today = _now_ist().strftime("%Y-%m-%d")
    day = today if session_date == "today" else session_date
    with _conn() as conn:
        if day is None:
            rows = conn.execute(
                """
                SELECT * FROM strike_sr_levels
                WHERE symbol=? AND status='active'
                ORDER BY session_date DESC, strike DESC
                """,
                (sym,),
            ).fetchall()
        elif include_broken_today:
            rows = conn.execute(
                """
                SELECT * FROM strike_sr_levels
                WHERE symbol=? AND session_date=?
                  AND status IN ('active', 'broken', 'invalidated', 'swept', 'run')
                ORDER BY strike DESC
                """,
                (sym, day),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM strike_sr_levels
                WHERE symbol=? AND session_date=? AND status='active'
                ORDER BY strike DESC
                """,
                (sym, day),
            ).fetchall()
    return [_row_to_level(r) for r in rows]


def list_display_levels(symbol: str) -> list[dict[str, Any]]:
    """Levels the cockpit shows: every ACTIVE level (any session) + levels mitigated TODAY.

    "Mitigated today" is decided by the mitigation date (``invalidate_ts``), not by the
    level's ``session_date``: a level formed on an earlier day that is swept or run today
    must still show, otherwise the most important event of the day disappears.
    One row per (strike, kind, active?): the newest session wins.
    """
    ensure_schema()
    sym = symbol.upper().replace("-FUT", "")
    today = _now_ist().strftime("%Y-%m-%d")
    with _conn() as conn:
        active = conn.execute(
            "SELECT * FROM strike_sr_levels WHERE symbol=? AND status='active'", (sym,)
        ).fetchall()
        mitigated = conn.execute(
            """
            SELECT * FROM strike_sr_levels
            WHERE symbol=? AND status IN ('broken', 'invalidated', 'swept', 'run')
              AND (substr(invalidate_ts, 1, 10)=?
                   OR (invalidate_ts IS NULL AND session_date=?))
            """,
            (sym, today, today),
        ).fetchall()
    rows = [_row_to_level(r) for r in list(active) + list(mitigated)]
    seen: dict[tuple[float, str, bool], dict[str, Any]] = {}
    for lv in sorted(rows, key=lambda x: str(x.get("session_date") or ""), reverse=True):
        key = (
            float(lv["strike"]),
            str(lv.get("kind") or ""),
            (lv.get("status") or "active") == "active",
        )
        seen.setdefault(key, lv)
    return list(seen.values())


ALERT_FEED_MAX_AGE_MIN = 30  # the cockpit feed carries an alert this long, then drops it


def list_recent_alerts(
    symbol: str | None = None,
    *,
    limit: int = 20,
    max_age_min: float | None = None,
) -> list[dict[str, Any]]:
    """Unacknowledged alerts, newest first. ``max_age_min`` drops anything older (None = no cap).

    Nothing acknowledges alerts server-side, so without an age cap an alert from days ago was
    re-sent on every poll for as long as the row existed.
    """
    ensure_schema()
    clauses = ["acked=0"]
    params: list[Any] = []
    if symbol:
        clauses.append("symbol=?")
        params.append(symbol.upper().replace("-FUT", ""))
    if max_age_min is not None:
        cutoff = _now_ist() - timedelta(minutes=float(max_age_min))
        clauses.append("created_ts>=?")
        params.append(cutoff.isoformat())
    params.append(int(limit))
    with _conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM strike_sr_alerts WHERE {' AND '.join(clauses)} "
            "ORDER BY created_ts DESC LIMIT ?",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def acknowledge_alerts(event_ids: list[str]) -> int:
    if not event_ids:
        return 0
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            n = 0
            for eid in event_ids:
                cur = conn.execute(
                    "UPDATE strike_sr_alerts SET acked=1 WHERE event_id=?",
                    (eid,),
                )
                n += cur.rowcount
            conn.commit()
    return n


def prune_old_sessions(
    retain: int = RETAIN_SESSIONS,
    *,
    archive: bool = True,
    archive_root: Path | None = None,
) -> int:
    """Archive and prune Strike S/R rows older than ``retain`` sessions."""
    ensure_schema()
    with _WRITE_LOCK:
        with _conn() as conn:
            days = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT session_date FROM strike_sr_levels ORDER BY session_date DESC"
                ).fetchall()
            ]
            drop = days[retain:]
            poc_days = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT session_date FROM strike_sr_pocs ORDER BY session_date DESC"
                ).fetchall()
            ]
            poc_drop = poc_days[retain:]
            fvg_days = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT session_date FROM strike_sr_fvgs ORDER BY session_date DESC"
                ).fetchall()
            ]
            fvg_drop = fvg_days[retain:]
            struct_days = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT session_date FROM structural_levels ORDER BY session_date DESC"
                ).fetchall()
            ]
            struct_drop = struct_days[retain:]

            deleted = 0
            for tbl, d_list in (
                ("strike_sr_levels", drop),
                ("strike_sr_pocs", poc_drop),
                ("strike_sr_fvgs", fvg_drop),
                ("structural_levels", struct_drop),
            ):
                for day in d_list:
                    if archive:
                        from app.archive_manager import archive_query_by_date

                        archive_query_by_date(
                            conn,
                            category="strike_sr",
                            table=tbl,
                            date_col="session_date",
                            where_sql="session_date = ?",
                            params=(day,),
                            archive_root=archive_root,
                        )
                    cur = conn.execute(
                        f'DELETE FROM "{tbl}" WHERE session_date = ?',
                        (day,),
                    )
                    conn.commit()
                    deleted += cur.rowcount

            # Cap alert history using exact IDs so concurrent inserts cannot slip through.
            alert_ids = [
                int(r[0])
                for r in conn.execute(
                    """
                    SELECT id FROM strike_sr_alerts
                    WHERE id NOT IN (
                        SELECT id FROM strike_sr_alerts
                        ORDER BY created_ts DESC LIMIT 500
                    )
                    """
                ).fetchall()
            ]
            if alert_ids:
                aqm = ",".join("?" * len(alert_ids))
                if archive:
                    from app.archive_manager import archive_query_by_date

                    archive_query_by_date(
                        conn,
                        category="strike_sr",
                        table="strike_sr_alerts",
                        date_col="created_ts",
                        where_sql=f"id IN ({aqm})",
                        params=alert_ids,
                        archive_root=archive_root,
                    )
                cur_a = conn.execute(
                    f"DELETE FROM strike_sr_alerts WHERE id IN ({aqm})",
                    alert_ids,
                )
                deleted += max(0, cur_a.rowcount)
                conn.commit()
            return deleted


def _hhmm_list(raw_times: list[Any], meta: dict[str, Any]) -> list[str]:
    """Prefer HH:MM for UI; keep ISO available for break parsing via meta."""
    hhmm = meta.get("reject_times_hhmm")
    if isinstance(hhmm, list) and hhmm:
        return [str(x) for x in hhmm]
    out: list[str] = []
    for t in raw_times:
        s = str(t)
        if "T" in s:
            try:
                ts = datetime.fromisoformat(s.replace("Z", "+00:00"))
                out.append(ts.astimezone(IST).strftime("%H:%M"))
                continue
            except ValueError:
                pass
        if len(s) >= 5 and s[2] == ":":
            out.append(s[:5])
        else:
            out.append(s)
    return out


def _row_to_level(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    try:
        raw_times = json.loads(d.pop("reject_ts_json") or "[]")
    except json.JSONDecodeError:
        raw_times = []
    try:
        d["notes"] = json.loads(d.pop("notes_json") or "[]")
    except json.JSONDecodeError:
        d["notes"] = []
    try:
        d["meta"] = json.loads(d.pop("meta_json") or "{}")
    except json.JSONDecodeError:
        d["meta"] = {}
    meta = d["meta"] if isinstance(d["meta"], dict) else {}
    # Keep ISO for break checks in meta; card always sees HH:MM.
    if not meta.get("reject_ts_iso") and raw_times and any("T" in str(t) for t in raw_times):
        meta["reject_ts_iso"] = list(raw_times)
        d["meta"] = meta
    d["reject_times"] = _hhmm_list(raw_times, meta)
    return d


def _ui_level(lv: dict[str, Any]) -> dict[str, Any]:
    """Copy with reject_times forced to HH:MM for the cockpit card."""
    out = dict(lv)
    meta = out.get("meta") if isinstance(out.get("meta"), dict) else {}
    out["reject_times"] = _hhmm_list(out.get("reject_times") or [], meta)
    return out


def upsert_idea(idea: dict[str, Any]) -> None:
    ensure_schema()
    now = _now_ist().isoformat()
    with _WRITE_LOCK:
        with _conn() as conn:
            # Additive: older processes may have created levels/alerts only.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strike_sr_ideas (
                    idea_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    sr_strike REAL NOT NULL,
                    kind TEXT NOT NULL,
                    sr_side TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    opt_type TEXT NOT NULL,
                    opt_strike REAL NOT NULL,
                    status TEXT NOT NULL,
                    session_date TEXT NOT NULL,
                    spot_entry REAL NOT NULL,
                    spot_target REAL NOT NULL,
                    spot_invalidation REAL NOT NULL,
                    option_entry REAL NOT NULL,
                    option_target REAL NOT NULL,
                    option_sl REAL NOT NULL,
                    max_loss_inr REAL NOT NULL DEFAULT 0,
                    lot_size INTEGER NOT NULL DEFAULT 0,
                    expiry TEXT NOT NULL DEFAULT '',
                    paper_trade_id TEXT,
                    current_ltp REAL DEFAULT 0,
                    current_spot REAL DEFAULT 0,
                    pnl_pts REAL DEFAULT 0,
                    exit_price REAL,
                    exit_reason TEXT,
                    outcome_ts TEXT,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_ts TEXT NOT NULL,
                    updated_ts TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                INSERT INTO strike_sr_ideas (
                    idea_id, symbol, sr_strike, kind, sr_side, tier, opt_type, opt_strike,
                    status, session_date, spot_entry, spot_target, spot_invalidation,
                    option_entry, option_target, option_sl, max_loss_inr, lot_size, expiry,
                    paper_trade_id, current_ltp, current_spot, pnl_pts, exit_price,
                    exit_reason, outcome_ts, meta_json, created_ts, updated_ts
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(idea_id) DO UPDATE SET
                    -- Freeze study fill on first insert: never rewrite entry/target/inval/tier.
                    paper_trade_id=COALESCE(excluded.paper_trade_id, strike_sr_ideas.paper_trade_id),
                    current_ltp=excluded.current_ltp,
                    current_spot=excluded.current_spot,
                    pnl_pts=excluded.pnl_pts,
                    meta_json=excluded.meta_json,
                    updated_ts=excluded.updated_ts
                WHERE strike_sr_ideas.status = 'ACTIVE'
                """,
                (
                    idea["idea_id"],
                    idea["symbol"],
                    float(idea["sr_strike"]),
                    idea["kind"],
                    idea["sr_side"],
                    idea["tier"],
                    idea["opt_type"],
                    float(idea["opt_strike"]),
                    idea.get("status") or "ACTIVE",
                    idea["session_date"],
                    float(idea["spot_entry"]),
                    float(idea["spot_target"]),
                    float(idea["spot_invalidation"]),
                    float(idea["option_entry"]),
                    float(idea["option_target"]),
                    float(idea["option_sl"]),
                    float(idea.get("max_loss_inr") or 0),
                    int(idea.get("lot_size") or 0),
                    idea.get("expiry") or "",
                    idea.get("paper_trade_id"),
                    float(idea.get("current_ltp") or 0),
                    float(idea.get("current_spot") or 0),
                    float(idea.get("pnl_pts") or 0),
                    idea.get("exit_price"),
                    idea.get("exit_reason"),
                    idea.get("outcome_ts"),
                    json.dumps(idea.get("meta") or {}),
                    idea.get("created_ts") or now,
                    now,
                ),
            )
            conn.commit()


def get_idea(idea_id: str) -> dict[str, Any] | None:
    ensure_schema()
    with _conn() as conn:
        try:
            row = conn.execute(
                "SELECT * FROM strike_sr_ideas WHERE idea_id=?", (idea_id,)
            ).fetchone()
        except sqlite3.OperationalError:
            return None
    return _row_to_idea(row) if row else None


def list_ideas(
    symbol: str | None = None,
    *,
    session_date: str | None = "today",
    status: str | None = "ACTIVE",
    limit: int = 50,
) -> list[dict[str, Any]]:
    ensure_schema()
    today = _now_ist().strftime("%Y-%m-%d")
    day = today if session_date == "today" else session_date
    clauses: list[str] = []
    params: list[Any] = []
    if symbol:
        clauses.append("symbol=?")
        params.append(symbol.upper().replace("-FUT", ""))
    if day:
        clauses.append("session_date=?")
        params.append(day)
    if status and status.upper() != "ALL":
        clauses.append("status=?")
        params.append(status.upper())
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(int(limit))
    with _conn() as conn:
        try:
            rows = conn.execute(
                f"SELECT * FROM strike_sr_ideas{where} ORDER BY created_ts DESC LIMIT ?",
                params,
            ).fetchall()
        except sqlite3.OperationalError:
            return []
    return [_row_to_idea(r) for r in rows]


def update_idea_outcome(
    idea_id: str,
    *,
    status: str,
    exit_price: float | None = None,
    exit_reason: str | None = None,
    current_ltp: float | None = None,
    current_spot: float | None = None,
    pnl_pts: float | None = None,
    paper_trade_id: str | None = None,
    tier: str | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    ensure_schema()
    sets = ["status=?", "updated_ts=?"]
    params: list[Any] = [status, _now_ist().isoformat()]
    if exit_price is not None:
        sets.append("exit_price=?")
        params.append(float(exit_price))
    if exit_reason is not None:
        sets.append("exit_reason=?")
        sets.append("outcome_ts=?")
        params.append(exit_reason)
        params.append(_now_ist().isoformat())
    if current_ltp is not None:
        sets.append("current_ltp=?")
        params.append(float(current_ltp))
    if current_spot is not None:
        sets.append("current_spot=?")
        params.append(float(current_spot))
    if pnl_pts is not None:
        sets.append("pnl_pts=?")
        params.append(float(pnl_pts))
    if paper_trade_id is not None:
        sets.append("paper_trade_id=?")
        params.append(paper_trade_id)
    if tier is not None:
        sets.append("tier=?")
        params.append(str(tier))
    if meta is not None:
        sets.append("meta_json=?")
        params.append(json.dumps(meta))
    params.append(idea_id)
    with _WRITE_LOCK:
        with _conn() as conn:
            conn.execute(
                f"UPDATE strike_sr_ideas SET {', '.join(sets)} WHERE idea_id=?",
                params,
            )
            conn.commit()


def _row_to_idea(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    try:
        d["meta"] = json.loads(d.pop("meta_json") or "{}")
    except json.JSONDecodeError:
        d["meta"] = {}
    return d


def cockpit_payload(symbol: str, spot: float | None = None) -> dict[str, Any]:
    """Shape for /api/cockpit-data: resistances / supports / broken + alerts + ideas."""
    import config as _cfg

    sym = _cfg.index_key(symbol)
    today = _now_ist().strftime("%Y-%m-%d")
    # ACTIVE levels carry across sessions until swept/run; mitigated rows are those
    # mitigated today (by mitigation date, whatever session formed them).
    levels = list_display_levels(sym)
    resistances: list[dict] = []
    supports: list[dict] = []
    broken: list[dict] = []
    for lv in levels:
        lv["carried"] = bool((lv.get("session_date") or "") and lv["session_date"] < today)
        strike = float(lv["strike"])
        if spot and spot > 0:
            lv["distance_to_spot"] = round(strike - float(spot), 1)
            lv["side"] = "R" if strike >= float(spot) else "S"
        status = lv.get("status") or "active"
        ui = _ui_level(lv)
        if status != "active":
            broken.append(ui)
            continue
        if lv.get("side") == "R":
            resistances.append(ui)
        else:
            supports.append(ui)
    resistances.sort(key=lambda x: -float(x["strike"]))
    supports.sort(key=lambda x: -float(x["strike"]))
    ideas = list_ideas(sym, session_date="today", status="ALL", limit=20)
    active_ideas = [i for i in ideas if str(i.get("status") or "").upper() == "ACTIVE"]
    done_ideas = [i for i in ideas if str(i.get("status") or "").upper() != "ACTIVE"]
    efficiency: dict[str, Any] = {}
    auto_paper = True
    try:
        from analytics.strike_sr_ideas import efficiency_metrics, is_auto_paper_enabled

        efficiency = efficiency_metrics(sym, session_date="today")
        auto_paper = is_auto_paper_enabled()
    except Exception:
        log.debug("strike_sr efficiency payload failed", exc_info=True)
    ladder: dict[str, Any] = {}
    try:
        from analytics.level_ledger import ladder_payload

        ladder = ladder_payload(sym, spot)
    except Exception:
        log.debug("strike_sr ladder payload failed", exc_info=True)
    return {
        "symbol": sym,
        "spot": spot,
        "ladder": ladder,
        "resistances": resistances,
        "supports": supports,
        "broken": broken,
        "alerts": list_recent_alerts(sym, limit=10, max_age_min=ALERT_FEED_MAX_AGE_MIN),
        "ideas": active_ideas,
        # every closed idea of the session stays on the card (list_ideas caps the day at 20)
        "ideas_done": done_ideas,
        "efficiency": efficiency,
        "auto_paper": auto_paper,
    }

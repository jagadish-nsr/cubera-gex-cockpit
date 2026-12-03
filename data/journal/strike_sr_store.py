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
                "CREATE INDEX IF NOT EXISTS idx_strike_sr_sym_status "
                "ON strike_sr_levels(symbol, status, session_date DESC)"
            )
            conn.commit()
        _SCHEMA_READY = True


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
                SET status=?, invalidate_ts=COALESCE(?, invalidate_ts), last_seen_ts=?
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
                  AND status IN ('active', 'broken', 'invalidated')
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


def list_recent_alerts(symbol: str | None = None, *, limit: int = 20) -> list[dict[str, Any]]:
    ensure_schema()
    with _conn() as conn:
        if symbol:
            rows = conn.execute(
                """
                SELECT * FROM strike_sr_alerts
                WHERE symbol=? AND acked=0
                ORDER BY created_ts DESC LIMIT ?
                """,
                (symbol.upper().replace("-FUT", ""), limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM strike_sr_alerts
                WHERE acked=0
                ORDER BY created_ts DESC LIMIT ?
                """,
                (limit,),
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


def prune_old_sessions(retain: int = RETAIN_SESSIONS) -> int:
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
            deleted = 0
            if drop:
                qmarks = ",".join("?" * len(drop))
                cur = conn.execute(
                    f"DELETE FROM strike_sr_levels WHERE session_date IN ({qmarks})",
                    drop,
                )
                deleted += cur.rowcount
            # Cap alert history (acked or older than retain window).
            cur_a = conn.execute(
                """
                DELETE FROM strike_sr_alerts
                WHERE id NOT IN (
                    SELECT id FROM strike_sr_alerts
                    ORDER BY created_ts DESC LIMIT 500
                )
                """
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


def cockpit_payload(symbol: str, spot: float | None = None) -> dict[str, Any]:
    """Shape for /api/cockpit-data: resistances / supports / broken + alerts."""
    import config as _cfg

    sym = _cfg.index_key(symbol)
    levels = list_active_levels(sym, session_date="today")
    resistances: list[dict] = []
    supports: list[dict] = []
    broken: list[dict] = []
    for lv in levels:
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
    return {
        "symbol": sym,
        "spot": spot,
        "resistances": resistances,
        "supports": supports,
        "broken": broken,
        "alerts": list_recent_alerts(sym, limit=10),
    }

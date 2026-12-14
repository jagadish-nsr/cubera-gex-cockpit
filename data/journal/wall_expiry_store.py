"""Expiry-scoped wall migration ledger + sealed prior-expiry summaries.

Personal/runtime data under ``data/journal/`` (gitignored). Live walls always
come from the current chain; sealed rows are context-only carry into the next
expiry.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
_DB_PATH = ROOT / "data" / "journal" / "wall_expiry.db"


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_DB_PATH), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_schema() -> None:
    with _conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS wall_expiry_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                expiry TEXT NOT NULL,
                timestamp_utc TEXT NOT NULL,
                spot REAL,
                call_wall REAL,
                put_wall REAL,
                magnet REAL,
                cw_dom REAL,
                pw_dom REAL,
                cw_runner REAL,
                pw_runner REAL,
                cw_challenger REAL,
                pw_challenger REAL,
                cw_state TEXT,
                pw_state TEXT,
                cw_mag REAL,
                pw_mag REAL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(symbol, expiry, timestamp_utc)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_wall_exp_snap "
            "ON wall_expiry_snapshots(symbol, expiry, timestamp_utc)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS wall_expiry_seals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                expiry TEXT NOT NULL,
                settled_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                dealer_sign_model TEXT NOT NULL DEFAULT 'short_call_short_put',
                created_ts TEXT NOT NULL,
                UNIQUE(symbol, expiry)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_wall_exp_seal "
            "ON wall_expiry_seals(symbol, settled_at DESC)"
        )
        conn.commit()


def append_snapshot(
    symbol: str,
    expiry: str,
    *,
    timestamp_utc: str,
    spot: float | None = None,
    call_wall: float | None = None,
    put_wall: float | None = None,
    magnet: float | None = None,
    cw_dom: float | None = None,
    pw_dom: float | None = None,
    cw_runner: float | None = None,
    pw_runner: float | None = None,
    cw_challenger: float | None = None,
    pw_challenger: float | None = None,
    cw_state: str | None = None,
    pw_state: str | None = None,
    cw_mag: float | None = None,
    pw_mag: float | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    if not symbol or not expiry or not timestamp_utc:
        raise ValueError("symbol, expiry, and timestamp_utc are required")
    ensure_schema()
    with _conn() as conn:
        conn.execute(
            """
            INSERT INTO wall_expiry_snapshots (
                symbol, expiry, timestamp_utc, spot,
                call_wall, put_wall, magnet,
                cw_dom, pw_dom, cw_runner, pw_runner,
                cw_challenger, pw_challenger, cw_state, pw_state,
                cw_mag, pw_mag, payload_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(symbol, expiry, timestamp_utc) DO UPDATE SET
                spot=excluded.spot,
                call_wall=excluded.call_wall,
                put_wall=excluded.put_wall,
                magnet=excluded.magnet,
                cw_dom=excluded.cw_dom,
                pw_dom=excluded.pw_dom,
                cw_runner=excluded.cw_runner,
                pw_runner=excluded.pw_runner,
                cw_challenger=excluded.cw_challenger,
                pw_challenger=excluded.pw_challenger,
                cw_state=excluded.cw_state,
                pw_state=excluded.pw_state,
                cw_mag=excluded.cw_mag,
                pw_mag=excluded.pw_mag,
                payload_json=excluded.payload_json
            """,
            (
                symbol.upper(),
                str(expiry),
                timestamp_utc,
                spot,
                call_wall,
                put_wall,
                magnet,
                cw_dom,
                pw_dom,
                cw_runner,
                pw_runner,
                cw_challenger,
                pw_challenger,
                cw_state,
                pw_state,
                cw_mag,
                pw_mag,
                json.dumps(payload or {}),
            ),
        )
        conn.commit()


def load_expiry_history(
    symbol: str,
    expiry: str,
    *,
    limit: int = 2000,
) -> list[dict[str, Any]]:
    """Newest ``limit`` snapshots for the expiry, returned oldest → newest."""
    ensure_schema()
    with _conn() as conn:
        # Take the latest N, then re-order ascending for dwell/spark walks.
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM wall_expiry_snapshots
                WHERE symbol=? AND expiry=?
                ORDER BY timestamp_utc DESC
                LIMIT ?
            ) newest
            ORDER BY timestamp_utc ASC
            """,
            (symbol.upper(), str(expiry), int(limit)),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
        except json.JSONDecodeError:
            d["payload"] = {}
        out.append(d)
    return out


def seal_expiry(symbol: str, expiry: str, payload: dict[str, Any]) -> bool:
    """Insert an immutable seal. Returns False if already sealed (no overwrite)."""
    if not symbol or not expiry:
        raise ValueError("symbol and expiry required")
    ensure_schema()
    settled = str(payload.get("settled_at") or _utc_now())
    body = dict(payload)
    body.setdefault("context_only", True)
    body["settled_at"] = settled
    with _conn() as conn:
        existing = conn.execute(
            "SELECT id FROM wall_expiry_seals WHERE symbol=? AND expiry=?",
            (symbol.upper(), str(expiry)),
        ).fetchone()
        if existing is not None:
            return False
        conn.execute(
            """
            INSERT INTO wall_expiry_seals (
                symbol, expiry, settled_at, payload_json, dealer_sign_model, created_ts
            ) VALUES (?,?,?,?,?,?)
            """,
            (
                symbol.upper(),
                str(expiry),
                settled,
                json.dumps(body),
                str(body.get("dealer_sign_model") or "short_call_short_put"),
                _utc_now(),
            ),
        )
        conn.commit()
    return True


def get_seal(symbol: str, expiry: str) -> dict[str, Any] | None:
    ensure_schema()
    with _conn() as conn:
        row = conn.execute(
            "SELECT payload_json FROM wall_expiry_seals WHERE symbol=? AND expiry=?",
            (symbol.upper(), str(expiry)),
        ).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row[0])
    except json.JSONDecodeError:
        return None


def latest_prior_seal(symbol: str, active_expiry: str) -> dict[str, Any] | None:
    """Most recent sealed expiry strictly before ``active_expiry`` (ISO date strings)."""
    ensure_schema()
    with _conn() as conn:
        row = conn.execute(
            """
            SELECT payload_json FROM wall_expiry_seals
            WHERE symbol=? AND expiry < ?
            ORDER BY expiry DESC
            LIMIT 1
            """,
            (symbol.upper(), str(active_expiry)),
        ).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row[0])
    except json.JSONDecodeError:
        return None


def delete_demo_spot_rows(symbol: str, expiry: str) -> int:
    """Remove canned-demo spot rows for ``symbol``/``expiry``. Returns rows deleted.

    Nifty demo prints at 24500, Bank Nifty 51400, Sensex 72382
    (``data.demo.DEFAULT_DEMO_SPOTS``). Those overnight flaps are not migrations.
    """
    from data.demo import DEFAULT_DEMO_SPOTS

    demo = DEFAULT_DEMO_SPOTS.get((symbol or "").upper())
    if demo is None:
        return 0
    ensure_schema()
    with _conn() as conn:
        cur = conn.execute(
            """
            DELETE FROM wall_expiry_snapshots
            WHERE symbol=? AND expiry=? AND spot IS NOT NULL
              AND ABS(spot - ?) <= 0.51
            """,
            (symbol.upper(), str(expiry), float(demo)),
        )
        conn.commit()
        return int(cur.rowcount or 0)


def list_seals(symbol: str, *, limit: int = 12) -> list[dict[str, Any]]:
    ensure_schema()
    with _conn() as conn:
        rows = conn.execute(
            """
            SELECT expiry, settled_at, payload_json FROM wall_expiry_seals
            WHERE symbol=?
            ORDER BY expiry DESC
            LIMIT ?
            """,
            (symbol.upper(), int(limit)),
        ).fetchall()
    out = []
    for r in rows:
        try:
            payload = json.loads(r["payload_json"])
        except json.JSONDecodeError:
            payload = {}
        payload.setdefault("expiry", r["expiry"])
        payload.setdefault("settled_at", r["settled_at"])
        out.append(payload)
    return out

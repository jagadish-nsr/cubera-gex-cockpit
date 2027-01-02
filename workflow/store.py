"""SQLite WAL persistence store for the Workflow Engine (matches app/footprint.py pattern)."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import ActiveTrade, FlightPlan, IndexSymbol, NotificationEvent

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = ROOT / "data" / "journal" / "workflow_engine.db"


class WorkflowStore:
    """Thread-safe SQLite WAL store for notifications, flight plans, trades, and R-ledger."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = db_path or DEFAULT_DB_PATH
        self._lock = threading.RLock()
        self._schema_ready = False

    def _conn(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._lock:
            if self._schema_ready:
                return
            with self._conn() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS workflow_notifications (
                        seq INTEGER PRIMARY KEY,
                        event_id TEXT NOT NULL,
                        ts TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        phase TEXT NOT NULL,
                        severity TEXT NOT NULL,
                        category TEXT NOT NULL,
                        title TEXT NOT NULL,
                        message TEXT NOT NULL,
                        dedupe_key TEXT NOT NULL,
                        evidence_json TEXT NOT NULL DEFAULT '{}',
                        kb_source TEXT
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_wf_notif_sym_ts "
                    "ON workflow_notifications(symbol, seq DESC)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS workflow_flight_plans (
                        plan_id TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        session_date TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        trigger_level_name TEXT NOT NULL,
                        trigger_price REAL NOT NULL,
                        status TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        updated_ts TEXT NOT NULL,
                        PRIMARY KEY (plan_id, session_date)
                    )
                    """
                )
                # Safe one-time migration from legacy single-column PK (plan_id) -> (plan_id, session_date)
                pk_cols = [
                    r["name"]
                    for r in sorted(
                        (r for r in conn.execute("PRAGMA table_info(workflow_flight_plans)").fetchall() if r["pk"] > 0),
                        key=lambda x: x["pk"],
                    )
                ]
                if pk_cols == ["plan_id"]:
                    conn.execute(
                        """
                        CREATE TABLE workflow_flight_plans_new (
                            plan_id TEXT NOT NULL,
                            symbol TEXT NOT NULL,
                            session_date TEXT NOT NULL,
                            direction TEXT NOT NULL,
                            trigger_level_name TEXT NOT NULL,
                            trigger_price REAL NOT NULL,
                            status TEXT NOT NULL,
                            payload_json TEXT NOT NULL,
                            updated_ts TEXT NOT NULL,
                            PRIMARY KEY (plan_id, session_date)
                        )
                        """
                    )
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO workflow_flight_plans_new
                        SELECT plan_id, symbol, session_date, direction, trigger_level_name,
                               trigger_price, status, payload_json, updated_ts
                        FROM workflow_flight_plans
                        """
                    )
                    conn.execute("DROP TABLE workflow_flight_plans")
                    conn.execute("ALTER TABLE workflow_flight_plans_new RENAME TO workflow_flight_plans")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_wf_fp_sym_date "
                    "ON workflow_flight_plans(symbol, session_date)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS workflow_trades (
                        trade_id TEXT PRIMARY KEY,
                        symbol TEXT NOT NULL,
                        session_date TEXT NOT NULL,
                        side TEXT NOT NULL,
                        entry_price REAL NOT NULL,
                        stop_price REAL NOT NULL,
                        lots INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        r_result REAL,
                        payload_json TEXT NOT NULL,
                        updated_ts TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS workflow_session_state (
                        symbol TEXT NOT NULL,
                        session_date TEXT NOT NULL,
                        state_json TEXT NOT NULL,
                        updated_ts TEXT NOT NULL,
                        PRIMARY KEY (symbol, session_date)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS workflow_signal_outcomes (
                        event_id TEXT PRIMARY KEY,
                        symbol TEXT NOT NULL,
                        session_date TEXT NOT NULL,
                        signal_ts TEXT NOT NULL,
                        dedupe_key TEXT NOT NULL,
                        title TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        entry_price REAL NOT NULL,
                        ret_5m REAL,
                        ret_15m REAL,
                        ret_30m REAL,
                        ret_eod REAL,
                        mfe_pts REAL,
                        mae_pts REAL,
                        updated_ts TEXT NOT NULL
                    )
                    """
                )
                conn.commit()
            self._schema_ready = True

    def max_seq(self) -> int:
        self.ensure_schema()
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM workflow_notifications").fetchone()
            return int(row["m"]) if row else 0

    def save_notification(self, event: NotificationEvent) -> None:
        self.ensure_schema()
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO workflow_notifications
                (seq, event_id, ts, symbol, phase, severity, category, title, message, dedupe_key, evidence_json, kb_source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.seq,
                    event.event_id,
                    event.timestamp.isoformat(),
                    event.symbol.value,
                    event.phase.value,
                    event.severity.value,
                    event.category.value,
                    event.title,
                    event.message,
                    event.dedupe_key,
                    json.dumps(event.evidence),
                    event.kb_source,
                ),
            )
            conn.commit()

    def load_notifications(
        self,
        symbol: Optional[str] = None,
        *,
        severity: Optional[str] = None,
        category: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        self.ensure_schema()
        safe_limit = max(1, min(int(limit), 500))
        clauses: List[str] = []
        params: List[Any] = []
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.upper())
        if severity:
            clauses.append("severity = ?")
            params.append(severity.upper())
        if category:
            clauses.append("category = ?")
            params.append(category.upper())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(safe_limit)
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM workflow_notifications {where} ORDER BY seq DESC LIMIT ?",
                tuple(params),
            ).fetchall()
        out = []
        for r in rows:
            try:
                ev = json.loads(r["evidence_json"] or "{}")
            except Exception:
                ev = {}
            out.append(
                {
                    "seq": r["seq"],
                    "event_id": r["event_id"],
                    "timestamp": r["ts"],
                    "symbol": r["symbol"],
                    "phase": r["phase"],
                    "severity": r["severity"],
                    "category": r["category"],
                    "title": r["title"],
                    "message": r["message"],
                    "dedupe_key": r["dedupe_key"],
                    "evidence": ev,
                    "kb_source": r["kb_source"],
                }
            )
        return out

    def upsert_flight_plan(self, symbol: IndexSymbol, session_date: str, plan: FlightPlan) -> None:
        self.ensure_schema()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO workflow_flight_plans
                (plan_id, symbol, session_date, direction, trigger_level_name, trigger_price, status, payload_json, updated_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan.plan_id,
                    symbol.value,
                    session_date,
                    plan.direction,
                    plan.trigger_level_name,
                    plan.trigger_price,
                    plan.status,
                    json.dumps(plan.to_dict()),
                    now,
                ),
            )
            conn.commit()

    def load_flight_plans(self, symbol: IndexSymbol, session_date: str) -> List[FlightPlan]:
        self.ensure_schema()
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM workflow_flight_plans WHERE symbol = ? AND session_date = ? ORDER BY plan_id",
                (symbol.value, session_date),
            ).fetchall()
        plans: List[FlightPlan] = []
        for r in rows:
            try:
                d = json.loads(r["payload_json"])
                plans.append(
                    FlightPlan(
                        plan_id=d["plan_id"],
                        direction=d["direction"],
                        trigger_level_name=d["trigger_level_name"],
                        trigger_price=float(d["trigger_price"]),
                        required_confirmation=d["required_confirmation"],
                        target_price=float(d["target_price"]) if d.get("target_price") is not None else None,
                        invalidation=d["invalidation"],
                        status=d.get("status", "ARMED"),
                    )
                )
            except Exception:
                continue
        return plans

    def upsert_trade(
        self,
        trade: ActiveTrade,
        session_date: str,
        *,
        status: str = "OPEN",
        r_result: Optional[float] = None,
    ) -> None:
        self.ensure_schema()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO workflow_trades
                (trade_id, symbol, session_date, side, entry_price, stop_price, lots, status, r_result, payload_json, updated_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade.trade_id,
                    trade.symbol.value,
                    session_date,
                    trade.side,
                    trade.entry_price,
                    trade.stop_price,
                    trade.lots,
                    status,
                    r_result,
                    json.dumps(trade.to_dict()),
                    now,
                ),
            )
            conn.commit()

    def load_open_trades(self, symbol: Optional[IndexSymbol] = None) -> List[ActiveTrade]:
        self.ensure_schema()
        with self._lock, self._conn() as conn:
            if symbol:
                rows = conn.execute(
                    "SELECT payload_json FROM workflow_trades WHERE status = 'OPEN' AND symbol = ?",
                    (symbol.value,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT payload_json FROM workflow_trades WHERE status = 'OPEN'").fetchall()
        out: List[ActiveTrade] = []
        for r in rows:
            try:
                d = json.loads(r["payload_json"])
                out.append(
                    ActiveTrade(
                        trade_id=d["trade_id"],
                        symbol=IndexSymbol(d["symbol"]),
                        side=d["side"],
                        entry_price=float(d["entry_price"]),
                        stop_price=float(d["stop_price"]),
                        target_1=float(d["target_1"]) if d.get("target_1") is not None else None,
                        target_2=float(d["target_2"]) if d.get("target_2") is not None else None,
                        lots=int(d.get("lots", 1)),
                        option_delta=float(d.get("option_delta", 1.0)),
                        entry_time=(
                            datetime.fromisoformat(str(d["entry_time"]))
                            if d.get("entry_time")
                            else None
                        ),
                        bars_stalled_with_heavy_flow=int(d.get("bars_stalled_with_heavy_flow", 0)),
                        best_favorable_price=(
                            float(d["best_favorable_price"]) if d.get("best_favorable_price") is not None else None
                        ),
                        last_exit_verdict=d.get("last_exit_verdict", "HOLD"),
                    )
                )
            except Exception:
                continue
        return out

    def load_closed_r_results(self, symbol: Optional[IndexSymbol] = None, limit: int = 200) -> List[float]:
        self.ensure_schema()
        with self._lock, self._conn() as conn:
            if symbol:
                rows = conn.execute(
                    "SELECT r_result FROM workflow_trades WHERE status = 'CLOSED' AND r_result IS NOT NULL AND symbol = ? ORDER BY updated_ts ASC LIMIT ?",
                    (symbol.value, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT r_result FROM workflow_trades WHERE status = 'CLOSED' AND r_result IS NOT NULL ORDER BY updated_ts ASC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [float(r["r_result"]) for r in rows]

    def close_trade(self, trade_id: str, r_result: float, symbol: Optional[str] = None) -> bool:
        self.ensure_schema()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn() as conn:
            if symbol:
                cur = conn.execute(
                    "UPDATE workflow_trades SET status = 'CLOSED', r_result = ?, updated_ts = ? WHERE trade_id = ? AND symbol = ?",
                    (float(r_result), now, trade_id, symbol.upper()),
                )
            else:
                cur = conn.execute(
                    "UPDATE workflow_trades SET status = 'CLOSED', r_result = ?, updated_ts = ? WHERE trade_id = ?",
                    (float(r_result), now, trade_id),
                )
            conn.commit()
            return cur.rowcount > 0

    def save_session_state(self, symbol: IndexSymbol, session_date: str, payload: Dict[str, Any]) -> None:
        self.ensure_schema()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO workflow_session_state (symbol, session_date, state_json, updated_ts)
                VALUES (?, ?, ?, ?)
                """,
                (symbol.value, session_date, json.dumps(payload), now),
            )
            conn.commit()

    def merge_session_state(self, symbol: IndexSymbol, session_date: str, patch: Dict[str, Any]) -> None:
        self.ensure_schema()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT state_json FROM workflow_session_state WHERE symbol = ? AND session_date = ?",
                (symbol.value, session_date),
            ).fetchone()
            merged: Dict[str, Any] = {}
            if row and row["state_json"]:
                try:
                    loaded = json.loads(row["state_json"])
                    if isinstance(loaded, dict):
                        merged.update(loaded)
                except Exception:
                    pass
            merged.update(patch)
            conn.execute(
                """
                INSERT OR REPLACE INTO workflow_session_state (symbol, session_date, state_json, updated_ts)
                VALUES (?, ?, ?, ?)
                """,
                (symbol.value, session_date, json.dumps(merged), now),
            )
            conn.commit()

    def load_recent_cooldowns(self, since_iso: str) -> List[tuple[IndexSymbol, str, datetime]]:
        """Load latest emitted timestamp per ``(symbol, dedupe_key)`` since ``since_iso``."""
        self.ensure_schema()
        out: List[tuple[IndexSymbol, str, datetime]] = []
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT symbol, dedupe_key, MAX(ts) AS max_ts
                FROM workflow_notifications
                WHERE ts >= ? AND dedupe_key != ''
                GROUP BY symbol, dedupe_key
                """,
                (since_iso,),
            ).fetchall()
        for r in rows:
            try:
                sym = IndexSymbol(str(r["symbol"]).upper())
                ts = datetime.fromisoformat(str(r["max_ts"]))
                out.append((sym, str(r["dedupe_key"]), ts))
            except Exception:
                continue
        return out

    def load_session_state(self, symbol: IndexSymbol, session_date: str) -> Optional[Dict[str, Any]]:
        self.ensure_schema()
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT state_json FROM workflow_session_state WHERE symbol = ? AND session_date = ?",
                (symbol.value, session_date),
            ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["state_json"])
        except Exception:
            return None

    def record_signal_entry(
        self,
        *,
        event_id: str,
        symbol: str,
        session_date: str,
        signal_ts: str,
        dedupe_key: str,
        title: str,
        direction: str,
        entry_price: float,
    ) -> None:
        self.ensure_schema()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO workflow_signal_outcomes
                (event_id, symbol, session_date, signal_ts, dedupe_key, title, direction, entry_price, mfe_pts, mae_pts, updated_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, 0.0, ?)
                """,
                (event_id, symbol.upper(), session_date, signal_ts, dedupe_key, title, direction.upper(), float(entry_price), now),
            )
            conn.commit()

    def update_signal_outcomes(self, symbol: str, session_date: str, curr_ts: datetime, curr_price: float) -> None:
        """Update +5m / +15m / +30m / EOD / MFE / MAE for open signals on the same session.

        Applies upper tolerance bands so stalled restarts never poison +5m/+15m/+30m horizons,
        skips rows from other dates, and avoids unnecessary SQLite writes when unchanged.
        """
        self.ensure_schema()
        curr_naive = curr_ts.replace(tzinfo=None)
        if curr_naive.date().isoformat() != session_date:
            return
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT event_id, signal_ts, direction, entry_price, ret_5m, ret_15m, ret_30m, ret_eod, mfe_pts, mae_pts
                FROM workflow_signal_outcomes
                WHERE symbol = ? AND session_date = ?
                """,
                (symbol.upper(), session_date),
            ).fetchall()
            if not rows:
                return
            changed = False
            for r in rows:
                try:
                    sig_dt = datetime.fromisoformat(str(r["signal_ts"])).replace(tzinfo=None)
                    elapsed_s = (curr_naive - sig_dt).total_seconds()
                except Exception:
                    continue
                if elapsed_s < 0:
                    continue
                sign = 1.0 if str(r["direction"]).upper() == "LONG" else -1.0
                pnl_pts = round(sign * (float(curr_price) - float(r["entry_price"])), 2)
                mfe = max(float(r["mfe_pts"] or 0.0), pnl_pts)
                mae = min(float(r["mae_pts"] or 0.0), pnl_pts)
                # Bounded horizon sampling: avoid permanently storing a +12m sample as ret_5m
                ret5 = r["ret_5m"] if r["ret_5m"] is not None else (pnl_pts if 300 <= elapsed_s <= 600 else None)
                ret15 = r["ret_15m"] if r["ret_15m"] is not None else (pnl_pts if 900 <= elapsed_s <= 1260 else None)
                ret30 = r["ret_30m"] if r["ret_30m"] is not None else (pnl_pts if 1800 <= elapsed_s <= 2280 else None)
                if (
                    ret5 == r["ret_5m"]
                    and ret15 == r["ret_15m"]
                    and ret30 == r["ret_30m"]
                    and pnl_pts == r["ret_eod"]
                    and mfe == float(r["mfe_pts"] or 0.0)
                    and mae == float(r["mae_pts"] or 0.0)
                ):
                    continue
                conn.execute(
                    """
                    UPDATE workflow_signal_outcomes
                    SET ret_5m = ?, ret_15m = ?, ret_30m = ?, ret_eod = ?, mfe_pts = ?, mae_pts = ?, updated_ts = ?
                    WHERE event_id = ?
                    """,
                    (ret5, ret15, ret30, pnl_pts, mfe, mae, now, r["event_id"]),
                )
                changed = True
            if changed:
                conn.commit()

    def load_signal_outcomes(self, symbol: Optional[str] = None, limit: int = 200) -> Dict[str, Any]:
        self.ensure_schema()
        safe_limit = max(1, min(int(limit), 500))
        with self._lock, self._conn() as conn:
            if symbol:
                rows = conn.execute(
                    "SELECT * FROM workflow_signal_outcomes WHERE symbol = ? ORDER BY signal_ts DESC LIMIT ?",
                    (symbol.upper(), safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM workflow_signal_outcomes ORDER BY signal_ts DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
        items = [dict(r) for r in rows]

        def _stats(col: str) -> Dict[str, Any]:
            vals = [float(x[col]) for x in items if x.get(col) is not None]
            if not vals:
                return {"n": 0, "win_rate": None, "avg_pts": None}
            wins = sum(1 for v in vals if v > 0)
            return {"n": len(vals), "win_rate": round(wins / len(vals), 3), "avg_pts": round(sum(vals) / len(vals), 2)}

        return {
            "count": len(items),
            "summary": {"5m": _stats("ret_5m"), "15m": _stats("ret_15m"), "30m": _stats("ret_30m"), "eod": _stats("ret_eod")},
            "outcomes": items,
        }

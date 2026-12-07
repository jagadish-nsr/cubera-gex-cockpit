"""GO decision efficiency ledger (Phase 0/1 spine for Epic H).

Records emit / stage / skip events with immutable decision snapshots.
Tracks open staged positions for trail + MFE/MAE mark updates.
Settles cost-aware ₹ P&L on close / TRAIL_STOP (same model as journal store).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
_DB_PATH = ROOT / "data" / "journal" / "go_efficiency.db"
_LOCK = threading.Lock()
_SCHEMA_READY_PATHS: set[str] = set()

# Same cost model as data.journal.store (H8) — VERIFY vs broker schedule.
DEFAULT_BROKERAGE_PER_ORDER_INR = 20.0
DEFAULT_SLIPPAGE_PTS_PER_LEG = 0.50

_GO_OPEN_EXTRA_COLS = (
    ("exit_premium", "REAL"),
    ("exit_spot", "REAL"),
    ("exit_reason", "TEXT"),
    ("lot_size", "INTEGER"),
    ("n_legs", "INTEGER"),
    ("gross_pnl_inr", "REAL"),
    ("brokerage_cost", "REAL"),
    ("slippage_cost", "REAL"),
    ("net_pnl_inr", "REAL"),
    ("closed_at", "TEXT"),
    # Minutes the last mark trailed the close when a settlement fell back to it. NULL means
    # the exit was priced live (or the row predates this column: unknown, not "fresh").
    ("stale_mark_min", "REAL"),
)


def _now_ist() -> str:
    ist = timezone(timedelta(hours=5, minutes=30))
    return datetime.now(ist).isoformat(timespec="seconds")


# --- 2-Dec efficiency policy (one package) ---------------------------------
# Morning PE trails paid; midday same-side PE re-stack + never-armed bleed
# wiped the book. These knobs work together: sooner arm, stall cut, time-stop,
# same-side open+post-close cooldown, rotate out of a dead open for opposite FIRE.

# Trail arms earlier so 20–23% MFE peaks lock instead of bleeding to hard stop.
TRAIL_ARM_PCT = 0.20

# Pre-trail MFE stall: had a run, gave most of it back → flatten at mark.
STALL_MFE_PCT = 0.12          # need ≥12% peak MFE vs entry abs
STALL_RETAIN_PCT = 0.25       # current fav ≤ 25% of peak MFE (gave back ≥75%)
STALL_MIN_AGE_MIN = 15

# Never-armed flatten before SESSION_END.
NEVER_ARMED_TIME_STOP_MIN = 45
NEVER_ARMED_CUTOFF_MIN = 14 * 60 + 45  # 14:45 IST
NEVER_ARMED_CUTOFF_MIN_AGE = 15        # cutoff alone must not kill a brand-new mark

# After a same-side close, block re-stack (morning win → midday PE adds).
SAME_SIDE_COOLDOWN_MIN = 90

# Opposite FIRE may flatten a dead never-armed open instead of protecting it.
ROTATE_MIN_AGE_MIN = 30
ROTATE_MIN_HOLD_MIN = 5        # underwater/MAE alone cannot yield before this age
ROTATE_MAE_PCT = 0.15          # mae ≥15% of entry abs, or underwater (pnl < 0)
ROTATE_MAX_PER_SYMBOL_DAY = 2  # 3-Dec Sensex: 9 rotates churned iceberg fades
ROTATE_COOLDOWN_MIN = 20       # no second rotate on the same index inside this window


def _parse_ist(ts: Any) -> datetime | None:
    """Parse an ISO stamp into aware IST; None if unreadable."""
    if not ts:
        return None
    try:
        raw = str(ts).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    ist = timezone(timedelta(hours=5, minutes=30))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ist)
    return dt.astimezone(ist)


def _open_age_minutes(opened_at: Any, now: datetime | None = None) -> float | None:
    """Minutes since opened_at; None when the stamp cannot be parsed."""
    opened = _parse_ist(opened_at)
    if opened is None:
        return None
    ist = timezone(timedelta(hours=5, minutes=30))
    when = (now or datetime.now(ist)).astimezone(ist)
    return max(0.0, (when - opened).total_seconds() / 60.0)


# A close that falls back to the last stored mark is only a live exit if that mark is fresh.
STALE_MARK_MIN = 10
UNKNOWN_MARK_AGE_MIN = 9999.0


def _stale_mark_minutes(row: Any, closed_at: Any = None) -> float | None:
    """Minutes the stored mark trails the close, when over ``STALE_MARK_MIN``, else None.

    4-Dec BANKNIFTY STRUCTURE settled at SESSION_END on a mark from 09:21 (6h earlier).
    An unreadable stamp cannot be proven fresh, so it reports ``UNKNOWN_MARK_AGE_MIN``
    (None only when the mark is known to be fresh). Finite so it serializes to JSON.
    """
    mark_at = _parse_ist(row["updated_at"] if "updated_at" in row.keys() else None)
    ist = timezone(timedelta(hours=5, minutes=30))
    ref = _parse_ist(closed_at) if closed_at else datetime.now(ist)
    if mark_at is None or ref is None:
        return UNKNOWN_MARK_AGE_MIN
    age = (ref - mark_at).total_seconds() / 60.0
    return age if age > STALE_MARK_MIN else None


def _mark_refusal(opened_at: Any, now: datetime | None = None) -> str:
    """Why a mark must not touch this position now ('' = allowed).

    Only continuous-session prints are tradeable marks, and a position is marked only on the
    session it was opened in; an earlier day's leftover is closed by ``close_stale_open``.
    """
    import config

    ist = timezone(timedelta(hours=5, minutes=30))
    when = (now or datetime.now(ist)).astimezone(ist)
    if str(opened_at or "")[:10] < when.date().isoformat():
        return f"opened {str(opened_at)[:10]}, an earlier session"
    if not config.is_market_open(when):
        return "outside the continuous session"
    return ""


def _session_close_stamp(day: str) -> str:
    """ISO stamp of the cash close (index options settle then) for an IST day."""
    from datetime import date as _date

    from data.session_calendar import clock_for

    d = _date.fromisoformat(day)
    mins = int(clock_for(d).cash_close_min)
    ist = timezone(timedelta(hours=5, minutes=30))
    return datetime(d.year, d.month, d.day, mins // 60, mins % 60, tzinfo=ist).isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    path_key = str(_DB_PATH.resolve())
    existed = _DB_PATH.exists()
    conn = sqlite3.connect(str(_DB_PATH), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    if existed and path_key in _SCHEMA_READY_PATHS:
        return conn
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS go_events (
            event_id      TEXT PRIMARY KEY,
            decision_id   TEXT NOT NULL,
            symbol        TEXT NOT NULL,
            mode          TEXT NOT NULL,
            state         TEXT NOT NULL,
            score         REAL,
            strategy_key  TEXT,
            event_type    TEXT NOT NULL,
            trade_id      TEXT,
            ts            TEXT NOT NULL,
            decision_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS go_open (
            decision_id     TEXT PRIMARY KEY,
            trade_id        TEXT,
            symbol          TEXT NOT NULL,
            mode            TEXT NOT NULL,
            strategy_key    TEXT,
            entry_premium   REAL,
            entry_spot      REAL,
            mark_premium    REAL,
            mark_spot       REAL,
            mfe             REAL NOT NULL DEFAULT 0,
            mae             REAL NOT NULL DEFAULT 0,
            trail_armed     INTEGER NOT NULL DEFAULT 0,
            trail_stop      REAL,
            status          TEXT NOT NULL DEFAULT 'OPEN',
            opened_at       TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            decision_json   TEXT NOT NULL
        )
        """
    )
    existing = {
        r[1] for r in conn.execute("PRAGMA table_info(go_open)").fetchall()
    }
    for col, typ in _GO_OPEN_EXTRA_COLS:
        if col not in existing:
            conn.execute(f"ALTER TABLE go_open ADD COLUMN {col} {typ}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_go_events_sym ON go_events (symbol, ts DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_go_events_ts ON go_events (ts DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_go_events_dec ON go_events (decision_id, event_type)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_go_open_sym ON go_open (symbol, status)"
    )
    # 26-Nov: one row per mark written, with the chain row each leg was priced from.
    # Logging only; it never changes a mark or a settlement.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS go_mark_audit (
            audit_id      INTEGER PRIMARY KEY AUTOINCREMENT,
            decision_id   TEXT NOT NULL,
            ts            TEXT NOT NULL,
            source        TEXT NOT NULL,
            mark_premium  REAL,
            mark_spot     REAL,
            legs_json     TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_go_mark_audit_dec ON go_mark_audit (decision_id, ts)"
    )
    conn.commit()
    _SCHEMA_READY_PATHS.add(path_key)
    return conn


def _lot_and_legs(decision: dict) -> tuple[int, int]:
    ctx = decision.get("context") or {}
    lot = int(ctx.get("lot_size") or 0)
    if lot <= 0:
        try:
            import config
            lot = int(config.get_index(str(decision.get("symbol") or "NIFTY")).lot_size)
        except Exception:
            lot = 65
    n_legs = max(1, len(decision.get("contracts") or []))
    return lot, n_legs


def settle_pnl(
    *,
    entry_premium: float,
    exit_premium: float,
    lot_size: int,
    n_legs: int,
    brokerage_per_order: float = DEFAULT_BROKERAGE_PER_ORDER_INR,
    slippage_pts: float = DEFAULT_SLIPPAGE_PTS_PER_LEG,
) -> dict[str, float]:
    """Gross/net ₹ P&L for a staged GO. Same sign as journal: entry − exit.

    Long debit (entry negative): mark more negative → profit.
    Short credit (entry positive): mark smaller → profit.
    Costs: ₹20 × 2 orders + 0.5 pt × n_legs × lot × round-trip.
    """
    lot = max(1, int(lot_size))
    legs = max(1, int(n_legs))
    gross_pts = float(entry_premium) - float(exit_premium)
    gross_inr = gross_pts * lot
    brokerage = float(brokerage_per_order) * 2.0
    slippage = float(slippage_pts) * legs * lot  # full round-trip
    net_inr = gross_inr - brokerage - slippage
    return {
        "gross_pts": round(gross_pts, 2),
        "gross_pnl_inr": round(gross_inr, 2),
        "brokerage_cost": round(brokerage, 2),
        "slippage_cost": round(slippage, 2),
        "net_pnl_inr": round(net_inr, 2),
        "lot_size": float(lot),
        "n_legs": float(legs),
    }


def unrealized_pnl_inr(
    entry_premium: float | None,
    mark_premium: float | None,
    lot_size: int,
) -> float | None:
    """Mark MTM gross ₹ (no costs until close)."""
    if entry_premium is None or mark_premium is None or lot_size <= 0:
        return None
    return round((float(entry_premium) - float(mark_premium)) * int(lot_size), 2)


def _row_lot_legs(row: sqlite3.Row, decision: dict | None = None) -> tuple[int, int]:
    lot = int(row["lot_size"] or 0) if "lot_size" in row.keys() else 0
    n_legs = int(row["n_legs"] or 0) if "n_legs" in row.keys() else 0
    if lot > 0 and n_legs > 0:
        return lot, n_legs
    dj = decision
    if dj is None:
        try:
            dj = json.loads(row["decision_json"] or "{}")
        except Exception:
            dj = {}
    lot2, legs2 = _lot_and_legs(dj if isinstance(dj, dict) else {})
    return (lot or lot2), (n_legs or legs2)


def _close_linked_paper(
    trade_id: str | None,
    *,
    exit_premium: float,
    exit_reason: str = "TRAIL_STOP",
    exit_ts: str | None = None,
) -> None:
    """The paper ledger is what the desk reads. A trail that only updates go_open
    leaves the same trade OPEN at the entry premium."""
    if not trade_id:
        return
    try:
        from data.journal.store import close_trade, get_trade

        existing = get_trade(str(trade_id))
        if existing is None or existing.status != "OPEN":
            return
        close_trade(str(trade_id), float(exit_premium), exit_reason=str(exit_reason or "TRAIL_STOP"),
                    exit_ts=exit_ts)
    except Exception:
        log.warning("paper close failed for %s", trade_id, exc_info=True)


def _write_settlement(
    conn: sqlite3.Connection,
    *,
    decision_id: str,
    entry_premium: float,
    exit_premium: float,
    exit_spot: float | None,
    exit_reason: str,
    status: str,
    lot_size: int,
    n_legs: int,
    closed_at: str | None = None,
    stale_mark_min: float | None = None,
) -> dict[str, Any]:
    settled = settle_pnl(
        entry_premium=entry_premium,
        exit_premium=exit_premium,
        lot_size=lot_size,
        n_legs=n_legs,
    )
    now = closed_at or _now_ist()
    conn.execute(
        """
        UPDATE go_open SET
            mark_premium = ?,
            exit_premium = ?,
            exit_spot = ?,
            exit_reason = ?,
            lot_size = ?,
            n_legs = ?,
            gross_pnl_inr = ?,
            brokerage_cost = ?,
            slippage_cost = ?,
            net_pnl_inr = ?,
            status = ?,
            closed_at = ?,
            updated_at = ?,
            stale_mark_min = ?
        WHERE decision_id = ?
        """,
        (
            float(exit_premium),
            float(exit_premium),
            exit_spot,
            exit_reason,
            int(settled["lot_size"]),
            int(settled["n_legs"]),
            settled["gross_pnl_inr"],
            settled["brokerage_cost"],
            settled["slippage_cost"],
            settled["net_pnl_inr"],
            status,
            now,
            now,
            None if stale_mark_min is None else float(stale_mark_min),
            decision_id,
        ),
    )
    return {
        "decision_id": decision_id,
        "status": status,
        "exit_premium": float(exit_premium),
        "exit_spot": exit_spot,
        "exit_reason": exit_reason,
        "closed_at": now,
        **settled,
    }


def ensure_schema() -> None:
    with _LOCK:
        _SCHEMA_READY_PATHS.discard(str(_DB_PATH.resolve()))
        c = _conn()
        c.close()


def _ensure_schema_once() -> None:
    if str(_DB_PATH.resolve()) in _SCHEMA_READY_PATHS and _DB_PATH.exists():
        return
    ensure_schema()


# In-process last EMIT fingerprint per symbol (poll flood killer).
_LAST_EMIT_FP: dict[str, str] = {}


def emit_fingerprint(decision: dict) -> str:
    """Stable board identity — ignores per-poll UUID / tiny score jitter.

    11 Nov minted ~2.3k unique FIRE decision_ids from refresh churn. Stage
    dedupe already used strikes; EMIT must share that discipline.
    """
    legs = decision.get("contracts") or []
    strikes = ",".join(
        f"{c.get('action')}:{c.get('opt_type')}:{c.get('strike')}"
        for c in legs[:8]
    )
    # Bucket score to 5 pts so 81.2 vs 82.9 is not a new emit
    sc = float(decision.get("score") or 0)
    sc_bucket = int(sc // 5) * 5
    return "|".join([
        str(decision.get("symbol") or "").upper(),
        str(decision.get("mode") or ""),
        str(decision.get("state") or ""),
        str(decision.get("strategy_key") or ""),
        strikes,
        str(sc_bucket),
    ])


def record_event(
    event_type: str,
    decision: dict,
    *,
    trade_id: str | None = None,
    force: bool = False,
) -> str | None:
    """Append EMIT / STAGE / SKIP. STAGE also opens a go_open row.

    EMIT is deduped by ``emit_fingerprint`` unless ``force=True``. Returns
    None when an identical board was already ledgered (no new row).
    """
    _ensure_schema_once()
    et = str(event_type or "").upper()
    if et not in ("EMIT", "STAGE", "SKIP"):
        raise ValueError(f"invalid event_type {event_type!r}")

    event_id = f"ge_{uuid.uuid4().hex[:12]}"
    fp = emit_fingerprint(decision) if et == "EMIT" else ""
    sym_key = str(decision.get("symbol") or "").upper() or "_"
    emit_key = f"{sym_key}:{fp}" if et == "EMIT" else ""

    with _LOCK:
        if et == "EMIT" and not force:
            if _LAST_EMIT_FP.get(emit_key) == fp:
                return None
            _LAST_EMIT_FP[emit_key] = fp
        conn = _conn()
        try:
            conn.execute(
                """
                INSERT INTO go_events (
                    event_id, decision_id, symbol, mode, state, score,
                    strategy_key, event_type, trade_id, ts, decision_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    event_id,
                    str(decision.get("id") or ""),
                    str(decision.get("symbol") or "").upper(),
                    str(decision.get("mode") or ""),
                    str(decision.get("state") or ""),
                    float(decision.get("score") or 0),
                    str(decision.get("strategy_key") or ""),
                    et,
                    trade_id,
                    _now_ist(),
                    json.dumps(decision, default=str),
                ),
            )
            if et == "STAGE":
                entry_prem = _entry_premium(decision)
                entry_spot = float((decision.get("context") or {}).get("spot") or 0)
                lot, n_legs = _lot_and_legs(decision)
                now = _now_ist()
                conn.execute(
                    """
                    INSERT OR REPLACE INTO go_open (
                        decision_id, trade_id, symbol, mode, strategy_key,
                        entry_premium, entry_spot, mark_premium, mark_spot,
                        mfe, mae, trail_armed, trail_stop, status,
                        opened_at, updated_at, decision_json,
                        lot_size, n_legs,
                        exit_premium, exit_spot, exit_reason,
                        gross_pnl_inr, brokerage_cost, slippage_cost,
                        net_pnl_inr, closed_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        str(decision.get("id") or ""),
                        trade_id,
                        str(decision.get("symbol") or "").upper(),
                        str(decision.get("mode") or ""),
                        str(decision.get("strategy_key") or ""),
                        entry_prem,
                        entry_spot,
                        entry_prem,
                        entry_spot,
                        0.0,
                        0.0,
                        0,
                        None,
                        "OPEN",
                        now,
                        now,
                        json.dumps(decision, default=str),
                        lot,
                        n_legs,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                    ),
                )
            conn.commit()
        finally:
            conn.close()
    return event_id


def _entry_premium(decision: dict) -> float | None:
    """Net premium points: debit negative for longs, credit positive for shorts."""
    risk = decision.get("risk") or {}
    if risk.get("credit_or_debit") is not None:
        return float(risk["credit_or_debit"])
    contracts = decision.get("contracts") or []
    if not contracts:
        return None
    net = 0.0
    priced = False
    for c in contracts:
        if c.get("ltp") is None:
            continue
        priced = True
        px = float(c["ltp"])
        net += px if str(c.get("action")).upper() == "SELL" else -px
    return round(net, 2) if priced else None


def record_mark_audit(
    decision_id: str,
    *,
    source: str,
    mark_premium: float | None,
    mark_spot: float | None,
    legs: list[dict] | None = None,
) -> None:
    """Trace the inputs behind one mark (26-Nov). Logging only.

    ``legs`` holds, per leg, the strike, side, requested and used expiry, and the
    price taken from the chain. It lets a bad mark be traced to its source row.
    """
    _ensure_schema_once()
    with _LOCK:
        conn = _conn()
        try:
            conn.execute(
                """
                INSERT INTO go_mark_audit
                    (decision_id, ts, source, mark_premium, mark_spot, legs_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(decision_id),
                    _now_ist(),
                    str(source),
                    None if mark_premium is None else float(mark_premium),
                    None if mark_spot is None else float(mark_spot),
                    json.dumps(legs or [], default=str),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def mark_open(
    decision_id: str,
    *,
    mark_premium: float,
    mark_spot: float | None = None,
    trail: dict | None = None,
    now: datetime | None = None,
    arm_pct: float | None = None,
) -> dict | None:
    """Update mark, MFE/MAE, ratcheting trail for an OPEN staged GO.

    Once armed, ``trail_stop`` ratchets with peak premium (never loosens).
    Hit → status TRAIL_STOP and settle at the stop (not a gap-through mark).
    ``now`` is IST-aware clock override for never-armed time-stop tests.
    ``arm_pct`` overrides ``TRAIL_ARM_PCT`` (wired from GO prefs ``trail_pct``).
    """
    _ensure_schema_once()
    with _LOCK:
        conn = _conn()
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM go_open WHERE decision_id = ? AND status = 'OPEN'",
                (decision_id,),
            ).fetchone()
            if row is None:
                return None
            # 17-Nov 09:04: three 13-Nov rows were trail-stopped off the pre-open book.
            refusal = _mark_refusal(row["opened_at"], now=now)
            if refusal:
                log.info("go mark refused for %s: %s", decision_id, refusal)
                return None
            entry = float(row["entry_premium"] or 0)
            mark_px = float(mark_premium)
            # Signed net (SELL−BUY): long debit negative, short credit positive.
            # Favorable for both = entry − mark (long LTP↑ → mark more negative;
            # short premium↓ → mark smaller credit).
            pnl = entry - mark_px
            fav = max(pnl, 0.0)
            adv = max(-pnl, 0.0)
            mfe = max(float(row["mfe"] or 0), fav)
            mae = max(float(row["mae"] or 0), adv)
            trail_armed = int(row["trail_armed"] or 0)
            trail_stop = row["trail_stop"]
            status = row["status"]
            settle_premium = mark_px

            # Ratcheting directional trail + stall / hard / time stops from abs premiums
            hard_stop_hit = False
            time_stop_hit = False
            stall_stop_hit = False
            if trail is None and str(row["mode"] or "") == "directional" and entry != 0:
                from analytics.go_desk import evaluate_trail

                entry_abs = abs(entry)
                mark_abs = abs(mark_px)
                # Peak absolute premium from cumulative MFE (long LTP rose).
                peak_abs = max(entry_abs + float(mfe), mark_abs)
                use_arm = float(TRAIL_ARM_PCT if arm_pct is None else arm_pct)
                fresh = evaluate_trail(
                    entry_ltp=entry_abs,
                    mark_ltp=mark_abs,
                    arm_pct=use_arm,
                    peak_ltp=peak_abs,
                    prior_stop=float(trail_stop) if trail_stop is not None else None,
                )
                if trail_armed or fresh.get("armed"):
                    trail_armed = 1
                    new_stop = fresh.get("trail_stop")
                    if new_stop is not None:
                        # Ratchet up only — never loosen an armed stop.
                        if trail_stop is None:
                            trail_stop = float(new_stop)
                        else:
                            trail_stop = max(float(trail_stop), float(new_stop))
                    if trail_stop is not None and mark_abs <= float(trail_stop):
                        status = "TRAIL_STOP"
                        # Fill at stop so a gap-through mark cannot invent a −₹3k loss
                        # past the designed lock (11 Nov VANNA settled 241 vs stop 438).
                        if entry < 0:
                            settle_premium = -abs(float(trail_stop))
                        else:
                            settle_premium = abs(float(trail_stop))
                elif entry < 0:
                    ist = timezone(timedelta(hours=5, minutes=30))
                    when = (now or datetime.now(ist)).astimezone(ist)
                    age_min = _open_age_minutes(row["opened_at"], when)
                    # MFE stall before hard stop: ran ≥12%, gave back ≥75% of that run.
                    mfe_gate = entry_abs * STALL_MFE_PCT
                    retained = float(mfe) * STALL_RETAIN_PCT
                    stalled = (
                        age_min is not None
                        and age_min >= STALL_MIN_AGE_MIN
                        and float(mfe) >= mfe_gate
                        and pnl <= retained
                    )
                    if stalled:
                        status = "CLOSED"
                        stall_stop_hit = True
                        settle_premium = mark_px
                    else:
                        # Pre-trail hard stop for long directional options: cap max loss
                        # at 35% of entry premium before trail arms (25-Nov Sensex
                        # VOL_DISPERSION bled −57% all the way to SESSION_END).
                        hard_stop_abs = round(entry_abs * (1.0 - 0.35), 2)
                        if mark_abs <= hard_stop_abs:
                            status = "CLOSED"
                            hard_stop_hit = True
                            settle_premium = -hard_stop_abs
                # Never-armed time-stop: age ≥45m or past 14:45 IST → flatten at mark
                # before SESSION_END bleed (2-Dec NIFTY STRUCTURE / SENSEX MOMENTUM).
                if status == "OPEN" and not trail_armed:
                    ist = timezone(timedelta(hours=5, minutes=30))
                    when = (now or datetime.now(ist)).astimezone(ist)
                    age_min = _open_age_minutes(row["opened_at"], when)
                    aged_out = age_min is not None and age_min >= NEVER_ARMED_TIME_STOP_MIN
                    past_cutoff = (
                        age_min is not None
                        and age_min >= NEVER_ARMED_CUTOFF_MIN_AGE
                        and (when.hour * 60 + when.minute) >= NEVER_ARMED_CUTOFF_MIN
                    )
                    if aged_out or past_cutoff:
                        status = "CLOSED"
                        time_stop_hit = True
                        settle_premium = mark_px
                any_flat = hard_stop_hit or time_stop_hit or stall_stop_hit
                trail = {
                    "armed": bool(trail_armed),
                    "trail_stop": trail_stop,
                    "stopped": status == "TRAIL_STOP" or any_flat,
                    "hard_stop": hard_stop_hit,
                    "time_stop": time_stop_hit,
                    "stall_stop": stall_stop_hit,
                    "pnl_pct": fresh.get("pnl_pct"),
                    "peak_ltp": fresh.get("peak_ltp"),
                    "settle_premium": (
                        settle_premium if (status == "TRAIL_STOP" or any_flat) else None
                    ),
                }
            elif trail:
                trail_armed = 1 if trail.get("armed") else trail_armed
                if trail.get("trail_stop") is not None and not trail_armed:
                    trail_stop = float(trail["trail_stop"])
                elif trail.get("trail_stop") is not None and trail_stop is None:
                    trail_stop = float(trail["trail_stop"])
                if trail.get("armed"):
                    trail_armed = 1
                    if trail.get("trail_stop") is not None:
                        new_stop = float(trail["trail_stop"])
                        trail_stop = (
                            new_stop
                            if trail_stop is None
                            else max(float(trail_stop), new_stop)
                        )
                if trail.get("stopped"):
                    status = "TRAIL_STOP"
                    if trail_stop is not None and entry < 0:
                        settle_premium = -abs(float(trail_stop))
                    elif trail_stop is not None:
                        settle_premium = abs(float(trail_stop))

            ist = timezone(timedelta(hours=5, minutes=30))
            stamp = (
                now.astimezone(ist).isoformat(timespec="seconds")
                if now is not None
                else _now_ist()
            )
            mark_spot_v = mark_spot if mark_spot is not None else row["mark_spot"]
            if status == "TRAIL_STOP":
                settled_exit_reason = "TRAIL_STOP"
            elif hard_stop_hit:
                settled_exit_reason = "HARD_STOP"
            elif stall_stop_hit:
                settled_exit_reason = "STALL_STOP"
            elif time_stop_hit:
                settled_exit_reason = "TIME_STOP"
            else:
                settled_exit_reason = None
            stored_mark = settle_premium if settled_exit_reason else mark_px
            conn.execute(
                """
                UPDATE go_open SET
                    mark_premium = ?, mark_spot = ?, mfe = ?, mae = ?,
                    trail_armed = ?, trail_stop = ?, status = ?, updated_at = ?
                WHERE decision_id = ?
                """,
                (
                    float(stored_mark),
                    mark_spot_v,
                    round(mfe, 2),
                    round(mae, 2),
                    trail_armed,
                    trail_stop,
                    status,
                    stamp,
                    decision_id,
                ),
            )
            out: dict[str, Any] = {
                "decision_id": decision_id,
                "mark_premium": float(stored_mark),
                "mfe": round(mfe, 2),
                "mae": round(mae, 2),
                "trail_armed": bool(trail_armed),
                "trail_stop": trail_stop,
                "status": status,
                "trail": trail,
            }
            lot, n_legs = _row_lot_legs(row)
            out["unrealized_pnl_inr"] = unrealized_pnl_inr(
                entry, float(stored_mark), lot
            )
            if settled_exit_reason and row["net_pnl_inr"] is None:
                settled = _write_settlement(
                    conn,
                    decision_id=decision_id,
                    entry_premium=entry,
                    exit_premium=float(settle_premium),
                    exit_spot=float(mark_spot_v) if mark_spot_v is not None else None,
                    exit_reason=settled_exit_reason,
                    status=status,
                    lot_size=lot,
                    n_legs=n_legs,
                    closed_at=stamp,
                )
                out.update({
                    "gross_pnl_inr": settled["gross_pnl_inr"],
                    "brokerage_cost": settled["brokerage_cost"],
                    "slippage_cost": settled["slippage_cost"],
                    "net_pnl_inr": settled["net_pnl_inr"],
                    "exit_reason": settled_exit_reason,
                    "closed_at": settled["closed_at"],
                })
            conn.commit()
            if settled_exit_reason and row["net_pnl_inr"] is None:
                _close_linked_paper(
                    row["trade_id"],
                    exit_premium=float(settle_premium),
                    exit_reason=settled_exit_reason,
                    exit_ts=stamp,
                )
            return out
        finally:
            conn.close()


def list_marked(symbol: str | None = None) -> list[dict[str, Any]]:
    """Open + closed/trail rows for backtest-style MFE/MAE slices."""
    _ensure_schema_once()
    conn = _conn()
    conn.row_factory = sqlite3.Row
    try:
        if symbol:
            rows = conn.execute(
                "SELECT strategy_key, mode, mfe, mae, status, decision_id FROM go_open WHERE symbol = ?",
                (symbol.upper(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT strategy_key, mode, mfe, mae, status, decision_id FROM go_open"
            ).fetchall()
        return [
            {
                "strategy_key": r["strategy_key"],
                "mode": r["mode"],
                "mfe": r["mfe"],
                "mae": r["mae"],
                "status": r["status"],
                "decision_id": r["decision_id"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def close_open(
    decision_id: str,
    status: str = "CLOSED",
    *,
    exit_premium: float | None = None,
    exit_spot: float | None = None,
    exit_reason: str = "MANUAL",
    closed_at: str | None = None,
) -> dict[str, Any] | None:
    """Close an OPEN staged GO and settle cost-aware ₹ P&L.

    If ``exit_premium`` is omitted, uses the last mark (or entry).
    """
    _ensure_schema_once()
    with _LOCK:
        conn = _conn()
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM go_open WHERE decision_id = ?",
                (decision_id,),
            ).fetchone()
            if row is None:
                return None
            if row["status"] != "OPEN" and row["net_pnl_inr"] is not None:
                return {
                    "decision_id": decision_id,
                    "status": row["status"],
                    "gross_pnl_inr": row["gross_pnl_inr"],
                    "brokerage_cost": row["brokerage_cost"],
                    "slippage_cost": row["slippage_cost"],
                    "net_pnl_inr": row["net_pnl_inr"],
                    "exit_premium": row["exit_premium"],
                    "exit_reason": row["exit_reason"],
                    "closed_at": row["closed_at"],
                    "already_closed": True,
                }
            entry = float(row["entry_premium"] or 0)
            stale_mark_min: float | None = None
            if exit_premium is None:
                exit_premium = float(
                    row["mark_premium"]
                    if row["mark_premium"] is not None
                    else entry
                )
                stale_mark_min = _stale_mark_minutes(row, closed_at)
                if stale_mark_min is not None:
                    log.warning(
                        "go close %s (%s) settled at a %.0f-min-old mark %s: not a live exit",
                        decision_id, exit_reason, stale_mark_min, exit_premium,
                    )
            if exit_spot is None and row["mark_spot"] is not None:
                exit_spot = float(row["mark_spot"])
            lot, n_legs = _row_lot_legs(row)
            reason = exit_reason or status
            settled = _write_settlement(
                conn,
                decision_id=decision_id,
                entry_premium=entry,
                exit_premium=float(exit_premium),
                exit_spot=exit_spot,
                exit_reason=reason,
                status=status,
                lot_size=lot,
                n_legs=n_legs,
                closed_at=closed_at,
                stale_mark_min=stale_mark_min,
            )
            trade_id = row["trade_id"]
            conn.commit()
            _close_linked_paper(
                trade_id,
                exit_premium=float(exit_premium),
                exit_reason=reason,
                exit_ts=closed_at,
            )
            if stale_mark_min is not None and isinstance(settled, dict):
                settled["stale_mark_min"] = round(stale_mark_min, 1)
            return settled
        finally:
            conn.close()


_SESSION_END_CLOSED_DATE: str | None = None


def close_all_open_at_session_end(
    *,
    now: Any | None = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    """After F&O close, settle every remaining OPEN GO at the last mark.

    Paper/auto-stage leaves overnight orphans when trail never arms. Idempotent
    once per IST calendar day unless ``force``.
    """
    global _SESSION_END_CLOSED_DATE

    ist = timezone(timedelta(hours=5, minutes=30))
    when = now or datetime.now(ist)
    if when.tzinfo is None:
        when = when.replace(tzinfo=ist)
    else:
        when = when.astimezone(ist)
    day = when.strftime("%Y-%m-%d")
    mins = when.hour * 60 + when.minute
    try:
        import config as _cfg
        fno_close = int(getattr(_cfg, "FNO_CLOSE_MIN", 15 * 60 + 40))
    except Exception:
        fno_close = 15 * 60 + 40
    if not force:
        if mins < fno_close:
            return []
        if _SESSION_END_CLOSED_DATE == day:
            return []

    closed: list[dict[str, Any]] = []
    for row in list_open():
        settled = close_open(
            row["decision_id"],
            status="CLOSED",
            exit_premium=None,
            exit_spot=None,
            exit_reason="SESSION_END",
        )
        if settled and not settled.get("already_closed"):
            closed.append(settled)
    _SESSION_END_CLOSED_DATE = day
    if closed:
        log.info("go session-end closed %d open position(s) on %s", len(closed), day)
    return closed


def close_stale_open(*, now: Any | None = None) -> list[dict[str, Any]]:
    """Close every OPEN GO opened on an earlier IST day, at its last in-session mark.

    The session-end sweep runs only 15:40–16:10 on a session day. A row left over when ingest
    was down then (or staged after the close, 13-Nov 17:50) stayed OPEN until a later mark
    closed it off the wrong book. Stamped at the opening day's cash close.
    """
    ist = timezone(timedelta(hours=5, minutes=30))
    when = now or datetime.now(ist)
    when = when.replace(tzinfo=ist) if when.tzinfo is None else when.astimezone(ist)
    today = when.date().isoformat()
    closed: list[dict[str, Any]] = []
    for row in list_open():
        day = str(row.get("opened_at") or "")[:10]
        if not day or day >= today:
            continue
        settled = close_open(
            row["decision_id"],
            status="CLOSED",
            exit_reason="SESSION_END",
            closed_at=_session_close_stamp(day),
        )
        if settled and not settled.get("already_closed"):
            closed.append(settled)
    if closed:
        log.warning("go closed %d position(s) left OPEN from an earlier session: %s",
                    len(closed), [c["decision_id"] for c in closed])
    return closed


def linked_go_row(trade_id: str) -> dict[str, Any] | None:
    """The go_open row a paper trade was staged from (status, exit_premium, exit_reason, closed_at)."""
    if not trade_id:
        return None
    _ensure_schema_once()
    conn = _conn()
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT status, exit_premium, exit_reason, closed_at FROM go_open "
            "WHERE trade_id = ? ORDER BY opened_at DESC LIMIT 1",
            (str(trade_id),),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_open(symbol: str | None = None, *, include_decision: bool = False) -> list[dict[str, Any]]:
    _ensure_schema_once()
    conn = _conn()
    conn.row_factory = sqlite3.Row
    try:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM go_open WHERE status = 'OPEN' AND symbol = ? ORDER BY opened_at DESC",
                (symbol.upper(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM go_open WHERE status = 'OPEN' ORDER BY opened_at DESC"
            ).fetchall()
        out = []
        for r in rows:
            lot, n_legs = _row_lot_legs(r)
            item = {
                "decision_id": r["decision_id"],
                "trade_id": r["trade_id"],
                "symbol": r["symbol"],
                "mode": r["mode"],
                "strategy_key": r["strategy_key"],
                "entry_premium": r["entry_premium"],
                "entry_spot": r["entry_spot"],
                "mark_premium": r["mark_premium"],
                "mark_spot": r["mark_spot"],
                "mfe": r["mfe"],
                "mae": r["mae"],
                "trail_armed": bool(r["trail_armed"]),
                "trail_stop": r["trail_stop"],
                "status": r["status"],
                "opened_at": r["opened_at"],
                "updated_at": r["updated_at"],
                "lot_size": lot,
                "n_legs": n_legs,
                "unrealized_pnl_inr": unrealized_pnl_inr(
                    r["entry_premium"], r["mark_premium"], lot
                ),
            }
            if include_decision:
                try:
                    item["decision"] = json.loads(r["decision_json"] or "{}")
                except Exception:
                    item["decision"] = {}
            out.append(item)
        return out
    finally:
        conn.close()


def list_closed_today(
    symbol: str | None = None,
    *,
    include_decision: bool = False,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Closed / trail-stopped rows for the IST session day (post-close cooldown)."""
    _ensure_schema_once()
    ist = timezone(timedelta(hours=5, minutes=30))
    when = (now or datetime.now(ist)).astimezone(ist)
    day = when.date().isoformat()
    conn = _conn()
    conn.row_factory = sqlite3.Row
    try:
        if symbol:
            rows = conn.execute(
                """
                SELECT * FROM go_open
                WHERE symbol = ? AND status != 'OPEN'
                  AND closed_at IS NOT NULL
                  AND closed_at >= ? AND closed_at < ?
                ORDER BY closed_at DESC
                """,
                (symbol.upper(), day, f"{day}\uffff"),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM go_open
                WHERE status != 'OPEN'
                  AND closed_at IS NOT NULL
                  AND closed_at >= ? AND closed_at < ?
                ORDER BY closed_at DESC
                """,
                (day, f"{day}\uffff"),
            ).fetchall()
        out = []
        for r in rows:
            item = {
                "decision_id": r["decision_id"],
                "symbol": r["symbol"],
                "mode": r["mode"],
                "strategy_key": r["strategy_key"],
                "status": r["status"],
                "exit_reason": r["exit_reason"],
                "closed_at": r["closed_at"],
                "opened_at": r["opened_at"],
                "trail_armed": bool(r["trail_armed"]),
                "mfe": r["mfe"],
                "mae": r["mae"],
            }
            if include_decision:
                try:
                    item["decision"] = json.loads(r["decision_json"] or "{}")
                except Exception:
                    item["decision"] = {}
            out.append(item)
        return out
    finally:
        conn.close()


def open_is_yieldable(row: dict[str, Any], *, now: datetime | None = None) -> bool:
    """True when an OPEN never-armed directional should yield to an opposite FIRE.

    2-Dec gap 4: opposite FIREs were skipped while a dead PE open kept bleeding.
    Yield when age ≥30m, or (age ≥5m and MAE ≥15% / underwater). A brand-new
    mark must not rotate every minute (3-Dec Sensex iceberg thrash).
    """
    if not row or bool(row.get("trail_armed")):
        return False
    if str(row.get("mode") or "") != "directional":
        return False
    entry = float(row.get("entry_premium") or 0)
    if entry == 0:
        return False
    age = _open_age_minutes(row.get("opened_at"), now)
    if age is not None and age >= ROTATE_MIN_AGE_MIN:
        return True
    # Underwater / MAE yield needs a short hold so opposite FIRE cannot thrash.
    if age is not None and age < ROTATE_MIN_HOLD_MIN:
        return False
    entry_abs = abs(entry)
    mae = float(row.get("mae") or 0)
    if entry_abs > 0 and mae >= entry_abs * ROTATE_MAE_PCT:
        return True
    mark = row.get("mark_premium")
    if mark is not None and (entry - float(mark)) < 0:
        return True
    return False


def rotate_budget(
    symbol: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Whether another ROTATE_STOP is allowed on this index today.

    Returns ``{"ok": True}`` or ``{"ok": False, "reason": ..., ...}``.
    """
    sym = str(symbol or "").upper()
    if not sym:
        return {"ok": True}
    ist = timezone(timedelta(hours=5, minutes=30))
    when = (now or datetime.now(ist)).astimezone(ist)
    rotates = [
        r for r in list_closed_today(sym, now=when)
        if str(r.get("exit_reason") or "") == "ROTATE_STOP"
    ]
    if len(rotates) >= ROTATE_MAX_PER_SYMBOL_DAY:
        return {
            "ok": False,
            "reason": "rotate_cap",
            "count": len(rotates),
            "max": ROTATE_MAX_PER_SYMBOL_DAY,
        }
    if rotates:
        last = _parse_ist(rotates[0].get("closed_at"))
        if last is not None:
            age_min = (when - last).total_seconds() / 60.0
            if 0 <= age_min < ROTATE_COOLDOWN_MIN:
                return {
                    "ok": False,
                    "reason": "rotate_cooldown",
                    "age_min": round(age_min, 1),
                    "cooldown_min": ROTATE_COOLDOWN_MIN,
                    "last_closed_at": rotates[0].get("closed_at"),
                }
    return {"ok": True, "count": len(rotates)}


def same_side_cooldown_hit(
    symbol: str,
    side: str,
    *,
    now: datetime | None = None,
    cooldown_min: float | None = None,
) -> dict[str, Any] | None:
    """Latest same-side close within the cooldown window, else None."""
    from analytics.go_desk import book_side, sides_same

    want = str(side or "neutral")
    if want not in ("bull", "bear"):
        return None
    window = float(SAME_SIDE_COOLDOWN_MIN if cooldown_min is None else cooldown_min)
    ist = timezone(timedelta(hours=5, minutes=30))
    when = (now or datetime.now(ist)).astimezone(ist)
    for row in list_closed_today(symbol, include_decision=True, now=when):
        # Only directional closes set the side cooldown.
        if str(row.get("mode") or "") != "directional":
            continue
        # ROTATE_STOP freed the slot for an opposite FIRE — do not punish that side
        # with the post-win re-stack cooldown (Bugbot).
        if str(row.get("exit_reason") or "") == "ROTATE_STOP":
            continue
        closed_at = _parse_ist(row.get("closed_at"))
        if closed_at is None:
            continue
        age_min = (when - closed_at).total_seconds() / 60.0
        if age_min < 0 or age_min > window:
            continue
        od = row.get("decision") if isinstance(row.get("decision"), dict) else {}
        closed_side = book_side(
            strategy_key=str(row.get("strategy_key") or od.get("strategy_key") or ""),
            contracts=od.get("contracts") or [],
        )
        if sides_same(closed_side, want):
            return {
                "decision_id": row.get("decision_id"),
                "strategy_key": row.get("strategy_key"),
                "side": closed_side,
                "exit_reason": row.get("exit_reason"),
                "closed_at": row.get("closed_at"),
                "age_min": round(age_min, 1),
                "cooldown_min": window,
            }
    return None


def _ist_today_str() -> str:
    ist = timezone(timedelta(hours=5, minutes=30))
    return datetime.now(ist).date().isoformat()


def _ts_date(ts_raw: str | None) -> str | None:
    if not ts_raw:
        return None
    try:
        return datetime.fromisoformat(str(ts_raw)).date().isoformat()
    except Exception:
        s = str(ts_raw)
        return s[:10] if len(s) >= 10 and s[4] == "-" else None


# A loss that first showed at least this share of the entry premium as open profit was a
# capture failure (a winner given back). One that never got there was a wrong entry.
ROUND_TRIP_MFE_PCT = 0.10


def capture_stats(rows: Any) -> dict[str, Any]:
    """MFE capture on closed positions. Premium points, same sign as ``mark_open``.

    Realised points = ``entry_premium − exit_premium`` (long debit negative, short credit
    positive), the same convention ``mark_open`` uses for ``mfe``. Only closed rows with a
    recorded exit are counted; an open row has no realised exit to compare.

    - ``capture_ratio`` per winner = realised pts / MFE. 1.0 is a perfect exit at the peak.
      Not clamped: a manual exit better than any mark would show above 1.0.
    - ``round_trips``: lost money after an MFE of at least ``ROUND_TRIP_MFE_PCT`` of entry.
    - ``never_green``: lost money with no MFE at all (a wrong entry, not a capture problem).
    - ``avg_given_back_pts``: mean of (MFE − realised) over closed rows with MFE > 0.
    """
    import statistics

    ratios: list[float] = []
    given_back: list[float] = []
    round_trips = never_green = counted = 0
    for r in rows or []:
        try:
            entry = r["entry_premium"]
            exit_px = r["exit_premium"]
            mfe = float(r["mfe"] or 0)
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if entry is None or exit_px is None:
            continue
        entry_f, exit_f = float(entry), float(exit_px)
        realised = entry_f - exit_f
        counted += 1
        if mfe > 0:
            given_back.append(mfe - realised)
            if realised > 0:
                ratios.append(realised / mfe)
        if realised < 0:
            if mfe <= 0:
                never_green += 1
            elif entry_f != 0 and mfe >= abs(entry_f) * ROUND_TRIP_MFE_PCT:
                round_trips += 1
    return {
        "closed_with_exit": counted,
        "winners_with_mfe": len(ratios),
        "median_capture_ratio": round(statistics.median(ratios), 3) if ratios else None,
        "avg_capture_ratio": round(sum(ratios) / len(ratios), 3) if ratios else None,
        "round_trips": round_trips,
        "never_green": never_green,
        "avg_given_back_pts": (
            round(sum(given_back) / len(given_back), 2) if given_back else None
        ),
        "round_trip_mfe_pct": ROUND_TRIP_MFE_PCT,
    }


def stale_settlement_stats(rows: Any) -> dict[str, Any]:
    """Closed P&L split by whether the exit was priced live or off an old stored mark.

    A settlement that fell back to a mark more than ``STALE_MARK_MIN`` behind the close is
    not a live exit (4-Dec Bank Nifty settled on a 09:21 mark at 15:40). Its P&L stays in
    the book but is reported apart, with ``net_pnl_ex_stale_inr`` as the live-priced figure.
    Rows with no recorded flag (older than the column) count as live: the flag was never
    measured for them, so this is a floor, not a clean bill.
    """
    net_all = net_stale = 0.0
    stale_n = counted = 0
    for r in rows or []:
        try:
            net = r["net_pnl_inr"]
            flag = r["stale_mark_min"]
        except (KeyError, IndexError, TypeError):
            continue
        if net is None:
            continue
        counted += 1
        net_all += float(net)
        if flag is not None:
            stale_n += 1
            net_stale += float(net)
    return {
        "stale_settled": stale_n,
        "stale_settled_net_inr": round(net_stale, 2) if counted else None,
        "net_pnl_ex_stale_inr": round(net_all - net_stale, 2) if counted else None,
        "stale_mark_threshold_min": STALE_MARK_MIN,
    }


# --- playbook health (plan 2.2): a playbook that keeps losing is de-sized, visibly ------------
# Prod, 30 Nov to 4 Dec: n per playbook ranged from 2 to 36, so a verdict below
# ``PLAYBOOK_HEALTH_MIN_N`` closed trades is noise and is never acted on.
PLAYBOOK_HEALTH_WINDOW_DAYS = 14
PLAYBOOK_HEALTH_MIN_N = 20
PLAYBOOK_HEALTH_MAX_WIN_RATE = 0.40
# Exits that say nothing about the playbook: the row was voided, not traded.
_HEALTH_EXCLUDED_EXITS = frozenset({"VOID_CROSS_DAY"})


def playbook_health_from_rows(
    rows: Any,
    *,
    min_n: int = PLAYBOOK_HEALTH_MIN_N,
    max_win_rate: float = PLAYBOOK_HEALTH_MAX_WIN_RATE,
    window_days: int = PLAYBOOK_HEALTH_WINDOW_DAYS,
) -> dict[str, dict[str, Any]]:
    """Per ``mode|strategy_key`` verdict from closed rows (``net_pnl_inr`` in rupees).

    ``suspend`` needs ALL of: at least ``min_n`` closed trades, net P&L below zero, and a
    win rate below ``max_win_rate``. Settlements priced off a stale mark and voided rows are
    excluded: neither measures the playbook. Everything else is ``ok`` or ``thin_sample``.
    """
    book: dict[str, list[float]] = {}
    for r in rows or []:
        try:
            net = r["net_pnl_inr"]
            if net is None or r["stale_mark_min"] is not None:
                continue
            if str(r["exit_reason"] or "") in _HEALTH_EXCLUDED_EXITS:
                continue
            key = f"{r['mode']}|{r['strategy_key']}"
        except (KeyError, IndexError, TypeError):
            continue
        book.setdefault(key, []).append(float(net))
    out: dict[str, dict[str, Any]] = {}
    for key, nets in book.items():
        n = len(nets)
        wins = sum(1 for x in nets if x > 0)
        win_rate = wins / n
        net_total = sum(nets)
        if n < min_n:
            verdict = "thin_sample"
        elif net_total < 0 and win_rate < max_win_rate:
            verdict = "suspend"
        else:
            verdict = "ok"
        out[key] = {
            "verdict": verdict,
            "n": n,
            "wins": wins,
            "win_rate": round(win_rate, 3),
            "net_pnl_inr": round(net_total, 2),
            "min_n": min_n,
            "max_win_rate": max_win_rate,
            "window_days": int(window_days),
        }
    return out


def playbook_health(
    *,
    now: datetime | None = None,
    window_days: int = PLAYBOOK_HEALTH_WINDOW_DAYS,
) -> dict[str, dict[str, Any]]:
    """Rolling-window playbook verdicts from the ledger. Empty dict when nothing closed."""
    _ensure_schema_once()
    ist = timezone(timedelta(hours=5, minutes=30))
    when = (now or datetime.now(ist)).astimezone(ist)
    cutoff = (when - timedelta(days=int(window_days))).date().isoformat()
    conn = _conn()
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT mode, strategy_key, net_pnl_inr, exit_reason, stale_mark_min
            FROM go_open
            WHERE status != 'OPEN' AND net_pnl_inr IS NOT NULL
              AND closed_at IS NOT NULL AND closed_at >= ?
            """,
            (cutoff,),
        ).fetchall()
    finally:
        conn.close()
    return playbook_health_from_rows(rows, window_days=int(window_days))


def summarize(symbol: str | None = None, limit: int = 200) -> dict[str, Any]:
    """Descriptive counts for Scorecard / Efficiency tab."""
    _ensure_schema_once()
    session_day = _ist_today_str()
    conn = _conn()
    conn.row_factory = sqlite3.Row
    try:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM go_events WHERE symbol = ? ORDER BY ts DESC LIMIT ?",
                (symbol.upper(), limit),
            ).fetchall()
            # Prefer today's events even if they fall outside the recent LIMIT window
            session_event_rows = conn.execute(
                """
                SELECT * FROM go_events
                WHERE symbol = ? AND ts >= ? AND ts < ?
                ORDER BY ts DESC
                """,
                (symbol.upper(), session_day, f"{session_day}\uffff"),
            ).fetchall()
            open_rows = conn.execute(
                """
                SELECT mfe, mae, trail_armed, status,
                       gross_pnl_inr, net_pnl_inr, brokerage_cost, slippage_cost,
                       mode, strategy_key, closed_at, opened_at,
                       entry_premium, mark_premium, exit_premium, stale_mark_min, lot_size
                FROM go_open WHERE symbol = ?
                """,
                (symbol.upper(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM go_events ORDER BY ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
            session_event_rows = conn.execute(
                """
                SELECT * FROM go_events
                WHERE ts >= ? AND ts < ?
                ORDER BY ts DESC
                """,
                (session_day, f"{session_day}\uffff"),
            ).fetchall()
            open_rows = conn.execute(
                """
                SELECT mfe, mae, trail_armed, status,
                       gross_pnl_inr, net_pnl_inr, brokerage_cost, slippage_cost,
                       mode, strategy_key, closed_at, opened_at,
                       entry_premium, mark_premium, exit_premium, stale_mark_min, lot_size
                FROM go_open
                """
            ).fetchall()
    finally:
        conn.close()

    counts = {"EMIT": 0, "STAGE": 0, "SKIP": 0}
    by_state = {"FIRE": 0, "SCOUT": 0, "HOLD": 0}
    for r in rows:
        et = r["event_type"]
        if et in counts:
            counts[et] += 1
        if et == "EMIT":
            st = r["state"]
            if st in by_state:
                by_state[st] += 1

    staged = counts["STAGE"]
    skipped = counts["SKIP"]
    emitted_fire = by_state["FIRE"]
    mfes = [float(r["mfe"] or 0) for r in open_rows if r["status"] in ("OPEN", "TRAIL_STOP", "CLOSED")]
    maes = [float(r["mae"] or 0) for r in open_rows if r["status"] in ("OPEN", "TRAIL_STOP", "CLOSED")]
    avg_mfe = round(sum(mfes) / len(mfes), 2) if mfes else None
    avg_mae = round(sum(maes) / len(maes), 2) if maes else None
    edge = round(avg_mfe / avg_mae, 2) if avg_mfe is not None and avg_mae and avg_mae > 0 else None

    closed = [
        r for r in open_rows
        if r["status"] in ("CLOSED", "TRAIL_STOP") and r["net_pnl_inr"] is not None
    ]
    nets = [float(r["net_pnl_inr"]) for r in closed]
    grosses = [float(r["gross_pnl_inr"] or 0) for r in closed]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n < 0]
    sum_wins = sum(wins)
    sum_losses_abs = abs(sum(losses))
    pnl = {
        "closed_count": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": sum(1 for n in nets if n == 0),
        "win_rate": round(len(wins) / len(nets), 3) if nets else None,
        "gross_pnl_inr": round(sum(grosses), 2) if closed else None,
        "net_pnl_inr": round(sum(nets), 2) if closed else None,
        "avg_net_pnl_inr": round(sum(nets) / len(nets), 2) if nets else None,
        "profit_factor": (
            round(sum_wins / sum_losses_abs, 2)
            if sum_losses_abs > 0
            else (None if not wins else None)
        ),
        "brokerage_cost_sum": round(
            sum(float(r["brokerage_cost"] or 0) for r in closed), 2
        ) if closed else None,
        "slippage_cost_sum": round(
            sum(float(r["slippage_cost"] or 0) for r in closed), 2
        ) if closed else None,
        **stale_settlement_stats(closed),
        "cost_model": {
            "brokerage_per_order_inr": DEFAULT_BROKERAGE_PER_ORDER_INR,
            "slippage_pts_per_leg": DEFAULT_SLIPPAGE_PTS_PER_LEG,
            "note": "₹20×2 orders + 0.5pt×legs×lot round-trip · VERIFY vs broker",
        },
    }
    if sum_wins > 0 and sum_losses_abs == 0:
        pnl["profit_factor"] = None  # undefined when no losses
    elif sum_wins == 0 and sum_losses_abs > 0:
        pnl["profit_factor"] = 0.0

    # Today's IST session slice (paper FIRE efficiency study)
    sess_counts = {"EMIT": 0, "STAGE": 0, "SKIP": 0}
    sess_fire = 0
    sess_scout = 0
    for r in session_event_rows:
        et = r["event_type"]
        if et in sess_counts:
            sess_counts[et] += 1
        if et == "EMIT":
            if r["state"] == "FIRE":
                sess_fire += 1
            elif r["state"] == "SCOUT":
                sess_scout += 1
    sess_closed = [
        r for r in open_rows
        if r["status"] in ("CLOSED", "TRAIL_STOP")
        and r["net_pnl_inr"] is not None
        and (
            _ts_date(r["closed_at"]) == session_day
            or _ts_date(r["opened_at"]) == session_day
        )
    ]
    sess_nets = [float(r["net_pnl_inr"]) for r in sess_closed]
    sess_wins = [n for n in sess_nets if n > 0]
    sess_losses = [n for n in sess_nets if n < 0]
    sess_sum_wins = sum(sess_wins)
    sess_sum_loss_abs = abs(sum(sess_losses))
    sess_open = [r for r in open_rows if r["status"] == "OPEN"]
    sess_open_today = [r for r in sess_open if _ts_date(r["opened_at"]) == session_day]
    unrealized = []
    for r in sess_open:
        lot = int(r["lot_size"] or 0)
        u = unrealized_pnl_inr(r["entry_premium"], r["mark_premium"], lot)
        if u is not None:
            unrealized.append(u)
    sess_mfes = [
        float(r["mfe"] or 0) for r in open_rows
        if r["status"] in ("OPEN", "TRAIL_STOP", "CLOSED")
        and _ts_date(r["opened_at"]) == session_day
    ]
    sess_maes = [
        float(r["mae"] or 0) for r in open_rows
        if r["status"] in ("OPEN", "TRAIL_STOP", "CLOSED")
        and _ts_date(r["opened_at"]) == session_day
    ]
    sess_avg_mfe = round(sum(sess_mfes) / len(sess_mfes), 2) if sess_mfes else None
    sess_avg_mae = round(sum(sess_maes) / len(sess_maes), 2) if sess_maes else None
    sess_edge = (
        round(sess_avg_mfe / sess_avg_mae, 2)
        if sess_avg_mfe is not None and sess_avg_mae and sess_avg_mae > 0
        else None
    )
    sess_net = round(sum(sess_nets), 2) if sess_closed else None
    sess_wr = round(len(sess_wins) / len(sess_nets), 3) if sess_nets else None
    sess_pf = None
    if sess_sum_loss_abs > 0:
        sess_pf = round(sess_sum_wins / sess_sum_loss_abs, 2)
    elif sess_wins and not sess_losses:
        sess_pf = None
    elif sess_losses and not sess_wins:
        sess_pf = 0.0
    if len(sess_nets) < 3:
        sess_verdict = "thin_sample"
        sess_line = "Need ≥3 closed paper GOs today for a session edge read."
    elif sess_net is not None and sess_net > 0 and (sess_wr or 0) >= 0.5:
        sess_verdict = "paper_edge_positive"
        sess_line = "Today's closed paper book is net-positive after costs — descriptive only."
    elif sess_net is not None and sess_net < 0:
        sess_verdict = "paper_edge_negative"
        sess_line = "Today's closed paper book is net-negative after costs — review templates / skips."
    else:
        sess_verdict = "mixed"
        sess_line = "Today's closed paper book is mixed — no clear edge signal yet."
    session = {
        "date": session_day,
        "counts": sess_counts,
        "emit_fire": sess_fire,
        "emit_scout": sess_scout,
        # Cap at 1.0 — EMIT fingerprint dedupe can make STAGE > FIRE emits
        "stage_rate_vs_fire_emit": (
            round(min(1.0, sess_counts["STAGE"] / sess_fire), 3) if sess_fire else None
        ),
        "skip_rate_vs_fire_emit": (
            round(min(1.0, sess_counts["SKIP"] / sess_fire), 3) if sess_fire else None
        ),
        "open_positions": len(sess_open),
        "open_opened_today": len(sess_open_today),
        "unrealized_pnl_inr": round(sum(unrealized), 2) if unrealized else None,
        "avg_mfe": sess_avg_mfe,
        "avg_mae": sess_avg_mae,
        "edge_ratio": sess_edge,
        "pnl": {
            "closed_count": len(sess_closed),
            "wins": len(sess_wins),
            "losses": len(sess_losses),
            "win_rate": sess_wr,
            "net_pnl_inr": sess_net,
            "gross_pnl_inr": (
                round(sum(float(r["gross_pnl_inr"] or 0) for r in sess_closed), 2)
                if sess_closed else None
            ),
            "profit_factor": sess_pf,
            **stale_settlement_stats(sess_closed),
        },
        "verdict": sess_verdict,
        "line": sess_line,
        "capture": capture_stats(sess_closed),
    }

    # H3 / H5 slices: by mode × state, hour-of-day, DOW, lunch cohort
    by_mode: dict[str, dict[str, int]] = {}
    by_strategy: dict[str, int] = {}
    by_hour: dict[str, dict[str, int]] = {}
    by_dow: dict[str, dict[str, int]] = {}
    lunch_emits = 0
    lunch_stages = 0
    emit_stage_pairs: list[float] = []
    emit_ts: dict[str, str] = {}
    stage_ts: dict[str, str] = {}
    trail_armed_n = sum(1 for r in open_rows if int(r["trail_armed"] or 0))
    complete_evidence = 0
    emit_with_json = 0
    _dow_names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

    def _bucket_ts(ts_raw: str) -> tuple[str | None, str | None]:
        try:
            from datetime import datetime as _dt
            t = _dt.fromisoformat(str(ts_raw))
            return f"{t.hour:02d}", _dow_names[t.weekday()]
        except Exception:
            try:
                hour = str(ts_raw).split("T")[1][:2]
                return hour, None
            except Exception:
                return None, None

    for r in rows:
        mode = r["mode"] or "unknown"
        st = r["state"] or "HOLD"
        by_mode.setdefault(mode, {"EMIT": 0, "STAGE": 0, "SKIP": 0, "FIRE": 0, "SCOUT": 0, "HOLD": 0})
        et = r["event_type"]
        if et in by_mode[mode]:
            by_mode[mode][et] += 1
        if et == "EMIT" and st in by_mode[mode]:
            by_mode[mode][st] += 1
        sk = r["strategy_key"] or "—"
        hour_key, dow_key = _bucket_ts(r["ts"])
        if hour_key:
            by_hour.setdefault(hour_key, {"EMIT": 0, "STAGE": 0, "SKIP": 0, "FIRE": 0})
            if et in by_hour[hour_key]:
                by_hour[hour_key][et] += 1
            if et == "EMIT" and st == "FIRE":
                by_hour[hour_key]["FIRE"] += 1
        if dow_key:
            by_dow.setdefault(dow_key, {"EMIT": 0, "STAGE": 0, "SKIP": 0, "FIRE": 0})
            if et in by_dow[dow_key]:
                by_dow[dow_key][et] += 1
            if et == "EMIT" and st == "FIRE":
                by_dow[dow_key]["FIRE"] += 1
        if et == "EMIT":
            by_strategy[sk] = by_strategy.get(sk, 0) + 1
            emit_ts[r["decision_id"]] = r["ts"]
            try:
                from analytics.go_desk import evidence_pack_complete

                dj = json.loads(r["decision_json"] or "{}")
                emit_with_json += 1
                ev = dj.get("evidence") or []
                # Count packs that actually pass the FIRE evidence gate, not
                # rows that merely contain a ``pass`` key (Bugbot 02-Dec).
                if evidence_pack_complete(ev, strategy_key=sk):
                    complete_evidence += 1
                soft = dj.get("soft_flags") or []
                if "lunch_chop" in soft:
                    lunch_emits += 1
            except Exception:
                pass
        if et == "STAGE":
            stage_ts[r["decision_id"]] = r["ts"]
            try:
                dj = json.loads(r["decision_json"] or "{}")
                if "lunch_chop" in (dj.get("soft_flags") or []):
                    lunch_stages += 1
            except Exception:
                pass

    for did, sts in stage_ts.items():
        ets = emit_ts.get(did)
        if not ets:
            continue
        try:
            # naive seconds from ISO without full parse deps
            from datetime import datetime as _dt
            t0 = _dt.fromisoformat(ets)
            t1 = _dt.fromisoformat(sts)
            emit_stage_pairs.append(max(0.0, (t1 - t0).total_seconds()))
        except Exception:
            pass

    emit_stage_pairs.sort()
    median_emit_to_stage = None
    if emit_stage_pairs:
        mid = len(emit_stage_pairs) // 2
        if len(emit_stage_pairs) % 2:
            median_emit_to_stage = round(emit_stage_pairs[mid], 1)
        else:
            median_emit_to_stage = round(
                (emit_stage_pairs[mid - 1] + emit_stage_pairs[mid]) / 2.0, 1
            )

    return {
        "events": len(rows),
        "counts": counts,
        "emit_by_state": by_state,
        "stage_rate_vs_fire_emit": (
            round(staged / emitted_fire, 3) if emitted_fire else None
        ),
        "skip_rate_vs_fire_emit": (
            round(skipped / emitted_fire, 3) if emitted_fire else None
        ),
        "open_positions": sum(1 for r in open_rows if r["status"] == "OPEN"),
        "avg_mfe": avg_mfe,
        "avg_mae": avg_mae,
        "edge_ratio": edge,
        "capture": capture_stats(closed),
        "pnl": pnl,
        "session": session,
        "by_mode": by_mode,
        "by_strategy_key": dict(sorted(by_strategy.items(), key=lambda x: -x[1])[:20]),
        "by_hour_emit": {h: v.get("EMIT", 0) for h, v in sorted(by_hour.items())},
        "by_hour": dict(sorted(by_hour.items())),
        "by_dow": {d: by_dow[d] for d in _dow_names if d in by_dow},
        "lunch_emit_count": lunch_emits,
        "lunch_stage_count": lunch_stages,
        "process": {
            "median_emit_to_stage_sec": median_emit_to_stage,
            "trail_armed_open": trail_armed_n,
            "evidence_complete_pct": (
                round(100.0 * complete_evidence / emit_with_json, 1)
                if emit_with_json else None
            ),
        },
        "recent": [
            {
                "event_id": r["event_id"],
                "decision_id": r["decision_id"],
                "symbol": r["symbol"],
                "mode": r["mode"],
                "state": r["state"],
                "score": r["score"],
                "strategy_key": r["strategy_key"],
                "event_type": r["event_type"],
                "trade_id": r["trade_id"],
                "ts": r["ts"],
            }
            for r in rows[:50]
        ],
    }

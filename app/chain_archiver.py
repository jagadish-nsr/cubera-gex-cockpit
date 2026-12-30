"""5-Minute Full-Chain Archiver for session replay and offline study.

Captures a full ``DashboardData`` bundle (multi-expiry ``contracts`` DataFrame,
``levels``, ``view``, ``oi_volume``, ``oi_strikes``, ``india_vix``, ``usdinr``,
``news``, ``sectors``, ``day_ohlc``) plus a snapshot of the live WS spot/futures/option
stores once per 5-minute IST bucket during the active chain-ingest session.

Zero extra Dhan API calls: hooks directly into ``app.live_fetcher`` on publish.
Stored as one SQLite WAL file per IST session date under
``data/journal/chain_archive/<YYYY-MM-DD>.db`` with ``zlib``-compressed payloads.
"""

from __future__ import annotations

import logging
import os
import pickle
import sqlite3
import threading
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_DIR = ROOT / "data" / "journal" / "chain_archive"

_WRITE_LOCK = threading.RLock()
_RECORDED_SLOTS: set[tuple[str, str, str, str, str]] = set()
_SYNTHETIC_MARKERS = ("demo", "synthetic", "mock", "test")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chain_snapshots (
    symbol          TEXT NOT NULL,
    window          TEXT NOT NULL,
    session_date    TEXT NOT NULL,
    slot_hhmm       TEXT NOT NULL,
    slot_epoch      INTEGER NOT NULL,
    fetched_at_utc  TEXT NOT NULL,
    spot            REAL,
    chain_spot      REAL,
    fut_px          REAL,
    vix             REAL,
    call_wall       REAL,
    put_wall        REAL,
    gamma_flip      REAL,
    magnet          REAL,
    max_pain        REAL,
    net_gex         REAL,
    net_dex         REAL,
    pcr_oi          REAL,
    regime          TEXT,
    n_contracts     INTEGER NOT NULL DEFAULT 0,
    source          TEXT,
    bundle_zlib     BLOB NOT NULL,
    created_at_utc  TEXT NOT NULL,
    PRIMARY KEY (symbol, window, session_date, slot_hhmm)
);
CREATE INDEX IF NOT EXISTS idx_chain_arch_sym_slot
    ON chain_snapshots (symbol, window, session_date, slot_epoch);
"""


def _default_archive_dir() -> Path:
    data_dir = os.environ.get("CUBERA_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir) / "journal" / "chain_archive"
    return ARCHIVE_DIR


def archive_db_path(session_date: str, directory: Path | None = None) -> Path:
    base = Path(directory) if directory is not None else _default_archive_dir()
    return base / f"{session_date}.db"


def reset_cache() -> None:
    """Clear the in-memory deduplication cache (for unit tests)."""
    with _WRITE_LOCK:
        _RECORDED_SLOTS.clear()


_WINDOW_ALIASES = {
    "weekly": "current_week",
}


def _normalize_window(window: str | None) -> str:
    w = str(window or "default").strip().lower()
    w = _WINDOW_ALIASES.get(w, w)
    return w or "default"


def _to_ist(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.now(IST)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def slot_key_for(dt: datetime | None = None) -> tuple[str, str, int]:
    """Return ``(session_date, slot_hhmm, slot_epoch)`` floored to a 5-min IST boundary."""
    ist = _to_ist(dt)
    slot_min = (ist.minute // 5) * 5
    slot_ist = ist.replace(minute=slot_min, second=0, microsecond=0)
    return slot_ist.strftime("%Y-%m-%d"), slot_ist.strftime("%H:%M"), int(slot_ist.timestamp())


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _capture_ticker_context(symbol: str) -> dict[str, Any]:
    """Best-effort, non-blocking copy of in-memory WS spot/fut/option quotes."""
    sym = symbol.upper()
    ctx: dict[str, Any] = {"spot_quote": None, "spot_store": None, "option_quotes": {}}
    try:
        import app.spot_ticker as st

        with st._LOCK:
            rec = st._STORE.get(sym)
            if isinstance(rec, dict):
                ctx["spot_store"] = {
                    "ohlc": dict(rec["ohlc"]) if isinstance(rec.get("ohlc"), dict) else None,
                    "fut": dict(rec["fut"]) if isinstance(rec.get("fut"), dict) else None,
                    "at": rec.get("at"),
                    "ws_at": rec.get("ws_at"),
                    "source": rec.get("source"),
                }
                if isinstance(rec.get("quote"), dict):
                    ctx["spot_quote"] = dict(rec["quote"])
        with st._STORE_OPTIONS_LOCK:
            opts: dict[str, dict[str, Any]] = {}
            for (o_sym, strike, side), val in st._STORE_OPTIONS.items():
                if o_sym == sym and isinstance(val, dict):
                    opts[f"{strike}:{side}"] = dict(val)
            ctx["option_quotes"] = opts
    except Exception:
        pass
    return ctx


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, check_same_thread=False)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(_SCHEMA)
    conn.row_factory = sqlite3.Row
    return conn


def _is_archivable(data: Any, slot_ist: datetime, *, force: bool) -> bool:
    if data is None:
        return False
    if bool(getattr(data, "is_degraded", False)):
        return False
    src = str(getattr(data, "source", "") or "").lower()
    if any(k in src for k in _SYNTHETIC_MARKERS):
        return False
    lv = getattr(data, "levels", None)
    if lv is None or (_safe_float(getattr(lv, "spot", None)) or 0.0) <= 0:
        return False
    if force:
        return True
    try:
        import config

        if config.chain_spot_is_placeholder(getattr(data, "symbol", None), float(lv.spot)):
            return False
        if not config.is_chain_ingest_open(slot_ist):
            return False
    except Exception as exc:
        log.warning("chain_archiver gate check failed — refusing archive: %s", exc, exc_info=True)
        return False
    return True


def maybe_archive_5m_snapshot(
    symbol: str,
    window: str | None,
    data: Any,
    *,
    slot_dt: datetime | None = None,
    directory: Path | None = None,
    force: bool = False,
) -> bool:
    """Archive ``data`` once per 5-minute IST bucket. Returns True if a new slot was written."""
    sym = (symbol or getattr(data, "symbol", "") or "").upper().strip()
    if not sym:
        return False
    win_key = _normalize_window(window or getattr(data, "window", None))
    ref_dt = slot_dt if slot_dt is not None else getattr(data, "fetched_at", None)
    slot_ist = _to_ist(ref_dt)
    if not _is_archivable(data, slot_ist, force=force):
        return False

    session_date, slot_hhmm, slot_epoch = slot_key_for(slot_ist)
    base_dir = Path(directory) if directory is not None else _default_archive_dir()
    cache_key = (str(base_dir), sym, win_key, session_date, slot_hhmm)

    with _WRITE_LOCK:
        if cache_key in _RECORDED_SLOTS:
            return False

        db_path = archive_db_path(session_date, base_dir)
        ticker_ctx = _capture_ticker_context(sym)
        payload = {
            "data": data,
            "symbol": sym,
            "window": win_key,
            "session_date": session_date,
            "slot_hhmm": slot_hhmm,
            "slot_epoch": slot_epoch,
            **ticker_ctx,
        }
        blob = zlib.compress(pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL), level=6)

        lv = data.levels
        view = getattr(data, "view", None)
        vix_obj = getattr(data, "india_vix", None)
        vix_val = _safe_float(vix_obj.get("last") if isinstance(vix_obj, dict) else None)
        if vix_val is None and isinstance(ticker_ctx.get("spot_quote"), dict):
            vix_val = _safe_float(ticker_ctx["spot_quote"].get("vix"))
        fut_px = None
        if isinstance(ticker_ctx.get("spot_quote"), dict):
            fut_px = _safe_float(ticker_ctx["spot_quote"].get("fut_px"))

        fetched = getattr(data, "fetched_at", None) or datetime.now(timezone.utc)
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        fetched_utc_iso = fetched.astimezone(timezone.utc).isoformat()
        now_utc_iso = datetime.now(timezone.utc).isoformat()

        conn = _connect(db_path)
        try:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO chain_snapshots (
                    symbol, window, session_date, slot_hhmm, slot_epoch, fetched_at_utc,
                    spot, chain_spot, fut_px, vix,
                    call_wall, put_wall, gamma_flip, magnet, max_pain,
                    net_gex, net_dex, pcr_oi, regime, n_contracts, source,
                    bundle_zlib, created_at_utc
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sym,
                    win_key,
                    session_date,
                    slot_hhmm,
                    slot_epoch,
                    fetched_utc_iso,
                    _safe_float(getattr(lv, "spot", None)),
                    _safe_float(getattr(data, "chain_spot", None)) or _safe_float(getattr(lv, "spot", None)),
                    fut_px,
                    vix_val,
                    _safe_float(getattr(lv, "call_wall", None)),
                    _safe_float(getattr(lv, "put_wall", None)),
                    _safe_float(getattr(lv, "flip", None)),
                    _safe_float(getattr(lv, "magnet", None)),
                    _safe_float(getattr(lv, "max_pain", None)),
                    _safe_float(getattr(lv, "total_net_gex", None)),
                    _safe_float(getattr(lv, "total_net_dex", None)),
                    _safe_float(getattr(lv, "pcr_oi", None)),
                    str(getattr(view, "regime", "") or getattr(lv, "regime", "") or ""),
                    int(getattr(data, "n_contracts", 0) or 0),
                    str(getattr(data, "source", "") or ""),
                    sqlite3.Binary(blob),
                    now_utc_iso,
                ),
            )
            conn.commit()
            _RECORDED_SLOTS.add(cache_key)
            wrote = cur.rowcount > 0
        finally:
            conn.close()

    if wrote:
        try:
            from app.obs import event

            event(
                "chain_archive.saved",
                workflow="chain_archive",
                symbol=sym,
                window=win_key,
                session_date=session_date,
                slot_hhmm=slot_hhmm,
                n_contracts=int(getattr(data, "n_contracts", 0) or 0),
                bytes=len(blob),
            )
        except Exception:
            pass
    return wrote


def list_archived_dates(directory: Path | None = None) -> list[str]:
    base_dir = Path(directory) if directory is not None else _default_archive_dir()
    if not base_dir.is_dir():
        return []
    out: list[str] = []
    for p in sorted(base_dir.glob("*.db")):
        stem = p.stem
        if len(stem) == 10 and stem[4] == "-" and stem[7] == "-":
            out.append(stem)
    return out


def list_archived_slots(
    session_date: str,
    symbol: str | None = None,
    window: str | None = None,
    directory: Path | None = None,
) -> list[dict[str, Any]]:
    db_path = archive_db_path(session_date, directory)
    if not db_path.is_file():
        return []
    where = ["session_date = ?"]
    params: list[Any] = [session_date]
    if symbol:
        where.append("symbol = ?")
        params.append(symbol.upper().strip())
    if window:
        where.append("window = ?")
        params.append(_normalize_window(window))
    sql = (
        "SELECT symbol, window, session_date, slot_hhmm, slot_epoch, fetched_at_utc, "
        "spot, chain_spot, fut_px, vix, call_wall, put_wall, gamma_flip, magnet, "
        "max_pain, net_gex, net_dex, pcr_oi, regime, n_contracts, source "
        f"FROM chain_snapshots WHERE {' AND '.join(where)} ORDER BY slot_epoch ASC, symbol ASC"
    )
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _decode_row(row: sqlite3.Row) -> dict[str, Any]:
    payload = pickle.loads(zlib.decompress(bytes(row["bundle_zlib"])))
    meta = {k: row[k] for k in row.keys() if k != "bundle_zlib"}
    payload["meta"] = meta
    return payload


def load_archived_slot(
    session_date: str,
    symbol: str,
    slot_hhmm: str,
    window: str | None = None,
    directory: Path | None = None,
) -> dict[str, Any] | None:
    db_path = archive_db_path(session_date, directory)
    if not db_path.is_file():
        return None
    sym = symbol.upper().strip()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        if window:
            row = conn.execute(
                "SELECT * FROM chain_snapshots WHERE symbol = ? AND window = ? AND session_date = ? AND slot_hhmm = ?",
                (sym, _normalize_window(window), session_date, slot_hhmm),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM chain_snapshots WHERE symbol = ? AND session_date = ? AND slot_hhmm = ? "
                "ORDER BY created_at_utc DESC LIMIT 1",
                (sym, session_date, slot_hhmm),
            ).fetchone()
        return _decode_row(row) if row is not None else None
    finally:
        conn.close()


def load_archived_slot_at_or_before(
    session_date: str,
    symbol: str,
    hhmm: str,
    window: str | None = None,
    directory: Path | None = None,
) -> dict[str, Any] | None:
    """Return the latest 5m archive snapshot at or before ``hhmm`` (``HH:MM`` IST)."""
    db_path = archive_db_path(session_date, directory)
    if not db_path.is_file():
        return None
    sym = symbol.upper().strip()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        if window:
            row = conn.execute(
                "SELECT * FROM chain_snapshots "
                "WHERE symbol = ? AND window = ? AND session_date = ? AND slot_hhmm <= ? "
                "ORDER BY slot_hhmm DESC LIMIT 1",
                (sym, _normalize_window(window), session_date, hhmm),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM chain_snapshots "
                "WHERE symbol = ? AND session_date = ? AND slot_hhmm <= ? "
                "ORDER BY slot_hhmm DESC, created_at_utc DESC LIMIT 1",
                (sym, session_date, hhmm),
            ).fetchone()
        return _decode_row(row) if row is not None else None
    finally:
        conn.close()

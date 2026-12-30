"""Background live-snapshot fetcher — one ingest loop per (symbol, window).

Keeps the slow (~12s multi-expiry) Dhan pull OFF every UI / HTTP / WebSocket
thread. Consumers only call ``latest()`` (in-memory read) or ``force()``
(non-blocking wake). The loop is the only place ``load_dashboard(use_demo=False)``
runs during market hours.

A daemon thread per key fetches on the wall-clock grid (pre-fetched by ``lead``
seconds so the snapshot is ready AT the boundary) and publishes to a
process-global store. Successful pulls are also written to
``data/journal/latest_snap_{SYMBOL}.pkl`` and LKGS (via ``load_dashboard``).
"""

from __future__ import annotations

import logging
from pathlib import Path
import threading
import time
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

from app.obs import bind, book_fields, event, new_trace_id

DEFAULT_INTERVAL_S = 60
DEFAULT_LEAD_S = 15.0

# Stable slot order — exact symbols only; never substring-match index names.
_CHAIN_PHASE_SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX")


def chain_fetch_phase_offset_s(symbol: str, interval_s: int) -> float:
    """Seconds to shift this symbol's fetch grid so index pulls don't burst the Dhan gate."""
    import config

    sym = (symbol or "").upper().strip()
    try:
        idx = config.get_index(sym)
    except ValueError:
        return 0.0
    if idx.symbol not in _CHAIN_PHASE_SYMBOLS:
        return 0.0
    slot = _CHAIN_PHASE_SYMBOLS.index(idx.symbol)
    interval = max(1, int(interval_s))
    return float(slot * interval / len(_CHAIN_PHASE_SYMBOLS))


def _grid_boundary(now: float, interval: int, phase: float) -> float:
    """Largest phase-aligned tick at or before ``now``."""
    return int((now - phase) // interval) * interval + phase


_SNAP_DIR = Path("data") / "journal"

_STORE: dict = {}          # key -> {"data", "as_of", "fetched", "err", "window"}
_SPOT_HELD: dict[str, tuple[float, float]] = {}  # symbol -> (spot, since_epoch)
_THREADS: dict = {}     # key -> Thread
_CFG: dict = {}         # key -> config dict
_FORCE: dict = {}       # key -> Event
_LOCK = threading.RLock()


def _key(symbol: str, window: str | None = None):
    """Store key. Bare symbol keeps Streamlit ``latest("NIFTY")`` working."""
    sym = (symbol or "").upper().strip()
    if window:
        return (sym, str(window))
    return sym


def _fetched_epoch(fetched) -> float | None:
    """Normalize store ``fetched`` (datetime or epoch float) to unix seconds."""
    if fetched is None:
        return None
    if hasattr(fetched, "timestamp"):
        try:
            return float(fetched.timestamp())
        except Exception:
            return None
    try:
        val = float(fetched)
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def _copy_store_rec(rec: dict | None) -> dict | None:
    """Shallow-copy a store wrapper so callers cannot mutate the published slot.

    ``data`` remains the published DashboardData reference — HTTP/WS paths that
    mutate must still ``_clone_dash_for_read`` before overlay/refresh.
    """
    if not isinstance(rec, dict):
        return None
    return dict(rec)


def latest_any_window(symbol: str):
    """Freshest in-memory snap for ``symbol`` across bare and windowed keys."""
    sym = (symbol or "").upper().strip()
    best = None
    best_ts: float | None = None
    with _LOCK:
        items = list(_STORE.items())
    for key, rec in items:
        if key == sym or (isinstance(key, tuple) and len(key) >= 1 and key[0] == sym):
            if not isinstance(rec, dict) or rec.get("data") is None:
                continue
            ts = _fetched_epoch(rec.get("fetched"))
            if best is None or (ts is not None and (best_ts is None or ts > best_ts)):
                best = rec
                best_ts = ts
    return _copy_store_rec(best)


_WINDOW_ALIASES = {
    "weekly": "current_week",
}


def latest(symbol: str, window: str | None = None):
    """The most recently published snapshot dict for ``symbol`` (or None). Never blocks.

    With ``window`` set, looks up that key first, then falls back to canonical
    window aliases (e.g. ``"weekly" -> "current_week"``) so routes requesting
    ``"weekly"`` hit ``adopt_disk_snap`` / publisher entries stored under
    ``"current_week"``. With ``window=None``, returns the freshest snap across
    the bare symbol and any ``(symbol, window)`` keys.

    Returns a shallow copy of the store wrapper under ``_LOCK`` so concurrent
    publish cannot tear the dict; callers that mutate ``data`` must still clone.
    """
    with _LOCK:
        if window:
            hit = _STORE.get(_key(symbol, window))
            if hit is not None:
                return _copy_store_rec(hit)
            alias = _WINDOW_ALIASES.get(str(window).strip().lower())
            if alias:
                return _copy_store_rec(_STORE.get(_key(symbol, alias)))
            return None
    return latest_any_window(symbol)


def _event(key) -> threading.Event:
    with _LOCK:
        ev = _FORCE.get(key)
        if ev is None:
            ev = _FORCE[key] = threading.Event()
        return ev


def force(symbol: str, window: str | None = None) -> None:
    """Ask the background thread to pull NOW. Returns immediately — no fetch here."""
    if window:
        _event(_key(symbol, window)).set()
        return
    keys = [_key(symbol)]
    with _LOCK:
        keys.extend(
            k for k in _FORCE
            if isinstance(k, tuple) and k[0] == (symbol or "").upper().strip()
        )
    for k in keys:
        _event(k).set()


def drop_symbol(symbol: str) -> int:
    """Remove in-memory snaps for ``symbol`` (all windows). Returns how many keys dropped.

    EXTERNAL serve uses this to clear a zombie publish so the next paint falls
    through to LKGS / mirrored pickle instead of aging a frozen 09:01 book.
    """
    sym = (symbol or "").upper().strip()
    dropped = 0
    with _LOCK:
        for key in list(_STORE.keys()):
            if key == sym or (isinstance(key, tuple) and key and key[0] == sym):
                _STORE.pop(key, None)
                dropped += 1
    return dropped


def adopt_disk_snap(symbol: str, *, directory: Path | None = None) -> bool:
    """Load ingest's pickle into memory when it is newer than the local store.

    Never writes disk. Safe for EXTERNAL serve on a background thread — not on
    the asyncio event loop (unpickle holds the GIL).
    """
    import pickle

    from app.latest_snap import read_snap_meta, snap_path_for

    sym = (symbol or "").upper().strip()
    root = directory or _SNAP_DIR
    meta = read_snap_meta(sym, directory=root)
    if not meta:
        return False
    try:
        meta_ts = float(meta["fetched_at_epoch"])
    except (TypeError, ValueError, KeyError):
        return False
    current = latest(sym)
    cur_ts = _fetched_epoch((current or {}).get("fetched")) if current else None
    if cur_ts is not None and cur_ts >= meta_ts - 0.5:
        return False
    path = snap_path_for(sym, root)
    if not path.is_file():
        return False
    try:
        with path.open("rb") as handle:
            wrapper = pickle.load(handle)
    except Exception as exc:
        log.warning("adopt_disk_snap %s failed: %s", sym, exc)
        return False
    data = wrapper.get("data") if isinstance(wrapper, dict) else wrapper
    if data is None:
        return False
    try:
        from app.data_access import _ensure_bundle_dex
        data = _ensure_bundle_dex(data)
    except Exception as dex_exc:
        log.debug("adopt_disk_snap DEX backfill %s: %s", sym, dex_exc)
    window = None
    if isinstance(wrapper, dict):
        window = wrapper.get("window") or meta.get("window")
    fetched = None
    if isinstance(wrapper, dict):
        fetched = wrapper.get("fetched_at")
    if fetched is None:
        fetched = datetime.fromtimestamp(meta_ts, tz=timezone.utc)
    elif getattr(fetched, "tzinfo", None) is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    store_key = _key(sym, window)
    with _LOCK:
        _STORE[store_key] = {
            "data": data,
            "as_of": fetched.astimezone(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None),
            "fetched": fetched,
            "err": None,
            "window": window,
        }
    return True


def _live_quote_spot(symbol: str) -> float:
    """Latest index print, or 0 when the ticker has nothing fresh."""
    try:
        from app.spot_ticker import latest_quote
        quote = latest_quote(symbol) or {}
        return float(quote.get("spot") or 0.0)
    except Exception:
        return 0.0


# Same chain spot, held this long while the cash session is open, is not a live print.
# Nifty on 2 Nov stayed at 23,331.1 from 15:15:29 until the 15:30 official close.
SPOT_STALE_S = 180.0


def chain_spot_hold(
    previous: tuple[float, float] | None,
    spot: float,
    now: float,
) -> tuple[tuple[float, float], bool, float]:
    """How long this chain spot has been the published print.

    ``previous`` is ``(spot, since_epoch)`` or None. A print within 0.05 of the
    last one is the same print. Three minutes of that print is a stale spot.
    Returns ``(record, stale, held_seconds)``.
    """
    if previous is not None and abs(float(previous[0]) - float(spot)) < 0.05:
        since = float(previous[1])
    else:
        since = float(now)
    held = max(0.0, float(now) - since)
    return (float(spot), since), held >= SPOT_STALE_S, held


def _chain_spot(data) -> float:
    try:
        return float(getattr(getattr(data, "levels", None), "spot", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def publish_snapshot(symbol: str, window: str | None, data):
    """Store a computed dashboard and write the off-market pickle.

    Returns the snapshot's fetched time (UTC). Refuses a synthetic book.
    The live loop is still the only caller during an open session; an explicit
    off-market Dhan sync uses this so the UI reads that book.
    """
    if data is None:
        raise ValueError("no dashboard")
    src = str(getattr(data, "source", "") or "").lower()
    if any(k in src for k in ("demo", "synthetic", "mock", "test")):
        raise ValueError("refusing to publish a synthetic book")
    import config
    if config.placeholder_disagrees_with_quote(symbol, _chain_spot(data), _live_quote_spot(symbol)):
        raise ValueError("refusing a placeholder chain that disagrees with the live quote")
    fetched = getattr(data, "fetched_at", None) or datetime.now(timezone.utc)
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    sym = (symbol or "").upper().strip()
    store_key = _key(sym, window)
    with _LOCK:
        _STORE[store_key] = {
            "data": data,
            "as_of": fetched.astimezone(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None),
            "fetched": fetched,
            "err": None,
            "window": window,
        }
    _persist_pickle(sym, window, data)
    _record_strike_heatmap(data)
    try:
        from app.chain_archiver import maybe_archive_5m_snapshot
        maybe_archive_5m_snapshot(sym, window, data, slot_dt=fetched)
    except Exception as exc:
        log.warning("chain_archiver publish hook failed for %s: %s", sym, exc, exc_info=True)
    return fetched


def publish_term_snapshot(symbol: str, data, window: str = "0dte_to_next_monthly"):
    """Publish a multi-expiry term-structure snapshot without clobbering the primary book."""
    if data is None:
        return None
    src = str(getattr(data, "source", "") or "").lower()
    if any(k in src for k in ("demo", "synthetic", "mock", "test")):
        return None
    fetched = getattr(data, "fetched_at", None) or datetime.now(timezone.utc)
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    sym = (symbol or "").upper().strip()
    store_key = _key(sym, window)
    with _LOCK:
        _STORE[store_key] = {
            "data": data,
            "as_of": fetched.astimezone(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None),
            "fetched": fetched,
            "err": None,
            "window": window,
        }
    _persist_term_pickle(sym, window, data)
    return fetched


def _record_strike_heatmap(data) -> None:
    """Persist one per-strike snapshot slice for Strike × Time heatmap (best-effort)."""
    try:
        from app.strike_heatmap_store import record_dashboard_slice
        record_dashboard_slice(data)
    except Exception as exc:
        log.debug("strike heatmap record skipped: %s", exc)


def _persist_term_pickle(symbol: str, window: str | None, data) -> None:
    """Atomic multi-expiry term-structure snapshot for Strike × Expiry."""
    if data is None:
        return
    src = str(getattr(data, "source", "") or "").lower()
    if any(k in src for k in ("demo", "synthetic", "mock", "test")):
        return
    try:
        from app.latest_snap import term_snap_path_for, write_latest_snap

        fetched_at = datetime.now(timezone.utc)
        write_latest_snap(
            term_snap_path_for(symbol, _SNAP_DIR),
            {
                "data": data,
                "symbol": symbol.upper(),
                "window": window,
                "fetched_at": fetched_at,
            },
        )
    except Exception as exc:
        log.debug("term_snap persist failed for %s: %s", symbol, exc)


def _persist_pickle(symbol: str, window: str | None, data) -> None:
    """Atomic EOD/live snapshot so off-market FastAPI can read without Dhan."""
    if data is None:
        return
    src = str(getattr(data, "source", "") or "").lower()
    if any(k in src for k in ("demo", "synthetic", "mock", "test")):
        return
    try:
        from app.latest_snap import snap_path_for, write_latest_snap, write_snap_meta

        fetched_at = datetime.now(timezone.utc)
        write_latest_snap(
            snap_path_for(symbol, _SNAP_DIR),
            {
                "data": data,
                "symbol": symbol.upper(),
                "window": window,
                "fetched_at": fetched_at,
            },
        )
        write_snap_meta(
            symbol,
            fetched_at_epoch=fetched_at.timestamp(),
            window=window,
            degraded=bool(getattr(data, "is_degraded", False)),
            degraded_reason=str(getattr(data, "degraded_reason", "") or ""),
            data_source=str(getattr(data, "source", "") or ""),
            directory=_SNAP_DIR,
        )
        if len(getattr(data, "expiries", None) or []) > 1:
            _persist_term_pickle(symbol, window, data)
    except Exception as exc:
        event(
            "chain.persist_failed",
            level="WARNING",
            ok=False,
            workflow=f"chain.{symbol}",
            symbol=symbol,
            error=str(exc),
        )


def _persist_session_close(symbol: str, data) -> None:
    """Write the last published chain once, when the session closes."""
    lv = getattr(data, "levels", None)
    if lv is None:
        return
    src = str(getattr(data, "source", "") or "")
    if any(k in src.lower() for k in ("demo", "synthetic", "mock")):
        return
    try:
        from data.market_snapshot import save_snapshot
        vix = None
        raw = getattr(data, "india_vix", None)
        if isinstance(raw, dict) and raw.get("last") is not None:
            vix = float(raw["last"])
        fetched = getattr(data, "fetched_at", None)
        as_of = fetched.isoformat() if hasattr(fetched, "isoformat") else None
        from data.market_snapshot import walls_for_close
        session_day = None
        if hasattr(fetched, "astimezone"):
            session_day = fetched.astimezone(
                timezone(timedelta(hours=5, minutes=30))
            ).date().isoformat()
        elif isinstance(as_of, str) and len(as_of) >= 10:
            session_day = as_of[:10]
        call_wall, put_wall, source = walls_for_close(
            symbol,
            session_day or "",
            getattr(lv, "call_wall", None),
            getattr(lv, "put_wall", None),
            src,
        )
        # Auction discovery holds the prior cash close. WS ticks sometimes write a
        # different prev_close into the snapshot (3-Dec Sensex 83,548 vs 83,630).
        prev_close = None
        if session_day:
            try:
                import sqlite3
                from pathlib import Path
                db = Path(__file__).resolve().parents[1] / "data" / "journal" / "market_snapshot.db"
                if db.is_file():
                    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                    try:
                        row = con.execute(
                            "SELECT prev_close FROM market_auctions_history "
                            "WHERE trade_date = ? AND symbol = ?",
                            (session_day, str(symbol).upper()),
                        ).fetchone()
                        if row and row[0] is not None and float(row[0]) > 0:
                            prev_close = float(row[0])
                    finally:
                        con.close()
            except Exception:
                prev_close = None
        save_snapshot(
            symbol,
            spot=getattr(lv, "spot", None),
            prev_close=prev_close,
            call_wall=call_wall,
            put_wall=put_wall,
            gamma_flip=getattr(lv, "flip", None),
            max_pain=getattr(lv, "max_pain", None),
            net_gex=getattr(lv, "total_net_gex", None),
            pcr=getattr(lv, "pcr_oi", None),
            vix=vix,
            as_of=as_of,
            source=source,
            near_book_expired=bool(getattr(lv, "near_book_expired", False)),
        )
    except Exception as exc:
        log.warning("session-close snapshot failed for %s: %s", symbol, exc)


def _loop(store_key) -> None:
    from app.data_access import load_dashboard
    served = -1.0
    close_saved = False
    while True:
        cfg = _CFG.get(store_key) or {}
        use_demo = bool(cfg.get("use_demo"))
        symbol = cfg.get("symbol") or (
            store_key[0] if isinstance(store_key, tuple) else str(store_key)
        )
        window = cfg.get("window")
        import config
        # Idle outside discovery→FNO close. Discovery (~09:07) pre-warms the
        # book before the 09:15 continuous open. Explicit Dhan sync still runs
        # off this loop (manual / 06:30 / new token).
        if not config.is_chain_ingest_open() and not use_demo:
            if not close_saved:
                pub = _STORE.get(store_key) or {}
                data = pub.get("data")
                if data is not None:
                    _persist_session_close(symbol, data)
                close_saved = True
            time.sleep(30.0)
            continue
        close_saved = False

        interval = max(30, int(cfg.get("interval", DEFAULT_INTERVAL_S)))
        lead = float(cfg.get("lead", DEFAULT_LEAD_S))
        phase = chain_fetch_phase_offset_s(symbol, interval)
        now = time.time()
        if served < 0:
            stamp, wait = _grid_boundary(now, interval, phase), 0.0
        else:
            nb = _grid_boundary(now, interval, phase) + interval
            if nb <= served:
                nb += interval
            stamp, wait = nb, max(0.0, nb - lead - now)
        ev = _event(store_key)
        if wait:
            if ev.wait(wait):
                stamp = time.time()
        ev.clear()
        started = time.perf_counter()
        trace = new_trace_id()
        with bind(trace_id=trace, symbol=symbol):
            try:
                data = load_dashboard(
                    window=window,
                    use_demo=use_demo,
                    symbol=symbol,
                    live_source=cfg.get("live_source"),
                    sign_model=cfg.get("sign_model"),
                )
                if not use_demo and config.placeholder_disagrees_with_quote(
                    symbol, _chain_spot(data), _live_quote_spot(symbol),
                ):
                    held = _STORE.get(store_key) or {}
                    if config.chain_spot_is_placeholder(symbol, _chain_spot(held.get("data"))):
                        _STORE.pop(store_key, None)
                    event(
                        "chain.refused",
                        level="WARNING",
                        ok=False,
                        workflow=f"chain.{symbol}",
                        symbol=symbol,
                        window=window,
                        duration_ms=round((time.perf_counter() - started) * 1000.0, 1),
                        chain_spot=_chain_spot(data),
                        reason="placeholder chain disagrees with the live quote",
                    )
                    served = stamp
                    continue
                # Soft gate yield / LKGS path: keep a fresh live publish instead of
                # restamping a degraded copy (10 Dec gate_wait_cap flaps).
                if bool(getattr(data, "is_degraded", False)):
                    with _LOCK:
                        prior = dict(_STORE.get(store_key) or {})
                    prior_data = prior.get("data")
                    prior_fetched = prior.get("fetched")
                    prior_ok = (
                        prior_data is not None
                        and not bool(getattr(prior_data, "is_degraded", False))
                    )
                    age_s = None
                    if isinstance(prior_fetched, datetime):
                        pf = prior_fetched
                        if pf.tzinfo is None:
                            pf = pf.replace(tzinfo=timezone.utc)
                        age_s = (datetime.now(timezone.utc) - pf.astimezone(timezone.utc)).total_seconds()
                    from app.readiness import CHAIN_STALE_S
                    if prior_ok and age_s is not None and 0 <= age_s <= CHAIN_STALE_S:
                        event(
                            "chain.yield_kept_prior",
                            level="WARNING",
                            ok=False,
                            workflow=f"chain.{symbol}",
                            symbol=symbol,
                            window=window,
                            duration_ms=round((time.perf_counter() - started) * 1000.0, 1),
                            prior_age_s=round(age_s, 1),
                            reason=str(getattr(data, "degraded_reason", "") or "degraded"),
                        )
                        served = stamp
                        continue
                as_of = datetime.fromtimestamp(stamp, tz=timezone.utc) + timedelta(hours=5, minutes=30)
                # Stamp chain_spot at publish so quote overlay never erases book geometry.
                try:
                    book_px = float(getattr(getattr(data, "levels", None), "spot", 0) or 0)
                except (TypeError, ValueError):
                    book_px = 0.0
                if book_px > 0:
                    data.chain_spot = book_px
                    data.spot_source = "chain"
                if bool(cfg.get("term_only")):
                    with _LOCK:
                        _STORE[store_key] = {
                            "data": data,
                            "as_of": as_of.replace(tzinfo=None),
                            "fetched": datetime.now(timezone.utc),
                            "err": None,
                            "window": window,
                        }
                    _persist_term_pickle(symbol, window, data)
                    served = stamp
                    continue
                with _LOCK:
                    _STORE[store_key] = {
                        "data": data,
                        "as_of": as_of.replace(tzinfo=None),
                        "fetched": datetime.now(timezone.utc),
                        "err": None,
                        "window": window,
                    }
                _persist_pickle(symbol, window, data)
                _record_strike_heatmap(data)
                try:
                    from app.chain_archiver import maybe_archive_5m_snapshot
                    slot_ist = datetime.fromtimestamp(stamp, tz=timezone(timedelta(hours=5, minutes=30)))
                    maybe_archive_5m_snapshot(symbol, window, data, slot_dt=slot_ist)
                except Exception as arch_exc:
                    log.warning("chain_archiver loop hook failed for %s: %s", symbol, arch_exc, exc_info=True)
                fields = book_fields(data)
                fields["symbol"] = fields.get("symbol") or symbol
                chain_spot = fields.get("spot")
                spot_stale = False
                spot_held_s = 0.0
                if chain_spot and config.is_market_open():
                    record, spot_stale, spot_held_s = chain_spot_hold(
                        _SPOT_HELD.get(symbol), float(chain_spot), time.time(),
                    )
                    _SPOT_HELD[symbol] = record
                    data.spot_stale = spot_stale
                    data.spot_held_s = spot_held_s
                event(
                    "chain.published",
                    workflow=f"chain.{symbol}",
                    duration_ms=round((time.perf_counter() - started) * 1000.0, 1),
                    network_ms=round(float(getattr(data, "network_ms", 0.0) or 0.0), 1),
                    compute_ms=round(float(getattr(data, "compute_ms", 0.0) or 0.0), 1),
                    window=window,
                    spot_stale=spot_stale,
                    spot_held_s=round(spot_held_s, 1),
                    **fields,
                )
            except Exception as e:  # noqa: BLE001 - keep the loop alive
                with _LOCK:
                    prev = dict(_STORE.get(store_key) or {})
                    prev["err"] = str(e)
                    _STORE[store_key] = prev
                event(
                    "chain.failed",
                    level="WARNING",
                    ok=False,
                    workflow=f"chain.{symbol}",
                    symbol=symbol,
                    window=window,
                    duration_ms=round((time.perf_counter() - started) * 1000.0, 1),
                    error=str(e),
                )
        served = stamp


def _ensure_impl(
    symbol: str,
    use_demo: bool,
    live_source,
    interval_s: int,
    lead_s: float = DEFAULT_LEAD_S,
    sign_model=None,
    window: str | None = None,
    term_only: bool = False,
) -> None:
    store_key = _key(symbol, window)
    with _LOCK:
        _CFG[store_key] = {
            "symbol": (symbol or "").upper().strip(),
            "window": window,
            "use_demo": use_demo,
            "live_source": live_source,
            "interval": int(interval_s),
            "lead": float(lead_s),
            "sign_model": sign_model,
            "term_only": bool(term_only),
        }
        t = _THREADS.get(store_key)
        if t is None or not t.is_alive():
            name = f"live-{symbol}" if not window else f"live-{symbol}-{window}"
            t = threading.Thread(target=_loop, args=(store_key,), name=name, daemon=True)
            _THREADS[store_key] = t
            t.start()


def ensure(
    symbol: str,
    use_demo: bool,
    live_source,
    interval_s: int,
    lead_s: float = DEFAULT_LEAD_S,
    sign_model=None,
    window: str | None = None,
) -> None:
    """Ensure a background fetcher is running for this symbol/window. Idempotent."""
    _ensure_impl(
        symbol, use_demo, live_source, interval_s,
        lead_s=lead_s, sign_model=sign_model, window=window, term_only=False,
    )


def ensure_term(
    symbol: str,
    use_demo: bool,
    live_source,
    interval_s: int = 300,
    lead_s: float = DEFAULT_LEAD_S,
    sign_model=None,
    window: str = "0dte_to_next_monthly",
) -> None:
    """Ensure a low-priority multi-expiry term-structure fetcher is running."""
    _ensure_impl(
        symbol, use_demo, live_source, interval_s,
        lead_s=lead_s, sign_model=sign_model, window=window, term_only=True,
    )

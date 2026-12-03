"""data/market_snapshot.py — Persistent Market Snapshot & EOD State Registry.

Maintains an immutable, persistent SQLite snapshot of the last active trading session
from authentic Dhan/NSE data. Ensures off-market hours and startup never fabricate
arbitrary prices or levels.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DB_PATH = Path("data/journal/market_snapshot.db")
_LOCK = threading.Lock()
_SCHEMA_READY_PATHS: set[str] = set()
_IST = timezone(timedelta(hours=5, minutes=30))
_CASH_CLOSE_MINUTES = 15 * 60 + 30


def _get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Initialize the session snapshot table."""
    path_key = str(DB_PATH.resolve())
    with _LOCK:
        with _get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS session_snapshots (
                    symbol TEXT PRIMARY KEY,
                    spot REAL,
                    prev_close REAL,
                    open REAL,
                    high REAL,
                    low REAL,
                    call_wall REAL,
                    put_wall REAL,
                    gamma_flip REAL,
                    max_pain REAL,
                    net_gex REAL,
                    pcr REAL,
                    vix REAL,
                    as_of TEXT,
                    source TEXT,
                    updated_at TEXT
                )
            """)
            conn.commit()
        _SCHEMA_READY_PATHS.add(path_key)


def _init_db_once() -> None:
    path_key = str(DB_PATH.resolve())
    if path_key in _SCHEMA_READY_PATHS and DB_PATH.exists():
        return
    init_db()


def _attach_shared_gamma(item: dict) -> None:
    """Equal call and put walls are one concentration, not two levels."""
    try:
        cw = float(item.get("call_wall") or 0)
        pw = float(item.get("put_wall") or 0)
    except (TypeError, ValueError):
        return
    if cw > 0 and pw > 0 and abs(cw - pw) < 1.0:
        item["shared_gamma_strike"] = cw
        item["wall_note"] = "shared gamma strike"


def book_degenerate_reason(
    call_wall: float | None,
    put_wall: float | None,
    flip: float | None,
    net_gex: float | None,
    spot: float | None,
) -> str:
    """Why a stored book carries no gamma information, or "" when it looks usable.

    An expired chain has zero gamma everywhere. The close row then holds net GEX of
    exactly 0, a flip equal to spot, and walls that are only the nearest strike.
    On 23 Nov the Nifty and Bank Nifty weekly series expired (24 Nov was a holiday),
    and the 25 Nov premarket card quoted that row as "shared gamma strike ₹25,350"
    while the live chain published at 09:07 held the real book. Exact zero is the
    signal: a live book never sums to 0.0.
    """
    try:
        net = None if net_gex is None else float(net_gex)
        cw = float(call_wall or 0.0)
        pw = float(put_wall or 0.0)
        fl = float(flip or 0.0)
        px = float(spot or 0.0)
    except (TypeError, ValueError):
        return "book fields are not numbers"
    if net is not None and net == 0.0:
        return "net GEX is exactly zero (empty or expired chain)"
    if fl > 0 and px > 0 and abs(fl - px) <= 1.0 and cw > 0 and abs(cw - pw) < 1.0:
        return "flip equals spot with one shared strike (empty or expired chain)"
    return ""


def _book_source_label(source: str) -> str:
    text = (source or "").lower()
    if "fallback" in text or text.startswith("nse"):
        return "nse-fallback"
    if "dhan" in text:
        return "dhan"
    return (source or "unknown").split()[0][:24] or "unknown"


def modal_session_walls(
    symbol: str,
    session_date: str,
    root: Path | None = None,
) -> dict[str, Any] | None:
    """The wall pair the session actually printed, and the source that printed it.

    A close snapshot that takes the last chain can store a wide grid from one
    feed while the day lived on another pair. The pair with the most rows is
    the session book.
    """
    import csv

    path = (root or Path("data/journal")) / "timeseries" / symbol.upper() / f"{session_date}.csv"
    if not path.is_file():
        return None
    counts: dict[tuple[str, str], int] = {}
    sources: dict[tuple[str, str], dict[str, int]] = {}
    try:
        with path.open(encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                cw = str(row.get("call_wall") or "").strip()
                pw = str(row.get("put_wall") or "").strip()
                if not cw or not pw:
                    continue
                key = (cw, pw)
                counts[key] = counts.get(key, 0) + 1
                src = str(row.get("source") or "")
                sources.setdefault(key, {})
                sources[key][src] = sources[key].get(src, 0) + 1
    except OSError:
        return None
    if not counts:
        return None
    key, n = max(counts.items(), key=lambda item: item[1])
    if n < 5:
        return None
    src_counts = sources.get(key) or {}
    top_src = max(src_counts, key=src_counts.get) if src_counts else ""
    try:
        call_wall = float(key[0])
        put_wall = float(key[1])
    except ValueError:
        return None
    return {
        "call_wall": call_wall,
        "put_wall": put_wall,
        "n": n,
        "source": _book_source_label(top_src),
    }


def walls_for_close(
    symbol: str,
    session_date: str,
    chain_call: float | None,
    chain_put: float | None,
    chain_source: str,
    root: Path | None = None,
) -> tuple[float | None, float | None, str]:
    """One wall pair for the close snapshot, with the book that produced it named."""
    modal = modal_session_walls(symbol, session_date, root=root)
    call_wall, put_wall = chain_call, chain_put
    label = _book_source_label(chain_source)
    if modal is not None:
        same = (
            call_wall is not None
            and put_wall is not None
            and abs(float(call_wall) - modal["call_wall"]) < 1
            and abs(float(put_wall) - modal["put_wall"]) < 1
        )
        if not same:
            call_wall = modal["call_wall"]
            put_wall = modal["put_wall"]
            label = modal["source"]
    source = f"session-close:{label}"
    try:
        if call_wall is not None and put_wall is not None and abs(float(call_wall) - float(put_wall)) < 1:
            source += ":shared-gamma"
    except (TypeError, ValueError):
        pass
    return call_wall, put_wall, source


def prev_close_copied_from_spot(prev_close: float, spot: float) -> bool:
    """True when the feed has written today's print into the previous-close field.

    After the session, Dhan's OHLC close becomes the last trade. That copy is
    not always exact. On 2 Nov the Sensex row stored 75,703.06 against a spot
    of 75,692.78, ten points away, and that replaced Friday's 74,459.53.
    The band is the larger of 15 points and 0.05% of spot. A real prior
    session is hundreds of points away and still gets written.
    """
    try:
        prev = float(prev_close)
        px = float(spot)
    except (TypeError, ValueError):
        return False
    if prev <= 0 or px <= 0:
        return False
    return abs(prev - px) <= max(15.0, abs(px) * 0.0005)


def save_snapshot(
    symbol: str,
    spot: float | None = None,
    prev_close: float | None = None,
    open_px: float | None = None,
    high: float | None = None,
    low: float | None = None,
    call_wall: float | None = None,
    put_wall: float | None = None,
    gamma_flip: float | None = None,
    max_pain: float | None = None,
    net_gex: float | None = None,
    pcr: float | None = None,
    vix: float | None = None,
    as_of: str | None = None,
    source: str = "dhan",
    near_book_expired: bool = False,
) -> None:
    if any(k in (source or "").lower() for k in ("demo", "synthetic", "mock", "test")):
        return
    sym = symbol.upper().strip()
    _init_db_once()
    now_iso = datetime.now(timezone.utc).isoformat()

    # Off-hours must not restamp the registry as a future calendar day. A 06:30
    # sync that writes as_of=today makes matches_last_session fail against
    # yesterday's sealed close. Cash pre-open spot ingest (09:00–09:15) is
    # allowed to write today's LTP so EXTERNAL serve can read live prints.
    try:
        import config
        market_open = config.is_market_open()
        spot_ingest = bool(config.is_spot_ingest_open())
    except Exception:
        market_open = True
        spot_ingest = False
    if not market_open and not spot_ingest and as_of:
        incoming_day = snapshot_session_date({"as_of": as_of})
        expected_day = last_completed_session_date()
        if incoming_day is not None and incoming_day > expected_day:
            log.warning(
                "%s refusing off-hours snapshot write as_of=%s (after last session %s)",
                sym, as_of, expected_day,
            )
            return

    with _LOCK, _get_connection() as conn:
        existing = conn.execute("SELECT * FROM session_snapshots WHERE symbol = ?", (sym,)).fetchone()
        ex = dict(existing) if existing else {}
        if as_of and ex:
            in_session = snapshot_session_date({"as_of": as_of})
            ex_session = snapshot_session_date(ex)
            if in_session and ex_session and in_session < ex_session:
                log.warning("%s refusing snapshot write as_of=%s older than stored session %s",
                            sym, as_of, ex_session)
                return

        min_valid = 40000.0 if sym in ("BANKNIFTY", "SENSEX") else 19000.0
        new_spot = float(spot) if spot is not None and spot > min_valid else ex.get("spot")
        new_pc = float(prev_close) if prev_close is not None and prev_close > min_valid else ex.get("prev_close")
        # A closing print sometimes copies the settle into prev_close. Keep the
        # previous close already stored when the new value is that copy and the
        # stored close is still a different session.
        # A feed that copies today's print into prev_close must not become the
        # stored prior, including the first write of the day (16 Nov Sensex
        # stored 82,104.79 as both spot and previous close).
        if (
            new_pc is not None
            and new_spot is not None
            and prev_close_copied_from_spot(float(new_pc), float(new_spot))
        ):
            kept = ex.get("prev_close")
            if kept and not prev_close_copied_from_spot(float(kept), float(new_spot)):
                new_pc = float(kept)
            else:
                new_pc = None
        # The first write of a new session: the stored spot is the prior session's close.
        # Sensex ticks carry no previous close, so its prev_close stayed NULL (26-Nov).
        fed_pc = prev_close is not None and prev_close > min_valid and new_pc == float(prev_close)
        in_day = snapshot_session_date({"as_of": as_of}) if as_of else None
        ex_day = snapshot_session_date(ex)
        if not fed_pc and in_day and ex_day and in_day > ex_day and ex.get("spot"):
            new_pc = float(ex["spot"])
        # Prefer the auction's sealed prior close over a mid-session WS quote,
        # even when the feed supplied an explicit prev_close (fed_pc). 3-Dec
        # Sensex: ticks wrote 83,548 while discovery had 83,630.69 — that value
        # is outside the copy-from-spot band, so the fed_pc gate used to keep it.
        if in_day:
            try:
                row = conn.execute(
                    "SELECT prev_close FROM market_auctions_history "
                    "WHERE trade_date = ? AND symbol = ?",
                    (in_day, sym),
                ).fetchone()
                if row and row[0] is not None and float(row[0]) > min_valid:
                    auction_pc = float(row[0])
                    if new_pc is None or abs(float(new_pc) - auction_pc) > max(15.0, auction_pc * 0.0005):
                        new_pc = auction_pc
            except Exception:
                pass
        new_open = float(open_px) if open_px is not None and open_px > min_valid else ex.get("open")
        new_high = float(high) if high is not None and high > min_valid else ex.get("high")
        new_low = float(low) if low is not None and low > min_valid else ex.get("low")
        ex_cw = ex.get("call_wall")
        if ex_cw is not None and float(ex_cw) <= min_valid:
            ex_cw = None
        ex_pw = ex.get("put_wall")
        if ex_pw is not None and float(ex_pw) <= min_valid:
            ex_pw = None

        new_cw = float(call_wall) if call_wall is not None and float(call_wall) > min_valid else ex_cw
        new_pw = float(put_wall) if put_wall is not None and float(put_wall) > min_valid else ex_pw
        new_flip = float(gamma_flip) if gamma_flip is not None and gamma_flip > min_valid else ex.get("gamma_flip")
        new_mp = float(max_pain) if max_pain is not None and max_pain > min_valid else ex.get("max_pain")
        new_net_gex = float(net_gex) if net_gex is not None else ex.get("net_gex")
        new_pcr = float(pcr) if pcr is not None else ex.get("pcr")
        new_vix = float(vix) if vix is not None else ex.get("vix")
        new_as_of = as_of or ex.get("as_of") or now_iso
        new_source = source or ex.get("source") or "dhan"
        if near_book_expired:
            # The rolled-off book reports flip = spot and zero GEX. Neither is a level.
            new_flip = None
            new_net_gex = None
            new_source += ":near-book-expired"

        conn.execute("""
            INSERT OR REPLACE INTO session_snapshots (
                symbol, spot, prev_close, open, high, low,
                call_wall, put_wall, gamma_flip, max_pain,
                net_gex, pcr, vix, as_of, source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            sym, new_spot, new_pc, new_open, new_high, new_low,
            new_cw, new_pw, new_flip, new_mp,
            new_net_gex, new_pcr, new_vix, new_as_of, new_source, now_iso
        ))
        conn.commit()


def get_snapshot(symbol: str) -> dict[str, Any] | None:
    """Retrieve the authentic session snapshot from SQLite or bootstrap from real cache."""
    sym = symbol.upper().strip()
    _init_db_once()

    with _LOCK, _get_connection() as conn:
        row = conn.execute("SELECT * FROM session_snapshots WHERE symbol = ?", (sym,)).fetchone()
        if row and row["spot"] and row["spot"] > 0:
            item = dict(row)
            _attach_shared_gamma(item)
            return item

    # Bootstrap from persistent disk caches if SQLite row not yet present
    bootstrapped = _bootstrap_from_disk(sym)
    if bootstrapped:
        save_snapshot(
            sym,
            spot=bootstrapped.get("spot"),
            prev_close=bootstrapped.get("prev_close"),
            open_px=bootstrapped.get("open"),
            high=bootstrapped.get("high"),
            low=bootstrapped.get("low"),
            call_wall=bootstrapped.get("call_wall"),
            put_wall=bootstrapped.get("put_wall"),
            gamma_flip=bootstrapped.get("gamma_flip"),
            max_pain=bootstrapped.get("max_pain"),
            net_gex=bootstrapped.get("net_gex"),
            pcr=bootstrapped.get("pcr"),
            vix=bootstrapped.get("vix"),
            as_of=bootstrapped.get("as_of"),
            source="disk-bootstrap",
        )
        _attach_shared_gamma(bootstrapped)
        return bootstrapped
    return None


def as_of_datetime(value) -> datetime | None:
    """Parse a snapshot timestamp and return it in IST.

    Naive strings are read as IST. Aware strings are converted to IST.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    dt = None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text[:19], fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_IST)
    return dt.astimezone(_IST)


def last_completed_session_date(now: datetime | None = None) -> date:
    """The session whose close is the off-market spot.

    At or after 15:30 IST on a live session day, that session is today.
    Before the cash close, and on weekends / non-session holidays, it is
    the previous live session — including Muhurat (Laxmi Pujan holiday for
    expiry, but a real F&O window).
    """
    from data.session_calendar import is_live_session_day

    if now is None:
        now = datetime.now(_IST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=_IST)
    else:
        now = now.astimezone(_IST)
    minutes = now.hour * 60 + now.minute
    if is_live_session_day(now.date()) and minutes >= _CASH_CLOSE_MINUTES:
        return now.date()
    day = now.date() - timedelta(days=1)
    while not is_live_session_day(day):
        day -= timedelta(days=1)
    return day


def snapshot_session_date(row: dict | None) -> date | None:
    dt = as_of_datetime((row or {}).get("as_of") if row else None)
    return dt.date() if dt else None


def format_ist_stamp(value) -> str:
    """DD-MM-YYYY HH:MM:SS IST. Empty when the value does not parse.

    Naive strings are IST, the same rule as ``as_of_datetime``.
    """
    dt = as_of_datetime(value)
    if dt is None:
        return ""
    return dt.strftime("%d-%m-%Y %H:%M:%S IST")


def session_date_label(value) -> str:
    """YYYY-MM-DD or a date → DD-MM-YYYY. Empty when it does not parse."""
    if isinstance(value, datetime):
        return value.astimezone(_IST).strftime("%d-%m-%Y") if value.tzinfo else value.strftime("%d-%m-%Y")
    if isinstance(value, date):
        return value.strftime("%d-%m-%Y")
    text = str(value or "").strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").strftime("%d-%m-%Y")
    except ValueError:
        return ""


def offmarket_book_clock(row: dict | None, now: datetime | None = None) -> dict:
    """Whether this row is the last completed session, and the IST stamp.

    A close may be quoted only when ``matches_last_session`` is true.
    A missing timestamp, a ``stale_session`` flag, or a different session
    date withholds the number.
    """
    expected = last_completed_session_date(now)
    session = snapshot_session_date(row)
    stamp = format_ist_stamp((row or {}).get("as_of") if row else None)
    flagged = bool((row or {}).get("stale_session"))
    matches = bool(stamp) and session == expected and not flagged
    return {
        "expected_session": expected,
        "snapshot_session": session,
        "stamp": stamp,
        "matches_last_session": matches,
    }


def snapshot_is_older_than(row: dict | None, moment: datetime | None) -> bool:
    """True when the snapshot timestamp is strictly before ``moment``."""
    snap_dt = as_of_datetime((row or {}).get("as_of") if row else None)
    if snap_dt is None or moment is None:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_IST)
    return snap_dt < moment.astimezone(_IST)


def candidate_journals() -> list[Path]:
    """This checkout's journal, then a sibling dev or prod checkout.

    Promote does not copy the snapshot database. The session can land in
    the other tree. Off-market reads look there before serving an older
    local row as the close.
    """
    local = (Path("data") / "journal").resolve()
    found = [local]
    apps = local.parent.parent.parent
    for name in ("cubera-gex-cockpit", "cubera-gex-cockpit-prod"):
        journal = (apps / name / "data" / "journal").resolve()
        if journal != local and journal.is_dir() and journal not in found:
            found.append(journal)
    return found


def _read_snapshot_row(db_path: Path, symbol: str) -> dict | None:
    if not db_path.is_file():
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM session_snapshots WHERE symbol = ?",
            (symbol.upper(),),
        ).fetchone()
    except sqlite3.Error as exc:
        log.warning("Could not read snapshot %s from %s: %s", symbol, db_path, exc)
        return None
    finally:
        if conn is not None:
            conn.close()
    if row is None or not row["spot"]:
        return None
    out = dict(row)
    out["journal"] = str(db_path.parent)
    return out


def resolve_offmarket_snapshot(symbol: str, now: datetime | None = None) -> dict | None:
    """Return the snapshot for the last completed session.

    The local row wins when it belongs to that session. During the live
    session (no ``now`` override) the local row always wins. When the
    market is closed and the local row is from an earlier session, the
    newer row in a sibling checkout is used. If every row is older than
    the last session, the newest row is returned with ``stale_session``
    set so the cockpit can say it is not that close.
    """
    local_db = Path(DB_PATH)
    local = _read_snapshot_row(local_db, symbol)
    if local is None:
        local = get_snapshot(symbol)
        if local is not None:
            local = dict(local)
            local.setdefault("journal", str(local_db.parent))

    if now is None:
        import config
        if config.is_market_open():
            return local

    session = last_completed_session_date(now)
    # A row from today's session (pre-open spot, or after 15:30 before the close row
    # lands) is newer than the last completed session, not stale. 26 Nov: ~2,600
    # "snapshot 2026-11-26 is before the last session 2026-11-25" warnings.
    local_session = snapshot_session_date(local) if local else None
    if local and local_session is not None and local_session >= session:
        local = dict(local)
        local["stale_session"] = False
        local["expected_session"] = session.isoformat()
        return local

    best = dict(local) if local else None
    best_dt = as_of_datetime((best or {}).get("as_of"))
    local_journal = (
        Path(best["journal"]).resolve()
        if best and best.get("journal")
        else local_db.parent.resolve()
    )
    for journal in candidate_journals():
        if journal.resolve() == local_journal:
            continue
        row = _read_snapshot_row(journal / "market_snapshot.db", symbol)
        row_dt = as_of_datetime((row or {}).get("as_of"))
        if row and row_dt and (best_dt is None or row_dt > best_dt):
            best = row
            best_dt = row_dt
    if best is None:
        return None
    best = dict(best)
    best["expected_session"] = session.isoformat()
    best_session = snapshot_session_date(best)
    best["stale_session"] = best_session is None or best_session < session
    if best.get("journal") and Path(best["journal"]).resolve() != local_journal:
        best["adopted_from"] = "sibling"
        log.warning(
            "%s local snapshot is before session %s; using %s (%s)",
            symbol.upper(), session, best.get("journal"), best.get("as_of"),
        )
    elif best.get("stale_session"):
        log.warning(
            "%s snapshot %s is before the last session %s",
            symbol.upper(), best.get("as_of"), session,
        )
    return best


def _bootstrap_from_disk(symbol: str) -> dict[str, Any] | None:
    """Bootstrap authentic Dhan values from disk caches without fabricating fake data."""
    sym = symbol.upper()
    cache_ohlc = Path(f"data/.cache/last_ohlc_{sym}.json")
    cache_chain = Path(f"data/.cache/last_chain_{sym}.json")
    spot = None
    prev_close = None
    open_px = None
    high = None
    low = None
    vix = None
    as_of = None

    if cache_ohlc.exists():
        try:
            with open(cache_ohlc) as f:
                d = json.load(f)
                spot = float(d.get("ltp") or d.get("spot") or 0.0) or None
                prev_close = float(d.get("prev_close") or 0.0) or None
                open_px = float(d.get("open") or 0.0) or None
                high = float(d.get("high") or 0.0) or None
                low = float(d.get("low") or 0.0) or None
                as_of = d.get("as_of")
                vix_obj = d.get("vix")
                if isinstance(vix_obj, dict):
                    vix = vix_obj.get("last")
                elif isinstance(vix_obj, (int, float)):
                    vix = float(vix_obj)
        except Exception:
            pass

    cw = None
    pw = None
    flip = None
    mp = None

    if cache_chain.exists():
        try:
            with open(cache_chain) as f:
                c = json.load(f)
            from data.nse import parse_nse_option_chain, from_nse_results
            from gex.levels import compute_levels
            rows, c_spot = parse_nse_option_chain(c)
            if rows:
                snap = from_nse_results(rows, spot=c_spot, expiry_window="weekly", underlying=sym, dealer_sign_model="short_call_short_put")
                import config as app_config
                lvls = compute_levels(snap, contract_size=app_config.get_index(sym).lot_size)
                spot = spot or float(lvls.spot)
                cw = float(lvls.call_wall)
                pw = float(lvls.put_wall)
                flip = float(getattr(lvls, "flip", 0.0) or spot)
                mp = float(getattr(lvls, "max_pain", 0.0) or spot)
        except Exception:
            pass

    # Timeseries check for NIFTY if spot still missing
    if sym == "NIFTY":
        try:
            from app.timeseries import available_days, load_day
            days = available_days("NIFTY")
            if days:
                df = load_day(days[-1], "NIFTY")
                last = df.iloc[-1]
                try:
                    spot = spot or (float(last["spot"]) if last.get("spot") is not None else None)
                except (TypeError, ValueError, KeyError):
                    pass
                try:
                    if prev_close is None and last.get("prev_close") is not None:
                        prev_close = float(last["prev_close"])
                except (TypeError, ValueError):
                    pass
                ts_cw = float(last.get("call_wall", 0.0) or 0.0)
                ts_pw = float(last.get("put_wall", 0.0) or 0.0)
                if ts_cw > 20000 and not cw:
                    cw = ts_cw
                if ts_pw > 20000 and not pw:
                    pw = ts_pw
                try:
                    if flip is None and last.get("flip") is not None:
                        flip = float(last["flip"])
                    if mp is None and last.get("max_pain") is not None:
                        mp = float(last["max_pain"])
                except (TypeError, ValueError):
                    pass
        except Exception:
            pass

    if not spot:
        # No authentic print on disk — fail loud. Never invent 22,721 / walls±100 / VIX 14.
        log.warning("_bootstrap_from_disk(%s): no authentic spot on disk — snapshot unavailable", sym)
        return None

    if cw is None or pw is None or flip is None:
        log.warning(
            "_bootstrap_from_disk(%s): spot=%.2f but missing walls/flip — refusing invented levels",
            sym, spot,
        )
        return None

    return {
        "symbol": sym,
        "spot": spot,
        "prev_close": prev_close or spot,
        "open": open_px or spot,
        "high": high or spot,
        "low": low or spot,
        "call_wall": cw,
        "put_wall": pw,
        "gamma_flip": flip,
        "max_pain": mp if mp is not None else spot,
        "net_gex": 0.0,
        "pcr": None,
        "vix": vix,
        "as_of": as_of,
        "source": "dhan-persisted",
    }

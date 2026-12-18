"""Phase A capture loop — append an intraday index GEX snapshot to the day's
time-series (``data/journal/timeseries/<SYMBOL>/YYYY-MM-DD.csv``, gitignored).

  python scripts/log_timeseries.py             # loop every 5 min during NSE hours
  python scripts/log_timeseries.py --once       # one snapshot, then exit (for schedulers)
  python scripts/log_timeseries.py --loop 15    # custom interval (minutes)
  python scripts/log_timeseries.py --once --ignore-session   # capture off-hours (testing)

Reuses the dashboard pipeline (ONE NSE fetch -> levels + OI/volume aggregates), so
the engine stays the single source of truth. A failed pull is logged and the loop
keeps going (fail loud per row, don't crash the day). Decision-support only.

BUNDLED GAMMA-BLAST: inside 13:00-15:30 IST, the same --once task stays up
at a 1-minute cadence until 15:30 when Nifty, Bank Nifty, or Sensex has its
nearest listed expiry today. Each index is judged on its own chain. A pid lock
stops the next 15-minute fire from starting a second loop.

NOTE: the session guard does NOT know NSE holidays — on a holiday it will idle
during 09:15-15:30 IST and record flat/stale data (the OI staleness flag covers
this). Add the holiday calendar later if it matters.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time as _time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.data_access import load_dashboard  # noqa: E402
from app.timeseries import (GAMMA_BLAST_DIR, append_if_due,  # noqa: E402
                            append_strike_rows, build_row, build_strike_rows)

_OPEN_IST = (9, 15)    # NSE cash session 09:15-15:30 IST
_CLOSE_IST = (15, 30)
_BLAST_START_IST = (13, 0)    # gamma-blast window 13:00 through the F&O close


_IST = timezone(timedelta(hours=5, minutes=30))


def _ist_now() -> datetime:
    """Aware IST.

    Adding 5:30 to ``datetime.now(timezone.utc)`` leaves the tzinfo as UTC.
    ``config.is_market_open`` then converts that value to IST again, so a
    real 10:00 IST is tested as 15:30 and the cash session is skipped.
    """
    return datetime.now(_IST)


def _mins(hm: tuple[int, int]) -> int:
    return hm[0] * 60 + hm[1]


def _in_session(ist: datetime) -> bool:
    import config
    return config.is_market_open(ist, include_fno_extended=False)


def _in_blast_window(ist: datetime, *, is_expiry: bool = False) -> bool:
    if ist.weekday() >= 5:
        return False
    try:
        from data.holidays import is_holiday
        if is_holiday(ist.date()):
            return False
    except Exception:
        pass
    m = ist.hour * 60 + ist.minute
    import config
    # Expiry capture ends when the expiring ladder ceases (15:30). Other
    # afternoon uses still follow the cockpit F&O close.
    close_min = int(config.blast_close_min(is_expiry=is_expiry))
    return _mins(_BLAST_START_IST) <= m < close_min


def seconds_until_next_blast_minute(ist: datetime) -> float:
    """Seconds until the next minute mark.

    A pull that finishes at second 58 waits about two seconds and is stored
    in the minute it lands in. It does not skip that minute.
    """
    remain = 60.0 - ist.second - ist.microsecond / 1_000_000
    if remain <= 0:
        return 60.0
    return remain


def next_blast_due(finished: datetime) -> datetime:
    """The next minute boundary strictly after a pull finishes.

    14:15:58 is due at 14:16:00. 14:16:00 exactly is due at 14:17:00, so a pull
    that lands on the mark is not started again in the same second.
    """
    nxt = finished.replace(second=0, microsecond=0) + timedelta(minutes=1)
    if nxt <= finished:
        nxt += timedelta(minutes=1)
    return nxt


def _is_expiry_day(data) -> bool:
    """True on a 0-DTE day for this index.

    When the chain lists expiries, trust nearest == today (a later nearest means
    not 0-DTE). When ``expiries`` is empty (thin pull / published-book gap), fall
    back to the same calendar gate the evaluator and ``attach_expiry`` use so
    morning score journaling does not silently skip.
    """
    ist = data.fetched_at + timedelta(hours=5, minutes=30)
    ist_today = ist.date()
    if data.expiries:
        return data.expiries[0] == ist_today
    try:
        from data.session_flags import is_expiry_day
        sym = getattr(data, "symbol", None) or "NIFTY"
        return bool(is_expiry_day(sym, ist.strftime("%Y-%m-%d")))
    except Exception:
        return False


def _save_blast(data) -> int:
    """Write this pull's per-strike rows to the 1-min gamma-blast journal, routed to the feed's own
    tree (Dhan -> gamma_blast_dhan/<SYMBOL>/). Also evaluates → attaches the expiry desk → journals
    the blast score (headless — does not depend on a cockpit tab). Returns the strike count (0 on demo)."""
    from app.timeseries import write_gamma_blast
    rows = write_gamma_blast(data)
    try:
        from app.gammablast import capture_expiry_blast_tape
        capture_expiry_blast_tape(data, getattr(data, "symbol", "NIFTY"), journal=True)
    except Exception:  # noqa: BLE001 - score/desk must not block the strike tape
        pass
    if not rows:
        return 0
    if rows[0].get("spot_stale"):
        _print(
            f"[{data.symbol}] spot stale — chain {rows[0]['spot']} "
            f"parity {rows[0]['parity_spot']}"
        )
    return len(rows)


def _save_expiry_score_only(data) -> bool:
    """On an expiry day outside the 1-min blast window, still journal the score + desk attach.

    Fills the morning score-tape hole without writing the finer gamma_blast strike CSV.
    """
    try:
        from app.gammablast import capture_expiry_blast_tape
        out = capture_expiry_blast_tape(data, getattr(data, "symbol", "NIFTY"), journal=True)
        return bool(out.get("_score_journaled"))
    except Exception:  # noqa: BLE001
        return False


# The live process rewrites this pickle on every publish. A cron fetch that
# comes back empty can still record that book when the pickle is this fresh.
_PUBLISHED_BOOK_MAX_AGE_S = 180.0


def published_book(symbol: str, max_age_s: float = _PUBLISHED_BOOK_MAX_AGE_S):
    """The chain the live process last published, when that file is still fresh.

    Returns the dashboard bundle, or None when the file is missing, synthetic,
    or older than ``max_age_s``. An old file is not written into the journal:
    a stale row would look like a new print.
    """
    import pickle
    path = ROOT / "data" / "journal" / f"latest_snap_{(symbol or 'NIFTY').upper()}.pkl"
    if not path.is_file():
        return None
    try:
        with open(path, "rb") as handle:
            raw = pickle.load(handle)
    except Exception:
        return None
    bundle = raw
    fetched = None
    if isinstance(raw, dict) and "data" in raw:
        bundle = raw.get("data")
        fetched = raw.get("fetched_at")
    if bundle is None or not hasattr(bundle, "levels"):
        return None
    src = str(getattr(bundle, "source", "") or "").lower()
    if any(k in src for k in ("demo", "synthetic", "mock", "test")):
        return None
    if not isinstance(fetched, datetime):
        return None
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - fetched.astimezone(timezone.utc)).total_seconds()
    if age < 0 or age > max_age_s:
        return None
    return bundle


def capture_once(min_gap: float = 10.0, symbol: str | None = None,
                  *, defer_followup: bool = False) -> tuple[str, object]:
    """One pull -> 5-min time-series row (+ per-strike OI, deduped). On an
    expiry day inside the blast window it ALSO appends a 1-min gamma-blast row from
    the SAME pull. Returns (log line, DashboardData) so the caller can decide
    whether to enter the bundled 1-min blast loop.

    Prefer the live cockpit's ``latest_snap_{SYMBOL}.pkl`` when fresh so the
    cron fire covers Nifty + Bank Nifty + Sensex without re-fighting Dhan
    (18-Nov: only Nifty CSV wrote while BN/SX hung on live fetches). Fall back
    to a live ``load_dashboard`` only when the pickle is missing/stale; empty
    chains still reuse the published book.
    """
    from_published = False
    sym = (symbol or "NIFTY").upper()
    data = published_book(sym)
    if data is not None:
        from_published = True
    else:
        try:
            data = load_dashboard(symbol=sym)  # live fetch — last resort
        except Exception as exc:
            if "no contracts" not in str(exc):
                raise
            data = published_book(sym)
            if data is None:
                raise
            from_published = True
    ist = data.fetched_at + timedelta(hours=5, minutes=30)
    # Expiry-scoped wall migration scalars on the dashboard → timeseries row.
    try:
        import config as _cfg
        from analytics.wall_migration import (
            active_expiry_from_contracts,
            compute_wall_expiry_pack,
        )
        from app.timeseries import load_strikes_day, oistrikes_dir_for as _oidir

        _idx = _cfg.INDICES.get(sym) or _cfg.INDICES[_cfg.DEFAULT_INDEX]
        _exp = active_expiry_from_contracts(getattr(data, "contracts", None))
        _frames = []
        try:
            _day = (data.fetched_at + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
            _fr = load_strikes_day(_day, sym, directory=_oidir(getattr(data, "source", None)))
            if _fr is not None and not _fr.empty:
                _frames.append(_fr)
        except Exception:
            pass
        _lv = data.levels
        _pack = compute_wall_expiry_pack(
            symbol=sym,
            spot=float(_lv.spot),
            step=float(_idx.strike_step),
            per_strike=getattr(_lv, "per_strike", None),
            call_wall=getattr(_lv, "call_wall", None),
            put_wall=getattr(_lv, "put_wall", None),
            magnet=getattr(_lv, "magnet", None),
            near_book_expired=bool(getattr(_lv, "near_book_expired", False)),
            active_expiry=_exp,
            oi_asof=str(getattr(_lv, "oi_timestamp", None) or "") or None,
            fetched_at=getattr(data, "fetched_at", None),
            strike_frames=_frames,
            persist=True,  # gated inside pack: NSE session + non-demo only
            in_blast_window=_in_blast_window(ist, is_expiry=_is_expiry_day(data)),
            source=getattr(data, "source", None),
            market_open=_in_session(ist),
            is_degraded=bool(getattr(data, "is_degraded", False)),
        )
        data.active_expiry = _pack.get("active_expiry")
        _cm, _pm = _pack.get("call") or {}, _pack.get("put") or {}
        data.cw_dom = _cm.get("dominance")
        data.pw_dom = _pm.get("dominance")
        data.cw_runner = _cm.get("runner_strike")
        data.pw_runner = _pm.get("runner_strike")
        data.cw_challenger = _cm.get("challenger_strike")
        data.pw_challenger = _pm.get("challenger_strike")
        data.cw_state = _cm.get("state")
        data.pw_state = _pm.get("state")
        data.cw_mag = _cm.get("wall_mag")
        data.pw_mag = _pm.get("wall_mag")
    except Exception as _wm_exc:
        print(f"wall migration capture skipped: {_wm_exc}", file=sys.stderr)

    row = build_row(data)
    from app.timeseries import (
        annotate_spot_check, last_strike_snapshot, oistrikes_dir_for, strikes_path_for,
    )
    strike_rows = build_strike_rows(data)
    if strike_rows:
        previous = last_strike_snapshot(
            strikes_path_for(row["date_ist"], data.symbol, oistrikes_dir_for(data.source)))
        annotate_spot_check(strike_rows, previous)
        row["stale"] = bool(row["stale"]) or bool(strike_rows[0].get("spot_stale"))
    path, written = append_if_due(row, min_gap_minutes=min_gap, symbol=data.symbol)

    # Bundled gamma-blast: expiry day + blast window -> 1-min per-strike stream.
    # The minute loop holds the lock. A later 15-minute fire must not append
    # a second snapshot of the same minute into that file.
    # Outside the window on expiry, still journal the score + desk (morning gap fix).
    blast_tag = ""
    if _is_expiry_day(data) and _in_blast_window(ist, is_expiry=True):
        if _blast_already_running():
            blast_tag = "  [blast left to the minute loop]"
        else:
            blast_n = _save_blast(data)
            blast_tag = f"  [blast +{blast_n}]" if blast_n else ""
    elif _is_expiry_day(data):
        if _save_expiry_score_only(data):
            blast_tag = "  [expiry score]"

    published_tag = "  [published book]" if from_published else ""
    levels = getattr(data, "levels", None)
    expired = bool(getattr(levels, "near_book_expired", False))
    if expired:
        wall_txt = "near book expired"
    else:
        wall_txt = f"walls {row['put_wall']:,}-{row['call_wall']:,}  magnet {row['magnet']:,}"
    head = (f"[{data.symbol}] {row['date_ist']} {row['time_ist']} IST  spot {row['spot']:,}  "
            f"{row['regime']}/{row['mode_label']}  "
            f"{wall_txt}  "
            f"PCR {row['pcr_oi']}  news {row['news_count']}(impact {row['news_impact']})"
            f"{published_tag}")
    if not written:
        return f"{head}  -> skipped (gap or a third identical spot){blast_tag}", data
    # Per-strike OI/ΔOI rides the SAME fetch; write it in lock-step with the main
    # row so the two captures never drift (skip writes nothing on either side). Routed to the
    # feed's own journal (Dhan -> oi_strikes_dhan) so sources never mix.
    append_strike_rows(strike_rows, date_ist=row["date_ist"], symbol=data.symbol,
                       directory=oistrikes_dir_for(data.source))
    extra = f" +{len(strike_rows)} strikes" if strike_rows else ""
    # The 1-min OI backfill pulls a full-day Dhan matrix. On 2 Dec that took 6–8 min
    # per index while the 5-min fire still held its lock, so the next fires logged
    # "already running" and each tape kept 33 of ~76 rows. The scheduled fire defers
    # this until the lock is released. Loop mode still runs it inline.
    tail = "" if defer_followup else _oi_and_futures_followup(data, row["date_ist"], min_gap)
    return f"{head}  -> {path.name}{extra}{tail}{blast_tag}", data


def _oi_and_futures_followup(data, date_ist: str, min_gap: float) -> str:
    """1-min OI backfill plus the futures quote. Both are best-effort Dhan calls.

    Backfill is skipped in the expiry blast window: it stretches a pull past 60s
    and punches holes in the 1-min gamma-blast tape (2026-11-03). It must also
    not run while the 5-min fire lock is held (2026-12-02).
    """
    ist = data.fetched_at + timedelta(hours=5, minutes=30)
    bf_tag = ""
    if str(data.source or "").lower().startswith("dhan") and not (
        _is_expiry_day(data) and _in_blast_window(ist, is_expiry=True)
    ):
        try:
            from app.oi_backfill import maybe_backfill_oi
            r = maybe_backfill_oi(data.symbol, date_ist, log=lambda *a: None)
            if r.get("stamps"):
                bf_tag = f" +bf{r['stamps']}"
        except Exception:  # noqa: BLE001 - backfill is best-effort context
            pass
    fut_tag = ""
    try:
        from app.futures_buildup import capture_futures_from_ws, futures_intraday_dir_for
        fdir = futures_intraday_dir_for(data.source)
        if str(data.source or "").lower().startswith("dhan"):
            from data.dhan_live import fetch_futures_dhan
            got = capture_futures_from_ws(symbol=data.symbol, fetch_fn=fetch_futures_dhan,
                                          parse_fn=lambda p, s: p, min_gap_minutes=min_gap, directory=fdir)
        else:
            got = capture_futures_from_ws(symbol=data.symbol, min_gap_minutes=min_gap, directory=fdir)
        if got and got[1]:
            fut_tag = " +fut"
    except Exception:  # noqa: BLE001 - futures capture is optional context
        pass
    return f"{bf_tag}{fut_tag}"


_FOLLOWUP_FH = None
# Fire lock is already released before we wait, so other 5-min GEX rows keep writing.
# 2 Dec backfills ran 6–8 min/index; wait long enough for one full three-index pass.
_FOLLOWUP_WAIT_S = 20 * 60.0
_FOLLOWUP_POLL_S = 2.0


def _followup_lock_path() -> Path:
    return ROOT / "data" / "journal" / ".log_timeseries_followup.lock"


def _followup_pending_path() -> Path:
    return ROOT / "data" / "journal" / ".log_timeseries_followup_pending.jsonl"


def _try_followup_lock(*, wait_s: float = 0.0) -> bool:
    """One OI backfill at a time. Optionally wait after the fire lock is released."""
    global _FOLLOWUP_FH
    import fcntl
    path = _followup_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = _time.monotonic() + max(0.0, float(wait_s))
    while True:
        fh = open(path, "a+", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            remaining = deadline - _time.monotonic()
            if remaining <= 0:
                return False
            _time.sleep(min(_FOLLOWUP_POLL_S, remaining))
            continue
        _FOLLOWUP_FH = fh
        return True


def _release_followup_lock() -> None:
    global _FOLLOWUP_FH
    fh = _FOLLOWUP_FH
    _FOLLOWUP_FH = None
    if fh is not None:
        _release_fire_lock(fh)


def _append_pending_followup_rows(rows: list[dict]) -> int:
    """Append symbol/date follow-up jobs. Dedupes within this write only."""
    if not rows:
        return 0
    path = _followup_pending_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    seen: set[tuple[str, str]] = set()
    n = 0
    with open(path, "a", encoding="utf-8") as fh:
        for row in rows:
            sym = str(row.get("symbol") or "").upper()
            date_ist = str(row.get("date_ist") or "")
            if not sym or not date_ist or (sym, date_ist) in seen:
                continue
            seen.add((sym, date_ist))
            fh.write(json.dumps({
                "symbol": sym,
                "date_ist": date_ist,
                "enqueued_at": datetime.now(timezone.utc).isoformat(),
            }) + "\n")
            n += 1
    return n


def _enqueue_pending_followup(captured) -> int:
    """Persist symbol/date work when the follow-up lock stays busy past the wait.

    The other fire only knows its own ``captured`` list — "leave it to them" was a
    silent drop. A later holder drains this queue.
    """
    rows = []
    for msg, data in captured or []:
        if data is None or "skipped" in (msg or ""):
            continue
        try:
            fetched = getattr(data, "fetched_at", None)
            if fetched is None:
                continue
            ist = fetched + timedelta(hours=5, minutes=30)
            rows.append({
                "symbol": str(getattr(data, "symbol", "") or "").upper(),
                "date_ist": f"{ist:%Y-%m-%d}",
            })
        except Exception:
            continue
    return _append_pending_followup_rows(rows)


def _load_pending_followup() -> list[dict]:
    path = _followup_pending_path()
    if not path.is_file():
        return []
    rows: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("symbol") and row.get("date_ist"):
            rows.append(row)
    return rows


def _clear_pending_followup() -> None:
    path = _followup_pending_path()
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def _run_followup_jobs(captured, min_gap: float) -> None:
    """Own captures first, then any pending jobs left by a busy earlier fire."""
    seen: set[tuple[str, str]] = set()
    for msg, data in captured or []:
        if data is None or "skipped" in (msg or ""):
            continue
        try:
            ist = data.fetched_at + timedelta(hours=5, minutes=30)
            date_ist = f"{ist:%Y-%m-%d}"
            sym = str(getattr(data, "symbol", "") or "").upper()
        except Exception:
            continue
        if not sym:
            continue
        key = (sym, date_ist)
        if key in seen:
            continue
        seen.add(key)
        tag = _oi_and_futures_followup(data, date_ist, min_gap)
        if tag:
            _print(f"[{sym}] follow-up{tag}")

    pending = _load_pending_followup()
    if pending:
        _clear_pending_followup()
    requeue: list[dict] = []
    for row in pending:
        sym = str(row.get("symbol") or "").upper()
        date_ist = str(row.get("date_ist") or "")
        key = (sym, date_ist)
        if not sym or not date_ist or key in seen:
            continue
        seen.add(key)
        data = published_book(sym, max_age_s=6 * 3600.0)
        if data is None:
            _print(f"[{sym}] pending follow-up deferred — no published book")
            requeue.append({"symbol": sym, "date_ist": date_ist})
            continue
        tag = _oi_and_futures_followup(data, date_ist, min_gap)
        if tag:
            _print(f"[{sym}] pending follow-up{tag}")
        else:
            _print(f"[{sym}] pending follow-up done")
    if requeue:
        _append_pending_followup_rows(requeue)


def _finish_once_followup(lock_fh, captured, min_gap: float,
                          *, wait_s: float = _FOLLOWUP_WAIT_S) -> None:
    """Release the 5-min fire lock, then run the slow Dhan follow-up.

    The tape row is already on disk. Holding the fire lock across the follow-up
    is what dropped the later 5-minute fires on 2 Dec. After releasing it we wait
    for the follow-up lock; if it stays busy we enqueue and a later holder drains.
    """
    _release_fire_lock(lock_fh)
    if not _try_followup_lock(wait_s=wait_s):
        n = _enqueue_pending_followup(captured)
        _print(
            f"oi backfill still busy after {wait_s:.0f}s — "
            f"queued {n} follow-up job(s) for the next holder"
        )
        return
    try:
        _run_followup_jobs(captured, min_gap)
    finally:
        _release_followup_lock()


def _blast_lock_path() -> Path:
    return ROOT / "data" / "journal" / "gamma_blast.lock"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _blast_already_running() -> bool:
    path = _blast_lock_path()
    if not path.is_file():
        return False
    try:
        pid = int(path.read_text().strip())
    except ValueError:
        return False
    return pid != os.getpid() and _pid_alive(pid)


def _acquire_blast_lock() -> bool:
    if _blast_already_running():
        return False
    path = _blast_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(os.getpid()))
    return True


def _release_blast_lock() -> None:
    path = _blast_lock_path()
    try:
        if path.is_file() and path.read_text().strip() == str(os.getpid()):
            path.unlink()
    except OSError:
        pass


def _capture_other_blasts(primary: str) -> tuple[bool, set[str]]:
    """Write Bank Nifty and Sensex when that index's own nearest expiry is today.

    Returns (any other index expires today, symbols whose chain is not today).
    The minute loop does not fetch a symbol again once its chain says another day.
    """
    from scripts.log_gamma_blast import BLAST_SYMBOLS, capture_once as blast_once
    expiry = False
    not_today: set[str] = set()
    for sym in BLAST_SYMBOLS:
        if sym == primary:
            continue
        try:
            msg = blast_once(symbol=sym)
        except Exception as e:  # noqa: BLE001 - one index must not drop the others
            _print(f"[{sym}] blast capture FAILED: {e}")
            continue
        _print(msg)
        if "not an expiry day" in msg:
            not_today.add(sym)
        else:
            expiry = True
    return expiry, not_today


def _run_blast_window(symbol: str | None, not_today: set[str] | None = None) -> None:
    """Keep capturing once a minute until the F&O close.

    The default scheduled fire (no --symbol) covers Nifty, Bank Nifty, and
    Sensex. Nifty keeps the time-series row. The other two write only the
    gamma-blast file, and only on their own expiry day. A symbol that is not
    expiring today is fetched once, then left alone so its chain pull cannot
    stretch the Nifty minute.
    """
    from scripts.log_gamma_blast import BLAST_SYMBOLS, capture_once as blast_once
    if not _acquire_blast_lock():
        _print("gamma-blast window already running")
        return
    symbols = (symbol,) if symbol else BLAST_SYMBOLS
    primary = symbol or "NIFTY"
    skipped = set(not_today or ())
    retry_after: dict[str, float] = {}
    # Each index keeps its own minute. A slow Bank Nifty pull does not add
    # an extra skipped minute onto Sensex, or the other way around.
    due = {sym: next_blast_due(_ist_now()) for sym in symbols}
    try:
        while True:
            ist = _ist_now()
            if not _in_blast_window(ist, is_expiry=True):
                _print(f"{ist:%H:%M} IST  blast window over — bundled 1-min capture stopped")
                return
            pending = [sym for sym in symbols if sym not in skipped]
            if not pending:
                _print("nearest expiry rolled — bundled capture stopped")
                return
            wait_for = min(due[sym] for sym in pending)
            delay = (wait_for - _ist_now()).total_seconds()
            if delay > 0:
                _time.sleep(delay)
            ist = _ist_now()
            if not _in_blast_window(ist, is_expiry=True):
                _print(f"{ist:%H:%M} IST  blast window over — bundled 1-min capture stopped")
                return
            now_epoch = _time.time()
            still = False
            for sym in symbols:
                if sym in skipped or now_epoch < retry_after.get(sym, 0.0):
                    continue
                if _ist_now() < due[sym]:
                    still = True
                    continue
                # A due minute that is already more than a few seconds late was
                # slipped by a slow sibling or a restart. Record it before the pull.
                late_s = (_ist_now() - due[sym]).total_seconds()
                if late_s > 5.0:
                    from app.obs import event as _event
                    _event(
                        "blast.minute_skipped",
                        level="WARNING",
                        ok=False,
                        workflow="timeseries.blast",
                        symbol=sym,
                        duration_ms=round(late_s * 1000.0, 1),
                        message=f"blast minute due {due[sym]:%H:%M:%S} started {late_s:.1f}s late",
                    )
                t0 = _time.time()
                try:
                    if sym != primary:
                        msg = blast_once(symbol=sym)
                        _print(msg)
                        if "not an expiry day" in msg:
                            skipped.add(sym)
                        else:
                            still = True
                        if "empty" in (msg or "").lower() or "no contracts" in (msg or "").lower():
                            from app.obs import event as _event
                            _event(
                                "blast.empty_chain",
                                level="WARNING",
                                ok=False,
                                workflow="timeseries.blast",
                                symbol=sym,
                                duration_ms=round((_time.time() - t0) * 1000.0, 1),
                                message=(msg or "")[:400],
                            )
                    else:
                        msg, pulled = capture_once(min_gap=4.0, symbol=sym if symbol else None)
                        _print(msg)
                        _note_capture(msg, pulled)
                        if "published book" in (msg or "") or "no contracts" in (msg or "").lower():
                            from app.obs import event as _event
                            _event(
                                "blast.empty_chain",
                                level="WARNING",
                                ok=False,
                                workflow="timeseries.blast",
                                symbol=sym,
                                duration_ms=round((_time.time() - t0) * 1000.0, 1),
                                message=(msg or "")[:400],
                            )
                        if _is_expiry_day(pulled):
                            still = True
                        else:
                            skipped.add(sym)
                except Exception as e:  # noqa: BLE001 - one bad pull must not stop the window
                    _print(f"{ist:%H:%M} IST  blast capture FAILED (kept looping): {e}")
                    _note_capture("", error=e)
                    if "no contracts" in str(e).lower() or "empty" in str(e).lower():
                        from app.obs import event as _event
                        _event(
                            "blast.empty_chain",
                            level="WARNING",
                            ok=False,
                            workflow="timeseries.blast",
                            symbol=sym,
                            duration_ms=round((_time.time() - t0) * 1000.0, 1),
                            error=str(e),
                        )
                    if sym == primary:
                        still = True
                    else:
                        retry_after[sym] = _time.time() + 600.0
                finally:
                    due[sym] = next_blast_due(_ist_now())
            if not still:
                _print("nearest expiry rolled — bundled capture stopped")
                return
    finally:
        _release_blast_lock()


def _note_capture(msg, data=None, error=None) -> None:
    from app.obs import book_fields, event
    if error is not None:
        event(
            "timeseries.failed",
            level="WARNING",
            ok=False,
            workflow="timeseries",
            symbol=getattr(data, "symbol", None) if data is not None else None,
            error=str(error),
        )
        return
    fields = book_fields(data) if data is not None else {}
    skipped = "skipped" in (msg or "")
    event(
        "timeseries.skipped" if skipped else "timeseries.appended",
        workflow="timeseries",
        message=(msg or "")[:400],
        **fields,
    )
    if msg and "[blast" in msg:
        event("timeseries.blast", workflow="timeseries.blast", **fields)


def _print(s: str) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    print(s, flush=True)


def _release_fire_lock(lock_fh) -> None:
    import fcntl
    if lock_fh is None:
        return
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        lock_fh.close()
    except (OSError, ValueError):
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description="Intraday index GEX time-series capture.")
    ap.add_argument("--once", action="store_true", help="single snapshot then exit")
    ap.add_argument("--symbol", default=None,
                    help="index to capture (NIFTY/BANKNIFTY/SENSEX); "
                         "default: all three")
    ap.add_argument("--loop", type=float, default=5.0, help="interval in minutes (loop mode)")
    ap.add_argument("--min-gap", type=float, default=4.0,
                    help="dedup guard: skip if a row was saved < this many minutes ago "
                         "(auto-clamped below the loop interval; <=0 disables)")
    ap.add_argument("--ignore-session", action="store_true",
                    help="capture even outside NSE hours (testing)")
    args = ap.parse_args()

    import fcntl
    lock_tag = (args.symbol.upper() if args.symbol else "ALL")
    lock_path = ROOT / "data" / "journal" / f".log_timeseries_{lock_tag}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = open(lock_path, "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_fh.seek(0)
        lock_fh.truncate()
        lock_fh.write(f"{os.getpid()}\n")
        lock_fh.flush()
    except OSError:
        lock_fh.seek(0)
        holder = lock_fh.read().strip() or "unknown"
        lock_fh.close()
        _print(f"log_timeseries ({lock_tag}) already running (PID {holder}) — skipping duplicate fire")
        return

    from app.obs import boot, shutdown
    boot("log_timeseries", loop=True)

    from scripts.log_gamma_blast import BLAST_SYMBOLS

    def _symbols() -> tuple[str, ...]:
        return (args.symbol.upper(),) if args.symbol else BLAST_SYMBOLS

    if args.once:
        ist = _ist_now()
        if not args.ignore_session and not _in_session(ist):
            _print(f"{ist:%Y-%m-%d %H:%M} IST  outside NSE session - skipped")
            shutdown(ok=True, message="outside session")
            return                                  # clean exit: weekend / off-window fire
        data = None
        failed = 0
        captured = []
        for sym in _symbols():
            try:
                # The row is written here. The Dhan OI backfill is deferred so this
                # process can drop the fire lock before that multi-minute pull.
                msg, data = capture_once(
                    min_gap=args.min_gap, symbol=sym, defer_followup=True)
                captured.append((msg, data))
                _print(msg)
                _note_capture(msg, data)
            except Exception as e:  # noqa: BLE001 - one index must not abort the others
                failed += 1
                _print(f"[{sym}] capture FAILED: {e}")
                _note_capture("", error=e)
        if data is None:
            shutdown(ok=False, error=f"all captures failed ({failed})")
            sys.exit(1)
        # Stay up through the F&O close when any of the three indices expires today.
        # The lock ignores the later 15-minute fires so they do not stack a second loop.
        entered_blast = False
        if _in_blast_window(ist, is_expiry=True):
            if _blast_already_running():
                _print(f"{ist:%H:%M} IST  gamma-blast window already running")
            else:
                extra, not_today = (
                    _capture_other_blasts(data.symbol) if args.symbol is None else (False, set())
                )
                if _is_expiry_day(data) or extra:
                    _print(f"{ist:%H:%M} IST  expiry blast — 1-min capture until the F&O close")
                    # The blast loop has its own lock. Holding the 5-min fire lock through it
                    # skipped every later fire: 26 Nov, no timeseries rows 13:05 → close.
                    _release_fire_lock(lock_fh)
                    lock_fh = None
                    entered_blast = True
                    _run_blast_window(args.symbol, not_today)
        # Always run deferred OI/futures follow-up after the fire lock is free.
        # After a blast loop the window has ended, so backfill is no longer skipped
        # by _in_blast_window. A busy follow-up lock queues work for the next holder.
        _finish_once_followup(lock_fh, captured, args.min_gap)
        if failed and args.symbol:
            shutdown(ok=False, error="capture failed")
            sys.exit(1)
        shutdown(ok=True, message="once complete")
        return

    # Never let the guard block the loop's own cadence: keep it below the interval.
    gap = min(args.min_gap, max(1.0, args.loop - 1.0)) if args.min_gap > 0 else 0.0
    base_interval = max(args.loop, 1.0) * 60.0
    _print(f"Time-series capture: every {args.loop:g} min during NSE hours "
           f"({', '.join(_symbols())}); auto 1-min in the gamma-blast window on expiry days. "
           "Ctrl+C to stop.")
    try:
        while True:
            ist = _ist_now()
            interval = base_interval
            if args.ignore_session or _in_session(ist):
                for sym in _symbols():
                    try:
                        msg, data = capture_once(min_gap=gap, symbol=sym)
                        _print(msg)
                        _note_capture(msg, data)
                        # Tighten to 1-min cadence in the blast window on expiry days.
                        if _is_expiry_day(data) and _in_blast_window(ist, is_expiry=True):
                            interval = 60.0
                    except Exception as e:  # noqa: BLE001 - one bad pull must not stop the day
                        _print(f"{ist:%H:%M} IST  [{sym}] capture FAILED (kept looping): {e}")
                        _note_capture("", error=e)
            else:
                _print(f"{ist:%Y-%m-%d %H:%M} IST  outside NSE session - idle")
            _time.sleep(interval)
    except KeyboardInterrupt:
        _print("stopped.")
        shutdown(ok=True, message="stopped")


if __name__ == "__main__":
    main()

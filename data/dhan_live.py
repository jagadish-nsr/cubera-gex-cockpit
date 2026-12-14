"""Dhan LIVE option-chain adapter — the robust primary feed (NSE stays the backup).

Turns Dhan's REST ``/v2/optionchain`` (+ ``/marketfeed/quote`` for a true day OHLC) into the
SAME ``payload`` shape ``data/nse.py`` produces, so EVERY downstream parser
(``parse_nse_option_chain``, ``aggregate_oi_volume``, ``per_strike_oi``,
``per_strike_nearest_changes``, ``nearest_expiry_premiums``) and the whole engine run UNCHANGED.

⚠️ VERIFY-LIVE (CLAUDE.md): the Dhan JSON field names below are from the v2 docs, NOT yet
confirmed against a live response. ``scripts/dhan_optionchain_smoke.py`` saves a real fixture to
``data/fixtures/dhan_optionchain_sample.json``; reconcile ``_F`` / ``_OC_KEYS`` against it, then
``tests/test_dhan_live.py`` locks it. ``_to_nse_payload`` RAISES on an unexpected shape rather
than guess — ``data_access`` catches that and falls back to NSE, so a wrong map degrades the
feed, never a trade number.

Auth reuses ``data/dhan.py`` (bearer access-token from ``data/.dhan_token``; SEBI-capped at 24h,
re-pasted daily via the dashboard). Rate limit: ``/optionchain`` is 1 request / 3s — a process
-local throttle serialises all chain calls to ≥3.1s spacing.
"""

from __future__ import annotations

import fcntl
import os
import threading
import time
from pathlib import Path

from data.dhan import DHAN_BASE, DHAN_UNDERLYING, _headers, oi_shares_to_lots

# --- Dhan index underlyings (option chain uses the INDEX segment, not FNO) -------------
IDX_SEG = "IDX_I"
NIFTY_SCRIP = DHAN_UNDERLYING["NIFTY"]        # 13
_SCRIP = dict(DHAN_UNDERLYING)                # {"NIFTY":13,"BANKNIFTY":25}

# --- FIELD MAP (VERIFY vs data/fixtures/dhan_optionchain_sample.json) ------------------
# The single place to fix if the smoke output shows different keys.
_OC_KEYS = ("oc", "optionChain")              # dict of {strike -> {ce,pe}} on the chain payload
_SPOT_KEYS = ("last_price", "ltp")            # underlying spot on the chain payload
# Confirmed live 2026-07-18 against data/fixtures/dhan_optionchain_sample.json.
_F = {
    "oi": "oi",
    "prev_oi": "previous_oi",                 # -> changeinOpenInterest = oi - previous_oi
    "volume": "volume",
    "iv": "implied_volatility",               # PERCENT (e.g. 12.93), matching NSE's convention
    "ltp": "last_price",
    "prev_close": "previous_close_price",     # -> change = last_price - previous_close_price
    "bid": "top_bid_price",                   # -> buyPrice1 (for a true mid, like NSE's)
    "ask": "top_ask_price",                   # -> sellPrice1
}
_OHLC_KEYS = ("ohlc",)                        # day OHLC dict on a marketfeed/quote cell

_HORIZON_DAYS = 35                            # window = expiries within ~next monthly (calendar-agnostic)
_MAX_EXPIRIES = 4                             # cap chain calls per snapshot (near-dated dominate the GEX)
_MIN_INTERVAL = 3.1                           # s between /optionchain calls (limit is 1/3s)
_throttle_lock = threading.Lock()
_last_call = [0.0]


# ── shared rate gate ───────────────────────────────────────────────────────────────────────────
# Several INDEPENDENT background lanes now hit Dhan: the window chain fetcher, the 10s gamma-blast
# lane, the 10s spot lane, futures capture, the sector fallback. They must share one budget per
# endpoint family or they will 429 each other — and the failure is silent (a dropped tick, a stale
# panel), which is the worst kind here.
#
# Two buckets, because the quotas are separate:
#   "chain" — /optionchain, documented 1 request / 3s
#   "quote" — /marketfeed/*, quota-based; measured 429s even at 1-2s spacing, so we keep ~1.1s
#             spacing and let callers tolerate a 429 (they keep their previous value).
#
# PRIORITY matters as much as the interval. The window fetcher issues 4 back-to-back chain calls
# (~12.4s); without priority that starves the blast lane's 10s beat to ~20s on expiry day, exactly
# when it is load-bearing. A high-priority caller therefore takes the next slot and low-priority
# callers yield while one is waiting.
_LIMITS = {"chain": _MIN_INTERVAL, "quote": 1.1}
_BUCKETS = {k: {"last": 0.0, "hi": 0, "cv": threading.Condition(), "calls": []}
            for k in _LIMITS}
# Ingest must not pin a worker for tens of seconds behind a contended /optionchain
# slot (9-Dec: two chain.timing rows at 21s / 31s gate wait → Topology P1 on n=2).
# Yield and keep the last-known book instead of waiting through the burst.
_MAX_CHAIN_GATE_WAIT_S = 8.0
# Cross-process rate gate: prod ingest + dev :8650 + cron scripts share one Dhan account quota.
# Disabled automatically during pytest so fast synthetic _fresh() tests remain isolated unless opted in.
_GATE_DIR = Path(os.environ.get("CUBERA_DHAN_GATE_DIR", "/tmp/cubera_dhan_gate"))
_CROSS_PROCESS_GATE: bool | None = None


def _use_cross_process_gate() -> bool:
    if _CROSS_PROCESS_GATE is not None:
        return bool(_CROSS_PROCESS_GATE)
    return "PYTEST_CURRENT_TEST" not in os.environ


def _cross_process_claim_slot(bucket: str, lim: float, now: float) -> float:
    """Atomically check/claim a cross-process slot on ``bucket``.

    Returns 0.0 if the slot was claimed at ``now``, else the remaining wait seconds (> 0).
    Holds the OS flock only for microseconds — never sleeps while holding flock.
    """
    if not _use_cross_process_gate():
        return 0.0
    try:
        _GATE_DIR.mkdir(parents=True, exist_ok=True)
        stamp_path = _GATE_DIR / f"{bucket}.stamp"
        with open(stamp_path, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.seek(0)
                raw = fh.read().strip()
                shared_last = float(raw) if raw else 0.0
                # Guard against clock jump / future backoff stamp
                wait = (shared_last + lim) - now
                if wait > 0:
                    return wait
                fh.seek(0)
                fh.truncate()
                fh.write(f"{now:.6f}\n")
                fh.flush()
                return 0.0
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        return 0.0


# ── chain quota owner ─────────────────────────────────────────────────────────────────────────
# One Dhan account, one /optionchain budget (~19 calls/min). On 26 Nov a dev :8650 in combined
# mode and the dev/prod timeseries cron pulled chains beside prod ingest; gate waits reached
# 30-340 s and every index served LKGS-degraded books. In session only the process started with
# CUBERA_DHAN_CHAIN_OWNER=1 (prod ingest) spends that budget. Any other process yields while the
# owner's lease is fresh and reads the published book instead. CUBERA_DHAN_CHAIN_YIELD=0 opts a
# process out (explicit, logged by the caller's failure path).
_OWNER_LEASE_S = 60.0
_OWNER_REFRESH_S = 10.0
_owner_last_write = [0.0]


class DhanChainYield(RuntimeError):
    """This process must not spend the shared /optionchain budget right now."""


class DhanRateLimit(RuntimeError):
    """``/optionchain`` returned HTTP 429. The quota is busy; the chain is not empty."""


def is_chain_owner() -> bool:
    return os.environ.get("CUBERA_DHAN_CHAIN_OWNER", "").strip() == "1"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False
    return True


def write_chain_owner_lease(now: float | None = None, force: bool = False) -> bool:
    """Owner only: stamp ``chain.owner`` with pid, checkout and time. Returns True when written."""
    if not is_chain_owner() or not _use_cross_process_gate():
        return False
    now = time.time() if now is None else float(now)
    if not force and (now - _owner_last_write[0]) < _OWNER_REFRESH_S:
        return False
    import json
    try:
        _GATE_DIR.mkdir(parents=True, exist_ok=True)
        path = _GATE_DIR / "chain.owner"
        tmp = _GATE_DIR / f"chain.owner.{os.getpid()}.tmp"
        tmp.write_text(json.dumps({"pid": os.getpid(), "root": str(Path.cwd()), "ts": now}))
        os.replace(tmp, path)
    except OSError:
        return False
    _owner_last_write[0] = now
    return True


def read_chain_owner(now: float | None = None) -> dict | None:
    """The live owner lease, or None when missing, stale, or its process is gone."""
    import json
    now = time.time() if now is None else float(now)
    try:
        raw = json.loads((_GATE_DIR / "chain.owner").read_text())
        ts = float(raw.get("ts") or 0.0)
        pid = int(raw.get("pid") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if pid <= 0 or (now - ts) > _OWNER_LEASE_S or not _pid_alive(pid):
        return None
    return raw


def chain_yield_reason(now: float | None = None, session_open: bool | None = None) -> str:
    """Why this process must not call /optionchain now, or "" when it may."""
    if is_chain_owner():
        return ""
    if os.environ.get("CUBERA_DHAN_CHAIN_YIELD", "").strip() == "0":
        return ""
    if not _use_cross_process_gate():
        return ""
    if session_open is None:
        import config
        session_open = bool(config.is_chain_ingest_open())
    if not session_open:
        return ""
    owner = read_chain_owner(now)
    if not owner or int(owner.get("pid") or 0) == os.getpid():
        return ""
    return (f"chain quota owned by ingest pid {owner.get('pid')} ({owner.get('root')}); "
            "this process reads the published book")


def _note_rate_limit_429(bucket: str, retry_after_s: float | None = None) -> None:
    """Push bucket's next allowed timestamp forward across threads + processes on HTTP 429."""
    st = _BUCKETS.get(bucket)
    lim = _LIMITS.get(bucket, 1.1)
    cooldown = min(15.0, max(lim * 2.0, float(retry_after_s or 0.0), 3.5))
    # Set virtual "last" such that (last + lim) == now + cooldown
    virtual_last = time.time() + cooldown - lim
    if st is not None:
        with st["cv"]:
            if virtual_last > st["last"]:
                st["last"] = virtual_last
            st["cv"].notify_all()
    if _use_cross_process_gate():
        try:
            _GATE_DIR.mkdir(parents=True, exist_ok=True)
            stamp_path = _GATE_DIR / f"{bucket}.stamp"
            with open(stamp_path, "a+", encoding="utf-8") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    fh.seek(0)
                    raw = fh.read().strip()
                    cur = float(raw) if raw else 0.0
                    if virtual_last > cur:
                        fh.seek(0)
                        fh.truncate()
                        fh.write(f"{virtual_last:.6f}\n")
                        fh.flush()
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass


def _gate(bucket: str = "chain", hi: bool = False) -> None:
    """Block until this caller may issue a request on ``bucket``. ``hi`` = time-critical lane
    (the gamma blast): it takes the next slot ahead of any waiting low-priority caller."""
    st = _BUCKETS.get(bucket)
    if st is None:
        return
    lim = _LIMITS[bucket]
    waited = 0.0
    t0 = time.perf_counter()
    with st["cv"]:
        if hi:
            st["hi"] += 1
        try:
            while True:
                now = time.time()
                wait = lim - (now - st["last"])
                if wait <= 0 and (hi or st["hi"] == 0):
                    xp_wait = _cross_process_claim_slot(bucket, lim, now)
                    if xp_wait <= 0:
                        st["last"] = now
                        st["calls"].append(now)
                        del st["calls"][:-120]          # keep the recent window only
                        st["cv"].notify_all()
                        waited = (time.perf_counter() - t0) * 1000.0
                        break
                    # Sync local st["last"] to reflect the external process's slot
                    st["last"] = max(st["last"], now + xp_wait - lim)
                    wait = xp_wait
                # Cap chain waits (not quote, not blast hi): fail loud, keep LKGS.
                elapsed = time.perf_counter() - t0
                remain = max(float(wait), 0.0)
                if (
                    bucket == "chain"
                    and not hi
                    and (elapsed + remain) >= _MAX_CHAIN_GATE_WAIT_S
                ):
                    raise DhanChainYield(
                        f"gate_wait_cap_{elapsed + remain:.1f}s"
                    )
                st["cv"].wait(timeout=max(0.02, wait if wait > 0 else 0.05))
        finally:
            if hi:
                st["hi"] -= 1
                st["cv"].notify_all()
    if waited > 0:
        try:
            from app.obs import metrics as obs_metrics
            obs_metrics.note_gate_wait(bucket, waited)
        except Exception:
            pass


def rate_report(window_s: float = 60.0) -> dict:
    """Calls issued per bucket in the last ``window_s`` — so the budget is VISIBLE rather than
    inferred from mystery 429s. {bucket: {"calls": n, "limit_per_min": n, "headroom": frac}}."""
    now = time.time()
    out = {}
    for k, st in _BUCKETS.items():
        n = sum(1 for t in st["calls"] if now - t <= window_s)
        cap = max(1.0, window_s / _LIMITS[k])
        out[k] = {"calls": n, "limit_per_min": round(cap, 1),
                  "headroom": round(max(0.0, 1.0 - n / cap), 2)}
    return out


def _throttle() -> None:                            # back-compat shim for existing chain callers
    _gate("chain")


def _seg_scrip(symbol: str) -> tuple[str, int]:
    # Dhan /optionchain API: UnderlyingSeg is ALWAYS IDX_I for index underlyings,
    # regardless of whether the exchange is NSE (NIFTY/BANKNIFTY) or BSE (SENSEX).
    # BSE_FNO is only the F&O *trading* segment for the option contracts themselves —
    # NOT the underlying segment used in the /optionchain or /expirylist request.
    # Verified: Dhan docs example uses {UnderlyingScrip:13, UnderlyingSeg:"IDX_I"};
    # scrip master shows SENSEX index = scrip 51, segment I (= IDX_I).
    return IDX_SEG, _SCRIP.get(symbol.upper(), NIFTY_SCRIP)



# Per-thread call timing. A chain fetch runs on one pool worker, so the gate waits and HTTP time
# of its Dhan calls are summed here and read back by the same worker (diagnostics only; no
# effect on what is fetched or returned).
_CALL_TIMING = threading.local()


def timing_begin() -> None:
    _CALL_TIMING.acc = {"gate_ms": 0.0, "http_ms": 0.0, "calls": 0, "throttled_429": 0}


def timing_take() -> dict:
    acc = getattr(_CALL_TIMING, "acc", None)
    _CALL_TIMING.acc = None
    return dict(acc) if acc else {}


def _post(path: str, body: dict, timeout: int = 30, hi: bool = False):
    """POST through the shared rate gate. The bucket is derived from the path so no call site can
    forget it — /marketfeed/* was entirely ungated before, which is where the 429s came from."""
    import requests
    bucket = "quote" if path.startswith("/marketfeed") else "chain"
    if bucket == "chain":
        reason = chain_yield_reason()
        if reason:
            raise DhanChainYield(reason)
        write_chain_owner_lease()
    t_gate = time.perf_counter()
    _gate(bucket, hi=hi)
    t_http = time.perf_counter()
    resp = requests.post(f"{DHAN_BASE}{path}", json=body, headers=_headers(), timeout=timeout)
    t_done = time.perf_counter()
    acc = getattr(_CALL_TIMING, "acc", None)
    if acc is not None:
        acc["gate_ms"] += (t_http - t_gate) * 1000.0
        acc["http_ms"] += (t_done - t_http) * 1000.0
        acc["calls"] += 1
        if getattr(resp, "status_code", None) == 429:
            acc["throttled_429"] += 1
    if getattr(resp, "status_code", None) == 429:
        retry_after = None
        hdrs = getattr(resp, "headers", None) or {}
        if "Retry-After" in hdrs:
            try:
                retry_after = float(hdrs["Retry-After"])
            except (TypeError, ValueError):
                retry_after = None
        _note_rate_limit_429(bucket, retry_after)
    return resp


# The expiry list changes once a day. Re-asking for it on every chain pull spent one of the
# 1-per-3.1s /optionchain slots per fetch (26 Nov: calls=2 for a 1-expiry window, ~1/3 of the
# budget). In session it is reused for the IST day, refreshed at most every _EXP_TTL_S.
_EXP_TTL_S = 1800.0
_EXP_CACHE: dict[str, tuple[str, float, list[str]]] = {}   # symbol -> (ist_date, fetched_epoch, list)
_EXP_LOCK = threading.Lock()


def _ist_today() -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date().isoformat()


def _live_expiries(exps: list[str], today: str) -> list[str]:
    return [e for e in exps if str(e) >= today]


def _cached_expiries(symbol: str, today: str, now: float) -> list[str] | None:
    with _EXP_LOCK:
        hit = _EXP_CACHE.get(symbol)
    if hit and hit[0] == today and (now - hit[1]) < _EXP_TTL_S:
        live = _live_expiries(hit[2], today)
        if live:
            return live
    return None


def fetch_expiry_list(symbol: str = "NIFTY", timeout: int = 20, force_live: bool = False) -> list[str]:
    """Upcoming expiries (YYYY-MM-DD, ascending) for the index, or [] on any soft failure.

    Off-market, a file already on disk is returned and Dhan is not called.
    In session, the list fetched earlier the same IST day is reused for ``_EXP_TTL_S``.
    A failed refresh falls back to the last list that still has a live expiry.
    ``force_live`` is the explicit sync (manual, 06:30 IST, or a new session token).
    """
    import config
    import json
    from pathlib import Path
    sym = symbol.upper()
    cache_exps = Path(f"data/.cache/last_exps_{sym}.json")
    if not force_live and not config.is_market_open() and cache_exps.exists():
        try:
            with open(cache_exps, "r") as f:
                cached = json.load(f)
            if cached and isinstance(cached, list):
                return cached
        except Exception:
            pass

    today = _ist_today()
    now = time.time()
    if not force_live:
        hit = _cached_expiries(sym, today, now)
        if hit:
            return hit

    seg, scrip = _seg_scrip(symbol)
    res: list[str] = []
    try:
        r = _post("/optionchain/expirylist", {"UnderlyingScrip": scrip, "UnderlyingSeg": seg}, timeout)
        if r.ok:
            res = sorted((r.json() or {}).get("data") or [])
    except DhanChainYield:
        raise
    except Exception:  # noqa: BLE001
        res = []
    if res:
        with _EXP_LOCK:
            _EXP_CACHE[sym] = (today, now, list(res))
        try:
            cache_exps.parent.mkdir(parents=True, exist_ok=True)
            with open(cache_exps, "w") as f:
                json.dump(res, f)
        except Exception:
            pass
        return res
    with _EXP_LOCK:
        hit = _EXP_CACHE.get(sym)
    if hit:
        live = _live_expiries(hit[2], today)
        if live:
            return live
    return []


def _trade_time(cell) -> "datetime | None":
    """``last_trade_time`` ("DD/MM/YYYY HH:MM:SS", IST) as a naive datetime — the feed's own stamp
    for the quote, so freshness can be CHECKED rather than inferred. None if absent/unparseable."""
    from datetime import datetime as _dt
    raw = str((cell or {}).get("last_trade_time") or "").strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return _dt.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def fetch_index_ohlc(symbol: str = "NIFTY", timeout: int = 20, skip_cache: bool = False) -> dict | None:
    """Day OHLC (+ ltp) for the index spot via ``/marketfeed/quote`` — the accurate basis for the
    daily candle (a snapshot-reconstructed high/low understates the true range).

    Returns ``{open, high, low, prev_close, ltp, as_of, vix}`` or None. Best-effort: never raises.

    ⚠ **``ohlc.close`` is the PREVIOUS session's close, not today's** — VERIFIED on a live tape
    (20-Jul-2026 13:18 IST: ltp 24218, open/high/low 24190/24262/24136 all today, close 24334.3 =
    Friday's close). It is therefore returned as ``prev_close``, never ``close``: reading it as a
    current price drew a candle body up to a price that never traded (the 24,300 glitch). Note it
    collapses onto the last price AFTER the session, which is why a % change derived from it is
    only trustworthy while ``as_of`` is today.
    """
    import config
    import json
    from pathlib import Path
    cache_ohlc = Path(f"data/.cache/last_ohlc_{symbol.upper()}.json")
    if not skip_cache and not config.is_market_open() and cache_ohlc.exists():
        try:
            with open(cache_ohlc, "r") as f:
                cached = json.load(f)
            if cached and isinstance(cached, dict):
                # Ensure cache is from today; invalidate stale prior-day cache
                from datetime import datetime, timezone, timedelta
                now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
                as_of = str(cached.get("as_of") or "")
                if as_of and as_of[:10] != now_ist.strftime("%Y-%m-%d"):
                    cached = None
                if cached:
                    return cached
        except Exception:
            pass

    seg = IDX_SEG          # index spot quotes (NIFTY 13, BANKNIFTY 25, SENSEX 51) are on IDX_I
    scrip = _SCRIP.get(symbol.upper(), NIFTY_SCRIP)
    try:
        ids = [scrip] + ([DHAN_VIX_ID] if scrip != DHAN_VIX_ID else [])   # bundle VIX into one call
        r = _post("/marketfeed/quote", {seg: ids}, timeout)
        if not r.ok:
            return None
        seg_d = (r.json() or {}).get("data", {}).get(seg, {})
        # Only the REQUESTED scrip. This used to fall back to `next(iter(seg_d.values()))`, which on
        # a partial response silently returned a DIFFERENT index's OHLC (India VIX rides the same
        # quote) — a wrong day-range for the candle, presented as fact. Fail closed instead.
        cell = seg_d.get(str(scrip))
        if not cell:
            return None
        ohlc = next((cell[k] for k in _OHLC_KEYS if k in cell), {}) or {}
        out = {k: _num(ohlc.get(k)) for k in ("open", "high", "low")}
        out["prev_close"] = _num(ohlc.get("close"))       # NOT today's close — see the docstring
        out["ltp"] = _num(cell.get("last_price") or cell.get("ltp"))
        ts = _trade_time(cell)
        out["as_of"] = ts.strftime("%Y-%m-%d %H:%M:%S") if ts else None
        out["vix"] = _vix_from_cell(seg_d.get(str(DHAN_VIX_ID)))          # India VIX, same quote
        if out and out.get("ltp"):
            try:
                cache_ohlc.parent.mkdir(parents=True, exist_ok=True)
                with open(cache_ohlc, "w") as f:
                    json.dump(out, f)
            except Exception:
                pass
        return out
    except Exception:  # noqa: BLE001
        return None


DHAN_VIX_ID = 21                              # INDIA VIX index on the IDX_I segment (scrip master)


def _vix_from_cell(cell) -> dict | None:
    """{last, change, pct_change} (parse_india_vix shape) from a marketfeed quote cell for VIX.
    VIX ``net_change`` is often 0 in the feed, so change falls back to the intraday move (last-open)."""
    if not cell:
        return None
    last = _num(cell.get("last_price"))
    if last is None:
        return None
    chg = _num(cell.get("net_change")) or None
    if not chg:
        o = _num((cell.get("ohlc") or {}).get("open"))
        chg = (last - o) if o else None
    pct = (chg / (last - chg) * 100.0) if (chg and last and (last - chg)) else None
    return {"last": last, "change": chg, "pct_change": pct}


def fetch_india_vix(timeout: int = 15) -> dict | None:
    """Standalone live India VIX (IDX_I:21) via the marketfeed quote. Prefer the VIX that
    ``fetch_index_ohlc`` bundles into ITS quote (one call) — this is the fallback."""
    try:
        r = _post("/marketfeed/quote", {IDX_SEG: [DHAN_VIX_ID]}, timeout)
        if not r.ok:
            return None
        return _vix_from_cell((r.json() or {}).get("data", {}).get(IDX_SEG, {}).get(str(DHAN_VIX_ID)))
    except Exception:  # noqa: BLE001
        return None


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# --- live index FUTURES (near-month levels + aggregate across serial months) ----------
_FUT_CACHE: dict = {}       # symbol -> {day, seg, ids (near->far), near_expiry}


_OPT_CACHE: dict = {}                     # (symbol, expiry_iso) -> {day, seg, expiry, by_strike:{K:{CE:id,PE:id}}}


def _option_contracts(symbol: str = "NIFTY", expiry_iso: str | None = None) -> dict:
    """securityIds for the requested (or NEAREST) expiry index options of ``symbol``, indexed by strike, from the
    Dhan scrip master — CACHED per day (the master is a ~30MB download).

    This is what makes a **targeted** 2-contract quote possible: with the ids in hand, one
    ``/marketfeed/quote`` returns OI + premium for exactly the strikes being watched, instead of
    pulling the whole chain (4 throttled calls, ~12s) just to read two rows.

    Returns {day, seg, expiry, by_strike: {strike: {"CE": id, "PE": id}}}; empty on any failure.
    """
    import datetime as _dt
    today = _dt.date.today().isoformat()
    cache_key = (symbol.upper(), str(expiry_iso or ""))
    c = _OPT_CACHE.get(cache_key)
    if c and c.get("day") == today and (expiry_iso is None or c.get("expiry") == expiry_iso):
        return c
    out = {"day": today, "seg": None, "expiry": None, "by_strike": {}}
    try:
        import pandas as pd
        from data.dhan import load_scrip_master
        df = load_scrip_master()
        if df is None:
            return out
        o = df[df["SEM_INSTRUMENT_NAME"] == "OPTIDX"].copy()
        # the tradable name lives in SEM_CUSTOM_SYMBOL ("NIFTY 21 JUL 24200 CALL"); SM_SYMBOL_NAME
        # is blank for index options, so match on the custom symbol's leading token.
        o["root"] = o["SEM_CUSTOM_SYMBOL"].astype(str).str.split().str[0].str.upper()
        o = o[o["root"] == symbol.upper()]
        o["exp"] = pd.to_datetime(o["SEM_EXPIRY_DATE"], errors="coerce")
        o = o[o["exp"].dt.date >= _dt.date.today()]
        if o.empty:
            _OPT_CACHE[cache_key] = out
            return out
        if expiry_iso:
            req_d = pd.Timestamp(expiry_iso).date()
            avail = sorted({d for d in o["exp"].dt.date.dropna().unique()})
            # Exact match if present, else closest expiry >= req_d (handles NSE holiday shifts)
            if req_d in avail:
                exp_d = req_d
            else:
                after = [d for d in avail if d >= req_d]
                exp_d = after[0] if after else avail[-1]
        else:
            exp_d = o["exp"].min().date()
        n = o[o["exp"].dt.date == exp_d]
        out["seg"] = f"{str(n.iloc[0]['SEM_EXM_EXCH_ID']).upper()}_FNO"
        out["expiry"] = exp_d.isoformat()
        by: dict = {}
        for r in n.itertuples(index=False):
            try:
                k = float(r.SEM_STRIKE_PRICE)
            except (TypeError, ValueError):
                continue
            side = str(r.SEM_OPTION_TYPE).upper()
            if side in ("CE", "PE"):
                by.setdefault(k, {})[side] = int(r.SEM_SMST_SECURITY_ID)
        out["by_strike"] = by
    except Exception:  # noqa: BLE001
        pass
    _OPT_CACHE[cache_key] = out
    return out


def fetch_option_quotes(symbol: str, strikes, expiry_iso: str | None = None,
                        timeout: int = 15) -> dict | None:
    """OI + premium for a FEW specific strikes in ONE ``/marketfeed/quote`` call (~0.5s), instead of
    the whole option chain (one throttled ``/optionchain`` call per expiry, ~12s total).

    Built for the gamma blast, which only ever watches 2-3 strikes: the anchored ATM plus the wall
    one strike ahead. That makes a ~10s OI/premium cadence affordable — the score's *fuel* reading
    (writer covering + premium expansion) no longer has to sit at the chain's 1-5 min beat.

    Verified live (20-Jul-2026): an NSE_FNO quote for two option ids returns ``oi`` in SHARES
    (7,129,460 = 109,684 lots × 65). This helper converts OI to lots before returning so it
    matches the chain snapshot. Also returns last_price / as_of.
    """
    c = _option_contracts(symbol, expiry_iso)
    if not c.get("seg") or not c.get("by_strike"):
        return None
    ids, where = [], {}
    for k in strikes:
        pair = c["by_strike"].get(float(k)) or {}
        for side in ("CE", "PE"):
            sid = pair.get(side)
            if sid:
                ids.append(sid)
                where[str(sid)] = (float(k), side)
    if not ids:
        return None
    try:
        r = _post("/marketfeed/quote", {c["seg"]: ids}, timeout)
        if not r.ok:
            return None
        cells = (r.json() or {}).get("data", {}).get(c["seg"], {})
        out: dict = {"as_of": None, "expiry": c["expiry"]}
        try:
            import config as _cfg
            lot = int(_cfg.get_index(symbol).lot_size)
        except Exception:
            lot = 1
        for sid, cell in cells.items():
            if sid not in where or not cell:
                continue
            k, side = where[sid]
            row = out.setdefault(k, {})
            pre = "call" if side == "CE" else "put"
            row[f"{pre}_oi"] = oi_shares_to_lots(_num(cell.get("oi")), lot)
            row[f"{pre}_ltp"] = _num(cell.get("last_price"))
            ts = _trade_time(cell)
            if ts:
                out["as_of"] = ts.strftime("%Y-%m-%d %H:%M:%S")
        return out if len(out) > 2 else None
    except Exception:  # noqa: BLE001
        return None


def _future_contracts(symbol: str = "NIFTY") -> dict:
    """Serial-month index-futures securityIds + the F&O segment for ``symbol`` (NSE_FNO for
    NIFTY/BankNifty, BSE_FNO for SENSEX), resolved from the Dhan scrip master and CACHED per day
    (the master is a ~30MB download). Returns {seg, ids (near→far, ≤3), near_expiry}; empty ids
    if none are current. Best-effort — never raises."""
    import datetime as _dt
    today = _dt.date.today().isoformat()
    c = _FUT_CACHE.get(symbol)
    if c and c.get("day") == today:
        return c
    out = {"day": today, "seg": None, "ids": [], "near_expiry": None}
    try:
        from data.dhan import load_scrip_master
        import pandas as pd
        df = load_scrip_master()
        if df is None:
            return out
        f = df[(df["SEM_INSTRUMENT_NAME"] == "FUTIDX")
               & (df["SEM_TRADING_SYMBOL"].astype(str).str.upper().str.startswith(symbol.upper() + "-"))].copy()
        f["exp"] = pd.to_datetime(f["SEM_EXPIRY_DATE"], errors="coerce")
        f = f[f["exp"].dt.date >= _dt.date.today()].sort_values("exp")
        if not f.empty:
            out["seg"] = f"{str(f.iloc[0]['SEM_EXM_EXCH_ID']).upper()}_FNO"
            out["ids"] = [int(x) for x in f["SEM_SMST_SECURITY_ID"].tolist()][:3]
            out["near_expiry"] = f.iloc[0]["exp"].date().isoformat()
            _FUT_CACHE[symbol] = out
    except Exception:  # noqa: BLE001
        pass
    return out


def fetch_futures_dhan(symbol: str = "NIFTY", timeout: int = 20) -> dict | None:
    """Live index-futures record from Dhan — near-month levels + AGGREGATE across serial months
    (rollover-netted), in the SAME shape as ``data.nse.parse_futures_live`` so it drops straight
    into ``capture_futures_snapshot``: {symbol, expiry, price, change, oi, volume, agg_oi, agg_vol,
    spot}. Best-effort None on any failure (incl. a transient 429)."""
    c = _future_contracts(symbol)
    if not c["ids"] or not c["seg"]:
        return None
    try:
        r = _post("/marketfeed/quote", {c["seg"]: c["ids"]}, timeout)
        if r.status_code == 429:                 # quote rate-limit — brief backoff, one retry
            import time as _t
            _t.sleep(1.1)
            r = _post("/marketfeed/quote", {c["seg"]: c["ids"]}, timeout)
        if not r.ok:
            return None
        d = (r.json() or {}).get("data", {}).get(c["seg"], {})
        cells = [d.get(str(i)) for i in c["ids"] if d.get(str(i))]
        near = d.get(str(c["ids"][0]))
        if not near or not cells:
            return None
        price = _num(near.get("last_price"))
        chg = _num(near.get("net_change")) or None
        if not chg and price is not None:                      # VIX-style fallback: vs day open
            o = _num((near.get("ohlc") or {}).get("open"))
            chg = (price - o) if o else None

        def _sum(k):
            vals = [v for v in (_num(x.get(k)) for x in cells) if v is not None]
            return sum(vals) if vals else None

        return {"symbol": symbol, "expiry": c["near_expiry"], "price": price, "change": chg,
                "oi": _num(near.get("oi")), "volume": _num(near.get("volume")),
                "agg_oi": _sum("oi"), "agg_vol": _sum("volume"), "spot": None}
    except Exception:  # noqa: BLE001
        return None


def _ddmmyyyy(iso: str) -> str:
    """Dhan expiry 'YYYY-MM-DD' -> 'DD-MM-YYYY' (a format data.nse._parse_nse_date accepts)."""
    y, m, d = iso.split("-")
    return f"{d}-{m}-{y}"


def _side_greeks(side: dict) -> dict[str, float]:
    """Copy Dhan ``greeks`` onto the NSE-shaped side dict when present and finite.

    Live ``/v2/optionchain`` returns ``greeks.delta|theta|vega`` (and gamma). The
    cockpit Options Analytics 25Δ skew needs ``delta`` on ``dash.contracts``;
    without this pass-through the badge stays ``insufficient data`` even when IV
    is live (13-Nov session). Missing/zero-absent greeks are omitted — never invented.
    """
    raw = side.get("greeks") if isinstance(side, dict) else None
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for key in ("delta", "theta", "vega"):
        v = _num(raw.get(key))
        if v is None:
            continue
        out[key] = float(v)
    return out


def _to_nse_rows(dhan_json: dict, expiry_iso: str, lot_size: int = 1) -> tuple[list[dict], float | None]:
    """One Dhan chain response -> NSE-shaped rows for ONE expiry + the underlying spot.

    RAISES ValueError if the documented structure (an ``oc`` strike map + a spot) is absent, so
    a shape mismatch fails loud (→ NSE fallback) instead of silently emitting empty/wrong levels.
    """
    data = (dhan_json or {}).get("data") or {}
    oc = next((data[k] for k in _OC_KEYS if isinstance(data.get(k), dict)), None)
    spot = next((data[k] for k in _SPOT_KEYS if data.get(k) is not None), None)
    if not oc or spot is None:
        raise ValueError(f"Dhan chain missing oc/spot (keys={sorted(data)[:12]}) — shape mismatch")
    spot = _num(spot)
    if spot is None or spot <= 0:
        spot = None          # a non-positive underlying last_price is a bad tick, not a spot
    exp = _ddmmyyyy(expiry_iso)
    rows: list[dict] = []
    for strike_key, cell in oc.items():
        try:
            strike = float(strike_key)
        except (TypeError, ValueError):
            continue
        for side_key, nse_side in (("ce", "CE"), ("pe", "PE")):
            s = cell.get(side_key) or {}
            if not s:
                continue
            oi = oi_shares_to_lots(_num(s.get(_F["oi"])), lot_size)
            poi = oi_shares_to_lots(_num(s.get(_F["prev_oi"])), lot_size)
            ltp = _num(s.get(_F["ltp"]))
            pclose = _num(s.get(_F["prev_close"]))
            side_payload = {
                "openInterest": oi or 0.0,
                "changeinOpenInterest": (oi - poi) if (oi is not None and poi is not None) else 0.0,
                "totalTradedVolume": _num(s.get(_F["volume"])) or 0.0,
                "impliedVolatility": _num(s.get(_F["iv"])) or 0.0,   # PERCENT (parser /100)
                "lastPrice": ltp,
                "buyPrice1": _num(s.get(_F["bid"])),                 # true bid/ask -> mid downstream
                "sellPrice1": _num(s.get(_F["ask"])),
                "change": (ltp - pclose) if (ltp is not None and pclose is not None) else None,
                "strikePrice": strike,
                "expiryDate": exp,
            }
            side_payload.update(_side_greeks(s))
            rows.append({
                "strikePrice": strike,
                "expiryDate": exp,
                nse_side: side_payload,
            })
    return rows, spot


def fetch_chain(symbol: str = "NIFTY", expiries: list[str] | None = None,
                max_expiries: int | None = None, timeout: int = 30, hi: bool = False,
                force_live: bool = False) -> dict:
    """LIVE Dhan pull assembled into ONE NSE-shaped ``{records:{data, underlyingValue}}`` payload
    (drop-in for ``data.nse.fetch_chain``). Fetches each in-window expiry's chain (throttled to
    the 1-req/3s limit) and merges the rows. Bounds the expiry set to the next monthly by default
    (``0dte_to_next_monthly``); pass ``expiries`` (YYYY-MM-DD) or ``max_expiries`` to override.

    ``hi=True`` marks a time-critical caller (the 10s gamma-blast lane): it takes the next slot on
    the shared rate gate ahead of the window fetcher's back-to-back expiry calls, which would
    otherwise starve a 10s beat to ~20s.

    RAISES on no usable data so ``data_access`` falls back to NSE. A pull whose
    every expiry is HTTP 429 is retried once, after the gate has backed off.
    A second 429 raises ``DhanRateLimit`` and must not be served as an NSE book
    (8 Dec: 152 Nifty 429s were scraped and readiness stayed ready).

    Off-market, a chain file already on disk is returned and Dhan is not called.
    ``force_live`` skips that file. Only the explicit sync sets it: the sidebar
    button, the 06:30 IST run, and saving a new session token.
    """
    import config
    import json
    from pathlib import Path
    # Isolate 1-expiry (current_week/0dte) off-market cache from multi-expiry (2..4) caches.
    suffix = f"_{int(max_expiries)}" if (max_expiries is not None and int(max_expiries) == 1) else ""
    cache_file = Path(f"data/.cache/last_chain_{symbol.upper()}{suffix}.json")
    if not force_live and not config.is_market_open() and cache_file.exists():
        try:
            with open(cache_file, "r") as f:
                cached = json.load(f)
            if cached and "records" in cached:
                return cached
        except Exception:
            pass

    seg, scrip = _seg_scrip(symbol)
    exps = expiries or _window_expiries(symbol, max_expiries, force_live=force_live)
    if not exps:
        raise RuntimeError("Dhan returned no expiries (token/entitlement?) — falling back")

    merged: list[dict] = []
    spot = None
    errors: list[str] = []

    def _take(expiry: str) -> None:
        nonlocal spot
        r = _post("/optionchain", {"UnderlyingScrip": scrip, "UnderlyingSeg": seg, "Expiry": expiry},
                  timeout, hi=hi)
        if not r.ok:
            errors.append(f"{expiry}: HTTP {r.status_code}")
            return
        lot = int(config.get_index(symbol).lot_size)
        rows, sp = _to_nse_rows(r.json(), expiry, lot_size=lot)
        merged.extend(rows)
        spot = spot or sp

    def _pull(expiries: list[str]) -> None:
        for expiry in expiries:
            try:
                _take(expiry)
            except DhanChainYield:
                raise
            except Exception as ex:  # noqa: BLE001
                errors.append(f"{expiry}: {type(ex).__name__} {str(ex)[:120]}")

    _pull(exps)
    # The gate already pushed the next slot out. Spend that slot on the same
    # expiries once. Do this only when every miss was a 429, so a real outage
    # still fails on the first pass.
    if not merged and errors and all(err.endswith("HTTP 429") for err in errors):
        again = [err.split(":", 1)[0] for err in errors]
        errors = []
        _pull(again)
        if not merged and errors and all(err.endswith("HTTP 429") for err in errors):
            raise DhanRateLimit(f"Dhan chain rate-limited (HTTP 429). errors: {errors}")
    if not merged:
        raise RuntimeError(f"Dhan chain produced no data. errors: {errors or 'empty'}")
    spot_source = "dhan_chain"
    if spot is None:
        spot, spot_source = _substitute_chain_spot(symbol)
        if spot is None:
            raise RuntimeError(
                f"Dhan {symbol.upper()} chain spot missing or <= 0 and no fresh index quote "
                f"to substitute. errors: {errors or 'none'}"
            )
        try:
            from app.obs import event
            event(
                "dhan.chain_spot_substituted",
                level="WARNING",
                ok=False,
                workflow=f"chain.{symbol.upper()}",
                symbol=symbol.upper(),
                spot=spot,
                spot_source=spot_source,
            )
        except Exception:
            pass
    res = {"records": {"data": merged, "underlyingValue": spot, "spotSource": spot_source}}
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        with open(cache_file, "w") as f:
            json.dump(res, f)
    except Exception:
        pass
    return res


def _stamped_today(as_of: Any) -> bool:
    """True only for a parseable timestamp stamped on today's IST date."""
    from datetime import datetime, timedelta, timezone
    text = str(as_of or "")
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
    return len(text) >= 10 and text[:10] == today


def _substitute_chain_spot(symbol: str) -> tuple[float | None, str | None]:
    """A live index spot for a chain whose own underlying price is missing or <= 0.

    The fresh WS tick first (memory, <= ``STALE_AFTER_S`` old), then the live
    ``/marketfeed/quote`` for the same index. A price stamped on another day, or
    carrying no stamp at all, is refused: the store's write time says when the tick
    was cached, not when it traded.
    Returns ``(None, None)`` when neither is usable, so the caller fails loud."""
    try:
        from app import spot_ticker
        tick = spot_ticker.latest(symbol.upper()) or {}
        ltp = _num(tick.get("ltp"))
        if ltp is not None and ltp > 0 and _stamped_today(tick.get("as_of")):
            return ltp, "ws_tick"
    except Exception:  # noqa: BLE001 - ingest runs without the WS store
        pass
    quote = fetch_index_ohlc(symbol, skip_cache=True) or {}
    ltp = _num(quote.get("ltp"))
    if ltp is None or ltp <= 0 or not _stamped_today(quote.get("as_of")):
        return None, None
    return ltp, "index_quote"


def _window_expiries(symbol: str, max_expiries: int | None, force_live: bool = False) -> list[str]:
    """Near-dated Dhan expiries to fetch. Bounded by a DAY horizon (calendar-agnostic — works for
    NSE-Tuesday, BankNifty-monthly AND BSE-Thursday SENSEX alike) and capped in count, since the
    exp-weighting means far expiries barely move the levels and each call costs ≥3s."""
    from datetime import date, timedelta
    exps = fetch_expiry_list(symbol, force_live=force_live)
    if not exps:
        return []
    horizon = (date.today() + timedelta(days=_HORIZON_DAYS)).isoformat()
    win = [e for e in exps if e <= horizon] or exps[:1]
    return win[:(max_expiries or _MAX_EXPIRIES)]


def ping(symbol: str = "NIFTY") -> dict:
    """Quick live health check for the UI: does the token reach the Data API and see the chain?
    Returns {ok, expiries, spot, error} — never raises."""
    try:
        exps = fetch_expiry_list(symbol)
        if not exps:
            return {"ok": False, "expiries": 0, "spot": None,
                    "error": "no expiries (token expired / Data API not subscribed?)"}
        seg, scrip = _seg_scrip(symbol)
        r = _post("/optionchain", {"UnderlyingScrip": scrip, "UnderlyingSeg": seg, "Expiry": exps[0]})
        if not r.ok:
            return {"ok": False, "expiries": len(exps), "spot": None,
                    "error": f"chain HTTP {r.status_code}"}
        import config as _cfg
        _, spot = _to_nse_rows(r.json(), exps[0], lot_size=int(_cfg.get_index(symbol).lot_size))
        return {"ok": True, "expiries": len(exps), "spot": spot, "error": None}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "expiries": 0, "spot": None, "error": f"{type(e).__name__}: {str(e)[:150]}"}

#!/usr/bin/env python3
"""Read-only quote sampler: per-contract bid, ask and last-trade time, nearest expiry.

Why this exists: the option-chain endpoint carries no per-contract time, so the journal
cannot tell a stale premium from a fresh one. The marketfeed quote endpoint does carry one
(``last_trade_time``) and returns five levels of depth. This job samples ATM +/- ATM_WINDOW
strikes on the nearest expiry once a minute, with the index quote in the same request, and
writes its own journal.

It does NOT touch the live ingest. Quota: one request per cycle (index + options in one
body). A 429 or any non-200 skips that cycle and is logged. The first cycle after start uses
an index-only request to find the centre strike.

Decision-support data capture only. Writes only under data/journal/quote_sampler/.

    python3 scripts/quote_sampler.py --loop          # session hours, every 60 s
    python3 scripts/quote_sampler.py --once --ignore-session   # one cycle, for testing
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

log = logging.getLogger("quote_sampler")

SYMBOL = "NIFTY"
ATM_WINDOW = 10          # strikes either side of the centre
QUOTE_SPACING_S = 3.0    # pause between the index-only and combined quote requests
STRIKE_STEP = 50.0
INTERVAL_S = 60
OUT_DIR = ROOT / "data" / "journal" / "quote_sampler" / SYMBOL
IST = timezone(timedelta(hours=5, minutes=30))

FIELDS = [
    "ts_utc", "ts_ist", "index_ltp", "index_last_trade_time",
    "expiry", "strike", "side",
    "bid", "bid_qty", "ask", "ask_qty", "mid", "src",
    "last_price", "last_trade_time", "oi",
]


def _pos(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _level(depth, side: str):
    """Top-of-book price and quantity for side 'buy' (bid) or 'sell' (ask). None when unquoted."""
    levels = (depth or {}).get(side) or []
    if not levels:
        return None, None
    top = levels[0] or {}
    price = _pos(top.get("price"))
    qty = top.get("quantity")
    return price, (int(qty) if qty not in (None, "") else None)


def ids_for(contracts: dict, centre: float, window: int = ATM_WINDOW,
            step: float = STRIKE_STEP) -> tuple[list[int], dict]:
    """Security ids for strikes within ``window`` steps of ``centre``.
    Returns (ids, where) with where[str(id)] = (strike, 'CE'|'PE')."""
    by = contracts.get("by_strike") or {}
    ids, where = [], {}
    for strike in sorted(by):
        if abs(strike - centre) > window * step + 1e-9:
            continue
        for side in ("CE", "PE"):
            sid = (by[strike] or {}).get(side)
            if sid:
                ids.append(int(sid))
                where[str(sid)] = (float(strike), side)
    return ids, where


def parse_response(payload: dict, seg: str, index_seg: str, index_scrip: int,
                   where: dict, ts_utc: str, ts_ist: str, expiry: str) -> tuple[float | None, list[dict]]:
    """Turn one marketfeed/quote response into (index_ltp, option rows).
    Missing or zero prices stay None. Nothing is invented."""
    data = (payload or {}).get("data") or {}
    idx = ((data.get(index_seg) or {}).get(str(index_scrip))) or {}
    index_ltp = _pos(idx.get("last_price"))
    index_ltt = idx.get("last_trade_time") or ""

    rows = []
    for sid, cell in (data.get(seg) or {}).items():
        if sid not in where:
            continue
        strike, side = where[sid]
        cell = cell or {}
        depth = cell.get("depth")
        bid, bid_qty = _level(depth, "buy")
        ask, ask_qty = _level(depth, "sell")
        mid = round((bid + ask) / 2.0, 4) if bid and ask else None
        last = _pos(cell.get("last_price"))
        src = "mid" if mid is not None else ("last" if last is not None else "")
        rows.append({
            "ts_utc": ts_utc, "ts_ist": ts_ist, "index_ltp": index_ltp,
            "index_last_trade_time": index_ltt, "expiry": expiry,
            "strike": strike, "side": side,
            "bid": bid, "bid_qty": bid_qty, "ask": ask, "ask_qty": ask_qty,
            "mid": mid, "src": src, "last_price": last,
            "last_trade_time": cell.get("last_trade_time") or "",
            "oi": cell.get("oi"),
        })
    return index_ltp, rows


def append_rows(rows: list[dict], day: str, directory: Path = OUT_DIR) -> Path | None:
    if not rows:
        return None
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{day}.csv"
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)
    return path


def cycle(state: dict, dl, now: datetime, directory: Path = OUT_DIR,
          pause_s: float = QUOTE_SPACING_S) -> int:
    """One sampling cycle. Returns the number of option rows written (0 on skip).
    ``pause_s`` spaces the index-only request from the combined request: back-to-back quote
    calls drew a 429 in the live check."""
    contracts = dl._option_contracts(SYMBOL)
    seg = contracts.get("seg")
    expiry = contracts.get("expiry") or ""
    if not seg or not contracts.get("by_strike"):
        log.warning("no option contracts resolved; cycle skipped")
        return 0

    index_seg, index_scrip = dl.IDX_SEG, dl.NIFTY_SCRIP
    centre = state.get("centre")
    index_called = False
    if centre is None:
        # First cycle: index only, to find the centre strike.
        index_called = True
        r = dl._post("/marketfeed/quote", {index_seg: [index_scrip]}, 20)
        if not r.ok:
            log.warning("index quote HTTP %s; cycle skipped", r.status_code)
            return 0
        spot = _pos(((r.json().get("data") or {}).get(index_seg) or {})
                    .get(str(index_scrip), {}).get("last_price"))
        if spot is None:
            log.warning("index quote had no price; cycle skipped")
            return 0
        centre = round(spot / STRIKE_STEP) * STRIKE_STEP
        state["centre"] = centre

    ids, where = ids_for(contracts, centre)
    body = {index_seg: [index_scrip], seg: ids}
    if index_called and pause_s > 0:
        time.sleep(pause_s)
    r = dl._post("/marketfeed/quote", body, 20)
    if not r.ok:
        log.warning("quote HTTP %s; cycle skipped (quota or outage)", r.status_code)
        return 0

    ts_utc = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ts_ist = now.astimezone(IST).strftime("%H:%M")
    index_ltp, rows = parse_response(r.json(), seg, index_seg, index_scrip, where,
                                     ts_utc, ts_ist, expiry)
    if index_ltp is not None:
        state["centre"] = round(index_ltp / STRIKE_STEP) * STRIKE_STEP
    day = now.astimezone(IST).strftime("%Y-%m-%d")
    append_rows(rows, day, directory)
    return len(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--loop", action="store_true", help="run until stopped")
    ap.add_argument("--once", action="store_true", help="one cycle, then exit")
    ap.add_argument("--ignore-session", action="store_true",
                    help="sample even outside NSE session hours (testing)")
    ap.add_argument("--interval", type=int, default=INTERVAL_S)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    from app.timeseries import in_nse_session
    from data import dhan_live as dl

    state: dict = {}
    if not (args.loop or args.once):
        ap.error("pass --loop or --once")
    while True:
        now = datetime.now(timezone.utc)
        if args.ignore_session or in_nse_session(now):
            try:
                n = cycle(state, dl, now)
                if n:
                    log.info("wrote %d option rows (centre %s)", n, state.get("centre"))
            except Exception:  # noqa: BLE001 - a bad cycle must not stop the sampler
                log.exception("cycle failed")
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())

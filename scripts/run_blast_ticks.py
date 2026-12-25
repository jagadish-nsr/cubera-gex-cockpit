"""Gamma-blast anchor-strike tick capture — headless driver (P0 of the blast-realtime effort).

On an EXPIRY day it waits to the 13:45 freeze, reads spot, resolves the ATM CALL+PUT (the anchor the
blast fixes), and captures their WS ticks to data/journal/blast_ticks/<SYM>/<day>.csv until the F&O
close. When spot trades through the outer subscribed strike, the next strike on that index's own
step is added. Nifty steps 50, Bank Nifty and Sensex step 100.

  python scripts/run_blast_ticks.py --market-hours            # wait for 13:00 IST, stop at the F&O close
  python scripts/run_blast_ticks.py --any-day --seconds 120   # off-expiry smoke test (skip the expiry gate)
  python scripts/run_blast_ticks.py --symbols NIFTY --freeze 13:00

Only runs on a symbol whose NEAREST option expiry is today (the 0-DTE gate) unless --any-day. Reconnects
on drop; token 24h-capped → repaste data/.dhan_token. Exchange tick time. Sign-free; NEVER auto-executes.

Freeze defaults to 13:00 IST so the tick tape covers the full gamma-blast window (walls roll as
spot moves). Pass --freeze 13:45 to keep the older ATM-fix start."""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

from app.big_money import IST                              # noqa: E402
from app.blast_ticks import BlastTickCollector, next_roll, set_contracts   # noqa: E402
from data.dhan_feed import resolve_blast_set               # noqa: E402
from data.dhan_live import fetch_index_ohlc                # noqa: E402
import config                                             # noqa: E402

CLOSE_MIN = config.FNO_CLOSE_MIN                          # 15:40 from 2026-08-03 (F&O extended)
_LOGF = None


def _print(s: str = "") -> None:
    print(s, flush=True)
    if _LOGF is not None:
        try:
            _LOGF.write(f"{datetime.now(IST):%H:%M:%S} {s}\n"); _LOGF.flush()
        except Exception:  # noqa: BLE001
            pass


# 24-Dec: started 12:55, connected 15:37 with no log line in between. If setup has not finished this
# long after the freeze, every thread's stack goes to the day log (repeating) so the block is named.
_SETUP_STALL_S = 300.0


def _expiry_symbols(symbols: tuple[str, ...], today: str, nearest=None) -> tuple[str, ...]:
    """Symbols whose nearest listed option expiry is ``today``. Scrip master only, no Dhan calls,
    so a non-expiry index never spends a quote or chain call before the expiry one."""
    if nearest is None:
        from data.dhan_feed import nearest_option_expiry as nearest
    due = []
    for sym in symbols:
        exp = nearest(sym)
        if exp == today:
            due.append(sym)
        else:
            _print(f"  {sym}: not an expiry day (nearest expiry {exp}) — skipping. Use --any-day to force.")
    return tuple(due)


def _sleep_until(epoch: float, step_s: float = 15.0) -> None:
    """Wait for wall-clock ``epoch`` in steps of at most ``step_s``, re-reading the clock each step."""
    while (left := epoch - time.time()) > 0:
        time.sleep(min(left, step_s))


def _spot_from_chain(symbol: str):
    """Fallback spot = the option chain's underlyingValue (Dhan-primary, NSE-backup) — the SAME source the
    dashboard levels use, and it works when the index /marketfeed/quote is flaky. Only needs the anchor
    strike, so a slightly stale spot is fine. _fetch_live_chain returns (payload, source, ohlc, note)."""
    try:
        from app.data_access import _fetch_live_chain
        payload, *_ = _fetch_live_chain(config.get_index(symbol), None)
        sp = ((payload or {}).get("records") or {}).get("underlyingValue")
        return float(sp) if sp else None
    except Exception:  # noqa: BLE001
        return None


_MAX_ROLLS = 6


def _maybe_roll(symbol: str, collector) -> str | None:
    """Subscribe one strike further when the anchor pair says spot is through the outer contract."""
    if len(collector.rolled) >= _MAX_ROLLS:
        return None
    calls, puts = [], []
    for contract in collector.contracts.values():
        strike = float(contract["strike"])
        if contract.get("side") == "CE":
            calls.append(strike)
        elif contract.get("side") == "PE":
            puts.append(strike)
    implied = collector.implied_from_anchor()
    roll = next_roll(calls, puts, implied, config.strike_step_for(symbol))
    if roll is None:
        return None
    side, strike = roll
    if (side, float(strike)) in collector.rolled:
        return None
    expiry = next(iter(collector.contracts.values()))["expiry"]
    from data.dhan_feed import resolve_option
    leg = resolve_option(symbol, strike, side, expiry)
    collector.rolled.add((side, float(strike)))
    if not leg:
        return f"{symbol}: no listed {side} {strike:.0f} — left the outer strike as it is"
    leg = dict(leg)
    leg["role"] = "wall_up" if side == "CE" else "wall_dn"
    leg["symbol"] = symbol
    collector.extend({int(leg["security_id"]): leg})
    return f"{symbol}: added {side} {strike:.0f} (anchor parity {implied:.1f})"


def _spot(symbol: str, tries: int = 5):
    """Live spot for the ATM anchor. Retries the cheap index quote (a single 13:45 429 shouldn't kill the
    whole day's capture), then falls back to the option chain's underlyingValue. None only if BOTH fail."""
    for i in range(tries):
        try:
            d = fetch_index_ohlc(symbol)
            if d and d.get("ltp") is not None:
                return float(d["ltp"])
        except Exception as e:  # noqa: BLE001
            _print(f"  spot quote try {i + 1}/{tries} failed: {type(e).__name__}")
        time.sleep(3)
    sp = _spot_from_chain(symbol)                        # fallback: the option chain's underlying
    if sp:
        _print(f"  spot from option chain (index quote unavailable): {sp:.1f}")
        return sp
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="NIFTY")
    ap.add_argument("--freeze", default="13:00",
                    help="HH:MM IST to fix the ATM anchor + start capture (default 13:00 = blast window open)")
    ap.add_argument("--market-hours", action="store_true", help="wait for freeze, stop at the F&O close")
    ap.add_argument("--any-day", action="store_true", help="skip the expiry-day gate (for smoke tests)")
    ap.add_argument("--seconds", type=float, default=0.0, help="stop after N seconds (0 = until 15:30)")
    args = ap.parse_args()
    from app.obs import boot, shutdown
    boot("blast_ticks", loop=True)

    global _LOGF
    if args.market_hours:
        ld = ROOT / "data" / "journal" / "blast_ticks_logs"
        ld.mkdir(parents=True, exist_ok=True)
        _LOGF = open(ld / f"blast-{datetime.now(IST):%Y-%m-%d}.log", "a", encoding="utf-8")

    symbols = tuple(s.strip() for s in args.symbols.split(",") if s.strip())
    hh, mm = (int(x) for x in args.freeze.split(":"))
    now = datetime.now(IST)
    if now.weekday() >= 5:
        _print("Weekend — no session. Nothing to capture.")
        shutdown(ok=True, message="weekend")
        return
    try:
        from data.holidays import is_holiday
        if is_holiday(now.date()):
            _print("Holiday — exchange closed. Nothing to capture.")
            shutdown(ok=True, message="holiday")
            return
    except Exception:
        pass
    freeze_dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    close_dt = now.replace(hour=CLOSE_MIN // 60, minute=CLOSE_MIN % 60, second=0, microsecond=0)

    if not args.any_day:
        symbols = _expiry_symbols(symbols, now.strftime("%Y-%m-%d"))
        if not symbols:
            _print("Nothing to capture (no index expires today).")
            shutdown(ok=True, message="no expiry today")
            return

    if args.market_hours:
        if time.time() >= close_dt.timestamp():
            close_hm = f"{CLOSE_MIN // 60:02d}:{CLOSE_MIN % 60:02d}"
            _print(f"Past {close_hm} IST — session over. Nothing to capture.")
            shutdown(ok=True, message="session over")
            return
        # Pre-warm the Full WS ~45s before the freeze so the first ATM print
        # after 13:00 is not burned on connect/handshake latency.
        wait = freeze_dt.timestamp() - time.time()
        warm_s = 45.0
        if wait > warm_s:
            _print(
                f"Waiting {(wait - warm_s) / 60:.0f} min, then pre-warming WS "
                f"{warm_s:.0f}s before the {args.freeze} freeze (now {now:%H:%M} IST) …"
            )
            _sleep_until(freeze_dt.timestamp() - warm_s)
        elif wait > 0:
            _print(f"Waiting {wait:.0f}s for the {args.freeze} freeze (now {now:%H:%M} IST) …")
            _sleep_until(freeze_dt.timestamp())

    import faulthandler
    if _LOGF is not None:
        faulthandler.dump_traceback_later(_SETUP_STALL_S, repeat=True, file=_LOGF)
    today = datetime.now(IST).strftime("%Y-%m-%d")
    stop_at = (time.time() + args.seconds) if args.seconds else (close_dt.timestamp() if args.market_hours else None)

    collectors = []
    for sym in symbols:
        sp = _spot(sym)
        if sp is None:
            _print(f"  {sym}: no spot — skipping."); continue
        bset = resolve_blast_set(sym, sp)
        if not bset:
            _print(f"  {sym}: could not resolve an ATM set — skipping."); continue
        if not args.any_day and bset["expiry"] != today:
            _print(f"  {sym}: not an expiry day (nearest expiry {bset['expiry']}) — skipping. "
                   f"Use --any-day to force."); continue
        col = BlastTickCollector(set_contracts(bset)).start()
        collectors.append((sym, col))
        wu = bset["wall_up"]["strike"] if bset.get("wall_up") else "—"
        wd = bset["wall_dn"]["strike"] if bset.get("wall_dn") else "—"
        _print(f"  {sym}: capturing anchor {bset['strike']:.0f} CE/PE + walls (up {wu} CE / dn {wd} PE) "
               f"exp {bset['expiry']} (spot {sp:.1f})")
    faulthandler.cancel_dump_traceback_later()

    if not collectors:
        _print("Nothing to capture (no expiry symbol / no spot / no pair).")
        shutdown(ok=False, message="nothing to capture")
        return

    last_beat = 0.0
    try:
        while any(c.alive() for _, c in collectors) and (stop_at is None or time.time() < stop_at):
            time.sleep(2.0)
            if time.time() - last_beat >= 60:
                for sym, c in collectors:
                    rolled = _maybe_roll(sym, c)
                    if rolled:
                        _print(f"  · {rolled}")
                    s = c.status
                    _print(f"  · {datetime.now(IST):%H:%M} {sym} · {'live' if s.connected else (s.error or 'connecting')} "
                           f"· {s.n_ticks} ticks · CE/PE {s.per_side.get('CE', 0)}/{s.per_side.get('PE', 0)}")
                last_beat = time.time()
    except KeyboardInterrupt:
        _print("\n  stopped by user.")
    finally:
        for _, c in collectors:
            c.stop()
        time.sleep(1.5)
        shutdown(ok=True, message="stopped")
    for sym, c in collectors:
        _print(f"  done — {sym}: {c.status.n_ticks} ticks "
               f"(CE {c.status.per_side.get('CE', 0)} / PE {c.status.per_side.get('PE', 0)})"
               f"{'  · last error: ' + c.status.error if c.status.error else ''}")


if __name__ == "__main__":
    main()

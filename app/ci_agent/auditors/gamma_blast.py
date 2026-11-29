"""W9 gamma blast / expiry day: tick capture and the per-minute blast journal.

Applies only on a confirmed expiry day. The expiry rule is the CLAUDE.md one:
Nifty Tuesday, Sensex Thursday, Bank Nifty last Tuesday; a holiday rolls the
expiry back to the previous trading day. Weekday lookup is by exact symbol, never
by substring.

Sources: ``blast_ticks/<SYM>/<date>.csv`` and ``gamma_blast_dhan/<SYM>/<date>.csv``.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Callable, Optional

from .base import AuditContext, AuditResult, NOT_APPLICABLE, SourceMissing, fmt_min, hhmm_to_min, read_csv_rows

WORKFLOW = "gamma_blast"
TITLE = "Gamma blast (expiry day)"

# (weekday Mon=0, monthly_only). Mirrors app/verify_exchange.py EXPECTED_EXPIRY.
EXPIRY_RULE = {"NIFTY": (1, False), "BANKNIFTY": (1, True), "SENSEX": (3, False)}
WINDOW_START_MIN = 13 * 60
WINDOW_END_MIN = 15 * 60 + 45
TICKS_FIRST_BY_MIN = 13 * 60 + 15
TICKS_LAST_AFTER_MIN = 15 * 60 + 20
MIN_TICKS = 500


def _is_trading_day(d: date) -> bool:
    from data.holidays import is_trading_day
    return is_trading_day(d)


def _last_weekday_of_month(d: date, weekday: int) -> date:
    nxt = date(d.year + (d.month == 12), (d.month % 12) + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _effective(nominal: date, is_trading: Callable[[date], bool]) -> date:
    d = nominal
    while not is_trading(d):
        d -= timedelta(days=1)
    return d


def expiry_symbols(day: date, is_trading: Optional[Callable[[date], bool]] = None) -> list:
    """Symbols whose expiry settles on ``day`` (holiday roll-back applied)."""
    is_trading = is_trading or _is_trading_day
    out = []
    for sym, (weekday, monthly_only) in EXPIRY_RULE.items():
        for offset in range(0, 6):  # a nominal date up to 5 days later can roll back onto ``day``
            cand = day + timedelta(days=offset)
            if cand.weekday() != weekday:
                continue
            if monthly_only and cand != _last_weekday_of_month(cand, weekday):
                continue
            if _effective(cand, is_trading) == day:
                out.append(sym)
                break
    return out


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    syms = expiry_symbols(ctx.day)
    r.metrics["expiry_symbols"] = syms
    if not syms:
        r.verdict = NOT_APPLICABLE
        r.notes.append("not an expiry day for any index")
        return r

    per = {}
    for sym in syms:
        s = {}
        try:
            rows = read_csv_rows(ctx.journal / "blast_ticks" / sym / f"{ctx.session_date}.csv")
            mins = [m for m in (hhmm_to_min(x.get("time_ist")) for x in rows) if m is not None]
            s.update({"ticks": len(rows), "first": fmt_min(min(mins)) if mins else "-",
                      "last": fmt_min(max(mins)) if mins else "-"})
            if mins and (min(mins) < WINDOW_START_MIN - 60 or max(mins) > WINDOW_END_MIN):
                r.add(category="data-truth", key=f"tick-clock-shift-{sym}", severity="P1",
                      title=f"{sym} blast ticks carry times outside the session ({s['first']}-{s['last']})",
                      evidence=s, files=["app/blast_ticks.py"], checks=["exchange LTT epoch is not UTC"])
            elif len(rows) < MIN_TICKS or (mins and (min(mins) > TICKS_FIRST_BY_MIN or max(mins) < TICKS_LAST_AFTER_MIN)):
                r.add(category="completeness", key=f"ticks-partial-{sym}", severity="P2",
                      title=f"{sym} expiry-day tick capture is partial ({len(rows)} ticks, {s['first']}-{s['last']})",
                      evidence=s, files=["app/blast_ticks.py"])
        except SourceMissing:
            s["ticks"] = None
            r.add(category="completeness", key=f"ticks-missing-{sym}", severity="P1" if ctx.is_session_day else "P3",
                  title=f"No expiry-day blast ticks recorded for {sym}", evidence={"symbol": sym},
                  files=["app/blast_ticks.py"])
        try:
            rows = read_csv_rows(ctx.journal / "gamma_blast_dhan" / sym / f"{ctx.session_date}.csv")
            stamps = {x.get("timestamp_utc") for x in rows}
            s["blast_minutes"] = len(stamps)
        except SourceMissing:
            s["blast_minutes"] = None
            r.notes.append(f"no gamma_blast_dhan journal for {sym} (not recorded for this index)")
        per[sym] = s
    r.metrics["capture"] = per
    return r.finalize()

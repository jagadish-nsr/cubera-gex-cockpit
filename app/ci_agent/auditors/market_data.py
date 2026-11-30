"""W2 market data: the 5-minute timeseries tape and the per-strike OI journal.

Sources: ``data/journal/timeseries/<SYM>/<date>.csv`` and
``data/journal/oi_strikes_dhan/<SYM>/<date>.csv``. These are what history, replay
and every later backtest read, so a hole here is a hole in the evidence base.
"""
from __future__ import annotations

import collections

from .base import (CLOSE_MIN, OPEN_MIN, AuditContext, AuditResult, SourceMissing, fmt_min,
                   hhmm_to_min, max_gap_min, no_data, read_csv_rows)

WORKFLOW = "market_data"
TITLE = "Market data tape"
SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX")

TAPE_STEP_MIN = 5
EXPECTED_TAPE_ROWS = (CLOSE_MIN - OPEN_MIN) // TAPE_STEP_MIN + 1   # 09:15..15:30 inclusive = 76
# Measured: a healthy day (25-Nov, 27-Nov) writes 44-52 rows, not 76, because the logger
# skips ticks under load. The floor is set from that, so a 33-row day (26-Nov) fails.
TAPE_COMPLETE_FRAC = 0.5
TAPE_LAST_MIN = 15 * 60 + 10       # last tape row must be at or after 15:10
TAPE_MAX_GAP_MIN = 25
OI_TOTAL_JUMP = 5.0                # common strikes whose summed OI moves by more than 5x between snapshots
MIN_COMMON_STRIKES = 5
PARTIAL_FRAC = 0.5                 # a snapshot with under half the usual strikes is partial
PARTIAL_SHARE_MAX = 0.05


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    ts_dir = ctx.journal / "timeseries"
    if not ts_dir.is_dir():
        return no_data(r, "data/journal/timeseries missing", files=["scripts/log_timeseries.py"]).finalize()

    tape = {}
    for sym in SYMBOLS:
        try:
            rows = read_csv_rows(ts_dir / sym / f"{ctx.session_date}.csv")
        except SourceMissing:
            tape[sym] = None
            if ctx.is_session_day:
                r.add(category="completeness", key=f"tape-missing-{sym}", severity="P1",
                      title=f"No timeseries tape for {sym} on a session day",
                      evidence={"symbol": sym}, files=["scripts/log_timeseries.py"])
            continue
        tape[sym] = _tape_stats(rows)
        _judge_tape(r, sym, tape[sym])
    r.metrics["tape"] = {k: v for k, v in tape.items()}

    oi = {}
    for sym in SYMBOLS:
        try:
            oi[sym] = _oi_stats(read_csv_rows(ctx.journal / "oi_strikes_dhan" / sym / f"{ctx.session_date}.csv"))
        except SourceMissing:
            oi[sym] = None
            continue
        ratio = oi[sym]["max_common_oi_ratio"]
        if ratio and ratio > OI_TOTAL_JUMP:
            r.add(category="data-truth", key=f"oi-unit-jump-{sym}", severity="P0",
                  title=f"{sym} OI on the same strikes moved {ratio:.1f}x between snapshots "
                        f"(unit change or corrupt row)",
                  evidence=oi[sym], files=["app/timeseries.py", "scripts/backfill_oi_strikes.py"],
                  checks=["lots vs contracts unit at the boundary"])
        n_snap = oi[sym]["snapshots"]
        if n_snap and oi[sym]["partial_snapshots"] / n_snap > PARTIAL_SHARE_MAX:
            r.add(category="data-quality", key=f"oi-partial-snapshots-{sym}", severity="P2",
                  title=f"{sym}: {oi[sym]['partial_snapshots']} of {n_snap} OI snapshots carry under half the strikes",
                  evidence=oi[sym], files=["app/timeseries.py", "scripts/backfill_oi_strikes.py"])
    r.metrics["oi_strikes"] = oi
    if not any(tape.values()) and not any(oi.values()):
        return no_data(r, "no tape or OI files for any index", files=["scripts/log_timeseries.py"]).finalize()
    return r.finalize()


def _tape_stats(rows: list) -> dict:
    mins = [hhmm_to_min(x.get("time_ist")) for x in rows]
    mins = [m for m in mins if m is not None]
    stale = sum(1 for x in rows if str(x.get("stale", "")).lower() in ("true", "1"))
    return {
        "rows": len(rows), "first": fmt_min(min(mins)) if mins else "-",
        "last": fmt_min(max(mins)) if mins else "-", "last_min": max(mins) if mins else None,
        "max_gap_min": max_gap_min(mins), "stale_rows": stale,
        "expected_rows": EXPECTED_TAPE_ROWS,
    }


def _judge_tape(r: AuditResult, sym: str, s: dict) -> None:
    if s["rows"] < TAPE_COMPLETE_FRAC * EXPECTED_TAPE_ROWS:
        r.add(category="completeness", key=f"tape-sparse-{sym}", severity="P1",
              title=f"{sym} tape has {s['rows']} of ~{EXPECTED_TAPE_ROWS} rows (last {s['last']})",
              evidence=s, files=["scripts/log_timeseries.py"])
    elif s["last_min"] is not None and s["last_min"] < TAPE_LAST_MIN:
        r.add(category="completeness", key=f"tape-ended-early-{sym}", severity="P1",
              title=f"{sym} tape stopped at {s['last']}, before the close",
              evidence=s, files=["scripts/log_timeseries.py"])
    if s["max_gap_min"] > TAPE_MAX_GAP_MIN:
        r.add(category="completeness", key=f"tape-gap-{sym}", severity="P2",
              title=f"{sym} tape has a {s['max_gap_min']} min hole",
              evidence=s, files=["scripts/log_timeseries.py"])
    if s["stale_rows"]:
        r.add(category="data-quality", key=f"tape-stale-rows-{sym}", severity="P3",
              title=f"{sym} tape carries {s['stale_rows']} rows flagged stale",
              evidence=s, files=["scripts/log_timeseries.py"])


def _oi_stats(rows: list) -> dict:
    """Per-snapshot strike maps. The unit check compares only strikes both snapshots carry,
    so a partial snapshot cannot masquerade as a unit change."""
    snaps = collections.OrderedDict()
    spot_stale = 0
    for x in rows:
        try:
            tot = float(x.get("call_oi") or 0) + float(x.get("put_oi") or 0)
            strike = float(x.get("strike"))
        except (TypeError, ValueError):
            continue
        snaps.setdefault(x.get("timestamp_utc"), {})[strike] = tot
        if str(x.get("spot_stale", "0")) in ("1", "True", "true"):
            spot_stale += 1
    sizes = sorted(len(v) for v in snaps.values())
    median = sizes[len(sizes) // 2] if sizes else 0
    partial = sum(1 for n in sizes if median and n < PARTIAL_FRAC * median)
    worst, prev = 0.0, None
    for strikes in snaps.values():
        if prev is not None:
            common = [k for k in strikes if k in prev]
            a = sum(prev[k] for k in common)
            b = sum(strikes[k] for k in common)
            if len(common) >= MIN_COMMON_STRIKES and a > 0 and b > 0:
                worst = max(worst, b / a, a / b)
        prev = strikes
    return {"snapshots": len(snaps), "rows": len(rows), "median_strikes": median,
            "partial_snapshots": partial, "spot_stale_rows": spot_stale,
            "max_common_oi_ratio": round(worst, 3) if worst else None}

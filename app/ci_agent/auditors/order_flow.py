"""W4 order flow (Sentinel): 1m futures bars, silence resyncs, signal outcomes.

Source: ``data/sentinel.db`` (bars, signals, outcomes) and ``ops_events``
(``sentinel.silence_resync``). Signal hit rates are reported as market outcomes.
They are never scored as software defects.
"""
from __future__ import annotations

import collections

from .base import (CLOSE_MIN, OPEN_MIN, AuditContext, AuditResult, SourceMissing, fmt_min,
                   hhmm_to_min, max_gap_min, no_data, safe_json)

WORKFLOW = "order_flow"
TITLE = "Order flow (Sentinel)"
DB = "data/sentinel.db"
OPS_DB = "data/journal/admin_ops.db"

IN_SESSION_BARS = CLOSE_MIN - OPEN_MIN + 1     # 09:15..15:30 inclusive = 376
BARS_MIN_FRAC = 0.95
BAR_MAX_GAP_MIN = 3
RESYNC_MAX = 10          # silence resyncs per session before the feed is called unstable


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    try:
        conn = ctx.ro(DB)
    except SourceMissing as exc:
        return no_data(r, str(exc), files=["sentinel/feed/live.py"]).finalize()
    d0, d1 = ctx.session_date, ctx.next_day
    try:
        bars = conn.execute(
            "SELECT instrument_id, start_ts FROM sentinel_bars WHERE timeframe='1m' AND start_ts >= ? AND start_ts < ?",
            (d0, d1)).fetchall()
        sigs = conn.execute(
            "SELECT s.instrument_id, s.type, o.target_hit, o.stopped_out FROM sentinel_signals s "
            "LEFT JOIN signal_outcomes o ON o.event_id = s.event_id "
            "WHERE s.bar_start_ts >= ? AND s.bar_start_ts < ?", (d0, d1)).fetchall()
    finally:
        conn.close()

    per = collections.defaultdict(list)
    for row in bars:
        m = hhmm_to_min(row["start_ts"])
        if m is not None and OPEN_MIN <= m <= CLOSE_MIN:
            per[row["instrument_id"]].append(m)
    stats = {}
    for inst, mins in sorted(per.items()):
        stats[inst] = {"bars": len(mins), "first": fmt_min(min(mins)), "last": fmt_min(max(mins)),
                       "max_gap_min": max_gap_min(mins)}
    r.metrics["bars"] = stats

    if ctx.is_session_day and not stats:
        r.add(category="availability", key="no-bars", severity="P1",
              title="No Sentinel 1m bars recorded on a session day", evidence={"session_date": d0},
              files=["sentinel/feed/live.py"])
        return r.finalize()
    for inst, s in stats.items():
        if s["bars"] < BARS_MIN_FRAC * IN_SESSION_BARS:
            r.add(category="completeness", key=f"bars-sparse-{inst}", severity="P1",
                  title=f"{inst} has {s['bars']} of {IN_SESSION_BARS} in-session 1m bars (last {s['last']})",
                  evidence=s, files=["sentinel/feed/live.py"])
        elif s["max_gap_min"] > BAR_MAX_GAP_MIN:
            r.add(category="completeness", key=f"bars-gap-{inst}", severity="P2",
                  title=f"{inst} bar stream has a {s['max_gap_min']} min hole",
                  evidence=s, files=["sentinel/feed/live.py"])

    # Silence resyncs: the feed went quiet and the stream had to be rebuilt.
    try:
        ops = ctx.ro(OPS_DB)
        try:
            ev = ops.execute("SELECT fields_json FROM ops_events WHERE event='sentinel.silence_resync' "
                             "AND ts >= ? AND ts < ?", (d0, d1)).fetchall()
        finally:
            ops.close()
        by_inst = collections.Counter(safe_json(x["fields_json"]).get("instrument_id") for x in ev)
        r.metrics["silence_resync"] = {"events": len(ev), "by_instrument": dict(by_inst)}
        if len(ev) > RESYNC_MAX:
            r.add(category="reliability", key="silence-resync-volume", severity="P2",
                  title=f"The Sentinel stream went silent and was resynced {len(ev)} times",
                  evidence=r.metrics["silence_resync"], files=["sentinel/feed/live.py"],
                  checks=["tick feed gaps vs genuine quiet markets"])
    except SourceMissing:
        r.notes.append("ops_events unavailable; silence-resync check skipped")

    outcomes = collections.defaultdict(lambda: {"signals": 0, "scored": 0, "target_hit": 0, "stopped_out": 0})
    for row in sigs:
        o = outcomes[row["instrument_id"]]
        o["signals"] += 1
        if row["target_hit"] is not None:
            o["scored"] += 1
            o["target_hit"] += int(bool(row["target_hit"]))
            o["stopped_out"] += int(bool(row["stopped_out"]))
    for o in outcomes.values():
        o["hit_rate_pct"] = round(100.0 * o["target_hit"] / o["scored"], 1) if o["scored"] else None
    r.metrics["signals"] = dict(outcomes)
    unscored = sum(o["signals"] - o["scored"] for o in outcomes.values())
    if unscored and sum(o["signals"] for o in outcomes.values()):
        r.notes.append(f"{unscored} signals have no outcome row yet")
    r.notes.append("signal hit rates are market outcomes, not software defects")
    return r.finalize()

"""W6 GO FIRE and paper trading: orphans, bad fills, duplicates, late entries.

Sources: ``paper_trades.db`` ``paper_trades`` and ``go_skips``,
``go_efficiency.db`` ``go_events``.
"""
from __future__ import annotations

import collections
import json

from .base import CLOSE_MIN, AuditContext, AuditResult, SourceMissing, fmt_min, hhmm_to_min, no_data

WORKFLOW = "go_paper"
TITLE = "GO FIRE and paper trading"
DB = "data/journal/paper_trades.db"
GO_DB = "data/journal/go_efficiency.db"

MIN_BUY_PREMIUM = 1.0      # an option bought under 1 rupee is a quote artefact, not a fill
LATE_ENTRY_MIN = CLOSE_MIN  # no new entry at or after 15:30
OPEN_STATUSES = ("OPEN", "STAGED", "PENDING")


def _leg_key(text: str) -> tuple:
    """Identity of the booked legs. Strike and side, not the premium."""
    rows = []
    for leg in _legs(text):
        try:
            strike = float(leg.get("strike") or 0)
        except (TypeError, ValueError):
            strike = 0.0
        rows.append((
            str(leg.get("action") or "").upper(),
            str(leg.get("type") or "").upper(),
            strike,
        ))
    return tuple(sorted(rows))


def _legs(text: str) -> list:
    try:
        out = json.loads(text or "[]")
        return out if isinstance(out, list) else []
    except ValueError:
        return []


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    try:
        conn = ctx.ro(DB)
    except SourceMissing as exc:
        return no_data(r, str(exc), files=["data/journal/store.py"]).finalize()
    d0 = ctx.session_date
    try:
        trades = conn.execute(
            "SELECT trade_id, symbol, strategy_type, entry_ts, exit_ts, status, legs_json, entry_net_premium, "
            "net_realized_pnl, exit_reason FROM paper_trades WHERE entry_ts >= ? AND entry_ts < ?",
            (d0, ctx.next_day)).fetchall()
        orphans = conn.execute(
            "SELECT COUNT(*) AS n FROM paper_trades WHERE status IN ('OPEN','STAGED','PENDING') AND entry_ts < ?",
            (d0,)).fetchone()["n"]
        open_today = conn.execute(
            "SELECT COUNT(*) AS n FROM paper_trades WHERE status IN ('OPEN','STAGED','PENDING') "
            "AND entry_ts >= ? AND entry_ts < ?", (d0, ctx.next_day)).fetchone()["n"]
        skips = conn.execute("SELECT source, reason, COUNT(*) AS n FROM go_skips WHERE skipped_at >= ? "
                             "AND skipped_at < ? GROUP BY 1, 2", (d0, ctx.next_day)).fetchall()
    finally:
        conn.close()

    pnl = [x["net_realized_pnl"] for x in trades if x["net_realized_pnl"] is not None]
    wins = sum(1 for p in pnl if p > 0)
    r.metrics.update({
        "trades": len(trades), "wins": wins, "net_pnl_inr": round(sum(pnl), 2) if pnl else 0.0,
        "by_exit": dict(collections.Counter(x["exit_reason"] for x in trades)),
        "by_symbol": dict(collections.Counter(x["symbol"] for x in trades)),
        "open_from_earlier_days": orphans, "open_today": open_today,
        "skips": {f"{x['source']}:{x['reason'] or '-'}": x["n"] for x in skips},
    })

    if orphans:
        r.add(category="data-truth", key="orphan-open-trades", severity="P1",
              title=f"{orphans} paper trades from earlier days are still open",
              evidence={"count": orphans}, files=["data/journal/store.py"],
              checks=["session-end settlement must close every open trade"])
    if open_today:
        r.add(category="data-truth", key="unsettled-today", severity="P1",
              title=f"{open_today} of today's paper trades were never settled",
              evidence={"count": open_today}, files=["data/journal/store.py"])

    late, cheap, dup = [], [], collections.Counter()
    for x in trades:
        m = hhmm_to_min(x["entry_ts"])
        if m is not None and m >= LATE_ENTRY_MIN:
            late.append({"id": x["trade_id"], "at": fmt_min(m), "symbol": x["symbol"]})
        for leg in _legs(x["legs_json"]):
            ltp = leg.get("ltp")
            if str(leg.get("action", "")).upper() == "BUY" and isinstance(ltp, (int, float)) and ltp < MIN_BUY_PREMIUM:
                cheap.append({"id": x["trade_id"], "ltp": ltp, "strike": leg.get("strike")})
        # Same second is not a duplicate when the legs differ. 7 Dec: a Bank Nifty
        # 63900 put and a 63800 call both opened at 13:00:00 and both were real fills.
        dup[(x["symbol"], x["strategy_type"], x["entry_ts"][:19], _leg_key(x["legs_json"]))] += 1
    dups = {f"{k[0]}|{k[1]}|{k[2]}": n for k, n in dup.items() if n > 1}
    r.metrics.update({"late_entries": len(late), "sub_rupee_buys": len(cheap), "same_second_duplicates": len(dups)})
    if late:
        r.add(category="rules", key="entry-after-close", severity="P2",
              title=f"{len(late)} paper entries were opened at or after 15:30",
              evidence={"examples": late[:5]}, files=["data/journal/store.py"])
    if cheap:
        r.add(category="data-truth", key="sub-rupee-buy-fill", severity="P1",
              title=f"{len(cheap)} paper buys filled below Rs {MIN_BUY_PREMIUM:.0f} (quote artefact)",
              evidence={"examples": cheap[:5]}, files=["data/journal/store.py"])
    if dups:
        r.add(category="data-truth", key="duplicate-entries", severity="P2",
              title=f"{len(dups)} duplicate paper entries in the same second",
              evidence={"examples": dict(list(dups.items())[:5])}, files=["data/journal/store.py"])

    try:
        g = ctx.ro(GO_DB)
        try:
            ev = g.execute("SELECT event_type, COUNT(*) AS n FROM go_events WHERE ts >= ? AND ts < ? GROUP BY 1",
                           (d0, ctx.next_day)).fetchall()
        finally:
            g.close()
        r.metrics["go_events"] = {x["event_type"]: x["n"] for x in ev}
    except SourceMissing:
        r.notes.append("go_efficiency.db unavailable; GO event counts skipped")
    r.notes.append("P&L is paper and outcome-driven; it is reported, not judged")
    return r.finalize()


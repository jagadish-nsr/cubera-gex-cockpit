"""W3 pre-market: the sealed pre-open digest and the opening-auction record.

Sources: ``data/journal/pre_open_digest_<date>.json`` and
``market_snapshot.db`` ``market_auctions_history``.
"""
from __future__ import annotations

import json

from .base import AuditContext, AuditResult, SourceMissing, hhmm_to_min, no_data

WORKFLOW = "premarket"
TITLE = "Pre-market"
DB = "data/journal/market_snapshot.db"
SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX")
OPEN_MIN = 9 * 60 + 15


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)

    digest_path = ctx.journal / f"pre_open_digest_{ctx.session_date}.json"
    if digest_path.is_file():
        try:
            d = json.loads(digest_path.read_text())
        except ValueError:
            d = None
            r.add(category="data-quality", key="digest-unreadable", severity="P1",
                  title="Pre-open digest file is not valid JSON", evidence={"path": digest_path.name},
                  files=["analytics/pre_open_digest.py"])
        if d is not None:
            sealed_min = hhmm_to_min(str(d.get("sealed_at_ist", "")).replace(" IST", ""))
            r.metrics["digest"] = {
                "status": d.get("status"), "sealed": d.get("sealed"), "sealed_at": d.get("sealed_at_ist"),
                "source": d.get("narrative_source"), "model": d.get("llm_model"),
                "events": d.get("event_count"), "catalyst": d.get("catalyst_risk"),
            }
            if not d.get("sealed"):
                r.add(category="completeness", key="digest-unsealed", severity="P1",
                      title="Pre-open digest was never sealed", evidence=r.metrics["digest"],
                      files=["analytics/pre_open_digest.py"])
            elif sealed_min is not None and sealed_min > OPEN_MIN:
                r.add(category="timeliness", key="digest-sealed-late", severity="P1",
                      title=f"Pre-open digest sealed at {d.get('sealed_at_ist')}, after the open",
                      evidence=r.metrics["digest"], files=["analytics/pre_open_digest.py"],
                      checks=["seal must land before 09:15 IST"])
            if d.get("status") not in (None, "OK"):
                r.add(category="data-quality", key="digest-status", severity="P2",
                      title=f"Pre-open digest status is {d.get('status')}", evidence=r.metrics["digest"],
                      files=["analytics/pre_open_digest.py"])
    elif ctx.is_session_day:
        r.add(category="completeness", key="digest-missing", severity="P1",
              title="No pre-open digest was written for this session", evidence={"session_date": ctx.session_date},
              files=["analytics/pre_open_digest.py"])

    try:
        conn = ctx.ro(DB)
    except SourceMissing as exc:
        r.notes.append(str(exc))
        return (r.finalize() if r.findings else no_data(r, str(exc), files=["data/pre_post_market.py"]).finalize())
    try:
        rows = conn.execute(
            "SELECT symbol, is_discovered, discovered_spot, prev_close, discovered_at, post_market_settled, "
            "settlement_spot FROM market_auctions_history WHERE trade_date = ?", (ctx.session_date,)).fetchall()
    finally:
        conn.close()
    auction = {x["symbol"]: dict(x) for x in rows}
    r.metrics["auction"] = auction
    for sym in SYMBOLS:
        a = auction.get(sym)
        if not a or not a["is_discovered"]:
            if ctx.is_session_day:
                r.add(category="completeness", key=f"auction-missing-{sym}", severity="P1",
                      title=f"No opening-auction discovery recorded for {sym}", evidence={"symbol": sym},
                      files=["data/pre_post_market.py"])
            continue
        if a["prev_close"] in (None, 0):
            r.add(category="data-quality", key=f"prev-close-missing-{sym}", severity="P2",
                  title=f"{sym} auction record has no previous close (gap cannot be scored)",
                  evidence=a, files=["data/pre_post_market.py"])
        if not a["post_market_settled"] and ctx.is_session_day:
            r.add(category="completeness", key=f"settlement-missing-{sym}", severity="P2",
                  title=f"{sym} never reconciled the final settlement", evidence=a,
                  files=["data/pre_post_market.py"])
    return r.finalize()

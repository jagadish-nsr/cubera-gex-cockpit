"""W5 recommendations: the idea ledger, stale rows, and refusal reasons.

Source: ``recommendations.db`` ``recommendation_records`` and ``ops_events``
(``rec.refused``). Outcome rates (SL/target) are market results, reported but not
judged as defects.
"""
from __future__ import annotations

import collections

from .base import AuditContext, AuditResult, SourceMissing, fmt_min, hhmm_to_min, no_data, safe_json

WORKFLOW = "recommendations"
TITLE = "Recommendations"
DB = "data/journal/recommendations.db"
OPS_DB = "data/journal/admin_ops.db"

VWAP_REFUSE_AFTER_MIN = 9 * 60 + 17      # warm-up allowance: first 2 minutes after the open
VWAP_REFUSE_MAX = 20                     # SLO floor used in the 26-Nov evaluation
REFUSE_REASON_SHARE_MAX = 0.5            # one reason explaining >50% of refusals hides coverage loss
TERMINAL = {"EXPIRED", "INVALIDATED", "SL_HIT", "TGT1_HIT", "TGT2_HIT", "VOID"}


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    try:
        conn = ctx.ro(DB)
    except SourceMissing as exc:
        return no_data(r, str(exc), files=["data/journal/recommendations_store.py"]).finalize()
    d0 = ctx.session_date
    try:
        today = conn.execute(
            "SELECT status, triggered_at FROM recommendation_records WHERE triggered_at >= ? AND triggered_at < ?",
            (d0, ctx.next_day)).fetchall()
        stale = conn.execute(
            "SELECT status, COUNT(*) AS n FROM recommendation_records WHERE triggered_at < ? "
            "AND status NOT IN ('EXPIRED','INVALIDATED','SL_HIT','TGT1_HIT','TGT2_HIT','VOID') GROUP BY status",
            (d0,)).fetchall()
    finally:
        conn.close()

    by_status = collections.Counter(x["status"] for x in today)
    by_hour = collections.Counter((hhmm_to_min(x["triggered_at"]) or 0) // 60 for x in today)
    last = max((hhmm_to_min(x["triggered_at"]) or 0 for x in today), default=None)
    r.metrics.update({
        "triggered": len(today), "by_status": dict(by_status),
        "by_hour": {f"{h:02d}": n for h, n in sorted(by_hour.items())},
        "last_trigger": fmt_min(last) if today else "-",
    })
    scored = sum(by_status[s] for s in ("SL_HIT", "TGT1_HIT", "TGT2_HIT"))
    if scored:
        r.metrics["target_share_pct"] = round(100.0 * (by_status["TGT1_HIT"] + by_status["TGT2_HIT"]) / scored, 1)

    open_old = sum(x["n"] for x in stale)
    r.metrics["stale_open_from_earlier_days"] = open_old
    if open_old:
        r.add(category="data-truth", key="stale-open-recs", severity="P1",
              title=f"{open_old} recommendations from earlier days are still not terminal",
              evidence={x["status"]: x["n"] for x in stale}, files=["data/journal/recommendations_store.py"],
              checks=["every rec must reach a terminal status by session end"])

    if ctx.is_session_day and not today:
        r.add(category="availability", key="no-recs-triggered", severity="P2",
              title="No recommendations were recorded on a session day", evidence={"session_date": d0},
              files=["analytics/sentinel_recommendations.py"])

    try:
        ops = ctx.ro(OPS_DB)
        try:
            ref = ops.execute("SELECT ts, fields_json FROM ops_events WHERE event='rec.refused' "
                              "AND ts >= ? AND ts < ?", (d0, ctx.next_day)).fetchall()
        finally:
            ops.close()
    except SourceMissing:
        ref = []
        r.notes.append("ops_events unavailable; refusal analysis skipped")
    reasons = collections.Counter()
    vwap_late = 0
    for x in ref:
        reason = str(safe_json(x["fields_json"]).get("reason") or "unknown")[:80]
        reasons[reason] += 1
        m = hhmm_to_min(x["ts"])
        if "VWAP" in reason and m is not None and VWAP_REFUSE_AFTER_MIN <= m <= 15 * 60 + 30:
            vwap_late += 1
    r.metrics["refused"] = {"total": len(ref), "top_reasons": dict(reasons.most_common(4)),
                            "vwap_refusals_after_open": vwap_late}
    if vwap_late > VWAP_REFUSE_MAX:
        r.add(category="availability", key="vwap-refusals", severity="P1",
              title=f"{vwap_late} recommendation cycles refused for a missing VWAP after the open",
              evidence=r.metrics["refused"], files=["analytics/sentinel_recommendations.py", "sentinel/feed/live.py"],
              checks=["VWAP must exist from the first bar"])
    elif ref and reasons:
        top, n = reasons.most_common(1)[0]
        if n / len(ref) > REFUSE_REASON_SHARE_MAX and len(ref) >= 50:
            r.add(category="coverage", key="refusal-concentration", severity="P3",
                  title=f"One refusal reason explains {100 * n / len(ref):.0f}% of {len(ref)} refusals",
                  evidence={"reason": top, "count": n}, files=["analytics/sentinel_recommendations.py"])
    r.notes.append("SL/target rates are market outcomes and are not judged as defects")
    return r.finalize()

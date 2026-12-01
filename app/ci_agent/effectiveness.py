"""Decide whether a promoted fix held: PROMOTED -> VERIFIED.

The check is deliberately modest and honest. After the operator promotes a fix, the evaluator keeps
running every session. When ``min_sample`` live sessions have been evaluated after the promotion
and the fingerprint did not recur (a recurrence would already have moved the item to REGRESSION in
``backlog.upsert_findings``), the item becomes VERIFIED. The note says exactly what was observed:
the fingerprint stayed absent. It does not claim the free-text success metric was measured.
"""

from __future__ import annotations

import json
from typing import Optional

from app.ci_agent import backlog, config, notify, release_watch, store


def _evidence_days(item_id: str) -> set:
    """Session dates that already carry this fingerprint. Those are not clean samples."""
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT session_date FROM ci_backlog_evidence WHERE item_id = ?", (item_id,),
        ).fetchall()
    return {r["session_date"] for r in rows}


def sessions_after_promotion(promoted_at: str) -> list:
    """Evaluated live-session dates strictly from the first session that ran the promoted code."""
    first = release_watch.first_session_after(promoted_at.replace(" ", "T"))
    if not first:
        return []
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT session_date FROM ci_eval_runs WHERE session_date >= ? AND finished_at IS NOT NULL "
            "ORDER BY session_date", (first,)).fetchall()
    return [r["session_date"] for r in rows]


def check_promoted(*, now: Optional[str] = None) -> list:
    """Verify every PROMOTED item that has enough clean sessions. Returns ``[(item_id, outcome)]``."""
    out = []
    for item in backlog.list_items(status=config.PROMOTED):
        if not item["promoted_at"]:
            continue
        try:
            metric = json.loads(item["success_metric_json"] or "{}")
            need = max(1, int(metric.get("min_sample", 1)))
        except (ValueError, TypeError):
            need = 1
        days = [d for d in sessions_after_promotion(item["promoted_at"])
                if d not in _evidence_days(item["id"])]
        if len(days) < need:
            out.append((item["id"], f"waiting: {len(days)}/{need} sessions since promotion"))
            continue
        note = (f"fingerprint did not recur in {len(days)} evaluated session(s) after {item['promoted_tag']}: "
                f"{', '.join(days[:need])}. The success metric text was not independently measured.")
        backlog.transition(item["id"], config.VERIFIED, actor=config.AGENT, actor_name="effectiveness",
                           note=note, extra={"verified_at": now or store.now_ist_iso()}, now=now)
        notify.notify("fix.verified", "P3", f"VERIFIED|{item['id']}", f"{item['id']} verified",
                      f"{item['title']}: {note}")
        out.append((item["id"], "VERIFIED"))
    return out

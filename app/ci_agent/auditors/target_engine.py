"""W10 target engine: on-demand scenario runs.

The engine runs when an operator opens it, so a day with no runs is not a fault.
It is audited for internal consistency only: scenario probabilities must sum to
about 1 and every run needs scenarios.
Source: ``target_engine.db`` ``target_runs`` / ``target_scenarios``.
"""
from __future__ import annotations

import collections

from .base import AuditContext, AuditResult, NOT_APPLICABLE, SourceMissing

WORKFLOW = "target_engine"
TITLE = "Target engine"
DB = "data/journal/target_engine.db"
PROB_SUM_TOLERANCE = 0.02


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    try:
        conn = ctx.ro(DB)
    except SourceMissing as exc:
        r.verdict = NOT_APPLICABLE
        r.notes.append(f"{exc}; on-demand tool")
        return r
    try:
        runs = conn.execute("SELECT id, symbol, no_edge FROM target_runs WHERE ts >= ? AND ts < ?",
                            (ctx.session_date, ctx.next_day)).fetchall()
        sums = {x["run_id"]: (x["n"], x["total"]) for x in conn.execute(
            "SELECT run_id, COUNT(*) AS n, SUM(prob) AS total FROM target_scenarios GROUP BY run_id")}
    finally:
        conn.close()
    if not runs:
        r.verdict = NOT_APPLICABLE
        r.notes.append("no runs today; on-demand tool")
        return r
    r.metrics["runs"] = len(runs)
    r.metrics["by_symbol"] = dict(collections.Counter(x["symbol"] for x in runs))
    r.metrics["no_edge"] = sum(1 for x in runs if x["no_edge"])
    bad = []
    for x in runs:
        n, total = sums.get(x["id"], (0, None))
        if n == 0 or total is None or abs(total - 1.0) > PROB_SUM_TOLERANCE:
            bad.append({"run_id": x["id"], "scenarios": n, "prob_sum": total})
    r.metrics["inconsistent_runs"] = len(bad)
    if bad:
        r.add(category="data-truth", key="scenario-probabilities", severity="P1",
              title=f"{len(bad)} target-engine runs have scenario probabilities that do not sum to 1",
              evidence={"examples": bad[:5]}, files=["target_engine/runner.py"])
    return r.finalize()

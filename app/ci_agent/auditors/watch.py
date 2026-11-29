"""W8 wall-chase watch episodes: side/stance agreement and resolution stamps.

Source: ``data/journal/watch_episodes/*.json`` filtered by ``triggered_at`` date.
"""
from __future__ import annotations

import collections
import json

from .base import CLOSE_MIN, AuditContext, AuditResult, hhmm_to_min, no_data

WORKFLOW = "watch"
TITLE = "Wall-chase watch"
SIDE_STANCE = {"CALL": "CALL WATCH", "PUT": "PUT WATCH"}
RESOLVE_LATEST_MIN = CLOSE_MIN + 10      # a resolution stamped after 15:40 is a wall-clock artefact


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    folder = ctx.journal / "watch_episodes"
    if not folder.is_dir():
        return no_data(r, "watch_episodes folder missing", severity="P3", files=["analytics/watch_episode.py"]).finalize()

    eps = []
    for p in sorted(folder.glob("*.json")):
        try:
            e = json.loads(p.read_text())
        except ValueError:
            r.add(category="data-quality", key="episode-unreadable", severity="P2",
                  title=f"Watch episode file {p.name} is not valid JSON", evidence={"file": p.name},
                  files=["analytics/watch_episode.py"])
            continue
        if str(e.get("triggered_at", "")).startswith(ctx.session_date):
            eps.append(e)

    r.metrics["episodes"] = len(eps)
    r.metrics["by_status"] = dict(collections.Counter(e.get("status") for e in eps))
    r.metrics["by_symbol"] = dict(collections.Counter(e.get("symbol") for e in eps))

    mismatch = [e.get("episode_id") for e in eps if SIDE_STANCE.get(e.get("side")) != e.get("stance")]
    still_active = [e.get("episode_id") for e in eps if e.get("status") == "ACTIVE"]
    late = []
    for e in eps:
        if e.get("resolved_at") and not str(e["resolved_at"]).startswith(ctx.session_date):
            late.append({"episode": e.get("episode_id"), "resolved_at": e["resolved_at"]})
            continue
        m = hhmm_to_min(str(e.get("resolved_at", "")).replace(" IST", ""))
        if m is not None and m > RESOLVE_LATEST_MIN:
            late.append({"episode": e.get("episode_id"), "resolved_at": e["resolved_at"]})
    r.metrics.update({"side_stance_mismatch": len(mismatch), "active_after_session": len(still_active),
                      "late_resolution_stamps": len(late)})

    if mismatch:
        r.add(category="data-truth", key="side-stance-mismatch", severity="P1",
              title=f"{len(mismatch)} watch episodes carry a side that disagrees with their stance",
              evidence={"examples": mismatch[:5]}, files=["analytics/watch_episode.py"])
    if still_active and ctx.session_over:
        r.add(category="data-truth", key="episodes-left-active", severity="P2",
              title=f"{len(still_active)} watch episodes were still ACTIVE after the session",
              evidence={"examples": still_active[:5]}, files=["analytics/watch_episode.py"])
    if late:
        r.add(category="data-truth", key="resolution-stamp", severity="P2",
              title=f"{len(late)} watch episodes were resolved with a wall-clock time outside the session",
              evidence={"examples": late[:5]}, files=["analytics/watch_episode.py"])
    return r.finalize()

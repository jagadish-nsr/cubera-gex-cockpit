"""Kill switch for the improvement agent.

``~/.cubera/ci_agent.paused`` (beside the CI store) means: the planner and the fixer stop.
The monitor and the evaluator keep observing read-only, so no visibility is lost, and manual
work is never blocked (the ``manual`` fixer provider and ``verify`` still run).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from app.ci_agent import config, notify, store

REMIND_AFTER_S = 24 * 3600


class Paused(RuntimeError):
    """Raised by callers that prefer an exception over a refused outcome."""


def pause_path() -> Path:
    return config.ci_db_path().parent / "ci_agent.paused"


def is_paused() -> bool:
    return pause_path().exists()


def status() -> dict:
    p = pause_path()
    if not p.exists():
        return {"paused": False}
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    return {"paused": True, "since": info.get("since"), "by": info.get("by"), "reason": info.get("reason"),
            "since_epoch": info.get("epoch")}


def pause(operator: str, reason: str = "", *, now: Optional[datetime] = None) -> dict:
    if not operator or not operator.strip():
        raise ValueError("pause needs an operator name")
    when = now or datetime.now(store.IST)
    p = pause_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"since": when.astimezone(store.IST).isoformat(timespec="seconds"),
                             "epoch": when.timestamp(), "by": operator.strip(), "reason": reason[:300]}),
                 encoding="utf-8")
    notify.notify("kill_switch.toggled", "P2", "KILLSWITCH", "CI agent paused",
                  f"{operator} paused the planner and fixer. {reason[:200]} The monitor keeps observing.",
                  now=when, cooldown_s=1)
    return status()


def resume(operator: str, *, now: Optional[datetime] = None) -> dict:
    if not operator or not operator.strip():
        raise ValueError("resume needs an operator name")
    when = now or datetime.now(store.IST)
    existed = is_paused()
    pause_path().unlink(missing_ok=True)
    if existed:
        notify.notify("kill_switch.toggled", "P2", "KILLSWITCH", "CI agent resumed",
                      f"{operator} resumed the planner and fixer.", now=when, cooldown_s=1)
    return status()


def remind_if_long_paused(now: Optional[datetime] = None) -> bool:
    """Called by the dead-man job. One reminder per day while paused."""
    st = status()
    if not st["paused"] or not st.get("since_epoch"):
        return False
    when = now or datetime.now(store.IST)
    if when.timestamp() - float(st["since_epoch"]) < REMIND_AFTER_S:
        return False
    res = notify.notify("kill_switch.reminder", "P2", "KILLSWITCH|REMIND", "CI agent still paused",
                        f"Paused by {st.get('by')} since {str(st.get('since'))[:16]} IST. "
                        "The planner and fixer are stopped; resume from Admin when ready.",
                        now=when, cooldown_s=REMIND_AFTER_S)
    return res["action"] != "suppressed_cooldown"


def ensure_not_paused(what: str) -> None:
    if is_paused():
        raise Paused(f"the CI agent is paused (kill switch); {what} refused")

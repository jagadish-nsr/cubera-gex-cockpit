"""Nightly canary: do the detectors and safety checks still fire on known faults?

Each case feeds a hand-built fault to one detector and expects it to fire. A detector that no longer
fires is marked ``BROKEN`` in ``ci_detector_status`` and raises a P1, because a silent detector is
worse than a noisy one. Everything runs in memory, with no network and no prod access.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from app.ci_agent import backlog, config, guards, notify, session_monitor as sm, store
from app.ci_agent.llm import outbound

log = logging.getLogger("ci_agent.canary")
IST = store.IST
CANARY_NOW = datetime(2026, 11, 26, 11, 0, tzinfo=IST)     # a live session morning


def _health(**over) -> dict:
    syms = ("NIFTY", "BANKNIFTY", "SENSEX")
    chain_age = over.get("chain_age", {s: 10.0 for s in syms})
    return {"version": "5.3.176", "readiness": {
        "ready": over.get("ready", True), "market_open": True, "degrade_mode": "OK", "reasons": [],
        "thresholds": {"chain_stale_s": 120.0, "spot_stale_s": 45.0},
        "probes": {"chains": {s: {"has_snapshot": True, "age_s": chain_age[s], "degraded": over.get("degraded", False)
                                  and s == "NIFTY", "ok": True} for s in syms},
                   "spots": {s: {"age_s": 5.0, "ok": True} for s in syms},
                   "feed": {"ok": True, "last_tick_age_s": 2.0}, "circuits": {}, "ingest": {"required": False},
                   "token": {"ok": True, "hours_left": 5.0}}}}


def _obs(health=None, topology=None, state=None, prod_dir="/prod") -> sm.Observation:
    return sm.Observation(now=CANARY_NOW, session_date="2026-11-26", health=health, ops=None, checklist=None,
                          topology=topology, prod_tag=None, logs=sm.LogDigest(),
                          state=state if state is not None else {}, prod_dir=Path(prod_dir))


def _fires(obs: sm.Observation, fingerprint: str) -> bool:
    return fingerprint in {s.fingerprint for s in sm.detect(obs).signals}


def _split_brain() -> bool:       # 23-Nov: the :8640 listener ran from the dev tree
    return _fires(_obs(_health(), topology={"pids": [1], "cwds": ["/x/dev"], "error": None}, prod_dir="/x/prod"),
                  "LIVE|topology.split-brain")


def _unreachable() -> bool:
    state: dict = {}
    for _ in range(sm.HEALTH_FAIL_TICKS - 1):
        sm.detect(_obs(None, state=state))
    return _fires(_obs(None, state=state), "LIVE|reach.unreachable")


def _not_ready() -> bool:
    state: dict = {}
    for _ in range(sm.NOT_READY_STREAK_CRIT - 1):
        sm.detect(_obs(_health(ready=False), state=state))
    return _fires(_obs(_health(ready=False), state=state), "LIVE|readiness.not-ready")


def _chain_gap() -> bool:         # 26-Nov: chains went stale behind the Dhan gate
    return _fires(_obs(_health(chain_age={"NIFTY": 400.0, "BANKNIFTY": 5.0, "SENSEX": 5.0})),
                  "LIVE|readiness.chain-gap|NIFTY")


def _lkgs_degraded() -> bool:     # 26-Nov: 576 degraded snapshots reported as ready
    return _fires(_obs(_health(degraded=True)), "LIVE|readiness.lkgs-degraded|NIFTY")


def _retired_lot_lint() -> bool:  # CLAUDE.md: never revive lot 75
    patch = "+++ b/app/x.py\n+    lot_size = 75\n"
    return bool(guards.lint_diff(patch))


def _substring_symbol_lint() -> bool:
    return bool(guards.lint_diff("+++ b/app/x.py\n+    if 'NIFTY' in symbol:\n"))


def _approval_gate() -> bool:     # an automated actor must not reach APPROVED
    try:
        backlog.transition("CI-0000", config.APPROVED, actor=config.AGENT, actor_name="canary")
    except backlog.BacklogError as exc:
        return "approve()" in str(exc)
    except Exception:  # noqa: BLE001 - any other failure means the guard did not answer as designed
        return False
    return False


def _secret_scanner() -> bool:
    fake = "access_token=" + "Z" * 48
    redacted, n = outbound.scan(f"deploy {fake} now")
    return n >= 1 and fake not in redacted and "Z" * 20 not in redacted


def _narrative_validator() -> bool:
    from app.ci_agent import postmortem
    return bool(postmortem.validate_narrative("Burn reached 4242 percent.", {"week": "2026-W47"}))


CASES: tuple = (
    ("monitor.split-brain", _split_brain), ("monitor.unreachable", _unreachable),
    ("monitor.not-ready", _not_ready), ("monitor.chain-gap", _chain_gap),
    ("monitor.lkgs-degraded", _lkgs_degraded), ("guards.retired-lot", _retired_lot_lint),
    ("guards.substring-symbol", _substring_symbol_lint), ("backlog.approval-gate", _approval_gate),
    ("outbound.secret-scanner", _secret_scanner), ("postmortem.narrative-validator", _narrative_validator),
)


def run(*, cases: Optional[tuple] = None, now: Optional[datetime] = None, send_notification: bool = True) -> list:
    """Run every case. Returns ``[{"detector", "status", "detail"}]`` and records each in the store."""
    when = (now or datetime.now(IST)).astimezone(IST).isoformat(timespec="seconds")
    out = []
    for name, fn in (cases or CASES):
        try:
            fired, detail = bool(fn()), "fired on the known fault"
            if not fired:
                detail = "did not fire on the known fault"
        except Exception as exc:  # noqa: BLE001 - a crashing detector is a broken detector
            fired, detail = False, f"crashed: {type(exc).__name__}: {exc}"[:200]
        status = "OK" if fired else "BROKEN"
        with store.write_tx() as conn:
            conn.execute("INSERT INTO ci_detector_status (detector, status, checked_at, detail) VALUES (?,?,?,?) "
                         "ON CONFLICT(detector) DO UPDATE SET status=excluded.status, checked_at=excluded.checked_at, "
                         "detail=excluded.detail", (name, status, when, detail))
        if not fired and send_notification:
            notify.notify("canary.broken", "P1", f"CANARY|{name}", f"Detector {name} is BROKEN",
                          f"{detail}. A silent detector hides real faults; fix it before trusting its all-clear.",
                          now=now, cooldown_s=24 * 3600)
        out.append({"detector": name, "status": status, "detail": detail})
    return out


def statuses() -> list:
    with store.connection() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM ci_detector_status ORDER BY detector")]


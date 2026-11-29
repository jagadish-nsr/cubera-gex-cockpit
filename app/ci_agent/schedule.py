"""What each scheduled job does. ``scripts/run_ci_job.py`` runs one of these through the job wrapper.

Jobs never merge, promote, restart prod or change a threshold. Planning is read-only and is skipped
while the kill switch is on. A step that fails is recorded in the job summary; it does not hide the
steps that already succeeded, and the job itself fails (P1 via the wrapper) only on an unexpected error.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from app.ci_agent import (canary, control, digest, effectiveness, evaluator, jobs, ops, planner,
                          postmortem, release_watch, scorecard, store, weekly)

log = logging.getLogger("ci_agent.schedule")


def _step(summary: dict, name: str, fn: Callable):
    try:
        summary[name] = fn()
    except Exception as exc:  # noqa: BLE001 - one failing step must not hide the others
        log.exception("step %s failed", name)
        summary.setdefault("step_errors", {})[name] = f"{type(exc).__name__}: {exc}"[:300]


def eval_close(day: str, *, plan: bool = True, settings=None) -> dict:
    """16:05: evaluate the session, plan new items, then the daily follow-ups and ops checks."""
    s: dict = {"session_date": day}
    report = evaluator.evaluate(day, session_over=True)
    s["overall"] = report.overall
    s["findings"] = len(report.findings)
    if plan and not control.is_paused():
        _step(s, "planned", lambda: [{"item": o.item_id, "ok": o.ok, "error": o.error}
                                     for o in planner.plan_pending(limit=5)])
    elif control.is_paused():
        s["planned"] = "skipped: kill switch is on"
    _step(s, "release_scan", lambda: len(release_watch.scan()))
    _step(s, "effectiveness", effectiveness.check_promoted)
    _step(s, "reminders", digest.remind_pending_approvals)
    _step(s, "backups", ops.check_backups)
    _step(s, "disk", lambda: (ops.record_disk_sample(), ops.check_disk())[1])
    _step(s, "permissions", ops.check_permissions)
    _step(s, "redactions", ops.check_redactions)
    if settings is not None:
        _step(s, "llm_caps", lambda: ops.check_llm_caps(settings))
    _step(s, "digest", lambda: digest.send("post_eval", day) and "sent")
    return s


def eval_eod(day: str) -> dict:
    """21:15: the end-of-day pass, once settled files (paper trades, big-money) are complete."""
    s: dict = {"session_date": day}
    report = evaluator.evaluate(day, session_over=True)
    s["overall"], s["findings"] = report.overall, len(report.findings)
    _step(s, "effectiveness", effectiveness.check_promoted)
    return s


def digest_intraday(day: str) -> dict:
    return {"session_date": day, "digest": digest.send("intraday", day)}


def weekly_job(today: Optional[date] = None) -> dict:
    wk = weekly.last_full_week(today or date.today())
    out = postmortem.generate(wk)
    return {"week": wk, "source": out["source"], "report": out["report_path"],
            "postmortems": len([s for s in out["sections"] if s["id"] != "window"]),
            "stale_lessons": out["stale_lessons"]}


def previous_period(today: date) -> str:
    first = today.replace(day=1)
    last = first - timedelta(days=1)
    return f"{last.year}-{last.month:02d}"


def monthly_job(today: Optional[date] = None, *, run_audit: bool = True) -> dict:
    period = previous_period(today or date.today())
    s: dict = {"period": period}
    card = scorecard.generate(period, run_audit=run_audit)
    s["red"], s["report"] = card["red"], card["report_path"]
    _step(s, "decisions", lambda: len(scorecard.export_decisions(period).splitlines()))
    _step(s, "runbook_findings", lambda: len(ops.file_runbook_findings()))
    return s


def canary_job() -> dict:
    res = canary.run()
    return {"detectors": len(res), "broken": [r["detector"] for r in res if r["status"] == "BROKEN"]}


JOBS = {
    "eval-close": lambda day, today: eval_close(day),
    "eval-eod": lambda day, today: eval_eod(day),
    "digest-intraday": lambda day, today: digest_intraday(day),
    "weekly": lambda day, today: weekly_job(today),
    "monthly": lambda day, today: monthly_job(today),
    "canary": lambda day, today: canary_job(),
}


def run(job: str, *, day: Optional[str] = None, today: Optional[date] = None) -> tuple:
    """Run a named job through the wrapper. Returns ``(exit_code, result)``."""
    if job not in JOBS:
        raise ValueError(f"unknown job {job!r}; choose from {sorted(JOBS)}")
    today = today or datetime.now(store.IST).date()
    day = day or today.isoformat()
    return jobs.run_job(job, lambda: JOBS[job](day, today), scheduled_for=day)


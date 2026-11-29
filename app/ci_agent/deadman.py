"""Dead-man's switch. A monitor that died cannot report that it died, so this runs separately.

``scripts/run_ci_deadman.py`` is started by launchd every 2 minutes. It checks:

* the monitor heartbeat (stale beyond 3 minutes inside the monitor window),
* each scheduled job against its grace window (``ci_job_runs``),
* coverage gaps in today's monitor ticks (for example the Mac was asleep),
* the kill switch left on for more than a day.

It uses the notification router. If the router or ``ci_agent.db`` is unavailable it falls back to
a direct macOS notification, so the dead-man alert itself cannot be lost to the failure it reports.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from app.ci_agent import control, notify, session_monitor, store

log = logging.getLogger("ci_agent.deadman")

HEARTBEAT_STALE_S = 180.0
HEARTBEAT_GRACE_S = 180.0          # after the window opens, give the monitor this long to start beating
GAP_MIN_S = 5 * 60                 # a hole in monitor ticks longer than this is reported
RUNNING_STUCK_S = 90 * 60          # a non-monitor job RUNNING for longer than this is stuck

# (job name, kind, deadline (hour, minute) IST). Names are what scripts/run_ci_job.py records.
JOB_DEADLINES = (
    ("ci-monitor", "session", (9, 5)),
    ("eval-close", "session", (16, 30)),
    ("eval-eod", "session", (21, 45)),
    ("weekly", "saturday", (11, 0)),
    ("monthly", "first_trading_day", (12, 0)),
)
WINDOW_START, WINDOW_END = (8, 55), (22, 0)


def _minutes(t: tuple) -> int:
    return t[0] * 60 + t[1]


def _is_session_day(day: date) -> bool:
    from data.session_calendar import is_live_session_day
    return is_live_session_day(day)


def _is_first_trading_day_of_month(day: date) -> bool:
    from data.holidays import is_trading_day
    if not is_trading_day(day):
        return False
    d = day.replace(day=1)
    while d < day:
        if is_trading_day(d):
            return False
        d += timedelta(days=1)
    return True


def _direct_macos(title: str, body: str) -> None:
    """Last resort when the router is down."""
    try:
        notify.direct_macos(title, body, sound=True)
    except Exception:  # noqa: BLE001
        log.exception("direct macOS notification failed")


class Alerts:
    """Collect alerts, send them through the router, fall back to macOS if the router fails."""

    def __init__(self, now: datetime, send: Optional[Callable] = None) -> None:
        self.now = now
        self.raised: list = []
        self._send = send or notify.notify

    def raise_(self, event: str, severity: str, fingerprint: str, title: str, body: str,
               cooldown_s: int = 1800) -> None:
        self.raised.append({"event": event, "severity": severity, "fingerprint": fingerprint, "title": title})
        try:
            self._send(event, severity, fingerprint, title, body, now=self.now, cooldown_s=cooldown_s)
        except Exception as exc:  # noqa: BLE001 - the CI store may be the thing that is broken
            log.error("router unavailable (%s); sending directly", exc)
            _direct_macos(f"[{severity}] {title}", body)


def _check_heartbeat(now: datetime, alerts: Alerts) -> None:
    bounds = session_monitor.window_bounds(now)
    if not bounds or not (bounds[0] <= now < bounds[1]):
        return
    try:
        hb = json.loads(session_monitor._heartbeat_path().read_text(encoding="utf-8"))
        age = now.timestamp() - float(hb["ts"])
    except (OSError, ValueError, KeyError):
        hb, age = None, None
    if hb is None and (now - bounds[0]).total_seconds() < HEARTBEAT_GRACE_S:
        return                                   # the window just opened: the monitor is still starting
    if hb is not None and age is not None and age <= HEARTBEAT_STALE_S:
        return
    if hb is not None and str(hb.get("session_date")) != now.date().isoformat() \
            and (now - bounds[0]).total_seconds() < HEARTBEAT_GRACE_S:
        return                                   # yesterday's beat, window just opened
    detail = "no heartbeat file" if hb is None else f"last tick {int(age)}s ago at {str(hb.get('at', '?'))[11:16]} IST"
    alerts.raise_("deadman.monitor_stale", "P1", "DEADMAN|monitor-heartbeat",
                  "CI monitor is not running",
                  f"{detail}. The 60-second monitor has stopped; live incidents are not being watched. "
                  "Check launchd (com.jagadish.cubera-ci-monitor).", cooldown_s=900)


def _job_ran_today(conn, job: str, today: date) -> Optional[dict]:
    rows = conn.execute("SELECT * FROM ci_job_runs WHERE job = ? ORDER BY id DESC LIMIT 20", (job,)).fetchall()
    for r in rows:
        if str(r["started_at"])[:10] == today.isoformat() or (r["scheduled_for"] or "") == today.isoformat():
            return dict(r)
    return None


def _check_jobs(now: datetime, alerts: Alerts) -> None:
    today, minute = now.date(), now.hour * 60 + now.minute
    with store.connection() as conn:
        for job, kind, deadline in JOB_DEADLINES:
            if kind == "session" and not _is_session_day(today):
                continue
            if kind == "saturday" and today.weekday() != 5:
                continue
            if kind == "first_trading_day" and not _is_first_trading_day_of_month(today):
                continue
            if minute < _minutes(deadline):
                continue
            row = _job_ran_today(conn, job, today)
            if row is None:
                alerts.raise_("deadman.job_missed", "P1", f"DEADMAN|job|{job}|{today.isoformat()}",
                              f"Scheduled CI job {job} did not run",
                              f"Expected by {deadline[0]:02d}:{deadline[1]:02d} IST on {today.isoformat()}; "
                              "no run recorded. Check launchd and the job's log under ~/.cubera/logs.",
                              cooldown_s=6 * 3600)
            elif row["status"] == "RUNNING" and job != "ci-monitor":
                started = datetime.fromisoformat(row["started_at"])
                if (now - started).total_seconds() > RUNNING_STUCK_S:
                    alerts.raise_("deadman.job_stuck", "P1", f"DEADMAN|stuck|{job}|{today.isoformat()}",
                                  f"CI job {job} looks stuck",
                                  f"Started {row['started_at'][11:16]} IST and still RUNNING.", cooldown_s=3600)


def _check_gaps(now: datetime, alerts: Alerts) -> None:
    bounds = session_monitor.window_bounds(now)
    if not bounds or now < bounds[0]:
        return
    sdate = now.date().isoformat()
    with store.connection() as conn:
        rows = conn.execute("SELECT ts FROM ci_live_snapshots WHERE session_date = ? ORDER BY ts",
                            (sdate,)).fetchall()
    stamps = [datetime.fromisoformat(r["ts"]) for r in rows]
    if not stamps:
        return                                   # no ticks at all is the heartbeat check's job
    # The trailing gap (last tick to now) is also the heartbeat check's job, not repeated here.
    pairs = [(bounds[0], stamps[0])] + list(zip(stamps[:-1], stamps[1:]))
    for a, b in pairs:
        if (b - a).total_seconds() > GAP_MIN_S:
            alerts.raise_("deadman.coverage_gap", "P2", f"DEADMAN|gap|{sdate}|{a:%H%M}",
                          "Monitor coverage gap",
                          f"No monitor data {a:%H:%M} to {b:%H:%M} IST; the Mac may have been asleep. "
                          "Incidents in this window were not observed live.",
                          cooldown_s=24 * 3600)


def check(now: Optional[datetime] = None, *, send: Optional[Callable] = None) -> list:
    """Run every dead-man check once. Returns the alerts raised (a suppressed repeat still appears)."""
    now = (now or datetime.now(store.IST)).astimezone(store.IST)
    alerts = Alerts(now, send)
    if not (_minutes(WINDOW_START) <= now.hour * 60 + now.minute <= _minutes(WINDOW_END)):
        return alerts.raised
    for name, step in (("heartbeat", _check_heartbeat), ("jobs", _check_jobs), ("gaps", _check_gaps)):
        try:
            step(now, alerts)
        except Exception as exc:  # noqa: BLE001 - the CI store may be unavailable; say so directly
            log.exception("dead-man step %s failed", name)
            _direct_macos("[P1] CI dead-man check failed", f"{name}: {type(exc).__name__}: {exc}"[:200])
            alerts.raised.append({"event": "deadman.check_failed", "step": name})
    try:
        control.remind_if_long_paused(now)
    except Exception:  # noqa: BLE001
        log.exception("kill switch reminder failed")
    return alerts.raised

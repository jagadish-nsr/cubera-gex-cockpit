"""Digests and reminders (the quiet side of the notification router).

* :func:`build` collects the facts for one session: open and resolved incidents, backlog movement,
  items waiting on the operator, failed notification deliveries.
* :func:`send` delivers one digest (15:50 in-session, and after the post-session evaluation).
* :func:`remind_pending_approvals` re-notifies PLANNED items that wait on the operator for more than a
  day (at most ``MAX_REMINDERS`` times each).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from app.ci_agent import backlog, config, notify, store

REMIND_AFTER_S = 24 * 3600
MAX_REMINDERS = 3


def _count(conn, sql: str, params: tuple = ()) -> int:
    return int(conn.execute(sql, params).fetchone()[0])


def build(session_date: str, *, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(store.IST)
    with store.connection() as conn:
        inc = conn.execute("SELECT severity, status, COUNT(*) n FROM ci_incidents WHERE session_date = ? "
                           "GROUP BY severity, status", (session_date,)).fetchall()
        incidents = {}
        for r in inc:
            incidents.setdefault(r["severity"], {})[r["status"]] = r["n"]
        failed = _count(conn, "SELECT COUNT(*) FROM ci_notifications WHERE error IS NOT NULL AND acked_at IS NULL "
                              "AND is_test = 0 AND created_at >= ?",
                        ((now - timedelta(days=1)).astimezone(store.IST).isoformat(timespec="seconds"),))
        held = _count(conn, "SELECT COUNT(*) FROM ci_notifications WHERE suppressed_reason = 'quiet_hours' "
                            "AND last_sent_at IS NULL")
        unacked = _count(conn, "SELECT COUNT(*) FROM ci_notifications WHERE acked_at IS NULL AND is_test = 0 "
                               "AND severity IN ('P0','P1') AND suppressed_reason IS NULL")
    counts = backlog.counts_by_status()
    return {
        "session_date": session_date,
        "incidents": incidents,
        "backlog_counts": counts,
        "awaiting_approval": [i["id"] for i in backlog.list_items(status=config.PLANNED)],
        "ready_for_promote": [i["id"] for i in backlog.list_items(status=config.READY_FOR_PROMOTE)],
        "regressions": [i["id"] for i in backlog.list_items(status=config.REGRESSION)],
        "delivery_failures_24h": failed,
        "held_quiet_hours": held,
        "unacked_p0_p1": unacked,
    }


def render(d: dict) -> str:
    inc = d["incidents"]
    inc_txt = ", ".join(f"{sev}: " + "/".join(f"{n} {st.lower()}" for st, n in sorted(v.items()))
                        for sev, v in sorted(inc.items())) or "none"
    parts = [f"Incidents {d['session_date']}: {inc_txt}."]
    if d["regressions"]:
        parts.append(f"REGRESSION: {', '.join(d['regressions'])}.")
    if d["awaiting_approval"]:
        parts.append(f"Plans waiting for your approval: {', '.join(d['awaiting_approval'][:6])}.")
    if d["ready_for_promote"]:
        parts.append(f"Ready for promote.sh: {', '.join(d['ready_for_promote'])}.")
    if d["unacked_p0_p1"]:
        parts.append(f"{d['unacked_p0_p1']} unacknowledged P0/P1 alert(s).")
    if d["delivery_failures_24h"]:
        parts.append(f"{d['delivery_failures_24h']} notification delivery failure(s) in 24h.")
    if d["held_quiet_hours"]:
        parts.append(f"{d['held_quiet_hours']} alert(s) held during quiet hours.")
    return " ".join(parts)


def send(kind: str, session_date: str, *, now: Optional[datetime] = None) -> dict:
    """``kind`` is ``intraday`` (15:50) or ``post_eval``. One digest per kind and day."""
    now = now or datetime.now(store.IST)
    d = build(session_date, now=now)
    urgent = bool(d["regressions"] or d["unacked_p0_p1"] or d["delivery_failures_24h"])
    notify.notify(f"digest.{kind}", "P2" if urgent else "P3", f"DIGEST|{kind}|{session_date}",
                  f"CI digest ({kind.replace('_', ' ')}) {session_date}", render(d),
                  now=now, cooldown_s=12 * 3600)
    notify.release_held(now)
    return d


def remind_pending_approvals(now: Optional[datetime] = None) -> list:
    """PLANNED items unanswered for a day. At most MAX_REMINDERS each, one per 24 hours."""
    now = now or datetime.now(store.IST)
    sent = []
    for item in backlog.list_items(status=config.PLANNED):
        planned = item.get("planned_at")
        if not planned:
            continue
        age = (now - datetime.fromisoformat(planned)).total_seconds()
        if age < REMIND_AFTER_S:
            continue
        fp = f"REMIND|{item['id']}"
        with store.connection() as conn:
            done = _count(conn, "SELECT COUNT(*) FROM ci_notifications WHERE fingerprint = ? "
                                "AND event_type = 'plan.reminder' AND suppressed_reason IS NULL", (fp,))
        if done >= MAX_REMINDERS:
            continue
        sev = "P1" if item["severity"] in ("P0", "P1") else "P3"
        res = notify.notify("plan.reminder", sev, fp, f"Plan for {item['id']} still waits for you",
                            f"{item['title'][:120]} planned {planned[:16].replace('T', ' ')} IST. "
                            f"Reminder {done + 1} of {MAX_REMINDERS}. Review in the Admin tab.",
                            now=now, cooldown_s=REMIND_AFTER_S)
        if res["action"] != "suppressed_cooldown":
            sent.append(item["id"])
    return sent

"""Notification router for the continuous-improvement agent.

Every alert goes through :func:`notify`. Components never message the operator
directly. The router handles severity routing, cooldown de-duplication, storm
control, quiet hours, redaction, acknowledgement, and a delivery log.

Routing (``ROUTES``):

* P0, P1: macOS notification, optional webhook, and an unacknowledged row that
  the Admin tab shows as a banner. P0 repeats until acknowledged.
* P2, P3: Admin inbox only (and the digest).

Payloads carry operations facts only. They never include orders, positions, P&L,
tokens, or raw log lines, and every string is redacted before it leaves the
process. A failed channel is recorded and never stops the other channels.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from typing import Any, Optional

from app.ci_agent import config, store

MACOS = "macos"
WEBHOOK = "webhook"
BANNER = "banner"
INBOX = "inbox"

ROUTES = {
    "P0": (MACOS, WEBHOOK, BANNER),
    "P1": (MACOS, WEBHOOK, BANNER),
    "P2": (INBOX,),
    "P3": (INBOX,),
}
_REAL_CHANNELS = (MACOS, WEBHOOK)

COOLDOWN_LIVE_S = 15 * 60
STORM_LIMIT = 5  # more than this many P0/P1 alerts in the window collapse to one summary
STORM_WINDOW_S = 10 * 60
P0_REPEAT_EVERY_S = 5 * 60
P0_MAX_REPEATS = 3
P1_REMINDER_AFTER_S = 30 * 60
P1_MAX_REMINDERS = 1
QUIET_START = (22, 30)  # 22:30 IST
QUIET_END = (8, 30)  # 08:30 IST

# Events that are information for the operator, not something to repeat at them.
NO_REPEAT_EVENTS = frozenset({"incident.resolved", "storm.summary", "test"})

_REDACTIONS = (
    re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"),  # JWT
    re.compile(r"(?i)bearer\s+\S+"),
    re.compile(r"(?i)\b(access[-_ ]?token|api[-_ ]?key|secret|password|client[-_ ]?id)\b\s*[:=]\s*\S+"),
    re.compile(r"bot\d{6,}:[A-Za-z0-9_\-]{20,}"),  # Telegram bot token inside a URL
    re.compile(r"\b[A-Za-z0-9_\-]{40,}\b"),  # any long opaque token
)


def redact(text: Any) -> str:
    out = str(text if text is not None else "")
    for pat in _REDACTIONS:
        out = pat.sub("[REDACTED]", out)
    return out


# ---------------------------------------------------------------------------
# Channels (replaceable in tests)
# ---------------------------------------------------------------------------


def webhook_url() -> str:
    """``CUBERA_CI_WEBHOOK_URL``, else the first line of ``~/.cubera/ci_webhook_url`` (mode 0600).

    launchd jobs do not inherit a shell environment, and a secret URL does not belong in a plist or a
    YAML file, so the file beside the CI store is the one place every process can read it.
    """
    url = (os.environ.get("CUBERA_CI_WEBHOOK_URL") or "").strip()
    if not url:
        try:
            lines = (config.ci_db_path().parent / "ci_webhook_url").read_text(encoding="utf-8").splitlines()
            url = lines[0].strip() if lines else ""
        except OSError:
            url = ""
    return url if url.startswith("http") else ""


class Channels:
    """Real delivery. Tests swap in a fake with the same two methods."""

    def macos(self, title: str, body: str, *, sound: bool) -> None:
        if sys.platform != "darwin" or os.environ.get("CUBERA_CI_NOTIFY") == "0":
            return
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return  # a unit test must never pop a real notification
        script = ["on run argv", "display notification (item 2 of argv) with title (item 1 of argv)"
                  + (' sound name "Glass"' if sound else ""), "end run"]
        cmd = ["osascript"]
        for line in script:
            cmd += ["-e", line]
        # argv, not string interpolation: the title and body cannot inject AppleScript.
        subprocess.run(cmd + [title, body], check=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def webhook(self, text: str, meta: dict) -> None:
        url = webhook_url()
        if not url:
            return
        import requests

        if "api.telegram.org" in url:
            body: dict = {"text": text}
        else:
            body = {"text": text, "content": text, "event": meta}
        resp = requests.post(url, json=body, timeout=4)
        resp.raise_for_status()


_channels: Any = Channels()


def direct_macos(title: str, body: str, *, sound: bool = True) -> None:
    """macOS notification that skips the router and its database. For the dead-man switch only."""
    _channels.macos(redact(title)[:200], redact(body)[:400], sound=sound)


def set_channels(channels: Any) -> Any:
    """Install a channel implementation (tests). Returns the previous one."""
    global _channels
    prev, _channels = _channels, channels
    return prev


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


def _as_dt(now: Optional[Any]) -> datetime:
    if now is None:
        return datetime.now(store.IST)
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=store.IST)
    return datetime.fromisoformat(str(now))


def _iso(dt: datetime) -> str:
    return dt.astimezone(store.IST).isoformat(timespec="seconds")


def in_quiet_hours(now: datetime) -> bool:
    t = now.astimezone(store.IST)
    minutes = t.hour * 60 + t.minute
    start = QUIET_START[0] * 60 + QUIET_START[1]
    end = QUIET_END[0] * 60 + QUIET_END[1]
    return minutes >= start or minutes < end  # window crosses midnight


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


def _format_text(severity: str, title: str, body: str) -> str:
    return f"[{severity}] {title}\n{body}"


def _deliver(channels: tuple, severity: str, title: str, body: str, meta: dict) -> tuple:
    """Send on each real channel. Returns (delivered map, error string or None)."""
    delivered: dict = {}
    errors: list = []
    for ch in channels:
        if ch in (BANNER, INBOX):
            delivered[ch] = True  # the row itself is the banner or inbox entry
            continue
        try:
            if ch == MACOS:
                _channels.macos(title, body, sound=(severity == "P0"))
            elif ch == WEBHOOK:
                _channels.webhook(_format_text(severity, title, body), meta)
            delivered[ch] = True
        except Exception as exc:  # noqa: BLE001 - a failed channel must not stop the others
            delivered[ch] = False
            errors.append(f"{ch}: {redact(exc)[:160]}")
    return delivered, ("; ".join(errors) or None)


def notify(
    event_type: str,
    severity: str,
    fingerprint: str,
    title: str,
    body: str,
    *,
    now: Optional[Any] = None,
    cooldown_s: int = COOLDOWN_LIVE_S,
    is_test: bool = False,
) -> dict:
    """Route one alert. Returns ``{"notif_id", "action"}``.

    ``action`` is one of ``sent``, ``inbox``, ``held_quiet_hours``,
    ``suppressed_cooldown``, or ``suppressed_storm``.
    """
    if severity not in config.SEVERITIES:
        raise ValueError(f"severity {severity!r} not in {config.SEVERITIES}")
    when = _as_dt(now)
    stamp = _iso(when)
    title, body = redact(title)[:200], redact(body)[:900]
    route = ROUTES[severity]
    real = tuple(c for c in route if c in _REAL_CHANNELS)
    is_summary = event_type == "storm.summary"
    storm_collapse = False
    held = False

    with store.write_tx() as conn:
        if not is_test:
            since = _iso(when - timedelta(seconds=cooldown_s))
            dup = conn.execute(
                "SELECT notif_id FROM ci_notifications WHERE fingerprint = ? AND event_type = ? "
                "AND created_at >= ? AND suppressed_reason IS NULL AND is_test = 0 "
                "ORDER BY notif_id DESC LIMIT 1", (fingerprint, event_type, since),
            ).fetchone()
            if dup:
                conn.execute("UPDATE ci_notifications SET suppressed_count = suppressed_count + 1 "
                             "WHERE notif_id = ?", (dup["notif_id"],))
                return {"notif_id": dup["notif_id"], "action": "suppressed_cooldown"}

        if real and not is_summary and not is_test:
            since = _iso(when - timedelta(seconds=STORM_WINDOW_S))
            recent = conn.execute(
                "SELECT COUNT(*) FROM ci_notifications WHERE created_at >= ? "
                "AND suppressed_reason IS NULL AND is_test = 0 AND event_type != 'storm.summary' "
                "AND severity IN ('P0','P1')", (since,),
            ).fetchone()[0]
            storm_collapse = recent >= STORM_LIMIT
        if real and not is_test and severity != "P0" and not event_type.startswith("deadman.") \
                and in_quiet_hours(when):
            held = True

        reason = "storm" if storm_collapse else ("quiet_hours" if held else None)
        # A resolved notice is information, not a task: it never sits in the unacknowledged list.
        auto_ack = event_type == "incident.resolved"
        cur = conn.execute(
            "INSERT INTO ci_notifications (event_type, severity, fingerprint, title, body, channels_json, "
            "delivered_json, created_at, suppressed_reason, is_test, acked_at, acked_by) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (event_type, severity, fingerprint, title, body, json.dumps(list(route)), "{}",
             stamp, reason, 1 if is_test else 0,
             stamp if auto_ack else None, "auto:info" if auto_ack else None),
        )
        notif_id = cur.lastrowid

    if storm_collapse:
        _storm_summary(when, title)
        return {"notif_id": notif_id, "action": "suppressed_storm"}
    if held:
        return {"notif_id": notif_id, "action": "held_quiet_hours"}

    shown_title = f"TEST {title}" if is_test else title
    delivered, error = _deliver(route, severity, shown_title, body, {
        "event_type": event_type, "severity": severity, "fingerprint": fingerprint})
    with store.write_tx() as conn:
        conn.execute("UPDATE ci_notifications SET delivered_json = ?, error = ?, last_sent_at = ? "
                     "WHERE notif_id = ?", (json.dumps(delivered), error, stamp, notif_id))
    return {"notif_id": notif_id, "action": "sent" if real else "inbox"}


def _storm_summary(when: datetime, latest_title: str) -> None:
    since = _iso(when - timedelta(seconds=STORM_WINDOW_S))
    with store.connection() as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM ci_notifications WHERE created_at >= ? AND is_test = 0 "
            "AND event_type != 'storm.summary' AND severity IN ('P0','P1')", (since,),
        ).fetchone()[0]
    notify(
        "storm.summary", "P1", "storm", f"{n} alerts in 10 minutes",
        f"Alerts are being collapsed to avoid a flood. Latest: {latest_title}. "
        "Open the Admin tab inbox for the full list.",
        now=when, cooldown_s=STORM_WINDOW_S,
    )


def release_held(now: Optional[Any] = None) -> int:
    """Send alerts held for quiet hours once the window ends. Returns how many went out."""
    when = _as_dt(now)
    if in_quiet_hours(when):
        return 0
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM ci_notifications WHERE suppressed_reason = 'quiet_hours' ORDER BY notif_id"
        ).fetchall()
    sent = 0
    for r in rows:
        route = tuple(json.loads(r["channels_json"]))
        delivered, error = _deliver(route, r["severity"], r["title"], r["body"],
                                    {"event_type": r["event_type"], "severity": r["severity"],
                                     "fingerprint": r["fingerprint"], "held": True})
        with store.write_tx() as conn:
            conn.execute("UPDATE ci_notifications SET suppressed_reason = NULL, delivered_json = ?, "
                         "error = ?, last_sent_at = ? WHERE notif_id = ?",
                         (json.dumps(delivered), error, _iso(when), r["notif_id"]))
        sent += 1
    return sent


def due_repeats(now: Optional[Any] = None) -> int:
    """Re-send unacknowledged P0 (every 5 min, 3 times) and P1 (one reminder after 30 min)."""
    when = _as_dt(now)
    quiet = in_quiet_hours(when)
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM ci_notifications WHERE acked_at IS NULL AND suppressed_reason IS NULL "
            "AND is_test = 0 AND severity IN ('P0','P1') ORDER BY notif_id"
        ).fetchall()
    sent = 0
    for r in rows:
        if r["event_type"] in NO_REPEAT_EVENTS or r["event_type"].startswith("deadman.resolved"):
            continue
        last = datetime.fromisoformat(r["last_sent_at"] or r["created_at"])
        if r["severity"] == "P0":
            if r["repeat_count"] >= P0_MAX_REPEATS or (when - last).total_seconds() < P0_REPEAT_EVERY_S:
                continue
        else:
            if quiet or r["repeat_count"] >= P1_MAX_REMINDERS \
                    or (when - last).total_seconds() < P1_REMINDER_AFTER_S:
                continue
        route = tuple(c for c in json.loads(r["channels_json"]) if c in _REAL_CHANNELS)
        delivered, error = _deliver(route, r["severity"], f"REMINDER {r['title']}", r["body"],
                                    {"event_type": r["event_type"], "severity": r["severity"],
                                     "fingerprint": r["fingerprint"], "repeat": r["repeat_count"] + 1})
        with store.write_tx() as conn:
            conn.execute("UPDATE ci_notifications SET repeat_count = repeat_count + 1, last_sent_at = ?, "
                         "error = ? WHERE notif_id = ?", (_iso(when), error, r["notif_id"]))
        sent += 1
    return sent


# ---------------------------------------------------------------------------
# Acknowledgement and reads
# ---------------------------------------------------------------------------


def ack(notif_id: int, operator: str, *, now: Optional[Any] = None) -> None:
    name = (operator or "").strip()
    if name.lower() in config.RESERVED_ACTOR_NAMES:
        raise ValueError(f"acknowledgement must come from a named operator, not {operator!r}")
    with store.write_tx() as conn:
        cur = conn.execute("UPDATE ci_notifications SET acked_at = ?, acked_by = ? "
                           "WHERE notif_id = ? AND acked_at IS NULL", (_iso(_as_dt(now)), name, notif_id))
        if cur.rowcount == 0:
            exists = conn.execute("SELECT 1 FROM ci_notifications WHERE notif_id = ?", (notif_id,)).fetchone()
            if not exists:
                raise ValueError(f"notification {notif_id} not found")


def close_for_fingerprint(fingerprint: str, reason: str = "resolved", *, now: Optional[Any] = None) -> int:
    """Auto-close open alerts when the underlying incident clears. Not an operator ack."""
    with store.write_tx() as conn:
        cur = conn.execute(
            "UPDATE ci_notifications SET acked_at = ?, acked_by = ? WHERE fingerprint = ? "
            "AND acked_at IS NULL AND severity IN ('P0','P1') AND event_type != 'incident.resolved'",
            (_iso(_as_dt(now)), f"auto:{reason}", fingerprint),
        )
        return cur.rowcount


def list_inbox(*, unacked_only: bool = False, limit: int = 200) -> list:
    clause = "WHERE acked_at IS NULL" if unacked_only else ""
    with store.connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM ci_notifications {clause} ORDER BY notif_id DESC LIMIT ?", (int(limit),)
        ).fetchall()
    return [dict(r) for r in rows]


def banner_alerts() -> list:
    """Unacknowledged P0/P1 alerts the Admin tab shows as a banner."""
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM ci_notifications WHERE acked_at IS NULL AND severity IN ('P0','P1') "
            "AND suppressed_reason IS NULL AND is_test = 0 AND event_type NOT IN ('incident.resolved') "
            "ORDER BY severity ASC, notif_id DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def send_test(*, now: Optional[Any] = None) -> dict:
    """Clearly marked TEST alert through every real channel."""
    return notify("test", "P1", "test", "Notification test",
                  "This is a test from the CI agent. No action needed.", now=now, is_test=True)

"""Watch ``logs/releases.log`` (written by ``promote.sh`` and ``rollback.sh``).

Line format: ``YYYY-MM-DD HH:MM:SS | PROMOTED|ROLLBACK | <tag> | PID: n ...``. Read-only: the log is
only read, and this module keeps its own offset file beside the CI store.

* ROLLBACK  -> P1 notification and a ``ci_changes`` row flagged ``rolled_back``.
* PROMOTED  -> a ``ci_changes`` row, and a post-promotion watch for the next session so any new P0/P1
  there is labelled "possibly related". A promotion inside the market window is a freeze violation
  (notify only: the freeze itself is the human's ``promote.sh`` check, never ours).
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from app.ci_agent import config, notify, store

LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) \| (PROMOTED|ROLLBACK) \| (\S+)")


NOTIFY_MAX_AGE_S = 6 * 3600     # a release line older than this is recorded, never announced


def release_log_path() -> Path:
    override = os.environ.get("CUBERA_RELEASE_LOG")
    return Path(override) if override else config.DEV_DIR / "logs" / "releases.log"


def _state_path() -> Path:
    return config.ci_db_path().parent / "ci_release_watch.json"


def _load_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(st: dict) -> None:
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st), encoding="utf-8")


def parse_line(line: str) -> Optional[dict]:
    m = LINE_RE.match(line.strip())
    if not m:
        return None
    day, clock, kind, tag = m.groups()
    return {"at": f"{day}T{clock}+05:30", "date": day, "kind": kind, "tag": tag}


def in_freeze_window(at_iso: str) -> bool:
    """09:00 to the post-close buffer on a live session day (same bounds the monitor uses)."""
    from app.ci_agent.session_monitor import in_monitor_window

    return in_monitor_window(datetime.fromisoformat(at_iso))


def scan(*, path: Optional[Path] = None, now: Optional[datetime] = None) -> list:
    """Process release lines added since the last scan. Returns the new events."""
    path = Path(path or release_log_path())
    if not path.exists():
        return []
    st = _load_state()
    first_scan = "offset" not in st                       # history is recorded silently, never announced
    offset = int(st.get("offset", 0))
    size = path.stat().st_size
    if size < offset:
        offset = 0  # the log was rotated or truncated: start over, loudly cheap
    with open(path, "rb") as fh:
        fh.seek(offset)
        chunk = fh.read()
        new_offset = fh.tell()
    events = []
    for raw in chunk.decode("utf-8", "replace").splitlines():
        ev = parse_line(raw)
        if ev:
            events.append(ev)
    when = now or datetime.now(store.IST)
    for ev in events:
        age = (when - datetime.fromisoformat(ev["at"])).total_seconds()
        _record(ev, when, announce=not first_scan and age <= NOTIFY_MAX_AGE_S)
    st["offset"] = new_offset
    if any(e["kind"] == "PROMOTED" for e in events):
        last = [e for e in events if e["kind"] == "PROMOTED"][-1]
        st["post_promotion"] = {"tag": last["tag"], "at": last["at"], "date": last["date"],
                                "session": first_session_after(last["at"])}
    _save_state(st)
    return events


def _record(ev: dict, when: datetime, *, announce: bool = True) -> None:
    with store.write_tx() as conn:
        existing = conn.execute("SELECT id FROM ci_changes WHERE tag = ? AND kind = ? AND at = ?",
                                (ev["tag"], ev["kind"], ev["at"])).fetchone()
        if existing:
            return
        conn.execute("INSERT INTO ci_changes (tag, kind, at, rolled_back, backlog_ids_json) VALUES (?,?,?,?,'[]')",
                     (ev["tag"], ev["kind"], ev["at"], 1 if ev["kind"] == "ROLLBACK" else 0))
    if not announce:
        return
    if ev["kind"] == "ROLLBACK":
        notify.notify("release.rollback", "P1", f"ROLLBACK|{ev['tag']}|{ev['at']}",
                      f"Production rolled back to {ev['tag']}",
                      f"rollback.sh ran at {ev['at'][11:16]} IST. Check what failed and which backlog items "
                      "the promoted change carried.", now=when, cooldown_s=3600)
    elif in_freeze_window(ev["at"]):
        notify.notify("release.freeze_violation", "P1", f"FREEZE|{ev['tag']}|{ev['at']}",
                      f"{ev['tag']} was promoted during market hours",
                      f"Promoted at {ev['at'][11:16]} IST, inside the 09:00-15:45 window. Watch the live "
                      "monitor closely.", now=when, cooldown_s=3600)


def session_ran_promoted_code(session_date: str, promoted_at: str) -> bool:
    """True when this session date is one that ran the promoted code.

    A promote before the F&O close is live for that same session. A promote after
    the close is not, so a rerun of that day's evidence must not count as a recurrence.
    """
    first = first_session_after((promoted_at or "").replace(" ", "T"))
    return bool(first) and session_date >= first


def first_session_after(at_iso: str) -> Optional[str]:
    """The first live session that runs with the promoted code: the same day if it went live before the
    F&O close, otherwise the next live session day."""
    from data.session_calendar import clock_for, is_live_session_day

    at = datetime.fromisoformat(at_iso)
    day = at.date()
    for step in range(10):
        d = day + timedelta(days=step)
        if not is_live_session_day(d):
            continue
        if step == 0:
            minutes = at.hour * 60 + at.minute
            if minutes >= clock_for(d).fno_close_min:
                continue
        return d.isoformat()
    return None


def watch_note(session_date: str) -> Optional[str]:
    """Label for live incidents raised in the first session after a promotion."""
    pp = _load_state().get("post_promotion")
    if not pp or pp.get("session") != session_date:
        return None
    return f"Post-promotion watch: {pp['tag']} went live {pp['at'][:16].replace('T', ' ')} IST; possibly related."

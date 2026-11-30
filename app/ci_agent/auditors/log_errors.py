"""W11 error logs: repeated ERROR/CRITICAL lines that never reach ``ops_events``.

A narrator that crashes 107 times or a helper that raises every cycle only shows up in
the JSON logs. Lines are grouped by logger plus a digit-normalised message so one
recurring defect is one finding, not hundreds.

Source: ``logs/ingest.jsonl*`` and ``logs/web.jsonl*`` (rotated). Only files modified on or
after the session date are read, and only lines stamped with that date count.
"""
from __future__ import annotations

import collections
import json
import re
from datetime import datetime

from .base import AuditContext, AuditResult, no_data

WORKFLOW = "log_errors"
TITLE = "Error logs"
LOG_STEMS = ("ingest.jsonl", "web.jsonl")

GROUP_P2_MIN = 20
GROUP_P1_MIN = 100
MAX_GROUPS_REPORTED = 8
_DIGITS = re.compile(r"\d+(\.\d+)?")


def normalise(msg: str) -> str:
    """Hand-checkable: 'timeout after 30s on 5 strikes' -> 'timeout after #s on # strikes'."""
    return _DIGITS.sub("#", str(msg or ""))[:120]


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    log_dir = ctx.path("logs")
    if not log_dir.is_dir():
        return no_data(r, "logs/ folder missing", severity="P3").finalize()

    day_start = datetime.fromisoformat(ctx.session_date).timestamp()
    files = [p for stem in LOG_STEMS for p in sorted(log_dir.glob(f"{stem}*"))
             if p.is_file() and p.stat().st_mtime >= day_start]
    groups = collections.Counter()
    first_last = {}
    procs = collections.defaultdict(collections.Counter)
    scanned = 0
    critical = 0
    for p in files:
        with p.open(errors="replace") as fh:
            for line in fh:
                if '"ERROR"' not in line and '"CRITICAL"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("level") not in ("ERROR", "CRITICAL") or not str(rec.get("ts", "")).startswith(ctx.session_date):
                    continue
                scanned += 1
                key = (rec.get("logger"), normalise(rec.get("msg")))
                procs[key][rec.get("process")] += 1
                groups[key] += 1
                critical += rec.get("level") == "CRITICAL"
                t = str(rec.get("ts"))[11:19]
                lo, hi = first_last.get(key, (t, t))
                first_last[key] = (min(lo, t), max(hi, t))

    r.metrics["files_read"] = [p.name for p in files]
    r.metrics["error_lines"] = scanned
    r.metrics["distinct_errors"] = len(groups)
    r.metrics["top"] = [{"logger": k[0], "msg": k[1], "count": n, "processes": dict(procs[k]),
                         "first": first_last[k][0], "last": first_last[k][1]}
                        for k, n in groups.most_common(MAX_GROUPS_REPORTED)]
    if not files:
        r.notes.append("no log file covers this date (rotated away); error audit is incomplete")
    for (logger, msg), n in groups.most_common(MAX_GROUPS_REPORTED):
        if n < GROUP_P2_MIN:
            break
        r.add(category="errors", key=f"{logger}|{msg}", severity="P1" if n >= GROUP_P1_MIN else "P2",
              title=f"{logger or 'unknown logger'} logged {n} errors: {msg[:90]}",
              evidence={"logger": logger, "msg": msg, "count": n, "processes": dict(procs[(logger, msg)]),
                        "first": first_last[(logger, msg)][0], "last": first_last[(logger, msg)][1]},
              checks=["reproduce from the first occurrence; confirm the error also degrades a user-visible output"])
    if critical:
        r.add(category="errors", key="critical-lines", severity="P1",
              title=f"{critical} CRITICAL log lines in one session", evidence={"count": critical})
    return r.finalize()

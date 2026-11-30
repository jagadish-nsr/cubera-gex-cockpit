"""Operational excellence: error budget, backups, capacity, permissions, DORA, agent quality, runbooks.

Every check measures and proposes. None of them changes a threshold, a schedule or the release
process, and none of them reads a secret (permission checks look at the file mode only).
Thresholds come from ``config/ci_agent.yaml`` (``ops:``) with the defaults below, so they are
changed in config, not in code.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import statistics
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from app.ci_agent import backlog, config, notify, store

DEFAULTS = {
    "slo_target": 0.99,                 # docs/sli-slo.md: readiness >= 99% of minutes
    "session_minutes": 360,             # 09:20-15:20
    "budget_warn_frac": 0.5,
    "budget_critical_frac": 1.0,
    "backup_max_age_h": 26,
    "quota_util": 0.8,
    "quota_minutes": 10,
    "disk_days_min": 14,
    "disk_min_samples": 3,
    "heartbeat_green": 0.95,
    "heartbeat_amber": 0.80,
    "cfr_green": 0.15,                  # change failure rate
    "cfr_amber": 0.30,
    "drill_max_age_days": 35,
    "rollback_window_days": 7,
}
RUNBOOK_DIR = "docs/runbooks"


def thresholds() -> dict:
    from app.ci_agent.llm.settings import DEFAULTS_PATH, _merge, _read, local_path

    raw = _merge(_read(DEFAULTS_PATH), _read(local_path())).get("ops") or {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in raw.items() if k in DEFAULTS})
    return out


def _stamp(now: Optional[datetime]) -> datetime:
    return (now or datetime.now(store.IST)).astimezone(store.IST)


# --------------------------------------------------------------------------- error budget

def budget_minutes(th: Optional[dict] = None) -> float:
    th = th or thresholds()
    return round(th["session_minutes"] * (1.0 - th["slo_target"]), 4)      # 360 * 0.01 = 3.6


def error_budget(not_ready_minutes: float, th: Optional[dict] = None) -> dict:
    th = th or thresholds()
    budget = budget_minutes(th)
    used = float(not_ready_minutes) / budget if budget else 0.0
    level = "CRITICAL" if used >= th["budget_critical_frac"] else ("WARN" if used >= th["budget_warn_frac"] else "OK")
    return {"budget_min": budget, "warn_at_min": round(budget * th["budget_warn_frac"], 4),
            "critical_at_min": round(budget * th["budget_critical_frac"], 4),
            "weekly_budget_min": round(budget * 5, 4), "used_min": float(not_ready_minutes),
            "used_pct": round(100.0 * used, 1), "level": level}


def _session_ticks(session_date: str) -> list:
    from app.ci_agent.weekly import SESSION_END_MIN, SESSION_START_MIN, _minute_of

    with store.connection() as conn:
        rows = conn.execute("SELECT ts, payload_json FROM ci_live_snapshots WHERE session_date = ? ORDER BY ts",
                            (session_date,)).fetchall()
    return [(r["ts"], json.loads(r["payload_json"])) for r in rows
            if SESSION_START_MIN <= _minute_of(r["ts"]) < SESSION_END_MIN]


def check_error_budget(session_date: str, now: Optional[datetime] = None) -> dict:
    """In-session: notify once at 50% (P2) and once at 100% (P1) of the day's readiness budget."""
    when = _stamp(now)
    ticks = _session_ticks(session_date)
    not_ready = sum(1 for _, p in ticks if p.get("ready") is False or p.get("reachable") is False)
    eb = error_budget(not_ready)
    if eb["level"] != "OK":
        crit = eb["level"] == "CRITICAL"
        notify.notify(f"ops.error_budget_{eb['level'].lower()}", "P1" if crit else "P2",
                      f"OPS|budget|{session_date}|{eb['level']}",
                      f"Readiness error budget {'exhausted' if crit else 'half used'} ({session_date})",
                      f"{eb['used_min']:.0f} not-ready minute(s) of {eb['budget_min']} allowed today "
                      f"({eb['used_pct']}%). Investigate Admin Observability before changing any threshold.",
                      now=when, cooldown_s=24 * 3600)
    return eb


def check_quota(session_date: str, now: Optional[datetime] = None) -> Optional[dict]:
    """Dhan chain-quota use above the limit for N consecutive ticks (one tick is one minute)."""
    th = thresholds()
    n = int(th["quota_minutes"])
    ticks = [p for _, p in _session_ticks(session_date)][-n:]
    utils = [p.get("chain_quota_util") for p in ticks]
    if len(ticks) < n or any(not isinstance(u, (int, float)) for u in utils):
        return None
    if all(u > th["quota_util"] for u in utils):
        notify.notify("ops.quota_high", "P2", f"OPS|quota|{session_date}", "Dhan chain quota is running hot",
                      f"Chain calls stayed above {int(th['quota_util'] * 100)}% of the per-minute ceiling for {n} "
                      "minutes. Look for a second /optionchain caller or a retry storm.",
                      now=_stamp(now), cooldown_s=3600)
    return {"min": min(utils), "max": max(utils), "ticks": len(utils)}


# --------------------------------------------------------------------------- backups, disk, permissions

def backup_roots() -> list:
    return [config.PROD_DIR / "data" / "journal" / "backups", config.DEV_DIR / "data" / "journal" / "backups"]


def backup_status(now: Optional[datetime] = None, roots: Optional[list] = None) -> dict:
    when = _stamp(now)
    newest, found = None, None
    for root in roots or backup_roots():
        for manifest in Path(root).glob("*/MANIFEST.txt"):
            if manifest.parent.name.startswith("scratch"):
                continue
            mtime = datetime.fromtimestamp(manifest.stat().st_mtime, store.IST)
            if newest is None or mtime > newest:
                newest, found = mtime, manifest
    if newest is None:
        return {"status": "MISSING", "age_h": None, "newest": None}
    age_h = round((when - newest).total_seconds() / 3600.0, 1)
    return {"status": "FRESH" if age_h <= thresholds()["backup_max_age_h"] else "STALE", "age_h": age_h,
            "newest": str(found.parent.name)}


def check_backups(now: Optional[datetime] = None, roots: Optional[list] = None) -> dict:
    when = _stamp(now)
    st = backup_status(when, roots)
    from app.ci_agent.evaluator import is_session_day

    if st["status"] != "FRESH" and is_session_day(when.date()):
        why = "no backup manifest found" if st["status"] == "MISSING" else f"newest backup is {st['age_h']} h old"
        notify.notify("ops.backup_stale", "P1", f"OPS|backup|{when.date().isoformat()}", "Journal backup is not fresh",
                      f"{why} (limit {thresholds()['backup_max_age_h']} h). Run scripts/backup_journals.py; "
                      "see docs/backup-restore.md.", now=when, cooldown_s=12 * 3600)
    return st


def _samples_path() -> Path:
    return config.ci_db_path().parent / "ci_ops_samples.json"


def record_disk_sample(root: Optional[Path] = None, now: Optional[datetime] = None) -> dict:
    when = _stamp(now)
    root = Path(root or config.PROD_DIR)
    usage = shutil.disk_usage(root if root.exists() else Path("/"))
    logs = sum(f.stat().st_size for f in (root / "logs").glob("*") if f.is_file()) if (root / "logs").is_dir() else 0
    sample = {"date": when.date().isoformat(), "free_bytes": usage.free, "logs_bytes": logs}
    try:
        samples = json.loads(_samples_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        samples = []
    samples = [s for s in samples if s.get("date") != sample["date"]] + [sample]
    _samples_path().parent.mkdir(parents=True, exist_ok=True)
    _samples_path().write_text(json.dumps(samples[-60:]), encoding="utf-8")
    return sample


def disk_forecast() -> dict:
    """Days until the volume is full at the average daily shrink of free space. Needs >= min samples."""
    th = thresholds()
    try:
        samples = json.loads(_samples_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        samples = []
    if len(samples) < th["disk_min_samples"]:
        return {"status": "insufficient history", "samples": len(samples)}
    first, last = samples[0], samples[-1]
    days = max(1, (date.fromisoformat(last["date"]) - date.fromisoformat(first["date"])).days)
    shrink_per_day = (first["free_bytes"] - last["free_bytes"]) / days
    free_gb = round(last["free_bytes"] / 1e9, 1)
    if shrink_per_day <= 0:
        return {"status": "ok", "free_gb": free_gb, "days_to_full": None, "samples": len(samples)}
    d = round(last["free_bytes"] / shrink_per_day, 1)
    return {"status": "low" if d < th["disk_days_min"] else "ok", "free_gb": free_gb, "days_to_full": d,
            "shrink_gb_per_day": round(shrink_per_day / 1e9, 3), "samples": len(samples)}


def check_disk(now: Optional[datetime] = None) -> dict:
    fc = disk_forecast()
    if fc["status"] == "low":
        notify.notify("ops.disk_low", "P2", "OPS|disk", "Disk is forecast to fill soon",
                      f"{fc['free_gb']} GB free, shrinking {fc['shrink_gb_per_day']} GB/day: about "
                      f"{fc['days_to_full']} days left (limit {thresholds()['disk_days_min']}).",
                      now=_stamp(now), cooldown_s=24 * 3600)
    return fc


def permission_drift(root: Optional[Path] = None) -> list:
    """Mode and existence only. Contents are never opened. A group- or world-readable secret is drift."""
    root = Path(root or config.PROD_DIR)
    out = []
    for rel in (".env", "data/.dhan_token"):
        p = root / rel
        if not p.exists():
            continue
        mode = stat.S_IMODE(p.stat().st_mode)
        if mode & 0o077:
            out.append({"path": rel, "mode": oct(mode), "problem": "readable by group or others"})
    return out


def check_permissions(now: Optional[datetime] = None, root: Optional[Path] = None) -> list:
    drift = permission_drift(root)
    for d in drift:
        notify.notify("ops.permission_drift", "P2", f"OPS|perm|{d['path']}", f"{d['path']} permissions drifted",
                      f"Mode is {d['mode']} ({d['problem']}). Run chmod 600; contents were not read.",
                      now=_stamp(now), cooldown_s=24 * 3600)
    return drift


def check_redactions(now: Optional[datetime] = None) -> int:
    """Any LLM call in the last day whose prompt needed redaction. The alert never contains the secret."""
    since = ((_stamp(now)) - timedelta(days=1)).isoformat(timespec="seconds")
    with store.connection() as conn:
        n = conn.execute("SELECT COALESCE(SUM(redactions),0) FROM ci_agent_runs WHERE started_at >= ?",
                         (since,)).fetchone()[0]
    if n:
        notify.notify("ops.redaction", "P2", "OPS|redaction", "Secret scanner redacted outbound text",
                      f"{n} value(s) were redacted from prompts sent to a provider in the last day. Find how a "
                      "secret-like string reached a source file or evidence.", now=_stamp(now), cooldown_s=24 * 3600)
    return int(n)


def check_llm_caps(settings, now: Optional[datetime] = None) -> list:
    from app.ci_agent.llm import ledger

    hit = []
    for role, rc in settings.roles.items():
        if rc.max_calls_per_week and ledger.calls_this_week(role, rc.provider) >= rc.max_calls_per_week:
            hit.append(f"{role}/{rc.provider}")
            notify.notify("ops.llm_cap", "P2", f"OPS|cap|{role}", f"Weekly {role} call cap reached",
                          f"{rc.provider} reached {rc.max_calls_per_week} calls this week; the agent falls back to "
                          "deterministic checks only.", now=_stamp(now), cooldown_s=24 * 3600)
    return hit


# --------------------------------------------------------------------------- DORA

def dora(start: str, end: str) -> dict:
    """``start``/``end`` are YYYY-MM-DD, end exclusive. Hand-checkable on a fixture."""
    th = thresholds()
    with store.connection() as conn:
        promos = [dict(r) for r in conn.execute(
            "SELECT * FROM ci_changes WHERE kind = 'PROMOTED' AND at >= ? AND at < ? ORDER BY at", (start, end))]
        rollbacks = [dict(r) for r in conn.execute(
            "SELECT * FROM ci_changes WHERE kind = 'ROLLBACK' AND at >= ? ORDER BY at", (start,))]
        items = {r["promoted_tag"]: [] for r in conn.execute("SELECT DISTINCT promoted_tag FROM ci_backlog_items "
                                                             "WHERE promoted_tag IS NOT NULL")}
        for r in conn.execute("SELECT * FROM ci_backlog_items WHERE promoted_tag IS NOT NULL"):
            items[r["promoted_tag"]].append(dict(r))
        weeks = max(1.0, (date.fromisoformat(end) - date.fromisoformat(start)).days / 7.0)
        incidents = conn.execute("SELECT first_seen_at, resolved_at FROM ci_incidents WHERE severity IN ('P0','P1') "
                                 "AND resolved_at IS NOT NULL AND session_date >= ? AND session_date < ?",
                                 (start, end)).fetchall()
        failed = 0
        lead = []
        for p in promos:
            at = datetime.fromisoformat(p["at"])
            bad = any(0 <= (datetime.fromisoformat(rb["at"]) - at).total_seconds() <= th["rollback_window_days"] * 86400
                      for rb in rollbacks)
            for it in items.get(p["tag"], []):
                if it["approved_at"]:
                    lead.append((at - datetime.fromisoformat(it["approved_at"])).total_seconds() / 3600.0)
                if conn.execute("SELECT 1 FROM ci_backlog_transitions WHERE item_id = ? AND to_status IN "
                                "('REGRESSION','FIX_FAILED') AND at >= ?", (it["id"], p["at"])).fetchone():
                    bad = True
            failed += 1 if bad else 0
    mttr = [(datetime.fromisoformat(r["resolved_at"]) - datetime.fromisoformat(r["first_seen_at"])).total_seconds() / 60.0
            for r in incidents]
    return {
        "promotions": len(promos), "deployment_frequency_per_week": round(len(promos) / weeks, 2),
        "lead_time_hours": round(statistics.mean(lead), 1) if lead else None,
        "change_failure_rate": round(failed / len(promos), 3) if promos else None,
        "failed_changes": failed,
        "mttr_minutes": round(statistics.mean(mttr), 1) if mttr else None, "p0_p1_incidents_resolved": len(mttr),
    }


# --------------------------------------------------------------------------- agent quality

def agent_quality(start: str, end: str) -> dict:
    th = thresholds()
    from app.ci_agent.evaluator import is_session_day

    days = []
    d = date.fromisoformat(start)
    while d < date.fromisoformat(end):
        if is_session_day(d):
            days.append(d.isoformat())
        d += timedelta(days=1)
    expected = ok = 0
    with store.connection() as conn:
        for day in days:
            for job in ("ci-monitor", "eval-close"):
                expected += 1
                row = conn.execute("SELECT status FROM ci_job_runs WHERE job = ? AND (substr(started_at,1,10) = ? "
                                   "OR scheduled_for = ?) ORDER BY id DESC LIMIT 1", (job, day, day)).fetchone()
                ok += 1 if row and row["status"] == "OK" else 0
        planned = [r["item_id"] for r in conn.execute(
            "SELECT item_id FROM ci_backlog_transitions WHERE to_status = 'PLANNED' ORDER BY id DESC LIMIT 20")]
        approved = [i for i in set(planned) if conn.execute(
            "SELECT 1 FROM ci_backlog_transitions WHERE item_id = ? AND to_status = 'APPROVED'", (i,)).fetchone()]
        fixes = conn.execute("SELECT COUNT(*) FROM ci_backlog_transitions WHERE to_status = 'APPLYING'").fetchone()[0]
        fix_failed = conn.execute("SELECT COUNT(*) FROM ci_backlog_transitions WHERE to_status = 'FIX_FAILED'").fetchone()[0]
        runs = conn.execute("SELECT status, COUNT(*) n FROM ci_agent_runs WHERE role = 'planner' GROUP BY status").fetchall()
        broken = [r["detector"] for r in conn.execute("SELECT detector FROM ci_detector_status WHERE status = 'BROKEN'")]
        canary_n = conn.execute("SELECT COUNT(*) FROM ci_detector_status").fetchone()[0]
    by = {r["status"]: r["n"] for r in runs}
    calls = sum(by.get(s, 0) for s in ("OK", "INVALID", "ERROR"))
    share = round(ok / expected, 3) if expected else None
    return {
        "heartbeat_share": share, "heartbeat_expected": expected, "heartbeat_ok": ok,
        "planner_approval_rate": round(len(approved) / len(set(planned)), 3) if planned else None,
        "planner_items_considered": len(set(planned)),
        "planner_validator_rejection_rate": round(by.get("INVALID", 0) / calls, 3) if calls else None,
        "fix_failed_rate": round(fix_failed / fixes, 3) if fixes else None,
        "canary_detectors": canary_n, "canary_broken": broken,
        "heartbeat_threshold": {"green": th["heartbeat_green"], "amber": th["heartbeat_amber"]},
    }


# --------------------------------------------------------------------------- drills

def _drills_path() -> Path:
    return config.ci_db_path().parent / "ci_drills.json"


DRILL_KINDS = ("restore", "rollback", "chaos")


def record_drill(kind: str, ok: bool, *, operator: str, rto_s: Optional[float] = None, note: str = "",
                 now: Optional[datetime] = None) -> dict:
    if kind not in DRILL_KINDS:
        raise ValueError(f"drill kind must be one of {DRILL_KINDS}")
    if not (operator or "").strip():
        raise ValueError("an operator name is required")
    when = _stamp(now)
    try:
        data = json.loads(_drills_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[kind] = {"at": when.isoformat(timespec="seconds"), "ok": bool(ok), "rto_s": rto_s, "by": operator.strip(),
                  "note": note[:200]}
    _drills_path().parent.mkdir(parents=True, exist_ok=True)
    _drills_path().write_text(json.dumps(data), encoding="utf-8")
    if not ok:
        notify.notify("ops.drill_failed", "P1", f"OPS|drill|{kind}", f"{kind} drill failed",
                      f"{note[:200] or 'no detail'} (recorded by {operator}). A failed drill is a P1 backlog item.",
                      now=when, cooldown_s=24 * 3600)
        f = backlog.Finding.create(workflow="ops", category="OPS_EXCELLENCE", key=f"drill-failed-{kind}",
                                   severity="P1", title=f"The {kind} drill failed",
                                   evidence={"at": data[kind]["at"], "note": note[:200]})
        backlog.upsert_findings([f], when.date().isoformat())
    return data[kind]


def drill_status(now: Optional[datetime] = None) -> dict:
    when = _stamp(now)
    try:
        data = json.loads(_drills_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    limit = thresholds()["drill_max_age_days"]
    out = {}
    for kind in DRILL_KINDS:
        d = data.get(kind)
        if not d:
            out[kind] = {"status": "NEVER_RUN"}
            continue
        age = (when - datetime.fromisoformat(d["at"])).days
        out[kind] = {**d, "age_days": age,
                     "status": "FAILED" if not d["ok"] else ("STALE" if age > limit else "OK")}
    return out


# --------------------------------------------------------------------------- runbooks

# fingerprint fragment -> runbook family (docs/runbooks/<family>.md)
RUNBOOK_FAMILIES = (
    ("readiness.feed-silence", "spot-feed-silence"), ("readiness.spot-stale", "spot-feed-silence"),
    ("readiness.ingest-heartbeat", "ingest-heartbeat-stale"),
    ("readiness.chain-gap", "chain-gate-starvation"), ("ops.gate-wait", "chain-gate-starvation"),
    ("readiness.lkgs-degraded", "chain-gate-starvation"), ("logs.book-stale", "chain-gate-starvation"),
    ("topology.split-brain", "split-brain"),
    ("ops.wal", "wal-growth"),
    ("readiness.token", "token-floor"),
    ("release.rollback", "promotion-rollback"), ("ROLLBACK|", "promotion-rollback"),
    ("Missing session VWAP", "ideas-vwap-blackout"), ("vwap", "ideas-vwap-blackout"),
)


def runbook_family(fingerprint: str) -> Optional[str]:
    for frag, fam in RUNBOOK_FAMILIES:
        if frag.lower() in (fingerprint or "").lower():
            return fam
    return None


def runbook_link(fingerprint: str, root: Optional[Path] = None) -> Optional[str]:
    fam = runbook_family(fingerprint)
    if not fam:
        return None
    return f"{RUNBOOK_DIR}/{fam}.md" if (Path(root or config.DEV_DIR) / RUNBOOK_DIR / f"{fam}.md").is_file() else None


def missing_runbooks(root: Optional[Path] = None) -> list:
    root = Path(root or config.DEV_DIR)
    fams = sorted({fam for _, fam in RUNBOOK_FAMILIES})
    return [f for f in fams if not (root / RUNBOOK_DIR / f"{f}.md").is_file()]


def file_runbook_findings(root: Optional[Path] = None, now: Optional[datetime] = None) -> list:
    """A P0/P1 family with no runbook is itself a backlog finding (OPS_EXCELLENCE, P2)."""
    when = _stamp(now)
    findings = [backlog.Finding.create(workflow="ops", category="OPS_EXCELLENCE", key=f"runbook-missing-{fam}",
                                       severity="P2", title=f"No runbook for the {fam} family",
                                       evidence={"expected": f"{RUNBOOK_DIR}/{fam}.md"})
                for fam in missing_runbooks(root)]
    return backlog.upsert_findings(findings, when.date().isoformat()) if findings else []

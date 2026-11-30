"""Weekly quality metrics. Deterministic: SQL and JSON in, numbers out. No LLM, no generated text.

``compute(week)`` returns one ``facts`` dict. Everything the postmortem narrative says must come from
it, and anything that cannot be measured is reported as ``not_measured`` with the reason, never as a
guess. Market outcomes live under their own key and are never scored as software quality.

Assumption stated in the output: each monitor tick stands for one minute (the monitor runs every 60 s).
Minutes the monitor did not observe are reported as ``unobserved``, never counted as ready.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional

from app.ci_agent import store
from app.ci_agent.auditors.base import percentile

SESSION_START_MIN = 9 * 60 + 20       # readiness SLO window, docs/sli-slo.md
SESSION_END_MIN = 15 * 60 + 20
SESSION_MINUTES = SESSION_END_MIN - SESSION_START_MIN   # 360
BURN_POSTMORTEM_PCT = 1.0
CHAIN_GAP_POSTMORTEM_S = 120.0
MIN_HISTORY_WEEKS = 2
TREND_WEEKS = 4
MINUTES_PER_TICK = 1
REJECT_REASONS = ("not a defect", "accepted risk", "duplicate")
OUTCOME_LABEL = "decision outcome, not an engineering metric"


# --------------------------------------------------------------------------- weeks

def parse_week(week: str) -> tuple:
    """``2026-W48`` -> (monday, friday)."""
    try:
        year, num = week.upper().split("-W")
        monday = date.fromisocalendar(int(year), int(num), 1)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"week must look like 2026-W48, got {week!r}") from exc
    return monday, monday + timedelta(days=4)


def week_label(day: date) -> str:
    iso = day.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def last_full_week(today: date) -> str:
    """The Mon-Fri week the Saturday job reports: this week from Saturday, else the previous one."""
    if today.weekday() >= 5:
        return week_label(today)
    return week_label(today - timedelta(days=today.weekday() + 1))


def trading_days(week: str) -> list:
    from data.holidays import is_trading_day
    mon, fri = parse_week(week)
    return [(mon + timedelta(days=i)).isoformat() for i in range(5) if is_trading_day(mon + timedelta(days=i))]


def _in_week(day: str, week: str) -> bool:
    mon, fri = parse_week(week)
    return mon.isoformat() <= day <= fri.isoformat()


def _minute_of(ts: str) -> int:
    t = datetime.fromisoformat(ts).astimezone(store.IST)
    return t.hour * 60 + t.minute


def _round(v: Optional[float], n: int = 2) -> Optional[float]:
    return None if v is None else round(v, n)


# --------------------------------------------------------------------------- reliability

def reliability(conn, days: list) -> dict:
    per_day: dict = {}
    chain_gap: dict = defaultdict(float)
    gate_series: list = []
    for day in days:
        rows = conn.execute("SELECT ts, payload_json FROM ci_live_snapshots WHERE session_date = ? ORDER BY ts",
                            (day,)).fetchall()
        in_window = [(r["ts"], json.loads(r["payload_json"])) for r in rows
                     if SESSION_START_MIN <= _minute_of(r["ts"]) < SESSION_END_MIN]
        observed = len(in_window) * MINUTES_PER_TICK
        not_ready = sum(1 for _, p in in_window if p.get("ready") is False or p.get("reachable") is False)
        unreachable = sum(1 for _, p in in_window if p.get("reachable") is False)
        for _, p in in_window:
            for sym, age in (p.get("chain_age_s") or {}).items():
                if isinstance(age, (int, float)):
                    chain_gap[sym] = max(chain_gap[sym], float(age))
            gw = p.get("gate_wait_p95_ms")
            if isinstance(gw, (int, float)):
                gate_series.append(float(gw))
        burn_minutes = not_ready * MINUTES_PER_TICK
        per_day[day] = {
            "observed_minutes": observed,
            "unobserved_minutes": max(0, SESSION_MINUTES - observed),
            "not_ready_minutes": burn_minutes,
            "ready_minutes": observed - burn_minutes,
            "unreachable_ticks": unreachable,
            "burn_pct": _round(100.0 * burn_minutes / SESSION_MINUTES) if observed else None,
            "circuit_open_ticks": sum(1 for _, p in in_window if p.get("open_circuits")),
            "watchdog_restarts": max([p.get("watchdog_restarts") or 0 for _, p in in_window] or [0]),
        }
    burns = [d["burn_pct"] for d in per_day.values() if d["burn_pct"] is not None]
    return {
        "assumption": f"one monitor tick = {MINUTES_PER_TICK} minute; unobserved minutes are not counted as ready",
        "session_window": "09:20-15:20 IST",
        "per_day": per_day,
        "mean_burn_pct": _round(statistics.mean(burns)) if burns else None,
        "worst_burn_pct": max(burns) if burns else None,
        "ready_minutes": sum(d["ready_minutes"] for d in per_day.values()),
        "unobserved_minutes": sum(d["unobserved_minutes"] for d in per_day.values()),
        "chain_max_age_s": {k: _round(v, 1) for k, v in sorted(chain_gap.items())},
        "gate_wait_p95_ms_series": {"p50": _round(percentile(gate_series, 50), 1),
                                    "p95": _round(percentile(gate_series, 95), 1), "ticks": len(gate_series)},
        "circuit_open_ticks": sum(d["circuit_open_ticks"] for d in per_day.values()),
        "watchdog_restarts": sum(d["watchdog_restarts"] for d in per_day.values()),
    }


# --------------------------------------------------------------------------- workflows

def workflow_matrix(conn, days: list) -> dict:
    cells: dict = defaultdict(dict)
    for day in days:
        for r in conn.execute("SELECT workflow, verdict FROM ci_session_evals WHERE session_date = ?", (day,)):
            cells[r["workflow"]][day] = r["verdict"]
    out, total_pass, total = {}, 0, 0
    for wf, by_day in sorted(cells.items()):
        scored = [v for v in by_day.values() if v in ("PASS", "WARN", "FAIL")]
        passes = sum(1 for v in scored if v == "PASS")
        out[wf] = {"cells": by_day, "pass_rate_pct": _round(100.0 * passes / len(scored), 1) if scored else None,
                   "scored": len(scored)}
        total_pass += passes
        total += len(scored)
    return {"workflows": out, "overall_pass_rate_pct": _round(100.0 * total_pass / total, 1) if total else None,
            "scored_cells": total}


# --------------------------------------------------------------------------- items

def _week_evidence(conn, week: str) -> dict:
    mon, fri = parse_week(week)
    rows = conn.execute(
        "SELECT i.id, i.fingerprint, i.title, i.severity, i.status, i.first_seen, i.promoted_at, "
        "e.session_date FROM ci_backlog_evidence e JOIN ci_backlog_items i ON i.id = e.item_id "
        "WHERE e.session_date BETWEEN ? AND ?", (mon.isoformat(), fri.isoformat())).fetchall()
    by_item: dict = {}
    for r in rows:
        d = by_item.setdefault(r["id"], {"id": r["id"], "fingerprint": r["fingerprint"], "title": r["title"],
                                         "severity": r["severity"], "status": r["status"],
                                         "first_seen": r["first_seen"], "sessions": []})
        d["sessions"].append(r["session_date"])
    for d in by_item.values():
        d["sessions"] = sorted(set(d["sessions"]))
    return by_item


def recurrence(conn, week: str, by_item: dict) -> dict:
    mon, fri = parse_week(week)
    recurring = [{"id": d["id"], "title": d["title"], "sessions": d["sessions"]}
                 for d in by_item.values() if len(d["sessions"]) >= 2]
    chronic = []
    for d in by_item.values():
        weeks = {week_label(date.fromisoformat(r["session_date"])) for r in conn.execute(
            "SELECT session_date FROM ci_backlog_evidence WHERE item_id = ? AND session_date <= ?",
            (d["id"], fri.isoformat()))}
        if len(weeks) >= 3:
            n = conn.execute("SELECT occurrence_count FROM ci_backlog_items WHERE id = ?", (d["id"],)).fetchone()[0]
            chronic.append({"id": d["id"], "title": d["title"], "weeks": sorted(weeks), "first_seen": d["first_seen"],
                            "occurrences": n, "status": d["status"]})
    regressions = [dict(id=r["item_id"], at=r["at"], note=r["note"]) for r in conn.execute(
        "SELECT item_id, at, note FROM ci_backlog_transitions WHERE to_status = 'REGRESSION' AND at >= ? AND at < ?",
        (mon.isoformat(), (fri + timedelta(days=3)).isoformat()))]
    return {"recurring": sorted(recurring, key=lambda x: x["id"]), "chronic": sorted(chronic, key=lambda x: x["id"]),
            "regressions": regressions}


def throughput(conn, week: str) -> dict:
    mon, fri = parse_week(week)
    lo, hi = mon.isoformat(), (fri + timedelta(days=3)).isoformat()   # Fri evening through the Saturday run
    counts = {k: 0 for k in ("proposed", "approved", "promoted", "fix_failed", "regression", "verified")}
    to_key = {"PROPOSED": "proposed", "APPROVED": "approved", "PROMOTED": "promoted", "FIX_FAILED": "fix_failed",
              "REGRESSION": "regression", "VERIFIED": "verified"}
    for r in conn.execute("SELECT to_status, COUNT(*) n FROM ci_backlog_transitions WHERE at >= ? AND at < ? "
                          "GROUP BY to_status", (lo, hi)):
        if r["to_status"] in to_key:
            counts[to_key[r["to_status"]]] = r["n"]
    counts["rollbacks"] = conn.execute("SELECT COUNT(*) FROM ci_changes WHERE kind = 'ROLLBACK' AND at >= ? AND at < ?",
                                       (lo, hi)).fetchone()[0]
    return counts


def detection(conn, week: str, by_item: dict) -> dict:
    """Lag from a live incident opening to its first alert, and first-seen to promoted for fixed items.

    True mean-time-to-detect (first occurrence to first observation) is not measurable from the data
    we hold, so it is reported as not_measured instead of being approximated.
    """
    mon, fri = parse_week(week)
    lags = []
    for r in conn.execute("SELECT fingerprint, first_seen_at FROM ci_incidents WHERE session_date BETWEEN ? AND ?",
                          (mon.isoformat(), fri.isoformat())):
        n = conn.execute("SELECT MIN(created_at) FROM ci_notifications WHERE fingerprint = ? "
                         "AND event_type IN ('incident.new','incident.escalated') AND is_test = 0 AND created_at >= ?",
                         (r["fingerprint"], r["first_seen_at"])).fetchone()[0]
        if n:
            lags.append((datetime.fromisoformat(n) - datetime.fromisoformat(r["first_seen_at"])).total_seconds())
    ttf = []
    for r in conn.execute("SELECT first_seen, promoted_at FROM ci_backlog_items WHERE promoted_at IS NOT NULL "
                          "AND promoted_at >= ? AND promoted_at < ?",
                          (mon.isoformat(), (fri + timedelta(days=3)).isoformat())):
        ttf.append((datetime.fromisoformat(r["promoted_at"]).date() - date.fromisoformat(r["first_seen"])).days)
    return {
        "mttd": {"status": "not_measured", "reason": "first occurrence time is not recorded for post-session findings"},
        "alert_lag_s": {"mean": _round(statistics.mean(lags), 1) if lags else None,
                        "max": _round(max(lags), 1) if lags else None, "incidents": len(lags)},
        "mean_days_first_seen_to_promoted": _round(statistics.mean(ttf), 1) if ttf else None,
        "promoted_in_week": len(ttf),
    }


def noise(conn, week: str) -> dict:
    mon, fri = parse_week(week)
    inc = conn.execute("SELECT COUNT(*) n, SUM(backlog_item_id IS NOT NULL) linked, SUM(flap_count > 3) flapping "
                       "FROM ci_incidents WHERE session_date BETWEEN ? AND ?",
                       (mon.isoformat(), fri.isoformat())).fetchone()
    total, linked = inc["n"] or 0, inc["linked"] or 0
    rejected: dict = {k: 0 for k in REJECT_REASONS}
    rejected["other"] = 0
    for r in conn.execute("SELECT note FROM ci_backlog_transitions WHERE to_status = 'REJECTED' AND at >= ? AND at < ?",
                          (mon.isoformat(), (fri + timedelta(days=3)).isoformat())):
        note = (r["note"] or "").lower()
        rejected[next((k for k in REJECT_REASONS if k in note), "other")] += 1
    stale = [dict(r) for r in conn.execute(
        "SELECT id, title, occurrence_count FROM ci_backlog_items WHERE status = 'PROPOSED' AND severity IN ('P2','P3') "
        "AND occurrence_count >= 3 ORDER BY id")]
    return {
        "incidents": total,
        "alert_precision_pct": _round(100.0 * linked / total, 1) if total else None,
        "flapping_incidents": inc["flapping"] or 0,
        "rejections_by_reason": rejected,
        "never_actioned_low_severity": stale,
        "log_noise": {"status": "not_measured", "reason": "log flood counts are not stored per session yet"},
    }


def notifications(conn, week: str) -> dict:
    mon, fri = parse_week(week)
    lo, hi = mon.isoformat(), (fri + timedelta(days=3)).isoformat()
    rows = conn.execute("SELECT * FROM ci_notifications WHERE created_at >= ? AND created_at < ? AND is_test = 0",
                        (lo, hi)).fetchall()
    by_sev: dict = defaultdict(int)
    ack_s, repeats, suppressed, failures = [], 0, 0, 0
    for r in rows:
        by_sev[r["severity"]] += 1
        repeats += r["repeat_count"] or 0
        suppressed += r["suppressed_count"] or 0
        failures += 1 if r["error"] else 0
        if r["acked_at"] and r["acked_by"] and not str(r["acked_by"]).startswith("auto:"):
            ack_s.append((datetime.fromisoformat(r["acked_at"]) - datetime.fromisoformat(r["created_at"])).total_seconds())
    return {"by_severity": dict(by_sev), "repeats": repeats, "suppressed": suppressed, "delivery_failures": failures,
            "median_time_to_ack_s": _round(statistics.median(ack_s), 1) if ack_s else None, "acked": len(ack_s)}


def market_outcomes(conn, days: list) -> dict:
    out: dict = {"label": OUTCOME_LABEL, "by_workflow": {}}
    for wf in ("go_paper", "recommendations"):
        per: dict = {}
        for day in days:
            row = conn.execute("SELECT metrics_json FROM ci_session_evals WHERE session_date = ? AND workflow = ?",
                               (day, wf)).fetchone()
            if row:
                per[day] = json.loads(row["metrics_json"] or "{}")
        out["by_workflow"][wf] = per
    return out


# --------------------------------------------------------------------------- postmortem triggers

def major_incidents(conn, week: str, by_item: dict, rel: dict) -> list:
    """Items that get their own postmortem: P0/P1, a data-truth fault, a restart, a chain silence."""
    mon, fri = parse_week(week)
    picked: dict = {}
    for d in by_item.values():
        if d["severity"] in ("P0", "P1"):
            picked[d["id"]] = {"id": d["id"], "title": d["title"], "severity": d["severity"], "status": d["status"],
                               "sessions": d["sessions"], "triggers": [f"{d['severity']} item"]}
    for r in conn.execute("SELECT * FROM ci_incidents WHERE session_date BETWEEN ? AND ? AND backlog_item_id IS NOT NULL",
                          (mon.isoformat(), fri.isoformat())):
        item = picked.get(r["backlog_item_id"])
        if item is not None:
            item.setdefault("incidents", []).append({
                "fingerprint": r["fingerprint"], "session": r["session_date"], "first_seen_at": r["first_seen_at"],
                "resolved_at": r["resolved_at"], "ticks": r["tick_count"], "severity": r["severity"]})
    window_flags = []
    for day, d in rel["per_day"].items():
        if d["burn_pct"] is not None and d["burn_pct"] > BURN_POSTMORTEM_PCT:
            window_flags.append({"trigger": "readiness_burn", "session": day, "burn_pct": d["burn_pct"]})
        if d["watchdog_restarts"]:
            window_flags.append({"trigger": "watchdog_restart", "session": day, "count": d["watchdog_restarts"]})
    for sym, age in rel["chain_max_age_s"].items():
        if age is not None and age > CHAIN_GAP_POSTMORTEM_S:
            window_flags.append({"trigger": "chain_silence", "symbol": sym, "max_age_s": age})
    rollbacks = [dict(r) for r in conn.execute(
        "SELECT tag, at FROM ci_changes WHERE kind = 'ROLLBACK' AND at >= ? AND at < ?",
        (mon.isoformat(), (fri + timedelta(days=3)).isoformat()))]
    for rb in rollbacks:
        window_flags.append({"trigger": "rollback", "tag": rb["tag"], "at": rb["at"]})
    return [dict(sorted(v.items())) for _, v in sorted(picked.items())] + [{"window_flag": f} for f in window_flags]


# --------------------------------------------------------------------------- trend

TREND_KEYS = (
    ("reliability", "mean_burn_pct"), ("reliability", "worst_burn_pct"),
    ("workflow_matrix", "overall_pass_rate_pct"), ("noise", "alert_precision_pct"),
)


def _dig(d: dict, path: tuple):
    for k in path:
        d = d.get(k) if isinstance(d, dict) else None
    return d


def trend(conn, week: str, facts: dict) -> dict:
    mon, _ = parse_week(week)
    prior = []
    for r in conn.execute("SELECT week, facts_json FROM ci_weekly_reports WHERE window_end < ? ORDER BY week DESC LIMIT ?",
                          (mon.isoformat(), TREND_WEEKS)):
        prior.append(json.loads(r["facts_json"]))
    if len(prior) < MIN_HISTORY_WEEKS:
        return {"status": "insufficient history", "prior_weeks": len(prior)}
    out: dict = {"status": "ok", "prior_weeks": len(prior), "metrics": {}}
    for path in TREND_KEYS:
        now_v = _dig(facts, path)
        hist = [v for v in (_dig(p, path) for p in prior) if isinstance(v, (int, float))]
        if now_v is None or len(hist) < MIN_HISTORY_WEEKS:
            out["metrics"][".".join(path)] = {"status": "insufficient history"}
            continue
        base = statistics.mean(hist)
        out["metrics"][".".join(path)] = {"now": now_v, "prior_mean": _round(base),
                                          "delta": _round(now_v - base), "weeks": len(hist)}
    return out


# --------------------------------------------------------------------------- entry point

def compute(week: str, *, now: Optional[datetime] = None) -> dict:
    mon, fri = parse_week(week)
    days = trading_days(week)
    with store.connection() as conn:
        evaluated = [r["session_date"] for r in conn.execute(
            "SELECT DISTINCT session_date FROM ci_eval_runs WHERE session_date BETWEEN ? AND ? "
            "AND finished_at IS NOT NULL ORDER BY session_date", (mon.isoformat(), fri.isoformat()))]
        monitored = [r["session_date"] for r in conn.execute(
            "SELECT DISTINCT session_date FROM ci_live_snapshots WHERE session_date BETWEEN ? AND ? "
            "ORDER BY session_date", (mon.isoformat(), fri.isoformat()))]
        by_item = _week_evidence(conn, week)
        rel = reliability(conn, days)
        facts = {
            "week": week,
            "window": {"start": mon.isoformat(), "end": fri.isoformat()},
            "generated_at": (now or datetime.now(store.IST)).isoformat(timespec="seconds"),
            "thresholds": {"burn_postmortem_pct": BURN_POSTMORTEM_PCT, "chain_gap_postmortem_s": CHAIN_GAP_POSTMORTEM_S,
                           "session_minutes": SESSION_MINUTES},
            "trading_days": days,
            "evaluated_sessions": evaluated,
            "monitored_sessions": monitored,
            "coverage": {
                "trading_days": len(days), "evaluated": len([d for d in evaluated if d in days]),
                "monitored": len([d for d in monitored if d in days]),
                "evaluated_pct": _round(100.0 * len([d for d in evaluated if d in days]) / len(days), 1) if days else None,
            },
            "reliability": rel,
            "workflow_matrix": workflow_matrix(conn, days),
            "detection": detection(conn, week, by_item),
            "decision_metrics": {"status": "not_measured",
                                 "reason": "the decision ledger (recompute, latency, cross-surface) is not built yet"},
            "throughput": throughput(conn, week),
            **recurrence(conn, week, by_item),
            "noise": noise(conn, week),
            "notifications": notifications(conn, week),
            "market_outcomes": market_outcomes(conn, days),
            "major_incidents": major_incidents(conn, week, by_item, rel),
        }
        facts["trend"] = trend(conn, week, facts)
    return facts


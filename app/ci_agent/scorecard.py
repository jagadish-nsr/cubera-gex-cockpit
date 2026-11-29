"""Monthly Ops Excellence scorecard: ten pillars, each GREEN, AMBER, RED or NO_DATA.

A pillar with nothing measured says ``NO_DATA`` and why. It is never defaulted to green. Thresholds
are in ``config/ci_agent.yaml`` (``ops:``). Output: ``docs/ops-excellence-YYYY-MM.md``, a
``ci_ops_reports`` row, and a notification when a pillar turns red.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from app.ci_agent import config, notify, ops, store, weekly

GREEN, AMBER, RED, NO_DATA = "GREEN", "AMBER", "RED", "NO_DATA"
PILLARS = ("Reliability", "Decision accuracy", "Decision speed", "Consistency", "Change", "Resilience",
           "Security", "Efficiency", "Governance", "Agent quality")
RANK = {GREEN: 0, AMBER: 1, RED: 2, NO_DATA: -1}


def month_bounds(period: str) -> tuple:
    """``2026-11`` -> (first day, first day of the next month)."""
    y, m = (int(x) for x in period.split("-"))
    start = date(y, m, 1)
    return start, (date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1))


def previous_period(period: str) -> str:
    start, _ = month_bounds(period)
    prev = start - timedelta(days=1)
    return f"{prev.year}-{prev.month:02d}"


def _pillar(status: str, detail: str, **data) -> dict:
    return {"status": status, "detail": detail, **data}


def _audit_pip() -> dict:
    """pip-audit if installed; otherwise 'skipped', which is never reported as a pass."""
    exe = shutil.which("pip-audit")
    if not exe:
        return {"status": "skipped", "detail": "pip-audit is not installed"}
    try:
        p = subprocess.run([exe, "--format", "json", "--progress-spinner", "off"], capture_output=True, text=True,
                           timeout=180, cwd=str(config.DEV_DIR))
        data = json.loads(p.stdout or "{}")
        vulns = sum(len(d.get("vulns", [])) for d in data.get("dependencies", []))
        return {"status": "clean" if vulns == 0 else "vulnerable", "detail": f"{vulns} known vulnerabilit(ies)"}
    except (subprocess.TimeoutExpired, ValueError, OSError) as exc:
        return {"status": "skipped", "detail": f"pip-audit did not complete: {type(exc).__name__}"}


def compute(period: str, *, now: Optional[datetime] = None, run_audit: bool = False) -> dict:
    th = ops.thresholds()
    start, end = month_bounds(period)
    s, e = start.isoformat(), end.isoformat()
    when = (now or datetime.now(store.IST)).astimezone(store.IST)

    # --- reliability from the monitor's own ticks
    days = [d.isoformat() for d in (start + timedelta(days=i) for i in range((end - start).days))
            if _is_trading(d)]
    with store.connection() as conn:
        rel = weekly.reliability(conn, days)
    if rel["mean_burn_pct"] is None:
        reliability = _pillar(NO_DATA, "no monitor ticks in the readiness window this month")
    else:
        limit = round(100.0 * (1.0 - th["slo_target"]), 4)
        st = GREEN if rel["worst_burn_pct"] <= limit else (AMBER if rel["mean_burn_pct"] <= limit else RED)
        reliability = _pillar(st, f"mean burn {rel['mean_burn_pct']}%, worst day {rel['worst_burn_pct']}% "
                                  f"against {limit}%", mean_burn_pct=rel["mean_burn_pct"],
                              worst_burn_pct=rel["worst_burn_pct"])

    not_built = lambda what: _pillar(NO_DATA, f"{what} is not measured: the decision ledger is not built")  # noqa: E731
    d = ops.dora(s, e)
    if d["change_failure_rate"] is None:
        change = _pillar(NO_DATA, "no promotions this month", **d)
    else:
        cfr = d["change_failure_rate"]
        change = _pillar(GREEN if cfr <= th["cfr_green"] else (AMBER if cfr <= th["cfr_amber"] else RED),
                         f"{d['promotions']} promotion(s), change failure rate {cfr}", **d)

    backup, drills = ops.backup_status(when), ops.drill_status(when)
    states = [x["status"] for x in drills.values()]
    if backup["status"] != "FRESH" or "FAILED" in states:
        res_status = RED
    elif all(x == "OK" for x in states):
        res_status = GREEN
    else:
        res_status = AMBER
    resilience = _pillar(res_status, f"backup {backup['status']} ({backup['age_h']} h); drills " +
                         ", ".join(f"{k} {v['status']}" for k, v in drills.items()), backup=backup, drills=drills)

    perms = ops.permission_drift()
    audit = _audit_pip() if run_audit else {"status": "skipped", "detail": "dependency audit not run"}
    sec_status = RED if (perms or audit["status"] == "vulnerable") else (AMBER if audit["status"] == "skipped" else GREEN)
    security = _pillar(sec_status, f"permission drift: {len(perms)}; dependency audit {audit['status']} "
                                   f"({audit['detail']})", drift=perms, audit=audit)

    fc = ops.disk_forecast()
    if fc["status"] == "insufficient history":
        efficiency = _pillar(NO_DATA, f"disk forecast needs {th['disk_min_samples']} samples, has {fc['samples']}")
    else:
        efficiency = _pillar(RED if fc["status"] == "low" else GREEN,
                             f"{fc['free_gb']} GB free; days to full {fc['days_to_full']}", **fc)

    with store.connection() as conn:
        gated = conn.execute("SELECT COUNT(*) n, SUM(actor_name IS NULL OR actor_name = '' OR actor = 'agent') bad "
                             "FROM ci_backlog_transitions WHERE to_status IN ('APPROVED','PROMOTED') AND at >= ? AND at < ?",
                             (s, e)).fetchone()
    if not gated["n"]:
        governance = _pillar(NO_DATA, "no approvals or promotions recorded this month")
    else:
        bad = gated["bad"] or 0
        governance = _pillar(GREEN if bad == 0 else RED, f"{gated['n']} gated transition(s); {bad} without a named operator")

    aq = ops.agent_quality(s, e)
    if aq["canary_broken"]:
        aq_status, why = RED, f"BROKEN detectors: {', '.join(aq['canary_broken'])}"
    elif aq["heartbeat_share"] is None:
        aq_status, why = NO_DATA, "no scheduled sessions in the month"
    else:
        share = aq["heartbeat_share"]
        aq_status = GREEN if share >= th["heartbeat_green"] else (AMBER if share >= th["heartbeat_amber"] else RED)
        why = f"scheduled runs on time {aq['heartbeat_ok']}/{aq['heartbeat_expected']}; canary detectors {aq['canary_detectors']}"
    agent = _pillar(aq_status, why, **aq)

    pillars = {"Reliability": reliability, "Decision accuracy": not_built("recompute match rate"),
               "Decision speed": not_built("decision latency"), "Consistency": not_built("replay and cross-surface checks"),
               "Change": change, "Resilience": resilience, "Security": security, "Efficiency": efficiency,
               "Governance": governance, "Agent quality": agent}
    prev = _previous(previous_period(period))
    for name, p in pillars.items():
        before = (prev or {}).get(name, {}).get("status")
        p["trend"] = ("new" if before is None else "same" if before == p["status"] else
                      "better" if RANK[p["status"]] < RANK[before] else "worse") if p["status"] != NO_DATA else "n/a"
    return {"period": period, "generated_at": when.isoformat(timespec="seconds"), "pillars": pillars,
            "red": [n for n, p in pillars.items() if p["status"] == RED], "dora": d,
            "runbooks_missing": ops.missing_runbooks()}


def _previous(period: str) -> Optional[dict]:
    with store.connection() as conn:
        row = conn.execute("SELECT scorecard_json FROM ci_ops_reports WHERE period = ?", (period,)).fetchone()
    return json.loads(row["scorecard_json"])["pillars"] if row else None


def _is_trading(d: date) -> bool:
    from data.holidays import is_trading_day
    return is_trading_day(d)


def render_markdown(card: dict) -> str:
    L = [f"# Ops Excellence scorecard {card['period']}", "", f"Generated {card['generated_at']}. Thresholds live in "
         "`config/ci_agent.yaml` under `ops:`. NO_DATA means nothing was measured, never a pass.", "",
         "| Pillar | Status | Trend | Detail |", "|---|---|---|---|"]
    for name in PILLARS:
        p = card["pillars"][name]
        L.append(f"| {name} | {p['status']} | {p['trend']} | {p['detail']} |")
    d = card["dora"]
    L += ["", "## DORA", "", f"- Deployment frequency per week: {d['deployment_frequency_per_week']} ({d['promotions']} promotions)",
          f"- Lead time (approval to promotion), hours: {d['lead_time_hours']}",
          f"- Change failure rate: {d['change_failure_rate']} ({d['failed_changes']} failed)",
          f"- MTTR, minutes: {d['mttr_minutes']} over {d['p0_p1_incidents_resolved']} P0/P1 incident(s)", ""]
    if card["runbooks_missing"]:
        L += ["## Runbooks missing", ""] + [f"- {f}" for f in card["runbooks_missing"]] + [""]
    return "\n".join(L).rstrip() + "\n"


def generate(period: str, *, write: bool = True, out_dir: Optional[Path] = None, now: Optional[datetime] = None,
             run_audit: bool = False, send_notification: bool = True) -> dict:
    card = compute(period, now=now, run_audit=run_audit)
    path = None
    if write:
        out = Path(out_dir or config.ROOT / "docs")
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"ops-excellence-{period}.md"
        path.write_text(render_markdown(card), encoding="utf-8")
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_ops_reports (period, generated_at, scorecard_json, report_path) VALUES (?,?,?,?) "
                     "ON CONFLICT(period) DO UPDATE SET generated_at=excluded.generated_at, "
                     "scorecard_json=excluded.scorecard_json, report_path=excluded.report_path",
                     (period, card["generated_at"], json.dumps(card, default=str, sort_keys=True), str(path) if path else None))
    if send_notification:
        red = card["red"]
        notify.notify("ops.scorecard", "P2" if red else "P3", f"OPSCARD|{period}",
                      f"Ops Excellence scorecard {period}" + (f": {len(red)} red pillar(s)" if red else ""),
                      (f"Red: {', '.join(red)}. " if red else "No red pillars. ") + "Open the Ops Excellence card in Admin.",
                      now=now, cooldown_s=3600)
    card["report_path"] = str(path) if path else None
    return card


def export_decisions(period: str, *, out_dir: Optional[Path] = None, write: bool = True) -> str:
    """Monthly decision log: every approve, reject, defer, apply and promote with actor and time."""
    start, end = month_bounds(period)
    with store.connection() as conn:
        rows = conn.execute("SELECT t.*, i.title FROM ci_backlog_transitions t JOIN ci_backlog_items i ON i.id = t.item_id "
                            "WHERE t.at >= ? AND t.at < ? AND (t.actor = 'operator' OR t.to_status IN "
                            "('APPLYING','READY_FOR_PROMOTE','FIX_FAILED')) ORDER BY t.id",
                            (start.isoformat(), end.isoformat())).fetchall()
    L = [f"# Operations decisions {period}", "", "Exported from the append-only `ci_backlog_transitions` table.", "",
         "| At | Item | Transition | By | Note |", "|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['at']} | {r['item_id']} | {r['from_status']} -> {r['to_status']} | {r['actor']}:{r['actor_name']} | "
                 f"{(r['note'] or '').replace('|', '/')[:120]} |")
    text = "\n".join(L) + "\n"
    if write:
        out = Path(out_dir or config.ROOT / "docs")
        out.mkdir(parents=True, exist_ok=True)
        (out / f"ops-decisions-{period}.md").write_text(text, encoding="utf-8")
    return text

"""Post-session evaluator: run every workflow auditor, fold in the live incidents,
log the gaps to the backlog, and write the report.

Read-only against prod. It writes only to the CI store (``~/.cubera``), the JSON
folder beside it, and the markdown report folder in the dev tree.

Idempotent per session date: a rerun replaces the evaluation rows and refreshes
backlog evidence without double-counting occurrences (see ``backlog.upsert_findings``).
"""
from __future__ import annotations

import json
import logging
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from app.ci_agent import backlog, config, notify, store
from app.ci_agent.auditors import (commentary, gamma_blast, go_paper, log_errors, market_data, order_flow,
                                   premarket, recommendations, target_engine, topology, watch)
from app.ci_agent.auditors.base import (ERROR, FAIL, NO_DATA, NOT_APPLICABLE, PASS, WARN, AuditContext,
                                        AuditResult)

log = logging.getLogger("ci_agent.evaluator")

# Order is the report order.
AUDITORS = (topology, market_data, premarket, order_flow, recommendations, go_paper,
            commentary, watch, gamma_blast, target_engine, log_errors)
JOB = "post_session_eval"
VERDICT_ORDER = {FAIL: 0, ERROR: 1, NO_DATA: 2, WARN: 3, PASS: 4, NOT_APPLICABLE: 5}


@dataclass
class EvalReport:
    session_date: str
    generated_at: str
    prod_root: str
    prod_tag: Optional[str]
    is_session_day: bool
    overall: str
    results: list = field(default_factory=list)
    incident_findings: list = field(default_factory=list)
    upserts: list = field(default_factory=list)
    report_path: Optional[str] = None
    json_path: Optional[str] = None

    @property
    def findings(self) -> list:
        out = [f for r in self.results for f in r.findings]
        return out + list(self.incident_findings)

    def counts(self) -> dict:
        verdicts: dict = {}
        for r in self.results:
            verdicts[r.verdict] = verdicts.get(r.verdict, 0) + 1
        sev: dict = {}
        for f in self.findings:
            sev[f.severity] = sev.get(f.severity, 0) + 1
        return {"verdicts": verdicts, "findings_by_severity": sev, "findings": len(self.findings)}

    def to_dict(self) -> dict:
        return {
            "session_date": self.session_date, "generated_at": self.generated_at, "prod_root": self.prod_root,
            "prod_tag": self.prod_tag, "is_session_day": self.is_session_day, "overall": self.overall,
            "counts": self.counts(),
            "workflows": [r.to_dict() for r in self.results],
            "incident_findings": [
                {"fingerprint": f.fingerprint, "severity": f.severity, "workflow": f.workflow, "title": f.title,
                 "evidence": f.evidence} for f in self.incident_findings
            ],
        }


def is_session_day(day: date) -> bool:
    from data.session_calendar import is_live_session_day
    return is_live_session_day(day)


def run_auditors(ctx: AuditContext) -> list:
    results = []
    for mod in AUDITORS:
        try:
            res = mod.audit(ctx)
        except Exception as exc:  # noqa: BLE001 - an auditor bug must be loud, not a silent PASS
            log.exception("auditor %s crashed", mod.WORKFLOW)
            res = AuditResult(mod.WORKFLOW, mod.TITLE, verdict=ERROR)
            res.notes.append(f"auditor crashed: {type(exc).__name__}: {exc}")
            res.add(category="evaluator", key=f"auditor-crash-{mod.WORKFLOW}", severity="P2",
                    title=f"The {mod.WORKFLOW} auditor crashed, so this workflow was not evaluated",
                    evidence={"error": f"{type(exc).__name__}: {exc}",
                              "trace": traceback.format_exc()[-1200:]},
                    files=[f"app/ci_agent/auditors/{mod.__name__.rsplit('.', 1)[-1]}.py"])
        results.append(res)
    return results


def findings_from_incidents(session_date: str) -> list:
    """Every live incident of the session becomes a backlog finding (same dedupe rules)."""
    with store.connection() as conn:
        rows = conn.execute("SELECT * FROM ci_incidents WHERE session_date = ? ORDER BY id",
                            (session_date,)).fetchall()
    out = []
    for row in rows:
        ev = json.loads(row["evidence_json"] or "{}")
        ev.update({"live_incident": row["fingerprint"], "first_seen": row["first_seen_at"],
                   "last_seen": row["last_seen_at"], "ticks": row["tick_count"], "flaps": row["flap_count"],
                   "status_at_eval": row["status"]})
        f = backlog.Finding.create(
            workflow=row["workflow"], category=f"live-{row['category']}", key=row["fingerprint"],
            severity=row["severity"], title=row["title"], evidence=ev,
            suggested_checks=["Seen live by the session monitor; compare with the post-session audit"],
        )
        f._incident_id = row["id"]  # type: ignore[attr-defined]
        out.append(f)
    return out


def overall_verdict(results: list) -> str:
    verdicts = {r.verdict for r in results}
    if FAIL in verdicts:
        return FAIL
    if verdicts & {ERROR, NO_DATA, WARN}:
        return WARN
    if PASS in verdicts:
        return PASS
    return NOT_APPLICABLE


def evaluate(
    session_date: str,
    *,
    prod_root: Optional[Path] = None,
    persist: bool = True,
    write_reports: bool = True,
    out_dir: Optional[Path] = None,
    json_dir: Optional[Path] = None,
    session_over: bool = True,
    now: Optional[datetime] = None,
    send_notification: bool = True,
) -> EvalReport:
    """Evaluate one session. ``persist=False`` is the dry run: nothing is written anywhere."""
    from app.ci_agent.session_monitor import probe_prod_tag

    day = date.fromisoformat(session_date)
    prod_root = Path(prod_root or config.PROD_DIR)
    live = is_session_day(day)
    ctx = AuditContext(session_date=session_date, prod_root=prod_root, is_session_day=live,
                       session_over=session_over)
    generated = (now or datetime.now(store.IST)).isoformat(timespec="seconds")
    tag = probe_prod_tag(prod_root)

    if not live:
        results = [AuditResult(m.WORKFLOW, m.TITLE, verdict=NOT_APPLICABLE, notes=["not a trading day"])
                   for m in AUDITORS]
        report = EvalReport(session_date, generated, str(prod_root), tag, False, NOT_APPLICABLE, results)
        return report

    results = run_auditors(ctx)
    for r in results:
        r.finalize()
    incident_findings = []
    if persist or config.ci_db_path().exists():
        try:
            incident_findings = findings_from_incidents(session_date)
        except Exception:  # noqa: BLE001
            log.exception("could not read live incidents")
    report = EvalReport(session_date, generated, str(prod_root), tag, True, overall_verdict(results),
                        results, incident_findings)

    if not persist:
        return report

    job_id = _job_start(session_date)
    try:
        report.upserts = backlog.upsert_findings(report.findings, session_date)
        _link_incidents(report)
        if write_reports:
            _write_reports(report, out_dir=out_dir, json_dir=json_dir)
        _persist(report)
        if write_reports:
            backlog.render_backlog_markdown(config.BACKLOG_MARKDOWN)
        if send_notification:
            _notify(report)
        _job_finish(job_id, "OK", None)
    except Exception as exc:  # noqa: BLE001
        _job_finish(job_id, "FAILED", f"{type(exc).__name__}: {exc}")
        raise
    return report


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def _job_start(session_date: str) -> int:
    with store.write_tx() as conn:
        cur = conn.execute("INSERT INTO ci_job_runs (job, scheduled_for, started_at, status) VALUES (?,?,?,'RUNNING')",
                           (JOB, session_date, store.now_ist_iso()))
        return cur.lastrowid


def _job_finish(job_id: int, status: str, error: Optional[str]) -> None:
    with store.write_tx() as conn:
        conn.execute("UPDATE ci_job_runs SET finished_at=?, status=?, error=? WHERE id=?",
                     (store.now_ist_iso(), status, error, job_id))


def _link_incidents(report: EvalReport) -> None:
    by_fp = {u.fingerprint: u.item_id for u in report.upserts}
    with store.write_tx() as conn:
        for f in report.incident_findings:
            item = by_fp.get(f.fingerprint)
            if item:
                conn.execute("UPDATE ci_incidents SET backlog_item_id = ? WHERE id = ?",
                             (item, getattr(f, "_incident_id", None)))


def _persist(report: EvalReport) -> None:
    now = store.now_ist_iso()
    with store.write_tx() as conn:
        for r in report.results:
            conn.execute(
                "INSERT INTO ci_session_evals (session_date, workflow, verdict, metrics_json, notes_json, "
                "findings_json, created_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(session_date, workflow) DO UPDATE SET verdict=excluded.verdict, "
                "metrics_json=excluded.metrics_json, notes_json=excluded.notes_json, "
                "findings_json=excluded.findings_json, created_at=excluded.created_at",
                (report.session_date, r.workflow, r.verdict, _dumps(r.metrics), _dumps(r.notes),
                 _dumps(r.to_dict()["findings"]), now))
        conn.execute(
            "INSERT INTO ci_eval_runs (session_date, started_at, finished_at, overall, counts_json, prod_tag, "
            "report_path) VALUES (?,?,?,?,?,?,?)",
            (report.session_date, report.generated_at, now, report.overall, _dumps(report.counts()),
             report.prod_tag, report.report_path))


def _dumps(obj) -> str:
    return json.dumps(obj, default=str, sort_keys=True)


def _write_reports(report: EvalReport, *, out_dir: Optional[Path], json_dir: Optional[Path]) -> None:
    out = Path(out_dir or config.EVAL_REPORT_DIR)
    jdir = Path(json_dir or config.eval_json_dir())
    out.mkdir(parents=True, exist_ok=True)
    jdir.mkdir(parents=True, exist_ok=True)
    md_path = out / f"{report.session_date}.md"
    js_path = jdir / f"{report.session_date}.json"
    md_path.write_text(render_markdown(report))
    js_path.write_text(json.dumps(report.to_dict(), indent=2, default=str, sort_keys=True))
    report.report_path, report.json_path = str(md_path), str(js_path)


def _notify(report: EvalReport) -> None:
    sev = report.counts()["findings_by_severity"]
    urgent = sev.get("P0", 0) + sev.get("P1", 0)
    notify.notify(
        event_type="eval.completed",
        severity="P1" if urgent else "P3",
        fingerprint=f"EVAL|{report.session_date}",
        title=f"Session evaluation {report.session_date}: {report.overall}",
        body=(f"{report.counts()['findings']} findings ({urgent} P0/P1). "
              f"Report: {report.report_path or 'not written'}"),
    )


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------

def render_markdown(report: EvalReport) -> str:
    c = report.counts()
    lines = [
        f"# Session evaluation {report.session_date} (automated)",
        "",
        f"- Generated: {report.generated_at}",
        f"- Prod: `{report.prod_root}` at `{report.prod_tag or 'unknown'}`",
        f"- Overall: **{report.overall}**",
        f"- Findings: {c['findings']} ({', '.join(f'{k}={v}' for k, v in sorted(c['findings_by_severity'].items())) or 'none'})",
        "",
        "Read-only evaluation of the prod journals. Outcomes of the market (signal hit rate, paper P&L) are",
        "reported but never judged as defects. Fixes need explicit approval; see the backlog.",
        "",
        "| Workflow | Verdict | Findings |",
        "|---|---|---|",
    ]
    for r in sorted(report.results, key=lambda x: VERDICT_ORDER.get(x.verdict, 9)):
        lines.append(f"| {r.title} | {r.verdict} | {len(r.findings)} |")
    lines.append("")
    for r in report.results:
        lines += [f"## {r.title} ({r.verdict})", ""]
        for n in r.notes:
            lines.append(f"- Note: {n}")
        for f in r.findings:
            lines.append(f"- **{f.severity}** {f.title}  `{f.fingerprint}`")
        if r.metrics:
            lines += ["", "```json", json.dumps(r.metrics, indent=2, default=str, sort_keys=True), "```"]
        lines.append("")
    if report.incident_findings:
        lines += ["## Live incidents folded in", ""]
        for f in report.incident_findings:
            lines.append(f"- **{f.severity}** {f.title}  `{f.fingerprint}`")
        lines.append("")
    if report.upserts:
        lines += ["## Backlog", ""]
        for u in report.upserts:
            tag = "REGRESSION" if u.regression else ("new" if u.created else f"seen {u.occurrence_count}x")
            lines.append(f"- {u.item_id} ({tag})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"

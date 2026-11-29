"""Weekly postmortem: deterministic sections plus a grounded, always-DRAFT narrative.

Facts come from :mod:`weekly`. The narrator provider only paraphrases them, and a validator rejects any
draft containing a number, date or item id that is not in the facts (then the template text is used).
The report is ``DRAFT`` until an operator marks it ``REVIEWED``; lessons are not carried forward before that.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from app.ci_agent import backlog, config, lessons, notify, store, weekly
from app.ci_agent.llm import ledger, outbound, registry
from app.ci_agent.llm.base import NotConfigured, ProviderError, ProviderUnavailable
from app.ci_agent.llm.settings import Settings, load_settings

NARRATIVE_MAX_CHARS = 1800
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_WEEK_RE = re.compile(r"\d{4}-W\d{2}", re.I)
_ID_RE = re.compile(r"\bCI-\d{4}\b")
_NUM_RE = re.compile(r"(?<![\w.])\d+(?:\.\d+)?")


def report_dir() -> Path:
    return config.ROOT / "docs"


def json_dir() -> Path:
    return config.eval_json_dir() / "weekly"


# --------------------------------------------------------------------------- grounding

def _tokens(text: str) -> tuple:
    """(dates, ids, numbers) found in text. Dates and week labels are removed before numbers."""
    dates = set(_DATE_RE.findall(text))
    weeks = set(m.upper() for m in _WEEK_RE.findall(text))
    rest = _WEEK_RE.sub(" ", _DATE_RE.sub(" ", text))
    ids = set(_ID_RE.findall(rest))
    rest = _ID_RE.sub(" ", rest)
    nums = set()
    for n in _NUM_RE.findall(rest.replace(",", "")):
        nums.add(_norm_num(n))
    return dates | weeks, ids, nums


def _norm_num(n: str) -> str:
    try:
        f = float(n)
    except ValueError:
        return n
    return str(int(f)) if f == int(f) else repr(round(f, 4))


def _flatten(obj, out: list) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.append(str(k))
            _flatten(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _flatten(v, out)
    elif obj is not None:
        out.append(str(obj))


def allowed_tokens(facts: dict) -> tuple:
    flat: list = []
    _flatten(facts, flat)
    return _tokens("\n".join(flat))


def validate_narrative(text: str, facts: dict) -> list:
    """Problems found. Empty means every date, id and number in the text is in the facts."""
    problems = []
    if not (text or "").strip():
        return ["narrative is empty"]
    if len(text) > NARRATIVE_MAX_CHARS:
        problems.append(f"narrative is longer than {NARRATIVE_MAX_CHARS} characters")
    ok_dates, ok_ids, ok_nums = allowed_tokens(facts)
    dates, ids, nums = _tokens(text)
    problems += [f"date/week {d} is not in the facts" for d in sorted(dates - ok_dates)]
    problems += [f"item id {i} is not in the facts" for i in sorted(ids - ok_ids)]
    problems += [f"number {n} is not in the facts" for n in sorted(nums - ok_nums)]
    return problems


def template_narrative(facts: dict) -> str:
    cov, rel, wm = facts["coverage"], facts["reliability"], facts["workflow_matrix"]
    parts = [f"Week {facts['week']}: {cov['evaluated']} of {cov['trading_days']} trading days were evaluated "
             f"and the monitor ran on {cov['monitored']}."]
    if rel["mean_burn_pct"] is not None:
        parts.append(f"Session readiness burn averaged {rel['mean_burn_pct']} percent with a worst day of "
                     f"{rel['worst_burn_pct']} percent against the 1 percent postmortem trigger.")
    else:
        parts.append("No monitor ticks were recorded in the readiness window, so readiness burn is not measured.")
    if wm["overall_pass_rate_pct"] is not None:
        parts.append(f"Workflow pass rate was {wm['overall_pass_rate_pct']} percent over {wm['scored_cells']} scored cells.")
    t = facts["throughput"]
    parts.append(f"Backlog movement: {t['proposed']} proposed, {t['approved']} approved, {t['promoted']} promoted, "
                 f"{t['fix_failed']} fix failures, {t['regression']} regressions and {t['rollbacks']} rollbacks.")
    items = [m for m in facts["major_incidents"] if "id" in m]
    if items:
        parts.append("Postmortems were written for " + ", ".join(m["id"] for m in items[:8]) + ".")
    if facts["chronic"]:
        parts.append("Chronic issues: " + ", ".join(c["id"] for c in facts["chronic"]) + ".")
    parts.append(facts["trend"]["status"].capitalize() + " for the trend comparison.")
    return " ".join(parts)


# --------------------------------------------------------------------------- narrator

def _prompt(facts: dict) -> str:
    return (
        "You write the narrative paragraph of a weekly engineering postmortem for a trading decision-support tool.\n"
        "Use ONLY the numbers, dates and item ids that appear in FACTS. Do not compute new numbers. No lists. "
        "4 to 6 plain sentences. Never give trading advice, forecasts or direction calls. "
        "Market outcomes are not software quality; do not judge code by them.\n\n"
        f"FACTS:\n{json.dumps(facts, sort_keys=True, default=str)[:12000]}\n\nNarrative:")


def narrate(facts: dict, settings: Settings, build=registry.build) -> tuple:
    """``(text, source, notes)``. Source is ``provider/model`` or ``template``. Never raises."""
    role = settings.roles["narrator"]
    notes: list = []
    prompt, redactions = outbound.scan(_prompt(facts))
    chain = [role.provider, *role.fallback]
    for idx, name in enumerate(chain):
        if registry.is_remote(name) and not settings.allow_remote:
            notes.append(f"{name}: remote and allow_remote is false")
            continue
        cap = role.max_calls_per_week
        if cap and ledger.calls_this_week("narrator", name) >= cap:
            notes.append(f"{name}: weekly cap of {cap} narrator calls reached")
            continue
        try:
            provider = build(name, settings.model_for("narrator", name), settings.provider_cfg(name))
        except NotConfigured as exc:
            notes.append(f"{name}: {exc}")
            continue
        if not provider.capabilities.can_narrate or not provider.healthcheck().ok:
            notes.append(f"{name}: cannot narrate or is unavailable")
            continue
        run_id = ledger.start_run(item_id=None, role="narrator", provider=name, model=provider.model, prompt=prompt,
                                  fallback_from=chain[idx - 1] if idx else None, redactions=redactions)
        try:
            res = provider.generate(prompt, timeout_s=role.timeout_s)
        except (ProviderUnavailable, ProviderError) as exc:
            ledger.finish_run(run_id, "ERROR", error=str(exc))
            notes.append(f"{name}: {exc}")
            continue
        text = (res.text or "").strip()
        problems = validate_narrative(text, facts)
        if problems:
            ledger.finish_run(run_id, "INVALID", error="; ".join(problems)[:300], usage=res.usage)
            notes.append(f"{name}: draft rejected ({problems[0]})")
            continue
        ledger.finish_run(run_id, "OK", usage=res.usage)
        return text, f"{name}/{provider.model}", notes
    return template_narrative(facts), "template", notes


# --------------------------------------------------------------------------- sections

def _item_section(m: dict) -> dict:
    item = backlog.get_item(m["id"])
    incidents = m.get("incidents", [])
    notified = []
    with store.connection() as conn:
        for inc in incidents:
            row = conn.execute("SELECT MIN(created_at) t FROM ci_notifications WHERE fingerprint = ? "
                               "AND event_type IN ('incident.new','incident.escalated') AND is_test = 0",
                               (inc["fingerprint"],)).fetchone()
            notified.append(row["t"] if row else None)
    timeline = []
    for inc in incidents:
        timeline.append({"at": inc["first_seen_at"], "event": f"{inc['fingerprint']} opened ({inc['severity']})"})
        if inc["resolved_at"]:
            timeline.append({"at": inc["resolved_at"], "event": f"{inc['fingerprint']} resolved"})
    for n in notified:
        if n:
            timeline.append({"at": n, "event": "first alert sent"})
    timeline.sort(key=lambda e: e["at"])
    return {
        "id": item["id"], "title": item["title"], "severity": item["severity"], "status": item["status"],
        "summary": item["title"],
        "impact": {"sessions": m["sessions"], "occurrences": item["occurrence_count"],
                   "workflow": item["workflow"], "note": "GO/paper trades touched are not computed here"},
        "timeline_ist": timeline,
        "detection": {"live_incidents": len(incidents), "first_alert_sent": any(notified),
                      "note": "post-session finding only" if not incidents else "seen live by the monitor"},
        "root_cause": item["root_cause"] or "not yet analysed (no plan drafted)",
        "contributing_factors": "see backlog evidence" if item["plan_hash"] else "not yet analysed",
        "what_went_well": ("the live monitor caught it" if incidents else "the post-session evaluator caught it"),
        "action_items": [item["id"]],
        "triggers": m["triggers"],
    }


def build_sections(facts: dict) -> list:
    sections = [_item_section(m) for m in facts["major_incidents"] if "id" in m]
    flags = [m["window_flag"] for m in facts["major_incidents"] if "window_flag" in m]
    if flags:
        sections.append({"id": "window", "title": "Window-level triggers", "flags": flags})
    return sections


# --------------------------------------------------------------------------- markdown

def render_markdown(facts: dict, sections: list, narrative: str, source: str, lesson_rows: list,
                    status: str = "DRAFT") -> str:
    rel, cov, wm = facts["reliability"], facts["coverage"], facts["workflow_matrix"]
    L = [f"# Weekly postmortem {facts['week']} ({status})", "",
         f"Window {facts['window']['start']} to {facts['window']['end']}. Generated {facts['generated_at']}. "
         f"Narrative source: `{source}`. Metrics are deterministic; the narrative is a draft until reviewed.", "",
         "## Narrative (draft)", "", narrative, "", "## Quality metrics", "",
         "| Metric | Value |", "|---|---|",
         f"| Sessions evaluated / trading days | {cov['evaluated']} / {cov['trading_days']} |",
         f"| Monitor ran on | {cov['monitored']} days |",
         f"| Readiness burn mean / worst (%) | {rel['mean_burn_pct']} / {rel['worst_burn_pct']} |",
         f"| Ready minutes / unobserved minutes | {rel['ready_minutes']} / {rel['unobserved_minutes']} |",
         f"| Chain max age (s) | {rel['chain_max_age_s']} |",
         f"| Gate wait p95 across ticks, p50 / p95 (ms) | {rel['gate_wait_p95_ms_series']['p50']} / "
         f"{rel['gate_wait_p95_ms_series']['p95']} |",
         f"| Circuit-open ticks / watchdog restarts | {rel['circuit_open_ticks']} / {rel['watchdog_restarts']} |",
         f"| Workflow pass rate (%) | {wm['overall_pass_rate_pct']} |",
         f"| Alert lag mean / max (s) | {facts['detection']['alert_lag_s']['mean']} / "
         f"{facts['detection']['alert_lag_s']['max']} |",
         f"| Throughput | {facts['throughput']} |",
         f"| Decision accuracy and speed | {facts['decision_metrics']['status']}: {facts['decision_metrics']['reason']} |",
         f"| Trend | {facts['trend']['status']} |", "",
         "### Workflow health matrix", "", "| Workflow | " + " | ".join(facts["trading_days"]) + " | Pass % |",
         "|---|" + "---|" * (len(facts["trading_days"]) + 1)]
    for wf, row in wm["workflows"].items():
        cells = " | ".join(row["cells"].get(d, "-") for d in facts["trading_days"])
        L.append(f"| {wf} | {cells} | {row['pass_rate_pct']} |")
    L += ["", "## Recurring and chronic issues", ""]
    L += [f"- recurring {r['id']} on {', '.join(r['sessions'])}: {r['title']}" for r in facts["recurring"]] or ["- none"]
    L += [f"- chronic {c['id']} in {len(c['weeks'])} weeks since {c['first_seen']} ({c['status']}): {c['title']}"
          for c in facts["chronic"]]
    L += [f"- REGRESSION {r['id']} at {r['at']}: {r['note']}" for r in facts["regressions"]]
    n = facts["noise"]
    L += ["", "## Noise", "", f"- Live incidents: {n['incidents']}; alert precision {n['alert_precision_pct']}%; "
          f"flapping {n['flapping_incidents']}", f"- Rejections by reason: {n['rejections_by_reason']}",
          f"- Low-severity items seen 3+ times and never actioned: {[x['id'] for x in n['never_actioned_low_severity']]}",
          f"- Notifications: {facts['notifications']}", "",
          f"## Market outcomes ({facts['market_outcomes']['label']})", "",
          "Reported for context. Never scored as software quality.", "", "```json",
          json.dumps(facts["market_outcomes"]["by_workflow"], indent=2, default=str, sort_keys=True), "```", "",
          "## Postmortems", ""]
    for s in sections:
        if s["id"] == "window":
            L += ["### Window-level triggers", ""] + [f"- {f}" for f in s["flags"]] + [""]
            continue
        L += [f"### {s['id']} [{s['severity']}] {s['title']}", "",
              f"- Status: {s['status']}; triggers: {', '.join(s['triggers'])}",
              f"- Impact: {s['impact']}", f"- Detection: {s['detection']}",
              f"- Root cause: {s['root_cause']}", f"- Contributing factors: {s['contributing_factors']}",
              f"- What went well: {s['what_went_well']}", f"- Action items: {', '.join(s['action_items'])}",
              "- Timeline (IST):"] + [f"  - {e['at']} {e['event']}" for e in s["timeline_ist"]] + [""]
    L += ["## Lessons", "", "| Item | Status | Prevention | Check |", "|---|---|---|---|"]
    for r in lesson_rows:
        L.append(f"| {r['item_id']} | {r['status']} | {r['prevention_ref'] or '-'} | {r['check_detail'] or '-'} |")
    return "\n".join(L).rstrip() + "\n"


# --------------------------------------------------------------------------- orchestration

def generate(week: str, *, settings: Optional[Settings] = None, build=registry.build, write: bool = True,
             root: Optional[Path] = None, now: Optional[datetime] = None, send_notification: bool = True) -> dict:
    """Build and store the weekly postmortem. Idempotent: a rebuild replaces the draft."""
    try:
        settings = settings or load_settings()
    except Exception as exc:  # noqa: BLE001 - a config problem must not stop the deterministic report
        settings = None
        config_error = f"{type(exc).__name__}: {exc}"
    else:
        config_error = None
    facts = weekly.compute(week, now=now)
    lessons.create_for_closed(week)
    stale = lessons.recheck(root)
    sections = build_sections(facts)
    if settings is not None:
        narrative, source, notes = narrate(facts, settings, build)
    else:
        narrative, source, notes = template_narrative(facts), "template", [f"narrator config invalid: {config_error}"]
    facts["narrative_notes"] = notes
    lesson_rows = lessons.list_lessons()
    md = render_markdown(facts, sections, narrative, source, lesson_rows)
    md_path = json_path = None
    if write:
        report_dir().mkdir(parents=True, exist_ok=True)
        json_dir().mkdir(parents=True, exist_ok=True)
        md_path = report_dir() / f"weekly-postmortem-{week}.md"
        json_path = json_dir() / f"{week}.json"
        md_path.write_text(md, encoding="utf-8")
        json_path.write_text(json.dumps({"facts": facts, "sections": sections}, indent=2, default=str, sort_keys=True))
    with store.write_tx() as conn:
        conn.execute(
            "INSERT INTO ci_weekly_reports (week, window_start, window_end, generated_at, facts_json, narrative, "
            "narrative_source, status, report_path) VALUES (?,?,?,?,?,?,?,'DRAFT',?) "
            "ON CONFLICT(week) DO UPDATE SET generated_at=excluded.generated_at, facts_json=excluded.facts_json, "
            "narrative=excluded.narrative, narrative_source=excluded.narrative_source, status='DRAFT', "
            "reviewed_by=NULL, reviewed_at=NULL, report_path=excluded.report_path",
            (week, facts["window"]["start"], facts["window"]["end"], facts["generated_at"],
             json.dumps({**facts, "sections": sections}, default=str, sort_keys=True), narrative, source,
             str(md_path) if md_path else None))
    if send_notification:
        _notify(week, facts, stale, now)
    return {"week": week, "facts": facts, "sections": sections, "narrative": narrative, "source": source,
            "stale_lessons": stale, "report_path": str(md_path) if md_path else None}


def _notify(week: str, facts: dict, stale: list, now: Optional[datetime]) -> None:
    majors = len([m for m in facts["major_incidents"] if "id" in m])
    notify.notify("weekly.ready", "P2", f"WEEKLY|{week}", f"Weekly postmortem {week} is ready for review",
                  f"{majors} postmortem(s), {len(facts['recurring'])} recurring, {len(facts['chronic'])} chronic. "
                  "Review it in the Admin tab; lessons stay inactive until you do.", now=now, cooldown_s=3600)
    if stale:
        notify.notify("weekly.stale_lessons", "P2", f"STALE|{week}", "Lessons with a missing prevention",
                      f"{', '.join(stale)}: the named test, gate or runbook no longer exists.", now=now, cooldown_s=3600)


def review(week: str, operator: str, *, root: Optional[Path] = None) -> dict:
    name = (operator or "").strip()
    if not name or name.lower() in config.RESERVED_ACTOR_NAMES:
        raise ValueError("a named operator is required to review a report")
    with store.write_tx() as conn:
        row = conn.execute("SELECT status FROM ci_weekly_reports WHERE week = ?", (week,)).fetchone()
        if row is None:
            raise ValueError(f"no weekly report for {week}")
        conn.execute("UPDATE ci_weekly_reports SET status = 'REVIEWED', reviewed_by = ?, reviewed_at = ? WHERE week = ?",
                     (name, store.now_ist_iso(), week))
    activated = lessons.activate_reviewed(week, root=root)
    return {"week": week, "reviewed_by": name, "lessons_activated": activated}


def get_report(week: str) -> Optional[dict]:
    with store.connection() as conn:
        row = conn.execute("SELECT * FROM ci_weekly_reports WHERE week = ?", (week,)).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["facts"] = json.loads(out.pop("facts_json"))
    return out


def list_reports() -> list:
    with store.connection() as conn:
        rows = conn.execute("SELECT week, window_start, window_end, generated_at, status, reviewed_by, "
                            "narrative_source FROM ci_weekly_reports ORDER BY week DESC").fetchall()
    return [dict(r) for r in rows]

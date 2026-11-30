"""Service layer behind ``/api/admin/ci/*``. Plain functions, no FastAPI, so they are testable alone.

Reads are free. Every state change takes a named ``operator``; the backlog layer already refuses
the reserved automated names and every illegal transition, so this layer only maps its errors to
HTTP-style codes. It never runs ``promote.sh`` and never touches the prod worktree.
"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta
from typing import Any, Optional

from app.ci_agent import (backlog, config, control, digest, evaluator, fixer, jobs, notify, ops,
                          postmortem, scorecard, store, weekly)
from app.ci_agent.llm import ledger, registry
from app.ci_agent.llm.settings import ROLES, ConfigError, load_settings


class ApiError(Exception):
    def __init__(self, status: int, detail: str, **extra: Any):
        super().__init__(detail)
        self.status, self.detail, self.extra = status, detail, extra


_JSON_COLS = ("target_files_json", "success_metric_json", "approved_target_files_json")
_APPLY_WAIT_S = 2.5
_apply_lock = threading.Lock()
_apply_state: dict = {}                      # item_id -> {"running": bool, "outcome": dict | None}
_plan_lock = threading.Lock()
_planning: set = set()                       # item_ids currently running a planner call


def _guard(fn, *args, **kw):
    """Run a backlog/fixer call and map its refusals to codes."""
    try:
        return fn(*args, **kw)
    except backlog.BacklogError as exc:
        text = str(exc)
        raise ApiError(404 if "not found" in text else 409, text) from exc
    except fixer.FixerBusy as exc:
        raise ApiError(409, str(exc)) from exc
    except (ConfigError, ValueError) as exc:
        raise ApiError(404 if "not found" in str(exc) or "no weekly report" in str(exc) else 400, str(exc)) from exc


def _operator(name: Optional[str]) -> str:
    name = (name or "").strip()
    if not name:
        raise ApiError(400, "operator name is required")
    return name


def _item_view(row: dict) -> dict:
    out = dict(row)
    for col in _JSON_COLS:
        if out.get(col):
            try:
                out[col.replace("_json", "")] = json.loads(out[col])
            except ValueError:
                out[col.replace("_json", "")] = None
        out.pop(col, None)
    return out


# --------------------------------------------------------------------------- overview

def overview(now: Optional[datetime] = None) -> dict:
    when = now or datetime.now(store.IST)
    counts = backlog.counts_by_status()
    open_by_status = {s: sum(v.values()) for s, v in counts.items()}
    with store.connection() as conn:
        snap = conn.execute("SELECT ts, payload_json FROM ci_live_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    live = None
    if snap:
        try:
            live = {"at": snap["ts"], **json.loads(snap["payload_json"])}
        except ValueError:
            live = {"at": snap["ts"]}
    banner = notify.banner_alerts()
    return {
        "generated_at": when.isoformat(timespec="seconds"),
        "control": control.status(),
        "backlog": {"by_status": open_by_status, "needs_approval": open_by_status.get(config.PLANNED, 0),
                    "needs_plan": open_by_status.get(config.PROPOSED, 0),
                    "ready_for_promote": open_by_status.get(config.READY_FOR_PROMOTE, 0)},
        "banner": [{k: a[k] for k in ("notif_id", "severity", "title", "body", "created_at")} for a in banner[:10]],
        "banner_count": len(banner),
        "inbox_unacked": len(notify.list_inbox(unacked_only=True, limit=500)),
        "jobs": jobs.last_runs(),
        "live": live,
    }


# --------------------------------------------------------------------------- evaluations

def list_evals(limit: int = 30) -> list:
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT session_date, MAX(finished_at) AS finished_at, overall, counts_json, prod_tag, report_path "
            "FROM ci_eval_runs GROUP BY session_date ORDER BY session_date DESC LIMIT ?", (int(limit),)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["counts"] = json.loads(d.pop("counts_json") or "{}")
        out.append(d)
    return out


def eval_detail(session_date: str) -> dict:
    _check_day(session_date)
    with store.connection() as conn:
        rows = conn.execute("SELECT * FROM ci_session_evals WHERE session_date = ? ORDER BY workflow",
                            (session_date,)).fetchall()
    if not rows:
        raise ApiError(404, f"no evaluation stored for {session_date}")
    wf = []
    for r in rows:
        d = dict(r)
        wf.append({"workflow": d["workflow"], "verdict": d["verdict"], "metrics": json.loads(d["metrics_json"] or "{}"),
                   "notes": json.loads(d["notes_json"] or "[]"), "findings": json.loads(d["findings_json"] or "[]")})
    return {"session_date": session_date, "workflows": wf}


def run_eval(session_date: str, *, dry_run: bool = False) -> dict:
    _check_day(session_date)
    try:
        rep = evaluator.evaluate(session_date, persist=not dry_run, send_notification=False,
                                 session_over=session_date < datetime.now(store.IST).date().isoformat())
    except Exception as exc:  # noqa: BLE001
        raise ApiError(500, f"evaluation failed: {type(exc).__name__}: {exc}") from exc
    return {"session_date": session_date, "dry_run": dry_run, "overall": rep.overall, "counts": rep.counts(),
            "findings": len(rep.findings) + len(rep.incident_findings)}


def _check_day(value: str) -> None:
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, f"bad date {value!r}; use YYYY-MM-DD") from exc


# --------------------------------------------------------------------------- backlog

def backlog_list(status: Optional[str] = None, severity: Optional[str] = None) -> dict:
    if status and status not in config.STATUSES:
        raise ApiError(400, f"unknown status {status!r}")
    items = []
    for r in backlog.list_items(status=status, severity=severity):
        items.append({k: r[k] for k in ("id", "severity", "status", "workflow", "category", "title",
                                       "occurrence_count", "first_seen", "last_seen", "plan_hash", "approved_by",
                                       "promoted_tag", "fix_branch")})
    return {"items": items, "counts": backlog.counts_by_status()}


def backlog_detail(item_id: str) -> dict:
    row = _guard(backlog.get_item, item_id)
    view = _item_view(row)
    view["evidence"] = backlog.list_evidence(item_id)
    view["transitions"] = backlog.list_transitions(item_id)
    view["agent_runs"] = ledger.runs_for_item(item_id)
    st = _apply_state.get(item_id)
    view["apply"] = st
    view["approvable"] = row["status"] == config.PLANNED and bool(row["plan_hash"])
    return view


def decide(item_id: str, action: str, *, operator: Optional[str], plan_hash: Optional[str] = None,
           note: Optional[str] = None, fixer_provider: Optional[str] = None, fixer_model: Optional[str] = None,
           tag: Optional[str] = None) -> dict:
    name = _operator(operator)
    if action == "approve":
        if not plan_hash:
            raise ApiError(400, "approve needs the plan_hash of the plan you read")
        try:
            s = load_settings()
        except ConfigError as exc:
            raise ApiError(400, str(exc)) from exc
        fp = fixer_provider or s.roles["fixer"].provider
        fm = fixer_model or s.roles["fixer"].model
        _guard(backlog.approve, item_id, plan_hash, operator=name, fixer_provider=fp, fixer_model=fm, note=note)
    elif action == "withdraw":
        _guard(backlog.withdraw_approval, item_id, operator=name, note=note)
    elif action in ("defer", "reject"):
        to = config.DEFERRED if action == "defer" else config.REJECTED
        _guard(backlog.transition, item_id, to, actor=config.OPERATOR, actor_name=name, note=note,
               extra={"operator_note": note} if note else None)
    elif action == "reopen":
        _guard(backlog.transition, item_id, config.PROPOSED, actor=config.OPERATOR, actor_name=name, note=note)
    elif action == "promoted":
        if not tag:
            raise ApiError(400, "promoted needs the release tag")
        _guard(backlog.mark_promoted, item_id, tag, operator=name, note=note)
    else:
        raise ApiError(400, f"unknown action {action!r}")
    return backlog_detail(item_id)


def plan(item_id: str, *, dry_run: bool = False) -> dict:
    from app.ci_agent import planner
    _guard(backlog.get_item, item_id)
    with _plan_lock:
        if item_id in _planning:
            raise ApiError(409, f"{item_id}: already drafting a plan")
        _planning.add(item_id)
    try:
        o = planner.plan_item(item_id, dry_run=dry_run)
    finally:
        with _plan_lock:
            _planning.discard(item_id)
    return {"ok": o.ok, "provider": o.provider, "model": o.model, "fallbacks": o.fallbacks, "error": o.error,
            "plan_hash": o.plan_hash, "plan": o.plan if dry_run else None}


def _lock_is_free() -> bool:
    try:
        with fixer.fixer_lock():
            return True
    except fixer.FixerBusy:
        return False


def _outcome_dict(o: Any) -> dict:
    return {"ok": o.ok, "status": o.status, "message": o.message, "branch": o.branch, "worktree": o.worktree,
            "awaiting_manual": o.awaiting_manual, "patch_path": o.patch_path, "log_path": o.log_path,
            "guidance": o.guidance, "checks": o.checks}


def apply_fix(item_id: str, plan_hash: str, *, verify: bool = False) -> dict:
    """Start the approved fix. A stale hash or a busy lock is a 409 before anything is created."""
    if not plan_hash:
        raise ApiError(400, "plan_hash is required")
    if not verify:
        _guard(backlog.assert_ready_to_apply, item_id, plan_hash)
    elif plan_hash != _guard(backlog.get_item, item_id).get("plan_hash"):
        raise ApiError(409, f"{item_id}: plan_hash does not match the stored plan")
    with _apply_lock:
        if _apply_state.get(item_id, {}).get("running"):
            raise ApiError(409, f"{item_id}: a fix is already running")
        if not _lock_is_free():
            raise ApiError(409, "another fix is running (ci_fix.lock is held)")
        _apply_state[item_id] = {"running": True, "outcome": None, "started_at": store.now_ist_iso()}

    def work() -> None:
        try:
            o = (fixer.verify if verify else fixer.apply)(item_id, plan_hash)
            result = _outcome_dict(o)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "status": None, "message": f"{type(exc).__name__}: {exc}"}
        _apply_state[item_id] = {"running": False, "outcome": result, "finished_at": store.now_ist_iso()}

    t = threading.Thread(target=work, name=f"ci-fix-{item_id}", daemon=True)
    t.start()
    t.join(_APPLY_WAIT_S)
    state = _apply_state[item_id]
    if state["running"]:
        return {"started": True, "running": True, "item": item_id}
    return {"started": True, "running": False, "outcome": state["outcome"], "item": item_id}


def cleanup_fix(item_id: str, force: bool = False) -> dict:
    return {"message": _guard(fixer.cleanup, item_id, force=force)}


# --------------------------------------------------------------------------- weekly

def weekly_list() -> list:
    return postmortem.list_reports()


def weekly_detail(week: str) -> dict:
    try:
        weekly.parse_week(week)
    except Exception as exc:  # noqa: BLE001
        raise ApiError(400, f"bad week {week!r}") from exc
    rep = postmortem.get_report(week)
    if rep is None:
        raise ApiError(404, f"no report for {week}")
    return rep


def weekly_run(week: Optional[str] = None) -> dict:
    week = week or weekly.last_full_week(datetime.now(store.IST).date())
    try:
        res = postmortem.generate(week, send_notification=False)
    except Exception as exc:  # noqa: BLE001
        raise ApiError(400, f"{type(exc).__name__}: {exc}") from exc
    return {"week": week, "source": res["source"], "report_path": res["report_path"], "status": "DRAFT"}


def weekly_review(week: str, operator: Optional[str]) -> dict:
    return _guard(postmortem.review, week, _operator(operator))


# --------------------------------------------------------------------------- providers

def providers(healthcheck: bool = False) -> dict:
    try:
        s = load_settings()
    except ConfigError as exc:
        raise ApiError(400, f"config error: {exc}") from exc
    roles = {}
    for role in ROLES:
        rc = s.roles[role]
        checks = {}
        if healthcheck:
            for name in [rc.provider, *rc.fallback]:
                try:
                    h = registry.build(name, s.model_for(role, name), s.provider_cfg(name)).healthcheck()
                    checks[name] = {"ok": bool(h.ok), "detail": h.detail}
                except Exception as exc:  # noqa: BLE001
                    checks[name] = {"ok": False, "detail": f"not configured: {exc}"}
        roles[role] = {"provider": rc.provider, "model": rc.model, "fallback": list(rc.fallback),
                       "max_calls_per_week": rc.max_calls_per_week, "health": checks}
    return {"allow_remote": s.allow_remote, "roles": roles}


# --------------------------------------------------------------------------- notifications

def inbox(unacked_only: bool = False, limit: int = 100) -> dict:
    rows = notify.list_inbox(unacked_only=unacked_only, limit=limit)
    keep = ("notif_id", "created_at", "severity", "event_type", "title", "body", "acked_at", "acked_by",
            "suppressed_reason", "is_test", "repeat_count")
    return {"notifications": [{k: r.get(k) for k in keep} for r in rows]}


def ack(notif_id: int, operator: Optional[str]) -> dict:
    _guard(notify.ack, int(notif_id), _operator(operator))
    return {"acked": notif_id}


def send_test() -> dict:
    res = notify.send_test()
    return {"action": res.get("action"), "channels": res.get("channels")}


def run_digest(session_date: str) -> dict:
    _check_day(session_date)
    return digest.build(session_date)


# --------------------------------------------------------------------------- ops excellence

def ops_excellence(now: Optional[datetime] = None) -> dict:
    when = now or datetime.now(store.IST)
    today = when.date()
    start = (today - timedelta(days=30)).isoformat()
    out: dict = {"generated_at": when.isoformat(timespec="seconds")}
    for name, fn in (
        ("backups", lambda: ops.backup_status(when)),
        ("disk", ops.disk_forecast),
        ("drills", lambda: ops.drill_status(when)),
        ("dora", lambda: ops.dora(start, today.isoformat())),
        ("agent_quality", lambda: ops.agent_quality(start, today.isoformat())),
        ("missing_runbooks", ops.missing_runbooks),
        ("scorecard", lambda: scorecard.compute(today.strftime("%Y-%m"), now=when)),
        ("detectors", _detectors),
    ):
        try:
            out[name] = fn()
        except Exception as exc:  # noqa: BLE001 - one broken panel must not blank the others
            out[name] = {"error": f"{type(exc).__name__}: {exc}"}
    return out


def _detectors() -> list:
    with store.connection() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM ci_detector_status ORDER BY 1").fetchall()]


# --------------------------------------------------------------------------- kill switch

def pause(operator: Optional[str], reason: str = "") -> dict:
    return _guard(control.pause, _operator(operator), reason or "")


def resume(operator: Optional[str]) -> dict:
    return _guard(control.resume, _operator(operator))

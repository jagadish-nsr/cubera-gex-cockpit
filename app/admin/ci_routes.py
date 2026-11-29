"""``/api/admin/ci/*``: the Continuous Improvement panel.

Reads work on both servers. Anything that changes state (approve, apply, run, pause, ack) is
refused on the prod server (:8640): the agent's fixer and the human gates live in the dev tree.
"""

from __future__ import annotations

from typing import Callable, Optional

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

from app.ci_agent import api
from app.ci_agent.api import ApiError


class Decision(BaseModel):
    operator: Optional[str] = None
    plan_hash: Optional[str] = None
    note: Optional[str] = None
    fixer_provider: Optional[str] = None
    fixer_model: Optional[str] = None
    tag: Optional[str] = None


class Apply(BaseModel):
    plan_hash: str
    verify: bool = False


class Operator(BaseModel):
    operator: Optional[str] = None
    reason: str = ""


class RunEval(BaseModel):
    session_date: str
    dry_run: bool = False


class RunWeekly(BaseModel):
    week: Optional[str] = None


def _is_prod() -> bool:
    from app.admin.routes import _env_name
    return _env_name() == "prod"


def _read(fn: Callable, *a, **kw):
    try:
        return fn(*a, **kw)
    except ApiError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


def _write(fn: Callable, *a, **kw):
    if _is_prod():
        raise HTTPException(status_code=403,
                            detail="CI changes are made from the dev cockpit (:8650), not the prod server")
    return _read(fn, *a, **kw)


def register_ci_routes(app: FastAPI) -> None:
    p = "/api/admin/ci"

    @app.get(f"{p}/overview")
    def ci_overview():
        return _read(api.overview)

    @app.get(f"{p}/evals")
    def ci_evals(limit: int = Query(30, ge=1, le=200)):
        return {"evals": _read(api.list_evals, limit)}

    @app.get(f"{p}/evals/{{session_date}}")
    def ci_eval(session_date: str):
        return _read(api.eval_detail, session_date)

    @app.post(f"{p}/evals/run")
    def ci_eval_run(body: RunEval):
        return _write(api.run_eval, body.session_date, dry_run=body.dry_run)

    @app.get(f"{p}/backlog")
    def ci_backlog(status: Optional[str] = None, severity: Optional[str] = None):
        return _read(api.backlog_list, status, severity)

    @app.get(f"{p}/backlog/{{item_id}}")
    def ci_backlog_item(item_id: str):
        return _read(api.backlog_detail, item_id)

    @app.post(f"{p}/backlog/{{item_id}}/plan")
    def ci_plan(item_id: str, dry_run: bool = False):
        return _write(api.plan, item_id, dry_run=dry_run)

    @app.post(f"{p}/backlog/{{item_id}}/decision/{{action}}")
    def ci_decision(item_id: str, action: str, body: Decision):
        return _write(api.decide, item_id, action, operator=body.operator, plan_hash=body.plan_hash,
                      note=body.note, fixer_provider=body.fixer_provider, fixer_model=body.fixer_model,
                      tag=body.tag)

    @app.post(f"{p}/backlog/{{item_id}}/apply")
    def ci_apply(item_id: str, body: Apply):
        return _write(api.apply_fix, item_id, body.plan_hash, verify=body.verify)

    @app.post(f"{p}/backlog/{{item_id}}/cleanup")
    def ci_cleanup(item_id: str, force: bool = False):
        return _write(api.cleanup_fix, item_id, force)

    @app.get(f"{p}/weekly")
    def ci_weekly():
        return {"reports": _read(api.weekly_list)}

    @app.get(f"{p}/weekly/{{week}}")
    def ci_weekly_one(week: str):
        return _read(api.weekly_detail, week)

    @app.post(f"{p}/weekly/run")
    def ci_weekly_run(body: RunWeekly):
        return _write(api.weekly_run, body.week)

    @app.post(f"{p}/weekly/{{week}}/review")
    def ci_weekly_review(week: str, body: Operator):
        return _write(api.weekly_review, week, body.operator)

    @app.get(f"{p}/providers")
    def ci_providers(healthcheck: bool = False):
        return _read(api.providers, healthcheck)

    @app.get(f"{p}/notifications")
    def ci_notifications(unacked_only: bool = False, limit: int = Query(100, ge=1, le=500)):
        return _read(api.inbox, unacked_only, limit)

    @app.post(f"{p}/notifications/{{notif_id}}/ack")
    def ci_ack(notif_id: int, body: Operator):
        return _write(api.ack, notif_id, body.operator)

    @app.post(f"{p}/notifications/test")
    def ci_notify_test():
        return _write(api.send_test)

    @app.get(f"{p}/ops-excellence")
    def ci_ops():
        return _read(api.ops_excellence)

    @app.post(f"{p}/pause")
    def ci_pause(body: Operator):
        return _write(api.pause, body.operator, body.reason)

    @app.post(f"{p}/resume")
    def ci_resume(body: Operator):
        return _write(api.resume, body.operator)

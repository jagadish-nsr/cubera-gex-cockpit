"""``/api/admin/*`` routes. Registered onto the existing FastAPI app."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.admin import db
from app.admin.audit_engine import audit_range
from app.admin.clock import now_ist
from app.admin.health_daemon import evaluate_alerts, gap_count
from app.admin.obs_snapshot import build_ops_payload
from app.admin.task_runner import AdminRequestError, cancel, handle, task_view

ROOT = Path(__file__).resolve().parents[2]

_CHECKLIST_TTL_S = 5.0
_CHECKLIST_LOCK = threading.Lock()
_CHECKLIST_CACHE: tuple[float, dict] | None = None
_CHECKLIST_INFLIGHT: threading.Event | None = None


def _reset_session_checklist_cache() -> None:
    """Test helper: clear the short-lived session-checklist response cache."""
    global _CHECKLIST_CACHE, _CHECKLIST_INFLIGHT
    with _CHECKLIST_LOCK:
        _CHECKLIST_CACHE = None
        _CHECKLIST_INFLIGHT = None


def _get_cached_session_checklist(version: Optional[str]) -> dict:
    """5s TTL + single-flight around build_session_checklist (3 live Dhan calls)."""
    global _CHECKLIST_CACHE, _CHECKLIST_INFLIGHT
    from app.session_checklist import build_session_checklist

    while True:
        now = time.monotonic()
        with _CHECKLIST_LOCK:
            if _CHECKLIST_CACHE is not None and (now - _CHECKLIST_CACHE[0]) < _CHECKLIST_TTL_S:
                return _CHECKLIST_CACHE[1]
            inflight = _CHECKLIST_INFLIGHT
            if inflight is None:
                inflight = threading.Event()
                _CHECKLIST_INFLIGHT = inflight
                leader = True
            else:
                leader = False
        if leader:
            try:
                res = build_session_checklist(version=version)
                with _CHECKLIST_LOCK:
                    _CHECKLIST_CACHE = (time.monotonic(), res)
                return res
            finally:
                with _CHECKLIST_LOCK:
                    _CHECKLIST_INFLIGHT = None
                inflight.set()
        inflight.wait(timeout=10.0)


class AlertAck(BaseModel):
    alert_id: str = Field(min_length=1)
    action: Literal["read", "dismiss"]


def data_root() -> Path:
    return ROOT


def _env_name() -> str:
    explicit = os.environ.get("COCKPIT_ENV")
    if explicit:
        return explicit
    return "prod" if _port() == 8640 else "dev"


def _port() -> int:
    raw = os.environ.get("COCKPIT_PORT", "8640")
    try:
        return int(raw)
    except ValueError:
        return 8640


def _wal_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    return round(path.stat().st_size / (1024 * 1024), 2)


def _token_public() -> dict:
    from data.dhan import token_status
    raw = token_status()
    return {
        "present": bool(raw.get("present")),
        "hours_left": raw.get("hours_left"),
        "source": raw.get("source"),
        "expired": raw.get("expired"),
    }


def _feed_public() -> dict:
    from app.ws_spot_feed import get_status
    raw = get_status()
    return {
        "ws_connected": bool(raw.get("ws_connected")),
        "last_tick_age_s": raw.get("last_tick_age_s"),
        "is_live": bool(raw.get("is_live")),
    }


def _spot_source_public() -> dict:
    """WS vs REST path currently feeding the header spot."""
    try:
        from app.spot_ticker import spot_source_status
        return spot_source_status()
    except Exception as exc:
        return {"primary": "none", "per_symbol": {}, "error": str(exc)}


def register_admin_routes(app: FastAPI) -> None:
    @app.get("/api/admin/status")
    def admin_status():
        root = data_root()
        return {
            "environment": _env_name(),
            "port": _port(),
            "token_status": _token_public(),
            "feed_status": _feed_public(),
            "spot_source": _spot_source_public(),
            "wal_sizes_mb": {
                "sentinel": _wal_mb(root / "data" / "sentinel.db-wal"),
                "market_snapshot": _wal_mb(root / "data" / "journal" / "market_snapshot.db-wal"),
                "admin_ops": _wal_mb(db.db_path().with_name(db.db_path().name + "-wal")),
            },
            "active_gaps_count": gap_count(),
            "active_alerts_count": db.badge_count(),
        }

    @app.get("/api/admin/session-checklist")
    def admin_session_checklist():
        """Automated first-30-min open checklist (docs/sli-slo.md)."""
        try:
            from web_server import APP_VERSION
        except Exception:
            APP_VERSION = None
        return _get_cached_session_checklist(version=APP_VERSION)

    @app.get("/api/admin/session-smoke")
    def admin_session_smoke():
        """Post-open smoke (checklist + VWAP blackout + tape). See docs/sli-slo.md."""
        try:
            from web_server import APP_VERSION
        except Exception:
            APP_VERSION = None
        from app.slo_monitor import run_session_open_smoke
        return run_session_open_smoke(version=APP_VERSION)

    @app.get("/api/admin/verify-exchange")
    def admin_verify_exchange():
        """Lot / expiry / holiday VERIFY drill (Pillar E4)."""
        from app.verify_exchange import build_verify_drill
        return build_verify_drill()

    @app.get("/api/admin/reliability-scorecard")
    def admin_reliability_scorecard(session_date: Optional[str] = Query(None)):
        """Session-eval reliability scorecard (Pillar G4). Never invents counts."""
        try:
            from web_server import APP_VERSION
        except Exception:
            APP_VERSION = None
        from app.readiness import build_readiness
        from app.reliability_scorecard import build_reliability_scorecard
        from app.session_checklist import build_session_checklist
        from app.admin.obs_snapshot import build_ops_payload
        import config

        health = {
            "version": APP_VERSION,
            "readiness": build_readiness(market_open=bool(config.is_market_open())),
        }
        try:
            ops = build_ops_payload(window="15m", limit=50)
        except Exception:
            ops = {}
        checklist = build_session_checklist(version=APP_VERSION)
        return build_reliability_scorecard(
            session_date=session_date,
            version=APP_VERSION,
            health=health,
            ops=ops,
            checklist=checklist,
        )

    @app.get("/api/admin/ops")
    def admin_ops(
        process: Optional[str] = Query(None),
        event: Optional[str] = Query(None),
        level: Optional[str] = Query(None),
        limit: int = Query(80, ge=1, le=500),
        window: str = Query("15m"),
    ):
        """Heartbeats, workflow gauges, HTTP/perf rollups, and latest events."""
        return build_ops_payload(
            window=window,
            process=process,
            event=event,
            level=level,
            limit=limit,
        )

    @app.get("/api/admin/audit")
    def admin_audit(
        start_date: str = Query(...),
        end_date: str = Query(...),
        symbol: str = Query("NIFTY"),
    ):
        try:
            return audit_range(data_root(), symbol, start_date, end_date, now=now_ist())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/admin/alerts")
    def admin_alerts(
        unread_only: bool = Query(False),
        severity: Optional[str] = Query(None),
    ):
        rows = db.list_alerts(unread_only=unread_only, severity=severity)
        return {"badge_count": db.badge_count(), "alerts": rows}

    @app.post("/api/admin/alerts/ack")
    def admin_ack(payload: AlertAck):
        found = db.ack_alert(payload.alert_id, payload.action, now_ist().isoformat(timespec="seconds"))
        if not found:
            raise HTTPException(status_code=404, detail="unknown alert")
        return {"status": "ok", "badge_count": db.badge_count()}

    @app.post("/api/admin/alerts/refresh")
    def admin_refresh_alerts():
        """Run one alert pass. The background loop also calls this every minute."""
        try:
            return evaluate_alerts(data_root(), now=now_ist(), include_maintenance=False)
        except Exception as exc:
            log_detail = str(exc)
            return JSONResponse(status_code=500, content={"detail": log_detail})

    @app.post("/api/admin/tasks/run")
    def admin_run_task(payload: dict):
        try:
            return handle(payload or {}, now=now_ist())
        except AdminRequestError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @app.get("/api/admin/tasks/{task_id}")
    def admin_task(task_id: str):
        try:
            return task_view(task_id)
        except AdminRequestError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @app.post("/api/admin/tasks/{task_id}/cancel")
    def admin_cancel(task_id: str):
        try:
            return cancel(task_id, now=now_ist())
        except AdminRequestError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

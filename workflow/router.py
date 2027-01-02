"""FastAPI APIRouter exposing the Workflow Engine API & SSE live stream under /api/workflow."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

import config

from .adapter import CockpitWorkflowAdapter
from .detectors import calculate_sizing
from .engine import IntradayWorkflowEngine
from .models import (
    ActiveTrade,
    Category,
    FlightPlan,
    IndexSymbol,
    NotificationEvent,
    Severity,
)
from .store import WorkflowStore

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parents[1]
_ALLOWED_REPLAY_ROOTS = (
    (ROOT / "data" / "journal").resolve(),
    (ROOT.parent / "cubera-gex-cockpit" / "data" / "journal").resolve(),
)


class FlightPlanRequest(BaseModel):
    symbol: str = "NIFTY"
    plan_id: Optional[str] = None
    direction: str = Field(pattern="^(BULLISH|BEARISH)$")
    trigger_level_name: str = Field(min_length=1, max_length=64)
    trigger_price: float = Field(gt=0)
    required_confirmation: str = "5m close reclaim + flow confirmation"
    target_price: Optional[float] = Field(default=None, gt=0)
    invalidation: str = "Close beyond trigger"
    status: str = Field(default="ARMED", pattern="^(ARMED|VALIDATED|TRIGGERED|INVALIDATED|EXPIRED)$")

    @field_validator("trigger_price", "target_price")
    @classmethod
    def _finite(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and not math.isfinite(v):
            raise ValueError("Price must be finite")
        return v


class TradeRegisterRequest(BaseModel):
    symbol: str = "NIFTY"
    trade_id: str = Field(min_length=1, max_length=64)
    side: str = Field(pattern="^(LONG|SHORT)$")
    entry_price: float = Field(gt=0)
    stop_price: float = Field(gt=0)
    target_1: Optional[float] = Field(default=None, gt=0)
    target_2: Optional[float] = Field(default=None, gt=0)
    lots: int = Field(default=1, ge=1)
    option_delta: float = Field(default=1.0, gt=0.0, le=1.0)

    @field_validator("entry_price", "stop_price", "target_1", "target_2")
    @classmethod
    def _finite(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and not math.isfinite(v):
            raise ValueError("Price must be finite")
        return v


class TradeCloseRequest(BaseModel):
    symbol: str = "NIFTY"
    r_result: float

    @field_validator("r_result")
    @classmethod
    def _finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("r_result must be finite")
        return v


class ReplayRequest(BaseModel):
    symbol: str = "NIFTY"
    session_date: Optional[str] = None
    db_path: Optional[str] = None
    max_bars: int = Field(default=200, ge=1, le=500)


def _parse_symbol(raw: Optional[str], required: bool = False) -> Optional[IndexSymbol]:
    """Strict symbol validator — rejects unknown symbols with HTTP 400 (no silent NIFTY fallback)."""
    if not raw:
        if required:
            raise HTTPException(status_code=400, detail="symbol is required (NIFTY, BANKNIFTY, SENSEX)")
        return None
    norm = raw.upper().replace("-FUT", "").strip()
    if norm not in config.INDICES:
        raise HTTPException(status_code=400, detail=f"Invalid symbol '{raw}'. Must be one of {list(config.INDICES.keys())}")
    return IndexSymbol(norm)


def _resolve_safe_replay_db(db_path: Optional[str]) -> Path:
    """Contain replay DB reads strictly inside allowed ``data/journal`` directories."""
    default_db = (ROOT / "data" / "journal" / "orderflow_tape.db").resolve()
    if not db_path:
        return default_db
    candidate = Path(db_path).expanduser().resolve()
    if candidate.suffix != ".db":
        raise HTTPException(status_code=400, detail="Replay db_path must point to a .db file")
    for allowed in _ALLOWED_REPLAY_ROOTS:
        try:
            candidate.relative_to(allowed)
            return candidate
        except ValueError:
            continue
    raise HTTPException(status_code=400, detail="Replay db_path must reside inside data/journal/")


def create_workflow_router(
    engine: Optional[IntradayWorkflowEngine] = None,
    adapter: Optional[CockpitWorkflowAdapter] = None,
) -> APIRouter:
    if engine is None:
        store = WorkflowStore()
        engine = IntradayWorkflowEngine(store=store)
    if adapter is None:
        adapter = CockpitWorkflowAdapter(engine)

    router = APIRouter(prefix="/api/workflow", tags=["workflow"])

    # Sync `def` routes run in FastAPI's threadpool — never block the asyncio event loop.
    @router.get("/state")
    def get_state(symbol: str = Query(default="NIFTY")):
        """Read-only snapshot of the last loop state (never mutates engine on 15s GET polls)."""
        sym = _parse_symbol(symbol, required=True)
        assert sym is not None
        return engine.build_state_payload(sym)

    @router.post("/refresh")
    def refresh_state(symbol: str = Query(default="NIFTY")):
        sym = _parse_symbol(symbol, required=True)
        assert sym is not None
        try:
            emitted = adapter.refresh_symbol(sym)
            engine.clear_refresh_error(sym)
        except Exception as exc:
            engine.record_refresh_error(sym, str(exc))
            from fastapi.responses import JSONResponse
            return JSONResponse(
                status_code=503,
                content={
                    "error": f"Refresh failed for {sym.value}: {exc}",
                    "symbol": sym.value,
                    "state": engine.build_state_payload(sym),
                },
            )
        return {
            "symbol": sym.value,
            "emitted_count": len(emitted),
            "state": engine.build_state_payload(sym),
        }

    @router.get("/notifications")
    def get_notifications(
        symbol: Optional[str] = Query(default=None),
        severity: Optional[str] = Query(default=None),
        category: Optional[str] = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ):
        sym = _parse_symbol(symbol, required=False)
        sev: Optional[Severity] = None
        cat: Optional[Category] = None
        if severity:
            try:
                sev = Severity(severity.upper())
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid severity: {severity}") from exc
        if category:
            try:
                cat = Category(category.upper())
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid category: {category}") from exc

        events = engine.log.list_events(symbol=sym, severity=sev, category=cat, limit=limit)
        mem_payload = [e.to_dict() for e in events]
        db_payload = []
        if engine.store is not None:
            try:
                db_payload = engine.store.load_notifications(
                    sym.value if sym else None,
                    severity=sev.value if sev else None,
                    category=cat.value if cat else None,
                    limit=limit,
                )
            except Exception:
                db_payload = []
        # Merge in-memory + SQLite deduped by event_id so the first alert after restart never hides stored history
        merged: dict[str, dict] = {}
        for row in db_payload:
            eid = str(row.get("event_id") or "")
            if eid:
                merged[eid] = row
        for row in mem_payload:
            eid = str(row.get("event_id") or "")
            if eid:
                merged[eid] = row
        # Sort using canonical event payload key "timestamp" (fallback "ts") then seq
        payload = sorted(
            merged.values(),
            key=lambda r: (str(r.get("timestamp") or r.get("ts") or ""), int(r.get("seq") or 0)),
            reverse=True,
        )[:limit]
        return {"count": len(payload), "events": payload}

    @router.get("/stream")
    async def stream_notifications(symbol: Optional[str] = Query(default=None)):
        sym = _parse_symbol(symbol, required=False)
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=200)

        def _on_event(evt: NotificationEvent) -> None:
            if sym is not None and evt.symbol != sym:
                return

            def _put() -> None:
                try:
                    q.put_nowait(evt.to_dict())
                except asyncio.QueueFull:
                    pass

            try:
                loop.call_soon_threadsafe(_put)
            except RuntimeError:
                pass

        engine.log.subscribe(_on_event)

        async def _gen():
            try:
                yield ": connected\n\n"
                while True:
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {json.dumps(item)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                engine.log.unsubscribe(_on_event)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/sizing")
    def get_sizing(
        symbol: str = Query(default="NIFTY"),
        entry: float = Query(..., gt=0),
        stop: float = Query(..., gt=0),
        instrument: str = Query(default="FUT"),
        delta: float = Query(default=1.0, gt=0.0, le=1.0),
        max_dd: float = Query(default=100000.0, ge=0.0),
    ):
        if not (math.isfinite(entry) and math.isfinite(stop) and math.isfinite(max_dd)):
            raise HTTPException(status_code=400, detail="entry, stop, and max_dd must be finite numbers")
        sym = _parse_symbol(symbol, required=True)
        assert sym is not None
        inst_u = instrument.upper()
        if inst_u not in ("FUT", "OPT"):
            raise HTTPException(status_code=400, detail="instrument must be FUT or OPT")
        spec = engine.config.spec_for(sym)
        snap = engine.get_latest_snapshot(sym)
        st = engine.get_state(sym)
        radar_mult = st.radar.size_multiplier if st.radar else 1.0
        return calculate_sizing(
            spec=spec,
            max_account_drawdown=max_dd,
            entry_price=entry,
            stop_price=stop,
            instrument=inst_u,
            option_delta=delta,
            atm_iv_pct=snap.options.atm_iv if snap else None,
            iv_rank=snap.options.iv_rank if snap else None,
            radar_multiplier=radar_mult,
        )

    @router.post("/flight-plans")
    def upsert_flight_plan(req: FlightPlanRequest):
        sym = _parse_symbol(req.symbol, required=True)
        assert sym is not None
        now_ist = datetime.now(IST)
        today = now_ist.date().isoformat()
        state = engine.get_state(sym)
        pid = req.plan_id or f"{sym.value}-FP-{int(now_ist.timestamp())}"
        is_existing = any(p.plan_id == pid for p in state.flight_plans)
        if not is_existing and len(state.flight_plans) >= 4:
            raise HTTPException(status_code=400, detail="Maximum 4 flight plans per symbol per session")
        plan = FlightPlan(
            plan_id=pid,
            direction=req.direction,
            trigger_level_name=req.trigger_level_name,
            trigger_price=req.trigger_price,
            required_confirmation=req.required_confirmation,
            target_price=req.target_price,
            invalidation=req.invalidation,
            status=req.status,
        )
        engine.register_flight_plan(sym, plan, today)
        return {"ok": True, "plan": plan.to_dict()}

    @router.post("/trades")
    def register_trade(req: TradeRegisterRequest):
        sym = _parse_symbol(req.symbol, required=True)
        assert sym is not None
        now_ist = datetime.now(IST)
        today = now_ist.date().isoformat()
        trade = ActiveTrade(
            trade_id=req.trade_id,
            symbol=sym,
            side=req.side,
            entry_price=req.entry_price,
            stop_price=req.stop_price,
            target_1=req.target_1,
            target_2=req.target_2,
            lots=req.lots,
            option_delta=req.option_delta,
            entry_time=now_ist,
        )
        engine.register_trade(trade, today)
        return {"ok": True, "trade": trade.to_dict()}

    @router.post("/trades/{trade_id}/close")
    def close_trade(trade_id: str, req: TradeCloseRequest):
        sym = _parse_symbol(req.symbol, required=True)
        assert sym is not None
        ok = engine.close_trade(sym, trade_id, req.r_result)
        return {"ok": ok, "trade_id": trade_id, "r_result": req.r_result}

    @router.get("/replay/sessions")
    def replay_sessions(
        symbol: str = Query(default="NIFTY"),
        db_path: Optional[str] = Query(default=None),
    ):
        from .replay import list_replay_sessions

        sym = _parse_symbol(symbol, required=True)
        assert sym is not None
        target = _resolve_safe_replay_db(db_path)
        return {"symbol": sym.value, "db_path": str(target), "sessions": list_replay_sessions(target, sym.value)}

    @router.post("/replay")
    def run_replay(req: ReplayRequest):
        from .replay import replay_session

        sym = _parse_symbol(req.symbol, required=True)
        assert sym is not None
        target = _resolve_safe_replay_db(req.db_path)
        return replay_session(target, sym.value, req.session_date, max_bars=req.max_bars)

    @router.get("/outcomes")
    def get_outcomes(
        symbol: Optional[str] = Query(default=None),
        limit: int = Query(default=200, ge=1, le=500),
    ):
        sym = _parse_symbol(symbol, required=False)
        if engine.store is None:
            return {"count": 0, "summary": {}, "outcomes": []}
        return engine.store.load_signal_outcomes(sym.value if sym else None, limit=limit)

    return router

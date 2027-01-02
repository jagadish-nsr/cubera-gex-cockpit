#!/usr/bin/env python3
"""Cubera GEX Cockpit — Modern Cybernetic Web Application Server.

FastAPI-powered high-performance web server providing full brick-to-brick parity
with the Streamlit Cockpit across all 11 tabs, sidebar controls, real-time WebSocket
telemetry, and sub-millisecond in-memory cache models.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone, timedelta
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional
import pandas as pd

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query, Body, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

import config
from app.data_access import load_dashboard, DashboardData
from data.expiry import (
    next_weekly_expiry,
    second_weekly_expiry,
    next_monthly_expiry,
    second_monthly_expiry,
)
from analytics.trade_ideas import (
    generate_trade_recommendations,
    format_time_since_active,
    compute_position_size,
    refresh_trade_idea_live_mtm,
    TradeIdea,
)
from analytics.market_alert import evaluate_market_alert
from analytics import premium_bloat as premium_bloat_mod

@dataclass
class StrikeCluster:
    symbol: str
    side: str
    strike: float
    option_symbol: str
    ideas: list[TradeIdea] = field(default_factory=list)

    @property
    def is_confluence(self) -> bool:
        return len(self.ideas) > 1

    @property
    def max_score(self) -> int:
        return max((i.quality_score for i in self.ideas), default=0)

    @property
    def is_bookmarked(self) -> bool:
        return any(is_bookmarked(i.rec_id) for i in self.ideas)

    @property
    def best_idea(self) -> TradeIdea:
        return max(self.ideas, key=lambda x: x.quality_score)
from target_engine.runner import run_target_engine
from target_engine.presenter import (
    compose_confluence_dial,
    compose_edge_label,
    serialize_ranked_candidates,
)
from target_engine.pricer import price, greeks, implied_vol, greek_attribution
from target_engine.levels import compute_touch_probability
from target_engine.time_utils import calculate_fractional_t, calculate_horizon_t
from data.journal import store as journal_store
from data.journal.recommendations_store import (
    is_bookmarked,
    toggle_bookmark,
    list_bookmarked_records,
    get_recommendation_history,
    get_score_history,
    record_event,
    evaluate_recommendation_lifecycle,
    get_strategy_effectiveness_metrics,
    summarize_effectiveness,
    get_unacknowledged_alerts,
    acknowledge_alerts,
)
from commentary.story_state import StoryStateManager
from commentary.storage.db import get_recent_commentary_entries, get_pinned_commentary_cache
from commentary.narrator.templates import format_story_entry, render_bite_template, extract_topic_header
from data.pre_post_market import (
    get_current_session_phase,
    get_pre_market_state,
    get_post_market_state,
    attach_pre_market_shocks,
    calculate_pre_market_option_shocks,
    save_opening_watch,
)
from analytics.pre_open_watch import build_pre_open_watch
from sentinel.storage.db import (
    list_recent_signals,
    ensure_historical_daily_cvd,
    list_recent_bars,
    list_recent_outcomes,
    save_outcome,
)
from sentinel.feed.demo import seed_sentinel_demo_if_needed
from analytics.strike_ladder import compute_strike_ladder, get_sidebar_active_expiries, is_expiry_crossed
from analytics.iv_skew import skew_25delta
from analytics.directional_bias import BIAS_MILD, compute_directional_bias, BiasResult
from analytics.direction_confluence import compute_direction_confluence, confluence_to_dict

from app.obs import configure, event, gauge, install

configure("web")
log = logging.getLogger("cubera.web_server")

ROOT_DIR = Path(__file__).resolve().parent
# Live snapshot journal. Tests redirect this to a temp dir; they must never write here.
JOURNAL_DIR = ROOT_DIR / "data" / "journal"
STATIC_DIR = ROOT_DIR / "app" / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
IST = timezone(timedelta(hours=5, minutes=30))

def _resolve_app_version() -> str:
    """Prefer the latest git release tag so /api/health matches promote.sh.

    The one-file executable has no git checkout. The build stamps CUBERA_VERSION.
    """
    baked = os.environ.get("CUBERA_VERSION", "").strip().lstrip("v")
    if baked:
        return baked
    try:
        import subprocess
        from pathlib import Path

        root = Path(__file__).resolve().parent
        out = subprocess.check_output(
            ["git", "-C", str(root), "describe", "--tags", "--abbrev=0"],
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        tag = out.decode().strip()
        if tag.startswith("v") and len(tag) > 1:
            return tag[1:]
        if tag:
            return tag
    except Exception:
        pass
    return "5.3.0"


APP_VERSION = _resolve_app_version()
app = FastAPI(title="Cubera GEX Cockpit Web API", version=APP_VERSION)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_no_cache_headers(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/") or request.url.path == "/" or request.url.path.startswith("/chart/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


install(app)

class _ActiveStateStore:
    """Thread-safe session settings for concurrent tab/WS/publisher access."""

    __slots__ = ("_data", "_lock")

    def __init__(self, **initial: Any):
        self._data = dict(initial)
        self._lock = threading.RLock()

    def __getitem__(self, key: str) -> Any:
        with self._lock:
            return self._data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._data)


# Active session settings (defaults)
_ACTIVE_STATE = _ActiveStateStore(
    symbol="NIFTY",
    window="current_week",
    account_capital=500000.0,
    risk_pct=1.5,
)

# Process-local premium-bloat history (resets on serve restart). Research only.
_BLOAT_HISTORY: dict[str, premium_bloat_mod.BloatHistory] = {}
_BLOAT_HISTORY_LOCK = threading.Lock()


def _premium_bloat_for_dash(dash: DashboardData, sym: str, spot: float) -> dict:
    """Score live near-ATM premium richness for Options Analytics.

    Research surface: claim_ok stays false in the payload until ops clears
    Phase 4 validation. History is in-process only.
    """
    try:
        contracts = getattr(dash, "contracts", None)
        wide, T, expiry = premium_bloat_mod.wide_from_contracts(contracts)
        if wide is None or not (spot > 0) or not (T > 1e-8):
            reason = "no_near_expiry_mids" if wide is None else (
                "T<=0" if T <= 1e-8 else "no_spot"
            )
            return premium_bloat_mod.empty_bloat_payload(reason, symbol=sym)

        fetched = getattr(dash, "fetched_at", None)
        if isinstance(fetched, datetime):
            if fetched.tzinfo is None:
                fetched = fetched.replace(tzinfo=timezone.utc)
            ts = fetched.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        snap = premium_bloat_mod.price_from_mids(
            wide, spot=float(spot), T=float(T), r=premium_bloat_mod.DEFAULT_R,
            expiry=expiry, symbol=sym, timestamp_utc=ts,
            forecast_rv=None,  # never invent RV; VRP stays withheld
        )
        levels_map: dict[str, float] = {}
        lv = getattr(dash, "levels", None)
        if lv is not None:
            for name, attr in (
                ("call_wall", "call_wall"),
                ("put_wall", "put_wall"),
                ("magnet", "magnet"),
                ("max_pain", "max_pain"),
            ):
                raw = getattr(lv, attr, None)
                try:
                    v = float(raw) if raw is not None else None
                except (TypeError, ValueError):
                    v = None
                if v is not None and v > 0:
                    levels_map[name] = v
        if snap.components and snap.components.atm_strike is not None:
            levels_map["ATM"] = float(snap.components.atm_strike)

        with _BLOAT_HISTORY_LOCK:
            hist = _BLOAT_HISTORY.setdefault(sym, premium_bloat_mod.BloatHistory())
            report = premium_bloat_mod.score_levels(
                snap, hist, levels=levels_map, record=True,
            )
        return premium_bloat_mod.report_payload(report, research=True)
    except Exception as exc:  # noqa: BLE001 — analytics tab must not 500
        log.warning("premium_bloat options-analytics failed: %s", exc)
        return premium_bloat_mod.empty_bloat_payload(f"error:{exc}", symbol=sym)

# WebSocket Connection Manager
class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        self._note_clients()

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        self._note_clients()

    def _note_clients(self) -> None:
        gauge("ws.clients", detail={"clients": len(self.active_connections)})

    async def broadcast(self, message: dict):
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                self.disconnect(connection)

ws_manager = ConnectionManager()


from app.admin.routes import register_admin_routes
register_admin_routes(app)
from app.admin.ci_routes import register_ci_routes
register_ci_routes(app)


def _run_lane(name: str, fn) -> None:
    try:
        fn()
    except Exception as exc:
        # The health daemon is the only lane whose failure means alerts never fire.
        critical = name == "admin.monitor"
        if critical:
            log.error("%s failed: %s", name, exc)
        else:
            log.warning("%s failed: %s", name, exc)
        event(
            "lane.failed",
            level="ERROR" if critical else "WARNING",
            ok=False,
            workflow=name,
            error=str(exc),
            message=name,
        )
        return
    event("lane.started", workflow=name, message=name)


def boot_broker_ingest_lanes(*, window: str | None = None) -> None:
    """Start spot / chain / rec / blast / pre-post / dhan lanes + ingest heartbeat.

    Owned by the combined web process (default) or by ``scripts/run_ingest.py``.
    Serve with ``COCKPIT_INGEST_EXTERNAL=1`` must NOT call this — HTTP only.
    """
    def _spot():
        from app.spot_ticker import warmup_all
        warmup_all()

    def _premarket():
        from data.pre_post_market import ensure_pre_market_pollers, ensure_post_market_pollers
        ensure_pre_market_pollers()
        ensure_post_market_pollers()

    def _dhan():
        from app.dhan_sync import on_published, start_scheduler
        on_published(_drop_dash_cache)
        on_published(_push_sentinel_gex)
        start_scheduler()

    def _blast_lane():
        """8s nearest-expiry ladder on 0-DTE — covering fuel for the blast card."""
        from datetime import datetime as _dt

        from data.session_flags import is_expiry_day

        today = _dt.now(IST).strftime("%Y-%m-%d")
        from app.blast_ticker import ensure as ensure_blast_lane

        for sym, idx in config.INDICES.items():
            if is_expiry_day(sym, today):
                ensure_blast_lane(sym, band_pts=idx.band_pts, interval_s=8.0)

    def _renew():
        from data.dhan_renew import start_background
        start_background()

    # Here, so both split ingest and the combined server run the checker.
    _run_lane("dhan.renew", _renew)
    _run_lane("spot.warmup", _spot)
    _run_lane("premarket", _premarket)
    _run_lane("dhan.sync", _dhan)
    _run_lane("rec.publisher", _ensure_rec_publisher)
    _run_lane("blast.lane", _blast_lane)
    win = window or _ACTIVE_STATE.get("window") or "current_week"
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        _run_lane(f"chain.{sym}", lambda sym=sym, win=win: _ensure_chain_ingest(sym, win))
    _run_lane("chain.arm", _ensure_chain_armer)

    from app.ingest_heartbeat import start_writer
    role = os.environ.get("COCKPIT_ROLE", "combined")
    start_writer(role=role)
    event("ingest.owner", workflow="ingest", role=role, message="broker lanes armed")


@app.on_event("startup")
async def _start_ingest_lanes():
    """HTTP process boot. Broker lanes optional when ingest is external."""
    from app.obs import start_heartbeat
    start_heartbeat()
    external = os.environ.get("COCKPIT_INGEST_EXTERNAL", "").strip() == "1"
    role = os.environ.get("COCKPIT_ROLE", "serve" if external else "combined")
    event(
        "process.started",
        workflow="process",
        message="serve-external-ingest" if external else "web",
        role=role,
        ingest_external=external,
    )

    def _warm_lkgs():
        # Cold-start: seed empty LKGS from latest_snap pickles so the first
        # cockpit paint never invents spot (Phase D C5).
        try:
            from app.durability import warm_lkgs_from_pickles

            warmed = warm_lkgs_from_pickles()
            log.info("LKGS cold-start warm: %s", warmed)
        except Exception:
            log.exception("LKGS cold-start warm failed")

    _run_lane("lkgs.warm", _warm_lkgs)

    from app.event_loop_watchdog import mode_from_env, start as start_watchdog
    wd_mode = mode_from_env()
    if wd_mode:
        loop = asyncio.get_running_loop()
        soft = wd_mode == "soft"
        _run_lane(
            "watchdog",
            lambda: start_watchdog(loop, soft=soft),
        )

    def _admin():
        from app.admin.health_daemon import start_background
        from app.admin.task_runner import mark_orphaned_tasks
        mark_orphaned_tasks()
        start_background()

    _run_lane("admin.monitor", _admin)
    # GO paper marks live in this process in both ingest modes (serve owns the journal).
    _run_lane("go.marker", _ensure_go_marker)

    if external:
        # Serve does not own Dhan threads. Readiness watches ingest.heartbeat.
        # Mirror ingest pickles into memory so a zombie leftover cannot age forever.
        # Manual/scheduled sync still publishes from this process — drop the
        # off-market dash mem-cache so walls cannot stick on a prior-session as_of.
        log.info("COCKPIT_INGEST_EXTERNAL=1 — skipping broker ingest lanes (HTTP/read only)")
        def _mirror():
            from app.dhan_sync import on_published
            on_published(_drop_dash_cache)
            from app.snap_mirror import start_background
            start_background()
        _run_lane("snap.mirror", _mirror)
        return

    boot_broker_ingest_lanes()


# --------------------------------------------------------------------------
# Helper Utility Functions
# --------------------------------------------------------------------------
def _get_ist_now() -> datetime:
    return datetime.now(IST)


def _fmt_ist_clock(moment: datetime | None = None) -> str:
    """A valid IST moment as DD-MM-YYYY HH:MM:SS IST."""
    moment = moment or _get_ist_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=IST)
    else:
        moment = moment.astimezone(IST)
    return moment.strftime("%d-%m-%Y %H:%M:%S IST")


def _fmt_bar_stamp(ts) -> str:
    """A bar clock that already parses. Aware values convert to IST; naive values are IST."""
    if not hasattr(ts, "strftime"):
        return ""
    if getattr(ts, "tzinfo", None) is not None:
        ts = ts.astimezone(IST)
    return ts.strftime("%d-%m-%Y %H:%M:%S IST")


def _fmt_snapshot_as_of(fetched_at, now_ist: datetime | None = None) -> str:
    """IST stamp of a GEX/chain snapshot, always with the calendar date.

    Naive datetimes are treated as UTC (load_dashboard writes timezone.utc). That is
    what produced a false '02:45:02 IST' tape clock from 2026-10-02 21:15 UTC.
    A same-day clock with no date is how a prior print looks current.
    """
    del now_ist
    if not fetched_at:
        return ""
    dt = fetched_at
    if isinstance(dt, str):
        raw = dt.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return ""
    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).strftime("%d-%m-%Y %H:%M:%S IST")


def _is_pre_bell_ephemeral(
    now_ist: datetime | None = None,
    sess_phase: str | None = None,
    pm_st: dict | None = None,
) -> bool:
    """True in the pre-open / early-open window for today's session clock.

    Regular weekdays: 08:45–09:22 IST. Muhurat (any calendar day, incl. weekend):
    15 minutes before pre-open through open+7 — same span as the pre-market poller.
    """
    now_ist = now_ist or _get_ist_now()
    from data.session_calendar import clock_for, is_muhurat_session

    now_m = now_ist.hour * 60 + now_ist.minute
    if is_muhurat_session(now_ist.date()):
        clock = clock_for(now_ist.date())
        start = max(0, clock.preopen_min - 15)
        end = clock.open_min + 7
        return start <= now_m <= end
    if now_ist.weekday() >= 5:
        return False
    # Clock-only: 08:45–09:22 IST. Do not require PRE_MARKET phase — at 09:15
    # the session is already REGULAR_SESSION and the card must still drop at 09:22.
    return 8 * 60 + 45 <= now_m <= 9 * 60 + 22


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None:
            return default
        return float(val)
    except (ValueError, TypeError):
        return default


def _fmt_gex(val: float) -> str:
    """Compact dealer-GEX for KPI display (avoids 14-digit noise)."""
    a = abs(float(val))
    sign = "-" if val < 0 else ""
    if a >= 1e12:
        return f"{sign}{a / 1e12:.2f}T"
    if a >= 1e9:
        return f"{sign}{a / 1e9:.2f}B"
    if a >= 1e6:
        return f"{sign}{a / 1e6:.2f}M"
    return f"{val:,.0f}"


def _same_strike(a: float, b: float, step: float) -> bool:
    return abs(float(a) - float(b)) <= max(0.51, float(step) * 0.01)


def _strike_balance_gex(call_gex: float, put_gex: float) -> float:
    """Call-gamma magnitude minus put-gamma magnitude at one strike.

    Both legs are stored negative (short_call_short_put). So the balance is
    ``-call_gex + put_gex``. Positive = call-heavy, negative = put-heavy.
    Summed over the chain this is the KPI writer imbalance.
    """
    return -float(call_gex) + float(put_gex)


def _standing_oi(dash, spot: float, band_pts: float) -> dict:
    """Put-OI and call-OI centres of mass near spot. Missing OI stays missing."""
    from app.oi_footprint import oi_weighted_levels

    empty = {
        "available": False,
        "note": "No per-strike open interest on this snapshot.",
        "put_centre": None,
        "call_centre": None,
        "put_top": None,
        "call_top": None,
        "band_pts": band_pts,
    }
    rows: list[dict] = []
    oi_strikes = getattr(dash, "oi_strikes", None) or []
    for row in oi_strikes:
        if row.get("strike") is None:
            continue
        rows.append({
            "strike": row.get("strike"),
            "call_oi": row.get("call_oi") or 0.0,
            "put_oi": row.get("put_oi") or 0.0,
        })
    if not rows:
        contracts = getattr(dash, "contracts", None)
        if contracts is not None and hasattr(contracts, "empty") and not contracts.empty:
            acc: dict[float, dict] = {}
            for _, crow in contracts.iterrows():
                k = float(crow["strike"])
                cell = acc.setdefault(k, {"strike": k, "call_oi": 0.0, "put_oi": 0.0})
                right = str(crow["type"]).upper()
                oi = float(crow.get("oi") or 0.0)
                if right in ("C", "CE"):
                    cell["call_oi"] += oi
                elif right in ("P", "PE"):
                    cell["put_oi"] += oi
            rows = list(acc.values())
    lv = oi_weighted_levels(rows, spot=float(spot), band_pts=float(band_pts)) if rows else None
    if not lv or (lv.get("support_w") is None and lv.get("resistance_w") is None):
        return empty

    def _r(v):
        return round(float(v), 1) if v is not None else None

    return {
        "available": True,
        "note": (
            f"Standing open interest within ±{float(band_pts):,.0f} pts of spot. "
            "A concentration, not a floor or a ceiling."
        ),
        "put_centre": _r(lv.get("support_w")),
        "call_centre": _r(lv.get("resistance_w")),
        "put_top": _r(lv.get("support_top")),
        "call_top": _r(lv.get("resistance_top")),
        "band_pts": band_pts,
    }


def _concentration_structures(dash, idx, bias_score=None, sentinel_signals=None, blast=None) -> dict:
    """Illustrative structure from the absolute-GEX bucket. The call−put sign is not an input."""
    from app.intraday_features import structure_vol_regime
    from structures.suggest import suggest_structures

    labels = {
        "calm": "High concentration",
        "wild": "Low concentration",
        "mid": "Middle concentration — wait",
    }
    tag = "mid"
    cands = []
    is_expiry = False
    try:
        tag = structure_vol_regime(dash)
        step = int(idx.strike_step)
        expiries = list(getattr(dash, "expiries", None) or [])
        nearest = expiries[0] if expiries else None
        today = _get_ist_now().date()
        is_expiry = bool(nearest == today) or bool((blast or {}).get("is_expiry"))
        blast_payload = blast
        if blast_payload is None:
            try:
                from app.gammablast import evaluate_dashboard_gamma_blast
                sym = str(getattr(dash, "symbol", None) or getattr(idx, "symbol", "NIFTY"))
                blast_payload = evaluate_dashboard_gamma_blast(dash, sym)
                is_expiry = is_expiry or bool((blast_payload or {}).get("is_expiry"))
            except Exception:
                blast_payload = None
        # Attach live premiums so Calm short-strangle can price credit / BEs.
        levels = dash.levels
        try:
            setattr(levels, "_oi_strikes", getattr(dash, "oi_strikes", None) or [])
        except Exception:
            pass
        cands = suggest_structures(
            levels,
            tag,
            lot_size=int(idx.lot_size),
            spread_width=step * 2,
            strike_step=step,
            nearest_expiry=nearest,
            is_expiry_day=is_expiry,
            bias_score=bias_score,
            sentinel_signals=sentinel_signals,
            blast=blast_payload,
        )
    except Exception as exc:
        log.warning("structure suggestion: %s", exc)
        tag = "mid"
    view = getattr(dash, "view", None)
    playbook = ""
    if view is not None:
        playbook = str(getattr(view, "headline", "") or getattr(view, "mode_plain", "") or "")
    out = []
    for c in cands:
        legs_out = []
        for leg in (c.legs or []):
            if len(leg) < 3:
                continue
            a, t, k = leg[0], leg[1], leg[2]
            entry = {"action": a, "right": "CE" if t == "C" else "PE", "strike": int(k)}
            if len(leg) >= 4 and leg[3]:
                entry["expiry"] = leg[3]
            legs_out.append(entry)
        item = {
            "name": c.name,
            "legs": legs_out,
            "rationale": c.rationale,
            "risk_note": c.risk_note,
            "exit_by": c.exit_by,
            "expiry_note": c.expiry_note or "",
        }
        if getattr(c, "pricing", None):
            item["pricing"] = dict(c.pricing)
        out.append(item)
    if not out:
        out = [{
            "name": "No trade — wait",
            "legs": [],
            "rationale": "Concentration gauge unavailable. Wait.",
            "risk_note": "—",
            "exit_by": "",
            "expiry_note": "",
        }]
    news_override = None
    try:
        news = getattr(dash, "news", None) or {}
        impact = news.get("impact")
        if impact is not None and float(impact) >= 5:
            news_override = {
                "impact": float(impact),
                "top": str(news.get("top") or ""),
                "banner": (
                    f"News impact {float(impact):.0f}: prioritize headlines over GEX / structure. "
                    f"{str(news.get('top') or '')}".strip()
                ),
            }
    except (TypeError, ValueError):
        news_override = None
    return {
        "bucket": tag if tag in labels else "mid",
        "bucket_label": labels.get(tag, labels["mid"]),
        "playbook": playbook,
        "candidates": out,
        "is_expiry": bool(is_expiry),
        "news_override": news_override,
    }


def _resolve_expiry_scope(symbol: str, window: str):
    idx = config.get_index(symbol)
    today_ist = _get_ist_now().date()
    if window == "current_week":
        exp = next_weekly_expiry(today_ist, idx.exchange) if idx.has_weekly else next_monthly_expiry(today_ist, idx.exchange)
        desc = "Single Expiry Isolated GEX"
    elif window == "next_week":
        exp = second_weekly_expiry(today_ist, idx.exchange) if idx.has_weekly else second_monthly_expiry(today_ist, idx.exchange)
        desc = "Single Expiry Isolated GEX"
    elif window in ("weekly", "0dte"):
        exp = next_weekly_expiry(today_ist, idx.exchange) if idx.has_weekly else next_monthly_expiry(today_ist, idx.exchange)
        desc = "Weekly Window Aggregation"
    else:
        exp = next_monthly_expiry(today_ist, idx.exchange)
        desc = "Multi-Expiry Composite GEX"

    dte = max((exp - today_ist).days, 0)
    dte_badge = f"{dte} Days" if dte > 0 else "0DTE Today"
    return exp, dte, dte_badge, desc


_DASH_MEM_CACHE: Dict[tuple, tuple] = {}
_DASH_MEM_CACHE_LOCK = threading.RLock()


def _drop_dash_cache(symbol: str) -> None:
    """Drop off-market dashboard copies so the next read uses the synced book."""
    sym = (symbol or "").upper()
    with _DASH_MEM_CACHE_LOCK:
        for key in [k for k in _DASH_MEM_CACHE if isinstance(k, tuple) and k and k[0] == sym]:
            _DASH_MEM_CACHE.pop(key, None)


def _push_sentinel_gex(symbol: str) -> None:
    """Keep OrderFlow MarketContext on the just-published walls/flip/magnet."""
    try:
        from sentinel.feed.live import push_gex_from_published_book
        push_gex_from_published_book(symbol)
    except Exception:
        log.debug("sentinel GEX push failed for %s", symbol, exc_info=True)


_CHAIN_INTERVAL_S = 30
_CHAIN_LEAD_S = 10.0
_WS_LIVE_SLEEP_S = 0.25
_WS_HEARTBEAT_S = 1.0
_REC_BATCH: Dict[tuple, Any] = {}
_REC_BATCH_MTIME: Dict[tuple, float] = {}
_REC_BATCH_CHECK_AT: Dict[tuple, float] = {}
_REC_LOCK = __import__("threading").RLock()
_REC_THREAD = None
_CHAIN_ARM_THREAD = None
_COMMENTARY_LOCKS: dict[str, __import__("threading").Lock] = {}
_COMMENTARY_LOCK = None


def _norm_window_key(window: str | None) -> str:
    w = (window or "current_week").strip()
    if not w or w.lower() == "weekly":
        return "current_week"
    return w


def _refresh_external_rec_batch(
    symbol: str, window: str | None = None, *, force_check: bool = False,
):
    """Align in-process ``_REC_BATCH`` with ingest's ``latest_rec_*.pkl`` on EXTERNAL serve.

    Without mtime invalidation, EXTERNAL serve latched the first disk pickle on
    boot and served frozen Trade Ideas / GO packages for the rest of the day.
    """
    sym = (symbol or "").upper().strip()
    norm_win = _norm_window_key(window)
    key = (sym, norm_win)
    now_t = time.monotonic()
    with _REC_LOCK:
        mem = _REC_BATCH.get(key)
        last_chk = _REC_BATCH_CHECK_AT.get(key, 0.0)
        known_mtime = _REC_BATCH_MTIME.get(key)
    if not force_check and mem is not None and (now_t - last_chk) < 2.0:
        return mem

    try:
        from app.latest_rec import read_latest_rec, rec_mtime
        disk_mtime = rec_mtime(sym)
    except Exception as exc:
        log.debug("latest_rec mtime %s: %s", sym, exc)
        return mem

    if disk_mtime is None:
        with _REC_LOCK:
            _REC_BATCH.pop(key, None)
            _REC_BATCH_MTIME.pop(key, None)
            _REC_BATCH_CHECK_AT[key] = now_t
        return None

    # Re-validate age at least every 15s even if mtime is unchanged so expired
    # (>DEFAULT_MAX_AGE_S) batches clear cleanly instead of lingering forever.
    needs_reload = (
        mem is None
        or known_mtime != disk_mtime
        or force_check
        or (now_t - last_chk) >= 15.0
    )
    if not needs_reload:
        with _REC_LOCK:
            _REC_BATCH_CHECK_AT[key] = now_t
        return mem

    try:
        from app.latest_rec import read_latest_rec
        disk = read_latest_rec(sym, window=norm_win)
    except Exception as exc:
        log.debug("latest_rec read %s: %s", sym, exc)
        disk = None

    with _REC_LOCK:
        _REC_BATCH_CHECK_AT[key] = now_t
        if disk is None:
            _REC_BATCH.pop(key, None)
            _REC_BATCH_MTIME.pop(key, None)
            return None
        _REC_BATCH[key] = disk
        _REC_BATCH_MTIME[key] = disk_mtime
        return disk


def _latest_rec_batch(symbol: str, window: str):
    """In-process latch, else shared ``latest_rec_*.pkl`` written by ingest.

    EXTERNAL serve never runs ``rec.publisher``; it refreshes whenever ingest's
    pickle mtime advances and drops expired batches.
    """
    if os.environ.get("COCKPIT_INGEST_EXTERNAL", "").strip() == "1":
        return _refresh_external_rec_batch(symbol, window)

    norm_win = _norm_window_key(window)
    key = ((symbol or "").upper().strip(), norm_win)
    with _REC_LOCK:
        mem = _REC_BATCH.get(key)
        if mem is None and window and window != norm_win:
            mem = _REC_BATCH.get(((symbol or "").upper().strip(), window))
    if mem is not None:
        return mem
    try:
        from app.latest_rec import read_latest_rec
        disk = read_latest_rec(symbol, window=norm_win)
    except Exception as exc:
        log.debug("latest_rec read %s: %s", symbol, exc)
        return None
    if disk is None:
        return None
    with _REC_LOCK:
        # Do not clobber a concurrent in-process publish.
        if key not in _REC_BATCH:
            _REC_BATCH[key] = disk
        return _REC_BATCH.get(key)


def _iter_cached_ideas(batch) -> list:
    ideas = []
    for attr in (
        "ce_recommendations",
        "pe_recommendations",
        "higher_ce_recommendations",
        "higher_pe_recommendations",
        "lower_ce_recommendations",
        "lower_pe_recommendations",
        "tactical_ce_recommendations",
        "tactical_pe_recommendations",
        "bookmarked_recommendations",
    ):
        ideas.extend(list(getattr(batch, attr, None) or []))
    return ideas


def _load_rec_sentinel_context(sym: str) -> tuple:
    """Sentinel bar + signals for Trade Ideas (VWAP/σ gate).

    12-Nov blackout: publisher called generate_trade_recommendations without
    latest_bar → permanent ``Missing session VWAP`` refuse. Always load bars
    here; empty tuple means refuse loud, never invent a VWAP envelope.

    14-Dec: FUT tape can be dark while cash 1m IDX_I bars still carry VWAP
    (scrape/entitlement / late futures map). Prefer FUT; fall back to cash
    instrument id (``NIFTY``, not ``NIFTY-FUT``). Never invent VWAP.
    """
    latest_bar = None
    sentinel_bars = None
    sentinel_sigs = None
    try:
        import config as _cfg
        sym_u = _cfg.index_key(sym)
        fut_id = f"{sym_u}-FUT"
        cash_id = sym_u
        sentinel_bars = list_recent_bars(
            fut_id, timeframe="1m", limit=60, session_only=True, _auto_populate=False,
        )
        if sentinel_bars:
            latest_bar = sentinel_bars[-1]
        else:
            cash_bars = list_recent_bars(
                cash_id, timeframe="1m", limit=60, session_only=True, _auto_populate=False,
            )
            if cash_bars:
                sentinel_bars = cash_bars
                latest_bar = cash_bars[-1]
        sentinel_sigs = list_recent_signals(fut_id, limit=12)
        if not sentinel_sigs and cash_id != fut_id:
            sentinel_sigs = list_recent_signals(cash_id, limit=12)
    except Exception as exc:
        log.warning("rec publisher Sentinel context %s: %s", sym, exc)
    return latest_bar, sentinel_bars, sentinel_sigs


def _rec_publisher_loop() -> None:
    """Generate ideas, reprice them, and close the book off the event loop.

    Generation stays on a 20s cadence. Premium refresh is once a second so the
    telemetry tick can read a finished quote instead of running Black-Scholes.
    """
    last_gen = 0.0
    last_life = 0.0
    while True:
        try:
            if not config.is_market_open():
                time.sleep(30.0)
                continue
            from app.live_fetcher import latest as chain_latest
            from app.spot_ticker import latest_quote
            active_win = _norm_window_key(_ACTIVE_STATE.get("window") or "current_week")
            refresh_wins = _rec_windows_to_refresh(active_win)
            now = time.time()
            do_gen = (now - last_gen) >= 20.0
            ran_life = False
            for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
                for win in refresh_wins:
                    # Rec loops every index; arm ingest even if UI never selected BN.
                    _ensure_chain_ingest(sym, win)
                    raw = (chain_latest(sym, win) or {}).get("data")
                    # Clone before commentary/bias/generate — never mutate the published store.
                    dash = _clone_dash_for_read(raw) if raw is not None else None
                    quote = latest_quote(sym) or {}
                    quote_spot = float(quote.get("spot") or 0.0)
                    levels = getattr(dash, "levels", None) if dash is not None else None
                    chain_spot = float(getattr(levels, "spot", 0.0) or 0.0) if levels is not None else 0.0
                    spot = quote_spot if quote_spot > 0 else chain_spot
                    withhold = levels is not None and config.withhold_placeholder_ideas(sym, chain_spot, quote_spot)
                    gen_this = do_gen and win == active_win
                    if withhold:
                        with _REC_LOCK:
                            _REC_BATCH.pop((sym, win), None)
                        if gen_this:
                            try:
                                from app.latest_rec import clear_latest_rec
                                clear_latest_rec(sym)
                            except Exception:
                                pass
                            event(
                                "rec.withheld",
                                workflow="rec.generate",
                                symbol=sym,
                                chain_spot=chain_spot,
                                quote_spot=quote_spot,
                                reason="placeholder chain",
                            )
                    elif gen_this and levels is not None:
                        _kick_commentary_eval(sym, dash)
                        bias = _compute_active_directional_bias(dash, sym)
                        # Harden requires live session VWAP/sigma from Sentinel bars —
                        # without this the publisher refused every cycle on 2026-11-12.
                        latest_bar, sentinel_bars, sentinel_sigs = _load_rec_sentinel_context(sym)
                        try:
                            from app.hard_gates import require_context
                            missing_ctx = require_context(
                                "ideas_session_vwap",
                                {
                                    "latest_bar": latest_bar,
                                    "sentinel_bars": sentinel_bars or [],
                                },
                            )
                            if missing_ctx:
                                event(
                                    "rec.gate_context_missing",
                                    workflow="rec.generate",
                                    symbol=sym,
                                    missing=",".join(missing_ctx),
                                    reason="ideas_session_vwap",
                                )
                        except Exception:
                            pass
                        batch = generate_trade_recommendations(
                            dash,
                            bias_result=bias,
                            latest_bar=latest_bar,
                            sentinel_bars=sentinel_bars,
                            sentinel_signals=sentinel_sigs,
                            # Ideas are built on the chain print; the live quote is the check.
                            spot_gap=config.spot_gap_check(sym, chain_spot, quote_spot),
                        )
                        batch_spot = float(getattr(batch, "spot", 0.0) or 0.0)
                        n_ideas = len(_iter_cached_ideas(batch))
                        with _REC_LOCK:
                            # Always publish: empty refuse clears stale scored cards and
                            # surfaces executive_summary to the UI (never leave yesterday's ideas).
                            _REC_BATCH[(sym, win)] = batch
                        try:
                            from app.latest_rec import write_latest_rec
                            write_latest_rec(sym, batch, window=win)
                        except Exception as exc:
                            log.warning("latest_rec persist %s: %s", sym, exc)
                        if batch_spot <= 0 or n_ideas == 0:
                            reason = str(getattr(batch, "executive_summary", "") or "no ideas")
                            log.warning("rec.refused %s: %s", sym, reason)
                            event(
                                "rec.refused",
                                workflow="rec.generate",
                                symbol=sym,
                                reason=reason[:200],
                                count=0,
                            )
                        event(
                            "rec.generated",
                            workflow="rec.generate",
                            symbol=sym,
                            count=n_ideas,
                        )
                    if spot > 0 and _latest_rec_batch(sym, win) is not None:
                        _refresh_cached_rec_quotes(sym, spot, window=win)
                    if spot > 0 and win == active_win and (now - last_life) >= 5.0:
                        _run_recommendation_lifecycle(sym, spot)
                        ran_life = True
                        held = _latest_rec_batch(sym, win)
                        event(
                            "rec.lifecycle",
                            workflow="rec.lifecycle",
                            symbol=sym,
                            count=len(_iter_cached_ideas(held)) if held is not None else 0,
                        )
            if do_gen:
                last_gen = now
            if ran_life:
                last_life = now
            time.sleep(1.0)
        except Exception as exc:
            log.warning("rec publisher: %s", exc)
            time.sleep(10.0)


def _rec_windows_to_refresh(active_win: str) -> list[str]:
    """Windows the publisher must keep fresh for HTTP/WS subscribers."""
    wins = {_norm_window_key(active_win or "current_week"), "current_week"}
    with _REC_LOCK:
        for key in list(_REC_BATCH.keys()):
            if isinstance(key, tuple) and len(key) >= 2 and key[1]:
                wins.add(_norm_window_key(str(key[1])))
    return sorted(wins)


def _refresh_cached_rec_quotes(sym: str, spot: float, window: Optional[str] = None) -> None:
    """Reprice the cached batch. Runs on the publisher thread, not the event loop.

    Holds ``_REC_LOCK`` for the whole reprice so HTTP serializers never observe
    half-updated idea premiums / targets.
    """
    win = _norm_window_key(window or _ACTIVE_STATE.get("window") or "current_week")
    batch = _latest_rec_batch(sym, win)
    if batch is None:
        return
    now = time.time()
    seen = set()
    with _REC_LOCK:
        for idea in _iter_cached_ideas(batch):
            rid = getattr(idea, "rec_id", "") or ""
            if not rid or rid in seen:
                continue
            seen.add(rid)
            last = float(getattr(idea, "_mtm_reprice_at", 0.0) or 0.0)
            do_reprice = (now - last) >= 1.0
            try:
                refresh_trade_idea_live_mtm(idea, sym, float(spot or 0.0), reprice_targets=do_reprice)
                if do_reprice:
                    idea._mtm_reprice_at = now
            except Exception:
                continue


def _run_recommendation_lifecycle(sym: str, spot: float) -> None:
    """Close today's ACTIVE rows from spot and a real option premium."""
    batch = _latest_rec_batch(sym, _ACTIVE_STATE.get("window") or "current_week")
    ltp_map: dict[str, float] = {}
    if batch is not None:
        with _REC_LOCK:
            for idea in _iter_cached_ideas(batch):
                if not getattr(idea, "is_ws_live", False):
                    continue
                try:
                    ltp = float(getattr(idea, "current_ltp", 0.0) or 0.0)
                except (TypeError, ValueError):
                    continue
                if ltp <= 0:
                    continue
                opt = str(getattr(idea, "option_symbol", "") or "")
                if opt:
                    ltp_map[opt] = ltp
                ltp_map[f"{float(idea.strike)}_{idea.side}"] = ltp
    try:
        evaluate_recommendation_lifecycle(sym, float(spot), ltp_map)
    except Exception as exc:
        log.warning("recommendation lifecycle %s: %s", sym, exc)


def _live_rec_quotes(sym: str, spot: float, window: Optional[str] = None) -> list:
    """Read precomputed option quotes. The tick loop does not reprice.

    Looks up the latched batch and serializes under one ``_REC_LOCK`` hold so a
    concurrent withhold/clear cannot hand WS a detached stale batch, and so
    publisher reprice cannot tear MTM fields mid-read.
    """
    del spot  # refresh happens on the publisher thread; the tick only reads
    win = _norm_window_key(window or _ACTIVE_STATE.get("window") or "current_week")
    key = ((sym or "").upper().strip(), win)
    out: list = []
    seen: set = set()

    def _serialize_batch(batch) -> None:
        for idea in _iter_cached_ideas(batch):
            rid = getattr(idea, "rec_id", "") or ""
            if not rid or rid in seen:
                continue
            seen.add(rid)
            out.append({
                "rec_id": rid,
                "ltp": round(float(idea.current_ltp or 0.0), 1),
                "target_1": round(float(idea.target_1 or 0.0), 1),
                "target_2": round(float(idea.target_2 or 0.0), 1),
                "stop_loss": round(float(idea.stop_loss or 0.0), 1),
                "pnl_pts": round(float(getattr(idea, "live_pnl_pts", 0.0) or 0.0), 1),
                "pnl_pct": round(float(getattr(idea, "live_pnl_pct", 0.0) or 0.0), 1),
                "is_ws_live": bool(getattr(idea, "is_ws_live", False)),
                "p_touch_target_1": round(float(getattr(idea, "p_touch_target_1", 0.0) or 0.0), 3),
                "p_touch_sl": round(float(getattr(idea, "p_touch_sl", 0.0) or 0.0), 3),
                "net_ev_pts": round(float(getattr(idea, "net_ev_pts", 0.0) or 0.0), 1),
                "risk_reward_ratio": str(getattr(idea, "risk_reward_ratio", "") or ""),
            })

    with _REC_LOCK:
        batch = _REC_BATCH.get(key)
        if batch is not None:
            _serialize_batch(batch)
            return out

    # Cold path (disk / external): latch, then re-read under lock so a concurrent
    # clear wins over a detached object.
    _latest_rec_batch(sym, win)
    with _REC_LOCK:
        batch = _REC_BATCH.get(key)
        if batch is None:
            return []
        _serialize_batch(batch)
    return out


def _commentary_lock(sym: str):
    """One commentary pass per index. Nifty's poll must not skip Bank Nifty."""
    import threading
    if "_COMMENTARY_LOCK" in globals() and isinstance(_COMMENTARY_LOCK, type(threading.Lock())):
        # Allow test monkeypatching of _COMMENTARY_LOCK
        return _COMMENTARY_LOCK
    key = (sym or "").upper()
    lock = _COMMENTARY_LOCKS.get(key)
    if lock is None:
        lock = _COMMENTARY_LOCKS.setdefault(key, threading.Lock())
    return lock


def _kick_commentary_eval(sym: str, dash) -> None:
    """One commentary pass per index. A poll that arrives mid-eval is skipped."""
    import threading
    lock = _commentary_lock(sym)
    if not lock.acquire(blocking=False):
        return

    def _run() -> None:
        try:
            from commentary.engine import get_session_commentary_engine
            engine = get_session_commentary_engine(sym)
            engine.evaluate_live(sym, dash)
            event("commentary.evaluated", workflow="commentary", symbol=sym)
        except Exception as exc:
            event(
                "commentary.failed",
                level="WARNING",
                ok=False,
                workflow="commentary",
                symbol=sym,
                error=str(exc),
            )
        finally:
            lock.release()

    worker = threading.Thread(target=_run, name="commentary-eval", daemon=True)
    try:
        worker.start()
    except Exception:
        lock.release()
        raise


def _ensure_rec_publisher() -> None:
    """Arm Ideas publisher. EXTERNAL serve must not — ingest owns the latch file."""
    global _REC_THREAD
    if os.environ.get("COCKPIT_INGEST_EXTERNAL", "").strip() == "1":
        return
    import threading
    t = _REC_THREAD
    if t is not None and t.is_alive():
        return
    t = threading.Thread(target=_rec_publisher_loop, name="rec-publisher", daemon=True)
    _REC_THREAD = t
    t.start()


def _chain_lanes_should_run(now: datetime | None = None) -> bool:
    """True from NSE pre-market discovery (09:07) through FNO close.

    Regular ``is_market_open`` starts at 09:15. Starting chain ingest at 09:07
    pre-warms spot/GEX so the first cockpit poll after the open is not a 503.
    """
    return config.is_chain_ingest_open(now)


def _ensure_all_chain_ingest(window: Optional[str] = None) -> None:
    """Arm NIFTY / BANKNIFTY / SENSEX for the active expiry window."""
    win = window or _ACTIVE_STATE.get("window") or "current_week"
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        _ensure_chain_ingest(sym, win)


def _chain_arm_loop() -> None:
    """Re-arm all three chains while discovery→close is open.

    Recovers dead threads after watchdog execv and keeps BANKNIFTY alive when
    the UI never selects it. Off-hours it sleeps; threads already idle in
    ``live_fetcher``.
    """
    while True:
        try:
            if _chain_lanes_should_run():
                _ensure_all_chain_ingest()
        except Exception:
            log.warning("chain.arm failed", exc_info=True)
        time.sleep(30.0)


def _ensure_chain_armer() -> None:
    global _CHAIN_ARM_THREAD
    t = _CHAIN_ARM_THREAD
    if t is not None and t.is_alive():
        return
    t = threading.Thread(target=_chain_arm_loop, name="chain-arm", daemon=True)
    _CHAIN_ARM_THREAD = t
    t.start()


def _ensure_chain_ingest(symbol: str, window: Optional[str] = None) -> None:
    """Wake/start the single background chain fetcher. Never pulls Dhan on this thread.

    EXTERNAL serve must not start chain threads — ingest owns publish; dual writers
    violate process-isolation-design.md.
    """
    if os.environ.get("COCKPIT_INGEST_EXTERNAL", "").strip() == "1":
        return
    from app.live_fetcher import ensure, ensure_term
    ensure(symbol, False, None, _CHAIN_INTERVAL_S, _CHAIN_LEAD_S, window=window)
    if (window or "current_week") in ("0dte", "current_week"):
        # Staggered at 300s (100s apart per index via chain_fetch_phase_offset_s) with hi=False
        # so term pulls yield to the 8s blast lane and 60s primary chain on the shared rate gate.
        ensure_term(symbol, False, None, 300, _CHAIN_LEAD_S, window="0dte_to_next_monthly")


def _unpickle_snap_file(snap_path: Path):
    import pickle
    if not snap_path.exists():
        return None
    try:
        with open(snap_path, "rb") as f:
            snap_wrapper = pickle.load(f)
        if isinstance(snap_wrapper, dict) and "data" in snap_wrapper:
            return snap_wrapper["data"]
        if isinstance(snap_wrapper, DashboardData):
            return snap_wrapper
    except Exception as e:
        log.warning("Could not load %s: %s", snap_path, e)
    return None


def _unpickle_latest_snap(sym: str, journal: Path | None = None):
    base = journal if journal is not None else JOURNAL_DIR
    return _unpickle_snap_file(base / f"latest_snap_{sym}.pkl")


def _load_term_dashboard(sym: str, fallback_dash: Optional[DashboardData] = None) -> Optional[DashboardData]:
    """Return a multi-expiry DashboardData for Strike × Expiry when available."""
    if fallback_dash is not None and len(getattr(fallback_dash, "expiries", None) or []) > 1:
        return fallback_dash
    if config.is_market_open():
        from app import live_fetcher
        pub = live_fetcher.latest(sym, "0dte_to_next_monthly")
        if pub and pub.get("data") is not None and len(getattr(pub["data"], "expiries", None) or []) > 1:
            term_dash = _clone_dash_for_read(pub["data"])
            return _overlay_live_spot(_refresh_book_view(term_dash), sym)
    from data.market_snapshot import resolve_offmarket_snapshot
    off_snap = resolve_offmarket_snapshot(sym)
    candidates = [JOURNAL_DIR / f"latest_term_snap_{sym}.pkl"]
    if off_snap and off_snap.get("adopted_from") == "sibling" and off_snap.get("journal"):
        candidates.append(Path(off_snap["journal"]) / f"latest_term_snap_{sym}.pkl")
    for p in candidates:
        term_dash = _unpickle_snap_file(p)
        if term_dash is not None and len(getattr(term_dash, "expiries", None) or []) > 1:
            term_dash = _refresh_book_view(_clone_dash_for_read(term_dash))
            if config.is_spot_ingest_open():
                term_dash = _overlay_live_spot(term_dash, sym)
            return term_dash
    return fallback_dash


def _from_lkgs(sym: str, reason: str):
    try:
        from resilience.lkgs import get_lkgs_manager
        deg_data, _, _, _ = get_lkgs_manager().get_degraded_snapshot(sym, reason=reason)
        return deg_data
    except Exception:
        return None


def _note_stale_session(dash, db_snap: dict) -> None:
    """Say so when the book on screen is not the last completed session."""
    if not db_snap.get("stale_session"):
        return
    expected = db_snap.get("expected_session")
    fetched = getattr(dash, "fetched_at", None)
    if expected and fetched is not None and hasattr(fetched, "astimezone"):
        from data.market_snapshot import _IST
        if fetched.astimezone(_IST).date().isoformat() == expected:
            return
    from data.market_snapshot import format_ist_stamp, session_date_label
    stamp = format_ist_stamp(db_snap.get("as_of")) or "has no timestamp"
    dash.source_note = (
        f"Snapshot {stamp} is before the last session "
        f"{session_date_label(expected) or expected}. This is not that close."
    )


def _overlay_sqlite_kpis(dash, sym: str):
    if dash is None:
        return dash
    try:
        import config
        from data.market_snapshot import (
            get_snapshot,
            resolve_offmarket_snapshot,
            snapshot_is_older_than,
        )
        if config.is_market_open():
            db_snap = get_snapshot(sym)
        else:
            db_snap = resolve_offmarket_snapshot(sym)
        if not db_snap or not db_snap.get("spot"):
            return dash
        dash.snapshot_as_of = db_snap.get("as_of")
        if snapshot_is_older_than(db_snap, getattr(dash, "fetched_at", None)):
            from data.market_snapshot import as_of_datetime
            snap_dt = as_of_datetime(db_snap.get("as_of"))
            book_dt = getattr(dash, "fetched_at", None)
            lag_s = None
            if snap_dt is not None and book_dt is not None:
                if book_dt.tzinfo is None:
                    from data.market_snapshot import _IST
                    book_dt = book_dt.replace(tzinfo=_IST)
                lag_s = (book_dt.astimezone(snap_dt.tzinfo) - snap_dt).total_seconds()
            log.warning(
                "%s snapshot %s is older than the loaded book (%s); keeping the book",
                sym, db_snap.get("as_of"), getattr(dash, "fetched_at", None),
            )
            # Sub-minute lag is normal while SQLite KPI rows trail a fresh chain
            # publish; only journal material staleness (audit noise on 11 Nov).
            if lag_s is None or lag_s >= 60.0:
                event(
                    "book.stale",
                    level="WARNING",
                    ok=False,
                    workflow=f"book.{sym}",
                    symbol=sym,
                    snapshot_as_of=str(db_snap.get("as_of")),
                    book_fetched=str(getattr(dash, "fetched_at", None)),
                    lag_s=round(float(lag_s), 1) if lag_s is not None else None,
                )
            _note_stale_session(dash, db_snap)
            return dash
        # A quote row and a chain are different books. Copying the newer
        # quote onto the chain's walls, or a leftover flip onto levels.flip,
        # is how the close stops being one snapshot. The book stays the chain.
        _note_stale_session(dash, db_snap)
    except Exception as e:
        log.debug("Snapshot reconciliation note: %s", e)
    return dash


def _ingest_snapshot_quote_fresh(snap: dict | None, *, max_age_s: float = 45.0) -> bool:
    """True when EXTERNAL serve can treat the ingest SQLite LTP as a live quote.

    Dual-process prod: serve has no in-memory WS store. Ingest persists WS ticks
    to session_snapshots (source ``ws-tick``). A fresh row is the live quote path,
    not a stale sealed close — so the UI must not paint it as ``held``.
    """
    if not snap:
        return False
    src = str(snap.get("source") or "").lower()
    if src.startswith("ws"):
        return True
    try:
        from data.market_snapshot import as_of_datetime
        from datetime import datetime as _dt
    except Exception:
        return False
    for key in ("updated_at", "as_of"):
        stamp = as_of_datetime(snap.get(key))
        if stamp is None:
            continue
        try:
            age = (_dt.now(stamp.tzinfo) - stamp).total_seconds()
        except Exception:
            continue
        if age == age and 0.0 <= float(age) <= float(max_age_s):
            return True
    return False


def _overlay_live_spot(dash, sym: str):
    """Stamp live index/futures prints onto a published GEX snapshot. No network.

    Preserves ``chain_spot`` (book geometry) before overwriting ``levels.spot`` with
    the quote-lane LTP. Quote and chain are different books; walls stay on the chain.
    """
    if dash is None or getattr(dash, "levels", None) is None:
        return dash
    book_px = float(getattr(dash.levels, "spot", 0) or 0)
    if getattr(dash, "chain_spot", None) is None and book_px > 0:
        dash = copy.copy(dash)
        dash.chain_spot = book_px
        if not getattr(dash, "spot_source", None):
            dash.spot_source = "chain"
    try:
        from app.spot_ticker import latest as spot_latest
        ohlc = spot_latest(sym)
        overlay_src = "quote"
    except Exception:
        ohlc = None
        overlay_src = "quote"
    if not ohlc:
        # EXTERNAL serve has an empty in-process store; ingest may have written
        # today's LTP to SQLite during cash pre-open (09:00) or live hours.
        try:
            if config.is_spot_ingest_open() or config.is_market_open():
                from data.market_snapshot import get_snapshot
                snap = get_snapshot(sym) or {}
                snap_ltp = snap.get("spot")
                if snap_ltp is not None and float(snap_ltp) > 0:
                    ohlc = {"ltp": float(snap_ltp)}
                    # Fresh ingest WS persistence is the live quote on EXTERNAL serve.
                    overlay_src = (
                        "quote" if _ingest_snapshot_quote_fresh(snap) else "snapshot"
                    )
        except Exception:
            ohlc = None
    if not ohlc:
        return dash
    ltp = ohlc.get("ltp") or ohlc.get("close")
    if not ltp or float(ltp) <= 0:
        return dash
    dash = copy.copy(dash)
    if getattr(dash, "chain_spot", None) is None and book_px > 0:
        dash.chain_spot = book_px
    dash.levels = copy.copy(dash.levels)
    dash.levels.spot = float(ltp)
    dash.spot_source = overlay_src
    try:
        # Use locked quote helpers — never read spot_ticker._STORE unlocked.
        from app.spot_ticker import latest_quote
        quote = latest_quote(sym) or {}
        fut_px = quote.get("fut_px")
        if fut_px:
            dash.levels.future_price = float(fut_px)
        vix_last = quote.get("vix")
        vix_pct = quote.get("vix_chg")
        if vix_last is None:
            vix = (ohlc.get("vix") or {}) if isinstance(ohlc.get("vix"), dict) else {}
            vix_last = vix.get("last")
            vix_pct = vix.get("pct_change")
        if vix_last is not None and isinstance(getattr(dash, "india_vix", None), dict):
            dash.india_vix = dict(dash.india_vix)
            dash.india_vix["last"] = float(vix_last)
            if vix_pct is not None:
                dash.india_vix["pct_change"] = float(vix_pct)
    except Exception:
        pass
    return dash


def _clone_dash_for_read(dash):
    """Private shallow copy of a published DashboardData for request-local mutation.

    Concurrent tab handlers must never mutate the live_fetcher / mem-cache object
    in place — that tears view/DEX/spot across readers.
    """
    if dash is None:
        return None
    out = copy.copy(dash)
    lv = getattr(out, "levels", None)
    if lv is not None:
        try:
            out.levels = copy.copy(lv)
        except Exception:
            pass
    view = getattr(out, "view", None)
    if view is not None:
        try:
            out.view = copy.copy(view)
        except Exception:
            pass
    return out


def _ensure_dash_dex(dash):
    """Backfill DEX on pre-DEX pickled Levels so the Writer-imbalance subtitle is not stuck at 0."""
    if dash is None or getattr(dash, "levels", None) is None:
        return dash
    try:
        from gex.levels import ensure_dex
        import config as _cfg
        sym = str(getattr(dash, "symbol", None) or "NIFTY")
        lot = int(_cfg.get_index(sym).lot_size)
        dash.levels = ensure_dex(dash.levels, getattr(dash, "contracts", None), lot)
    except Exception as exc:
        log.debug("DEX ensure skipped: %s", exc)
    return dash


def _book_conflict_kpi(view) -> dict:
    """Conflict flags + one line for the regime KPI, from the same view the lanes de-size on.

    Ideas and GO compute ``regime.classify.conflict_flags`` from the same levels, so the
    chip and the de-size agree. A de-size flag, not a direction call.
    """
    book = bool(getattr(view, "conflict", False))
    dex = bool(getattr(view, "dex_conflict", False))
    parts = []
    if book:
        parts.append("book/flip conflict")
    if dex:
        parts.append("GEX/DEX conflict")
    return {
        "conflict": book,
        "dex_conflict": dex,
        "conflict_note": (" + ".join(parts) + " · de-size and wait for confirmation") if parts else "",
    }


def _refresh_book_view(dash, *, cover_known: bool = False, cover_frac=None):
    """Recompute the playbook from levels so a pickled snapshot does not keep the old pin wording.

    Optional blast ``cover_frac`` strengthens the gated hedge-pressure note (observed
    covering), never an unconditional defend claim. Callers must pass a private
    clone (``_clone_dash_for_read``) — never the published store object.
    """
    if dash is None or getattr(dash, "levels", None) is None:
        return dash
    try:
        _ensure_dash_dex(dash)
        from regime.classify import from_levels
        dash.view = from_levels(
            dash.levels, cover_known=bool(cover_known), cover_frac=cover_frac,
        )
    except Exception as exc:
        log.debug("book view refresh skipped: %s", exc)
    return dash


def _load_active_dashboard(symbol: str, window: Optional[str] = None) -> DashboardData:
    """Read the published GEX snapshot. Never calls Dhan on this thread.

    Live hours: background ``live_fetcher`` is the only chain ingest. This function
    reads its in-memory store, then LKGS. It does not unpickle here: unpickling holds
    the GIL and stalls the tick loop. If both miss, it returns None. The synthetic
    demo book (Nifty 24,500) is not a live chain and must not feed commentary or ideas.
    Spot/futures ticks overlay from ``spot_ticker`` (separate WS ingest).

    Off-market: pickle, then the last-good chain. No demo book and no quote overlay.
    """
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper().strip()
    win = window or _ACTIVE_STATE["window"]
    ckey = (sym, win)
    is_open = config.is_market_open()

    if not is_open:
        with _DASH_MEM_CACHE_LOCK:
            cached_entry = _DASH_MEM_CACHE.get(ckey)
        if cached_entry is not None:
            from data.market_snapshot import resolve_offmarket_snapshot
            snap = resolve_offmarket_snapshot(sym)
            cached = cached_entry[1]
            snap_asof = (snap or {}).get("as_of")
            cached_asof = getattr(cached, "snapshot_as_of", None)
            # Prefer a fresher disk pickle over a mem-cache hit keyed only on
            # SQLite as_of (off-hours sync can refresh the week without restamping
            # the session registry — otherwise walls stick on the expired book).
            disk_newer = False
            try:
                from app.latest_snap import read_snap_meta
                meta = read_snap_meta(sym) or {}
                meta_ts = float(meta.get("fetched_at_epoch") or 0.0)
                cached_fetched = getattr(cached, "fetched_at", None)
                if meta_ts > 0 and cached_fetched is not None:
                    if getattr(cached_fetched, "tzinfo", None) is None:
                        cached_ts = cached_fetched.replace(tzinfo=timezone.utc).timestamp()
                    else:
                        cached_ts = cached_fetched.timestamp()
                    disk_newer = meta_ts > cached_ts + 1.0
            except Exception:
                disk_newer = False
            if disk_newer:
                with _DASH_MEM_CACHE_LOCK:
                    _DASH_MEM_CACHE.pop(ckey, None)
            elif (snap_asof and cached_asof == snap_asof) or (snap is None and cached_asof is None):
                # Clone before refresh — never mutate the cached sealed object.
                out = _refresh_book_view(_clone_dash_for_read(cached))
                # Walls stay on the sealed book; header spot may move in cash auction.
                if config.is_spot_ingest_open():
                    out = _overlay_live_spot(out, sym)
                return out

    dash = None
    from_live_store = False

    if is_open:
        from app import live_fetcher
        _ensure_chain_ingest(sym, win)
        pub = live_fetcher.latest(sym, win)
        if pub and pub.get("data") is not None:
            # Clone the published store object before any in-place refresh/overlay.
            dash = _clone_dash_for_read(pub["data"])
            from_live_store = True
        if dash is None:
            dash = _from_lkgs(sym, "Awaiting first live chain publish")
            dash = _clone_dash_for_read(dash)
        # Never unpickle on the live HTTP/WS event loop — that GIL-stalls ticks.
        if dash is not None:
            if not from_live_store:
                dash = _overlay_sqlite_kpis(dash, sym)
            dash = _overlay_live_spot(_refresh_book_view(dash), sym)
            return dash
        log.warning("%s live book unavailable (no published chain, no last-good snapshot)", sym)
        return None

    from data.market_snapshot import resolve_offmarket_snapshot
    off_snap = resolve_offmarket_snapshot(sym)
    journal = None
    if off_snap and off_snap.get("adopted_from") == "sibling" and off_snap.get("journal"):
        journal = Path(off_snap["journal"])
    dash = _unpickle_latest_snap(sym, journal)
    if dash is None and journal is not None:
        dash = _unpickle_latest_snap(sym)
    if dash is None:
        dash = _from_lkgs(sym, "Off-Market Session Snapshot")
    if dash is None:
        log.warning("%s off-market book unavailable (no pickle, no last-good snapshot)", sym)
        return None
    dash = _clone_dash_for_read(dash)
    dash = _overlay_sqlite_kpis(dash, sym)
    dash = _refresh_book_view(dash)
    # Cache a sealed clone — readers always clone again before mutating.
    with _DASH_MEM_CACHE_LOCK:
        _DASH_MEM_CACHE[ckey] = (time.time(), _clone_dash_for_read(dash))
    if config.is_spot_ingest_open():
        dash = _overlay_live_spot(dash, sym)
    return dash


async def _aload_active_dashboard(
    symbol: str, window: Optional[str] = None, timeout: float = 25.0
) -> Optional[DashboardData]:
    """Async wrapper. Runs sync SQLite/pickle/DEX work on a worker thread bounded
    by ``timeout`` so dashboard loads never freeze the asyncio event loop."""
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_load_active_dashboard, symbol, window),
            timeout=max(1.0, float(timeout or 25.0)),
        )
    except Exception as exc:
        log.warning("dashboard read failed for %s: %s", symbol, exc)
        return None


def _dash_or_503(dash: Optional[DashboardData], symbol: str) -> DashboardData:
    """Fail loud when a live/off-market load returned nothing usable."""
    if dash is None or getattr(dash, "levels", None) is None:
        raise HTTPException(status_code=503, detail="Dashboard unavailable")
    return dash


def _extract_active_gamma_flip(dash, sym: str) -> Optional[float]:
    """The chain's GEX zero-crossing. No quote-row stand-in and no second flip field."""
    del sym
    lv = getattr(dash, "levels", None)
    if lv is None:
        return None
    raw = getattr(lv, "flip", None)
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val != val or val <= 0:
        return None
    return val


def _extract_active_dex_flip(dash) -> Optional[float]:
    """DEX inventory zero-crossing from Levels.dex_flip (None if no cross in range)."""
    lv = getattr(dash, "levels", None)
    if lv is None:
        return None
    raw = getattr(lv, "dex_flip", None)
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val != val or val <= 0:
        return None
    return val


def _cluster_ideas_by_strike(ideas: List[TradeIdea]) -> List[StrikeCluster]:
    clusters: Dict[float, List[TradeIdea]] = {}
    for idea in ideas:
        clusters.setdefault(idea.strike, []).append(idea)

    res: List[StrikeCluster] = []
    for strike, group in clusters.items():
        best = max(group, key=lambda x: x.quality_score)
        res.append(
            StrikeCluster(
                symbol=best.symbol,
                side=best.side,
                strike=strike,
                option_symbol=best.option_symbol,
                ideas=group,
            )
        )
    return sorted(res, key=lambda c: c.best_idea.quality_score, reverse=True)


def _serialize_trade_idea(
    idea: TradeIdea,
    spot: float,
    capital: float,
    risk: float,
    lot_size: int,
    *,
    record_lifecycle_events: bool = False,
    is_historical: bool = False,
    preloaded_score_history: Optional[list] = None,
) -> dict:
    if not is_historical:
        try:
            refresh_trade_idea_live_mtm(idea, idea.symbol, float(spot or 0.0), reprice_targets=True)
        except Exception:
            pass
    pos_size = compute_position_size(
        idea,
        account_capital=capital,
        risk_pct=risk,
        lot_size=lot_size,
    )
    curr_ltp = float(idea.current_ltp or 0.0)
    entry_ltp = float(getattr(idea, "initial_ltp", 0.0) or curr_ltp)
    pnl_pts = getattr(idea, "live_pnl_pts", round(curr_ltp - entry_ltp, 1))
    pnl_pct = getattr(idea, "live_pnl_pct", round((pnl_pts / entry_ltp) * 100.0, 1) if entry_ltp > 0 else 0.0)

    # Invalidation buffer & breach status
    if not is_historical and spot > 0:
        if idea.side == "CE":
            inval_buffer = spot - idea.spot_invalidation
            is_active = (spot >= idea.spot_invalidation)
        else:
            inval_buffer = idea.spot_invalidation - spot
            is_active = (spot <= idea.spot_invalidation)
    else:
        inval_buffer = float(getattr(idea, "inval_buffer", 0.0) or 0.0)
        is_active = not getattr(idea, "inval_breached", False)

    inval_breached = not is_active
    st_code = getattr(idea, "latch_state", "") or ("INVALIDATED" if inval_breached else ("ACTIVE" if idea.quality_score >= 65 else "DEGRADED"))

    bm = is_bookmarked(idea.rec_id)

    # Lifecycle target / stop / invalidation checking and event recording (ONLY for live non-historical requests)
    tgt1_pct = round(((idea.target_1 - entry_ltp) / entry_ltp) * 100.0, 1) if entry_ltp > 0 else 0.0
    tgt2_pct = round(((idea.target_2 - entry_ltp) / entry_ltp) * 100.0, 1) if entry_ltp > 0 else 0.0
    sl_pct = round(((idea.stop_loss - entry_ltp) / entry_ltp) * 100.0, 1) if entry_ltp > 0 else 0.0

    event_type_hit = None
    event_msg_hit = ""
    if not is_historical:
        if inval_breached:
            event_type_hit = "INVALIDATED"
            event_msg_hit = f"🛑 Spot Invalidation Breached at ₹{spot:,.1f} (Inval level: ₹{idea.spot_invalidation:,.0f})"
        elif curr_ltp > 0:
            if idea.target_2 > 0 and curr_ltp >= idea.target_2:
                event_type_hit = "TGT2_HIT"
                event_msg_hit = f"🚀 Target 2 Achieved at ₹{curr_ltp:,.1f} (+{tgt2_pct:+.0f}%)"
            elif idea.target_1 > 0 and curr_ltp >= idea.target_1:
                event_type_hit = "TGT1_HIT"
                event_msg_hit = f"🎯 Target 1 Achieved at ₹{curr_ltp:,.1f} (+{tgt1_pct:+.0f}%)"
            elif idea.stop_loss > 0 and curr_ltp <= idea.stop_loss:
                event_type_hit = "SL_HIT"
                event_msg_hit = f"⛔ Stop Loss Hit at ₹{curr_ltp:,.1f} ({sl_pct:+.0f}%)"

    if not is_historical and event_type_hit and record_lifecycle_events:
        try:
            record_event(
                rec_id=idea.rec_id,
                symbol=idea.symbol,
                event_type=event_type_hit,
                spot_at_event=spot,
                ltp_at_event=curr_ltp,
                pnl_pct=tgt1_pct if "TGT" in event_type_hit else sl_pct,
                message=event_msg_hit,
                was_bookmarked=bm,
            )
            st_code = event_type_hit
        except Exception:
            pass

    act_lbl, act_col, act_tip = format_time_since_active(
        latch_state=st_code,
        last_active_ts=getattr(idea, "last_active_ts", 0.0) or time.time(),
        first_active_ts=getattr(idea, "first_active_ts", 0.0) or time.time(),
    )

    return {
        "rec_id": idea.rec_id,
        "symbol": idea.symbol,
        "side": idea.side,
        "strike": idea.strike,
        "option_symbol": idea.option_symbol,
        "play_badge": idea.play_badge,
        "play_type": idea.play_type,
        "quality_score": idea.quality_score,
        "conviction_label": idea.conviction_label,
        "conviction_tier": getattr(idea, "conviction_tier", "") or "",
        "conviction_color": idea.conviction_color,
        "current_ltp": curr_ltp,
        "is_ws_live": bool(getattr(idea, "is_ws_live", False)),
        "entry_ltp": entry_ltp,
        "target_1": idea.target_1,
        "target_2": idea.target_2,
        "stop_loss": idea.stop_loss,
        "target_1_spot": getattr(idea, "target_1_spot", 0.0),
        "target_2_spot": getattr(idea, "target_2_spot", 0.0),
        "spot_invalidation": idea.spot_invalidation,
        "spot_invalidation_text": idea.spot_invalidation_text,
        "inval_buffer": inval_buffer,
        "inval_breached": inval_breached,
        "pnl_pts": pnl_pts,
        "pnl_pct": pnl_pct,
        "target_progress_pct": getattr(idea, "target_progress_pct", 0.0),
        "risk_reward_ratio": idea.risk_reward_ratio,
        "entry_trigger": idea.entry_trigger,
        "rationale": idea.rationale,
        "catalyst_tags": idea.catalyst_tags,
        "latch_state": st_code,
        "triggered_at": getattr(idea, "triggered_at", "") or "",
        "first_active_ts": float(getattr(idea, "first_active_ts", 0.0) or time.time()),
        "last_active_ts": float(getattr(idea, "last_active_ts", 0.0) or time.time()),
        "active_label": act_lbl,
        "active_color": act_col,
        "delta_approx": (
            float(getattr(idea, "delta_approx", 0.0) or 0.0)
            if getattr(idea, "delta_approx", None) is not None
            else None
        ),
        "p_touch_target_1": (
            float(getattr(idea, "p_touch_target_1", 0.0) or 0.0)
            if getattr(idea, "p_touch_target_1", None) is not None
            else None
        ),
        "p_touch_sl": (
            float(getattr(idea, "p_touch_sl", 0.0) or 0.0)
            if getattr(idea, "p_touch_sl", None) is not None
            else None
        ),
        "net_ev_pts": (
            float(getattr(idea, "net_ev_pts", 0.0) or 0.0)
            if getattr(idea, "net_ev_pts", None) is not None
            else None
        ),
        "spread_alternative": getattr(idea, "spread_alternative", None),
        "score_history": (
            preloaded_score_history
            if preloaded_score_history is not None
            else (get_score_history(idea.rec_id) or [])
        ),
        "pos_size": {
            "suggested_lots": pos_size.suggested_lots,
            "total_quantity": pos_size.total_quantity,
            "capital_outlay_inr": pos_size.capital_outlay_inr,
            "portfolio_pct": pos_size.portfolio_pct,
            "max_risk_inr": pos_size.max_risk_inr,
            "target_1_pnl_inr": pos_size.target_1_pnl_inr,
            "target_2_pnl_inr": pos_size.target_2_pnl_inr,
            "sizing_rationale": pos_size.sizing_rationale,
        },
    }


def _serialize_cluster(cluster: StrikeCluster, spot: float, capital: float, risk: float, lot_size: int) -> dict:
    serialized_ideas = [_serialize_trade_idea(i, spot, capital, risk, lot_size) for i in cluster.ideas]
    active_ideas = [i for i in serialized_ideas if not i["inval_breached"] and (i["quality_score"] >= 65 or is_bookmarked(i["rec_id"]))]

    dissolved_reasons = []
    for i in serialized_ideas:
        if i["inval_breached"]:
            dissolved_reasons.append(f"<b>{i['play_badge']}</b> spot invalidation breached (₹{i['spot_invalidation']:,.0f})")
        elif i["quality_score"] < 65 and not is_bookmarked(i["rec_id"]):
            dissolved_reasons.append(f"<b>{i['play_badge']}</b> conviction faded ({i['quality_score']}/100)")

    if len(active_ideas) > 1:
        conf_state = "CONFLUENCE"
        conf_badge = f"⚡ {len(active_ideas)}x STRATEGY CONFLUENCE"
        conf_sub = "Institutional Alignment"
    elif len(active_ideas) == 1:
        conf_state = "PARTIAL_INVALIDATION"
        conf_badge = f"⚠️ Confluence Dissolved: {'; '.join(dissolved_reasons)}. Remaining Active Thesis: {active_ideas[0]['play_badge']}"
        conf_sub = "Partial Invalidation"
    else:
        conf_state = "INVALIDATED"
        conf_badge = "🛑 All Theses Invalidated: Spot breached all contributing strategy stops."
        conf_sub = "Invalidated Strike"

    return {
        "strike": cluster.strike,
        "side": cluster.side,
        "is_confluence": cluster.is_confluence,
        "confluence_state": conf_state,
        "confluence_badge": conf_badge,
        "confluence_sub": conf_sub,
        "ideas": serialized_ideas,
        "best_idea": _serialize_trade_idea(cluster.best_idea, spot, capital, risk, lot_size),
    }

def _is_recently_triggered(triggered_at_val: Any, max_age_seconds: float = 600.0) -> bool:
    """Return True if recommendation timestamp was within max_age_seconds (default 10 mins)."""
    if not triggered_at_val:
        return False
    try:
        from datetime import datetime, timezone, timedelta
        ist = timezone(timedelta(hours=5, minutes=30))
        now_ist = datetime.now(ist)
        if isinstance(triggered_at_val, (int, float)):
            diff_sec = now_ist.timestamp() - float(triggered_at_val)
            return 0 <= diff_sec <= max_age_seconds
        clean_str = str(triggered_at_val).strip().replace("T", " ")[:19]
        dt = datetime.strptime(clean_str, "%Y-%m-%d %H:%M:%S")
        dt_ist = dt.replace(tzinfo=ist)
        diff_sec = (now_ist - dt_ist).total_seconds()
        return 0 <= diff_sec <= max_age_seconds
    except Exception:
        return False


def _positive_pcr(value: Any) -> float | None:
    """A PCR is put open interest over call open interest. Zero and NaN are missing."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:
        return None
    return number


def _level_pcr(dash: Any, name: str) -> float | None:
    levels = getattr(dash, "levels", None) if dash else None
    if levels is None:
        return None
    return _positive_pcr(getattr(levels, name, None))


def _extract_active_pcr(dash: Any) -> float | None:
    """Put open interest over call open interest for every strike in the selected window.

    Single source: ``levels.pcr_oi`` (legacy alias ``levels.pcr`` on older pickles).
    The 21-strike band (``pcr_near``) stays on the caption — never the headline.
    Missing stays missing. Never recompute from contracts or raw_agg here.
    """
    if not dash:
        return None
    full = _level_pcr(dash, "pcr_oi")
    if full is not None:
        return full
    return _level_pcr(dash, "pcr")


def _single_expiry_window(window: str) -> bool:
    if window in {"current_week", "next_week"}:
        return True
    try:
        datetime.strptime(window[:10], "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _pcr_caption(dash: Any) -> str:
    """Second line under the PCR figure. The figure itself is the full selected book."""
    full = _level_pcr(dash, "pcr_oi")
    near = _level_pcr(dash, "pcr_near")
    if near is not None and (full is None or abs(near - full) > 0.02):
        return f"21 strikes around spot {near:.2f}"
    window = ""
    levels = getattr(dash, "levels", None) if dash else None
    if levels is not None:
        window = str(getattr(levels, "expiry_window", "") or "")
    if _single_expiry_window(window) or not window:
        return "All strikes in this expiry"
    return "All strikes in the selected window"


def _pcr_mix_label(pcr: float | None) -> str:
    if pcr is None:
        return "Open interest unavailable"
    if pcr > 1.25:
        return "Put-heavy open interest"
    if pcr < 0.85:
        return "Call-heavy open interest"
    return "Mixed open interest"


def _extract_active_atm_iv(dash: Any) -> float | None:
    """At-the-money implied vol as a decimal. India VIX is not a substitute."""
    if not dash:
        return None
    lvl_iv = getattr(dash.levels, "atm_iv", None) if hasattr(dash, "levels") and dash.levels else None
    if lvl_iv is not None and float(lvl_iv) > 0.01:
        return float(lvl_iv)
    if hasattr(dash, "contracts") and isinstance(dash.contracts, pd.DataFrame) and not dash.contracts.empty:
        try:
            df = dash.contracts.dropna(subset=["iv"])
            df = df[df["iv"] > 0.01]
            if not df.empty:
                spot = float(dash.levels.spot if hasattr(dash, "levels") and dash.levels else 0)
                if spot <= 0:
                    spot = float(df["strike"].median())
                near_exp = df["expiry"].min()
                near_df = df[df["expiry"] == near_exp].copy()
                near_df["_dist"] = (near_df["strike"] - spot).abs()
                atm_contracts = near_df.nsmallest(4, "_dist")
                iv_vals = atm_contracts["iv"].dropna()
                if not iv_vals.empty:
                    v = float(iv_vals.mean())
                    if 0.02 < v < 1.5:
                        return round(v, 4)
        except Exception:
            pass
    return None


def _extract_active_spot(dash: Any, sym: str = "NIFTY") -> float:
    """Display spot from the book after quote overlay. Never invent from OHLC or strikes.

    After ``_overlay_live_spot``, ``levels.spot`` is the quote-lane LTP. The GEX
    geometry print is ``dash.chain_spot``. Day OHLC and median strike are not spot.
    """
    del sym
    if dash and hasattr(dash, "levels") and dash.levels:
        s = getattr(dash.levels, "spot", None)
        try:
            if s is not None and float(s) > 0:
                return float(s)
        except (TypeError, ValueError):
            pass
    try:
        cs = float(getattr(dash, "chain_spot", 0) or 0) if dash else 0.0
    except (TypeError, ValueError):
        cs = 0.0
    return cs if cs > 0 else 0.0


def _extract_chain_spot(dash: Any) -> float:
    """Spot the GEX book was computed at. Independent of quote overlay.

    Never fall back to ``levels.spot`` after a quote overlay — that print is LTP,
    not book geometry. Un-overlaid books (``spot_source`` in {None, \"chain\"}) may
    still read ``levels.spot`` as the book print.
    """
    if dash is None:
        return 0.0
    try:
        cs = float(getattr(dash, "chain_spot", 0) or 0)
    except (TypeError, ValueError):
        cs = 0.0
    if cs > 0:
        return cs
    source = str(getattr(dash, "spot_source", None) or "chain")
    if source not in ("chain",):
        # Quote/snapshot overlay already moved levels.spot — chain_spot missing is loud.
        return 0.0
    lv = getattr(dash, "levels", None)
    if lv is None:
        return 0.0
    try:
        return float(getattr(lv, "spot", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def _spot_sot_pack(dash: Any, sym: str = "NIFTY") -> dict:
    """Canonical spot fields for every tab payload. One display print, one book print.

    Missing chain_spot stays 0 — never collapsed onto the display LTP (that hid
    quote-vs-book divergence). Staleness flags ride the pack when the chain held.
    """
    spot = _extract_active_spot(dash, sym)
    chain = _extract_chain_spot(dash)
    source = getattr(dash, "spot_source", None) if dash is not None else None
    if not source and spot > 0:
        source = "chain"
    spot_stale = bool(getattr(dash, "spot_stale", False)) if dash is not None else False
    try:
        spot_held_s = float(getattr(dash, "spot_held_s", 0) or 0) if dash is not None else 0.0
    except (TypeError, ValueError):
        spot_held_s = 0.0
    gap = _spot_gap_from(sym, spot, chain, source)
    return {
        "spot": spot,
        "chain_spot": chain if chain > 0 else 0.0,
        "spot_source": source,
        "spot_stale": spot_stale,
        "spot_held_s": round(spot_held_s, 1) if spot_held_s > 0 else 0.0,
        "chain_spot_missing": bool(spot > 0 and chain <= 0 and source in ("quote", "snapshot")),
        "spot_gap_status": gap["status"],
        "spot_gap_pts": gap["gap_pts"],
    }


def _spot_gap_from(sym: str, spot: float, chain: float, source: Any) -> dict:
    """``config.spot_gap_check`` for a book. Only an overlaid quote has anything to compare.

    ``spot`` is the display print. When ``source`` is the chain itself the display print IS
    the book print, so it is passed as no quote rather than compared with itself.
    """
    quote = float(spot or 0.0) if source in ("quote", "snapshot") else 0.0
    return config.spot_gap_check(sym, chain, quote)


def _go_spot_gap(dash: Any, sym: str) -> dict:
    """Spot-gap check for the book a GO decision is about to be built on."""
    return _spot_gap_from(
        sym,
        _extract_active_spot(dash, sym),
        _extract_chain_spot(dash),
        getattr(dash, "spot_source", None) if dash is not None else None,
    )


def _attach_spot_sot(payload: dict, dash: Any, sym: str = "NIFTY") -> dict:
    """Stamp spot / chain_spot / spot_source onto any tab response.

    Never raises into a tab handler — a bad dash must not 500 the whole payload.
    """
    if not isinstance(payload, dict):
        return payload
    try:
        payload.update(_spot_sot_pack(dash, sym))
    except Exception as exc:
        log.debug("spot SoT attach skipped for %s: %s", sym, exc)
        payload.setdefault("spot", 0.0)
        payload.setdefault("chain_spot", 0.0)
        payload.setdefault("spot_source", None)
        payload.setdefault("spot_stale", False)
        payload.setdefault("spot_held_s", 0.0)
        payload.setdefault("chain_spot_missing", False)
    return payload


def _fill_pm_walls_from_book(pm_state: dict, dash: Any) -> dict:
    """Discovery seal owns walls/flip. Live book fills gaps only — never overwrites."""
    if not isinstance(pm_state, dict):
        return pm_state
    lv = getattr(dash, "levels", None) if dash is not None else None
    if lv is None:
        return pm_state
    if not float(pm_state.get("call_wall") or 0):
        cw = float(getattr(lv, "call_wall", 0) or 0)
        if cw > 0:
            pm_state["call_wall"] = cw
    if not float(pm_state.get("put_wall") or 0):
        pw = float(getattr(lv, "put_wall", 0) or 0)
        if pw > 0:
            pm_state["put_wall"] = pw
    if not float(pm_state.get("gamma_flip") or 0):
        flip = _extract_active_gamma_flip(dash, getattr(dash, "symbol", "") or "NIFTY")
        if flip:
            pm_state["gamma_flip"] = flip
    return pm_state


def _extract_active_dte(dash: Any, default_days: float | None = None) -> float | None:
    """Days to expiry from the book. Unknown stays unknown."""
    if not dash:
        return default_days
    d_val = getattr(dash, "dte_now", None)
    if d_val is not None:
        try:
            d_float = float(d_val)
            if d_float >= 0.0:
                return max(0.0, d_float)
        except Exception:
            pass
    if hasattr(dash, "expiries") and dash.expiries:
        try:
            near_exp = dash.expiries[0]
            exp_date = near_exp.date() if hasattr(near_exp, "date") else near_exp
            today_date = _get_ist_now().date()
            diff_days = (exp_date - today_date).days
            if diff_days >= 0:
                return max(0.0, float(diff_days))
        except Exception:
            pass
    if hasattr(dash, "contracts") and isinstance(dash.contracts, pd.DataFrame) and not dash.contracts.empty:
        try:
            near_c_exp = dash.contracts["expiry"].dropna().min()
            if near_c_exp:
                exp_date = near_c_exp.date() if hasattr(near_c_exp, "date") else near_c_exp
                today_date = _get_ist_now().date()
                diff_days = (exp_date - today_date).days
                if diff_days >= 0:
                    return max(0.0, float(diff_days))
        except Exception:
            pass
    return default_days


def _attach_opening_watch(pm_state: dict, *, symbol: str, dash: Any = None) -> dict:
    """Attach staged pre-open watch onto pre_market. Persist first STAGED only."""
    if not isinstance(pm_state, dict):
        pm_state = {}
    atm_iv = _extract_active_atm_iv(dash) if dash is not None else None
    dte = _extract_active_dte(dash) if dash is not None else None
    expiry_tag = ""
    try:
        if dash is not None and getattr(dash, "expiries", None):
            near = dash.expiries[0]
            expiry_tag = near.strftime("%d-%b-%Y") if hasattr(near, "strftime") else str(near)
    except Exception:
        expiry_tag = ""
    watch = build_pre_open_watch(
        pm_state,
        symbol=symbol,
        market_open=bool(config.is_market_open()),
        atm_iv=atm_iv,
        dte_days=dte,
        expiry_tag=expiry_tag,
    )
    pm_state["opening_watch"] = watch
    if watch.get("status") == "STAGED":
        try:
            save_opening_watch(symbol, watch, trade_date=pm_state.get("date"))
        except Exception as exc:
            log.debug("save_opening_watch skipped: %s", exc)
    return pm_state


def _compute_active_directional_bias(dash: Any, sym: str) -> BiasResult:
    """Eight bias rows. PCR, gamma-strike midpoint, max pain, and open-interest change contribute 0."""
    spot = float(dash.levels.spot or 0.0) if dash and hasattr(dash, "levels") and dash.levels else 0.0
    cw = float(dash.levels.call_wall or 0.0) if dash and hasattr(dash, "levels") and dash.levels else 0.0
    pw = float(dash.levels.put_wall or 0.0) if dash and hasattr(dash, "levels") and dash.levels else 0.0
    mp_raw = getattr(dash.levels, "max_pain", None) if dash and hasattr(dash, "levels") and dash.levels else None
    try:
        mp = float(mp_raw) if mp_raw is not None and float(mp_raw) > 0 else None
    except (TypeError, ValueError):
        mp = None
    pcr = _extract_active_pcr(dash)
    call_doi = getattr(dash, "call_doi", None) or (getattr(dash.levels, "call_doi", None) if dash and hasattr(dash, "levels") and dash.levels else None)
    put_doi = getattr(dash, "put_doi", None) or (getattr(dash.levels, "put_doi", None) if dash and hasattr(dash, "levels") and dash.levels else None)
    oi_strikes = getattr(dash, "oi_strikes", None)
    india_vix = getattr(dash, "india_vix", None)
    atm_iv = _extract_active_atm_iv(dash)
    skew = None
    contracts = getattr(dash, "contracts", None) if dash is not None else None
    if contracts is not None and spot > 0:
        try:
            skew = skew_25delta(contracts, spot).get("skew_25d")
        except Exception:
            skew = None
    try:
        return compute_directional_bias(
            spot=spot,
            call_wall=cw,
            put_wall=pw,
            max_pain=mp,
            pcr=pcr,
            call_doi=call_doi,
            put_doi=put_doi,
            oi_strikes=oi_strikes,
            india_vix=india_vix,
            near_atm_iv=atm_iv,
            skew_25d=skew,
        )
    except Exception as ex:
        log.warning("Directional bias calculation fallback for %s: %s", sym, ex)
        return BiasResult(score=0.0, regime="Neutral ⏳", signals=[], headline="Neutral equilibrium")


def _expiry_ord(value) -> int:
    """Sort key for a listed expiry. Unknown forms sort last, not first."""
    text = str(value or "").strip().upper().replace("-", "").replace(" ", "")
    months = {
        "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
        "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
    }
    if len(text) == 8 and text.isdigit():
        return int(text)
    if len(text) >= 9 and text[:2].isdigit() and text[-4:].isdigit():
        mon = months.get(text[2:5])
        if mon:
            return int(text[-4:]) * 10000 + mon * 100 + int(text[:2])
    return 10**12


def _normalize_leg_expiry_tag(expiry) -> str:
    """Map staged expiry tags to near/next; leave ISO (and other literals) alone."""
    tag = str(expiry or "").strip().lower()
    if tag in ("", "near", "front", "week", "weekly"):
        return "near"
    if tag in ("next", "next_week", "far"):
        return "next"
    return str(expiry).strip()


def _chain_source_for_leg(contracts_df, expiry, *, next_df=None):
    """(chain_df, expiry_for_lookup) for one staged leg.

    Compose prices calendars with the next-week book for ``next`` and the
    front book for ``near``. Mark refresh must do the same — a literal
    ``\"next\"`` never matches an ISO chain expiry, so both legs used to fall
    back to the front book (Bugbot 02-Dec).
    """
    tag = _normalize_leg_expiry_tag(expiry)
    if tag == "next":
        if next_df is not None and hasattr(next_df, "empty") and not next_df.empty:
            return next_df, None  # front of the next-week book
        # Same frame may already hold both expiries (tests / multi-expiry snaps).
        if contracts_df is not None and hasattr(contracts_df, "columns") and "expiry" in contracts_df.columns:
            exps = sorted(contracts_df["expiry"].dropna().unique(), key=_expiry_ord)
            if len(exps) >= 2:
                return contracts_df, str(exps[1])
        return None, None
    if tag == "near":
        return contracts_df, None  # _chain_leg_row picks the front expiry
    return contracts_df, str(expiry)


def _chain_leg_row(
    contracts_df,
    strike: float,
    right: str,
    expiry: str | None = None,
) -> tuple[Optional[float], Optional[str]]:
    """(price, expiry used) for one listed leg. (None, None) when the chain has no positive print.

    Several expiries share a strike. The front expiry is the leg that was
    staged. A later expiry's premium is not this contract's mark. The expiry
    used is returned so every mark can be traced to its source row (26-Nov).
    """
    if contracts_df is None or not hasattr(contracts_df, "empty") or contracts_df.empty:
        return None, None
    if "strike" not in contracts_df.columns or "type" not in contracts_df.columns:
        return None, None
    want = "C" if str(right).upper().startswith("C") else "P"
    try:
        sub = contracts_df[
            (contracts_df["strike"].astype(float) == float(strike))
            & (contracts_df["type"].astype(str).str.upper().str.startswith(want))
        ]
    except Exception:
        return None, None
    if sub.empty:
        return None, None
    if "expiry" in sub.columns and len(sub) > 1:
        if expiry:
            named = sub[sub["expiry"].astype(str) == str(expiry)]
            if not named.empty:
                sub = named
        if len(sub) > 1:
            front = min(sub["expiry"].unique(), key=_expiry_ord)
            sub = sub[sub["expiry"] == front]
    used_expiry = str(sub["expiry"].iloc[0]) if "expiry" in sub.columns else None
    for col in ("ltp", "last_price", "close", "premium", "mid"):
        if col in sub.columns:
            val = float(sub[col].iloc[0] or 0)
            if val > 0:
                return round(val, 2), used_expiry
    return None, None


def _chain_leg_ltp(
    contracts_df,
    strike: float,
    right: str,
    expiry: str | None = None,
) -> Optional[float]:
    """Last price of one listed leg. None when the chain has no positive print."""
    return _chain_leg_row(contracts_df, strike, right, expiry)[0]


def _atm_straddle_pts(contracts_df, spot: float):
    """Call plus put premium at the listed strike nearest spot, nearest expiry.

    Uses last price when the chain has one. Otherwise uses the stored mid.
    Returns (points, source) or (None, None).
    """
    if contracts_df is None or not hasattr(contracts_df, "empty") or contracts_df.empty:
        return None, None
    if not {"expiry", "type", "strike"}.issubset(set(contracts_df.columns)):
        return None, None
    try:
        import pandas as pd

        df = contracts_df.copy()
        source = None
        if "ltp" in df.columns and pd.to_numeric(df["ltp"], errors="coerce").gt(0).any():
            df["ltp"] = pd.to_numeric(df["ltp"], errors="coerce")
            source = "last"
        elif "mid" in df.columns and pd.to_numeric(df["mid"], errors="coerce").gt(0).any():
            df["ltp"] = pd.to_numeric(df["mid"], errors="coerce")
            source = "mid"
        else:
            return None, None
        df["strike"] = pd.to_numeric(df["strike"], errors="coerce")
        df = df.dropna(subset=["strike", "ltp", "expiry"])
        df = df[df["ltp"] > 0]
        if df.empty:
            return None, None
        near = sorted(df["expiry"].unique())[0]
        band = df[df["expiry"] == near]
        atm = float(band.iloc[(band["strike"] - spot).abs().argmin()]["strike"])
        ce = _chain_leg_ltp(band, atm, "C")
        pe = _chain_leg_ltp(band, atm, "P")
        if ce is None or pe is None:
            return None, None
        return round(ce + pe, 1), source
    except Exception:
        return None, None


def _location_alerts(dash, spot: float, parity_report) -> list[dict]:
    """Facts about the map: a gamma strike crossed since the previous close, or a parity gap.

    PCR-versus-price labels are omitted. PCR is an open-interest mix.
    """
    alerts: list[dict] = []
    levels = getattr(dash, "levels", None)
    prev = float(getattr(levels, "prev_close", 0) or 0) if levels else 0.0
    now = _fmt_ist_clock()
    if levels and prev > 0:
        for name, wall in (
            ("call-gamma", float(getattr(levels, "call_wall", 0) or 0)),
            ("put-gamma", float(getattr(levels, "put_wall", 0) or 0)),
        ):
            if wall <= 0:
                continue
            crossed = (prev < wall <= spot) or (prev > wall >= spot)
            if crossed:
                alerts.append({
                    "time": now,
                    "badge": "STRIKE_CROSS",
                    "badge_cls": "mark",
                    "desc": (
                        f"Spot {spot:,.0f} is across the {name} strike {wall:,.0f} "
                        f"versus the previous close {prev:,.0f}."
                    ),
                })
    for d in list(getattr(parity_report, "alerted", None) or [])[:8]:
        alerts.append({
            "time": now,
            "badge": "PARITY",
            "badge_cls": "mark",
            "desc": (
                f"Strike {float(d.strike):,.0f}: call {float(d.call_ltp):.1f}, "
                f"put {float(d.put_ltp):.1f}, gap {float(d.discrepancy_pts):+.1f} pts "
                f"({float(d.discrepancy_bps):+.1f} bps, {d.direction})."
            ),
        })
    return alerts


def _parity_payload(contracts_df, spot: float) -> dict:
    from analytics.parity_arb import compute_parity_arb, ALERT_THRESHOLD_BPS

    report = compute_parity_arb(contracts_df, spot)
    deviations = []
    for d in (report.deviations or [])[:15]:
        deviations.append({
            "strike": float(d.strike),
            "call_ltp": round(float(d.call_ltp), 2),
            "put_ltp": round(float(d.put_ltp), 2),
            "synthetic_forward": round(float(d.synthetic_forward), 2),
            "discrepancy_pts": round(float(d.discrepancy_pts), 2),
            "discrepancy_bps": round(float(d.discrepancy_bps), 1),
            "direction": d.direction,
            "insight": d.insight,
        })
    n_alert = len(report.alerted or [])
    if not deviations:
        summary = report.summary or "No chain quotes for a parity check."
    elif n_alert:
        top = report.alerted[0]
        summary = (
            f"{n_alert} strikes exceed {ALERT_THRESHOLD_BPS:.0f} bps. "
            f"Largest gap is {float(top.strike):,.0f} at {float(top.discrepancy_bps):+.1f} bps."
        )
    else:
        summary = f"{len(report.deviations)} strikes are inside the {ALERT_THRESHOLD_BPS:.0f} bps parity tolerance."
    return {
        "summary": summary,
        "alerted": n_alert > 0,
        "max_deviation_bps": round(float(report.max_deviation_bps or 0.0), 1),
        "deviations": deviations,
        "report": report,
    }


def compute_session_schedule_info(now_ist: Optional[datetime] = None) -> dict:
    """Compute accurate market session phase, next event countdown, and reopening status."""
    from datetime import datetime, timezone, timedelta
    from data.holidays import is_trading_day, get_holiday_name
    from data.session_calendar import clock_for, is_live_session_day, is_muhurat_session

    ist = timezone(timedelta(hours=5, minutes=30))
    if now_ist is None:
        now_ist = datetime.now(ist)
    elif now_ist.tzinfo is None:
        now_ist = now_ist.replace(tzinfo=ist)

    today = now_ist.date()
    t_min = now_ist.hour * 60 + now_ist.minute
    clock = clock_for(today)
    is_today_live = is_live_session_day(today)
    is_muhurat = is_muhurat_session(today)

    def _hm(mins: int) -> str:
        return f"{mins // 60:02d}:{mins % 60:02d}"

    # Next continuous-session open (today's remaining open, else next live day).
    if is_today_live and t_min < clock.open_min:
        target_date = today
        target_clock = clock
    else:
        target_date = today + timedelta(days=1)
        while not is_live_session_day(target_date):
            target_date += timedelta(days=1)
        target_clock = clock_for(target_date)

    days_diff = (target_date - today).days
    day_name = target_date.strftime("%a")
    if days_diff == 0:
        when_str = "Today"
    elif days_diff == 1:
        when_str = f"Tomorrow ({day_name})"
    else:
        fmt_d = target_date.strftime("%d-%b")
        when_str = f"{day_name} ({fmt_d})"

    open_dt = datetime(
        target_date.year, target_date.month, target_date.day,
        target_clock.open_min // 60, target_clock.open_min % 60, tzinfo=ist,
    )
    pre_dt = datetime(
        target_date.year, target_date.month, target_date.day,
        target_clock.preopen_min // 60, target_clock.preopen_min % 60, tzinfo=ist,
    )
    # Most recent live session open at or before now (today once open, else the prior live day).
    if is_today_live and t_min >= clock.open_min:
        last_date, last_clock = today, clock
    else:
        last_date = today - timedelta(days=1)
        while not is_live_session_day(last_date):
            last_date -= timedelta(days=1)
        last_clock = clock_for(last_date)
    last_open_dt = datetime(
        last_date.year, last_date.month, last_date.day,
        last_clock.open_min // 60, last_clock.open_min % 60, tzinfo=ist,
    )
    secs_to_open = max(0, int((open_dt - now_ist).total_seconds()))
    hours_open = secs_to_open // 3600
    mins_open = (secs_to_open % 3600) // 60
    reopen_clock = f"{when_str} {_hm(target_clock.open_min)} IST"

    is_live = config.is_market_open(now_ist)
    h_name = get_holiday_name(today) if not is_trading_day(today) else None
    # Laxmi Pujan stays a holiday for expiry roll-back; surface Muhurat so the UI
    # does not read as a full closed holiday on a live special session.
    if is_muhurat and h_name:
        h_name = f"{h_name} · Muhurat trading"
    elif is_muhurat:
        h_name = "Muhurat trading"

    if not is_today_live:
        if h_name:
            phase_badge = f"HOLIDAY · {h_name.upper()}"
            phase_title = f"Exchange Holiday · {h_name}"
        elif today.weekday() >= 5:
            phase_badge = "WEEKEND · CLOSED"
            phase_title = "Market Closed (Weekend)"
        else:
            phase_badge = "MARKET CLOSED"
            phase_title = "Market Closed (Holiday)"
        exec_phase_countdown = f"Reopens {reopen_clock}"
    elif is_muhurat and t_min < clock.briefing_min:
        phase_badge = f"MUHURAT TODAY · {clock.label.upper()}"
        phase_title = clock.label
        exec_phase_countdown = (
            f"Muhurat briefing {_hm(clock.briefing_min)} · "
            f"Pre-open {_hm(clock.preopen_min)} · Bell {_hm(clock.open_min)}"
        )
    elif t_min < clock.briefing_min:
        phase_badge = "OVERNIGHT (Briefing 06:30)"
        phase_title = "Overnight"
        exec_phase_countdown = f"Morning briefing at 06:30 · Pre-open {_hm(clock.preopen_min)}"
    elif t_min < clock.preopen_min:
        phase_badge = (
            f"MUHURAT BRIEFING ({_hm(clock.briefing_min)}–{_hm(clock.preopen_min)})"
            if is_muhurat
            else f"MORNING BRIEFING ({_hm(clock.briefing_min)}–{_hm(clock.preopen_min)})"
        )
        phase_title = "Prior-session book"
        secs_to_pre = max(0, int((pre_dt - now_ist).total_seconds()))
        h_pre, m_pre = secs_to_pre // 3600, (secs_to_pre % 3600) // 60
        exec_phase_countdown = (
            f"Muhurat pre-open in {h_pre}h {m_pre}m · Book is the previous session"
            if is_muhurat
            else f"Cash pre-open in {h_pre}h {m_pre}m · Book is the previous session"
        )
    elif t_min < clock.open_min:
        # Regular entry ends 09:08; Muhurat entry ends at discovery_min (14:12).
        entry_end = clock.discovery_min if is_muhurat else clock.discovery_min + 1
        if t_min < entry_end:
            phase_badge = (
                f"MUHURAT PRE-OPEN ({_hm(clock.preopen_min)}–{_hm(clock.discovery_min)})"
                if is_muhurat
                else f"PRE-OPEN ORDER ENTRY ({_hm(clock.preopen_min)}–{_hm(entry_end)})"
            )
            phase_title = "Pre-Open Auction"
            rem_m = max(0, entry_end - t_min)
            exec_phase_countdown = (
                f"Equilibrium Discovery in {rem_m}m · Bell {_hm(clock.open_min)}"
            )
        else:
            phase_badge = (
                f"MUHURAT DISCOVERY ({_hm(clock.discovery_min)}–{_hm(clock.open_min)})"
                if is_muhurat
                else f"EQUILIBRIUM DISCOVERY (09:08–{_hm(clock.open_min)})"
            )
            phase_title = "Pre-Open Equilibrium"
            rem_m = clock.open_min - t_min
            exec_phase_countdown = f"Opening Bell in {rem_m}m ({_hm(clock.open_min)} IST)"
    elif is_muhurat and t_min < clock.cash_close_min:
        phase_badge = f"MUHURAT LIVE ({_hm(clock.open_min)}–{_hm(clock.cash_close_min)})"
        phase_title = clock.label
        rem_m = clock.cash_close_min - t_min
        exec_phase_countdown = f"Cash Session Closes in {rem_m}m ({_hm(clock.cash_close_min)} IST)"
    elif not is_muhurat and t_min < 9 * 60 + 45:
        phase_badge = "INITIAL DRIVE (09:15–09:45)"
        phase_title = "Initial Balance Range"
        rem_m = 9 * 60 + 45 - t_min
        exec_phase_countdown = f"Initial Balance Lock in {rem_m}m"
    elif not is_muhurat and t_min < 11 * 60 + 30:
        phase_badge = "MORNING TREND (09:45–11:30)"
        phase_title = "Morning Volatility Drive"
        rem_m = 11 * 60 + 30 - t_min
        h, m = rem_m // 60, rem_m % 60
        exec_phase_countdown = f"Midday Consolidation in {h}h {m}m" if h > 0 else f"Midday in {m}m"
    elif not is_muhurat and t_min < 13 * 60 + 30:
        phase_badge = "MIDDAY CONSOLIDATION (11:30–13:30)"
        phase_title = "Midday Range Drift"
        rem_m = 13 * 60 + 30 - t_min
        h, m = rem_m // 60, rem_m % 60
        exec_phase_countdown = f"Afternoon Session in {h}h {m}m" if h > 0 else f"Afternoon in {m}m"
    elif not is_muhurat and t_min < 14 * 60 + 30:
        phase_badge = "AFTERNOON EXPANSION (13:30–14:30)"
        phase_title = "European Open Expansion"
        rem_m = 14 * 60 + 30 - t_min
        exec_phase_countdown = f"Power Hour in {rem_m}m (14:30 IST)"
    elif t_min < clock.cash_close_min:
        phase_badge = (
            f"POWER HOUR (14:30–{_hm(clock.cash_close_min)})"
            if not is_muhurat
            else f"MUHURAT LIVE ({_hm(clock.open_min)}–{_hm(clock.cash_close_min)})"
        )
        phase_title = "Power Hour Settlement" if not is_muhurat else clock.label
        rem_m = clock.cash_close_min - t_min
        exec_phase_countdown = f"Cash Session Closes in {rem_m}m ({_hm(clock.cash_close_min)} IST)"
    elif t_min < clock.fno_close_min:
        phase_badge = (
            f"CAS AUCTION & F&O CLOSE ({_hm(clock.cash_close_min)}–{_hm(clock.fno_close_min)})"
        )
        phase_title = "Closing Auction Session"
        rem_m = clock.fno_close_min - t_min
        exec_phase_countdown = f"F&O Session Closes in {rem_m}m ({_hm(clock.fno_close_min)} IST)"
    elif t_min < clock.post_close_min:
        phase_badge = f"POST-CLOSE SETTLEMENT ({_hm(clock.fno_close_min)}–{_hm(clock.post_close_min)})"
        phase_title = "Post-Market Settlement"
        exec_phase_countdown = f"Reopens {reopen_clock}"
    else:
        phase_badge = "MARKET CLOSED (EOD)"
        phase_title = "Market Closed (EOD)"
        exec_phase_countdown = f"Reopens {reopen_clock}"

    return {
        "is_market_open": is_live,
        "phase_badge": phase_badge,
        "phase_title": phase_title,
        "exec_phase_countdown": exec_phase_countdown,
        "reopen_target": when_str,
        "hours_until_open": hours_open,
        "mins_until_open": mins_open,
        # Exact IST open of the next live session (holiday/weekend/Muhurat aware).
        "next_open_iso": open_dt.isoformat(),
        "session_open_iso": last_open_dt.isoformat(),
        "holiday_name": h_name,
        "session_kind": clock.kind,
    }


def _price(*vals) -> float:
    """First positive number in vals, else 0."""
    for v in vals:
        try:
            n = float(v)
        except (TypeError, ValueError):
            continue
        if n > 0:
            return n
    return 0.0


def _status_day_ohlc(dash, quote: dict | None, snap: dict | None, spot: float, market_open: bool) -> dict:
    """Day range for /api/status from one complete source — never mix fields.

    Live session → quote lane. Sealed / off-market → chain ``day_ohlc``, else
    snapshot SQLite. Missing fields stay 0; they are not filled from another book.
    While the session is open, Dhan's OHLC ``close`` is the previous session and is
    stored as ``prev_close``. After the close, the last trade is the session close.
    """
    raw = getattr(dash, "day_ohlc", None) if dash is not None else None
    if not isinstance(raw, dict):
        raw = {}
    q = quote or {}
    db = snap or {}

    def _pack(src: dict, *, ltp_keys: tuple, prev_keys: tuple, close_keys: tuple, source: str) -> dict | None:
        ltp = _price(*(src.get(k) for k in ltp_keys))
        open_px = _price(src.get("open"))
        high_px = _price(src.get("high"))
        low_px = _price(src.get("low"))
        # A usable day pack needs an LTP or an open. Empty dicts are not a source.
        if ltp <= 0 and open_px <= 0:
            return None
        prev = _price(*(src.get(k) for k in prev_keys))
        close = _price(*(src.get(k) for k in close_keys))
        if close <= 0 and not market_open:
            close = _price(ltp, prev)
        out = {
            "open": open_px,
            "high": high_px,
            "low": low_px,
            "close": close,
            "ltp": ltp if ltp > 0 else _price(spot),
            "source": source,
        }
        if prev > 0:
            out["prev_close"] = prev
        if src.get("as_of"):
            out["as_of"] = src["as_of"]
        return out

    chosen = None
    if market_open:
        chosen = _pack(
            q, ltp_keys=("spot", "ltp"), prev_keys=("prev_close",), close_keys=("close",), source="quote",
        )
        if chosen is None:
            chosen = _pack(
                raw, ltp_keys=("ltp", "close"), prev_keys=("prev_close",), close_keys=("close",), source="chain",
            )
    else:
        chosen = _pack(
            raw, ltp_keys=("ltp", "close"), prev_keys=("prev_close",), close_keys=("close",), source="chain",
        )
        if chosen is None:
            chosen = _pack(
                db, ltp_keys=("spot",), prev_keys=("prev_close",), close_keys=("close", "spot"), source="snapshot",
            )
        if chosen is None:
            chosen = _pack(
                q, ltp_keys=("spot", "ltp"), prev_keys=("prev_close",), close_keys=("close",), source="quote",
            )
    if chosen is None:
        px = _price(spot)
        return {"open": 0.0, "high": 0.0, "low": 0.0, "close": px, "ltp": px, "source": "none"}
    return chosen


# --------------------------------------------------------------------------
# API REST Endpoints
# --------------------------------------------------------------------------

def _status_readiness_brief() -> dict:
    """Compact readiness for the header banner (degrade_mode enum + reasons)."""
    try:
        from app.readiness import build_readiness
        r = build_readiness(market_open=bool(config.is_market_open()))
        return {
            "ready": bool(r.get("ready")),
            "degrade_mode": r.get("degrade_mode") or "OK",
            "reasons": list(r.get("reasons") or [])[:8],
            "spot_source": ((r.get("probes") or {}).get("spot_source") or {}).get("primary"),
            "nse_fallback": bool(((r.get("probes") or {}).get("nse_fallback") or {}).get("active")),
        }
    except Exception as exc:
        return {
            "ready": False,
            "degrade_mode": "NOT_READY",
            "reasons": [f"readiness_error:{exc}"],
            "spot_source": None,
            "nse_fallback": False,
        }


@app.get("/api/status")
async def get_status(symbol: Optional[str] = None, window: Optional[str] = None):
    """Live quote, market phase, futures basis, DTE, feed mode, timeline countdown."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    idx = config.get_index(sym)
    from app.spot_ticker import latest_quote, get_instant_quote
    from app.live_fetcher import latest as chain_latest

    q = latest_quote(sym) or {}
    # EXTERNAL serve: in-memory quote store is empty — compile from ingest SQLite
    # the same way get_instant_quote does, so Spot Live Quote is not stuck on chain.
    if not q.get("spot") and (config.is_market_open() or config.is_spot_ingest_open()):
        try:
            q = get_instant_quote(sym) or q
        except Exception:
            pass
    pub = chain_latest(sym, win) or {}
    # Clone before any attribute read — never share the published store object.
    dash = _clone_dash_for_read(pub.get("data")) if pub.get("data") is not None else None
    lv = getattr(dash, "levels", None) if dash is not None else None

    def _px(val) -> float | None:
        try:
            n = float(val)
        except (TypeError, ValueError):
            return None
        if n != n or n <= 0:
            return None
        return n

    spot = _px(q.get("spot")) or _px(getattr(lv, "spot", None) if lv is not None else None) or 0.0
    fut = _px(q.get("fut_px")) or _px(getattr(lv, "future_price", None) if lv is not None else None)
    spot_ingest = bool(config.is_spot_ingest_open())
    offmarket_book = None
    if not config.is_market_open():
        # Walls/flip stay on the prior book. Header spot may move once cash
        # pre-open spot ingest is armed (09:00) — do not pin to the sealed close.
        book = await _aload_active_dashboard(sym, win)
        offmarket_book = book
        book_lv = getattr(book, "levels", None) if book is not None else None
        book_spot = float(getattr(book_lv, "spot", 0) or 0) if book_lv is not None else 0.0
        if book_spot > 0 and getattr(book, "source", "") != "DEMO-SYNTHETIC":
            dash = book
            lv = book_lv
            if not spot_ingest:
                spot = book_spot
                book_fut = _px(getattr(book_lv, "future_price", None))
                if book_fut is not None:
                    fut = book_fut
            else:
                # Prefer in-memory quote; else ingest-persisted SQLite LTP.
                if spot <= 0:
                    try:
                        from data.market_snapshot import get_snapshot
                        snap_row = get_snapshot(sym) or {}
                        spot = _px(snap_row.get("spot")) or book_spot
                    except Exception:
                        spot = book_spot
                # Futures stay dark in the auction — do not invent from the book.
    elif spot <= 0:
        dash = _dash_or_503(await _aload_active_dashboard(sym, win), sym)
        spot = float(dash.levels.spot or 0.0)
        fut = _px(getattr(dash.levels, "future_price", None))
        lv = dash.levels
    basis = (fut - spot) if (fut is not None and spot > 0) else None

    today_ist = _get_ist_now().date()
    exp, dte, dte_badge, mode_desc = _resolve_expiry_scope(sym, win)

    from data.pre_post_market import get_current_session_phase, get_pre_market_state
    try:
        sess_phase, sess_label, _ = get_current_session_phase()
    except Exception:
        sess_phase, sess_label = "CLOSED", "Closed"

    now_ist = _get_ist_now()
    sched = compute_session_schedule_info(now_ist)
    h_name = sched.get("holiday_name")

    is_live = config.is_market_open()
    is_morning_briefing = sess_phase == "PRE_MARKET_SETUP"
    is_muhurat_day = sched.get("session_kind") == "muhurat"
    is_pre_session = sess_phase in (
        "PRE_MARKET_SETUP", "PRE_MARKET_ENTRY", "PRE_MARKET_DISCOVERY",
    )
    feed_mode = "LIVE_WEBSOCKET" if is_live else ("PREOPEN_SPOT" if spot_ingest else "OFFLINE_AUTOSWITCH")
    if is_muhurat_day and is_pre_session and not is_live:
        session_title = "Muhurat pre-open · prior-session book"
        feed_badge = "🪔 Muhurat pre-open"
        feed_source = "Session Snapshot"
        pollers_status = "Pre-open poller"
        feed_subtext = (
            "Laxmi Pujan holiday for expiry roll-back; Muhurat live window arms at the bell. "
            "Walls/flip are the prior session until continuous trade."
        )
    elif spot_ingest and not is_live:
        session_title = "Pre-open · index spot ingest"
        feed_badge = "🌅 Pre-open spot"
        feed_source = "Spot WS / REST (09:00)"
        pollers_status = "Spot ingest active · futures from 09:15"
        feed_subtext = (
            "Index spot/VIX may print in the cash auction. Walls/flip remain the prior session "
            "until continuous trade. Futures stay dark until 09:15."
        )
    elif is_morning_briefing:
        session_title = "Morning briefing · prior-session book"
        feed_badge = "🌅 Prior-session book"
        feed_source = "Session Snapshot"
        pollers_status = "Idle until 08:50"
        feed_subtext = "Walls, flip, and OI time are the previous session. Dhan stays idle until 08:50."
    else:
        session_title = "Ingestion: WebSocket Stream" if is_live else "Ingestion: Offline Snapshot"
        feed_badge = "🟢 WebSocket Live" if is_live else "🛑 Offline Snapshot"
        feed_source = "0ms Direct Memory" if is_live else "Session Snapshot"
        pollers_status = "Active (1s Push)" if is_live else "Paused"
        feed_subtext = "Live direct exchange tick stream" if is_live else "Tick stream paused · Broker pollers idle"
        if is_live and getattr(dash, "spot_stale", False):
            held_m = max(1, int(float(getattr(dash, "spot_held_s", 0) or 0) // 60))
            feed_badge = "Stale spot"
            feed_subtext = (
                f"Chain spot unchanged for {held_m}m. This print is not a live tick."
            )
    # Prefer the loaded book for status (may be off-market sealed). Fill seal gaps only.
    status_dash = dash if dash is not None else offmarket_book
    pm_st = _fill_pm_walls_from_book(dict(get_pre_market_state(sym) or {}), status_dash)
    _attach_opening_watch(pm_st, symbol=sym, dash=status_dash)
    is_pre_bell_ephemeral = _is_pre_bell_ephemeral(now_ist, sess_phase, pm_st)

    from data.dhan import token_status
    from data.dhan_renew import public_status as renew_status
    dhan_st = token_status()

    from data.market_snapshot import get_snapshot, resolve_offmarket_snapshot
    db_snap = (resolve_offmarket_snapshot(sym) if not is_live else get_snapshot(sym)) or {}
    # During cash pre-open the sealed book is yesterday by design; do not
    # overwrite the Pre-open badge with "Stale snapshot".
    if not is_live and not spot_ingest and db_snap.get("stale_session"):
        book_day = None
        fetched = getattr(dash, "fetched_at", None)
        if fetched is not None and hasattr(fetched, "astimezone"):
            from data.market_snapshot import _IST
            book_day = fetched.astimezone(_IST).date().isoformat()
        if book_day != db_snap.get("expected_session"):
            feed_badge = "🛑 Stale snapshot"
            feed_source = "Old session snapshot"
            from data.market_snapshot import format_ist_stamp, session_date_label
            stamp = format_ist_stamp(db_snap.get("as_of")) or "has no timestamp"
            expected = session_date_label(db_snap.get("expected_session")) or db_snap.get("expected_session")
            feed_subtext = (
                f"Newest snapshot is {stamp}. "
                f"Last session is {expected}. "
                "This is not that close."
            )
    data_refreshed_at = ""
    if not is_live:
        refreshed_src = getattr(offmarket_book, "fetched_at", None) or getattr(dash, "fetched_at", None) or db_snap.get("as_of")
        data_refreshed_at = _fmt_snapshot_as_of(refreshed_src)
        if not spot_ingest and not feed_subtext.startswith("Newest snapshot"):
            from app.dhan_sync import offmarket_refresh_line
            feed_subtext = offmarket_refresh_line(data_refreshed_at, morning=is_morning_briefing)
    real_ohlc = _status_day_ohlc(dash, q, db_snap, spot, is_live)
    # India VIX: one source. Live → quote lane; off-market → chain, else snapshot.
    vix_from_dash = getattr(dash, "india_vix", None) if dash is not None else None
    vix_last = None
    vix_pct = None
    vix_source = None

    def _vix_num(val):
        try:
            n = float(val)
        except (TypeError, ValueError):
            return None
        if n != n or n <= 0:
            return None
        return n

    if is_live:
        vix_last = _vix_num(q.get("vix"))
        if vix_last is not None:
            vix_source = "quote"
            try:
                vix_pct = float(q["vix_chg"]) if q.get("vix_chg") is not None else None
            except (TypeError, ValueError):
                vix_pct = None
        else:
            vix_last = _vix_num((vix_from_dash or {}).get("last") if isinstance(vix_from_dash, dict) else None)
            if vix_last is not None:
                vix_source = "chain"
    else:
        vix_last = _vix_num((vix_from_dash or {}).get("last") if isinstance(vix_from_dash, dict) else None)
        if vix_last is not None:
            vix_source = "chain"
        else:
            vix_last = _vix_num(db_snap.get("vix"))
            if vix_last is not None:
                vix_source = "snapshot"
    real_vix = {
        "last": vix_last,
        "change": None,
        "pct_change": vix_pct,
        "source": vix_source,
    }

    sched = compute_session_schedule_info(now_ist)
    sot_dash = status_dash if status_dash is not None else dash
    sot = _spot_sot_pack(sot_dash, sym) if sot_dash is not None else {
        "spot": spot,
        "chain_spot": 0.0,
        "spot_source": "quote" if spot > 0 else None,
        "spot_stale": False,
        "spot_held_s": 0.0,
        "chain_spot_missing": bool(spot > 0),
    }
    # Header display spot stays on the quote lane when live; book geometry is chain_spot.
    if spot > 0:
        sot["spot"] = spot
        if not sot.get("spot_source") or (is_live and q.get("spot")):
            sot["spot_source"] = "quote" if (is_live and _px(q.get("spot"))) else sot.get("spot_source")

    return {
        "symbol": sym,
        "label": idx.label,
        "exchange": idx.exchange,
        "lot_size": idx.lot_size,
        "spot": sot["spot"],
        "chain_spot": sot["chain_spot"],
        "spot_source": sot["spot_source"],
        "spot_stale": bool(sot.get("spot_stale")),
        "spot_held_s": sot.get("spot_held_s") or 0.0,
        "chain_spot_missing": bool(sot.get("chain_spot_missing")),
        "future_price": fut,
        "basis": basis,
        "day_ohlc": real_ohlc,
        "india_vix": real_vix,
        "session_phase": sess_phase,
        "session_label": sched["phase_badge"],
        "session_schedule": sched,
        "next_phase_countdown": sched["exec_phase_countdown"],
        "is_market_open": is_live,
        "is_spot_ingest_open": spot_ingest,
        "is_morning_briefing": is_morning_briefing,
        "feed_mode": feed_mode,
        "feed_title": session_title,
        "feed_badge": feed_badge,
        "feed_source": feed_source,
        "pollers_status": pollers_status,
        "feed_subtext": feed_subtext,
        "data_refreshed_at": data_refreshed_at,
        "expiry_target": exp.strftime("%d-%b-%Y"),
        "dte": dte,
        "dte_badge": dte_badge,
        "mode_desc": mode_desc,
        "pre_market": pm_st,
        "is_pre_bell_ephemeral": is_pre_bell_ephemeral,
        "dhan_token": {
            "present": dhan_st.get("present", False),
            "hours_left": dhan_st.get("hours_left", 0.0),
            "source": dhan_st.get("source", "none"),
            "expired": bool(dhan_st.get("expired")),
            **renew_status(),
        },
        "ist_time": _fmt_ist_clock(),
        "readiness": _status_readiness_brief(),
    }


# 8 Dec: /api/liquidation logged 207 slow responses. The handler parsed SPAN
# on the event loop for every poll. Share one payload for a short TTL.
_LIQUIDATION_TTL_S = 4.0
_LIQUIDATION_CACHE: Dict[str, tuple] = {}  # symbol -> (stored_at, payload)
_LIQUIDATION_LOCK = threading.Lock()
_LIQUIDATION_INFLIGHT: Dict[str, threading.Event] = {}


def _liquidation_cached(sym: str) -> Optional[dict]:
    with _LIQUIDATION_LOCK:
        hit = _LIQUIDATION_CACHE.get(sym)
        if hit and (time.time() - hit[0]) < _LIQUIDATION_TTL_S:
            return dict(hit[1])
    return None


def _reset_liquidation_cache() -> None:
    """Tests clear the short TTL so cases do not poison each other."""
    with _LIQUIDATION_LOCK:
        _LIQUIDATION_CACHE.clear()
        _LIQUIDATION_INFLIGHT.clear()


@app.get("/api/footprint-5m")
async def get_footprint_5m(
    symbol: Optional[str] = None,
    instrument: str = "FUT",
    bin_pts: Optional[float] = None,
    bars: int = 10,
    day: Optional[str] = None,
    window: Optional[str] = None,
):
    """5-Minute Footprint Candles (Bid x Ask cells, Bar POC, Delta, CVD, 3x imbalances)."""
    sym = config.index_key(symbol or _ACTIVE_STATE["symbol"])
    win = window or _ACTIVE_STATE["window"]
    try:
        from app.footprint import get_footprint_payload
        lim = max(1, min(30, int(bars)))
        return await asyncio.to_thread(
            get_footprint_payload, sym, instrument=instrument, bin_pts=bin_pts, n_bars=lim, day=day, window=win,
        )
    except Exception as exc:
        log.warning("footprint 5m: %s", exc)
        return JSONResponse(status_code=500, content={
            "symbol": sym,
            "instrument": str(instrument or "FUT").upper(),
            "bars": [],
            "error": str(exc),
        })


@app.get("/api/orderbook-heatmap")
async def get_orderbook_heatmap(
    symbol: Optional[str] = None,
    instrument: str = "FUT",
    limit: int = 90,
    window: Optional[str] = None,
):
    """Live Orderbook (20-level NSE / 5-level fallback) DOM + Price x Time slices."""
    sym = config.index_key(symbol or _ACTIVE_STATE["symbol"])
    win = window or _ACTIVE_STATE["window"]
    try:
        from app.orderbook_tape import get_heatmap_payload
        lim = max(10, min(180, int(limit)))
        return await asyncio.to_thread(get_heatmap_payload, sym, instrument=instrument, limit=lim, window=win)
    except Exception as exc:
        log.warning("orderbook heatmap: %s", exc)
        return JSONResponse(status_code=500, content={
            "symbol": sym,
            "instrument": str(instrument or "FUT").upper(),
            "slices": [],
            "dom": None,
            "error": str(exc),
        })


# 16/17-Dec: /api/strike-heatmap was the slowest poll (128 then 254).
# Share one build per symbol/mode/metric for a few seconds.
_STRIKE_HM_TTL_S = 4.0
_STRIKE_HM_CACHE: Dict[tuple, tuple] = {}
_STRIKE_HM_LOCK = threading.Lock()
_STRIKE_HM_INFLIGHT: Dict[tuple, threading.Event] = {}


def _strike_hm_cached(key: tuple) -> Optional[dict]:
    with _STRIKE_HM_LOCK:
        hit = _STRIKE_HM_CACHE.get(key)
        if hit and (time.time() - hit[0]) < _STRIKE_HM_TTL_S:
            return dict(hit[1])
    return None


def _reset_strike_hm_cache() -> None:
    with _STRIKE_HM_LOCK:
        _STRIKE_HM_CACHE.clear()
        _STRIKE_HM_INFLIGHT.clear()


@app.get("/api/strike-heatmap")
async def get_strike_heatmap(
    symbol: Optional[str] = None,
    mode: str = "expiry",
    metric: str = "net_gex",
    band_steps: int = 8,
    limit: int = 48,
    window: Optional[str] = None,
):
    """2D Strike Heatmap. TTL + single-flight so Lite polls share one build."""
    sym = config.index_key(symbol or _ACTIVE_STATE["symbol"])
    key = (sym, str(mode or "expiry"), str(metric or "net_gex"), int(band_steps), int(limit))
    cached = _strike_hm_cached(key)
    if cached is not None:
        return cached
    leader = False
    waiter: Optional[threading.Event] = None
    with _STRIKE_HM_LOCK:
        waiter = _STRIKE_HM_INFLIGHT.get(key)
        if waiter is None:
            waiter = threading.Event()
            _STRIKE_HM_INFLIGHT[key] = waiter
            leader = True
    if not leader:
        await asyncio.to_thread(waiter.wait, 8.0)
        cached = _strike_hm_cached(key)
        if cached is not None:
            return cached
    try:
        payload = await _strike_heatmap_impl(
            symbol=sym, mode=mode, metric=metric, band_steps=band_steps, limit=limit, window=window,
        )
        if isinstance(payload, dict) and not payload.get("error"):
            with _STRIKE_HM_LOCK:
                _STRIKE_HM_CACHE[key] = (time.time(), dict(payload))
        return payload
    finally:
        if leader and waiter is not None:
            with _STRIKE_HM_LOCK:
                if _STRIKE_HM_INFLIGHT.get(key) is waiter:
                    _STRIKE_HM_INFLIGHT.pop(key, None)
            waiter.set()


async def _strike_heatmap_impl(
    symbol: Optional[str] = None,
    mode: str = "expiry",
    metric: str = "net_gex",
    band_steps: int = 8,
    limit: int = 48,
    window: Optional[str] = None,
):
    """2D Strike Heatmap payload: Strike × Expiry or Strike × Time."""
    sym = config.index_key(symbol or _ACTIVE_STATE["symbol"])
    win = window or _ACTIVE_STATE["window"]
    from analytics.strike_heatmap import (
        build_strike_heatmap_expiry,
        build_strike_heatmap_time,
        extract_strike_snapshot_cells,
        ist_from_dt,
        normalize_metric,
        normalize_mode,
        walls_from_dash,
    )
    m_mode = normalize_mode(mode)
    m_metric = normalize_metric(metric)
    steps_n = max(3, min(20, int(band_steps)))
    lim = max(1, min(180, int(limit)))

    dash = await _aload_active_dashboard(sym, win)
    if dash is None:
        if m_mode == "expiry":
            return JSONResponse(status_code=503, content={
                "symbol": sym,
                "mode": m_mode,
                "metric": m_metric,
                "empty": True,
                "strikes": [],
                "x_labels": [],
                "cells": [],
                "note": f"Dashboard snapshot unavailable for {sym}.",
            })

    try:
        if m_mode == "expiry":
            term_dash = await asyncio.to_thread(_load_term_dashboard, sym, dash)
            payload = await asyncio.to_thread(
                build_strike_heatmap_expiry,
                term_dash,
                symbol=sym,
                metric=m_metric,
                band_steps=steps_n,
            )
            return _attach_spot_sot(payload, term_dash, sym)

        from app.strike_heatmap_store import load_time_slices
        slices = await asyncio.to_thread(load_time_slices, sym, None, lim)
        sot = _spot_sot_pack(dash, sym) if dash is not None else {"spot": 0.0}
        # Center Strike × Time on book/chain spot (never quote LTP) so rows align with stored greeks.
        slice_spot = float(slices[-1].get("spot") or 0.0) if slices else 0.0
        book_spot = float(sot.get("chain_spot") or slice_spot or sot.get("spot") or 0.0)
        levels = getattr(dash, "levels", None) if dash is not None else None
        walls = walls_from_dash(dash) if dash is not None else None

        # If no persisted slices exist yet on disk, show the current live slice (1 column) rather than inventing history.
        if not slices and dash is not None and not bool(getattr(dash, "is_degraded", False)):
            src_lower = str(getattr(dash, "source", "") or "").lower()
            if not any(k in src_lower for k in ("demo", "synthetic", "mock", "test")):
                cur_rows = extract_strike_snapshot_cells(dash, band_steps=steps_n + 4)
                if cur_rows:
                    fa = getattr(dash, "fetched_at", None)
                    ist_hm = ist_from_dt(fa if isinstance(fa, datetime) else None).strftime("%H:%M")
                    slices = [{"time_ist": ist_hm, "spot": book_spot, "rows": cur_rows}]

        payload = await asyncio.to_thread(
            build_strike_heatmap_time,
            slices,
            symbol=sym,
            spot=book_spot,
            metric=m_metric,
            band_steps=steps_n,
            walls=walls,
            oi_stale=bool(getattr(levels, "oi_stale", False)) if levels is not None else False,
            is_degraded=bool(getattr(dash, "is_degraded", False)) if dash is not None else False,
            source=str(getattr(dash, "source", "") or "") if dash is not None else "",
            oi_timestamp=getattr(levels, "oi_timestamp", None) if levels is not None else None,
            fetched_at=getattr(dash, "fetched_at", None) if dash is not None else None,
        )
        return _attach_spot_sot(payload, dash, sym) if dash is not None else payload
    except Exception as exc:
        log.warning("strike heatmap (%s/%s): %s", sym, m_mode, exc)
        return JSONResponse(status_code=500, content={
            "symbol": sym,
            "mode": m_mode,
            "metric": m_metric,
            "empty": True,
            "strikes": [],
            "x_labels": [],
            "cells": [],
            "error": str(exc),
        })


# 16/17-Dec: /api/orderflow-insights logged 79 then 205 slow responses.
_OF_INSIGHTS_TTL_S = 4.0
_OF_INSIGHTS_CACHE: Dict[tuple, tuple] = {}
_OF_INSIGHTS_LOCK = threading.Lock()
_OF_INSIGHTS_INFLIGHT: Dict[tuple, threading.Event] = {}


def _of_insights_cached(key: tuple) -> Optional[dict]:
    with _OF_INSIGHTS_LOCK:
        hit = _OF_INSIGHTS_CACHE.get(key)
        if hit and (time.time() - hit[0]) < _OF_INSIGHTS_TTL_S:
            return dict(hit[1])
    return None


def _reset_of_insights_cache() -> None:
    with _OF_INSIGHTS_LOCK:
        _OF_INSIGHTS_CACHE.clear()
        _OF_INSIGHTS_INFLIGHT.clear()


@app.get("/api/orderflow-insights")
async def get_orderflow_insights(
    symbol: Optional[str] = None,
    day: Optional[str] = None,
    refresh: bool = True,
    all_symbols: bool = False,
):
    """Heatmap + footprint insights with persisted price levels (FUT).

    Default: active symbol. Pass ``all_symbols=1`` for Nifty + Bank Nifty + Sensex.
    Insights upsert into ``orderflow_tape.db`` with level / level_lo / level_hi.
    Polls inside the TTL share one build.
    """
    all_flag = bool(all_symbols or (symbol or "").strip().upper() in ("ALL", "*"))
    sym = None if all_flag else config.index_key(symbol or _ACTIVE_STATE["symbol"])
    key = ("ALL" if all_flag else sym, day or "", bool(refresh))
    cached = _of_insights_cached(key)
    if cached is not None:
        return cached
    leader = False
    waiter: Optional[threading.Event] = None
    with _OF_INSIGHTS_LOCK:
        waiter = _OF_INSIGHTS_INFLIGHT.get(key)
        if waiter is None:
            waiter = threading.Event()
            _OF_INSIGHTS_INFLIGHT[key] = waiter
            leader = True
    if not leader:
        await asyncio.to_thread(waiter.wait, 8.0)
        cached = _of_insights_cached(key)
        if cached is not None:
            return cached
    try:
        from app.orderflow_insights import get_insights_payload
        payload = await asyncio.to_thread(get_insights_payload, sym, day=day, refresh=refresh)
        if isinstance(payload, dict) and not payload.get("error"):
            with _OF_INSIGHTS_LOCK:
                _OF_INSIGHTS_CACHE[key] = (time.time(), dict(payload))
        return payload
    except Exception as exc:
        log.warning("orderflow insights: %s", exc)
        return JSONResponse(status_code=500, content={
            "session_date": day,
            "insights": [],
            "levels": [],
            "error": str(exc),
        })
    finally:
        if leader and waiter is not None:
            with _OF_INSIGHTS_LOCK:
                if _OF_INSIGHTS_INFLIGHT.get(key) is waiter:
                    _OF_INSIGHTS_INFLIGHT.pop(key, None)
            waiter.set()


@app.get("/api/liquidation")
async def get_liquidation_map(symbol: Optional[str] = None):
    """Margin-stress bins for the latest local futures session. No network."""
    sym = config.index_key(symbol or _ACTIVE_STATE["symbol"])
    cached = _liquidation_cached(sym)
    if cached is not None:
        return cached
    leader = False
    waiter: Optional[threading.Event] = None
    with _LIQUIDATION_LOCK:
        waiter = _LIQUIDATION_INFLIGHT.get(sym)
        if waiter is None:
            waiter = threading.Event()
            _LIQUIDATION_INFLIGHT[sym] = waiter
            leader = True
    if not leader:
        await asyncio.to_thread(waiter.wait, 8.0)
        cached = _liquidation_cached(sym)
        if cached is not None:
            return cached
    try:
        from analytics.liquidation_feed import load_liquidation_map
        payload = await asyncio.to_thread(load_liquidation_map, sym)
        if isinstance(payload, dict):
            with _LIQUIDATION_LOCK:
                _LIQUIDATION_CACHE[sym] = (time.time(), dict(payload))
        return payload
    except Exception as exc:
        log.warning("liquidation map: %s", exc)
        return JSONResponse(status_code=500, content={
            "symbol": sym,
            "empty": True,
            "reason": "error",
            "bins": [],
            "reading": "Margin-stress map could not be read.",
            "error": str(exc),
        })
    finally:
        if leader and waiter is not None:
            with _LIQUIDATION_LOCK:
                if _LIQUIDATION_INFLIGHT.get(sym) is waiter:
                    _LIQUIDATION_INFLIGHT.pop(sym, None)
            waiter.set()


@app.get("/api/premarket/path")
async def get_premarket_path(symbol: Optional[str] = None, date: Optional[str] = None):
    """Read-only path events + scored efficiency for one index/session."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    try:
        from analytics.premarket_path import list_path_events, ensure_path_schema
        from data.pre_post_market import get_persisted_auction_record
        ensure_path_schema()
        rec = get_persisted_auction_record(sym, date) or {}
        events = list_path_events(sym, date or rec.get("trade_date"))
        shocks = {
            "atm_straddle_prev": rec.get("atm_straddle_prev"),
            "atm_straddle_projected": rec.get("atm_straddle_projected"),
            "straddle_shock_pct": rec.get("straddle_shock_pct"),
            "projected_strikes": rec.get("projected_strikes") or [],
        }
        return {
            "symbol": sym,
            "trade_date": date or rec.get("trade_date"),
            "gap_regime": rec.get("gap_regime"),
            "thesis_outcome": rec.get("thesis_outcome"),
            "path_efficiency_pct": rec.get("path_efficiency_pct"),
            "path_mfe_pts": rec.get("path_mfe_pts"),
            "path_mae_pts": rec.get("path_mae_pts"),
            "path_scored_at": rec.get("path_scored_at"),
            "path_score_detail": (
                json.loads(rec["path_score_detail_json"])
                if rec.get("path_score_detail_json") else None
            ),
            "option_shocks": shocks,
            "events": events,
        }
    except Exception as exc:
        log.warning("premarket path API: %s", exc)
        return JSONResponse(status_code=500, content={"error": str(exc), "symbol": sym})


@app.get("/api/premarket/regime-stats")
async def get_premarket_regime_stats(
    symbol: Optional[str] = None,
    regime: Optional[str] = None,
    lookback: int = 40,
):
    """Same-regime path base rates for opening-watch confidence."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    reg = (regime or "").upper().strip()
    if not reg:
        try:
            from data.pre_post_market import get_persisted_auction_record
            rec = get_persisted_auction_record(sym) or {}
            reg = str(rec.get("gap_regime") or "")
        except Exception:
            reg = ""
    try:
        from analytics.premarket_path import regime_path_stats
        return regime_path_stats(sym, reg, lookback_sessions=max(1, min(int(lookback), 120)))
    except Exception as exc:
        log.warning("premarket regime-stats API: %s", exc)
        return JSONResponse(status_code=500, content={"error": str(exc), "symbol": sym})


@app.get("/api/indices")
async def get_indices():
    """List available trading indices with verified exchange lot sizes."""
    return [
        {
            "symbol": idx.symbol,
            "label": idx.label,
            "exchange": idx.exchange,
            "lot_size": idx.lot_size,
            "has_weekly": idx.has_weekly,
        }
        for idx in config.INDICES.values()
    ]


@app.post("/api/select-index")
async def select_index(payload: dict = Body(...)):
    """Set active index and calculation window."""
    sym = payload.get("symbol", "NIFTY").upper()
    win = payload.get("window", "current_week")
    if sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        _ACTIVE_STATE["symbol"] = sym
    if win:
        _ACTIVE_STATE["window"] = win
    try:
        from app.ws_spot_feed import set_active_window
        set_active_window(_ACTIVE_STATE["symbol"], _ACTIVE_STATE["window"])
    except Exception:
        pass
    if config.is_market_open():
        _ensure_chain_ingest(_ACTIVE_STATE["symbol"], _ACTIVE_STATE["window"])
    return {"status": "ok", "symbol": _ACTIVE_STATE["symbol"], "window": _ACTIVE_STATE["window"]}


@app.post("/api/save-dhan-token")
async def save_dhan_token(payload: dict = Body(...)):
    """Persist Dhan token to data/.dhan_token."""
    tok = payload.get("token", "").strip()
    if not tok:
        raise HTTPException(status_code=400, detail="Token cannot be empty")
    from data.dhan import write_token
    try:
        write_token(tok)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # write_token already requests a WS reconnect. EXTERNAL serve has no broker
    # lanes — skip Dhan sync there; ingest will pick up the new token on its next
    # pull / reconnect.
    external = os.environ.get("COCKPIT_INGEST_EXTERNAL", "").strip() == "1"
    sync: dict = {"status": "skipped", "reason": "external_serve"}
    if not external:
        from app.dhan_sync import request_sync
        sync = request_sync("token", window=_ACTIVE_STATE.get("window") or "current_week")
    if sync.get("status") == "started":
        message = "Dhan token saved. Feed reconnecting; syncing the book from Dhan."
    elif sync.get("status") == "already_running":
        message = "Dhan token saved. Feed reconnecting; a sync is already running."
    elif external:
        message = "Dhan token saved. Spot feed will reconnect; ingest uses the new token on the next pull."
    else:
        message = "Dhan token saved. Spot feed reconnecting."
    return {"status": "saved", "message": message, "sync": sync}


@app.post("/api/renew-dhan-token")
async def renew_dhan_token_endpoint():
    """Extend an active Dhan access token by 24h via Dhan GET /v2/RenewToken."""
    from data.dhan_renew import renew_token
    try:
        result = await asyncio.to_thread(renew_token)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Token renewal failed ({type(exc).__name__})") from exc
    hours = result.get("hours_left")
    msg = (
        f"Dhan token renewed ({hours:.1f}h left). Spot feed reconnecting."
        if isinstance(hours, (int, float))
        else "Dhan token renewed. Spot feed reconnecting."
    )
    return {
        "status": "renewed",
        "message": msg,
        "hours_left": hours,
        "exp": result.get("exp"),
        "expiry_time": result.get("expiry_time"),
    }


@app.get("/api/dhan-token/auto-renew")
def get_dhan_auto_renew():
    from data.dhan_renew import get_auto_renew_mode
    return {"enabled": get_auto_renew_mode()}


@app.post("/api/dhan-token/auto-renew")
def set_dhan_auto_renew(payload: dict = Body(...)):
    """Toggle from the Dhan token card. See data/dhan_renew.py for the schedule."""
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="'enabled' must be true or false")
    from data.dhan_renew import public_status, set_auto_renew_mode
    try:
        on = set_auto_renew_mode(enabled)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not save the auto-renew setting ({type(exc).__name__})") from exc
    return {
        "enabled": on,
        "message": "Dhan token auto-renew ON." if on else "Dhan token auto-renew OFF.",
        **public_status(),
    }


def _card_float(value, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def resolve_pinned_card_fields(record: dict, active_idea, ws_ltp: float | None = None) -> dict:
    """Premium for a pinned cockpit card.

    A websocket tick or a chain price on the live idea is the LTP. Anything else
    is the stored entry, marked estimated. The latch must not replace that entry.
    """
    entry = _card_float(record.get("initial_ltp")) or _card_float(record.get("entry_ltp"))
    idea_ltp = _card_float(getattr(active_idea, "current_ltp", 0.0)) if active_idea is not None else 0.0
    source = str(getattr(active_idea, "quote_source", "") or "") if active_idea is not None else ""
    ws = _card_float(ws_ltp)
    ws_live = bool(active_idea is not None and getattr(active_idea, "is_ws_live", False) and idea_ltp > 0)

    if ws > 0:
        current, estimated, origin = ws, False, "ws"
    elif ws_live or (source == "ws" and idea_ltp > 0):
        current, estimated, origin = idea_ltp, False, "ws"
    elif source == "chain" and idea_ltp > 0:
        current, estimated, origin = idea_ltp, False, "chain"
    elif source not in ("entry", "estimated") and active_idea is not None and idea_ltp > 0:
        current, estimated, origin = idea_ltp, False, "chain"
    else:
        current, estimated, origin = entry, True, "entry"

    def _idea_or_record(attr: str, *record_keys: str) -> float:
        if not estimated and active_idea is not None:
            live = _card_float(getattr(active_idea, attr, 0.0))
            if live > 0:
                return live
        for key in record_keys:
            stored = _card_float(record.get(key))
            if stored > 0:
                return stored
        return 0.0

    score = None
    if active_idea is not None and getattr(active_idea, "quality_score", None) is not None:
        try:
            score = int(active_idea.quality_score)
        except (TypeError, ValueError):
            score = None
    if score is None:
        for key in ("current_score", "initial_score", "quality_score"):
            raw = record.get(key)
            if raw is None or raw == "":
                continue
            try:
                score = int(raw)
                break
            except (TypeError, ValueError):
                continue
    if score is None:
        score = 0

    return {
        "entry_ltp": entry,
        "current_ltp": current,
        "ltp_estimated": estimated,
        "quote_source": origin,
        "quality_score": score,
        "target_1": _idea_or_record("target_1", "target_1"),
        "target_2": _idea_or_record("target_2", "target_2"),
        "stop_loss": _idea_or_record("stop_loss", "stop_loss"),
        "spot_invalidation": _card_float(record.get("spot_invalidation")) or _idea_or_record("spot_invalidation", "spot_invalidation"),
        "spot_invalidation_text": (
            record.get("spot_invalidation_text")
            or (getattr(active_idea, "spot_invalidation_text", "") if active_idea is not None else "")
            or ""
        ),
    }


def _timing_header(stages: dict[str, float]) -> str:
    """Server-Timing value. ``dur`` is milliseconds, per the header spec."""
    return ", ".join(f"{name};dur={ms:.1f}" for name, ms in stages.items())


def _with_stage_timing(payload, stages: dict[str, float], status_code: int = 200) -> JSONResponse:
    """Return the payload unchanged and publish the stage split for the slow-request log."""
    from fastapi.encoders import jsonable_encoder
    from app.obs.http import note_stage_timings

    note_stage_timings(stages)
    return JSONResponse(
        content=jsonable_encoder(payload),
        status_code=status_code,
        headers={"Server-Timing": _timing_header(stages)},
    )


# 3-Dec: /api/cockpit-data logged 586 slow responses. Tabs poll faster than the
# build; share one payload for a short TTL and single-flight concurrent builds.
# 15-Dec: still 2.4k slows at 2s TTL — widen slightly so Lite polls share more hits.
_COCKPIT_DATA_TTL_S = 3.0
_COCKPIT_DATA_CACHE: Dict[tuple, tuple] = {}  # key -> (expires_at, payload)
_COCKPIT_DATA_LOCK = threading.RLock()
_COCKPIT_DATA_INFLIGHT: Dict[tuple, threading.Event] = {}


def _cockpit_data_cached(sym: str, win: str) -> Optional[dict]:
    key = (sym, win)
    with _COCKPIT_DATA_LOCK:
        hit = _COCKPIT_DATA_CACHE.get(key)
        if hit and hit[0] > time.time():
            return dict(hit[1])
    return None


def _cockpit_data_store(sym: str, win: str, payload: dict) -> None:
    key = (sym, win)
    with _COCKPIT_DATA_LOCK:
        _COCKPIT_DATA_CACHE[key] = (time.time() + _COCKPIT_DATA_TTL_S, dict(payload))
        if len(_COCKPIT_DATA_CACHE) > 24:
            now = time.time()
            for old in [k for k, v in _COCKPIT_DATA_CACHE.items() if v[0] <= now]:
                _COCKPIT_DATA_CACHE.pop(old, None)


def _reset_cockpit_data_cache() -> None:
    """Tests clear the short TTL + inflight table so cases do not poison each other."""
    with _COCKPIT_DATA_LOCK:
        _COCKPIT_DATA_CACHE.clear()
        _COCKPIT_DATA_INFLIGHT.clear()


@app.get("/api/cockpit-data")
@app.get("/api/market/dashboard")
async def get_cockpit_data(
    symbol: Optional[str] = None,
    window: Optional[str] = None,
):
    """Cockpit Tab: Executive strip, 8 KPIs, Gamma Blast, Ladder, Candidate structures, Pinned setups."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    idx = config.get_index(sym)
    key = (sym, win)
    # Two attempts: follow an in-flight build, or steal the slot if the leader hung.
    # Never let a timed-out follower stampede a second full build beside a live leader.
    for _attempt in range(2):
        cached = _cockpit_data_cached(sym, win)
        if cached is not None:
            return _with_stage_timing(cached, {"load": 0.0, "build": 0.0, "cache": 1.0})
        leader = False
        waiter: Optional[threading.Event] = None
        with _COCKPIT_DATA_LOCK:
            inflight = _COCKPIT_DATA_INFLIGHT.get(key)
            if inflight is not None:
                waiter = inflight
            else:
                waiter = threading.Event()
                _COCKPIT_DATA_INFLIGHT[key] = waiter
                leader = True
        if not leader:
            finished = await asyncio.to_thread(waiter.wait, 8.0)
            cached = _cockpit_data_cached(sym, win)
            if cached is not None:
                return _with_stage_timing(cached, {"load": 0.0, "build": 0.0, "cache": 1.0})
            with _COCKPIT_DATA_LOCK:
                # Hung or empty leader: clear only our waited event, then retry as leader.
                if _COCKPIT_DATA_INFLIGHT.get(key) is waiter:
                    _COCKPIT_DATA_INFLIGHT.pop(key, None)
            if finished:
                # Leader finished without a cacheable payload (e.g. 503) — one rebuild.
                continue
            continue
        started = time.perf_counter()
        try:
            dash = await _aload_active_dashboard(sym, win)
            load_ms = (time.perf_counter() - started) * 1000.0
            if dash is None or getattr(dash, "levels", None) is None:
                return _with_stage_timing(
                    {"symbol": sym, "spot": 0, "kpis": {}, "error": "dashboard_unavailable"},
                    {"load": load_ms},
                    status_code=503,
                )
            started = time.perf_counter()
            payload = await asyncio.to_thread(_build_cockpit_data_sync, sym, win, idx, dash)
            build_ms = (time.perf_counter() - started) * 1000.0
            _cockpit_data_store(sym, win, payload)
            return _with_stage_timing(payload, {"load": load_ms, "build": build_ms})
        finally:
            with _COCKPIT_DATA_LOCK:
                if _COCKPIT_DATA_INFLIGHT.get(key) is waiter:
                    _COCKPIT_DATA_INFLIGHT.pop(key, None)
            waiter.set()
    return _with_stage_timing(
        {"symbol": sym, "spot": 0, "kpis": {}, "error": "dashboard_unavailable"},
        {"load": 0.0, "build": 0.0},
        status_code=503,
    )


@app.post("/api/expiry/freeze")
async def expiry_freeze(symbol: Optional[str] = None):
    """Lock the expiry anchors now. Paper. Does not journal a score."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = _ACTIVE_STATE["window"]
    dash = await _aload_active_dashboard(sym, win)
    if dash is None or getattr(dash, "levels", None) is None:
        return JSONResponse({"ok": False, "error": "dashboard_unavailable"}, status_code=503)
    from app.expiry_desk import NotExpiryError, freeze_now

    levels = dash.levels
    try:
        frozen = freeze_now(
            sym,
            getattr(dash, "oi_strikes", None) or [],
            float(getattr(levels, "spot", 0.0) or 0.0),
            float(getattr(levels, "magnet", 0.0) or 0.0),
            getattr(dash, "fetched_at", None),
        )
    except NotExpiryError:
        return JSONResponse({"ok": False, "error": "not_expiry"}, status_code=409)
    except Exception as exc:
        log.warning("expiry freeze failed: %s", exc)
        return JSONResponse({"ok": False, "error": "freeze_failed"}, status_code=503)
    return {"ok": True, "freeze": frozen}


def _build_cockpit_data_sync(sym: str, win: str, idx: Any, dash: DashboardData) -> dict:
    sot = _spot_sot_pack(dash, sym)
    spot = float(sot["spot"] or 0)
    chain_spot = float(sot["chain_spot"] or 0)
    spot_source = sot["spot_source"]

    if config.is_market_open():
        _kick_commentary_eval(sym, dash)

    # 8 KPI cards (including Max Pain and IOAS Directional Bias)
    _ensure_dash_dex(dash)
    flip_val = _extract_active_gamma_flip(dash, sym)
    dex_flip_val = _extract_active_dex_flip(dash)
    net_gex_val = float(getattr(dash.levels, "total_net_gex", 0.0) or 0.0)
    net_dex_val = float(getattr(dash.levels, "total_net_dex", 0.0) or 0.0)
    call_d_wall = float(getattr(dash.levels, "call_delta_wall", 0.0) or 0.0)
    put_d_wall = float(getattr(dash.levels, "put_delta_wall", 0.0) or 0.0)
    pcr_val = _extract_active_pcr(dash)
    mp_raw = getattr(dash.levels, "max_pain", None)
    try:
        mp_val = float(mp_raw) if mp_raw is not None and float(mp_raw) > 0 else None
    except (TypeError, ValueError):
        mp_val = None
    magnet_val = float(getattr(dash.levels, "magnet", 0.0) or 0.0)

    bias_res = _compute_active_directional_bias(dash, sym)
    bias_color = "var(--go)" if bias_res.score >= BIAS_MILD else ("var(--stop)" if bias_res.score <= -BIAS_MILD else "var(--spark)")

    if flip_val:
        dist_flip = flip_val - spot
        dist_sign = "+" if dist_flip >= 0 else ""
        flip_sub = f"{dist_sign}{dist_flip:,.0f} pts · Call−put balance"
    else:
        flip_sub = "No zero-crossing in ±10%"

    put_role = str(getattr(dash.view, "put_wall_role", "") or "")
    call_wall_px = float(dash.levels.call_wall or 0)
    put_wall_px = float(dash.levels.put_wall or 0)
    shared_gamma = call_wall_px > 0 and abs(call_wall_px - put_wall_px) < 1.0
    call_sub = "Shared gamma strike" if shared_gamma else "Call-gamma concentration"
    if shared_gamma:
        put_sub = "Same strike"
    elif "below" in put_role:
        put_sub = "Put-gamma concentration · below balance"
    elif put_role == "unknown" or not put_role:
        put_sub = "Put-gamma concentration"
    else:
        put_sub = "Put-gamma concentration · at or above balance"

    pcr_sub = _pcr_caption(dash)

    expired_book = bool(getattr(dash.levels, "near_book_expired", False))
    if expired_book:
        call_sub = "Near book expired"
        put_sub = "Near book expired"
    kpis = {
        "call_wall": {
            "val": None if expired_book else float(dash.levels.call_wall or 0),
            "sub": call_sub,
        },
        "put_wall": {
            "val": None if expired_book else float(dash.levels.put_wall or 0),
            "sub": put_sub,
        },
        "gamma_flip": {"val": flip_val, "sub": flip_sub, "raw": flip_val},
        "max_pain": {
            "val": mp_val,
            "sub": (
                "Settlement strike unavailable"
                if mp_val is None
                else f"{abs(spot - mp_val):,.0f} pts from spot · settlement strike"
            ),
        },
        "directional_bias": {
            "val": f"{bias_res.score:+.2f}",
            # Only skew and India VIX move the number (analytics/directional_bias.py).
            "sub": f"{bias_res.regime} · {BIAS_SCOPE_LABEL}",
            "raw": round(bias_res.score, 2),
            "color": bias_color,
        },
        "regime": {
            "val": str(dash.view.regime or "NEUTRAL").upper(),
            "sub": f"Mode: {dash.view.mode_label or dash.view.bias or 'Neutral'}",
            **_book_conflict_kpi(dash.view),
            # Vendor put−call IV gap (vol pts) per expiry; gamma uses vendor IV as-is.
            "iv_parity_gap": dict(getattr(dash.levels, "iv_parity_gap", None) or {}),
        },
        "net_gex": {"val": _fmt_gex(net_gex_val), "sub": "Writer imbalance (call−put GEX)"},
        "net_dex": {
            "val": _fmt_gex(net_dex_val),
            "sub": (
                "Inventory δ map (not direction)"
                if dex_flip_val is None
                else f"DEX flip {dex_flip_val:,.0f} · inventory map (not direction)"
            ),
            "raw": net_dex_val,
            "call_delta_wall": call_d_wall or None,
            "put_delta_wall": put_d_wall or None,
            "dex_flip": dex_flip_val,
        },
        "hedge_pressure": {
            "val": getattr(dash.view, "hedge_pressure", None),
            "sub": "Conditional under short_call_short_put",
        },
        "pcr_oi": {"val": None if pcr_val is None else f"{pcr_val:.2f}", "sub": pcr_sub},
    }

    # Gamma Price Ladder: ATM band plus key GEX levels so walls/max-pain are never off-chart.
    ladder = []
    step = float(idx.strike_step)
    standing_oi = _standing_oi(dash, spot, float(idx.band_pts))
    center = round(spot / step) * step
    strike_set = {center + (offset * step) for offset in range(-6, 7)}
    session_day = _get_ist_now().strftime("%Y-%m-%d")
    try:
        from analytics.session_map import load_prior_marks
        prior_marks = load_prior_marks(sym, session_day)
    except Exception as exc:
        log.debug("prior session marks: %s", exc)
        prior_marks = None
    developing_tpo = None
    try:
        from analytics.position_context import tpo_context_for
        tpo_ctx = tpo_context_for(sym, session_day, spot, getattr(dash, "source", None))
        value_area = tpo_ctx.get("value_area") or {"text": "No prior value area.", "inside": None}
        developing_tpo = tpo_ctx.get("developing_tpo")
    except Exception as exc:
        log.debug("value area: %s", exc)
        value_area = {"text": "No prior value area.", "inside": None}
    try:
        from analytics.structural_tape import vp_and_zones_for
        tape_struct = vp_and_zones_for(sym, session_day, spot, strike_step=step)
    except Exception as exc:
        log.debug("structural tape: %s", exc)
        tape_struct = {
            "volume_profile": None,
            "session_vp": None,
            "session_vpoc": None,
            "supply_demand": [],
            "prior_day": None,
            "session_day": None,
        }
    day_ohlc_raw = getattr(dash, "day_ohlc", None)
    day_ohlc = day_ohlc_raw if isinstance(day_ohlc_raw, dict) else {}
    vp_extra = []
    vp_pack = tape_struct.get("volume_profile") or {}
    if vp_pack.get("vpoc"):
        vp_extra.append(vp_pack["vpoc"])
    for node in (vp_pack.get("hvns") or []) + (vp_pack.get("lvns") or []):
        if node.get("price"):
            vp_extra.append(node["price"])
    if vp_pack.get("vah"):
        vp_extra.append(vp_pack["vah"])
    if vp_pack.get("val"):
        vp_extra.append(vp_pack["val"])
    sess_vp = (tape_struct.get("session_vpoc") or {}).get("price")
    if sess_vp:
        vp_extra.append(sess_vp)
    for zone in tape_struct.get("supply_demand") or []:
        vp_extra.extend([zone.get("lo"), zone.get("hi"), zone.get("mid")])
    for key in (dash.levels.call_wall, dash.levels.put_wall, magnet_val, mp_val,
                call_d_wall, put_d_wall, dex_flip_val, flip_val,
                standing_oi.get("put_centre"), standing_oi.get("call_centre"),
                (prior_marks or {}).get("high"), (prior_marks or {}).get("low"),
                (prior_marks or {}).get("close"),
                (value_area or {}).get("poc"), (value_area or {}).get("vah"),
                (value_area or {}).get("val"),
                day_ohlc.get("high"), day_ohlc.get("low"), day_ohlc.get("open"),
                *vp_extra):
        if key and float(key) > 0:
            strike_set.add(round(float(key) / step) * step)
    ladder_strikes = sorted(strike_set)

    closest_flip_stk = min(ladder_strikes, key=lambda s: abs(s - flip_val)) if flip_val else None
    is_flip_in_band = (flip_val is not None and closest_flip_stk is not None and abs(closest_flip_stk - flip_val) <= step)

    closest_dex_flip_stk = min(ladder_strikes, key=lambda s: abs(s - dex_flip_val)) if dex_flip_val else None
    is_dex_flip_in_band = (
        dex_flip_val is not None
        and closest_dex_flip_stk is not None
        and abs(closest_dex_flip_stk - dex_flip_val) <= step
    )

    closest_mp_stk = min(ladder_strikes, key=lambda s: abs(s - mp_val)) if mp_val else None
    is_mp_in_band = True

    closest_magnet_stk = min(ladder_strikes, key=lambda s: abs(s - magnet_val)) if magnet_val else None
    is_magnet_in_band = True

    contracts_df = getattr(dash, "contracts", None)
    strike_oi_map = {}
    if contracts_df is not None and hasattr(contracts_df, "empty") and not contracts_df.empty:
        try:
            for _, crow in contracts_df.iterrows():
                stk_k = float(crow["strike"])
                ctype = str(crow["type"]).upper()
                c_oi = float(crow.get("oi") or 0.0)
                if stk_k not in strike_oi_map:
                    strike_oi_map[stk_k] = {"C": 0.0, "P": 0.0}
                if ctype in ("C", "CE"):
                    strike_oi_map[stk_k]["C"] += c_oi
                elif ctype in ("P", "PE"):
                    strike_oi_map[stk_k]["P"] += c_oi
        except Exception:
            pass

    per_strike_map = {}
    if hasattr(dash, "levels") and hasattr(dash.levels, "per_strike") and isinstance(dash.levels.per_strike, pd.DataFrame) and not dash.levels.per_strike.empty:
        try:
            for _, prow in dash.levels.per_strike.iterrows():
                per_strike_map[float(prow["strike"])] = prow
        except Exception:
            pass

    def _listed(centre):
        if not centre or float(centre) <= 0:
            return None
        return round(float(centre) / step) * step

    put_oi_mark = _listed(standing_oi.get("put_centre"))
    call_oi_mark = _listed(standing_oi.get("call_centre"))

    for stk in ladder_strikes:
        is_spot = abs(stk - center) < 0.51
        prow = per_strike_map.get(stk)
        if prow is None:
            prow = per_strike_map.get(float(stk))
        if prow is None:
            # float-key mismatch: pick nearest per-strike row within a rupee
            for k, row in per_strike_map.items():
                if abs(k - stk) < 0.51:
                    prow = row
                    break
        if prow is not None:
            call_gex = float(prow.get("call_gex") or 0.0)
            put_gex = float(prow.get("put_gex") or 0.0)
            # Column is call-minus-put balance, not the stored call+put total.
            net_stk_gex = _strike_balance_gex(call_gex, put_gex)
            net_stk_dex = float(prow.get("net_dex") or 0.0)
        else:
            # OI is not GEX. A missing per-strike greek row stays zero — never paint OI as gamma.
            call_gex = 0.0
            put_gex = 0.0
            net_stk_gex = 0.0
            net_stk_dex = 0.0

        oi_cell = strike_oi_map.get(stk) or next(
            (v for k, v in strike_oi_map.items() if abs(k - stk) < 0.51),
            {"C": 0.0, "P": 0.0},
        )
        c_oi = oi_cell.get("C", 0.0)
        p_oi = oi_cell.get("P", 0.0)

        ladder.append({
            "strike": stk,
            "is_spot": is_spot,
            "call_gex": call_gex,
            "put_gex": put_gex,
            "net_gex": net_stk_gex,
            "net_dex": net_stk_dex,
            "call_oi": c_oi,
            "put_oi": p_oi,
            "net_oi": c_oi - p_oi,
            "is_call_wall": _same_strike(stk, dash.levels.call_wall or 0, step),
            "is_put_wall": _same_strike(stk, dash.levels.put_wall or 0, step),
            "is_call_delta_wall": _same_strike(
                stk, getattr(dash.levels, "call_delta_wall", 0) or 0, step
            ),
            "is_put_delta_wall": _same_strike(
                stk, getattr(dash.levels, "put_delta_wall", 0) or 0, step
            ),
            "is_gamma_flip": (stk == closest_flip_stk) if is_flip_in_band else False,
            "is_dex_flip": (stk == closest_dex_flip_stk) if is_dex_flip_in_band else False,
            "is_max_pain": (stk == closest_mp_stk) if is_mp_in_band else False,
            "is_magnet": (stk == closest_magnet_stk) if is_magnet_in_band else False,
            "is_put_oi": put_oi_mark is not None and _same_strike(stk, put_oi_mark, step),
            "is_call_oi": call_oi_mark is not None and _same_strike(stk, call_oi_mark, step),
            "call_doi": None,
            "put_doi": None,
            "is_prior_high": False,
            "is_prior_low": False,
            "is_prior_close": False,
        })

    try:
        from analytics.session_map import (
            crossover_watch, load_magnet_path, read_futures_state, strike_doi_table,
        )
    except Exception as exc:
        log.debug("session map import: %s", exc)
        crossover_watch = load_magnet_path = read_futures_state = strike_doi_table = None
    doi_rows = []
    if strike_doi_table is not None:
        try:
            doi_rows = strike_doi_table(getattr(dash, "oi_strikes", None), spot, float(idx.band_pts))
        except Exception as exc:
            log.debug("strike doi table: %s", exc)
    for row in ladder:
        cell = next((item for item in doi_rows if abs(item["strike"] - row["strike"]) <= step / 2), None)
        if cell:
            row["call_doi"] = cell["call_doi"]
            row["put_doi"] = cell["put_doi"]
    if prior_marks and ladder:
        for flag, key in (
            ("is_prior_high", "high"),
            ("is_prior_low", "low"),
            ("is_prior_close", "close"),
        ):
            level = float(prior_marks[key])
            nearest = min(ladder, key=lambda row: abs(row["strike"] - level))
            if abs(nearest["strike"] - level) <= step:
                nearest[flag] = True
    try:
        from analytics.structural_map import build_structural_map, mark_ladder_structural
        from analytics.level_ledger import capture_structural_levels_throttled, structural_chase_state
        from sentinel.storage.db import sentinel_writes_allowed

        if sentinel_writes_allowed() and spot and float(spot) > 0:
            now_ist_dt = _get_ist_now()
            tip_5m = now_ist_dt.replace(minute=(now_ist_dt.minute // 5) * 5, second=0, microsecond=0).isoformat()
            capture_structural_levels_throttled(
                sym,
                float(spot),
                tip_5m,
                snapshot_context={
                    "gex": {
                        "call_wall": None if expired_book else float(dash.levels.call_wall or 0) or None,
                        "put_wall": None if expired_book else float(dash.levels.put_wall or 0) or None,
                        "gamma_flip": flip_val,
                        "magnet": magnet_val or None,
                        "max_pain": mp_val,
                    },
                    "dex": {
                        "dex_flip": dex_flip_val,
                        "call_delta_wall": call_d_wall or None,
                        "put_delta_wall": put_d_wall or None,
                    },
                    "prior_marks": prior_marks,
                    "day_ohlc": day_ohlc,
                },
            )
        chase_state = structural_chase_state(sym, spot, today=session_day)
        structural_map = build_structural_map(
            spot,
            call_wall=None if expired_book else float(dash.levels.call_wall or 0) or None,
            put_wall=None if expired_book else float(dash.levels.put_wall or 0) or None,
            gamma_flip=flip_val,
            dex_flip=dex_flip_val,
            call_delta_wall=call_d_wall or None,
            put_delta_wall=put_d_wall or None,
            magnet=magnet_val or None,
            max_pain=mp_val,
            prior_marks=prior_marks,
            day_ohlc=day_ohlc,
            value_area=value_area,
            standing_oi=standing_oi,
            volume_profile=tape_struct.get("volume_profile"),
            session_vpoc=tape_struct.get("session_vpoc"),
            session_vp=tape_struct.get("session_vp"),
            developing_tpo=developing_tpo,
            chase_state=chase_state,
            supply_demand=tape_struct.get("supply_demand") or [],
            basis_status=tape_struct.get("basis_status"),
            basis_note=tape_struct.get("basis_note"),
            strike_step=step,
        )
        mark_ladder_structural(ladder, structural_map, step)
    except Exception as exc:
        log.debug("structural map: %s", exc)
        structural_map = {
            "spot": spot,
            "levels": [],
            "overlaps": [],
            "chips": [],
            "summary": "Structural map unavailable.",
            "overlap_tol": step,
            "volume_profile": None,
            "supply_demand": [],
            "chase_ladder": None,
        }
    magnet_path = []
    watch = {"anchors": []}
    futures_state = None
    if load_magnet_path is not None:
        try:
            magnet_path = load_magnet_path(sym)
        except Exception as exc:
            log.debug("magnet path: %s", exc)
    if crossover_watch is not None:
        try:
            watch = crossover_watch(getattr(dash, "oi_strikes", None) or [], spot, magnet_val)
        except Exception as exc:
            log.debug("crossover watch: %s", exc)
    if read_futures_state is not None:
        try:
            futures_state = read_futures_state(sym, _get_ist_now().strftime("%Y-%m-%d"))
        except Exception as exc:
            log.debug("futures state: %s", exc)

    # Gamma Blast Verdict — evaluate → attach desk → journal (headless + UI share one path).
    try:
        from app.gammablast import capture_expiry_blast_tape
        gamma_blast = capture_expiry_blast_tape(dash, sym, journal=True)
        gamma_blast.pop("_score_journaled", None)
        # Re-open the gated hedge-pressure note with observed cover when available.
        try:
            _refresh_book_view(
                dash,
                cover_known=bool(gamma_blast.get("cover_known")),
                cover_frac=gamma_blast.get("cover_frac"),
            )
            kpis["hedge_pressure"] = {
                "val": getattr(dash.view, "hedge_pressure", None),
                "sub": "Conditional under short_call_short_put",
            }
            if getattr(dash.view, "dex_conflict", False):
                kpis["regime"] = {
                    "val": str(dash.view.regime or "NEUTRAL").upper(),
                    "sub": f"Mode: {dash.view.mode_label or dash.view.bias or 'Neutral'}",
                    "iv_parity_gap": dict((kpis.get("regime") or {}).get("iv_parity_gap") or {}),
                    **_book_conflict_kpi(dash.view),
                }
        except Exception as hp_exc:
            log.debug("hedge-pressure cover refresh: %s", hp_exc)
    except Exception as exc:
        log.warning("Gamma blast dynamic evaluation fallback: %s", exc)
        # Fail loud: the expiry flag comes from the calendar, not from the failed read.
        try:
            from data.session_flags import is_expiry_day

            fallback_expiry = bool(is_expiry_day(sym, _get_ist_now().strftime("%Y-%m-%d")))
        except Exception as cal_exc:
            log.warning("gamma blast fallback expiry check: %s", cal_exc)
            fallback_expiry = False
        gamma_blast = {
            "state": "UNAVAILABLE" if fallback_expiry else "NO_TRIGGER",
            "badge": "GAMMA BLAST: UNAVAILABLE" if fallback_expiry else "GAMMA BLAST: INACTIVE",
            "description": (
                "Blast evaluation failed on this poll. This is not a read."
                if fallback_expiry
                else "No gamma-blast trigger. Concentration is a map, not a pin."
            ),
            "score": None,
            "is_expiry": fallback_expiry,
            "in_blast_window": False,
            "primary_strike": None,
            "blast_error": str(exc),
        }
        if fallback_expiry:
            try:
                from app.expiry_desk import attach_expiry
                gamma_blast = attach_expiry(sym, dash, gamma_blast)
            except Exception as desk_exc:
                log.warning("expiry desk attach failed: %s", desk_exc)
                gamma_blast = {**gamma_blast, "expiry_desk_error": str(desk_exc)}

    session_desk = {}
    try:
        from app.expiry_desk import build_session_desk
        session_desk = build_session_desk(
            sym, dash, is_expiry=bool(gamma_blast.get("is_expiry")),
        )
    except Exception as exc:
        log.warning("session desk failed: %s", exc)
        session_desk = {"error": str(exc)}

    # Wall migration / strength (expiry-scoped). Concentration map only.
    wall_expiry_pack: dict = {}
    try:
        from analytics.wall_migration import (
            active_expiry_from_contracts,
            compute_wall_expiry_pack,
            format_kpi_sub,
        )
        from app.timeseries import load_strikes_day, oistrikes_dir_for

        active_exp = active_expiry_from_contracts(getattr(dash, "contracts", None))
        if not active_exp:
            strikes_live = getattr(dash, "oi_strikes", None) or []
            exps = sorted({
                str(s.get("expiry") or "") for s in strikes_live if s.get("expiry")
            })
            active_exp = exps[0] if exps else None
        oi_asof = None
        try:
            oi_ts = getattr(dash.levels, "oi_timestamp", None)
            if oi_ts is not None:
                oi_asof = str(oi_ts)
        except Exception:
            oi_asof = None
        day_ist = _get_ist_now().strftime("%Y-%m-%d")
        strike_frames = []
        try:
            src = getattr(dash, "source", None)
            fr = load_strikes_day(day_ist, sym, directory=oistrikes_dir_for(src))
            if fr is not None and not fr.empty:
                strike_frames.append(fr)
        except Exception as sf_exc:
            log.debug("wall migration strike tape: %s", sf_exc)
        wall_expiry_pack = compute_wall_expiry_pack(
            symbol=sym,
            spot=spot,
            step=float(idx.strike_step),
            per_strike=getattr(dash.levels, "per_strike", None),
            call_wall=None if expired_book else call_wall_px,
            put_wall=None if expired_book else put_wall_px,
            magnet=None if expired_book else magnet_val,
            near_book_expired=expired_book,
            active_expiry=active_exp,
            oi_asof=oi_asof,
            fetched_at=getattr(dash, "fetched_at", None),
            strike_frames=strike_frames,
            persist=True,  # still gated inside pack: session + non-demo only
            in_blast_window=bool(gamma_blast.get("in_blast_window")),
            source=getattr(dash, "source", None),
            market_open=bool(config.is_market_open()),
            is_degraded=bool(getattr(dash, "is_degraded", False)),
        )
        call_m = wall_expiry_pack.get("call") or {}
        put_m = wall_expiry_pack.get("put") or {}
        if not expired_book:
            kpis["call_wall"]["sub"] = format_kpi_sub(
                str(call_m.get("state") or ""),
                call_m.get("dominance"),
                float(call_m.get("dwell_min") or 0),
                challenger_strike=call_m.get("challenger_strike"),
                base_sub=call_sub,
            )
            kpis["put_wall"]["sub"] = format_kpi_sub(
                str(put_m.get("state") or ""),
                put_m.get("dominance"),
                float(put_m.get("dwell_min") or 0),
                challenger_strike=put_m.get("challenger_strike"),
                base_sub=put_sub,
            )
        kpis["call_wall"]["migration"] = call_m
        kpis["put_wall"]["migration"] = put_m
        # Tag ladder: challenger / ex-wall / prior-expiry context.
        ex_walls = wall_expiry_pack.get("ex_wall") or {}
        prior = wall_expiry_pack.get("prior_carry") or {}
        chal_c = call_m.get("challenger_strike")
        chal_p = put_m.get("challenger_strike")
        prior_marks_wall = [
            prior.get("final_call_wall"),
            prior.get("final_put_wall"),
            prior.get("high_dwell_call"),
            prior.get("high_dwell_put"),
        ]
        for row in ladder:
            stk = float(row.get("strike") or 0)
            row["is_call_challenger"] = bool(
                chal_c and _same_strike(stk, float(chal_c), step)
            )
            row["is_put_challenger"] = bool(
                chal_p and _same_strike(stk, float(chal_p), step)
            )
            row["is_ex_call_wall"] = bool(
                ex_walls.get("call") and _same_strike(stk, float(ex_walls["call"]), step)
            )
            row["is_ex_put_wall"] = bool(
                ex_walls.get("put") and _same_strike(stk, float(ex_walls["put"]), step)
            )
            row["is_prior_expiry_wall"] = any(
                p and _same_strike(stk, float(p), step) for p in prior_marks_wall if p
            )
        # Attach migration clause onto the view for the book line (gated).
        clause = wall_expiry_pack.get("clause")
        if clause and getattr(dash, "view", None) is not None:
            try:
                dash.view.wall_migration_clause = clause
                from regime.playbook import one_sentence
                dash.view.headline = one_sentence(dash.view, migration_clause=clause)
            except Exception as clause_exc:
                log.debug("wall migration clause: %s", clause_exc)
    except Exception as wm_exc:
        log.debug("wall migration pack: %s", wm_exc)
        wall_expiry_pack = {}

    # ── Collect Cockpit Recommendations (Pinned + Fresh within 10m) ────
    pinned_records = list_bookmarked_records(sym)
    bm_ids = {r.get("rec_id") for r in pinned_records if r.get("rec_id")}

    recs = _latest_rec_batch(sym, win)
    is_open = config.is_market_open()
    # Serialize / freeze idea snapshots under lock so publisher reprice cannot
    # tear MTM mid-read, and nested mutables cannot alias back to the batch.
    batch_ideas_by_id: dict = {}
    fresh_serialized: list = []
    with _REC_LOCK:
        if is_open and recs:
            try:
                all_recs = list(getattr(recs, "ce_recommendations", None) or []) + list(
                    getattr(recs, "pe_recommendations", None) or []
                )
                if not all_recs:
                    all_recs = (
                        list(getattr(recs, "higher_ce_recommendations", None) or [])
                        + list(getattr(recs, "higher_pe_recommendations", None) or [])
                        + list(getattr(recs, "lower_ce_recommendations", None) or [])
                        + list(getattr(recs, "lower_pe_recommendations", None) or [])
                        + list(getattr(recs, "tactical_ce_recommendations", None) or [])
                        + list(getattr(recs, "tactical_pe_recommendations", None) or [])
                    )
                for idea in all_recs:
                    if getattr(idea, "rec_id", None) not in bm_ids and _is_recently_triggered(getattr(idea, "triggered_at", None), max_age_seconds=600.0):
                        try:
                            s_idea = _serialize_trade_idea(idea, spot, 500000.0, 0.015, idx.lot_size)
                            s_idea["is_pinned"] = False
                            s_idea["is_fresh"] = True
                            fresh_serialized.append(s_idea)
                        except Exception:
                            pass
            except Exception as e:
                log.warning("Cockpit fresh ideas check: %s", e)
        if recs:
            for idea in _iter_cached_ideas(recs):
                rid = getattr(idea, "rec_id", "")
                if rid:
                    batch_ideas_by_id[rid] = copy.deepcopy(idea)
    cockpit_cards = []

    for r in pinned_records:
        rid = r.get("rec_id")
        active_idea = batch_ideas_by_id.get(rid)
        ws_ltp = 0.0
        try:
            from app.spot_ticker import get_option_ws_quote
            ws_q = get_option_ws_quote(sym, float(r.get("strike", 0) or 0.0), r.get("side", "CE"), max_age_s=120.0)
            if ws_q:
                ws_ltp = float(ws_q.get("ltp") or 0.0)
        except Exception:
            ws_ltp = 0.0
        priced = resolve_pinned_card_fields(r, active_idea, ws_ltp)

        card_dict = {}
        if not active_idea:
            try:
                from analytics.trade_ideas import _rehydrate_bookmarked_trade_idea
                active_idea = _rehydrate_bookmarked_trade_idea(r, spot)
            except Exception:
                active_idea = None

        if active_idea:
            try:
                if priced["current_ltp"] > 0:
                    active_idea.current_ltp = priced["current_ltp"]
                if priced["entry_ltp"] > 0:
                    active_idea.initial_ltp = priced["entry_ltp"]
                card_dict = _serialize_trade_idea(active_idea, spot, 500000.0, 0.015, idx.lot_size)
            except Exception as e:
                log.warning("Serialize pinned idea error: %s", e)
                card_dict = {}

        card_dict.update({
            "rec_id": rid,
            "symbol": r.get("symbol", sym),
            "side": r.get("side", "CE"),
            "strike": float(r.get("strike", 0) or 0.0),
            "option_symbol": r.get("option_symbol") or f"{sym} {int(float(r.get('strike', 0) or 0))} {r.get('side', 'CE')}",
            "play_badge": r.get("play_badge", "STRATEGY"),
            "quality_score": priced["quality_score"],
            "entry_ltp": priced["entry_ltp"],
            "current_ltp": priced["current_ltp"],
            "ltp_estimated": priced["ltp_estimated"],
            "quote_source": priced["quote_source"],
            "target_1": priced["target_1"],
            "target_2": priced["target_2"],
            "stop_loss": priced["stop_loss"],
            "spot_invalidation": priced["spot_invalidation"],
            "spot_invalidation_text": priced["spot_invalidation_text"],
            "is_pinned": True,
            "is_fresh": False,
            "triggered_at": r.get("triggered_at", ""),
        })
        cockpit_cards.append(card_dict)

    cockpit_cards.extend(fresh_serialized)

    pinned_count = len(pinned_records)
    fresh_count = len(fresh_serialized)
    total_cockpit_cards = pinned_count + fresh_count

    # Pre-Market Discovery Summary (09:07:30 Equilibrium & Opening Shock)
    pm_state = _fill_pm_walls_from_book(dict(get_pre_market_state(sym) or {}), dash)
    if pm_state.get("is_morning_briefing") and not pm_state.get("is_discovered"):
        from data.pre_post_market import stamp_morning_briefing
        if not pm_state.get("snapshot_stale") and not pm_state.get("oi_as_of_display"):
            shown = _fmt_snapshot_as_of(getattr(dash, "fetched_at", None), _get_ist_now())
            if shown:
                pm_state["oi_as_of_display"] = shown
                if not pm_state.get("oi_as_of"):
                    pm_state["oi_as_of"] = shown
        stamp_morning_briefing(pm_state)
    pm_state = attach_pre_market_shocks(
        pm_state,
        contracts_df=getattr(dash, "contracts", None),
        dte_days=_extract_active_dte(dash),
        atm_iv=_extract_active_atm_iv(dash),
    )
    if not pm_state.get("regime_briefing"):
        pm_state["regime_briefing"] = pm_state.get("status_text") or ""
    _attach_opening_watch(pm_state, symbol=sym, dash=dash)

    # OrderFlow Sentinel Stream Summary (Tape Alerts)
    inst_id = f"{sym}-FUT"
    sigs = list_recent_signals(inst_id, limit=15)
    try:
        outcome_by_id_of = {o.event_id: o for o in list_recent_outcomes(inst_id, limit=30)}
    except Exception:
        outcome_by_id_of = {}

    orderflow_alerts = []
    for s in sigs:
        out = outcome_by_id_of.get(s.event_id)
        st = "ACTIVE"
        if out:
            st = "TARGET_HIT" if out.target_hit else ("INVALIDATED" if out.stopped_out else "ACTIVE")
        elif getattr(s, "status", None) in ("INVALIDATED", "TARGET_HIT", "ACTIVE"):
            st = s.status

        orderflow_alerts.append({
            "event_id": getattr(s, "event_id", "") or f"{s.type}_{s.bar_start_ts}",
            "type": s.type,
            "category": s.category,
            "bias": getattr(s, "bias", "") or ("LONG" if s.category == "BULLISH" else ("SHORT" if s.category == "BEARISH" else "NEUTRAL")),
            "score": s.score,
            "status": st,
            "rvol_tod": s.rvol_tod,
            "delta": s.delta,
            "invalidation_level": s.invalidation_level,
            "entry_price": getattr(s, "entry_price", 0.0) or 0.0,
            "target_1_pts": getattr(s, "target_1_pts", 0.0) or 0.0,
            "insight_text": s.insight_text,
            "actionable_play": getattr(s, "actionable_play", "") or "",
            "gex_alignment": getattr(s, "gex_alignment", "") or "",
            "time": _fmt_bar_stamp(s.bar_start_ts) or str(s.bar_start_ts),
            "ts": s.bar_start_ts.timestamp() if hasattr(s.bar_start_ts, "timestamp") else None,
            "outcome": {
                "mfe": round(float(out.mfe_pts or 0), 1),
                "mae": round(float(out.mae_pts or 0), 1),
                "target_hit": bool(out.target_hit),
                "stopped_out": bool(out.stopped_out),
                "status": st,
            } if out else None,
        })

    from data.sectors import fetch_sector_snap
    sec_snap = fetch_sector_snap()
    rows = sec_snap.get("rows") if isinstance(sec_snap, dict) else None
    adv = dec = ratio = sentiment = None
    if rows:
        adv = sum(1 for r in rows if (r.get("pct") or 0) > 0)
        dec = sum(1 for r in rows if (r.get("pct") or 0) < 0)
        if dec > 0:
            ratio = round(adv / dec, 2)
            sentiment = "BULLISH" if ratio >= 1.2 else ("BEARISH" if ratio <= 0.8 else "NEUTRAL")
        elif adv == 0:
            ratio = None
            sentiment = "NEUTRAL"

    now_ist = _get_ist_now()
    try:
        sess_phase, _, _ = get_current_session_phase(now_ist)
    except Exception:
        sess_phase = "CLOSED"
    is_pre_bell = _is_pre_bell_ephemeral(now_ist, sess_phase, pm_state)
    is_morning_briefing = sess_phase == "PRE_MARKET_SETUP"
    snapshot_as_of = _fmt_snapshot_as_of(getattr(dash, "fetched_at", None), now_ist)
    fetched_at = getattr(dash, "fetched_at", None)
    stale_s = 0.0
    if fetched_at is not None:
        fa = fetched_at
        if getattr(fa, "tzinfo", None) is None:
            fa = fa.replace(tzinfo=timezone.utc)
        stale_s = max(0.0, (datetime.now(timezone.utc) - fa.astimezone(timezone.utc)).total_seconds())
    is_degraded = bool(getattr(dash, "is_degraded", False) or stale_s > 7200.0)

    sched = compute_session_schedule_info(now_ist)
    regime_val = kpis.get("regime", {}).get("val", "Normal")
    if is_morning_briefing:
        oi_stamp = pm_state.get("oi_as_of_display") or snapshot_as_of or "OI time unavailable"
        exec_status_text = f"Morning briefing · prior-session book · {oi_stamp}"
    elif is_pre_bell:
        exec_status_text = f"Pre-open · prior-session GEX · Spot ₹{spot:,.1f}"
    elif not is_open:
        exec_status_text = f"Snapshot Locked at ₹{spot:,.1f} · {regime_val} Mode"
    elif getattr(dash, "spot_stale", False):
        held_m = max(1, int(float(getattr(dash, "spot_held_s", 0) or 0) // 60))
        exec_status_text = f"{regime_val} Mode · Spot ₹{spot:,.1f} · chain spot unchanged for {held_m}m"
    else:
        exec_status_text = f"{regime_val} Mode · Spot ₹{spot:,.1f}"

    # Strike Leaders: top-N CE|PE by gamma / OI / volume / ΔOI / ΔVol / ΔLTP.
    strike_leaders: dict = {"top_n": 3, "metrics": {}, "dvol_note": "session_vs_first_journal",
                            "dvol_partial": True, "oi_asof": None}
    try:
        from analytics.strike_leaders import build_strike_leaders, session_volume_delta
        from app.timeseries import first_strike_snapshot, oistrikes_dir_for, strikes_path_for

        oi_rows = getattr(dash, "oi_strikes", None) or []
        gex_rows: list[dict] = []
        ps = getattr(dash.levels, "per_strike", None)
        if ps is not None and hasattr(ps, "empty") and not ps.empty:
            for _, prow in ps.iterrows():
                gex_rows.append({
                    "strike": float(prow["strike"]),
                    "call_gex": float(prow.get("call_gex") or 0.0),
                    "put_gex": float(prow.get("put_gex") or 0.0),
                })
        day_ist = _get_ist_now().strftime("%Y-%m-%d")
        src = getattr(dash, "source", None)
        baseline = first_strike_snapshot(
            strikes_path_for(day_ist, sym, directory=oistrikes_dir_for(src))
        )
        dvol_partial = not bool(baseline)
        dvol_map = session_volume_delta(oi_rows, baseline)
        oi_asof = None
        try:
            oi_ts = getattr(dash.levels, "oi_timestamp", None)
            if oi_ts is not None:
                oi_asof = str(oi_ts)
        except Exception:
            oi_asof = None
        strike_leaders = build_strike_leaders(
            oi_rows, gex_rows, top_n=3,
            dvol_by_strike=dvol_map, dvol_partial=dvol_partial,
        )
        strike_leaders["oi_asof"] = oi_asof
    except Exception as exc:
        log.debug("strike_leaders: %s", exc)

    payload = {
        "symbol": sym,
        "spot": spot,
        "chain_spot": chain_spot,
        "spot_source": spot_source,
        "spot_stale": bool(sot.get("spot_stale")),
        "spot_held_s": sot.get("spot_held_s") or 0.0,
        "chain_spot_missing": bool(sot.get("chain_spot_missing")),
        "gamma_flip": flip_val or 0.0,
        "dex_flip": dex_flip_val or 0.0,
        "kpis": kpis,
        "gamma_blast": gamma_blast,
        "session_desk": session_desk,
        "crossover_watch": watch,
        "magnet_path": magnet_path,
        "futures_state": futures_state,
        "prior_marks": prior_marks,
        "strike_doi": doi_rows,
        "ladder": ladder,
        "strike_leaders": strike_leaders,
        "pinned_setups": pinned_records,
        "cockpit_recommendations": cockpit_cards,
        "pinned_count": pinned_count,
        "fresh_count": fresh_count,
        "total_cockpit_cards": total_cockpit_cards,
        "pre_market": pm_state,
        "orderflow_alerts": orderflow_alerts,
        "strike_step": float(idx.strike_step or 50),
        "session_schedule": sched,
        "session_phase": sess_phase,
        "next_phase_countdown": sched["exec_phase_countdown"],
        "exec_session_status": exec_status_text,
        "market_breadth": {
            "advances": adv,
            "declines": dec,
            "ratio": ratio,
            "sentiment": sentiment,
        },
        "is_market_open": is_open,
        "is_morning_briefing": is_morning_briefing,
        "is_pre_bell_ephemeral": is_pre_bell,
        "market_state": "OPEN" if is_open else "CLOSED",
        "as_of_time": _fmt_ist_clock(now_ist),
        "snapshot_as_of": snapshot_as_of,
        "snapshot_stale_seconds": round(stale_s, 1),
        "is_degraded": is_degraded,
        "fetched_at": str(getattr(dash, "fetched_at", "") or ""),
        "structures": _concentration_structures(
            dash, idx, bias_score=bias_res.score, sentinel_signals=sigs, blast=gamma_blast,
        ),
        "standing_oi": standing_oi,
        "structural_map": structural_map,
        "value_area": value_area,
        "wall_expiry": wall_expiry_pack,
    }
    try:
        from data.journal.strike_sr_store import cockpit_payload as _strike_sr_payload
        payload["strike_sr"] = _strike_sr_payload(sym, spot=float(spot) if spot else None)
    except Exception as exc:
        log.debug("strike_sr: %s", exc)
        auto_paper = True
        try:
            from analytics.strike_sr_ideas import is_auto_paper_enabled as _sr_auto
            auto_paper = bool(_sr_auto())
        except Exception:
            pass
        payload["strike_sr"] = {
            "symbol": sym,
            "spot": spot,
            "resistances": [],
            "supports": [],
            "broken": [],
            "ladder": {},
            "alerts": [],
            "ideas": [],
            "ideas_done": [],
            "efficiency": {},
            "auto_paper": auto_paper,
        }
    try:
        from analytics.position_context import holdings_for
        payload["participant_holdings"] = holdings_for(None)
    except Exception as exc:
        log.debug("holdings: %s", exc)
        payload["participant_holdings"] = {"date": None, "rows": []}
    try:
        from app.session_reads import build_session_reads
        from analytics.session_read_polish import polish_choppiness, polish_positioning_flow
        reads = build_session_reads(sym)
        payload["positioning_flow"] = polish_positioning_flow(reads["positioning_flow"])
        payload["choppiness"] = polish_choppiness(reads["choppiness"])
    except Exception as exc:
        log.debug("session reads: %s", exc)
        payload["positioning_flow"] = {
            "alert": False,
            "headline": "Positioning unavailable.",
            "overnight_line": "The participant file or the futures journal could not be read.",
            "live_line": "",
            "text_source": "heuristic",
            "llm_model": None,
        }
        payload["choppiness"] = {
            "state": "not_ready",
            "headline": "Not enough bars yet",
            "line": "The one-minute bars could not be read.",
            "text_source": "heuristic",
            "llm_model": None,
        }
    try:
        skew_for_conf = None
        contracts = getattr(dash, "contracts", None)
        if contracts is not None and spot > 0:
            try:
                skew_for_conf = skew_25delta(contracts, spot).get("skew_25d")
            except Exception:
                skew_for_conf = None
        pos = payload.get("positioning_flow") or {}
        mb = payload.get("market_breadth") or {}
        in_pos = getattr(dash.view, "in_positive_zone", None) if getattr(dash, "view", None) else None
        cw_conf = None if expired_book else float(getattr(dash.levels, "call_wall", 0) or 0) or None
        pw_conf = None if expired_book else float(getattr(dash.levels, "put_wall", 0) or 0) or None
        conf = compute_direction_confluence(
            spot=spot,
            call_wall=cw_conf,
            put_wall=pw_conf,
            flip=flip_val,
            in_positive_zone=in_pos,
            regime=str(getattr(dash.view, "regime", None) or kpis.get("regime", {}).get("val") or ""),
            pcr=pcr_val,
            bias_score=float(bias_res.score),
            max_pain=mp_val,
            skew_25d=skew_for_conf,
            india_vix=getattr(dash, "india_vix", None),
            advances=mb.get("advances"),
            declines=mb.get("declines"),
            breadth_ratio=mb.get("ratio"),
            overnight_state=pos.get("overnight_state"),
            live_label=pos.get("live_label"),
        )
        payload["direction_confluence"] = confluence_to_dict(conf)
    except Exception as exc:
        log.debug("direction confluence: %s", exc)
        payload["direction_confluence"] = {
            "verdict": "NO READ",
            "color": "var(--spark)",
            "headline": "Confluence unavailable.",
            "up_count": 0,
            "down_count": 0,
            "flat_count": 0,
            "na_count": 0,
            "net_votes": 0,
            "agreement_pct": 0.0,
            "cells": [],
        }
    try:
        # Recent WALL_BREAK / WALL_MIGRATION commentary → wall-chase composite
        # for market_alert (2-week sample: successive breaks + CONT tape).
        from commentary.storage.db import get_recent_commentary_entries
        from analytics.wall_chase import wall_events_from_commentary
        recent_story = get_recent_commentary_entries(sym, limit=40) or []
        payload["wall_events"] = wall_events_from_commentary(recent_story)
    except Exception as exc:
        log.debug("wall_events compose: %s", exc)
        payload["wall_events"] = []
    try:
        # Rolling spot trail for quiet map-lag / open-thrust detection (no notify).
        payload["spot_path"] = _record_spot_trail(
            sym, float(payload.get("spot") or 0.0),
            now_ts=_get_ist_now().timestamp(),
        )
    except Exception as exc:
        log.debug("spot_path compose: %s", exc)
        payload["spot_path"] = []
    try:
        payload["market_alert"] = evaluate_market_alert(payload)
    except Exception as exc:
        log.debug("market_alert compose: %s", exc)
        payload["market_alert"] = None
    try:
        payload["watch_resolutions"] = _resolve_watch_episodes(
            sym, float(payload.get("spot") or 0.0),
        )
    except Exception as exc:
        log.debug("watch resolve: %s", exc)
        payload["watch_resolutions"] = []
    return payload


def _resolve_watch_episodes(sym: str, spot: float) -> list:
    """Quietly resolve ACTIVE CALL/PUT WATCH episodes vs live spot; log once."""
    from analytics.watch_episode import evaluate_open_watches_for_symbol
    from commentary.models import CommentaryEntry
    from commentary.storage.db import save_commentary_entry

    now_ist = _get_ist_now()
    resolved = evaluate_open_watches_for_symbol(
        sym, spot=spot, now_ts=now_ist.timestamp(),
    )
    out = []
    for ep in resolved:
        status = ep.status
        icon = (
            "✅" if status == "TARGET_HIT"
            else ("🛑" if status == "INVALIDATED" else "⌛")
        )
        headline = (
            f"{icon} WATCH {status} · {ep.stance} · {ep.symbol} "
            f"(triggered {ep.triggered_at})"
        )
        body = "\n\n".join(part for part in (
            f"Triggered at: {ep.triggered_at} · spot {_fmt_lvl(ep.spot)}.",
            f"Resolved at: {ep.resolved_at} · spot {_fmt_lvl(ep.resolve_spot)} · {status}.",
            f"Invalidation (kill): {_fmt_lvl(ep.kill_level)} · Target: {_fmt_lvl(ep.target_level)}.",
            f"MFE {ep.mfe_pts:+.1f} pts · MAE {ep.mae_pts:+.1f} pts.",
            "Map/tape watch resolution — not an order fill. Human confirms.",
        ) if part)
        entry = CommentaryEntry(
            id=f"watch-res-{ep.episode_id}",
            ts=now_ist,
            phase="MARKET_ALERT",
            event_ids=[ep.episode_id],
            headline=headline,
            body=body,
            tags=["WATCH_RESOLUTION", status, ep.side or "WATCH"],
            facts={
                "episode_id": ep.episode_id,
                "triggered_at": ep.triggered_at,
                "resolved_at": ep.resolved_at,
                "watch_status": status,
                "stance": ep.stance,
                "side": ep.side,
                "kill_level": ep.kill_level,
                "target_level": ep.target_level,
                "spot_trigger": ep.spot,
                "spot_resolve": ep.resolve_spot,
                "mfe_pts": ep.mfe_pts,
                "mae_pts": ep.mae_pts,
            },
        )
        try:
            save_commentary_entry(entry, symbol=sym)
        except Exception as exc:
            log.debug("watch resolution commentary %s: %s", sym, exc)
        out.append(ep.to_dict())
    return out


# Per-index rolling spot samples for map-lag run detection (in-process only).
_SPOT_TRAIL: dict[str, list] = {}
_SPOT_TRAIL_MAX = 48  # ~30–40m at cockpit poll cadence
_SPOT_TRAIL_SEEDED: set[str] = set()


def _seed_spot_trail_from_timeseries(sym: str, *, now_ts: float) -> None:
    """One-shot seed from today's timeseries so map-lag works after a process restart."""
    day_key = f"{sym}:{datetime.fromtimestamp(now_ts, tz=IST).strftime('%Y-%m-%d')}"
    if day_key in _SPOT_TRAIL_SEEDED:
        return
    _SPOT_TRAIL_SEEDED.add(day_key)
    try:
        day = datetime.fromtimestamp(now_ts, tz=IST).strftime("%Y-%m-%d")
        path = ROOT_DIR / "data" / "journal" / "timeseries" / sym / f"{day}.csv"
        if not path.exists():
            return
        import csv
        cutoff = float(now_ts) - (35 * 60)
        rows = []
        with path.open(newline="") as fh:
            for r in csv.DictReader(fh):
                t = str(r.get("time_ist") or "")
                try:
                    hh, mm = map(int, t.split(":")[:2])
                    spot = float(r.get("spot") or 0)
                except (TypeError, ValueError):
                    continue
                if spot <= 0:
                    continue
                ts = datetime(
                    int(day[:4]), int(day[5:7]), int(day[8:10]),
                    hh, mm, tzinfo=IST,
                ).timestamp()
                if ts >= cutoff:
                    rows.append([ts, spot])
        if rows:
            trail = _SPOT_TRAIL.setdefault(sym, [])
            # Prefer file seed behind any live samples already recorded.
            merged = rows + trail
            merged.sort(key=lambda x: x[0])
            dedup = []
            for row in merged:
                if not dedup or abs(dedup[-1][1] - row[1]) >= 0.5 or (row[0] - dedup[-1][0]) >= 15:
                    dedup.append(row)
            _SPOT_TRAIL[sym] = dedup[-_SPOT_TRAIL_MAX:]
    except Exception as exc:
        log.debug("spot_trail seed %s: %s", sym, exc)


def _record_spot_trail(symbol: str, spot: float, *, now_ts: float) -> list:
    """Append live spot and return the last ~30m path as [[ts, spot], ...]."""
    sym = (symbol or "NIFTY").upper()
    try:
        spot_f = float(spot or 0.0)
    except (TypeError, ValueError):
        spot_f = 0.0
    _seed_spot_trail_from_timeseries(sym, now_ts=now_ts)
    trail = _SPOT_TRAIL.setdefault(sym, [])
    if spot_f > 0:
        if not trail or abs(trail[-1][1] - spot_f) >= 0.5 or (now_ts - trail[-1][0]) >= 20:
            trail.append([float(now_ts), spot_f])
    cutoff = float(now_ts) - (35 * 60)
    _SPOT_TRAIL[sym] = [row for row in trail if row[0] >= cutoff][-_SPOT_TRAIL_MAX:]
    return list(_SPOT_TRAIL[sym])


def _slim_orderflow_alerts(symbol: str, *, limit: int = 12) -> list:
    """Recent Sentinel rows for wall-chase watch (no outcome join required)."""
    inst_id = f"{(symbol or 'NIFTY').upper()}-FUT"
    out = []
    try:
        sigs = list_recent_signals(inst_id, limit=limit) or []
    except Exception:
        return out
    for s in sigs:
        out.append({
            "event_id": getattr(s, "event_id", "") or f"{s.type}_{s.bar_start_ts}",
            "type": s.type,
            "category": s.category,
            "bias": getattr(s, "bias", "") or (
                "LONG" if s.category == "BULLISH"
                else ("SHORT" if s.category == "BEARISH" else "NEUTRAL")
            ),
            "score": s.score,
            "status": getattr(s, "status", None) or "ACTIVE",
            "insight_text": getattr(s, "insight_text", "") or "",
            "invalidation_level": getattr(s, "invalidation_level", 0.0) or 0.0,
            "time": _fmt_bar_stamp(s.bar_start_ts) or str(s.bar_start_ts),
            "ts": s.bar_start_ts.timestamp() if hasattr(s.bar_start_ts, "timestamp") else None,
        })
    return out


# Rising-edge fingerprints already written to Session Commentary for wall-chase.
# Side+stance only — stretch/zone/n_events flap every poll and spammed commentary
# (198 CALL WATCH lines on 2026-11-20 across three indices).
_WALL_CHASE_COMMENTARY_SEEN: dict[str, str] = {}
_WALL_CHASE_COMMENTARY_AT: dict[str, float] = {}
_WALL_CHASE_COMMENTARY_OFF_SINCE: dict[str, float] = {}
_WALL_CHASE_COMMENTARY_COOLDOWN_S = 15 * 60
_WALL_CHASE_COMMENTARY_OFF_CLEAR_S = 3 * 60


def _fmt_lvl(val: float) -> str:
    try:
        v = float(val or 0)
    except (TypeError, ValueError):
        return "—"
    if v <= 0:
        return "—"
    return f"{v:,.0f}"


def _wall_chase_commentary_fingerprint(row: dict) -> str:
    return "|".join([
        str(row.get("side") or ""),
        str(row.get("stance") or ""),
    ])


def _cut_sentences(text: object, limit: int = 280) -> str:
    """Whole sentences up to `limit` characters. Never stops mid-word."""
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    head = flat[:limit]
    stop = max(head.rfind(". "), head.rfind("! "), head.rfind("? "))
    if stop >= 40:
        return head[: stop + 1]
    return head.rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _clock_only(stamp: object) -> str:
    """'2026-11-25 10:40:44 IST' -> '10:40:44'. Leaves other shapes unchanged."""
    parts = str(stamp or "").split()
    for part in parts:
        if part.count(":") == 2:
            return part
    return str(stamp or "")


def _distinct_chase_events(headlines: object) -> list[str]:
    """Event headlines with exact repeats removed (same wall, same text, printed twice)."""
    seen: set[str] = set()
    out: list[str] = []
    for item in headlines or []:
        text = " ".join(str(item or "").split())
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            out.append(text)
    return out


def _watch_book_degraded(sym: str) -> bool:
    try:
        from app.readiness import chain_is_degraded
        return chain_is_degraded(sym)
    except Exception as exc:  # noqa: BLE001 - a probe error is not evidence of a frozen book
        log.debug("watch degraded probe %s: %s", sym, exc)
        return False


def _log_wall_chase_to_commentary(row: dict) -> dict | None:
    """Publish a rich wall-chase watch into that index's Session Commentary (rising edge)."""
    sym = str(row.get("symbol") or "").upper()
    if not sym or not row.get("notify"):
        return None
    now_ts = _get_ist_now().timestamp()
    _WALL_CHASE_COMMENTARY_OFF_SINCE.pop(sym, None)
    book_degraded = _watch_book_degraded(sym)
    if book_degraded:
        # Checked before the dedupe/cooldown marks: a skipped move must stay armable
        # once the book recovers, and must not hold the alert-tape card's cooldown.
        log.info("wall-chase watch not armed %s: book degraded (LKGS / breaker)", sym)
        return {"status": "skipped_book_degraded", "symbol": sym}
    fp = _wall_chase_commentary_fingerprint(row)
    if _WALL_CHASE_COMMENTARY_SEEN.get(sym) == fp:
        return {"status": "deduped", "symbol": sym}
    last_at = float(_WALL_CHASE_COMMENTARY_AT.get(sym) or 0.0)
    if last_at and (now_ts - last_at) < _WALL_CHASE_COMMENTARY_COOLDOWN_S:
        # Same episode family (side/stance may have flipped briefly) — hold the pen.
        _WALL_CHASE_COMMENTARY_SEEN[sym] = fp
        return {"status": "deduped", "symbol": sym, "reason": "cooldown"}
    _WALL_CHASE_COMMENTARY_SEEN[sym] = fp
    _WALL_CHASE_COMMENTARY_AT[sym] = now_ts

    stretch = row.get("stretch") or {}
    now_ist = _get_ist_now()
    side = str(row.get("side") or "")
    stance = str(row.get("stance") or "WATCH")
    badge = str(row.get("badge") or "")
    # Distinct walls, not repeated prints of one strike (25-Nov: "x2" was one 84,000 break twice).
    walls_moved = _distinct_chase_events(stretch.get("event_headlines") or [])
    n_raw = int(row.get("n_events") or 0)
    headline = f"🏃 WALL CHASE · {stance} · {sym}"

    map_line = (
        f"Map: spot {_fmt_lvl(row.get('spot'))}; call wall {_fmt_lvl(row.get('call_wall'))}; "
        f"put wall {_fmt_lvl(row.get('put_wall'))}; zone {row.get('zone') or '—'}."
    )
    tape_line = (
        f"Tape: {row.get('signal_type') or 'none'} "
        f"score {int(row.get('signal_score') or 0)}; "
        f"confidence {row.get('confidence') or '—'}."
    )
    note = str(stretch.get("note") or (
        "Walls are OI/gamma concentration under short_call_short_put. "
        "NSE hedging unmeasured; OI lags. Human confirms. No auto-execution."
    ))

    from commentary.models import CommentaryEntry
    from commentary.storage.db import save_commentary_entry

    # Explicit watch ledger: triggered_at + kill/target for later resolution.
    # Episode side follows stance (tape WATCH), never the opposite map side.
    episode = None
    try:
        from analytics.watch_episode import open_watch_episode, side_from_stance
        stance_side = side_from_stance(stance)
        map_side = str(side or "").upper()
        if stance_side and map_side in ("CALL", "PUT") and map_side != stance_side:
            return {
                "status": "skipped_side_mismatch",
                "symbol": sym,
                "stance": stance,
                "map_side": map_side,
            }
        episode = open_watch_episode(
            symbol=sym,
            side=stance_side or map_side or "CALL",
            stance=stance,
            spot=float(row.get("spot") or 0.0),
            now_ist=now_ist,
            kill_text=str(row.get("kill") or ""),
            trigger_text=str(row.get("trigger") or ""),
            stretch=stretch if isinstance(stretch, dict) else {},
            call_wall=float(row.get("call_wall") or 0.0),
            put_wall=float(row.get("put_wall") or 0.0),
            strike_step=float((stretch or {}).get("strike_step") or 50.0),
            zone=str(row.get("zone") or ""),
            source="WALL_CHASE",
            map_side=map_side or None,
            book_degraded=book_degraded,
            extra_facts={
                "n_events": len(walls_moved),
                "signal_type": str(row.get("signal_type") or ""),
                "signal_score": int(row.get("signal_score") or 0),
                "badge": badge,
            },
        )
        if episode is None:
            return {
                "status": "skipped_cooldown_or_mismatch",
                "symbol": sym,
                "stance": stance,
                "map_side": map_side,
            }
    except Exception as exc:
        log.debug("watch episode open %s: %s", sym, exc)

    # One kill and one target: the ledger values the episode is scored on.
    kill_txt = _fmt_lvl(episode.kill_level) if episode else _fmt_lvl(0)
    target_txt = _fmt_lvl(episode.target_level) if episode else _fmt_lvl(stretch.get("next_map_strike"))
    triggered_at = _clock_only(episode.triggered_at) if episode else _fmt_ist_clock(now_ist)
    full_body = "\n\n".join(
        part for part in (
            f"Triggered at {triggered_at} IST at spot {_fmt_lvl(row.get('spot'))}. "
            f"Kill {kill_txt} (ledger). Target {target_txt}.",
            (
                "Walls moved (distinct): " + " · ".join(walls_moved)
                if walls_moved else f"Wall chase: {side or 'map'} prints in the window."
            ),
            tape_line,
            f"Trigger: {row.get('trigger')}" if row.get("trigger") else "",
            f"Drivers: {_cut_sentences(row.get('drivers'), 280)}" if row.get("drivers") else "",
            map_line,
            note,
        ) if part
    )

    entry_id = f"wallchase-{sym.lower()}-{int(now_ist.timestamp())}"
    entry = CommentaryEntry(
        id=entry_id,
        ts=now_ist,
        phase="MARKET_ALERT",
        event_ids=[f"evt-wallchase-{int(now_ist.timestamp())}"],
        headline=headline,
        body=full_body,
        tags=["WALL_CHASE", "MARKET_STATE_ALERT", "WATCH_EPISODE", side or "WATCH"],
        facts={
            "scenario": str(row.get("scenario") or "WALL_CHASE"),
            "badge": badge,
            "stance": stance,
            "confidence": str(row.get("confidence") or ""),
            "zone": str(row.get("zone") or ""),
            "side": side,
            "n_events": len(walls_moved),
            "n_events_raw": n_raw,
            "walls_moved": walls_moved,
            "signal_type": str(row.get("signal_type") or ""),
            "signal_score": int(row.get("signal_score") or 0),
            "spot": row.get("spot"),
            "call_wall": row.get("call_wall"),
            "put_wall": row.get("put_wall"),
            "magnet": row.get("magnet"),
            "flip": row.get("flip"),
            "trigger": row.get("trigger"),
            "kill": row.get("kill"),
            "stretch": stretch,
            "triggered_at": episode.triggered_at if episode else _fmt_ist_clock(now_ist),
            "kill_level": episode.kill_level if episode else None,
            "target_level": episode.target_level if episode else None,
            "episode_id": episode.episode_id if episode else None,
            "watch_status": "ACTIVE",
            "ttl_minutes": 45,
        },
    )
    try:
        saved = save_commentary_entry(entry, symbol=sym)
        return {
            "status": "ok" if saved is not False else "deduped",
            "entry_id": entry_id,
            "symbol": sym,
            "logged_at": _fmt_ist_clock(now_ist),
            "triggered_at": episode.triggered_at if episode else _fmt_ist_clock(now_ist),
            "episode_id": episode.episode_id if episode else None,
            "kill_level": episode.kill_level if episode else None,
            "target_level": episode.target_level if episode else None,
        }
    except Exception as exc:
        log.warning("wall-chase commentary log %s: %s", sym, exc)
        # Allow retry on next poll
        _WALL_CHASE_COMMENTARY_SEEN.pop(sym, None)
        return {"status": "error", "symbol": sym, "message": str(exc)}


def _wall_chase_empty_row(sym: str) -> dict:
    return {
        "symbol": sym,
        "active": False,
        "notify": False,
        "side": "",
        "n_events": 0,
        "stance": "STAY OUT",
        "zone": "",
        "badge": "",
        "signal_type": "",
        "signal_score": 0,
        "spot": 0.0,
        "call_wall": 0.0,
        "put_wall": 0.0,
        "magnet": 0.0,
        "flip": 0.0,
        "stretch": {},
        "commentary": None,
    }


def _wall_chase_watch_row_sync(sym: str, window: str) -> dict:
    """Compose one cross-index wall-chase watch row (map + tape, no direction pay)."""
    empty = _wall_chase_empty_row(sym)
    try:
        idx = config.get_index(sym)
        dash = _load_active_dashboard(sym, window)
        if dash is None or getattr(dash, "levels", None) is None:
            return empty
        return _wall_chase_watch_sync(sym, idx, dash, empty)
    except Exception as exc:
        log.debug("wall_chase_watch %s: %s", sym, exc)
        return empty


def _wall_chase_watch_sync(sym: str, idx: Any, dash: DashboardData, empty: dict) -> dict:
    try:
        spot = float(_extract_active_spot(dash, sym) or 0.0)
        levels = dash.levels
        cw = float(getattr(levels, "call_wall", 0.0) or 0.0)
        pw = float(getattr(levels, "put_wall", 0.0) or 0.0)
        flip = float(getattr(levels, "flip", 0.0) or 0.0)
        magnet = float(getattr(levels, "magnet", 0.0) or 0.0)
        step = float(getattr(idx, "strike_step", 50) or 50)
        regime = str(getattr(getattr(dash, "view", None), "regime", "NEUTRAL") or "NEUTRAL")
        from commentary.storage.db import get_recent_commentary_entries
        from analytics.wall_chase import (
            compute_chase_stretch,
            wall_events_from_commentary,
        )
        from analytics.market_alert import classify_zone
        wall_events = wall_events_from_commentary(
            get_recent_commentary_entries(sym, limit=40) or []
        )
        now_ist = _get_ist_now()
        payload = {
            "symbol": sym,
            "spot": spot,
            "strike_step": step,
            "is_market_open": bool(config.is_market_open()),
            "as_of_time": now_ist.strftime("%H:%M:%S IST"),
            "kpis": {
                "call_wall": {"val": cw},
                "put_wall": {"val": pw},
                "gamma_flip": {"val": flip},
                # Same conflict flags the cockpit alert and the GO/Ideas lanes use.
                "regime": {"val": regime, **_book_conflict_kpi(getattr(dash, "view", None))},
            },
            "orderflow_alerts": _slim_orderflow_alerts(sym),
            "wall_events": wall_events,
            "market_breadth": {},
            "gamma_blast": {},
        }
        alert = evaluate_market_alert(payload) or {}
        active = bool(alert.get("wall_chase"))
        stance = str(alert.get("stance") or "STAY OUT")
        side = str(alert.get("wall_chase_side") or "")
        from analytics.watch_episode import side_from_stance
        from analytics.wall_chase import chase_side_for_zone
        stance_side = side_from_stance(stance)
        geo = classify_zone(spot, cw, pw, step)
        zone = str(alert.get("zone") or geo.get("zone") or "")
        zone_chase_side = chase_side_for_zone(zone)
        # Notify only when map chase side agrees with WATCH stance AND spot is in
        # a matching chase zone (not PINNED between walls — 25-Nov chase audit).
        notify = (
            active
            and stance in ("CALL WATCH", "PUT WATCH")
            and bool(stance_side)
            and (not side or side == stance_side)
            and zone_chase_side == stance_side
        )
        stretch = compute_chase_stretch(
            side=side,
            spot=spot,
            call_wall=cw,
            put_wall=pw,
            strike_step=step,
            through_pts=float(alert.get("through_pts") or geo.get("through_pts") or 0.0),
            wall_events=wall_events if not side else [
                e for e in wall_events if str(e.get("side") or "").upper() in ("", side)
            ],
            magnet=magnet,
            flip=flip,
        )
        sot = _spot_sot_pack(dash, sym)
        row = {
            "symbol": sym,
            "active": active,
            "notify": notify,
            "side": side,
            "episode_side": stance_side,
            "side_mismatch": bool(side and stance_side and side != stance_side),
            "n_events": int(alert.get("wall_chase_n") or 0),
            "stance": stance,
            "zone": str(alert.get("zone") or geo.get("zone") or ""),
            "badge": str(alert.get("badge") or ""),
            "scenario": str(alert.get("scenario") or ""),
            "outcome": str(alert.get("outcome") or ""),
            "drivers": str(alert.get("drivers") or ""),
            "risk": str(alert.get("risk") or ""),
            "trigger": str(alert.get("trigger") or ""),
            "kill": str(alert.get("kill") or ""),
            "signal_type": str(alert.get("signal_type") or ""),
            "signal_score": int(alert.get("signal_score") or 0),
            "spot": round(float(sot["spot"] or spot), 2),
            "chain_spot": round(float(sot["chain_spot"] or 0), 2),
            "spot_source": sot["spot_source"],
            "call_wall": cw,
            "put_wall": pw,
            "magnet": magnet,
            "flip": flip,
            "confidence": str(alert.get("confidence") or ""),
            "through_pts": float(alert.get("through_pts") or stretch.get("through_pts") or 0.0),
            "stretch": stretch,
            "commentary": None,
        }
        if notify:
            row["commentary"] = _log_wall_chase_to_commentary(row)
        elif sym in _WALL_CHASE_COMMENTARY_SEEN:
            # Sustained off only — brief notify blips must not re-arm spam.
            now_ts = _get_ist_now().timestamp()
            off_since = _WALL_CHASE_COMMENTARY_OFF_SINCE.setdefault(sym, now_ts)
            if (now_ts - off_since) >= _WALL_CHASE_COMMENTARY_OFF_CLEAR_S:
                _WALL_CHASE_COMMENTARY_SEEN.pop(sym, None)
                _WALL_CHASE_COMMENTARY_OFF_SINCE.pop(sym, None)
        return row
    except Exception as exc:
        log.debug("wall_chase_watch %s: %s", sym, exc)
        return empty


@app.get("/api/wall-chase-watch")
async def get_wall_chase_watch(window: Optional[str] = None):
    """Cross-index wall-chase watches for browser notifications (all three indices).

    Independent of the cockpit's currently selected symbol. ``notify=true`` when
    successive wall break/migrate + momentum tape promote CALL/PUT WATCH.
    """
    win = window or "current_week"
    now = time.monotonic()
    hit = _WCW_CACHE.get(win)
    if hit is not None and now - hit[0] < _WCW_TTL_S:
        return hit[1]
    lock = _WCW_LOCKS.setdefault((id(asyncio.get_running_loop()), win), asyncio.Lock())
    async with lock:
        hit = _WCW_CACHE.get(win)
        if hit is not None and time.monotonic() - hit[0] < _WCW_TTL_S:
            return hit[1]
        out = await asyncio.to_thread(_wall_chase_watch_all_sync, win)
        _WCW_CACHE[win] = (time.monotonic(), out)
        return out


@app.get("/api/strike-sr")
async def get_strike_sr(symbol: Optional[str] = None, evaluate: int = 0):
    """Cash-index wick-reject S/R levels (multi-day store + optional live eval)."""
    from data.journal.strike_sr_store import cockpit_payload as _sr_payload

    sym = (symbol or _ACTIVE_STATE.get("symbol") or "NIFTY").upper().replace("-FUT", "")
    spot = None
    try:
        dash = await _aload_active_dashboard(sym, "current_week")
        # DashboardData has no .spot; the spot lives on .levels (same read as /api/status).
        lv = getattr(dash, "levels", None) if dash else None
        if lv is not None and float(getattr(lv, "spot", 0) or 0) > 0:
            spot = float(lv.spot)
    except Exception:
        pass
    if evaluate:
        try:
            from analytics.strike_sr_live import evaluate_symbol_cash_sr
            await asyncio.to_thread(evaluate_symbol_cash_sr, sym, spot=spot, force=True)
        except Exception as exc:
            log.debug("strike-sr evaluate: %s", exc)
    return _sr_payload(sym, spot=spot)


@app.post("/api/strike-sr/auto-paper")
async def strike_sr_auto_paper(payload: dict = Body(...)):
    """Toggle auto paper for Strike S/R fade ideas (measurement only — no broker)."""
    from analytics.strike_sr_ideas import is_auto_paper_enabled, set_auto_paper_enabled

    if "enabled" in (payload or {}):
        set_auto_paper_enabled(bool(payload.get("enabled")))
    return {"auto_paper": is_auto_paper_enabled()}


@app.post("/api/strike-sr/ideas/{idea_id}/confirm-paper")
async def strike_sr_confirm_paper(idea_id: str):
    """Explicit confirm: open paper for an ACTIVE Strike S/R idea without one."""
    from analytics.strike_sr_ideas import confirm_paper_for_idea

    idea = await asyncio.to_thread(confirm_paper_for_idea, idea_id)
    if idea is None:
        raise HTTPException(status_code=404, detail="idea not found or not ACTIVE")
    return idea


@app.get("/api/strike-sr/efficiency")
async def strike_sr_efficiency(symbol: Optional[str] = None, session_date: Optional[str] = None):
    """Paper efficiency for STRIKE_SR_ENGINE (wins / net / by exit reason)."""
    from analytics.strike_sr_ideas import efficiency_metrics

    sym = (symbol or _ACTIVE_STATE.get("symbol") or "NIFTY").upper().replace("-FUT", "")
    return await asyncio.to_thread(efficiency_metrics, sym, session_date=session_date or "today")



# Each call is ~2 ms of work per index (26-Nov profile). It was slow in session (p50
# 2.2 s, max 71 s) from six hops onto the shared thread pool, queued behind other
# routes. One hop, and one build shared by every tab polling inside the TTL.
_WCW_TTL_S = 3.0
_WCW_CACHE: dict[str, tuple[float, dict]] = {}
_WCW_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


def _wall_chase_watch_all_sync(win: str) -> dict:
    t0 = time.perf_counter()
    watches = []
    timing: dict[str, float] = {}
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        t = time.perf_counter()
        watches.append(_wall_chase_watch_row_sync(sym, win))
        timing[sym] = round((time.perf_counter() - t) * 1000.0, 1)
    timing["total"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "window": win,
        "as_of": _get_ist_now().strftime("%Y-%m-%d %H:%M:%S IST"),
        "watches": watches,
        "notify_count": sum(1 for w in watches if w.get("notify")),
        "timing_ms": timing,
    }


@app.get("/api/target-engine")
@app.get("/api/target_engine")
async def get_target_engine(
    symbol: Optional[str] = None,
    window: Optional[str] = None,
    horizon: Optional[int] = 120,
    mode: Optional[str] = "heuristic",
):
    """Target Engine Tab: Confluence Dial, Dominant Scenario, Targets, Symmetrical Ladder, Ranked Setups, Repricer."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    idx = config.get_index(sym)
    dash = _dash_or_503(await _aload_active_dashboard(sym, win), sym)
    horizon_val = int(horizon) if horizon else 120
    try:
        res = run_target_engine(dashboard_data=dash, horizon_minutes=horizon_val, persist=False)
    except ValueError as exc:
        log.warning("target_engine refuse %s: %s", sym, exc)
        near_expired = bool(getattr(getattr(dash, "levels", None), "near_book_expired", False))
        if near_expired:
            msg = (
                "0DTE near book rolled off — Target Engine needs live ATM IV "
                "from the next listed expiry."
            )
            err = "near_book_expired"
        else:
            msg = str(exc)
            err = "target_engine_unavailable"
        return {
            "symbol": sym,
            "error": err,
            "message": msg,
            "near_book_expired": near_expired,
            "dial": None,
            "targets": {},
            "candidates": [],
            "ladder": [],
            "scenario_set": None,
        }
    spot = _extract_active_spot(dash, sym)

    sc_set = res.scenario_set
    dial = compose_confluence_dial(sc_set, getattr(res, "feature_vector", None))
    edge_label, honest_no_edge = compose_edge_label(sc_set)

    p_bull = float(sc_set.get_prob("bull"))
    p_base = float(sc_set.get_prob("base"))
    p_bear = float(sc_set.get_prob("bear"))

    scenario_info = {
        "dominant_scenario": sc_set.dominant_scenario.lower(),
        "conviction": float(sc_set.conviction),
        "no_edge": honest_no_edge,
        "edge_label": edge_label,
        "probabilities": {
            "bull": round(p_bull, 4),
            "base": round(p_base, 4),
            "bear": round(p_bear, 4),
        },
        "horizon_minutes": horizon_val,
        # Calibrated Stage B is offline-only until a promoted model is wired.
        "scoring_mode": "heuristic",
        "scoring_mode_requested": mode or "heuristic",
        "scoring_mode_note": (
            None if (mode or "heuristic") == "heuristic"
            else "Calibrated mode not promoted — running heuristic baseline"
        ),
    }

    # Bull, Base, Bear Targets with Full Mathematical Probabilities & IV Forecasts
    iv_fcs = getattr(res, "iv_forecasts", {}) or {}
    targets = {}
    for k, v in res.underlying_targets.items():
        tgt_val = float(getattr(v, "target", spot) or spot)
        stop_val = float(getattr(v, "stop", spot) or spot)
        raw_pt = getattr(v, "p_touch_target", None)
        raw_pc = getattr(v, "p_close_beyond", None)
        p_touch = float(raw_pt) if raw_pt is not None else None
        p_close = float(raw_pc) if raw_pc is not None else None
        reason_txt = getattr(v, "reason", "") or ""
        if k in iv_fcs and hasattr(iv_fcs[k], "iv_at_horizon") and iv_fcs[k].iv_at_horizon is not None:
            fc_iv = round(float(iv_fcs[k].iv_at_horizon), 4)
        else:
            fc_iv = None  # never invent 0.14 forecast IV
        targets[k] = {
            "target": round(tgt_val, 1),
            "stop": round(stop_val, 1),
            "p_touch_target": round(p_touch, 4) if p_touch is not None else None,
            "p_touch": round(p_touch, 4) if p_touch is not None else None,
            "p_close_beyond": round(p_close, 4) if p_close is not None else None,
            "points_away": round(tgt_val - spot, 1),
            "horizon_minutes": getattr(v, "horizon_minutes", horizon_val),
            "reason": reason_txt,
            "forecast_iv": fc_iv,
        }

    # Symmetrical Dual-Wing Ladder (ATM ± 5 Strikes with full Target / SL repricing)
    active_exps = get_sidebar_active_expiries(
        symbol=sym,
        dash=dash,
        contracts_df=getattr(dash, "contracts", None),
    )
    if not active_exps:
        if dash.expiries:
            active_exps = [str(dash.expiries[0])]
        else:
            # Same calendar resolver as reprice — never invent today's date.
            today_ist = _get_ist_now().date()
            exch = idx.exchange
            try:
                cal_exp = (
                    next_weekly_expiry(today_ist, exch)
                    if idx.has_weekly
                    else next_monthly_expiry(today_ist, exch)
                )
                active_exps = [cal_exp.isoformat() if hasattr(cal_exp, "isoformat") else str(cal_exp)]
            except Exception:
                active_exps = []
    if not active_exps:
        return {
            "symbol": sym,
            "error": "target_engine_unavailable",
            "message": "No resolvable expiry for Target Engine ladder",
            "dial": dial,
            "targets": targets,
            "candidates": [],
            "ladder": [],
            "scenario_set": scenario_info,
        }
    exp_str = active_exps[0]
    ladder_bundle = compute_strike_ladder(
        sym, spot, getattr(dash, "contracts", None), exp_str, horizon_val, dash.levels,
    )
    def _wing_payload(wing) -> dict | None:
        """Serialize one CE/PE wing; missing wing stays None (never invent LTP).

        Quote-only wings (targets_ok=False) still return ltp/iv/greeks; T/SL
        fields stay null when Black-76 was not actionable.
        """
        if wing is None:
            return None

        def _r(val, nd: int):
            if val is None:
                return None
            try:
                return round(float(val), nd)
            except (TypeError, ValueError):
                return None

        iv_dec = getattr(wing, "iv", None)
        iv_pct = _r((float(iv_dec) * 100.0) if iv_dec is not None else None, 1)
        pt = getattr(wing, "p_touch_tgt1", None)
        return {
            "ltp": _r(wing.ltp, 1),
            "delta": _r(getattr(wing, "delta", None), 2),
            "iv": iv_pct,
            "live": bool(wing.is_ws_live),
            "theta": _r(getattr(wing, "theta", None), 1),
            "targets_ok": bool(getattr(wing, "targets_ok", True)),
            "opt_sl": _r(getattr(wing, "opt_sl", None), 1),
            "opt_tgt1": _r(getattr(wing, "opt_tgt1", None), 1),
            "opt_tgt2": _r(getattr(wing, "opt_tgt2", None), 1),
            "sl_pts": _r(getattr(wing, "sl_pts", None), 1),
            "tgt1_pts": _r(getattr(wing, "tgt1_pts", None), 1),
            "tgt2_pts": _r(getattr(wing, "tgt2_pts", None), 1),
            "sl_inr": _r(getattr(wing, "sl_inr", None), 0),
            "tgt1_inr": _r(getattr(wing, "tgt1_inr", None), 0),
            "tgt2_inr": _r(getattr(wing, "tgt2_inr", None), 0),
            "rr_str": wing.rr_str if getattr(wing, "rr_str", None) else "—",
            "p_touch_tgt1": _r((float(pt) * 100.0) if pt is not None else None, 0),
        }

    strike_ladder_rows = []
    for r in ladder_bundle.rows:
        strike_ladder_rows.append({
            "strike": r.strike,
            "is_atm": r.is_atm,
            "ce": _wing_payload(r.ce),
            "pe": _wing_payload(r.pe),
        })

    ranked_candidates = serialize_ranked_candidates(
        res.candidates, dominant=str(sc_set.dominant_scenario or "base").lower(),
    )
    feat_rows = []
    fv = getattr(res, "feature_vector", None)
    feats = getattr(fv, "features", None) or {}
    if isinstance(feats, dict):
        for name, val in feats.items():
            try:
                feat_rows.append({"name": str(name), "value": round(float(val), 4)})
            except (TypeError, ValueError):
                continue
    live_ticks = sum(
        int(bool(getattr(r.ce, "is_ws_live", False))) + int(bool(getattr(r.pe, "is_ws_live", False)))
        for r in ladder_bundle.rows
    )

    # 21-Strike ATM Band
    stk_step = int(idx.strike_step)
    atm_stk = round(spot / stk_step) * stk_step
    nearby_21_strikes = [int(atm_stk + i * stk_step) for i in range(-10, 11)]

    return _attach_spot_sot({
        "symbol": sym,
        "base_fut": float(getattr(dash.levels, "future_price", spot) or spot),
        "lot_size": idx.lot_size,
        "atm_strike": atm_stk,
        "expiries": [{"id": e, "label": e} for e in active_exps],
        "active_expiry": active_exps[0] if active_exps else datetime.now().date().isoformat(),
        "nearby_strikes": nearby_21_strikes,
        "dial": dial,
        "scenario_set": scenario_info,
        "horizon": horizon_val,
        "scoring_mode": "heuristic",
        "scoring_mode_requested": mode or "heuristic",
        "targets": targets,
        "ladder": strike_ladder_rows,
        "ladder_meta": {
            "lot_size": int(idx.lot_size),
            "live_ticks": live_ticks,
            "rows": len(strike_ladder_rows),
        },
        "candidates": ranked_candidates,
        "features": feat_rows,
    }, dash, sym)


@app.post("/api/target-engine/reprice")
async def reprice_target_engine(payload: dict = Body(...)):
    """Target/Stop-Loss Option Repricer, PnL per lot, R:R ratio, and Greek attribution."""
    sym = payload.get("symbol", "NIFTY").upper()
    win = payload.get("window", "current_week")
    dash = _dash_or_503(await _aload_active_dashboard(sym, win), sym)
    idx = config.get_index(sym)
    lot_sz = idx.lot_size
    sot = _spot_sot_pack(dash, sym)
    spot = float(sot["spot"] or 0)
    base_fut = float(getattr(dash.levels, "future_price", None) or 0.0)
    if spot <= 0 and base_fut <= 0:
        raise HTTPException(status_code=503, detail="No live spot for this book")
    if spot <= 0:
        spot = base_fut
    if base_fut <= 0:
        base_fut = spot
    
    active_exps = get_sidebar_active_expiries(
        symbol=sym,
        dash=dash,
        contracts_df=getattr(dash, "contracts", None),
    )
    if active_exps:
        default_exp = active_exps[0]
    else:
        # Calendar next expiry is authentic; a hardcoded past date is not.
        today_ist = _get_ist_now().date()
        exch = getattr(idx, "exchange", "NSE")
        exp_date = (
            next_weekly_expiry(today_ist, exch)
            if getattr(idx, "has_weekly", True)
            else next_monthly_expiry(today_ist, exch)
        )
        default_exp = exp_date.isoformat()
        log.warning("reprice: empty active expiries — using calendar %s for %s", default_exp, sym)

    sel_expiry = payload.get("expiry")
    if not sel_expiry or sel_expiry in ("current_week", "weekly", "next_week", "monthly", "all") or is_expiry_crossed(sel_expiry):
        sel_expiry = default_exp
    if not sel_expiry:
        raise HTTPException(status_code=503, detail="No resolvable expiry for reprice — refusing hardcoded fill")
    step = float(getattr(idx, "strike_step", 100.0 if sym in ("BANKNIFTY", "SENSEX") else 50.0) or 50.0)
    raw_strike = payload.get("strike")
    try:
        sel_strike = float(raw_strike) if raw_strike not in (None, "") else 0.0
    except (TypeError, ValueError):
        sel_strike = 0.0
    if sel_strike <= 0:
        sel_strike = round(spot / step) * step if step > 0 else spot
    sel_type = str(payload.get("option_type") or payload.get("side") or "CE").upper()
    if sel_type not in ("CE", "PE"):
        sel_type = "CE"
    is_sensex = sym == "SENSEX"
    is_bnf = sym == "BANKNIFTY"
    def_tgt_pts = 250.0 if is_sensex else (180.0 if is_bnf else 70.0)
    def_sl_pts = 150.0 if is_sensex else (100.0 if is_bnf else 40.0)

    # Sanitize and validate target and stop-loss spot levels
    # Guard against stale cross-symbol values (e.g. NIFTY ~24k target sent for SENSEX ~74k)
    raw_tgt = payload.get("target_spot", payload.get("target"))
    raw_sl = payload.get("stop_loss_spot", payload.get("sl_spot"))
    try:
        user_tgt_spot = float(raw_tgt) if raw_tgt not in (None, "") else (base_fut + (def_tgt_pts if sel_type == "CE" else -def_tgt_pts))
    except (TypeError, ValueError):
        user_tgt_spot = base_fut + (def_tgt_pts if sel_type == "CE" else -def_tgt_pts)

    try:
        user_sl_spot = float(raw_sl) if raw_sl not in (None, "") else (base_fut - (def_sl_pts if sel_type == "CE" else -def_sl_pts))
    except (TypeError, ValueError):
        user_sl_spot = base_fut - (def_sl_pts if sel_type == "CE" else -def_sl_pts)

    if user_tgt_spot <= 0 or abs(user_tgt_spot - base_fut) > base_fut * 0.15:
        user_tgt_spot = base_fut + (def_tgt_pts if sel_type == "CE" else -def_tgt_pts)
    if user_sl_spot <= 0 or abs(user_sl_spot - base_fut) > base_fut * 0.15:
        user_sl_spot = base_fut - (def_sl_pts if sel_type == "CE" else -def_sl_pts)

    raw_holding = payload.get("holding_mins", payload.get("holding_minutes", 60))
    try:
        tgt_mins = max(1, int(float(raw_holding))) if raw_holding not in (None, "") else 60
    except (TypeError, ValueError):
        tgt_mins = 60
    iv_regime_shock = str(payload.get("iv_regime_shock") or "Auto (Regime-Conditioned)")

    now_dt = _get_ist_now()
    T_now = calculate_fractional_t(now_dt, sel_expiry)
    _, T_horizon = calculate_horizon_t(now_dt, tgt_mins, sel_expiry)

    # Strike IV / LTP from the listed contract only — never invent 0.135 IV or theo entry.
    raw_atm_iv = _extract_active_atm_iv(dash)
    strike_iv = None
    if raw_atm_iv is not None and float(raw_atm_iv) > 0.05:
        strike_iv = max(0.08, min(0.60, float(raw_atm_iv)))
    market_ltp = None
    contracts_df = getattr(dash, "contracts", None)
    if contracts_df is not None and not contracts_df.empty:
        type_prefix = "C" if sel_type == "CE" else "P"
        type_mask = (contracts_df["strike"] == sel_strike) & (contracts_df["type"].astype(str).str.upper().isin([sel_type, type_prefix]))
        if "expiry" in contracts_df.columns:
            def _match_exp(e):
                return (e.strftime("%Y-%m-%d") if hasattr(e, "strftime") else str(e).strip()) == sel_expiry
            match_rows = contracts_df[type_mask & contracts_df["expiry"].apply(_match_exp)]
        else:
            match_rows = contracts_df[type_mask]
        if not match_rows.empty:
            crow = match_rows.iloc[0]
            for col in ("mid", "ltp", "price", "last_price"):
                val = crow.get(col)
                try:
                    fval = float(val) if val not in (None, "") else 0.0
                except (TypeError, ValueError):
                    fval = 0.0
                if fval == fval and fval > 0:
                    market_ltp = fval
                    break
            raw_iv = crow.get("iv")
            try:
                raw_iv_f = float(raw_iv) if raw_iv not in (None, "") else 0.0
            except (TypeError, ValueError):
                raw_iv_f = 0.0
            if raw_iv_f == raw_iv_f and raw_iv_f > 0:
                parsed_iv = raw_iv_f / 100.0 if raw_iv_f > 1.0 else raw_iv_f
                if 0.05 <= parsed_iv <= 0.90:
                    strike_iv = parsed_iv

    if strike_iv is not None:
        strike_iv = max(0.07, min(0.90, float(strike_iv)))

    if strike_iv is None or strike_iv <= 0:
        msg = "This strike has no implied vol, so the repricer has nothing to price."
        log.warning("reprice refuse %s %s %s %s: implied_vol_unavailable", sym, sel_expiry, int(sel_strike), sel_type)
        return {
            "error": "implied_vol_unavailable",
            "contract": f"{sym} {sel_expiry} {int(sel_strike)} {sel_type}",
            "message": msg,
        }

    if market_ltp is None or market_ltp <= 0:
        msg = "No live option premium for this strike — theo entry is not used as a fill."
        log.warning("reprice refuse %s %s %s %s: market_ltp_unavailable", sym, sel_expiry, int(sel_strike), sel_type)
        return {
            "error": "market_ltp_unavailable",
            "contract": f"{sym} {sel_expiry} {int(sel_strike)} {sel_type}",
            "message": msg,
        }

    p_theo_curr = price(base_fut, sel_strike, T_now, strike_iv, 0.065, sel_type)
    cur_greeks = greeks(base_fut, sel_strike, T_now, strike_iv, 0.065, sel_type)
    entry_premium = market_ltp

    # Volatility shift mapping
    if "Flat" in iv_regime_shock:
        d_iv_tgt = 0.0
        d_iv_sl = 0.0
    elif "Mild Vol Compression" in iv_regime_shock:
        d_iv_tgt = -0.010
        d_iv_sl = 0.005
    elif "Strong Vol Compression" in iv_regime_shock:
        d_iv_tgt = -0.025
        d_iv_sl = 0.010
    elif "Panic Vol Expansion" in iv_regime_shock:
        d_iv_tgt = 0.020
        d_iv_sl = -0.010
    elif "Extreme Vol Squeeze" in iv_regime_shock:
        d_iv_tgt = 0.040
        d_iv_sl = 0.010
    else:
        if sel_type == "CE":
            d_iv_tgt = -0.0075 if user_tgt_spot > base_fut else 0.010
            d_iv_sl = 0.012 if user_sl_spot < base_fut else -0.005
        else:
            d_iv_tgt = 0.015 if user_tgt_spot < base_fut else -0.010
            d_iv_sl = -0.008 if user_sl_spot > base_fut else 0.010

    iv_at_tgt = max(0.05, strike_iv + d_iv_tgt)
    iv_at_sl = max(0.05, strike_iv + d_iv_sl)

    p_target = price(user_tgt_spot, sel_strike, T_horizon, iv_at_tgt, 0.065, sel_type)
    p_stop = price(user_sl_spot, sel_strike, T_horizon, iv_at_sl, 0.065, sel_type)

    gain_pts = p_target - entry_premium
    gain_pct = (gain_pts / entry_premium) * 100.0 if entry_premium > 0 else 0.0
    gain_inr = gain_pts * lot_sz

    loss_pts = entry_premium - p_stop
    loss_pct = (loss_pts / entry_premium) * 100.0 if entry_premium > 0 else 0.0
    loss_inr = loss_pts * lot_sz

    rr_ratio = (gain_pts / loss_pts) if loss_pts > 0.05 else (9.99 if gain_pts > 0 else 0.0)

    # 1-SD horizon move for touch probability (shared trading-session σₕ)
    from target_engine.time_utils import horizon_sigma
    sigma_h = horizon_sigma(base_fut, strike_iv, int(tgt_mins))
    drift_tgt = 0.25 * sigma_h if sel_type == "CE" else -0.25 * sigma_h
    p_touch_target = compute_touch_probability(abs(user_tgt_spot - base_fut), sigma_h, drift_tgt)
    p_touch_sl = compute_touch_probability(abs(base_fut - user_sl_spot), sigma_h, -0.2 * sigma_h)

    net_ev_approx = (p_touch_target * gain_inr) - (p_touch_sl * loss_inr)

    attr_tgt = greek_attribution(base_fut, user_tgt_spot, strike_iv, iv_at_tgt, T_now, T_horizon, sel_strike, 0.065, sel_type)
    attr_sl = greek_attribution(base_fut, user_sl_spot, strike_iv, iv_at_sl, T_now, T_horizon, sel_strike, 0.065, sel_type)

    return {
        "contract": f"{sym} {sel_expiry} {int(sel_strike)} {sel_type}",
        "dte": round(T_now * 365.0, 1),
        "lot_size": lot_sz,
        "base_fut": base_fut,
        "entry_premium": round(entry_premium, 2),
        "p_theo_curr": round(p_theo_curr, 2),
        "strike_iv_pct": round(strike_iv * 100.0, 1),
        "greeks": {
            "delta": round(cur_greeks.delta, 3),
            "gamma": round(cur_greeks.gamma, 5),
            "theta": round(cur_greeks.theta, 2),
            "vega": round(cur_greeks.vega, 2),
        },
        "target": {
            "premium": round(p_target, 2),
            "gain_pts": round(gain_pts, 2),
            "gain_pct": round(gain_pct, 1),
            "gain_inr": round(gain_inr, 0),
            "p_touch": round(p_touch_target * 100, 1),
            "iv_at_target": round(iv_at_tgt * 100, 1),
            "d_iv_pts": round(d_iv_tgt * 100, 1),
        },
        "stop_loss": {
            "premium": round(p_stop, 2),
            "loss_pts": round(loss_pts, 2),
            "loss_pct": round(loss_pct, 1),
            "loss_inr": round(loss_inr, 0),
            "p_touch": round(p_touch_sl * 100, 1),
            "iv_at_stop": round(iv_at_sl * 100, 1),
            "d_iv_pts": round(d_iv_sl * 100, 1),
        },
        "risk_reward": {
            "ratio": round(rr_ratio, 2),
            "verdict": "Favorable" if rr_ratio >= 1.8 else "Sub-Optimal",
            "net_spread_pts": round(gain_pts - loss_pts, 1),
            "breakeven": round(base_fut + (entry_premium if sel_type == "CE" else -entry_premium), 1),
        },
        "touch_weighted_ev": {
            "net_ev_inr": round(net_ev_approx, 0),
            "expectancy": "Positive Expectancy" if net_ev_approx > 0 else "Negative Expectancy",
        },
        "greek_attribution": [
            {
                "phase": "🎯 Target Reach",
                "spot_move": f"{user_tgt_spot - base_fut:+.1f} pts",
                "full_pnl": f"{gain_pts:+.2f} pts",
                "delta_pnl": f"{attr_tgt.delta_pnl:+.2f}",
                "gamma_pnl": f"{attr_tgt.gamma_pnl:+.2f}",
                "vega_pnl": f"{attr_tgt.vega_pnl:+.2f}",
                "theta_bleed": f"{attr_tgt.theta_pnl:+.2f}",
                "residual": f"{attr_tgt.residual:+.2f}",
            },
            {
                "phase": "🛑 Stop Invalidation",
                "spot_move": f"{user_sl_spot - base_fut:+.1f} pts",
                "full_pnl": f"{-loss_pts:+.2f} pts",
                "delta_pnl": f"{attr_sl.delta_pnl:+.2f}",
                "gamma_pnl": f"{attr_sl.gamma_pnl:+.2f}",
                "vega_pnl": f"{attr_sl.vega_pnl:+.2f}",
                "theta_bleed": f"{attr_sl.theta_pnl:+.2f}",
                "residual": f"{attr_sl.residual:+.2f}",
            },
        ],
    }


def _sweep_stale_recommendations_safe() -> None:
    """Retire ACTIVE ideas last seen on an earlier session (once per IST day). Never raises."""
    try:
        from data.journal import recommendations_store as _rs
        _rs.sweep_prior_session_active()
    except Exception as exc:  # pragma: no cover - defensive; the endpoint must still answer
        log.warning("stale recommendation sweep failed: %s", exc)


def _recommendation_evidence_safe() -> dict:
    """Win-rate evidence for the Trade Recommendations and Sentinel views. Never raises."""
    try:
        from data.journal import recommendations_store as _rs
        return _rs.get_recommendation_evidence()
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("recommendation evidence unavailable: %s", exc)
        return {"trade_recs": {}, "sentinel": {}, "error": str(exc)}


@app.get("/api/recommendations")
async def get_recommendations(
    symbol: Optional[str] = None,
    window: Optional[str] = None,
    capital: Optional[float] = None,
    risk: Optional[float] = None,
):
    """Recommendations Tab: Sizing HUD, Higher Conviction (>85), Fallback (75-85), Clusters, State Machine.
    Off-market hours return Session Closed and empty clusters.
    """
    return await asyncio.to_thread(
        _get_recommendations_sync, symbol, window, capital, risk
    )


def _get_recommendations_sync(
    symbol: Optional[str] = None,
    window: Optional[str] = None,
    capital: Optional[float] = None,
    risk: Optional[float] = None,
) -> dict:
    _sweep_stale_recommendations_safe()
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    if capital is not None:
        _ACTIVE_STATE["account_capital"] = float(capital)
    if risk is not None:
        _ACTIVE_STATE["risk_pct"] = float(risk)
    acct_cap = float(_ACTIVE_STATE["account_capital"])
    r_pct = float(_ACTIVE_STATE["risk_pct"])

    idx = config.get_index(sym)
    is_open = config.is_market_open()

    hud = {
        "account_capital": acct_cap,
        "risk_pct": r_pct,
        "max_risk_budget": round(acct_cap * (r_pct / 100.0), 0),
        "lot_size": idx.lot_size,
    }
    eff_metrics = get_strategy_effectiveness_metrics(sym)
    eff_summary = summarize_effectiveness(eff_metrics if isinstance(eff_metrics, list) else [])

    # Spot SoT: published/overlaid book. Never SQLite KPI rows or a stale recs.spot mix.
    dash = _load_active_dashboard(sym, win)
    sot = _spot_sot_pack(dash, sym) if dash is not None else {
        "spot": 0.0, "chain_spot": 0.0, "spot_source": None,
    }
    spot = float(sot["spot"] or 0)

    if not is_open:
        pm_closed = _fill_pm_walls_from_book(dict(get_pre_market_state(sym) or {}), dash)
        _attach_opening_watch(pm_closed, symbol=sym, dash=dash)
        opening_watch = pm_closed.get("opening_watch") or {}
        return {
            "symbol": sym,
            "spot": spot,
            "chain_spot": sot["chain_spot"],
            "spot_source": sot["spot_source"],
            "hud": hud,
            "is_market_closed": True,
            "opening_watch": opening_watch,
            "closed_notice": {
                "title": "Session Closed · Off-Market Hours",
                "message": (
                    "Broker API polling and NSE live feeds are paused after market hours. "
                    "Real-time recommendations and Sentinel marks-to-market "
                    "run during the F&O session (09:15 – 15:40 IST)."
                ),
                "action_prompt": "",
            },
            "top_recommended_side": "NONE",
            "executive_summary": "Session Closed. Live intraday recommendation engines are paused.",
            "ce_fallback_active": False,
            "pe_fallback_active": False,
            "ce_tactical_active": False,
            "pe_tactical_active": False,
            "higher_conviction": {"ce_clusters": [], "pe_clusters": []},
            "fallback_tier": {"ce_clusters": [], "pe_clusters": []},
            "tactical_tier": {"ce_clusters": [], "pe_clusters": []},
            "effectiveness": eff_metrics,
            "effectiveness_summary": eff_summary,
            "evidence": _recommendation_evidence_safe(),
        }

    recs = _latest_rec_batch(sym, win)
    if spot <= 0:
        from app.spot_ticker import latest_quote
        q = latest_quote(sym) or {}
        spot = float(q.get("spot") or 0)
        if spot > 0:
            sot["spot"] = spot
            sot["spot_source"] = "quote"
    if recs is None:
        _ensure_rec_publisher()
        from analytics.trade_ideas import RecommendationBatch
        recs = RecommendationBatch(
            symbol=sym,
            spot=spot,
            session_vwap=spot,
            call_wall=0.0,
            put_wall=0.0,
            gamma_flip=0.0,
            directional_bias_score=0.0,
            bias_regime="Neutral",
            executive_summary="Awaiting first recommendation publish from the background engine.",
            top_recommended_side="NEUTRAL",
        )

    # Cluster + serialize under lock so HTTP never observes mid-reprice MTM.
    with _REC_LOCK:
        high_ce_clusters = _cluster_ideas_by_strike(recs.higher_ce_recommendations)
        high_pe_clusters = _cluster_ideas_by_strike(recs.higher_pe_recommendations)
        low_ce_clusters = _cluster_ideas_by_strike(recs.lower_ce_recommendations)
        low_pe_clusters = _cluster_ideas_by_strike(recs.lower_pe_recommendations)
        tactical_ce_clusters = _cluster_ideas_by_strike(getattr(recs, "tactical_ce_recommendations", []))
        tactical_pe_clusters = _cluster_ideas_by_strike(getattr(recs, "tactical_pe_recommendations", []))

        ce_tactical_active = getattr(recs, "ce_tactical_active", False) or (len(high_ce_clusters) == 0 and len(low_ce_clusters) == 0 and len(tactical_ce_clusters) > 0)
        pe_tactical_active = getattr(recs, "pe_tactical_active", False) or (len(high_pe_clusters) == 0 and len(low_pe_clusters) == 0 and len(tactical_pe_clusters) > 0)
        top_side = recs.top_recommended_side
        exec_summary = recs.executive_summary
        ce_fallback = getattr(recs, "ce_fallback_active", False) or len(high_ce_clusters) == 0
        pe_fallback = getattr(recs, "pe_fallback_active", False) or len(high_pe_clusters) == 0
        higher_ce = [_serialize_cluster(c, spot, acct_cap, r_pct, idx.lot_size) for c in high_ce_clusters]
        higher_pe = [_serialize_cluster(c, spot, acct_cap, r_pct, idx.lot_size) for c in high_pe_clusters]
        fall_ce = [_serialize_cluster(c, spot, acct_cap, r_pct, idx.lot_size) for c in low_ce_clusters]
        fall_pe = [_serialize_cluster(c, spot, acct_cap, r_pct, idx.lot_size) for c in low_pe_clusters]
        tac_ce = [_serialize_cluster(c, spot, acct_cap, r_pct, idx.lot_size) for c in tactical_ce_clusters]
        tac_pe = [_serialize_cluster(c, spot, acct_cap, r_pct, idx.lot_size) for c in tactical_pe_clusters]

    return {
        "symbol": sym,
        "spot": spot,
        "chain_spot": sot["chain_spot"],
        "spot_source": sot["spot_source"],
        "hud": hud,
        "is_market_closed": not is_open,
        "top_recommended_side": top_side,
        "executive_summary": exec_summary,
        "ce_fallback_active": ce_fallback,
        "pe_fallback_active": pe_fallback,
        "ce_tactical_active": ce_tactical_active,
        "pe_tactical_active": pe_tactical_active,
        "higher_conviction": {
            "ce_clusters": higher_ce,
            "pe_clusters": higher_pe,
        },
        "fallback_tier": {
            "ce_clusters": fall_ce,
            "pe_clusters": fall_pe,
        },
        "tactical_tier": {
            "ce_clusters": tac_ce,
            "pe_clusters": tac_pe,
        },
        "effectiveness": eff_metrics,
        "effectiveness_summary": eff_summary,
        "evidence": _recommendation_evidence_safe(),
    }


# ---------------------------------------------------------------------------
# Decisive GO desk (Phase 0 firing lane)
# ---------------------------------------------------------------------------
_GO_PREFS: dict[str, Any] = {
    "mode": "directional",
    "delta_pref": 0.50,
    "webhook_url": "",
    "fire_webhook": False,
    "trail_pct": 0.20,
    # Paper ledger only — study profit efficiency. Not broker execution.
    "auto_stage_fire": True,
}
_GO_PREFS_LOCK = threading.RLock()
_GO_LAST_FIRE_NOTIFY: dict[str, str] = {}  # fingerprint → decision_id
_GO_LAST_FIRE_STAGE: dict[str, str] = {}  # auto-stage fp → decision_id
_GO_STAGING_INFLIGHT: set[str] = set()
_GO_AUTO_STAGE_LOCK = threading.Lock()
# 26 Nov (Sensex expiry): auto-stage bought ₹0.1 calls at 15:30-15:32 and SESSION_END
# settled them at 15:40. No new study entry once the cash close starts the settlement
# window, and none on a contract too cheap to carry a real stop.
_GO_AUTO_STAGE_LAST_ENTRY_MIN = config.CASH_CLOSE_MIN
_GO_AUTO_STAGE_MIN_PREMIUM = 1.0
# TE dial is optional GO weight — cache so strip/feed polls do not re-run the
# full Target Engine pipeline every few seconds (next-open latency risk).
_GO_TE_DIAL_CACHE: dict[str, tuple[float, float | None]] = {}
_GO_TE_DIAL_TTL_S = 20.0
_GO_TE_DIAL_LOCK = threading.Lock()


def _go_te_dial_score(sym: str, dash) -> float | None:
    """Live Target Engine confluence dial, or None (never invent 60/40).

    Cached ~20s per symbol. Failure / missing ATM IV → None and weight excluded.
    """
    key = (sym or "").upper()
    now = time.time()
    with _GO_TE_DIAL_LOCK:
        hit = _GO_TE_DIAL_CACHE.get(key)
        if hit is not None and (now - hit[0]) < _GO_TE_DIAL_TTL_S:
            return hit[1]
    score: float | None = None
    try:
        te_res = run_target_engine(dashboard_data=dash, horizon_minutes=60, persist=False)
        sc_set = getattr(te_res, "scenario_set", None)
        if sc_set is not None:
            dial = compose_confluence_dial(sc_set, getattr(te_res, "feature_vector", None))
            raw = dial.get("score") if isinstance(dial, dict) else None
            if raw is not None and float(raw) > 0:
                score = float(raw)
    except Exception as exc:
        log.debug("go TE dial %s: %s", key, exc)
        score = None
    with _GO_TE_DIAL_LOCK:
        _GO_TE_DIAL_CACHE[key] = (now, score)
    return score


def _go_fire_fingerprint(decision: dict) -> str:
    return "|".join([
        str(decision.get("symbol") or ""),
        str(decision.get("mode") or ""),
        str(decision.get("state") or ""),
        str(decision.get("strategy_key") or ""),
        str(round(float(decision.get("score") or 0))),
    ])


def _go_auto_stage_fingerprint(decision: dict) -> str:
    """Stable key for auto-stage dedupe (ignores new UUID per poll)."""
    legs = decision.get("contracts") or []
    strikes = ",".join(
        f"{c.get('action')}:{c.get('opt_type')}:{c.get('strike')}"
        for c in legs[:8]
    )
    return "|".join([
        str(decision.get("symbol") or "").upper(),
        str(decision.get("mode") or ""),
        str(decision.get("strategy_key") or ""),
        strikes,
    ])


def _go_find_open_row(sym: str, decision: dict) -> dict | None:
    """Match an OPEN staged row to a strip decision.

    Prefer exact ``decision.id``; else fingerprint (UUID changes every poll);
    else the sole OPEN in the same mode.
    """
    from data.journal import go_efficiency as go_eff

    if not isinstance(decision, dict):
        return None
    opens = go_eff.list_open(sym, include_decision=True)
    if not opens:
        return None
    did = str(decision.get("id") or "")
    if did:
        for row in opens:
            if str(row.get("decision_id") or "") == did:
                return row
    fp = _go_auto_stage_fingerprint(decision)
    if fp and fp.count("|") >= 2:
        for row in opens:
            snap = row.get("decision") or {}
            if isinstance(snap, dict) and _go_auto_stage_fingerprint(snap) == fp:
                return row
    mode = str(decision.get("mode") or "")
    same = [r for r in opens if str(r.get("mode") or "") == mode]
    if len(same) == 1:
        return same[0]
    return None


def _go_format_fire_message(decision: dict) -> str:
    evidence = decision.get("evidence") or []
    top = []
    for e in evidence[:5]:
        mark = "PASS" if e.get("pass") else "FAIL"
        top.append(f"· {e.get('label') or e.get('factor')}: {e.get('value')} [{mark}]")
    legs = decision.get("contracts") or []
    leg_s = " · ".join(
        f"{c.get('action')} {c.get('opt_type')} {c.get('strike')}"
        + (f" @{c.get('ltp')}" if c.get("ltp") is not None else "")
        for c in legs[:6]
    ) or "—"
    ctx = decision.get("context") or {}
    return "\n".join([
        f"FIRE {decision.get('score')} · {decision.get('symbol')} · {decision.get('mode')}",
        f"{decision.get('strategy_key')} · {decision.get('enter_rule')} · size {decision.get('size_tier')}",
        f"Legs: {leg_s}",
        f"Thesis: {decision.get('thesis') or ''}",
        f"OI {ctx.get('oi_ts') or '—'} · lot {ctx.get('lot_size') or '—'}",
        "Why:",
        *top,
        "(Cubera GO — stage only; confirm at broker)",
    ])


def _go_maybe_notify_fire(decision: dict) -> dict | None:
    """POST webhook for FIRE only when prefs enabled; dedupe by fingerprint."""
    with _GO_PREFS_LOCK:
        if not _GO_PREFS.get("fire_webhook"):
            return None
        url = str(_GO_PREFS.get("webhook_url") or "").strip()
        if not url or not url.startswith("http"):
            return None
        if str(decision.get("state") or "") != "FIRE":
            return None
        fp = _go_fire_fingerprint(decision)
        if _GO_LAST_FIRE_NOTIFY.get(fp) == str(decision.get("id") or ""):
            return None
        # Also skip if same fingerprint notified recently (refresh churn)
        if fp in _GO_LAST_FIRE_NOTIFY:
            return {"status": "deduped", "fingerprint": fp}
        # Reserve the fingerprint before the network call to avoid duplicate posts.
        _GO_LAST_FIRE_NOTIFY[fp] = str(decision.get("id") or "")
    text = _go_format_fire_message(decision)
    body: dict[str, Any]
    # Telegram bot API style vs generic JSON webhook
    if "api.telegram.org" in url:
        body = {"text": text}
    else:
        body = {"text": text, "content": text, "decision": {
            "id": decision.get("id"),
            "state": decision.get("state"),
            "score": decision.get("score"),
            "symbol": decision.get("symbol"),
            "mode": decision.get("mode"),
            "strategy_key": decision.get("strategy_key"),
        }}
    try:
        import requests
        resp = requests.post(url, json=body, timeout=4)
        return {"status": "sent", "http": resp.status_code, "fingerprint": fp}
    except Exception as exc:
        log.warning("go FIRE webhook failed: %s", exc)
        with _GO_PREFS_LOCK:
            if _GO_LAST_FIRE_NOTIFY.get(fp) == str(decision.get("id") or ""):
                _GO_LAST_FIRE_NOTIFY.pop(fp, None)
        return {"status": "error", "detail": str(exc)}


def _go_book_side_gates(
    decision: dict,
    *,
    allow_rotate: bool = False,
) -> dict[str, Any] | None:
    """Shared same-side / opposite / cooldown gates for manual + auto stage.

    Returns a block dict (``status`` blocked_*) or ``None`` when clear.
    When ``allow_rotate`` and an opposite open is yieldable, flattens it via
    ``ROTATE_STOP`` at the last marked premium and returns
    ``{"status": "rotated", "rotated_from": [...]}`` so the caller can stage.
    """
    from data.journal import go_efficiency as go_eff
    from analytics.go_desk import book_side, sides_conflict, sides_same

    sym = str(decision.get("symbol") or "").upper()
    sk = str(decision.get("strategy_key") or "")
    new_side = book_side(strategy_key=sk, contracts=decision.get("contracts") or [])
    opens = go_eff.list_open(sym, include_decision=True) if sym else go_eff.list_open(include_decision=True)
    rotated_from: list[str] = []

    for o in list(opens):
        od = o.get("decision") if isinstance(o.get("decision"), dict) else {}
        open_side = book_side(
            strategy_key=str(o.get("strategy_key") or od.get("strategy_key") or ""),
            contracts=od.get("contracts") or o.get("contracts") or [],
        )
        if sides_conflict(open_side, new_side):
            if allow_rotate and go_eff.open_is_yieldable(o):
                budget = go_eff.rotate_budget(sym) if sym else {"ok": True}
                if not budget.get("ok"):
                    why = budget.get("reason") or "rotate_budget"
                    return {
                        "status": "blocked_conflict",
                        "open_decision_id": o.get("decision_id"),
                        "open_strategy_key": o.get("strategy_key"),
                        "open_side": open_side,
                        "new_side": new_side,
                        "detail": (
                            f"Rotate budget exhausted ({why}) — flatten or wait "
                            f"before opposite stage"
                        ),
                        "rotate_budget": budget,
                    }
                # Settle only at a real mark — never invent PnL from entry alone
                # (Bugbot: ROTATE at stale/missing mark).
                mark = o.get("mark_premium")
                if mark is None:
                    return {
                        "status": "blocked_conflict",
                        "open_decision_id": o.get("decision_id"),
                        "open_strategy_key": o.get("strategy_key"),
                        "open_side": open_side,
                        "new_side": new_side,
                        "detail": "Opposite-side open has no mark yet — wait for mark or flatten",
                    }
                closed = go_eff.close_open(
                    str(o.get("decision_id") or ""),
                    status="CLOSED",
                    exit_premium=float(mark),
                    exit_spot=(
                        float(o["mark_spot"]) if o.get("mark_spot") is not None else None
                    ),
                    exit_reason="ROTATE_STOP",
                )
                if closed and not closed.get("already_closed"):
                    rotated_from.append(str(o.get("decision_id") or ""))
                    continue
                if closed and closed.get("already_closed"):
                    # Concurrent close — slot free; do not claim a rotate.
                    continue
                return {
                    "status": "blocked_conflict",
                    "open_decision_id": o.get("decision_id"),
                    "open_strategy_key": o.get("strategy_key"),
                    "open_side": open_side,
                    "new_side": new_side,
                    "detail": "Opposite-side open staged GO — flatten/hedge before stage",
                }
            return {
                "status": "blocked_conflict",
                "open_decision_id": o.get("decision_id"),
                "open_strategy_key": o.get("strategy_key"),
                "open_side": open_side,
                "new_side": new_side,
                "detail": "Opposite-side open staged GO — flatten/hedge before stage",
            }
        if sides_same(open_side, new_side):
            return {
                "status": "blocked_same_side",
                "open_decision_id": o.get("decision_id"),
                "open_strategy_key": o.get("strategy_key"),
                "open_side": open_side,
                "new_side": new_side,
                "detail": "Same-side open staged GO — cooldown until flatten",
            }

    if new_side in ("bull", "bear") and sym:
        cool = go_eff.same_side_cooldown_hit(sym, new_side)
        if cool:
            return {
                "status": "blocked_cooldown",
                "open_decision_id": cool.get("decision_id"),
                "open_strategy_key": cool.get("strategy_key"),
                "open_side": cool.get("side"),
                "new_side": new_side,
                "detail": (
                    f"Same-side cooldown {cool.get('cooldown_min')}m after "
                    f"{cool.get('exit_reason')} ({cool.get('age_min')}m ago)"
                ),
                "cooldown": cool,
            }

    if rotated_from:
        return {"status": "rotated", "rotated_from": rotated_from, "new_side": new_side}
    return None


def _go_stage_decision(decision: dict, *, notes: str | None = None) -> dict[str, Any]:
    """Open paper journal + STAGE ledger row. Never sends to broker.

    Refuses outside the F&O session window so post-close FIRE polls cannot open
    paper ``go_open`` rows (session-eval 2026-11-13). Manual stage matches the
    FIRE auto-stage gates: FIRE only, every leg a live premium at/above the
    floor, evidence pack complete, same-side / cooldown book gates (Bugbot).
    """
    from data.journal import go_efficiency as go_eff
    from analytics.go_desk import evidence_pack_complete

    if not config.is_market_open():
        raise ValueError("GO stage refused: F&O session closed")
    if not isinstance(decision, dict) or not (decision.get("contracts") or []):
        raise ValueError("decision.contracts required")
    if str(decision.get("state") or "").upper() != "FIRE":
        raise ValueError("GO stage refused: only FIRE decisions may be staged")
    cheap = _go_auto_stage_late_or_cheap(decision)
    if cheap == "premium_below_floor":
        raise ValueError("GO stage refused: premium below floor")
    # Manual stage ignores the clock cutoff (user is confirming), but never
    # invents a zero-premium book from a missing LTP.
    for leg in decision.get("contracts") or []:
        try:
            ltp = float(leg.get("ltp"))
        except (TypeError, ValueError):
            raise ValueError("GO stage refused: every leg needs a live LTP") from None
        if ltp < _GO_AUTO_STAGE_MIN_PREMIUM:
            raise ValueError("GO stage refused: premium below floor")
    try:
        if not evidence_pack_complete(
            decision.get("evidence") or [],
            strategy_key=str(decision.get("strategy_key") or ""),
        ):
            raise ValueError("GO stage refused: incomplete evidence")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("GO stage refused: incomplete evidence") from exc
    # Same book policy as auto-stage (no silent PE re-stack via Manual Stage).
    gate = _go_book_side_gates(decision, allow_rotate=False)
    if gate and str(gate.get("status") or "").startswith("blocked_"):
        detail = str(gate.get("detail") or gate.get("status") or "book conflict")
        raise ValueError(f"GO stage refused: {detail}")
    sym = str(decision.get("symbol") or _ACTIVE_STATE["symbol"]).upper()
    idx = config.get_index(sym)
    legs = []
    net = 0.0
    for leg in decision.get("contracts") or []:
        action = str(leg.get("action") or "BUY").upper()
        opt = str(leg.get("opt_type") or "CE").upper()
        strike = float(leg.get("strike") or 0)
        ltp = float(leg.get("ltp"))
        if action == "SELL":
            net += ltp
        else:
            net -= ltp
        legs.append({
            "action": action,
            "type": "C" if opt.startswith("C") else "P",
            "strike": strike,
            "ltp": ltp,
        })
    ctx = decision.get("context") or {}
    note = notes or (
        f"Staged from Decisive GO · {decision.get('state')} · score {decision.get('score')}"
    )
    trade = journal_store.open_trade(
        symbol=sym,
        strategy_name=str(decision.get("strategy_key") or "GO"),
        legs=legs,
        entry_spot=float(ctx.get("spot") or 0),
        entry_levels={
            "spot": ctx.get("spot"),
            "call_wall": ctx.get("call_wall"),
            "put_wall": ctx.get("put_wall"),
            "flip": ctx.get("flip"),
            "magnet": ctx.get("magnet"),
        },
        entry_regime={
            "go_state": decision.get("state"),
            "mode": decision.get("mode"),
            "abs_gex_bucket": ctx.get("abs_gex_bucket"),
        },
        entry_net_premium=round(net, 2),
        lot_size=int(ctx.get("lot_size") or idx.lot_size),
        notes=note,
        strategy_type=str(decision.get("strategy_type") or ""),
        go_decision=decision,
    )
    go_eff.record_event("STAGE", decision, trade_id=trade.trade_id)
    return {
        "status": "opened",
        "trade_id": trade.trade_id,
        "decision_id": str(decision.get("id") or ""),
    }


def _go_auto_stage_late_or_cheap(decision: dict, now: datetime | None = None) -> str:
    """Skip reason for a FIRE auto-stage past the entry cutoff or below the premium floor."""
    ist = (now or datetime.now(IST)).astimezone(IST)
    if ist.hour * 60 + ist.minute >= _GO_AUTO_STAGE_LAST_ENTRY_MIN:
        return "after_entry_cutoff"
    for c in decision.get("contracts") or []:
        try:
            ltp = float(c.get("ltp"))
        except (TypeError, ValueError):
            continue
        if ltp < _GO_AUTO_STAGE_MIN_PREMIUM:
            return "premium_below_floor"
    return ""


def _go_maybe_auto_stage_fire(decision: dict) -> dict | None:
    """Auto-stage FIRE into paper journal; every FIRE it declines is recorded in ``go_skips``."""
    result = _go_auto_stage_fire_decide(decision)
    if not isinstance(result, dict) or str(decision.get("state") or "") != "FIRE":
        return result
    status = str(result.get("status") or "")
    reason = ""
    if status == "skipped" and result.get("detail") != "session_closed":
        reason = str(result.get("detail") or "skipped")
    elif status == "blocked_conflict":
        reason = "opposite_side_open"
    elif status == "blocked_same_side":
        reason = "same_side_open"
    elif status == "blocked_cooldown":
        reason = "same_side_cooldown"
    if reason:
        try:
            skip_id = journal_store.record_auto_go_skip(
                decision, reason, _go_auto_stage_fingerprint(decision))
            if skip_id:
                result["skip_id"] = skip_id
        except Exception as exc:
            log.warning("go auto-skip record failed (%s): %s", reason, exc)
    return result


def _go_auto_stage_fire_decide(decision: dict) -> dict | None:
    """Auto-stage FIRE into paper journal for efficiency study. Dedupe while OPEN."""
    if not _GO_PREFS.get("auto_stage_fire"):
        return None
    if not config.is_market_open():
        return {"status": "skipped", "detail": "session_closed"}
    if str(decision.get("state") or "") != "FIRE":
        return None
    if not (decision.get("contracts") or []):
        return {"status": "skipped", "detail": "no contracts"}
    late = _go_auto_stage_late_or_cheap(decision)
    if late:
        return {"status": "skipped", "detail": late}
    try:
        from analytics.go_desk import evidence_pack_complete

        if not evidence_pack_complete(
            decision.get("evidence") or [],
            strategy_key=str(decision.get("strategy_key") or ""),
        ):
            return {"status": "skipped", "detail": "incomplete_evidence"}
    except Exception as exc:
        # Fail closed: a thrown check must not paper-stage an incomplete FIRE.
        log.warning("go auto-stage evidence check failed closed: %s", exc)
        return {"status": "skipped", "detail": "incomplete_evidence"}

    # CONT alone: size-off already applied; do not paper-stage until ABS/CVD confirms.
    soft = decision.get("soft_flags") or []
    # Hard opening clock: no auto FIRE before 09:30 regardless of plan wording
    # (8-Dec Nifty staged at 09:15 on WATCH THE CALL STRIKE with tape_incomplete).
    try:
        from analytics.go_desk import opening_auto_fire_blocked

        if opening_auto_fire_blocked():
            return {"status": "skipped", "detail": "opening_auto_fire_window"}
    except Exception as exc:
        log.warning("go opening auto-fire window check failed closed: %s", exc)
        return {"status": "skipped", "detail": "opening_auto_fire_window"}
    # The opening plan said NO BOOK TRADE and the window has not passed: a human may
    # still confirm, but the desk does not stage into it.
    if "opening_no_book" in soft:
        return {"status": "skipped", "detail": "opening_no_book"}
    # Lunch chop: live clock for every mode (directional soft-flag alone missed
    # structure/writer — Bugbot on v5.3.219). Soft flag kept as belt-and-suspenders.
    # Human may still confirm; desk does not auto-paper 11:00–13:30 IST.
    try:
        if _go_lunch_chop_now():
            return {"status": "skipped", "detail": "lunch_chop"}
    except Exception as exc:
        log.warning("go lunch chop check failed closed: %s", exc)
        return {"status": "skipped", "detail": "lunch_chop"}
    if "lunch_chop" in soft:
        return {"status": "skipped", "detail": "lunch_chop"}
    # NSE scrape book: usable map, not the primary feed — do not auto-paper on it.
    sym_early = str(decision.get("symbol") or "").upper()
    try:
        from analytics.go_desk import chain_book_is_nse_scrape

        if chain_book_is_nse_scrape(sym_early):
            return {"status": "skipped", "detail": "book_nse_scrape"}
    except Exception as exc:
        log.warning("go NSE-scrape book check failed open: %s", exc)
    if "continuation_unconfirmed" in soft:
        return {
            "status": "skipped",
            "detail": "continuation_unconfirmed",
            "size_tier": decision.get("size_tier"),
        }

    sym = str(decision.get("symbol") or "").upper()
    sk = str(decision.get("strategy_key") or "")
    mode = str(decision.get("mode") or "")
    # Legs against strong live session flow: soft-veto auto-stage only (a human can
    # still confirm). Never invents the other side.
    try:
        from analytics.go_desk import counter_flow_veto

        veto = counter_flow_veto(sym, decision.get("contracts") or [])
        if veto:
            return {"status": "skipped", "detail": veto["detail"], "flow": veto}
    except Exception as exc:
        log.warning("go counter-flow veto check failed open: %s", exc)

    fp = _go_auto_stage_fingerprint(decision)
    rotated_from: list[str] = []

    with _GO_AUTO_STAGE_LOCK:
        from data.journal import go_efficiency as go_eff

        opens = go_eff.list_open(sym, include_decision=True) if sym else go_eff.list_open(include_decision=True)
        prev_id = _GO_LAST_FIRE_STAGE.get(fp)
        if prev_id and any(o.get("decision_id") == prev_id for o in opens):
            return {
                "status": "deduped_open",
                "fingerprint": fp,
                "decision_id": prev_id,
            }
        for o in opens:
            if o.get("strategy_key") == sk and o.get("mode") == mode:
                _GO_LAST_FIRE_STAGE[fp] = str(o.get("decision_id") or "")
                return {
                    "status": "deduped_open",
                    "fingerprint": fp,
                    "decision_id": o.get("decision_id"),
                }
        # Shared book gates (same-side / cooldown / opposite + optional rotate).
        gate = _go_book_side_gates(decision, allow_rotate=True)
        if gate and str(gate.get("status") or "").startswith("blocked_"):
            return {"fingerprint": fp, **gate}
        if gate and gate.get("status") == "rotated":
            rotated_from = list(gate.get("rotated_from") or [])
        if fp in _GO_STAGING_INFLIGHT:
            return {"status": "deduped_inflight", "fingerprint": fp}
        # Previous stage closed (or never open) — allow a fresh study entry
        _GO_LAST_FIRE_STAGE.pop(fp, None)
        _GO_STAGING_INFLIGHT.add(fp)

    try:
        # Book gates already applied above; skip re-check inside stage by noting
        # auto path — _go_stage_decision still re-checks (idempotent after rotate).
        staged = _go_stage_decision(
            decision,
            notes=(
                f"AUTO-STAGE FIRE · efficiency study · "
                f"{decision.get('strategy_key')} · score {decision.get('score')} · "
                f"paper only — confirm at broker if trading"
            ),
        )
        with _GO_AUTO_STAGE_LOCK:
            _GO_LAST_FIRE_STAGE[fp] = str(decision.get("id") or staged.get("decision_id") or "")
        out = {
            "status": "auto_staged",
            "fingerprint": fp,
            "trade_id": staged.get("trade_id"),
            "decision_id": staged.get("decision_id"),
        }
        if rotated_from:
            out["rotated_from"] = list(rotated_from)
        return out
    except Exception as exc:
        log.warning("go auto-stage FIRE failed: %s", exc)
        return {"status": "error", "detail": str(exc)}
    finally:
        with _GO_AUTO_STAGE_LOCK:
            _GO_STAGING_INFLIGHT.discard(fp)


def _go_position_alerts(sym: str, dash=None) -> list[dict]:
    """Alerts for open staged GOs: trail stop, % credit taken, wall proximity."""
    from data.journal import go_efficiency as go_eff
    from analytics.go_desk import evaluate_trail

    alerts: list[dict] = []
    opens = go_eff.list_open(sym, include_decision=True)
    if not opens:
        return alerts
    levels = getattr(dash, "levels", None) if dash is not None else None
    spot = float(getattr(levels, "spot", 0) or 0) if levels else 0.0
    cw = float(getattr(levels, "call_wall", 0) or 0) if levels else 0.0
    pw = float(getattr(levels, "put_wall", 0) or 0) if levels else 0.0
    try:
        step = float(config.get_index(sym).strike_step)
    except Exception:
        step = 50.0
    wall_band = max(step * 2.0, 1.0)

    for row in opens:
        did = row["decision_id"]
        mode = row.get("mode")
        entry = row.get("entry_premium")
        mark = row.get("mark_premium")
        if mode == "directional" and entry is not None and mark is not None:
            try:
                arm_pct = float(_GO_PREFS.get("trail_pct") or go_eff.TRAIL_ARM_PCT)
            except (TypeError, ValueError):
                arm_pct = float(go_eff.TRAIL_ARM_PCT)
            trail = evaluate_trail(
                entry_ltp=abs(float(entry)),
                mark_ltp=abs(float(mark)),
                arm_pct=arm_pct,
            )
            if row.get("trail_armed") or trail.get("armed"):
                stop = row.get("trail_stop") or trail.get("trail_stop")
                if stop is not None and abs(float(mark)) <= float(stop):
                    alerts.append({
                        "severity": "high",
                        "kind": "trail_stop",
                        "decision_id": did,
                        "message": f"Trail stop hit · mark {abs(float(mark)):.1f} ≤ stop {float(stop):.1f}",
                    })
                elif trail.get("armed") and not row.get("trail_armed"):
                    alerts.append({
                        "severity": "info",
                        "kind": "trail_arm",
                        "decision_id": did,
                        "message": f"Trail ready to arm · +{trail.get('pnl_pct')}% premium",
                    })
        if mode in ("structure", "writer") and entry is not None and float(entry) > 0 and mark is not None:
            # credit structures: pnl = entry - mark
            pnl = float(entry) - float(mark)
            pct = 100.0 * pnl / float(entry) if entry else 0
            if pct >= 50:
                alerts.append({
                    "severity": "medium",
                    "kind": "credit_50pct",
                    "decision_id": did,
                    "message": f"~{pct:.0f}% of credit captured (MFE path) — consider flatten",
                })
        if spot and (cw or pw) and mode in ("writer", "structure"):
            # Wall threat only when a short sits near that wall — index spot alone
            # is not a position risk (Bugbot 02-Dec).
            contracts = (row.get("decision") or {}).get("contracts") or []
            short_puts = [
                float(c.get("strike") or 0)
                for c in contracts
                if str(c.get("action") or "").upper() == "SELL"
                and str(c.get("opt_type") or c.get("type") or "").upper().startswith("P")
            ]
            short_calls = [
                float(c.get("strike") or 0)
                for c in contracts
                if str(c.get("action") or "").upper() == "SELL"
                and str(c.get("opt_type") or c.get("type") or "").upper().startswith("C")
            ]
            if pw and spot <= pw * 1.002 and any(abs(k - pw) <= wall_band for k in short_puts):
                alerts.append({
                    "severity": "high",
                    "kind": "wall_threat",
                    "decision_id": did,
                    "message": f"Spot {spot:.0f} near/through put wall {pw:.0f}",
                })
            if cw and spot >= cw * 0.998 and any(abs(k - cw) <= wall_band for k in short_calls):
                alerts.append({
                    "severity": "high",
                    "kind": "wall_threat",
                    "decision_id": did,
                    "message": f"Spot {spot:.0f} near/through call wall {cw:.0f}",
                })
        if row.get("mfe") is not None and row.get("mae") is not None:
            if float(row["mae"] or 0) > 0 and float(row["mfe"] or 0) / float(row["mae"]) < 0.5 and float(row["mae"]) >= 10:
                alerts.append({
                    "severity": "medium",
                    "kind": "mae_heavy",
                    "decision_id": did,
                    "message": f"MAE {row['mae']} > MFE {row['mfe']} — review invalidation",
                })
    # de-dupe by kind+decision+message
    seen = set()
    out = []
    for a in alerts:
        k = (a["kind"], a["decision_id"], a["message"])
        if k in seen:
            continue
        seen.add(k)
        out.append(a)
    return out


# 28-Nov: a refresh that moves an open GO's mark by more than this fraction of the last
# valid mark is held back once. It is accepted only if the next refresh confirms it.
# Limit: a feed that stays wrong for two refreshes is accepted. This catches single-tick
# spikes only. Stops booked at a stale or inflated peak need the settlement change.
MARK_MAX_JUMP_FRAC = 0.5
MARK_CONFIRM_TOL_FRAC = 0.1
_PENDING_MARK_JUMP: dict[str, float] = {}


def _mark_jump_check(decision_id, prev_mark, new_mark) -> str:
    """'accept' or 'hold'. Pure except for the pending-confirmation table."""
    if prev_mark is None or float(prev_mark) == 0:
        _PENDING_MARK_JUMP.pop(str(decision_id), None)
        return "accept"
    prev_abs = abs(float(prev_mark))
    new_abs = abs(float(new_mark))
    jump = abs(new_abs - prev_abs) / max(prev_abs, 1.0)
    if jump <= MARK_MAX_JUMP_FRAC:
        _PENDING_MARK_JUMP.pop(str(decision_id), None)
        return "accept"
    pending = _PENDING_MARK_JUMP.get(str(decision_id))
    if pending is not None and abs(new_abs - pending) <= MARK_CONFIRM_TOL_FRAC * max(pending, 1.0):
        _PENDING_MARK_JUMP.pop(str(decision_id), None)
        return "accept"
    _PENDING_MARK_JUMP[str(decision_id)] = new_abs
    return "hold"


def _record_mark_audit_safe(decision_id, source, mark_premium, mark_spot, legs) -> None:
    """Write the mark audit row. Logging only: a failure here must never block a mark."""
    try:
        from data.journal import go_efficiency as go_eff
        go_eff.record_mark_audit(
            str(decision_id), source=source, mark_premium=mark_premium,
            mark_spot=mark_spot, legs=legs,
        )
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("go mark audit write failed: %s", exc)


async def _go_refresh_open_marks(sym: str, dash) -> int:
    """Reprice open staged GOs from live chain LTPs. Returns update count."""
    from data.journal import go_efficiency as go_eff

    # Defensive: if F&O is already closed, settle orphans even when the
    # post-market poller thread is not the path that hit this request.
    try:
        if not config.is_market_open():
            go_eff.close_all_open_at_session_end()
    except Exception as exc:
        log.debug("go session-end close on mark refresh: %s", exc)

    contracts_df = getattr(dash, "contracts", None)
    if contracts_df is None:
        return 0
    spot = float(getattr(getattr(dash, "levels", None), "spot", 0) or 0) or None
    opens = go_eff.list_open(sym, include_decision=True)
    needs_next = any(
        _normalize_leg_expiry_tag(leg.get("expiry")) == "next"
        for row in opens
        for leg in ((row.get("decision") or {}).get("contracts") or [])
    )
    next_df = None
    if needs_next:
        try:
            next_dash = await _aload_active_dashboard(sym, "next_week")
            next_df = getattr(next_dash, "contracts", None) if next_dash is not None else None
        except Exception as exc:
            log.warning("go mark refresh next_week chain for %s: %s", sym, exc)
    updated = 0
    for row in opens:
        legs = (row.get("decision") or {}).get("contracts") or []
        if not legs:
            continue
        net = 0.0
        priced = 0
        audit_legs = []
        for leg in legs:
            opt = str(leg.get("opt_type") or leg.get("type") or "CE")
            strike = float(leg.get("strike") or 0)
            src, resolved = _chain_source_for_leg(
                contracts_df, leg.get("expiry"), next_df=next_df,
            )
            px, used_expiry = (None, None)
            if src is not None:
                px, used_expiry = _chain_leg_row(src, strike, opt, expiry=resolved)
            audit_legs.append({
                "action": str(leg.get("action") or ""),
                "opt": opt,
                "strike": strike,
                "expiry_requested": leg.get("expiry") or None,
                "expiry_used": used_expiry,
                "price": px,
            })
            if px is None:
                continue
            priced += 1
            if str(leg.get("action")).upper() == "SELL":
                net += float(px)
            else:
                net -= float(px)
        # Partial book = wrong mark. Wait until every leg has a live print.
        if priced != len(legs):
            if priced > 0:
                _record_mark_audit_safe(
                    row["decision_id"], "held_partial", round(net, 2), spot, audit_legs,
                )
                log.warning(
                    "GO mark held: %s priced %s/%s legs; waiting for a full book",
                    row["decision_id"], priced, len(legs),
                )
            continue
        if _mark_jump_check(row["decision_id"], row.get("mark_premium"), round(net, 2)) == "hold":
            _record_mark_audit_safe(row["decision_id"], "held_jump", round(net, 2), spot, audit_legs)
            log.warning(
                "GO mark held: %s moved from %s to %s in one refresh; accepted only if confirmed",
                row["decision_id"], row.get("mark_premium"), round(net, 2),
            )
            continue
        try:
            arm_pct = float(_GO_PREFS.get("trail_pct") or go_eff.TRAIL_ARM_PCT)
        except (TypeError, ValueError):
            arm_pct = float(go_eff.TRAIL_ARM_PCT)
        if go_eff.mark_open(
            row["decision_id"],
            mark_premium=round(net, 2),
            arm_pct=arm_pct,
            mark_spot=spot,
        ) is None:
            continue
        _record_mark_audit_safe(row["decision_id"], "chain_refresh", round(net, 2), spot, audit_legs)
        updated += 1
    return updated


# 6-Dec: open GO marks refreshed only when a browser polled /api/go/alerts for that index.
# 4-Dec BANKNIFTY STRUCTURE was last marked 09:21:29, then sat unmarked for ~6h with no
# time stop, hard stop, or trail, and SESSION_END booked the 09:21 mark as its exit.
# This marker reprices every index with an open staged GO whether or not it is on screen.
BIAS_SCOPE_LABEL = "Skew + VIX only"

_GO_MARK_INTERVAL_S = 5.0
_GO_MARK_SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX")
_GO_MARK_NO_CHAIN_LOG_S = 60.0
_GO_MARK_TASK: Optional["asyncio.Task"] = None
_GO_MARK_NO_CHAIN_LOGGED: dict[str, float] = {}


async def _go_mark_cycle(win: str) -> dict[str, int]:
    """One pass over every index with an open staged GO. Returns marks updated per index.

    An open position whose chain cannot be read is not marked and is reported loudly
    (rate limited), never marked from a guess.
    """
    from data.journal import go_efficiency as go_eff

    out: dict[str, int] = {}
    for sym in _GO_MARK_SYMBOLS:
        opens = await asyncio.to_thread(go_eff.list_open, sym)
        if not opens:
            continue
        dash = await _aload_active_dashboard(sym, win)
        if dash is None or getattr(dash, "levels", None) is None:
            out[sym] = 0
            now = time.time()
            if now - _GO_MARK_NO_CHAIN_LOGGED.get(sym, 0.0) >= _GO_MARK_NO_CHAIN_LOG_S:
                _GO_MARK_NO_CHAIN_LOGGED[sym] = now
                log.warning("go.mark: %s has %d open GO(s) but no readable chain", sym, len(opens))
                event(
                    "go.mark.no_chain",
                    level="WARNING",
                    ok=False,
                    workflow="go.mark",
                    symbol=sym,
                    open=len(opens),
                )
            continue
        out[sym] = await _go_refresh_open_marks(sym, dash)
    return out


async def _go_mark_loop() -> None:
    while True:
        try:
            if not config.is_market_open():
                await asyncio.sleep(30.0)
                continue
            win = _norm_window_key(_ACTIVE_STATE.get("window") or "current_week")
            await _go_mark_cycle(win)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("go.mark cycle failed", exc_info=True)
        await asyncio.sleep(_GO_MARK_INTERVAL_S)


def _ensure_go_marker() -> None:
    """Arm the GO marker on the running event loop. Idempotent."""
    global _GO_MARK_TASK
    if os.environ.get("COCKPIT_GO_MARKER", "1").strip() == "0":
        return
    task = _GO_MARK_TASK
    if task is not None and not task.done():
        return
    _GO_MARK_TASK = asyncio.get_running_loop().create_task(_go_mark_loop(), name="go-marker")



def _go_collect_ideas(batch) -> list:
    if batch is None:
        return []
    ideas = []
    for attr in (
        "higher_ce_recommendations",
        "higher_pe_recommendations",
        "lower_ce_recommendations",
        "lower_pe_recommendations",
        "tactical_ce_recommendations",
        "tactical_pe_recommendations",
        "ce_recommendations",
        "pe_recommendations",
    ):
        ideas.extend(list(getattr(batch, attr, None) or []))
    # de-dupe by rec_id
    seen = set()
    out = []
    for idea in ideas:
        rid = getattr(idea, "rec_id", None) or id(idea)
        if rid in seen:
            continue
        seen.add(rid)
        out.append(idea)
    return out


def _go_sentinel_context(sym: str) -> dict:
    """Best recent Sentinel signal + bullish/bearish lean for GO evidence."""
    inst_id = f"{sym}-FUT"
    try:
        sigs = list_recent_signals(inst_id, limit=20) or []
    except Exception:
        sigs = []
    above_vwap = None
    try:
        bars = list_recent_bars(inst_id, timeframe="1m", limit=1, session_only=True, _auto_populate=False)
        if bars:
            b = bars[-1]
            vwap = float(getattr(b, "vwap", 0) or 0)
            close = float(getattr(b, "close", 0) or 0)
            if vwap > 0 and close > 0:
                above_vwap = close >= vwap
    except Exception:
        above_vwap = None
    if not sigs:
        return {
            "score": 0.0,
            "type": None,
            "category": None,
            "cvd_aligned": None,
            "above_vwap": above_vwap,
            "range_ok": None,
            "tape_ok": True,
            "recent_types": [],
            "trigger_speed": None,
            "entry_price": None,
            "target_1_pts": None,
            "target_2_pts": None,
            "invalidation_level": None,
        }
    # Prefer confirmed 1m bars over MICRO_BURST when scores tie — micro is SCOUT-only.
    def _sig_rank(s) -> tuple:
        sc = float(getattr(s, "score", 0) or 0)
        speed = str(getattr(s, "trigger_speed", "") or "").upper()
        confirmed = 1 if speed != "MICRO_BURST" else 0
        return (sc, confirmed)

    best = max(sigs, key=_sig_rank)
    score = float(getattr(best, "score", 0) or 0)
    typ = str(getattr(best, "type", "") or "")
    cat = str(getattr(best, "category", "") or "")
    trigger_speed = str(getattr(best, "trigger_speed", "") or "") or None
    recent_types = [
        str(getattr(s, "type", "") or "")
        for s in sigs
        if str(getattr(s, "type", "") or "")
    ]
    tags = getattr(best, "context_tags_json", None) or getattr(best, "context_tags", None) or []
    if isinstance(tags, str):
        try:
            import json as _json
            tags = _json.loads(tags) or []
        except Exception:
            tags = []
    tag_set = {str(t).upper() for t in (tags or [])}
    # Prefer explicit VWAP tags on the signal; else last bar close vs session VWAP.
    if "ABOVE_VWAP" in tag_set:
        above_vwap = True
    elif "BELOW_VWAP" in tag_set:
        above_vwap = False
    range_ok = any(
        "ABSORPTION" in str(getattr(s, "type", "")).upper()
        or "EXHAUSTION" in str(getattr(s, "type", "")).upper()
        for s in sigs
        if float(getattr(s, "score", 0) or 0) >= 65
    )
    break_ok = any(
        "CONTINUATION" in str(getattr(s, "type", "")).upper()
        or "BREAK" in str(getattr(s, "type", "")).upper()
        for s in sigs
        if float(getattr(s, "score", 0) or 0) >= 70
    )
    def _sig_float(name: str) -> float | None:
        try:
            v = getattr(best, name, None)
            f = float(v) if v is not None else 0.0
            return f if f > 0 else None
        except (TypeError, ValueError):
            return None

    return {
        "score": score,
        "type": typ or None,
        "category": cat or None,
        "bias": str(getattr(best, "bias", "") or "") or None,
        "cvd_aligned": cat in ("BULLISH", "BEARISH") and score >= 65,
        "above_vwap": above_vwap,
        "range_ok": bool(range_ok) if not break_ok else False,
        "tape_ok": not break_ok,  # writer: continuation through levels is bad
        "break_ok": bool(break_ok),
        "recent_types": recent_types,
        "trigger_speed": trigger_speed,
        "entry_price": _sig_float("entry_price"),
        "target_1_pts": _sig_float("target_1_pts"),
        "target_2_pts": _sig_float("target_2_pts"),
        "invalidation_level": _sig_float("invalidation_level"),
    }


def _go_lunch_chop_now() -> bool:
    now = _get_ist_now()
    mins = now.hour * 60 + now.minute
    return (11 * 60) <= mins < (13 * 60 + 30)


def _go_mtf_leans(sym: str, dash=None) -> dict[str, str]:
    """Best-effort 1m/5m/15m leans for soft multi-TF boost.

    Uses direction_confluence net lean as 5m proxy; recent sentinel category as 1m;
    bias / breadth as 15m proxy when available. Missing → NA (no homework UI).
    """
    leans = {"1m": "NA", "5m": "NA", "15m": "NA"}
    tape = _go_sentinel_context(sym)
    cat = str(tape.get("category") or "").upper()
    if cat == "BULLISH":
        leans["1m"] = "UP"
    elif cat == "BEARISH":
        leans["1m"] = "DOWN"
    try:
        if dash is not None:
            from analytics.direction_confluence import compute_direction_confluence
            lvl = getattr(dash, "levels", None)
            conf = compute_direction_confluence(
                spot=getattr(lvl, "spot", None),
                call_wall=getattr(lvl, "call_wall", None),
                put_wall=getattr(lvl, "put_wall", None),
                flip=getattr(lvl, "flip", None),
                regime=getattr(lvl, "regime", None),
                pcr=getattr(lvl, "pcr", None),
                india_vix=getattr(dash, "india_vix", None),
            )
            up = int(getattr(conf, "up_count", 0) or 0)
            down = int(getattr(conf, "down_count", 0) or 0)
            net = up - down
            if net >= 2:
                leans["5m"] = "UP"
            elif net <= -2:
                leans["5m"] = "DOWN"
            elif net != 0:
                leans["5m"] = "UP" if net > 0 else "DOWN"
            agr = float(getattr(conf, "agreement_pct", 0) or 0)
            if agr >= 60 and net > 0:
                leans["15m"] = "UP"
            elif agr >= 60 and net < 0:
                leans["15m"] = "DOWN"
    except Exception:
        pass
    return leans


def _go_unusual_at_strike(dash, strike: float) -> dict | None:
    """Flag unusual OI/volume near a candidate strike from chain frame."""
    from analytics.go_desk import unusual_oi_volume_flag
    import pandas as pd

    df = getattr(dash, "contracts", None)
    if df is None or strike is None:
        return None
    try:
        if not isinstance(df, pd.DataFrame) or df.empty:
            return None
        # Prefer rows near strike
        if "strike" not in df.columns:
            return None
        band = df[(df["strike"] - float(strike)).abs() <= 1e-6]
        if band.empty:
            band = df.iloc[0:0]
        oi_col = "oi" if "oi" in df.columns else ("open_interest" if "open_interest" in df.columns else None)
        vol_col = "volume" if "volume" in df.columns else None
        if oi_col is None and vol_col is None:
            return None
        oi_all = [float(x) for x in df[oi_col].dropna().tolist()] if oi_col else []
        vol_all = [float(x) for x in df[vol_col].dropna().tolist()] if vol_col else []
        oi_all_sorted = sorted(oi_all)
        vol_all_sorted = sorted(vol_all)
        med_oi = oi_all_sorted[len(oi_all_sorted) // 2] if oi_all_sorted else None
        med_vol = vol_all_sorted[len(vol_all_sorted) // 2] if vol_all_sorted else None
        oi_v = float(band[oi_col].sum()) if oi_col and not band.empty else None
        vol_v = float(band[vol_col].sum()) if vol_col and not band.empty else None
        return unusual_oi_volume_flag(
            strike=float(strike),
            oi=oi_v,
            volume=vol_v,
            median_oi=med_oi,
            median_vol=med_vol,
        )
    except Exception:
        return None


def _go_iv_rv(dash, sym: str) -> tuple[float | None, float | None]:
    """ATM IV from chain; RV from recent timeseries spots when available.

    RV uses close-to-close on recent session spots from ``app.timeseries.load_day``.
    Missing RV leaves the evidence factor optional (does not hard-block FIRE).
    Returns percent points for evidence readability.
    """
    iv = _extract_active_atm_iv(dash)
    if iv is not None and float(iv) > 1.5:  # likely already percent
        iv_pct = round(float(iv), 2)
    elif iv is not None:
        iv_pct = round(float(iv) * 100.0, 2)
    else:
        iv_pct = None

    rv_pct = None
    try:
        from app.timeseries import available_days, load_day
        from target_engine.realized_vol import compute_close_to_close_rv

        days = available_days(sym) or []
        closes: list[float] = []
        for day in list(reversed(days))[:8]:
            df = load_day(day, sym)
            if df is None or getattr(df, "empty", True):
                continue
            col = "spot" if "spot" in df.columns else None
            if col is None:
                continue
            vals = [float(x) for x in df[col].dropna().tolist() if float(x) > 0]
            if vals:
                closes.append(vals[-1])
        if len(closes) >= 5:
            rv = float(compute_close_to_close_rv(closes[-10:], trading_periods_per_year=252.0))
            rv_pct = round(rv * 100.0, 2)
    except Exception:
        rv_pct = None
    return iv_pct, rv_pct


def _go_structural_map(sym: str, dash) -> dict | None:
    """Build the Home structural map for GO evidence. Soft-fail → None."""
    try:
        from analytics.structural_map import build_structural_map
        from analytics.structural_tape import vp_and_zones_for
        from analytics.session_map import load_prior_marks
        from analytics.position_context import tpo_context_for
        from analytics.level_ledger import structural_chase_state

        levels = getattr(dash, "levels", None)
        if levels is None:
            return None
        spot = float(getattr(levels, "spot", 0) or 0)
        if spot <= 0:
            return None
        idx = config.get_index(sym)
        step = float(idx.strike_step)
        session_day = _get_ist_now().strftime("%Y-%m-%d")
        prior_marks = None
        try:
            prior_marks = load_prior_marks(sym, session_day)
        except Exception:
            prior_marks = None
        value_area = {"text": "No prior value area.", "inside": None}
        developing_tpo = None
        try:
            tpo_ctx = tpo_context_for(sym, session_day, spot, getattr(dash, "source", None))
            value_area = tpo_ctx.get("value_area") or value_area
            developing_tpo = tpo_ctx.get("developing_tpo")
        except Exception:
            pass
        try:
            tape_struct = vp_and_zones_for(sym, session_day, spot, strike_step=step)
        except Exception:
            tape_struct = {
                "volume_profile": None,
                "session_vp": None,
                "session_vpoc": None,
                "supply_demand": [],
            }
        day_ohlc_raw = getattr(dash, "day_ohlc", None)
        day_ohlc = day_ohlc_raw if isinstance(day_ohlc_raw, dict) else {}
        try:
            standing_oi = _standing_oi(dash, spot, float(idx.band_pts))
        except Exception:
            standing_oi = {}
        try:
            chase_state = structural_chase_state(sym, spot, today=session_day)
        except Exception:
            chase_state = None
        return build_structural_map(
            spot,
            call_wall=float(getattr(levels, "call_wall", 0) or 0) or None,
            put_wall=float(getattr(levels, "put_wall", 0) or 0) or None,
            gamma_flip=float(getattr(levels, "flip", 0) or 0) or None,
            dex_flip=float(getattr(levels, "dex_flip", 0) or 0) or None,
            call_delta_wall=float(getattr(levels, "call_delta_wall", 0) or 0) or None,
            put_delta_wall=float(getattr(levels, "put_delta_wall", 0) or 0) or None,
            magnet=float(getattr(levels, "magnet", 0) or 0) or None,
            max_pain=float(getattr(levels, "max_pain", 0) or 0) or None,
            prior_marks=prior_marks,
            day_ohlc=day_ohlc,
            value_area=value_area,
            standing_oi=standing_oi,
            volume_profile=tape_struct.get("volume_profile"),
            session_vpoc=tape_struct.get("session_vpoc"),
            session_vp=tape_struct.get("session_vp"),
            developing_tpo=developing_tpo,
            chase_state=chase_state,
            supply_demand=tape_struct.get("supply_demand") or [],
            basis_status=tape_struct.get("basis_status"),
            basis_note=tape_struct.get("basis_note"),
            strike_step=step,
        )
    except Exception as exc:
        log.debug("go structural_map: %s", exc)
        return None


def _go_opening_pack(sym: str, dash) -> dict:
    """Opening watch + catalyst risk for GO. Soft-fail fields stay None."""
    market_open = bool(config.is_market_open())
    opening_watch = None
    try:
        pm = dict(get_pre_market_state(sym) or {})
        _attach_opening_watch(pm, symbol=sym, dash=dash)
        opening_watch = pm.get("opening_watch")
    except Exception as exc:
        log.debug("go opening_watch: %s", exc)
    catalyst_risk = None
    try:
        from data.news import fetch_news
        from analytics.market_intelligence import analyze_news

        catalyst_risk = str(analyze_news(fetch_news()).catalyst_risk_level or "") or None
    except Exception as exc:
        log.debug("go catalyst_risk: %s", exc)
    return {
        "opening_watch": opening_watch,
        "catalyst_risk_level": catalyst_risk,
        "market_open": market_open,
    }


def _prepare_go_shared_ctx(sym: str, win: str, dash: DashboardData) -> dict[str, Any]:
    """Compute Sentinel tape, structural map, opening pack, vol & blast once
    off the event loop; reused across all 3 GO modes in ``/api/go/feed``."""
    from app.intraday_features import structure_vol_regime

    levels = getattr(dash, "levels", None)
    batch = _latest_rec_batch(sym, win)
    ideas = _go_collect_ideas(batch)
    oi_ts = getattr(levels, "oi_timestamp", None) if levels is not None else None
    oi_ts_s = oi_ts.isoformat() if hasattr(oi_ts, "isoformat") else (str(oi_ts) if oi_ts else None)
    oi_stale = bool(getattr(levels, "oi_stale", False)) if levels is not None else False
    tape = _go_sentinel_context(sym)
    lunch_chop = _go_lunch_chop_now()
    structural_map = _go_structural_map(sym, dash)
    opening_pack = _go_opening_pack(sym, dash)

    vol = "mid"
    try:
        vol = structure_vol_regime(dash) or "mid"
    except Exception:
        vol = "mid"

    blast_safe = True
    blast_tag = None
    try:
        from app.gammablast import evaluate_dashboard_gamma_blast
        blast = evaluate_dashboard_gamma_blast(dash, sym) or {}
        if blast.get("active"):
            blast_safe = False
            blast_tag = "ACTIVE"
        elif blast.get("coiling"):
            blast_tag = "COILING"
    except Exception:
        pass

    return {
        "batch": batch,
        "ideas": ideas,
        "oi_ts_s": oi_ts_s,
        "oi_stale": oi_stale,
        "tape": tape,
        "lunch_chop": lunch_chop,
        "structural_map": structural_map,
        "opening_pack": opening_pack,
        "vol": vol,
        "blast_safe": blast_safe,
        "blast_tag": blast_tag,
    }


async def _compose_go_decision(
    sym: str,
    win: str,
    mode: str,
    delta_pref: float,
    *,
    _dash: Optional[DashboardData] = None,
    _shared_ctx: Optional[dict] = None,
):
    """Build one GoDecision from live dashboard + recommendation batch + Sentinel."""
    idx = config.get_index(sym)
    dash = _dash if _dash is not None else _dash_or_503(await _aload_active_dashboard(sym, win), sym)
    levels = getattr(dash, "levels", None)
    if levels is None:
        raise HTTPException(status_code=503, detail="Levels unavailable for GO desk.")

    mode_norm = (mode or "directional").lower()
    next_dash = None
    if mode_norm == "structure" and idx.has_weekly:
        try:
            next_dash = await _aload_active_dashboard(sym, "next_week")
        except Exception as exc:
            log.debug("go next_week chain: %s", exc)

    return await asyncio.to_thread(
        _compose_go_decision_sync,
        sym, win, mode_norm, delta_pref, idx, dash, next_dash, _shared_ctx,
    )


_PLAYBOOK_HEALTH_TTL_S = 60.0
_PLAYBOOK_HEALTH_CACHE: dict = {"at": 0.0, "val": None}


def _go_playbook_health() -> dict | None:
    """Rolling per-playbook verdicts from the GO ledger, cached 60 s. None on failure (logged)."""
    now = time.monotonic()
    if _PLAYBOOK_HEALTH_CACHE["val"] is not None and now - _PLAYBOOK_HEALTH_CACHE["at"] < _PLAYBOOK_HEALTH_TTL_S:
        return _PLAYBOOK_HEALTH_CACHE["val"]
    try:
        from data.journal import go_efficiency as go_eff

        val = go_eff.playbook_health()
    except Exception as exc:
        log.warning("go playbook health unavailable (no de-size applied): %s", exc)
        return None
    _PLAYBOOK_HEALTH_CACHE.update(at=now, val=val)
    return val


def _apply_playbook_health(decision):
    """Plan 2.2: de-size a playbook whose live-priced record has failed (see go_desk cap)."""
    from analytics.go_desk import apply_playbook_health_cap

    health = _go_playbook_health()
    if not health:
        return decision
    state, size, thesis = apply_playbook_health_cap(
        health=health,
        mode=str(getattr(decision, "mode", "") or ""),
        strategy_key=str(getattr(decision, "strategy_key", "") or ""),
        state=decision.state,
        size=decision.size_tier,
        soft=decision.soft_flags,
        thesis=decision.thesis,
    )
    decision.state, decision.size_tier, decision.thesis = state, size, thesis
    return decision


def _compose_go_decision_sync(
    sym: str,
    win: str,
    mode: str,
    delta_pref: float,
    idx: Any,
    dash: DashboardData,
    next_dash: Optional[DashboardData],
    shared_ctx: Optional[dict],
):
    from analytics.go_desk import (
        build_directional_decision,
        build_structure_decision,
        build_writer_decision,
    )
    from structures.suggest import suggest_structures

    levels = getattr(dash, "levels", None)
    ctx = shared_ctx if shared_ctx is not None else _prepare_go_shared_ctx(sym, win, dash)
    batch = ctx["batch"]
    ideas = ctx["ideas"]
    oi_ts_s = ctx["oi_ts_s"]
    oi_stale = ctx["oi_stale"]
    tape = ctx["tape"]
    lunch_chop = ctx["lunch_chop"]
    structural_map = ctx["structural_map"]
    opening_pack = ctx["opening_pack"]
    vol = ctx["vol"]
    blast_safe = ctx["blast_safe"]
    blast_tag = ctx["blast_tag"]
    spot_gap = _go_spot_gap(dash, sym)

    mode = (mode or "directional").lower()
    if mode not in ("directional", "structure", "writer"):
        mode = "directional"

    if mode == "structure":
        from analytics.iv_skew import skew_25delta

        contracts_df = getattr(dash, "contracts", None)
        spot_f = float(getattr(levels, "spot", 0) or 0)
        skew = skew_25delta(contracts_df, spot_f) if contracts_df is not None and spot_f > 0 else {}
        near_iv = skew.get("near_atm_iv")
        next_iv = skew.get("next_atm_iv")
        bias = None
        try:
            bias = float(getattr(batch, "directional_bias_score", 0) or 0) if batch else None
        except Exception:
            bias = None
        cands = suggest_structures(
            levels,
            vol,
            lot_size=int(idx.lot_size),
            spread_width=int(idx.strike_step) * 2,
            strike_step=int(idx.strike_step),
            blast={"active": not blast_safe, "coiling": blast_tag == "COILING"} if blast_tag else None,
            sentinel_signals=None,
            bias_score=bias,
            near_atm_iv=near_iv,
            next_atm_iv=next_iv,
        )
        # Prefer term structure candidate when front is clearly rich
        primary = cands[0] if cands else None
        if near_iv is not None and next_iv is not None:
            n = float(near_iv)
            x = float(next_iv)
            if n > 1.5:
                n /= 100.0
            if x > 1.5:
                x /= 100.0
            if (n - x) * 100.0 >= 1.5:
                for c in cands:
                    nm = str(getattr(c, "name", "")).lower()
                    if "calendar" in nm or "diagonal" in nm:
                        primary = c
                        break

        leg_ltps: dict[tuple[str, float], float] = {}
        leg_ltps_dated: dict[tuple[str, float, str], float] = {}
        next_df = None
        needs_next = primary and any(len(leg) > 3 and str(leg[3]) == "next" for leg in (primary.legs or []))
        if needs_next and idx.has_weekly:
            next_df = getattr(next_dash, "contracts", None) if next_dash is not None else None
        if primary and getattr(primary, "legs", None):
            for leg in primary.legs:
                action, typ, strike = leg[0], leg[1], leg[2]
                exp_tag = str(leg[3]) if len(leg) > 3 else "near"
                opt = "CE" if str(typ).upper().startswith("C") else "PE"
                src = next_df if exp_tag == "next" and next_df is not None else contracts_df
                px = _chain_leg_ltp(src, float(strike), opt)
                if px is not None:
                    leg_ltps[(opt, float(strike))] = float(px)
                    leg_ltps_dated[(opt, float(strike), exp_tag)] = float(px)
        decision = build_structure_decision(
            symbol=sym,
            lot_size=int(idx.lot_size),
            strike_step=int(idx.strike_step),
            levels=levels,
            vol_regime=vol,
            structure=primary,
            oi_ts=oi_ts_s,
            oi_stale=oi_stale,
            blast_safe=blast_safe,
            sentinel_range_ok=tape.get("range_ok"),
            leg_ltps=leg_ltps,
            leg_ltps_dated=leg_ltps_dated,
            near_atm_iv=near_iv,
            next_atm_iv=next_iv,
            structural_map=structural_map,
            opening_watch=opening_pack.get("opening_watch"),
            catalyst_risk_level=opening_pack.get("catalyst_risk_level"),
            market_open=bool(opening_pack.get("market_open", True)),
            spot_gap=spot_gap,
        )
    elif mode == "writer":
        step = int(idx.strike_step)
        cw = float(getattr(levels, "call_wall", 0) or 0)
        pw = float(getattr(levels, "put_wall", 0) or 0)
        iv, rv = _go_iv_rv(dash, sym)
        contracts_df = getattr(dash, "contracts", None)
        sc = (cw + step) if cw else None
        sp = (pw - step) if pw else None
        credit_call = _chain_leg_ltp(contracts_df, float(sc), "CE") if sc else None
        credit_put = _chain_leg_ltp(contracts_df, float(sp), "PE") if sp else None
        # No exchange SPAN in-tree — leave margin unset (UI "—"). Live credits
        # still fill risk.credit_or_debit; do not invent lot×2000 or prem×15.
        margin_est = None
        decision = build_writer_decision(
            symbol=sym,
            lot_size=int(idx.lot_size),
            strike_step=step,
            levels=levels,
            vol_regime=vol,
            iv=iv,
            rv=rv,
            oi_ts=oi_ts_s,
            oi_stale=oi_stale,
            blast_safe=blast_safe,
            tape_ok=bool(tape.get("tape_ok", True)),
            short_call=sc,
            short_put=sp,
            credit_call=credit_call,
            credit_put=credit_put,
            margin_est_inr=margin_est,
            structural_map=structural_map,
            opening_watch=opening_pack.get("opening_watch"),
            catalyst_risk_level=opening_pack.get("catalyst_risk_level"),
            market_open=bool(opening_pack.get("market_open", True)),
            spot_gap=spot_gap,
        )
    else:
        bias = float(getattr(batch, "directional_bias_score", 0) or 0) if batch else 0.0
        idea_score = max((getattr(i, "quality_score", 0) or 0) for i in ideas) if ideas else 0
        sent_score = float(tape.get("score") or 0)
        # Prefer live Sentinel score when present; else fall back to idea quality
        primary_sent = sent_score if sent_score > 0 else float(idea_score)
        # Tape factors from Sentinel only — never invent CVD/VWAP from bias placeholders.
        cvd_aligned = tape.get("cvd_aligned")
        above_vwap = tape.get("above_vwap")
        if above_vwap is None:
            # Category BULLISH/BEARISH is not a VWAP read; leave unknown.
            above_vwap = None
        mtf_leans = _go_mtf_leans(sym, dash)
        unusual = None
        top_idea = max(ideas, key=lambda i: int(getattr(i, "quality_score", 0) or 0)) if ideas else None
        if top_idea is not None and getattr(top_idea, "strike", None):
            unusual = _go_unusual_at_strike(dash, float(top_idea.strike))
        # Live premium at the delta-nudged strike (latch/ATM ± OTM steps).
        chain_ltp = None
        try:
            from analytics.go_desk import nudge_strike_for_delta, sentinel_side_from_bias

            step = float(idx.strike_step)
            spot_f = float(getattr(levels, "spot", 0) or 0)
            atm = round(spot_f / step) * step if step and spot_f > 0 else 0.0
            # Bias/category first — never '"DOWN" in type' (EXHAUSTION_DOWN is LONG/CE).
            side_guess = sentinel_side_from_bias(
                bias=tape.get("bias"),
                category=tape.get("category"),
                sentinel_type=tape.get("type"),
            ) or "CE"
            if top_idea is not None:
                side_guess = str(getattr(top_idea, "side", side_guess) or side_guess).upper()
                strike_g = float(getattr(top_idea, "strike", 0) or 0) or atm
            else:
                strike_g = atm
            strike_g = nudge_strike_for_delta(
                strike_g,
                side=side_guess,
                strike_step=step,
                delta_pref=float(delta_pref or 0.50),
            )
            if strike_g > 0:
                chain_ltp = _chain_leg_ltp(getattr(dash, "contracts", None), float(strike_g), side_guess)
        except Exception as exc:
            log.debug("go chain_ltp lookup: %s", exc)
        # Breadth: prefer live advances/declines; Ideas bias only when present.
        breadth_aligned = None
        try:
            mb = getattr(dash, "market_breadth", None) or {}
            if isinstance(mb, dict):
                adv = mb.get("advances")
                dec = mb.get("declines")
                if adv is not None and dec is not None:
                    side_is_ce = True
                    st = str(tape.get("type") or "").upper()
                    if top_idea is not None:
                        side_is_ce = str(getattr(top_idea, "side", "CE") or "CE").upper() == "CE"
                    else:
                        from analytics.go_desk import sentinel_side_from_bias

                        side_is_ce = (
                            sentinel_side_from_bias(
                                bias=tape.get("bias"),
                                category=tape.get("category"),
                                sentinel_type=st,
                            )
                            == "CE"
                        )
                    if side_is_ce:
                        breadth_aligned = int(adv) > int(dec)
                    else:
                        breadth_aligned = int(dec) > int(adv)
        except Exception:
            breadth_aligned = None
        if breadth_aligned is None and bias:
            breadth_aligned = abs(bias) >= 1.5
        # Real TE dial only — never invent 60/40. Soft-fail leaves weight excluded.
        te_score = _go_te_dial_score(sym, dash)
        decision = build_directional_decision(
            symbol=sym,
            lot_size=int(idx.lot_size),
            strike_step=int(idx.strike_step),
            levels=levels,
            trade_ideas=ideas,
            sentinel_score=primary_sent,
            sentinel_type=tape.get("type"),
            cvd_aligned=cvd_aligned,
            above_vwap=above_vwap,
            breadth_aligned=breadth_aligned,
            target_confluence=te_score,
            oi_ts=oi_ts_s,
            oi_stale=oi_stale,
            chain_ok=True,
            lunch_chop=lunch_chop,
            blast_tag=blast_tag,
            delta_pref=float(delta_pref or 0.50),
            mtf_leans=mtf_leans,
            unusual_strike=unusual,
            chain_ltp=chain_ltp,
            confirming_types=list(tape.get("recent_types") or []),
            trigger_speed=tape.get("trigger_speed"),
            structural_map=structural_map,
            opening_watch=opening_pack.get("opening_watch"),
            catalyst_risk_level=opening_pack.get("catalyst_risk_level"),
            market_open=bool(opening_pack.get("market_open", True)),
            sentinel_entry=tape.get("entry_price"),
            sentinel_target_1_pts=tape.get("target_1_pts"),
            sentinel_target_2_pts=tape.get("target_2_pts"),
            sentinel_invalidation=tape.get("invalidation_level"),
            sentinel_bias=tape.get("bias"),
            sentinel_category=tape.get("category"),
            spot_gap=spot_gap,
        )
        # Refill leg LTP from the live chain at the final (possibly nudged) strike.
        try:
            for leg in getattr(decision, "contracts", None) or []:
                if getattr(leg, "strike", None) and getattr(leg, "opt_type", None):
                    px = _chain_leg_ltp(
                        getattr(dash, "contracts", None),
                        float(leg.strike),
                        str(leg.opt_type),
                    )
                    if px is not None and float(px) > 0:
                        leg.ltp = float(px)
        except Exception as exc:
            log.debug("go leg ltp refill: %s", exc)
    return _apply_playbook_health(decision)


@app.get("/api/go/decision")
async def get_go_decision(
    symbol: Optional[str] = None,
    window: Optional[str] = None,
    mode: Optional[str] = None,
    delta_pref: Optional[float] = None,
):
    """Primary Decisive GO for the firing lane."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    md = (mode or _GO_PREFS.get("mode") or "directional").lower()
    dp = float(delta_pref if delta_pref is not None else _GO_PREFS.get("delta_pref") or 0.50)
    started = time.perf_counter()
    decision = await _compose_go_decision(sym, win, md, dp)
    load_ms = (time.perf_counter() - started) * 1000.0
    started = time.perf_counter()
    payload = await asyncio.to_thread(_finalize_go_decision_sync, sym, win, decision)
    finalize_ms = (time.perf_counter() - started) * 1000.0
    return _with_stage_timing(payload, {"load": load_ms, "finalize": finalize_ms})


def _finalize_go_decision_sync(sym: str, win: str, decision) -> dict:
    payload = decision.to_dict()
    notify = None
    auto_stage = None
    if payload.get("state") in ("FIRE", "SCOUT"):
        # Off-session EMITs inflate the ledger without a tradeable window.
        if config.is_market_open():
            try:
                from data.journal import go_efficiency as go_eff
                go_eff.record_event("EMIT", payload)
            except Exception as exc:
                log.debug("go EMIT ledger: %s", exc)
        if payload.get("state") == "FIRE":
            notify = _go_maybe_notify_fire(payload)
            auto_stage = _go_maybe_auto_stage_fire(payload)
    working = None
    try:
        from data.journal import go_efficiency as go_eff
        from analytics.go_desk import working_fire_advisory

        opens = go_eff.list_open(sym, include_decision=True)
        working = working_fire_advisory(strip_decision=payload, open_rows=opens)
    except Exception as exc:
        log.debug("go working advisory: %s", exc)
    prefs_out = dict(_GO_PREFS)
    wu = str(prefs_out.get("webhook_url") or "")
    if wu:
        prefs_out["webhook_url"] = wu[:24] + "…" if len(wu) > 24 else wu
    dash = _load_active_dashboard(sym, win)
    return _attach_spot_sot({
        "symbol": sym,
        "window": win,
        "prefs": prefs_out,
        "decision": payload,
        "notify": notify,
        "auto_stage": auto_stage,
        "working": working,
    }, dash, sym)


@app.get("/api/go/feed")
async def get_go_feed(
    symbol: Optional[str] = None,
    window: Optional[str] = None,
    mode: Optional[str] = None,
    delta_pref: Optional[float] = None,
):
    """Ranked FIRE/SCOUT feed (Phase 0: primary + structure/writer alternates)."""
    from analytics.go_desk import rank_feed

    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    md = (mode or _GO_PREFS.get("mode") or "directional").lower()
    dp = float(delta_pref if delta_pref is not None else _GO_PREFS.get("delta_pref") or 0.50)
    # Load once for the shared context. With no usable book, the composer owns
    # the 503 exactly as the single-mode endpoint does.
    dash = await _aload_active_dashboard(sym, win)
    if dash is not None and getattr(dash, "levels", None) is None:
        dash = None
    shared_ctx = None
    if dash is not None:
        shared_ctx = await asyncio.to_thread(_prepare_go_shared_ctx, sym, win, dash)
    primary = await _compose_go_decision(sym, win, md, dp, _dash=dash, _shared_ctx=shared_ctx)
    feed = [primary]
    for alt in ("directional", "structure", "writer"):
        if alt == md:
            continue
        try:
            feed.append(await _compose_go_decision(sym, win, alt, dp, _dash=dash, _shared_ctx=shared_ctx))
        except Exception as exc:
            log.debug("go feed alt %s: %s", alt, exc)

    def _finalize_feed_sync() -> dict:
        ranked = rank_feed(feed)
        items = [d.to_dict() for d in ranked]
        auto_stage = None
        if items and items[0].get("state") in ("FIRE", "SCOUT"):
            if config.is_market_open():
                try:
                    from data.journal import go_efficiency as go_eff
                    go_eff.record_event("EMIT", items[0])
                except Exception as exc:
                    log.debug("go feed EMIT ledger: %s", exc)
            if items[0].get("state") == "FIRE":
                auto_stage = _go_maybe_auto_stage_fire(items[0])
        return _attach_spot_sot({
            "symbol": sym,
            "window": win,
            "mode": md,
            "items": items,
            "auto_stage": auto_stage,
        }, dash, sym)

    return await asyncio.to_thread(_finalize_feed_sync)


@app.get("/api/go/efficiency")
async def get_go_efficiency(symbol: Optional[str] = None, limit: int = 200):
    from data.journal import go_efficiency as go_eff
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    summary = await asyncio.to_thread(go_eff.summarize, sym, limit=limit)
    return {"symbol": sym, **summary}


@app.get("/api/go/open")
async def get_go_open(symbol: Optional[str] = None, window: Optional[str] = None):
    """Open staged GOs with MFE/MAE + sticky trail + live per-leg Greeks (G3)."""
    from analytics.go_desk import GoLeg, net_greeks
    from data.journal import go_efficiency as go_eff

    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    rows = await asyncio.to_thread(go_eff.list_open, sym, include_decision=True)
    dash = await _aload_active_dashboard(sym, win)
    iv, _rv = _go_iv_rv(dash, sym)
    iv_dec = (float(iv) / 100.0) if iv is not None and float(iv) > 0 else None
    idx = config.get_index(sym)
    sot = _spot_sot_pack(dash, sym) if dash is not None else {"spot": 0.0, "chain_spot": 0.0, "spot_source": None}
    spot_live = float(sot["spot"] or 0)

    for row in rows:
        row["trail"] = {
            "armed": bool(row.get("trail_armed")),
            "trail_stop": row.get("trail_stop"),
            "mfe": row.get("mfe"),
            "mae": row.get("mae"),
        }
        decision = row.pop("decision", None) or {}
        contracts_raw = decision.get("contracts") or []
        contracts = [
            GoLeg(
                action=str(c.get("action") or "BUY"),
                opt_type=str(c.get("opt_type") or "CE"),
                strike=float(c.get("strike") or 0),
                ltp=c.get("ltp"),
            )
            for c in contracts_raw
        ]
        spot = float(row.get("mark_spot") or row.get("entry_spot") or spot_live or 0)
        if not spot:
            spot = float((decision.get("context") or {}).get("spot") or 0)
        lot = int((decision.get("context") or {}).get("lot_size") or idx.lot_size)
        row["greeks"] = (
            net_greeks(contracts, spot=spot, lot_size=lot, iv=iv_dec, dte_days=3.0)
            if contracts and spot > 0 and iv_dec is not None else {}
        )
        row["contracts"] = contracts_raw
        row["strategy_type"] = decision.get("strategy_type") or row.get("strategy_key")
    return _attach_spot_sot({
        "symbol": sym,
        "open": rows,
        "iv_pct": iv,
    }, dash, sym)


@app.post("/api/go/mark")
async def post_go_mark(payload: dict = Body(...)):
    """Update mark premium / spot for a staged GO; refreshes MFE/MAE and trail."""
    from data.journal import go_efficiency as go_eff

    decision_id = str(payload.get("decision_id") or "")
    if not decision_id:
        raise HTTPException(status_code=400, detail="decision_id required")
    if payload.get("mark_premium") is None:
        raise HTTPException(status_code=400, detail="mark_premium required")
    mark_premium = float(payload["mark_premium"])
    mark_spot = payload.get("mark_spot")
    mark_spot_f = float(mark_spot) if mark_spot is not None else None

    opens = {str(r["decision_id"]): r for r in go_eff.list_open()}
    prev = opens.get(decision_id)
    if prev is None:
        raise HTTPException(
            status_code=404,
            detail="No markable GO: not OPEN, opened on an earlier session, or outside the continuous session",
        )
    if _mark_jump_check(decision_id, prev.get("mark_premium"), mark_premium) == "hold":
        _record_mark_audit_safe(decision_id, "held_jump", mark_premium, mark_spot_f, [])
        raise HTTPException(
            status_code=409,
            detail="Mark jump held — resubmit the same mark to confirm",
        )

    try:
        arm_pct = float(_GO_PREFS.get("trail_pct") or go_eff.TRAIL_ARM_PCT)
    except (TypeError, ValueError):
        arm_pct = float(go_eff.TRAIL_ARM_PCT)
    updated = go_eff.mark_open(
        decision_id,
        mark_premium=mark_premium,
        mark_spot=mark_spot_f,
        arm_pct=arm_pct,
    )
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail="No markable GO: not OPEN, opened on an earlier session, or outside the continuous session",
        )
    _record_mark_audit_safe(decision_id, "api_mark", mark_premium, mark_spot_f, [])
    return {"status": "ok", "open": updated}


@app.post("/api/go/close")
async def post_go_close(payload: dict = Body(...)):
    """Settle a staged GO with cost-aware ₹ P&L (gross − brokerage − slippage).

    No broker send. Optional ``exit_premium``; defaults to last mark.
    Mirrors journal ``close_trade`` when the STAGE row has a trade_id.
    """
    from data.journal import go_efficiency as go_eff
    from data.journal import store as journal_store

    decision_id = str(payload.get("decision_id") or "")
    if not decision_id:
        raise HTTPException(status_code=400, detail="decision_id required")
    exit_reason = str(payload.get("exit_reason") or "MANUAL")
    exit_premium = payload.get("exit_premium")
    exit_spot = payload.get("exit_spot")
    exit_px = float(exit_premium) if exit_premium is not None else None
    exit_spot_f = float(exit_spot) if exit_spot is not None else None

    opens = {r["decision_id"]: r for r in go_eff.list_open()}
    open_row = opens.get(decision_id)
    settled = go_eff.close_open(
        decision_id,
        status="CLOSED",
        exit_premium=exit_px,
        exit_spot=exit_spot_f,
        exit_reason=exit_reason,
    )
    if settled is None:
        raise HTTPException(status_code=404, detail="No staged GO for that decision_id")

    journal_closed = None
    tid = (open_row or {}).get("trade_id") or payload.get("trade_id")
    if tid and not settled.get("already_closed"):
        try:
            journal_closed = journal_store.close_trade(
                tid,
                exit_net_premium=float(
                    settled.get("exit_premium")
                    if settled.get("exit_premium") is not None
                    else (exit_px or 0)
                ),
                exit_reason=exit_reason,
            )
        except Exception as exc:
            log.debug("go close journal mirror: %s", exc)

    return {
        "status": "closed",
        "pnl": settled,
        "journal_trade_id": tid,
        "journal_net_pnl": getattr(journal_closed, "net_realized_pnl", None) if journal_closed else None,
    }


@app.get("/api/go/structure/payoff")
async def get_go_structure_payoff(
    symbol: Optional[str] = None,
    window: Optional[str] = None,
    mode: Optional[str] = None,
):
    """Expiry payoff + net/per-leg Greeks + smile + manage actions (all modes)."""
    from analytics.go_desk import GoLeg, structure_payoff_curve, net_greeks, suggest_manage_actions
    from analytics.iv_skew import smile_by_delta
    from data.journal import go_efficiency as go_eff

    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    md = (mode or _GO_PREFS.get("mode") or "structure").lower()
    if md not in ("structure", "writer", "directional"):
        md = "structure"
    idx = config.get_index(sym)
    dp = float(_GO_PREFS.get("delta_pref") or 0.50)
    decision = (await _compose_go_decision(sym, win, md, dp)).to_dict()

    contracts = [
        GoLeg(
            action=str(c.get("action") or "BUY"),
            opt_type=str(c.get("opt_type") or "CE"),
            strike=float(c.get("strike") or 0),
            ltp=c.get("ltp"),
        )
        for c in (decision.get("contracts") or [])
    ]
    spot = float((decision.get("context") or {}).get("spot") or 0) or None
    lot = int((decision.get("context") or {}).get("lot_size") or idx.lot_size)
    curve = structure_payoff_curve(
        contracts, lot_size=lot, spot=spot, strike_step=float(idx.strike_step),
    )
    dash = await _aload_active_dashboard(sym, win)
    iv, _rv = _go_iv_rv(dash, sym)
    iv_dec = (float(iv) / 100.0) if iv is not None and float(iv) > 0 else None
    greeks = net_greeks(
        contracts, spot=float(spot or 0), lot_size=lot, iv=iv_dec, dte_days=3.0,
    ) if contracts and spot and iv_dec is not None else {}
    open_row = next(
        (r for r in go_eff.list_open(sym) if r.get("decision_id") == decision.get("id")),
        None,
    )
    actions = suggest_manage_actions(
        decision, open_row=open_row, strike_step=float(idx.strike_step),
    )
    contracts_df = getattr(dash, "contracts", None)
    smile = smile_by_delta(contracts_df, float(spot or 0)) if spot and contracts_df is not None else {}
    return {
        "symbol": sym,
        "decision_id": decision.get("id"),
        "mode": decision.get("mode"),
        "payoff": curve,
        "greeks": greeks,
        "greeks_unavailable": not bool(greeks),
        "iv_pct": iv,
        "smile": smile,
        "manage_actions": actions,
        "risk": decision.get("risk") or {},
    }


@app.get("/api/go/digest")
async def get_go_digest(
    symbol: Optional[str] = None,
    minutes: int = 15,
):
    """15m rollup of GO emits + Sentinel + commentary (F1). Raw flood stays collapsed in UI."""
    from analytics.go_digest import build_signal_digest
    from commentary.storage.db import get_recent_commentary_entries
    from data.journal import go_efficiency as go_eff

    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    mins = max(1, min(int(minutes or 15), 120))
    eff = await asyncio.to_thread(go_eff.summarize, sym, limit=80)
    go_events = eff.get("recent") or []

    inst_id = f"{sym}-FUT"

    def _sigs():
        return list_recent_signals(inst_id, limit=40)

    sigs_raw = await asyncio.to_thread(_sigs)
    signals = []
    for s in sigs_raw or []:
        signals.append({
            "type": getattr(s, "type", None),
            "bias": getattr(s, "bias", None) or getattr(s, "category", None),
            "category": getattr(s, "category", None),
            "insight_text": getattr(s, "insight_text", None),
            "ts": getattr(s, "bar_start_ts", None),
            "time": _fmt_bar_stamp(getattr(s, "bar_start_ts", None)),
        })

    def _com():
        try:
            return get_recent_commentary_entries(sym, limit=40) or []
        except Exception:
            return []

    com_raw = await asyncio.to_thread(_com)
    commentary = []
    for c in com_raw:
        if isinstance(c, dict):
            commentary.append(c)
        else:
            commentary.append({
                "headline": getattr(c, "headline", None) or getattr(c, "topic", None),
                "text": getattr(c, "text", None) or getattr(c, "body", None),
                "ts": getattr(c, "created_at", None) or getattr(c, "ts", None),
            })

    digest = build_signal_digest(
        go_events=go_events,
        sentinel_signals=signals,
        commentary=commentary,
        window_minutes=mins,
    )
    return {"symbol": sym, **digest}


@app.post("/api/go/action")
async def post_go_action(payload: dict = Body(...)):
    """Stage a manage action (trail / adjust / hedge / flatten / roll_wing). No broker send."""
    from analytics.go_desk import build_manage_legs, suggest_manage_actions
    from data.journal import go_efficiency as go_eff

    decision = payload.get("decision") or {}
    action = str(payload.get("action") or "").lower()
    if not isinstance(decision, dict) or not decision.get("id"):
        raise HTTPException(status_code=400, detail="decision.id required")
    if action not in ("trail", "adjust", "hedge", "flatten", "roll_wing"):
        raise HTTPException(status_code=400, detail="action must be trail|adjust|hedge|flatten|roll_wing")

    sym = str(decision.get("symbol") or _ACTIVE_STATE["symbol"]).upper()
    idx = config.get_index(sym)
    # UUID changes every poll — resolve OPEN by id, then fingerprint / sole mode.
    open_row = _go_find_open_row(sym, decision)
    if action == "flatten" and open_row is None:
        # Two same-mode OPENs used to stage a reverse trade without closing either.
        raise HTTPException(
            status_code=409,
            detail="No unique OPEN GO to flatten — match by decision id or fingerprint first",
        )

    if action == "trail":
        # Mark trail intent on open row if present; else journal note via skip-style event
        if open_row and open_row.get("entry_premium") is not None:
            from analytics.go_desk import evaluate_trail
            from data.journal.go_efficiency import TRAIL_ARM_PCT
            try:
                arm_pct = float(_GO_PREFS.get("trail_pct") or TRAIL_ARM_PCT)
            except (TypeError, ValueError):
                arm_pct = float(TRAIL_ARM_PCT)
            entry_abs = abs(float(open_row["entry_premium"]))
            mark_abs = abs(float(open_row.get("mark_premium") or open_row["entry_premium"]))
            trail = evaluate_trail(entry_ltp=entry_abs, mark_ltp=mark_abs, arm_pct=arm_pct)
            if trail.get("armed"):
                updated = go_eff.mark_open(
                    str(open_row.get("decision_id") or decision["id"]),
                    mark_premium=float(open_row.get("mark_premium") or open_row["entry_premium"]),
                    trail=trail,
                    arm_pct=arm_pct,
                )
                return {"status": "trail_refreshed", "open": updated, "action": action}
            arm_disp = int(round(arm_pct * 100))
            return {
                "status": "trail_pending",
                "detail": f"Not yet +{arm_disp}% — trail not armed",
                "trail": trail,
                "action": action,
            }
        return {"status": "ok", "action": action, "detail": "No open staged GO — stage first"}

    legs = build_manage_legs(decision, action, strike_step=float(idx.strike_step))
    if not legs:
        raise HTTPException(status_code=400, detail=f"No legs built for action {action}")

    # Stage as journal trade (paper) — reverse/hedge legs
    jlegs = []
    net = 0.0
    for leg in legs:
        action_l = str(leg.get("action") or "BUY").upper()
        opt = str(leg.get("opt_type") or "CE").upper()
        strike = float(leg.get("strike") or 0)
        ltp = float(leg.get("ltp") or 0)
        if action_l == "SELL":
            net += ltp
        else:
            net -= ltp
        jlegs.append({
            "action": action_l,
            "type": "C" if opt.startswith("C") else "P",
            "strike": strike,
            "ltp": ltp,
        })
    ctx = decision.get("context") or {}
    try:
        trade = journal_store.open_trade(
        symbol=sym,
        strategy_name=f"GO_{action.upper()}",
        legs=jlegs,
        entry_spot=float(ctx.get("spot") or 0),
        entry_levels={
            "spot": ctx.get("spot"),
            "call_wall": ctx.get("call_wall"),
            "put_wall": ctx.get("put_wall"),
            "flip": ctx.get("flip"),
            "magnet": ctx.get("magnet"),
        },
        entry_regime={
            "go_state": decision.get("state"),
            "mode": decision.get("mode"),
            "manage_action": action,
            "parent_decision_id": decision.get("id"),
        },
        entry_net_premium=round(net, 2),
        lot_size=int(ctx.get("lot_size") or idx.lot_size),
        notes=f"Manage {action} from GO {decision.get('id')} · confirm at broker",
        strategy_type=str(decision.get("strategy_type") or "CUSTOM"),
        go_decision={**decision, "manage_action": action, "manage_legs": legs},
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    settled = None
    if action == "flatten" and open_row:
        exit_px = float(
            open_row.get("mark_premium")
            if open_row.get("mark_premium") is not None
            else (open_row.get("entry_premium") or 0)
        )
        # Close the OPEN row by its staged decision_id (may differ from strip UUID).
        close_id = str(open_row.get("decision_id") or decision.get("id") or "")
        settled = go_eff.close_open(
            close_id,
            status="CLOSED",
            exit_premium=exit_px,
            exit_spot=open_row.get("mark_spot"),
            exit_reason="FLATTEN",
        )
        # Mirror cost-aware close onto the parent staged journal trade when present
        parent_tid = open_row.get("trade_id")
        if parent_tid:
            try:
                journal_store.close_trade(
                    parent_tid,
                    exit_net_premium=exit_px,
                    exit_reason="FLATTEN",
                )
            except Exception as exc:
                log.debug("go flatten journal close: %s", exc)
    suggested = suggest_manage_actions(decision, open_row=open_row, strike_step=float(idx.strike_step))
    return {
        "status": "staged",
        "action": action,
        "trade_id": trade.trade_id,
        "legs": legs,
        "manage_actions": suggested,
        "pnl": settled,
    }


@app.get("/api/go/writer/risk")
async def get_go_writer_risk(symbol: Optional[str] = None, window: Optional[str] = None, portfolio: bool = False):
    """Writer inventory snapshot: open shorts, margin proxy, IV−RV.

    ``portfolio=true`` aggregates NIFTY / BANKNIFTY / SENSEX (Phase 3).
    """
    from data.journal import go_efficiency as go_eff
    from analytics.go_desk import net_greeks, GoLeg

    win = window or _ACTIVE_STATE["window"]
    symbols = list(config.INDICES.keys()) if portfolio else [(symbol or _ACTIVE_STATE["symbol"]).upper()]
    books = []
    margin_sum = 0.0
    for sym in symbols:
        try:
            idx = config.get_index(sym)
            decision = (await _compose_go_decision(sym, win, "writer", 0.50)).to_dict()
            opens = [r for r in go_eff.list_open(sym) if r.get("mode") == "writer"]
            risk = decision.get("risk") or {}
            margin = float(risk.get("margin_est_inr") or 0)
            if opens:
                margin_sum += margin * max(len(opens), 1)
            else:
                margin_sum += margin
            contracts = [
                GoLeg(str(c.get("action")), str(c.get("opt_type")), float(c.get("strike")), ltp=c.get("ltp"))
                for c in (decision.get("contracts") or [])
            ]
            spot = float((decision.get("context") or {}).get("spot") or 0)
            dash = await _aload_active_dashboard(sym, win)
            iv, rv = _go_iv_rv(dash, sym)
            iv_dec = (float(iv) / 100.0) if iv is not None and float(iv) > 0 else None
            greeks = (
                net_greeks(contracts, spot=spot, lot_size=int(idx.lot_size), iv=iv_dec)
                if contracts and spot and iv_dec is not None else {}
            )
            books.append({
                "symbol": sym,
                "state": decision.get("state"),
                "score": decision.get("score"),
                "strategy_key": decision.get("strategy_key"),
                "contracts": decision.get("contracts") or [],
                "decision": decision,
                "open_writer": opens,
                "margin_est_inr": risk.get("margin_est_inr"),
                "iv": iv,
                "rv": rv,
                "iv_rv": risk.get("iv_rv"),
                "greeks": greeks,
                "spot": spot,
            })
        except Exception as exc:
            books.append({"symbol": sym, "error": str(exc)})
    primary = next((b for b in books if not b.get("error")), books[0] if books else {})
    return {
        "symbol": primary.get("symbol"),
        "portfolio": portfolio,
        "books": books,
        "decision": primary.get("decision"),

        "open_writer": primary.get("open_writer") or [],
        "margin_est_inr": primary.get("margin_est_inr"),
        "margin_open_sum_proxy": round(margin_sum, 0),
        "iv": primary.get("iv"),
        "rv": primary.get("rv"),
        "iv_rv": primary.get("iv_rv"),
        "greeks": primary.get("greeks") or {},
        "note": "Margin is SPAN proxy, not exchange SPAN",
    }


@app.get("/api/go/whatif")
async def get_go_whatif(
    symbol: Optional[str] = None,
    window: Optional[str] = None,
    mode: Optional[str] = None,
):
    """Spot-shock what-if on current GO contracts (Black-76)."""
    from analytics.go_desk import GoLeg, scenario_whatif

    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    md = (mode or _GO_PREFS.get("mode") or "structure").lower()
    decision = (await _compose_go_decision(sym, win, md, float(_GO_PREFS.get("delta_pref") or 0.50))).to_dict()
    contracts = [
        GoLeg(str(c.get("action")), str(c.get("opt_type")), float(c.get("strike")), ltp=c.get("ltp"))
        for c in (decision.get("contracts") or [])
    ]
    spot = float((decision.get("context") or {}).get("spot") or 0)
    lot = int((decision.get("context") or {}).get("lot_size") or config.get_index(sym).lot_size)
    iv, _rv = _go_iv_rv(await _aload_active_dashboard(sym, win), sym)
    iv_dec = (float(iv) / 100.0) if iv is not None and float(iv) > 0 else None
    if iv_dec is None:
        log.warning("go/whatif refuse %s: implied_vol_unavailable", sym)
        return {
            "symbol": sym,
            "mode": decision.get("mode"),
            "error": "implied_vol_unavailable",
            "message": "What-if needs live ATM IV — no default 0.14 fill.",
            "scenarios": [],
            "whatif": {"scenarios": [], "error": "implied_vol_unavailable"},
        }
    return {
        "symbol": sym,
        "mode": decision.get("mode"),
        "decision_id": decision.get("id"),
        "whatif": scenario_whatif(contracts, spot=spot, lot_size=lot, iv=iv_dec, dte_days=3.0),
        "risk": decision.get("risk") or {},
    }


@app.get("/api/go/backtest-slice")
async def get_go_backtest_slice(symbol: Optional[str] = None, limit: int = 300):
    """FIRE template slice from efficiency ledger (descriptive, point-in-time marks)."""
    from data.journal import go_efficiency as go_eff
    from analytics.go_desk import fire_template_slice

    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    summary = go_eff.summarize(sym, limit=limit)
    marked_rows = go_eff.list_marked(sym)
    slice_ = fire_template_slice(summary.get("recent") or [], marked_rows)
    return {"symbol": sym, **slice_, "process": summary.get("process") or {}}


@app.post("/api/go/prefs")
async def post_go_prefs(payload: dict = Body(...)):
    with _GO_PREFS_LOCK:
        if "mode" in payload and str(payload["mode"]).lower() in ("directional", "structure", "writer"):
            _GO_PREFS["mode"] = str(payload["mode"]).lower()
        if "delta_pref" in payload:
            try:
                _GO_PREFS["delta_pref"] = float(payload["delta_pref"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="delta_pref must be a number")
        if "trail_pct" in payload:
            try:
                _GO_PREFS["trail_pct"] = float(payload["trail_pct"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="trail_pct must be a number")
        if "fire_webhook" in payload:
            _GO_PREFS["fire_webhook"] = bool(payload["fire_webhook"])
        if "auto_stage_fire" in payload:
            _GO_PREFS["auto_stage_fire"] = bool(payload["auto_stage_fire"])
        if "webhook_url" in payload:
            url = str(payload.get("webhook_url") or "").strip()
            if url and not url.startswith("http"):
                raise HTTPException(status_code=400, detail="webhook_url must be http(s)")
            _GO_PREFS["webhook_url"] = url
        # Never echo full webhook in logs; return masked
        prefs = dict(_GO_PREFS)
    if prefs.get("webhook_url"):
        prefs["webhook_url"] = prefs["webhook_url"][:24] + "…" if len(prefs["webhook_url"]) > 24 else prefs["webhook_url"]
    return {"status": "ok", "prefs": prefs}


@app.get("/api/go/alerts")
async def get_go_alerts(symbol: Optional[str] = None, window: Optional[str] = None, refresh: bool = True):
    """Position-aware alerts for open staged GOs; optionally refresh marks from chain."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    dash = await _aload_active_dashboard(sym, win)
    refreshed = 0
    if refresh:
        try:
            refreshed = await _go_refresh_open_marks(sym, dash)
        except Exception as exc:
            log.debug("go mark refresh: %s", exc)
    alerts, open_rows = await asyncio.to_thread(
        lambda: (_go_position_alerts(sym, dash), __import__("data.journal.go_efficiency", fromlist=["list_open"]).list_open(sym))
    )
    return {
        "symbol": sym,
        "refreshed_marks": refreshed,
        "alerts": alerts,
        "open": open_rows,
    }


@app.post("/api/go/stage")
async def post_go_stage(payload: dict = Body(...)):
    """Stage a GoDecision into the paper journal (immutable snapshot)."""
    decision = payload.get("decision") or {}
    if not isinstance(decision, dict) or not decision.get("contracts"):
        raise HTTPException(status_code=400, detail="decision.contracts required")
    try:
        return _go_stage_decision(decision)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        log.warning("go STAGE failed: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/go/skip")
async def post_go_skip(payload: dict = Body(...)):
    decision = payload.get("decision") or {}
    if not isinstance(decision, dict) or not decision.get("id"):
        raise HTTPException(status_code=400, detail="decision.id required")
    if str(decision.get("state") or "").upper() != "FIRE":
        raise HTTPException(status_code=400, detail="skip is for FIRE decisions only")
    skip_id = journal_store.record_go_skip(decision)
    try:
        from data.journal import go_efficiency as go_eff
        go_eff.record_event("SKIP", decision)
    except Exception as exc:
        log.debug("go SKIP ledger: %s", exc)
    return {"status": "skipped", "skip_id": skip_id}


@app.get("/api/recommendations/history")
async def get_recommendations_history_endpoint(
    symbol: Optional[str] = None,
    tier: Optional[str] = None,
    status: Optional[str] = None,
    session_date: Optional[str] = None,
    limit: Optional[int] = 150,
):
    """Retrieve historical recommendations that reached High Conviction, Secondary, or Tactical tiers.

    Strictly read-only: does not record lifecycle events or mutate database outcomes.
    Enriches each record with peak score, score trajectory delta vs peak, current lifecycle state,
    and a serialized full_card payload for expander views.
    """
    return await asyncio.to_thread(
        _get_recommendations_history_sync, symbol, tier, status, session_date, limit
    )


def _get_recommendations_history_sync(
    symbol: Optional[str] = None,
    tier: Optional[str] = None,
    status: Optional[str] = None,
    session_date: Optional[str] = None,
    limit: Optional[int] = 150,
) -> dict:
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    acct_cap = float(_ACTIVE_STATE.get("account_capital", 500000.0))
    r_pct = float(_ACTIVE_STATE.get("risk_pct", 1.5)) / 100.0

    query_sym = None if sym in ("ALL", "ANY") else sym

    # Retrieve all records for the session/symbol first to compute stable tier counts
    all_records = get_recommendation_history(
        symbol=query_sym,
        tier=None,
        status=status,
        session_date=session_date,
        limit=500,
    )

    high_count = sum(1 for x in all_records if x.get("highest_tier") == "HIGH" or int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) > 85)
    sec_count = sum(
        1 for x in all_records
        if (x.get("highest_tier") == "MEDIUM" or (75 <= int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) <= 85))
        and not (x.get("highest_tier") == "HIGH" or int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) > 85)
    )
    tact_count = sum(
        1 for x in all_records
        if (65 <= int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) < 75 or x.get("highest_tier") == "TACTICAL")
        and not (x.get("highest_tier") in ("HIGH", "MEDIUM") or int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) >= 75)
    )

    # Filter by requested tier if specified
    if tier and tier.lower() not in ("all", ""):
        t = tier.lower()
        if t in ("high", "high_conviction"):
            raw_records = [x for x in all_records if x.get("highest_tier") == "HIGH" or int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) > 85]
        elif t in ("secondary", "medium", "fallback"):
            raw_records = [
                x for x in all_records
                if (x.get("highest_tier") == "MEDIUM" or (75 <= int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) <= 85))
                and not (x.get("highest_tier") == "HIGH" or int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) > 85)
            ]
        elif t in ("tactical", "low"):
            raw_records = [
                x for x in all_records
                if (65 <= int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) < 75 or x.get("highest_tier") == "TACTICAL")
                and not (x.get("highest_tier") in ("HIGH", "MEDIUM") or int(x.get("highest_score") or x.get("initial_score") or x.get("current_score") or 0) >= 75)
            ]
        else:
            raw_records = all_records
    else:
        raw_records = all_records

    raw_records = raw_records[:(limit or 150)]

    from analytics.trade_ideas import _rehydrate_bookmarked_trade_idea
    from app.spot_ticker import latest_quote
    from data.journal.recommendations_store import get_score_histories_batch

    batch_score_hist = get_score_histories_batch(
        [str(r.get("rec_id") or "") for r in raw_records if r.get("rec_id")],
        limit_per_rec=8,
    )

    quote_cache: dict[str, dict] = {}

    def _get_spot(s: str, init_sp: float = 0.0) -> float:
        if s not in quote_cache:
            quote_cache[s] = latest_quote(s) or {}
        sp = float(quote_cache[s].get("spot") or 0.0)
        # A 24,500 Nifty print is the display placeholder, not a live quote.
        if sp > 0 and not config.chain_spot_is_placeholder(s, sp):
            return sp
        if init_sp > 0 and not config.chain_spot_is_placeholder(s, init_sp):
            return init_sp
        return 0.0

    history = []
    active_count = 0
    target_count = 0
    sl_count = 0
    inval_count = 0

    today_str = datetime.now(IST).strftime("%Y-%m-%d")

    for r in raw_records:
        r_sym = str(r.get("symbol") or "NIFTY").upper()
        init_spot_val = float(r.get("initial_spot") or 0.0)
        spot = _get_spot(r_sym, init_spot_val)

        idx = config.get_index(r_sym)
        lot_size = getattr(idx, "lot_size", 65)

        peak_score = int(r.get("highest_score") or r.get("initial_score") or r.get("current_score") or 0)
        curr_score = int(r.get("current_score") or 0)
        fade_pts = curr_score - peak_score  # <= 0: distance below peak conviction

        if fade_pts == 0:
            score_delta_label = "⚡ At Peak"
            score_delta_color = "var(--go)"
        else:
            score_delta_label = f"▼ {abs(fade_pts)} vs Peak"
            score_delta_color = "var(--stop)"

        # Determine peak tier
        peak_tier = r.get("highest_tier")
        if not peak_tier:
            if peak_score > 85 or r.get("conviction_tier") == "HIGH":
                peak_tier = "HIGH"
            elif peak_score >= 75 or r.get("conviction_tier") == "MEDIUM":
                peak_tier = "MEDIUM"
            elif peak_score >= 65 or r.get("conviction_tier") == "LOW":
                peak_tier = "TACTICAL"
            else:
                peak_tier = "SUB_THRESHOLD"

        if peak_tier == "HIGH":
            peak_label = "High Conviction (Grade A+)"
            peak_color = "var(--go)"
        elif peak_tier == "MEDIUM":
            peak_label = "Secondary Play (Grade B+)"
            peak_color = "#eab308"
        elif peak_tier == "TACTICAL":
            peak_label = "Tactical Opportunity (Grade B)"
            peak_color = "var(--spark)"
        else:
            peak_label = "Sub-Threshold"
            peak_color = "var(--ink-mute)"

        # Current state
        st = str(r.get("status") or "ACTIVE").upper()
        if st == "ACTIVE":
            active_count += 1
            st_label = "⚡ Active"
            st_color = "var(--go)"
        elif st in ("TGT1_HIT", "TGT2_HIT", "TARGET_HIT"):
            target_count += 1
            st_label = "🎯 Target 2 Hit" if st == "TGT2_HIT" else "🎯 Target 1 Hit"
            st_color = "var(--go)"
        elif st in ("SL_HIT", "STOP_HIT"):
            sl_count += 1
            st_label = "⛔ Stop Loss Hit"
            st_color = "var(--stop)"
        elif st == "INVALIDATED":
            inval_count += 1
            st_label = "🛑 Spot Inval"
            st_color = "var(--stop)"
        elif st == "STALE":
            st_label = "⏱️ Stale"
            st_color = "var(--ink-mute)"
        else:
            st_label = st
            st_color = "var(--ink-mute)"

        # PnL resolution: Realized PnL for resolved setups, live tick MTM if active today, else None
        entry_ltp = float(r.get("initial_ltp") or 0.0)
        curr_ltp = None
        pnl_pts = None
        pnl_pct = None

        is_resolved = (st != "ACTIVE")
        if is_resolved:
            if st == "TGT1_HIT":
                curr_ltp = float(r.get("target_1") or entry_ltp)
            elif st == "TGT2_HIT":
                curr_ltp = float(r.get("target_2") or entry_ltp)
            elif st in ("SL_HIT", "STOP_HIT", "INVALIDATED"):
                curr_ltp = float(r.get("stop_loss") or entry_ltp)
            if curr_ltp is not None and entry_ltp > 0:
                pnl_pts = round(curr_ltp - entry_ltp, 1)
                pnl_pct = round(((curr_ltp - entry_ltp) / entry_ltp) * 100.0, 1)
        else:
            # Check if active today
            rec_date = (r.get("last_appeared") or r.get("triggered_at") or "")[:10]
            if rec_date == today_str:
                try:
                    from app.spot_ticker import get_option_ws_quote
                    ws_q = get_option_ws_quote(r_sym, float(r.get("strike", 0)), str(r.get("side", "CE")), max_age_s=120.0)
                    if ws_q and float(ws_q.get("ltp") or 0.0) > 0:
                        curr_ltp = float(ws_q["ltp"])
                        pnl_pts = round(curr_ltp - entry_ltp, 1)
                        pnl_pct = round(((curr_ltp - entry_ltp) / entry_ltp) * 100.0, 1) if entry_ltp > 0 else 0.0
                except Exception:
                    pass

        # Build full card payload for expander (STRICTLY READ-ONLY, NO EVENT RECORDING)
        card_dict = {}
        try:
            active_idea = _rehydrate_bookmarked_trade_idea(r, spot)
            if active_idea:
                if curr_ltp is not None and curr_ltp > 0:
                    active_idea.current_ltp = curr_ltp
                active_idea.quality_score = curr_score
                card_dict = _serialize_trade_idea(
                    active_idea,
                    spot,
                    acct_cap,
                    r_pct,
                    lot_size,
                    record_lifecycle_events=False,
                    is_historical=True,
                    preloaded_score_history=batch_score_hist.get(
                        str(r.get("rec_id") or ""), []
                    ),
                )
        except Exception as e_ser:
            log.debug("Error serializing history idea %s: %s", r.get("rec_id"), e_ser)
            card_dict = {}

        history_item = {
            "rec_id": r.get("rec_id"),
            "symbol": r_sym,
            "side": r.get("side", "CE"),
            "strike": float(r.get("strike", 0)),
            "option_symbol": r.get("option_symbol", ""),
            "play_type": r.get("play_type", ""),
            "play_badge": r.get("play_badge", ""),
            "triggered_at": r.get("triggered_at", ""),
            "last_appeared": r.get("last_appeared") or r.get("triggered_at", ""),
            "highest_tier": peak_tier,
            "highest_tier_label": peak_label,
            "highest_tier_color": peak_color,
            "highest_score": peak_score,
            "current_score": curr_score,
            "score_delta": fade_pts,
            "score_delta_label": score_delta_label,
            "score_delta_color": score_delta_color,
            "conviction_tier": r.get("conviction_tier", ""),
            "status": st,
            "status_label": st_label,
            "status_color": st_color,
            "initial_spot": float(r.get("initial_spot") or spot),
            "current_spot": spot,
            "initial_ltp": entry_ltp,
            "current_ltp": curr_ltp,
            "pnl_pts": pnl_pts,
            "pnl_pct": pnl_pct,
            "target_1": float(r.get("target_1") or 0),
            "target_2": float(r.get("target_2") or 0),
            "stop_loss": float(r.get("stop_loss") or 0),
            "spot_invalidation": float(r.get("spot_invalidation") or 0),
            "spot_invalidation_text": r.get("spot_invalidation_text", ""),
            "risk_reward_ratio": r.get("risk_reward_ratio", ""),
            "is_bookmarked": bool(r.get("is_bookmarked", False)),
            "full_card": card_dict,
        }
        history.append(history_item)

    summary = {
        "total": len(all_records),
        "high_count": high_count,
        "sec_count": sec_count,
        "tact_count": tact_count,
        "active_count": active_count,
        "target_count": target_count,
        "sl_count": sl_count,
        "inval_count": inval_count,
    }

    return {
        "symbol": sym,
        "total": len(history),
        "summary": summary,
        "history": history,
    }


@app.get("/api/recommendations/sentinel")
async def get_sentinel_recommendations_endpoint(
    symbol: Optional[str] = None,
    session: Optional[str] = "today",
    status: Optional[str] = "ALL",
    limit: Optional[int] = 100,
):
    """Retrieve Sentinel OrderFlow signal-based trade recommendations and daily success metrics."""
    from analytics.sentinel_recommendations import (
        get_sentinel_daily_metrics,
        is_auto_paper_enabled,
    )
    from data.journal import recommendations_store as rec_store

    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    query_sym = None if sym in ("ALL", "ANY") else sym
    sess_date = session or "today"

    recs = rec_store.list_sentinel_recommendations(
        symbol=query_sym,
        session_date=sess_date,
        status=status or "ALL",
        limit=limit or 100,
    )
    metrics = get_sentinel_daily_metrics(symbol=query_sym, session_date=sess_date)

    return {
        "symbol": sym,
        "session": sess_date,
        "status_filter": status,
        "auto_paper": is_auto_paper_enabled(),
        "metrics": metrics,
        "evidence": _recommendation_evidence_safe().get("sentinel", {}),
        "recommendations": recs,
    }


@app.post("/api/recommendations/sentinel/auto-paper")
async def set_sentinel_auto_paper(payload: dict = Body(...)):
    """Toggle automatic paper-trade open on new Sentinel recommendations (default on)."""
    from analytics.sentinel_recommendations import set_auto_paper_enabled, is_auto_paper_enabled

    enabled = bool(payload.get("enabled", False))
    set_auto_paper_enabled(enabled)
    return {"ok": True, "auto_paper": is_auto_paper_enabled()}


@app.post("/api/recommendations/sentinel/{rec_id}/confirm-paper")
async def confirm_sentinel_paper_trade(rec_id: str):
    """Explicit user confirm: open a paper trade for an ACTIVE Sentinel recommendation."""
    from analytics.sentinel_recommendations import confirm_paper_trade

    rec = confirm_paper_trade(rec_id)
    if rec is None:
        return JSONResponse({"ok": False, "error": "recommendation not found or not confirmable"}, status_code=404)
    return {"ok": True, "recommendation": rec}


@app.get("/api/recommendations/alerts")
async def recommendation_alerts():
    """Unacknowledged pin lifecycle events: target, stop, or invalidation."""
    rows = get_unacknowledged_alerts(only_bookmarked=True)
    alerts = []
    for row in rows:
        alerts.append({
            "event_id": row.get("event_id"),
            "event_type": row.get("event_type") or "ALERT",
            "message": row.get("message") or "",
            "event_ts": row.get("event_ts") or "",
            "rec_id": row.get("rec_id") or "",
        })
    return {"alerts": alerts}


@app.post("/api/recommendations/alerts/ack")
async def acknowledge_recommendation_alerts(payload: dict = Body(...)):
    ids = payload.get("event_ids") or []
    acknowledge_alerts([int(i) for i in ids if i is not None])
    return {"status": "ok", "acknowledged": len(ids)}


@app.post("/api/recommendations/bookmark")
async def toggle_rec_bookmark(payload: dict = Body(...)):
    """Toggle card bookmark/pin status."""
    rec_id = payload.get("rec_id")
    if not rec_id:
        raise HTTPException(status_code=400, detail="Missing rec_id")
    is_now_bm = toggle_bookmark(rec_id)
    return {"status": "ok", "rec_id": rec_id, "is_bookmarked": is_now_bm}


@app.post("/api/recommendations/execute")
async def execute_trade(payload: dict = Body(...)):
    """1-Click paper trade execution into SQLite ledger."""
    rec_id = payload.get("rec_id")
    sym = payload.get("symbol", "NIFTY").upper()
    lots = int(payload.get("lots", 1))
    idx = config.get_index(sym)

    total_qty = idx.lot_size * lots
    if payload.get("ltp") is None or payload.get("strike") is None:
        return JSONResponse(
            {"status": "error", "message": "ltp and strike are required — no default 100/24500 fill"},
            status_code=400,
        )
    entry_ltp = float(payload["ltp"])
    strike = float(payload["strike"])
    if entry_ltp <= 0 or strike <= 0:
        return JSONResponse(
            {"status": "error", "message": "ltp and strike must be positive live values"},
            status_code=400,
        )
    side = payload.get("side", "CE")
    strat_name = payload.get("strategy_name", f"{sym} {strike} {side}")

    expiry = payload.get("expiry")
    if not expiry:
        # Calendar next expiry is authentic; a hardcoded 2026-10-15 is not.
        today_ist = _get_ist_now().date()
        exch = getattr(idx, "exchange", "NSE")
        exp_date = (
            next_weekly_expiry(today_ist, exch)
            if getattr(idx, "has_weekly", True)
            else next_monthly_expiry(today_ist, exch)
        )
        expiry = exp_date.isoformat()
        log.warning("paper execute: expiry omitted — using calendar %s for %s", expiry, sym)
    entry_spot = payload.get("spot")
    if entry_spot is None:
        from app.spot_ticker import latest_quote as _lq
        q_spot = float((_lq(sym) or {}).get("spot") or 0)
        if q_spot <= 0:
            return JSONResponse(
                {"status": "error", "message": "spot is required — no live quote and no strike-as-spot fill"},
                status_code=400,
            )
        entry_spot = q_spot
        log.warning("paper execute: spot omitted — using live quote %.2f for %s", q_spot, sym)
    leg = {
        "action": "BUY",
        "type": side,
        "strike": strike,
        "ltp": entry_ltp,
        "expiry": str(expiry),
    }

    try:
        trade = journal_store.open_trade(
        symbol=sym,
        strategy_name=strat_name,
        legs=[leg],
        entry_spot=float(entry_spot),
        entry_levels={"symbol": sym, "spot": float(entry_spot)},
        entry_regime={"symbol": sym, "regime": payload.get("regime", "NEUTRAL")},
        entry_net_premium=-entry_ltp,
        lot_size=total_qty,
        notes=payload.get("notes", "1-Click Web Recommendation Sizer Execution"),
        exit_by="Day before 15:15 IST",
        )
    except ValueError as exc:
        return JSONResponse({"status": "error", "message": str(exc)}, status_code=400)

    return {
        "status": "success",
        "trade_id": trade.trade_id,
        "message": f"Paper trade executed: {strat_name} ({lots} Lots · {total_qty} Qty)",
    }


def _calc_ema_series(candles: list[dict], period: int) -> list[dict]:
    if not candles:
        return []
    k = 2.0 / (period + 1.0)
    ema = candles[0]["close"]
    res = []
    for c in candles:
        ema = c["close"] * k + ema * (1.0 - k)
        res.append({"time": c["time"], "value": round(ema, 2)})
    return res


def _to_ist_chart_timestamp(dt_val) -> int:
    """Convert any datetime or ISO string to an IST-shifted UTC epoch integer for Lightweight Charts.
    Lightweight Charts formats time axis tick labels strictly in UTC.
    By shifting the UTC timestamp by +19,800s (IST offset: 5h 30m), the UTC renderer outputs exact Indian Market Hours: 09:15 to 15:30 IST.
    """
    IST_OFFSET = 19800
    if dt_val is None:
        return int(time.time()) + IST_OFFSET
    if isinstance(dt_val, str):
        try:
            dt_val = datetime.fromisoformat(dt_val)
        except Exception:
            return int(time.time()) + IST_OFFSET
    if hasattr(dt_val, "tzinfo") and dt_val.tzinfo is not None:
        return int(dt_val.timestamp()) + IST_OFFSET
    elif hasattr(dt_val, "timestamp"):
        return int(dt_val.replace(tzinfo=timezone.utc).timestamp())
    return int(time.time()) + IST_OFFSET


def _build_sentinel_tape(sym: str, tf: str, dash) -> dict:
    """SQLite and bar math for the tape. Runs off the event loop."""
    if dash is not None:
        _ensure_dash_dex(dash)
    sot = _spot_sot_pack(dash, sym) if dash is not None else {"spot": 0.0, "chain_spot": 0.0, "spot_source": None}
    spot = float(sot["spot"] or 0)
    cw = float(getattr(getattr(dash, "levels", None), "call_wall", 0) or 0)
    pw = float(getattr(getattr(dash, "levels", None), "put_wall", 0) or 0)

    inst_id = f"{sym}-FUT"
    is_live = config.is_market_open()
    raw_bars = list_recent_bars(inst_id, timeframe=tf, limit=250, session_only=is_live, _auto_populate=False)
    if not raw_bars:
        # Demo seed writes the ledger — EXTERNAL serve must stay read-only (A5).
        try:
            from sentinel.storage.db import sentinel_writes_allowed

            if sentinel_writes_allowed():
                seed_sentinel_demo_if_needed(inst_id, spot=spot, call_wall=cw, put_wall=pw)
                raw_bars = list_recent_bars(
                    inst_id, timeframe=tf, limit=250, session_only=is_live, _auto_populate=False
                )
        except Exception:
            pass
    sigs = list_recent_signals(inst_id, limit=40)

    # 10-Day Historical Closing CVD & Volume Breakdown
    daily_recs = ensure_historical_daily_cvd(inst_id, symbol=sym, days=10)
    if daily_recs:
        total_net_cvd = sum(r["closing_cvd"] for r in daily_recs)
        tot_buy_vol = sum(r["buy_volume"] for r in daily_recs)
        tot_sell_vol = sum(r["sell_volume"] for r in daily_recs)
        all_vol = tot_buy_vol + tot_sell_vol
        buy_pct = (tot_buy_vol / all_vol * 100.0) if all_vol > 0 else None
        peak_buy = max(daily_recs, key=lambda x: x["buy_volume"])
        peak_sell = max(daily_recs, key=lambda x: x["sell_volume"])
    else:
        total_net_cvd = tot_buy_vol = tot_sell_vol = buy_pct = None
        peak_buy = {"trade_date": "", "buy_volume": None}
        peak_sell = {"trade_date": "", "sell_volume": None}

    daily_suite_items = []
    for r in daily_recs:
        try:
            d_label = datetime.strptime(r["trade_date"], "%Y-%m-%d").strftime("%d-%b")
        except Exception:
            d_label = str(r["trade_date"])
        b_vol = r["buy_volume"]
        s_vol = r["sell_volume"]
        t_vol = r["total_volume"] if r["total_volume"] else (b_vol + s_vol)
        cvd = r["closing_cvd"]
        daily_suite_items.append({
            "trade_date": r["trade_date"],
            "date": d_label,
            "closing_cvd": cvd,
            "buyer_vol": b_vol,
            "seller_vol": s_vol,
            "total_vol": t_vol,
            "closing_price": r.get("closing_price"),
            "delta_pct": round(((b_vol - s_vol) / t_vol) * 100.0, 1) if t_vol else None,
            "color": "var(--go)" if cvd >= 0 else "var(--stop)",
        })

    # Genuine Candlestick + CVD chart data formatted in exact IST
    def _band(val):
        try:
            n = float(val)
        except (TypeError, ValueError):
            return None
        if n != n or n <= 0:
            return None
        return round(n, 1)

    def _is_indian_session_bar(bar_obj) -> bool:
        st_dt = getattr(bar_obj, "start_ts", None)
        if st_dt is None:
            return False
        ts_ist = _to_ist_chart_timestamp(st_dt)
        dt_ist = datetime.fromtimestamp(ts_ist, tz=timezone.utc)
        mins = dt_ist.hour * 60 + dt_ist.minute
        return 9 * 60 <= mins <= 15 * 60 + 40

    raw_bars = [b for b in raw_bars if _is_indian_session_bar(b)]

    bars = []
    for b in raw_bars:
        if getattr(b, "start_ts", None) is None:
            continue
        ts = _to_ist_chart_timestamp(b.start_ts)
        bars.append({
            "time": ts,
            "open": round(float(b.open), 1),
            "high": round(float(b.high), 1),
            "low": round(float(b.low), 1),
            "close": round(float(b.close), 1),
            "volume": int(getattr(b, "volume_units", 0) or 0),
            "delta": round(float(getattr(b, "delta", 0.0) or 0.0), 1),
            "cvd": round(float(getattr(b, "cvd", 0.0) or 0.0), 0),
            "vwap": _band(getattr(b, "vwap", None)),
            "up1": _band(getattr(b, "vwap_sigma_1", None)),
            "dn1": _band(getattr(b, "vwap_lower_1", None)),
            "up2": _band(getattr(b, "vwap_sigma_2", None)),
            "dn2": _band(getattr(b, "vwap_lower_2", None)),
        })

    # Calculate EMA 9 and 21 series
    ema9 = _calc_ema_series(bars, 9)
    ema21 = _calc_ema_series(bars, 21)

    # OrderFlow Signals list with live 5m-close invalidation & target evaluation
    try:
        outcome_by_id = {o.event_id: o for o in list_recent_outcomes(inst_id, limit=100)}
    except Exception:
        outcome_by_id = {}

    signal_feed = []
    for s in sigs:
        outcome = outcome_by_id.get(s.event_id)
        if outcome is None and raw_bars:
            sub_bars = [b for b in raw_bars if b.start_ts > s.bar_start_ts]
            if sub_bars:
                try:
                    from sentinel.engine.outcomes import evaluate_signal_outcomes
                    from sentinel.storage.db import sentinel_writes_allowed

                    outcome = evaluate_signal_outcomes(s, sub_bars, call_wall=cw, put_wall=pw)
                    # Paint live MFE/MAE; persist only when this process owns the ledger.
                    if sentinel_writes_allowed():
                        save_outcome(outcome)
                    outcome_by_id[s.event_id] = outcome
                except Exception:
                    pass

        st = "ACTIVE"
        if outcome is not None:
            if outcome.target_hit:
                st = "TARGET_HIT"
            elif outcome.stopped_out:
                st = "INVALIDATED"
            out_dict = {
                "mfe": round(float(outcome.mfe_pts or 0), 1),
                "mae": round(float(outcome.mae_pts or 0), 1),
                "target_hit": bool(outcome.target_hit),
                "stopped_out": bool(outcome.stopped_out),
                "status": st,
            }
        else:
            out_dict = None

        signal_feed.append({
            "type": s.type,
            "category": s.category,
            "bias": getattr(s, "bias", "") or ("LONG" if s.category == "BULLISH" else ("SHORT" if s.category == "BEARISH" else "NEUTRAL")),
            "score": s.score,
            "status": st,
            "rvol_tod": s.rvol_tod,
            "delta": s.delta,
            "event_id": getattr(s, "event_id", ""),
            "invalidation_level": s.invalidation_level,
            "entry_price": getattr(s, "entry_price", 0.0),
            "target_1_pts": getattr(s, "target_1_pts", 0.0),
            "actionable_play": getattr(s, "actionable_play", ""),
            "insight_text": s.insight_text,
            "time": _fmt_bar_stamp(s.bar_start_ts) or str(s.bar_start_ts),
            "ts": s.bar_start_ts.timestamp() if hasattr(s.bar_start_ts, "timestamp") else None,
            "outcome": out_dict,
        })

    # Authentic Block Tape derived from session volume and delta spikes
    tape = []
    high_vol_bars = sorted(
        [b for b in raw_bars if int(getattr(b, "volume_units", 0) or 0) > 0],
        key=lambda x: int(getattr(x, "volume_units", 0) or 0),
        reverse=True,
    )[:6]
    for b in high_vol_bars:
        vol = int(getattr(b, "volume_units", 0) or 0)
        delta = float(getattr(b, "delta", 0.0) or 0.0)
        tape.append({
            "time": _fmt_bar_stamp(b.start_ts),
            "price": round(float(b.close), 1),
            "volume": vol,
            "delta": round(delta, 1),
            "tag": "HIGH VOLUME",
        })

    session_bars = [b for b in raw_bars if int(getattr(b, "volume_units", 0) or 0) > 0]
    session_net = session_ratio = None
    session_regime = None
    if session_bars:
        session_net = float(session_bars[-1].cvd or 0.0)
        buy_est = sum(float(getattr(b, "buy_vol_est", 0.0) or 0.0) for b in session_bars)
        sell_est = sum(float(getattr(b, "sell_vol_est", 0.0) or 0.0) for b in session_bars)
        if buy_est <= 0 and sell_est <= 0:
            for b in session_bars:
                vol = float(getattr(b, "volume_units", 0) or 0)
                delta = float(getattr(b, "delta", 0.0) or 0.0)
                buy_est += (vol + delta) / 2.0
                sell_est += (vol - delta) / 2.0
        if buy_est + sell_est > 0:
            session_ratio = buy_est / (buy_est + sell_est) * 100.0
        if session_net > 0:
            session_regime = "BUYER_DOMINATED"
        elif session_net < 0:
            session_regime = "SELLER_DOMINATED"
        else:
            session_regime = "BALANCED"

    latest_sig = sigs[0] if sigs else None
    rvol_val = getattr(latest_sig, "rvol_tod", None) if latest_sig else None
    delta_val = float(session_bars[-1].delta or 0.0) if session_bars else None
    fresh_absorption = None
    if session_bars and sigs:
        last_ts = session_bars[-1].start_ts
        for s in sigs:
            if getattr(s, "type", "") not in ("ABSORPTION_BULL", "ABSORPTION_BEAR"):
                continue
            try:
                age = abs((last_ts - s.bar_start_ts).total_seconds())
            except Exception:
                continue
            if age <= 15 * 60:
                fresh_absorption = s.type
                break

    if fresh_absorption:
        regime_label = fresh_absorption
        regime_color = "var(--go)" if fresh_absorption.endswith("BULL") else "var(--stop)"
    elif rvol_val is not None and rvol_val >= 2.0:
        regime_label = "VOLUME CLIMAX"
        regime_color = "var(--warn)"
    elif delta_val is not None and abs(delta_val) > 5000:
        regime_label = "HEAVY AGGRESSION"
        regime_color = "var(--go)" if delta_val > 0 else "var(--stop)"
    elif session_bars:
        regime_label = "BALANCED AUCTION"
        regime_color = "var(--spark)"
    else:
        regime_label = None
        regime_color = "var(--ink-mute)"

    return _attach_spot_sot({
        "symbol": sym,
        "timeframe": tf,
        "call_wall": cw,
        "put_wall": pw,
        "gamma_flip": _extract_active_gamma_flip(dash, sym),
        "dex_flip": _extract_active_dex_flip(dash),
        "magnet": float(getattr(getattr(dash, "levels", None), "magnet", 0.0) or 0) or None,
        "kpis": {
            "cvd_regime": session_regime,
            "net_cvd": None if session_net is None else f"{session_net:+,.0f}",
            "buyer_ratio": None if session_ratio is None else f"{session_ratio:.1f}%",
            "delta_note": "Tick-rule estimate" if session_bars else None,
            "institutional_blocks": len(tape) if tape else None,
            "absorption_status": regime_label,
            "regime_color": regime_color,
        },
        "summary_kpis": {
            "total_net_cvd": total_net_cvd,
            "tot_buy_vol": tot_buy_vol,
            "tot_sell_vol": tot_sell_vol,
            "buy_pct": None if buy_pct is None else round(buy_pct, 1),
            "peak_buy_day": (peak_buy.get("trade_date") or "")[-5:],
            "peak_buy_vol": peak_buy.get("buy_volume", 0),
            "peak_sell_day": (peak_sell.get("trade_date") or "")[-5:],
            "peak_sell_vol": peak_sell.get("sell_volume", 0),
        },
        "bars": bars,
        "candles": bars,
        "cvd": [{"time": b["time"], "value": b["cvd"]} for b in bars],
        "ema9": ema9,
        "ema21": ema21,
        "daily_suite": daily_suite_items,
        "signals": signal_feed,
        "block_tape": tape,
    }, dash, sym)


@app.get("/api/sentinel-tape")
@app.get("/api/sentinel/tape")
async def get_sentinel_tape(
    symbol: Optional[str] = None,
    timeframe: Optional[str] = "1m",
    window: Optional[str] = None,
):
    """Sentinel tape. The dashboard read stays on the loop. Bar math runs on a worker thread."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    dash = await _aload_active_dashboard(sym, win)
    return await asyncio.to_thread(_build_sentinel_tape, sym, timeframe or "1m", dash)


@app.get("/api/sentinel/signals")
@app.get("/api/sentinel-signals")
async def get_sentinel_signals(symbol: Optional[str] = None, limit: int = 25):
    """Lightweight endpoint returning recent OrderFlow Sentinel signals for real-time alerting."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    inst_id = f"{sym}-FUT"

    def _fetch():
        sigs = list_recent_signals(inst_id, limit=limit)
        return [
            {
                "event_id": getattr(s, "event_id", "") or f"{s.type}_{s.bar_start_ts}",
                "type": s.type,
                "category": s.category,
                "bias": getattr(s, "bias", "") or ("LONG" if s.category == "BULLISH" else ("SHORT" if s.category == "BEARISH" else "NEUTRAL")),
                "score": s.score,
                "status": getattr(s, "status", "ACTIVE"),
                "rvol_tod": s.rvol_tod,
                "delta": s.delta,
                "invalidation_level": s.invalidation_level,
                "entry_price": getattr(s, "entry_price", 0.0) or 0.0,
                "target_1_pts": getattr(s, "target_1_pts", 0.0) or 0.0,
                "insight_text": s.insight_text,
                "time": _fmt_bar_stamp(s.bar_start_ts) or str(s.bar_start_ts),
                "ts": s.bar_start_ts.timestamp() if hasattr(s.bar_start_ts, "timestamp") else None,
            }
            for s in sigs
        ]

    signals = await asyncio.to_thread(_fetch)
    return {"symbol": sym, "signals": signals}


@app.post("/api/sentinel-tape/reseed")
async def reseed_sentinel_tape(payload: dict = Body(...)):
    """Refresh the sentinel tape from the live broker feed or the last EOD snapshot.

    Actions: 'sync_live' (default) and 'load_eod'. Any other action is ignored.
    This server does not write synthetic bars.
    """
    sym = payload.get("symbol", "NIFTY").upper()
    action = str(payload.get("action") or "sync_live")

    if action not in ("sync_live", "load_eod"):
        return {
            "status": "ignored",
            "message": "This server loads the live feed or the last EOD snapshot.",
        }

    from sentinel.storage.db import sentinel_writes_allowed
    if not sentinel_writes_allowed():
        return {
            "status": "refused",
            "message": "Ingest owns the sentinel tape. This process is read-only.",
        }

    inst_id = f"{sym}-FUT"
    dash = await _aload_active_dashboard(sym)
    lv = getattr(dash, "levels", None)
    cw = float(getattr(lv, "call_wall", 0.0) or 0.0) or None
    pw = float(getattr(lv, "put_wall", 0.0) or 0.0) or None
    flip = float(getattr(lv, "flip", 0.0) or 0.0) or None
    magnet = float(getattr(lv, "magnet", 0.0) or 0.0) or None
    try:
        from sentinel.feed.live import update_sentinel_gex_levels
        update_sentinel_gex_levels(sym, call_wall=cw, put_wall=pw, flip=flip, magnet=magnet)
    except Exception:
        log.debug("reseed GEX push failed for %s", sym, exc_info=True)

    if action == "sync_live":
        try:
            from sentinel.feed.live import sync_live_sentinel_if_needed
            synced = await asyncio.to_thread(
                sync_live_sentinel_if_needed, inst_id,
                symbol=sym, call_wall=cw, put_wall=pw, flip=flip, magnet=magnet, force=True,
            )
            if synced:
                return {"status": "ok", "message": f"Synced live broker feed for {sym}"}
            from sentinel.feed.history import ensure_sentinel_session_data
            ok = await asyncio.to_thread(
                ensure_sentinel_session_data, inst_id,
                symbol=sym, call_wall=cw, put_wall=pw, force=True,
            )
            msg = f"Loaded EOD snapshot for {sym} (live feed unavailable)" if ok else f"No live or EOD data available for {sym}"
            return {"status": "ok" if ok else "offline", "message": msg}
        except Exception as exc:
            log.warning("sync_live action failed for %s: %s", sym, exc)
            return {"status": "error", "message": f"Live sync error: {exc}"}

    try:
        from sentinel.feed.history import ensure_sentinel_session_data
        ok = await asyncio.to_thread(
            ensure_sentinel_session_data, inst_id,
            symbol=sym, call_wall=cw, put_wall=pw, force=True,
        )
        msg = f"Loaded verified EOD snapshot for {sym}" if ok else f"No EOD snapshot available for {sym}"
        return {"status": "ok" if ok else "offline", "message": msg}
    except Exception as exc:
        log.warning("load_eod action failed for %s: %s", sym, exc)
        return {"status": "error", "message": f"EOD load error: {exc}"}



@app.get("/api/signal-efficiency")
async def get_signal_efficiency(
    symbol: Optional[str] = None,
    period_type: str = "daily",
    scope: str = "symbol",
):
    """Signal Efficiency Tab: Full analytical view based on aggregation period (daily / weekly) and scope."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    ptype = "weekly" if period_type.lower() == "weekly" else "daily"
    inst_filter = f"{sym}-FUT" if scope == "symbol" else "ALL"

    try:
        from sentinel.engine.efficiency import compute_signal_efficiency, calculate_model_calibration_and_expectancy
        eff_report = compute_signal_efficiency(instrument_id=inst_filter, period_type=ptype, limit_periods=30)
    except Exception as e:
        log.warning("compute_signal_efficiency failed: %s", e)
        eff_report = None

    if eff_report and eff_report.total_signals > 0:
        win = _ACTIVE_STATE["window"]
        dash = await _aload_active_dashboard(sym, win)
        sot = _spot_sot_pack(dash, sym)
        spot = float(sot["spot"] or 0.0)
        atm_iv = _extract_active_atm_iv(dash)
        dte_raw = getattr(dash, "dte_now", None) if dash is not None else None
        try:
            dte = float(dte_raw) if dte_raw is not None else _extract_active_dte(dash)
        except (TypeError, ValueError):
            dte = None
        try:
            if spot <= 0 or atm_iv is None or dte is None:
                raise ValueError("missing spot, ATM IV, or DTE")
            calib = calculate_model_calibration_and_expectancy(eff_report, spot=spot, atm_iv=atm_iv, dte_days=dte)
        except Exception:
            calib = {
                "empirical_hit_rate": eff_report.overall_hit_rate,
                "theoretical_p_touch": None,
                "calibration_alpha": None,
                "atm_strike": None,
                "atm_call_entry": None,
                "by_type_calibration": [],
                "by_alignment_calibration": [],
                "options_expectancy_curve": {},
            }

        timeline = [
            {
                "period": p.period,
                "total_signals": p.total_signals,
                "target_hits": p.target_hits,
                "hit_rate_pct": p.hit_rate_pct,
                "stop_rate_pct": p.stop_rate_pct,
                "avg_mfe_pts": p.avg_mfe_pts,
                "avg_mae_pts": p.avg_mae_pts,
                "edge_ratio": p.edge_ratio,
                "avg_ret_5m": getattr(p, "avg_ret_5m", 0.0),
                "avg_ret_15m": getattr(p, "avg_ret_15m", 0.0),
            }
            for p in eff_report.timeline
        ]
        by_type = [
            {
                "label": b.label,
                "total_signals": b.total_signals,
                "hit_rate_pct": b.hit_rate_pct,
                "avg_mfe_pts": b.avg_mfe_pts,
                "avg_mae_pts": b.avg_mae_pts,
                "edge_ratio": b.edge_ratio,
            }
            for b in eff_report.by_type
        ]
        by_alignment = [
            {
                "label": b.label,
                "total_signals": b.total_signals,
                "hit_rate_pct": b.hit_rate_pct,
                "avg_mfe_pts": b.avg_mfe_pts,
                "avg_mae_pts": b.avg_mae_pts,
                "edge_ratio": b.edge_ratio,
            }
            for b in eff_report.by_alignment
        ]
        expectancy_curve = [
            {"horizon": k, "expected_return": v}
            for k, v in eff_report.expectancy_curve.items()
        ]

        return {
            "symbol": sym,
            "period_type": ptype,
            "scope": scope,
            "kpis": {
                "total_signals": eff_report.total_signals,
                "hit_rate": f"{eff_report.overall_hit_rate:.1f}%",
                "stop_rate": f"{eff_report.overall_stop_rate:.1f}%",
                "avg_excursions": f"+{eff_report.overall_avg_mfe:.1f} / -{eff_report.overall_avg_mae:.1f}",
                "edge_ratio": f"{eff_report.overall_edge_ratio:.2f}×",
            },
            "timeline": timeline,
            "by_type": by_type,
            "by_alignment": by_alignment,
            "expectancy_curve": expectancy_curve,
            "calibration": calib,
        }
    else:
        # Authentic empty baseline when no historical signals are recorded in database
        return {
            "symbol": sym,
            "period_type": ptype,
            "scope": scope,
            "kpis": {
                "total_signals": 0,
                "hit_rate": "0.0%",
                "stop_rate": "0.0%",
                "avg_excursions": "+0.0 / -0.0",
                "edge_ratio": "0.00×",
            },
            "timeline": [],
            "by_type": [],
            "by_alignment": [],
            "expectancy_curve": [],
            "calibration": {
                "empirical_hit_rate": 0.0,
                "theoretical_p_touch": None,
                "calibration_alpha": None,
                "atm_strike": None,
                "atm_call_entry": None,
                "by_type_calibration": [],
                "by_alignment_calibration": [],
            },
        }


# 15-Dec: /api/market-intel logged 1537 slow responses. Same poll stampede as
# commentary — TTL + single-flight; do not invent intel content.
_MARKET_INTEL_TTL_S = 4.0
_MARKET_INTEL_CACHE: Dict[tuple, tuple] = {}  # (sym, win) -> (stored_at, payload)
_MARKET_INTEL_LOCK = threading.Lock()
_MARKET_INTEL_INFLIGHT: Dict[tuple, threading.Event] = {}


def _market_intel_cached(sym: str, win: str) -> Optional[dict]:
    key = (sym, win)
    with _MARKET_INTEL_LOCK:
        hit = _MARKET_INTEL_CACHE.get(key)
        if hit and (time.time() - hit[0]) < _MARKET_INTEL_TTL_S:
            return dict(hit[1])
    return None


def _reset_market_intel_cache() -> None:
    with _MARKET_INTEL_LOCK:
        _MARKET_INTEL_CACHE.clear()
        _MARKET_INTEL_INFLIGHT.clear()


@app.get("/api/market-intel")
async def get_market_intel(symbol: Optional[str] = None, window: Optional[str] = None):
    """Market Intelligence Tab: Macro verdict, Pre-Open Digest, sectors, heavyweights, news."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    key = (sym, win)
    cached = _market_intel_cached(sym, win)
    if cached is not None:
        return cached
    leader = False
    waiter: Optional[threading.Event] = None
    with _MARKET_INTEL_LOCK:
        waiter = _MARKET_INTEL_INFLIGHT.get(key)
        if waiter is None:
            waiter = threading.Event()
            _MARKET_INTEL_INFLIGHT[key] = waiter
            leader = True
    if not leader:
        await asyncio.to_thread(waiter.wait, 8.0)
        cached = _market_intel_cached(sym, win)
        if cached is not None:
            return cached
    try:
        dash = await _aload_active_dashboard(sym, win)
        payload = await asyncio.to_thread(_build_market_intel_sync, sym, dash)
        if isinstance(payload, dict) and not payload.get("error"):
            with _MARKET_INTEL_LOCK:
                _MARKET_INTEL_CACHE[key] = (time.time(), dict(payload))
                if len(_MARKET_INTEL_CACHE) > 24:
                    now = time.time()
                    for old in [k for k, v in _MARKET_INTEL_CACHE.items()
                                if (now - v[0]) >= _MARKET_INTEL_TTL_S]:
                        _MARKET_INTEL_CACHE.pop(old, None)
        return payload
    finally:
        if leader and waiter is not None:
            with _MARKET_INTEL_LOCK:
                if _MARKET_INTEL_INFLIGHT.get(key) is waiter:
                    _MARKET_INTEL_INFLIGHT.pop(key, None)
            waiter.set()


def _build_market_intel_sync(sym: str, dash: Optional[DashboardData]) -> dict:
    try:
        from data.sectors import fetch_sector_snap
        from data.heavyweights import fetch_heavyweight_snap, filter_heavyweight_news
        from data.news import fetch_news
        from data.pre_post_market import get_current_session_phase
        from analytics.market_intelligence import compute_market_intelligence
        from analytics.pre_open_digest import enrich_headlines_with_tags, resolve_pre_open_digest

        sec_snap = fetch_sector_snap()
        hw_snap = fetch_heavyweight_snap()
        news_snap = fetch_news()
        if news_snap and isinstance(news_snap, dict):
            news_snap = dict(news_snap)
            news_snap["headlines"] = enrich_headlines_with_tags(news_snap.get("headlines") or [])

        # Spot % change: one lane end-to-end. Live → quote spot vs quote prev_close.
        # Off-market → sealed day_ohlc (or book spot vs day_ohlc prev_close).
        sot = _spot_sot_pack(dash, sym)
        spot = float(sot["spot"] or 0)
        spot_chg = 0.0
        ref_px = 0.0
        try:
            from app.spot_ticker import latest_quote
            q = latest_quote(sym) or {}
        except Exception:
            q = {}
        if config.is_market_open() and float(q.get("spot") or 0) > 0:
            spot = float(q["spot"])
            try:
                ref_px = float(q.get("prev_close") or 0.0)
            except (TypeError, ValueError):
                ref_px = 0.0
            sot["spot"] = spot
            sot["spot_source"] = "quote"
        else:
            if dash and isinstance(getattr(dash, "day_ohlc", None), dict):
                try:
                    ref_px = float(dash.day_ohlc.get("prev_close") or 0.0)
                except (TypeError, ValueError):
                    ref_px = 0.0
            if ref_px <= 0:
                try:
                    ref_px = float(q.get("prev_close") or 0.0)
                except (TypeError, ValueError):
                    ref_px = 0.0
        if spot > 0 and ref_px > 0:
            spot_chg = round(((spot - ref_px) / ref_px) * 100.0, 2)

        intel = compute_market_intelligence(sec_snap, news_snap, spot_chg_pct=spot_chg)
        sec = intel.sector
        news = intel.news

        phase_code, _, _ = get_current_session_phase()
        pre_open_digest = resolve_pre_open_digest(
            news_snap, sec_snap, session_phase=phase_code,
        )

        # Risk chip
        risk_chip_cls = "stop" if news.catalyst_risk_level == "HIGH_SHOCK" else ("warn" if news.catalyst_risk_level == "MODERATE" else "go")
        risk_label = "⚠️ EXOGENOUS SHOCK" if news.catalyst_risk_level == "HIGH_SHOCK" else ("⚡ MODERATE CATALYSTS" if news.catalyst_risk_level == "MODERATE" else "🟢 LOW EXOGENOUS RISK")

        all_sectors = [
            {
                "label": s.label,
                "pct": s.pct,
                "last": s.last,
                "weight": s.weight,
                "group": s.group,
            }
            for s in sec.all_sectors
        ]
        broad_indices = [
            {
                "label": b.label,
                "pct": b.pct,
                "last": b.last,
                "group": b.group,
            }
            for b in sec.broad_indices
        ]

        headlines = [
            {
                "title": h.title,
                "url": h.url,
                "pub_time_ist": h.pub_time_ist,
                "age_min": h.age_min,
                "impact": h.impact,
                "category": h.category,
                "sentiment": h.sentiment,
                "is_fresh": h.is_fresh,
                "related_sectors": list(h.related_sectors or []),
                "related_stocks": list(h.related_stocks or []),
            }
            for h in news.headlines
        ]

        categories = ["ALL"] + sorted(list({h.category for h in news.headlines if h.category}))

        hw_rows = []
        hw_source = None
        hw_weights_as_of = None
        if hw_snap and isinstance(hw_snap, dict):
            hw_rows = list(hw_snap.get("rows") or [])
            hw_source = str(hw_snap.get("source") or "").upper() or None
            hw_weights_as_of = hw_snap.get("weights_as_of")
        company_news = filter_heavyweight_news(headlines)

        breadth_color = "var(--go)" if sec.breadth_pct >= 60 else ("var(--stop)" if sec.breadth_pct <= 40 else "var(--ink-mute)")
        contrib_color = "var(--go)" if sec.weighted_contribution > 0 else ("var(--stop)" if sec.weighted_contribution < 0 else "var(--ink-mute)")
        sent_color = "var(--go)" if news.sentiment_label == "BULLISH" else ("var(--stop)" if news.sentiment_label == "BEARISH" else "var(--ink-mute)")
        align_color = "var(--go)" if "BULLISH" in intel.alignment else ("var(--stop)" if "BEARISH" in intel.alignment else "var(--warn)")

        payload = {
            "symbol": sym,
            "session_phase": phase_code,
            "macro_verdict": intel.macro_verdict,
            "executive_narrative": intel.executive_narrative,
            "risk_label": risk_label,
            "risk_chip_cls": risk_chip_cls,
            "catalyst_risk_level": news.catalyst_risk_level,
            "alignment": intel.alignment,
            "actionable_points": intel.actionable_points,
            "pre_open_digest": pre_open_digest,
            "kpis": {
                "sector_breadth": {
                    "ratio_str": sec.breadth_ratio_str,
                    "sub": f"{sec.breadth_pct:.0f}% Green ({sec.breadth_state.replace('_', ' ').title()})",
                    "color": breadth_color,
                },
                "weighted_contrib": {
                    "val_str": f"{sec.weighted_contribution:+.2f}%",
                    "sub": f"Rotation: {sec.rotation_regime.replace('_', ' ').title()}",
                    "color": contrib_color,
                },
                "news_sentiment": {
                    "val_str": news.sentiment_label,
                    "sub": f"Impact Score: {news.impact} ({news.count} fresh)",
                    "color": sent_color,
                },
                "alignment_with_index": {
                    "val_str": intel.alignment.replace("_", " ").title(),
                    "sub": f"Catalyst Risk: {news.catalyst_risk_level.title()}",
                    "color": align_color,
                },
            },
            "sectors": all_sectors,
            "broad_indices": broad_indices,
            "sector_source": sec.source.upper(),
            "weights_as_of": sec.weights_as_of,
            "heavyweights": hw_rows,
            "heavyweight_source": hw_source,
            "heavyweight_weights_as_of": hw_weights_as_of,
            "company_news": company_news,
            "news_headlines": headlines,
            "news_categories": categories,
        }
        # Preserve quote-lane spot chosen above for %chg; stamp full SoT pack.
        out = _attach_spot_sot(payload, dash, sym)
        out["spot"] = spot
        out["spot_source"] = sot.get("spot_source") or out.get("spot_source")
        out["spot_chg_pct"] = spot_chg
        return out
    except Exception as e:
        log.exception("Error in get_market_intel: %s", e)
        return {
            "symbol": sym,
            # The values below are a static template, not a live read.
            "is_fallback": True,
            "fallback_reason": str(e)[:200],
            "session_phase": None,
            "macro_verdict": "⚖️ Balanced Sector Dispersion: 9/11 Green Amid Bearish Catalysts",
            "executive_narrative": "Sector breadth and the news tape. Gamma strikes are a concentration map, not a floor or a ceiling.",
            "risk_label": "🟢 LOW EXOGENOUS RISK",
            "risk_chip_cls": "go",
            "catalyst_risk_level": "LOW",
            "alignment": "CONFIRMING_BULLISH",
            "actionable_points": [
                "🟢 Breadth is context. A gamma strike is not a level that holds a pullback.",
                "📊 Primary sector driver today is Auto (+1.15%).",
                "🗞️ Dominant news themes: Markets & Economy, Corporate & Earnings.",
            ],
            "pre_open_digest": {
                "status": "UNAVAILABLE",
                "sealed": False,
                "narrative": "Pre-open digest unavailable.",
                "one_liner": "Pre-open digest unavailable.",
                "narrative_source": "heuristic",
                "llm_model": None,
                "top_events": [],
                "sections": [],
                "sector_drivers": [],
                "window_label": "",
                "as_of_ist": "",
                "catalyst_risk": "LOW",
                "event_count": 0,
                "overnight_impact": 0,
            },
            "kpis": {
                "sector_breadth": {"ratio_str": "9/11 Green", "sub": "82% Green (Broad Advance)", "color": "var(--go)"},
                "weighted_contrib": {"val_str": "+0.48%", "sub": "Rotation: Cyclical Leadership", "color": "var(--go)"},
                "news_sentiment": {"val_str": "NEUTRAL", "sub": "Impact Score: 2 (1 fresh)", "color": "var(--ink-mute)"},
                "alignment_with_index": {"val_str": "Confirming Bullish", "sub": "Catalyst Risk: Low", "color": "var(--go)"},
            },
            "sectors": [],
            "broad_indices": [],
            "sector_source": "NSE",
            "weights_as_of": "2025-07",
            "heavyweights": [],
            "heavyweight_source": None,
            "heavyweight_weights_as_of": None,
            "company_news": [],
            "news_headlines": [],
            "news_categories": ["ALL"],
        }


@app.get("/api/options-analytics")
@app.get("/api/options_analytics")
async def get_options_analytics(symbol: Optional[str] = None, window: Optional[str] = None):
    """Options Analytics Tab: 6 KPIs, Bias, Expected Move, Buildup Matrix, 25Δ IV Skew, Term Structure, Arb table."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    dash = _dash_or_503(await _aload_active_dashboard(sym, win), sym)
    sot = _spot_sot_pack(dash, sym)
    spot = float(sot["spot"] or 0)
    idx = config.get_index(sym)

    # Expected move calculation
    atm_iv = _extract_active_atm_iv(dash)
    dte = _extract_active_dte(dash)
    if atm_iv is None or dte is None or spot <= 0:
        exp_move = exp_high = exp_low = None
    else:
        exp_move = spot * atm_iv * (dte / 365.0) ** 0.5
        exp_high = spot + exp_move
        exp_low = spot - exp_move

    # Authentic Strike Buildup Matrix derived from snapshot oi_strikes
    from analytics.buildup import build_strike_matrix
    step = float(idx.strike_step)
    center = round(spot / step) * step
    buildup_rows = []

    matrix_res = build_strike_matrix(dash.oi_strikes, spot=spot, min_oi=0)
    all_classified = matrix_res.get("strikes", [])
    matrix_map = {sb.strike: sb for sb in all_classified}

    for off in range(-5, 6):
        stk = center + (off * step)
        if stk in matrix_map:
            sb = matrix_map[stk]
            pcr_val = round(sb.put_oi / max(1.0, sb.call_oi), 2)
            buildup_rows.append({
                "strike": sb.strike,
                "call_oi": int(sb.call_oi),
                "call_doi": int(sb.call_doi),
                "call_buildup": "",
                "put_oi": int(sb.put_oi),
                "put_doi": int(sb.put_doi),
                "put_buildup": "",
                "net_oi": int(sb.call_oi - sb.put_oi),
                "pcr": pcr_val,
            })

    # Authentic Term Structure Curve grouped by expiry with per-expiry ATM IV
    term_structure = []
    if hasattr(dash, "contracts") and isinstance(dash.contracts, pd.DataFrame) and not dash.contracts.empty:
        try:
            c_df = dash.contracts.dropna(subset=["iv", "expiry"])
            c_df = c_df[c_df["iv"] > 0.01]
            for exp_val in sorted(c_df["expiry"].unique()):
                e_sub = c_df[c_df["expiry"] == exp_val].copy()
                e_sub["_dist"] = (e_sub["strike"] - spot).abs()
                near_rows = e_sub.nsmallest(4, "_dist")
                iv_mean = float(near_rows["iv"].mean())
                if 0.01 < iv_mean < 2.5:
                    exp_str = exp_val.strftime("%d-%b") if hasattr(exp_val, "strftime") else str(exp_val)
                    term_structure.append({"expiry": exp_str, "iv": round(iv_mean * 100.0, 1)})
        except Exception:
            pass

    if not term_structure:
        term_structure = []

    # Options Analytics 6 Top KPI Cards
    pcr = _extract_active_pcr(dash)
    mp_raw = getattr(dash.levels, "max_pain", None) if dash.levels else None
    try:
        max_pain = float(mp_raw) if mp_raw is not None and float(mp_raw) > 0 else None
    except (TypeError, ValueError):
        max_pain = None
    vix = None
    if isinstance(getattr(dash, "india_vix", None), dict) and dash.india_vix.get("last") is not None:
        vix = float(dash.india_vix["last"])

    # ATM IV mapped onto a 10–25% band. This is not a 52-week rank.
    if atm_iv is None:
        iv_rank = None
        iv_rank_sub = "ATM IV unavailable"
    else:
        iv_rank = round(min(100.0, max(0.0, (atm_iv * 100.0 - 10.0) / (25.0 - 10.0) * 100.0)), 0)
        iv_rank_sub = "Elevated vs 10–25% band" if iv_rank >= 65 else ("Low vs 10–25% band" if iv_rank <= 30 else "Inside 10–25% band")

    mp_dist = abs(spot - max_pain) if (max_pain and spot) else None

    # Dynamic IOAS Directional Bias
    bias_res = _compute_active_directional_bias(dash, sym)

    pcr_sub = _pcr_mix_label(pcr)
    band = _pcr_caption(dash)
    if band.startswith("21 strikes"):
        pcr_sub = f"{pcr_sub} · {band}"

    kpis = {
        "atm_iv": {"val": None if atm_iv is None else f"{atm_iv * 100:.1f}%", "sub": "ATM implied vol"},
        "pcr": {"val": None if pcr is None else f"{pcr:.2f}", "sub": pcr_sub},
        "max_pain": {
            "val": None if max_pain is None else f"₹{max_pain:,.0f}",
            "sub": "Settlement strike unavailable" if mp_dist is None else f"{mp_dist:,.0f} pts from spot · settlement strike",
        },
        "iv_rank": {"val": None if iv_rank is None else f"{iv_rank:.0f}%", "sub": iv_rank_sub},
        "india_vix": {"val": "—" if vix is None else f"{vix:.2f}", "sub": "India VIX"},
        "bias_gauge": {"val": f"{bias_res.score:+.2f}", "sub": bias_res.regime},
    }
    bias_rows = [
        {
            "key": s.key,
            "label": s.label,
            "detail": s.detail,
            "weight": s.weight,
            "contribution": round(float(s.contribution), 2),
        }
        for s in (bias_res.signals or [])
    ]

    contracts_df = getattr(dash, "contracts", None)
    parity_pack = _parity_payload(contracts_df, spot)
    parity_report = parity_pack.pop("report")
    location_alerts = _location_alerts(dash, spot, parity_report)

    # 25Δ Skew & Term Structure Curve. Missing quotes stay missing.
    skew_result = skew_25delta(contracts_df, spot) if contracts_df is not None else {}
    raw_skew = skew_result.get("skew_25d")
    skew_pct = round(float(raw_skew) * 100.0, 1) if raw_skew is not None else None
    raw_near = skew_result.get("near_atm_iv")
    raw_next = skew_result.get("next_atm_iv")
    near_iv = round(float(raw_near) * 100.0, 1) if raw_near is not None else None
    next_iv = round(float(raw_next) * 100.0, 1) if raw_next is not None else None
    term_diff = round(next_iv - near_iv, 1) if near_iv is not None and next_iv is not None else None

    iv_skew_curve = []
    if contracts_df is not None and not contracts_df.empty:
        try:
            expiries = sorted(contracts_df["expiry"].dropna().unique())
            if expiries:
                near_exp = expiries[0]
                sk_df = contracts_df[
                    (contracts_df["expiry"] == near_exp)
                    & (contracts_df["strike"] >= spot * 0.96)
                    & (contracts_df["strike"] <= spot * 1.04)
                    & (contracts_df["iv"] > 0)
                ].copy()
                if not sk_df.empty:
                    strikes_u = sorted(sk_df["strike"].unique())
                    for stk in strikes_u:
                        c_sub = sk_df[(sk_df["strike"] == stk) & (sk_df["type"].str.upper().str.startswith("C"))]
                        p_sub = sk_df[(sk_df["strike"] == stk) & (sk_df["type"].str.upper().str.startswith("P"))]
                        if c_sub.empty or p_sub.empty:
                            continue
                        c_iv = float(c_sub.iloc[0]["iv"])
                        p_iv = float(p_sub.iloc[0]["iv"])
                        if c_iv <= 0 or p_iv <= 0:
                            continue
                        iv_skew_curve.append({
                            "strike": int(stk),
                            "call_iv": round(c_iv if c_iv < 1.0 else c_iv / 100.0, 4) * 100.0,
                            "put_iv": round(p_iv if p_iv < 1.0 else p_iv / 100.0, 4) * 100.0,
                        })
        except Exception:
            pass

    straddle, straddle_source = _atm_straddle_pts(contracts_df, spot)
    term_label = None
    if term_diff is not None:
        term_label = "Near expiry IV above the next" if term_diff < 0 else "Next expiry IV above the near"

    premium_bloat = _premium_bloat_for_dash(dash, sym, spot)

    return _attach_spot_sot({
        "symbol": sym,
        "kpis": kpis,
        "bias_rows": bias_rows,
        "expected_move": {
            "move_pts": None if exp_move is None else round(exp_move, 1),
            "high": None if exp_high is None else round(exp_high, 1),
            "low": None if exp_low is None else round(exp_low, 1),
            "straddle": straddle,
            "straddle_source": straddle_source,
            "upper_barrier": round(float(dash.levels.call_wall), 1) if getattr(dash.levels, "call_wall", None) else None,
            "lower_barrier": round(float(dash.levels.put_wall), 1) if getattr(dash.levels, "put_wall", None) else None,
        },
        "premium_bloat": premium_bloat,
        "skew_summary": {
            "skew_25d": skew_pct,
            "skew_label": skew_result.get("skew_label") or "—",
            "near_atm_iv": near_iv,
            "next_atm_iv": next_iv,
            "term_spread": term_diff,
            "term_label": term_label,
        },
        "iv_skew_curve": iv_skew_curve,
        "buildup_matrix": buildup_rows,
        "term_structure": term_structure,
        "shift_events": location_alerts,
        "location_alerts": location_alerts,
        "parity_monitor": parity_pack,
    }, dash, sym)

@app.get("/api/journal")
@app.get("/api/journal/positions")
async def get_journal(symbol: Optional[str] = None, window: Optional[str] = None):
    """Journal Tab: Open positions with live MTM, Risk HUD, Close position action, Manual entry."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    open_trades = journal_store.list_open_trades(symbol=sym if sym != "ALL" else None)
    closed_trades = journal_store.list_closed_trades(symbol=sym if sym != "ALL" else None)

    win = window or _ACTIVE_STATE["window"]
    dash = await _aload_active_dashboard(sym, win)
    sot = _spot_sot_pack(dash, sym) if dash is not None else {"spot": 0.0, "chain_spot": 0.0, "spot_source": None}
    spot = float(sot["spot"] or 0)
    default_lot = int(config.get_index(sym).lot_size) if sym != "ALL" else 0

    # Format open positions with simulated live tick MTM
    pos_list = []
    total_unrealized_mtm = 0.0

    for t in open_trades:
        entry_spot = float(t.entry_spot or spot)
        entry_prem = float(t.entry_net_premium or 0.0)
        qty = int(t.lot_size or default_lot or 0)
        curr_est_prem = float(getattr(t, "current_premium", None) or entry_prem)
        unrealized = (curr_est_prem - entry_prem) * qty
        total_unrealized_mtm += unrealized

        pos_list.append({
            "trade_id": t.trade_id,
            "symbol": t.symbol,
            "strategy": t.strategy_name,
            "lot_size": qty,
            "entry_time": getattr(t, "entry_ts", "") or "",
            "entry_spot": entry_spot,
            "entry_prem": entry_prem,
            "current_prem": round(curr_est_prem, 1),
            "unrealized_pnl": round(unrealized, 0),
            "notes": t.notes,
        })

    tot_capital = sum(float(t.entry_net_premium or 0.0) * int(t.lot_size or default_lot or 0) for t in open_trades)

    return _attach_spot_sot({
        "symbol": sym,
        "open_positions": pos_list,
        "total_unrealized_mtm": round(total_unrealized_mtm, 0),
        "closed_count": len(closed_trades),
        "risk_hud": {
            "open_count": len(pos_list),
            "total_capital_deployed": round(tot_capital, 0),
            "max_portfolio_drawdown_limit": "2.5%",
        },
    }, dash, sym)


@app.post("/api/journal/close-position")
async def close_position(payload: dict = Body(...)):
    """Close an open paper trade position."""
    trade_id = payload.get("trade_id")
    if not trade_id:
        raise HTTPException(status_code=400, detail="Missing trade_id")
    exit_prem = float(payload.get("exit_premium", 0.0))
    reason = payload.get("reason", "WEB_COCKPIT_CLOSE")
    journal_store.close_trade(trade_id, exit_net_premium=exit_prem, exit_reason=reason)
    return {"status": "closed", "trade_id": trade_id}


@app.post("/api/journal/manual-trade")
async def manual_trade(payload: dict = Body(...)):
    """Log a manual paper trade."""
    sym = payload.get("symbol", "NIFTY").upper()
    strat = payload.get("strategy_name", f"Manual {sym}")
    idx = config.get_index(sym)
    qty = int(payload.get("lot_size") or idx.lot_size)
    entry_prem = float(payload.get("entry_net_premium", 0.0))
    notes = payload.get("notes", "Manual web journal entry")

    try:
        t = journal_store.open_trade(
            symbol=sym,
            strategy_name=strat,
            legs=[],
            entry_spot=float(payload.get("entry_spot") or 0.0),
            entry_levels={"symbol": sym},
            entry_regime={"symbol": sym},
            entry_net_premium=entry_prem,
            lot_size=qty,
            notes=notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "opened", "trade_id": t.trade_id}


@app.post("/api/journal/paper-structure")
async def paper_trade_structure(payload: dict = Body(...)):
    """Paper-trade one candidate structure using chain last prices only."""
    sym = str(payload.get("symbol") or _ACTIVE_STATE["symbol"]).upper()
    win = payload.get("window") or _ACTIVE_STATE["window"]
    variant = int(payload.get("variant") or 0)
    dash = _dash_or_503(await _aload_active_dashboard(sym, win), sym)
    idx = config.get_index(sym)
    bias = _compute_active_directional_bias(dash, sym)
    pack = _concentration_structures(dash, idx, bias_score=bias.score)
    cands = pack.get("candidates") or []
    if variant < 0 or variant >= len(cands):
        raise HTTPException(status_code=400, detail="No structure at that index.")
    cand = cands[variant]
    legs_in = cand.get("legs") or []
    if not legs_in or cand.get("name", "").startswith("No trade"):
        raise HTTPException(status_code=409, detail="This book state has no structure to paper-trade.")

    contracts = getattr(dash, "contracts", None)
    legs = []
    missing = []
    net = 0.0
    for leg in legs_in:
        ltp = _chain_leg_ltp(contracts, float(leg["strike"]), leg.get("right") or "CE")
        if ltp is None:
            missing.append(f"{int(leg['strike'])} {leg.get('right')}")
            continue
        action = leg.get("action") or "BUY"
        net += ltp if action == "SELL" else -ltp
        legs.append({
            "action": action,
            "type": "C" if str(leg.get("right", "")).upper().startswith("C") else "P",
            "strike": float(leg["strike"]),
            "ltp": ltp,
        })
    if missing:
        raise HTTPException(
            status_code=409,
            detail=f"No chain last price for {', '.join(missing)}. Nothing was booked.",
        )

    sot = _spot_sot_pack(dash, sym)
    spot = float(sot["spot"] or 0)
    levels = getattr(dash, "levels", None)
    view = getattr(dash, "view", None)
    try:
        trade = journal_store.open_trade(
        symbol=sym,
        strategy_name=cand.get("name") or "Structure",
        legs=legs,
        entry_spot=spot,
        entry_levels={
            "spot": spot,
            "chain_spot": sot["chain_spot"],
            "spot_source": sot["spot_source"],
            "call_wall": float(getattr(levels, "call_wall", 0) or 0),
            "put_wall": float(getattr(levels, "put_wall", 0) or 0),
            "flip": float(getattr(levels, "flip", 0) or 0),
            "max_pain": float(getattr(levels, "max_pain", 0) or 0),
        },
        entry_regime={
            "regime": getattr(view, "regime", None) or pack.get("bucket") or "unknown",
            "vol_regime": pack.get("bucket") or "unknown",
        },
        entry_net_premium=round(net, 2),
        lot_size=int(idx.lot_size),
        notes="Paper structure from the cockpit book-balance card.",
        exit_by=cand.get("exit_by") or "",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "status": "opened",
        "trade_id": trade.trade_id,
        "strategy": trade.strategy_name,
        "net_premium": round(net, 2),
        "lot_size": int(idx.lot_size),
    }


@app.get("/api/scorecard")
async def get_scorecard(symbol: Optional[str] = None):
    """Scorecard Tab: 5 Realized KPIs, Cumulative Equity Curve, Strategy & Regime breakdowns."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    closed = journal_store.list_closed_trades(symbol=sym if sym != "ALL" else None)
    # A void has no honest exit; counting it as a ₹0 loss drags the win rate.
    closed = [t for t in closed if not str(getattr(t, "exit_reason", "") or "").startswith("VOID_")]

    # Compute realized stats
    def _pnl(tr):
        return float(getattr(tr, "net_realized_pnl", None) or getattr(tr, "realized_pnl", 0.0) or 0.0)

    wins = [t for t in closed if _pnl(t) > 0]
    losses = [t for t in closed if _pnl(t) <= 0]
    total_pnl = sum(_pnl(t) for t in closed)
    win_rate = (len(wins) / max(1, len(closed))) * 100.0

    # Equity curve datapoints
    eq_curve = []
    run_sum = 0.0
    for i, t in enumerate(closed):
        val = _pnl(t)
        run_sum += val
        eq_curve.append({
            "trade_num": i + 1,
            "pnl": val,
            "cumulative": run_sum,
            "date": getattr(t, "exit_ts", None) or getattr(t, "entry_ts", "") or "",
        })

    tot_win = sum(_pnl(t) for t in wins)
    tot_loss = abs(sum(_pnl(t) for t in losses))
    if tot_loss > 0:
        pf_str = f"{(tot_win / tot_loss):.2f}"
    elif tot_win > 0:
        pf_str = "∞"
    else:
        pf_str = "0.00"

    peak = 0.0
    max_dd = 0.0
    for pt in eq_curve:
        c = pt["cumulative"]
        if c > peak:
            peak = c
        dd = peak - c
        if dd > max_dd:
            max_dd = dd
    max_dd_str = f"-₹{max_dd:,.0f}" if max_dd > 0 else "₹0"

    from data.journal.scorecard import compute_scorecard

    card = compute_scorecard(closed)

    def _bucket_rows(bucket: dict, key_name: str) -> list[dict]:
        rows = []
        for name, d in (bucket or {}).items():
            pnl = float(d.get("net_pnl") or 0.0)
            rows.append({
                key_name: name,
                "trades": int(d.get("n") or 0),
                "win_rate": f"{float(d.get('win_rate') or 0):.1f}%",
                "net_pnl": f"+₹{pnl:,.0f}" if pnl >= 0 else f"-₹{abs(pnl):,.0f}",
            })
        return rows

    regime_breakdown = _bucket_rows(card.get("by_regime") or {}, "regime")
    strategy_breakdown = _bucket_rows(card.get("by_strategy") or {}, "strategy")

    inst_id = f"{sym}-FUT"
    sentinel_outcomes = []
    try:
        for o in list_recent_outcomes(inst_id, limit=20):
            sentinel_outcomes.append({
                "event_id": o.event_id,
                "signal_type": o.signal_type,
                "entry": round(float(o.entry_price or 0), 1),
                "mfe": round(float(o.mfe_pts or 0), 1),
                "mae": round(float(o.mae_pts or 0), 1),
                "target_hit": bool(o.target_hit),
                "stopped_out": bool(o.stopped_out),
                "ret_5m": round(float(o.ret_5m_pts or 0), 1),
                "ret_15m": round(float(o.ret_15m_pts or 0), 1),
            })
    except Exception as exc:
        log.warning("sentinel outcomes for %s: %s", sym, exc)

    return {
        "symbol": sym,
        "kpis": {
            "realized_pnl": f"+₹{total_pnl:,.0f}" if total_pnl >= 0 else f"-₹{abs(total_pnl):,.0f}",
            "total_trades": len(closed),
            "win_rate": f"{win_rate:.1f}%",
            "profit_factor": pf_str,
            "max_drawdown": max_dd_str,
        },
        "equity_curve": eq_curve,
        "regime_breakdown": regime_breakdown,
        "strategy_breakdown": strategy_breakdown,
        "sentinel_outcomes": sentinel_outcomes,
        "closed_trades": [
            {
                "trade_id": t.trade_id,
                "strategy": t.strategy_name,
                "entry_time": getattr(t, "entry_ts", ""),
                "exit_time": getattr(t, "exit_ts", ""),
                "realized_pnl": round(_pnl(t), 0),
                "exit_reason": getattr(t, "exit_reason", ""),
            }
            for t in closed[:25]
        ],
    }


def _ops_hm(mins: int) -> str:
    return f"{mins // 60:02d}:{mins % 60:02d}"


def _ops_parse_hm(text: str) -> int:
    h, m = text.split(":")
    return int(h) * 60 + int(m)


def _ops_window_status(now_min: int, start: str, end: str, *, closed_day: bool = False) -> str:
    """ACTIVE / COMPLETED / UPCOMING from IST minutes. Overnight windows wrap past midnight."""
    if closed_day:
        return "CLOSED"
    sa, sb = _ops_parse_hm(start), _ops_parse_hm(end)
    if sa < sb:
        if now_min < sa:
            return "UPCOMING"
        if now_min < sb:
            return "ACTIVE"
        return "COMPLETED"
    # Wrap (e.g. 16:00–09:00): active from start through midnight to end.
    if now_min >= sa or now_min < sb:
        return "ACTIVE"
    return "UPCOMING"


def build_ops_timeline_windows(now_ist: datetime) -> tuple[str, str, list[dict]]:
    """Session-clock ops track. Regular day keeps 11 windows; Muhurat uses its short clock."""
    from data.session_calendar import clock_for, is_live_session_day, is_muhurat_session

    today = now_ist.date()
    now_min = now_ist.hour * 60 + now_ist.minute
    clock = clock_for(today)
    closed_day = not is_live_session_day(today)

    if is_muhurat_session(today):
        # Contiguous Muhurat day — no regular 09:xx windows (those never open today).
        specs = [
            ("w1", "Muhurat Prior-Session Briefing",
             _ops_hm(clock.briefing_min), _ops_hm(clock.preopen_min)),
            ("w2", "Muhurat Pre-Open Order Collection",
             _ops_hm(clock.preopen_min), _ops_hm(clock.discovery_min)),
            ("w3", "Muhurat Equilibrium Discovery",
             _ops_hm(clock.discovery_min), _ops_hm(clock.open_min)),
            ("w4", "Muhurat Opening Drive",
             _ops_hm(clock.open_min), _ops_hm(clock.open_min + 20)),
            ("w5", "Muhurat Live Continuous",
             _ops_hm(clock.open_min + 20), _ops_hm(clock.cash_close_min - 15)),
            ("w6", "Muhurat Closing Settlement",
             _ops_hm(clock.cash_close_min - 15), _ops_hm(clock.cash_close_min)),
            ("w7", "CAS Auction & F&O Close",
             _ops_hm(clock.cash_close_min), _ops_hm(clock.fno_close_min)),
            ("w8", "Post-Close Settlement",
             _ops_hm(clock.fno_close_min), _ops_hm(clock.post_close_min)),
            ("w9", "EOD / Night",
             _ops_hm(clock.post_close_min), _ops_hm(clock.briefing_min)),
        ]
        title = f"Muhurat Session Windows · {clock.label}"
        kind = "muhurat"
    else:
        # Regular weekday 11-window track. w10 covers CAS + post (15:30–16:00).
        specs = [
            ("w1", "Pre-Market Order Collection", "09:00", "09:08"),
            ("w2", "Equilibrium Discovery", "09:08", "09:15"),
            ("w3", "Opening Bell & Volatility Squeeze", "09:15", "09:30"),
            ("w4", "Initial Balance / Strike Formation", "09:30", "10:15"),
            ("w5", "Morning Institutional Trend Leg", "10:15", "11:30"),
            ("w6", "European Pre-Open / Lunch Chop", "11:30", "13:00"),
            ("w7", "European Open Vol Cross", "13:00", "14:00"),
            ("w8", "Gamma Scalp / Power Hour", "14:00", "15:00"),
            ("w9", "Closing Settlement / MTM Lock", "15:00", "15:30"),
            ("w10", "CAS Auction & Post-Close", "15:30", "16:00"),
            ("w11", "EOD Reconciliation & Night WAL", "16:00", "09:00"),
        ]
        title = (
            "Indian Market 11-Window Execution Timeline · Closed"
            if closed_day
            else "Indian Market 11-Window Execution Timeline"
        )
        kind = "closed" if closed_day else "regular"

    windows = []
    for wid, name, start, end in specs:
        windows.append({
            "id": wid,
            "name": name,
            "range": f"{start} – {end}",
            "start": start,
            "end": end,
            "status": _ops_window_status(now_min, start, end, closed_day=closed_day),
        })
    return title, kind, windows


@app.get("/api/ops-calendar")
async def get_ops_calendar(symbol: Optional[str] = None):
    """Ops & Calendar Tab: live token/CB/RTT/WAL + session timeline windows."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    now_ist = _get_ist_now()
    title, session_kind, windows = build_ops_timeline_windows(now_ist)

    from app.admin.obs_snapshot import build_ops_payload

    snap = build_ops_payload(window="15m", limit=1)
    res = (snap.get("resilience") or {}).get(sym) or {}
    circuit = res.get("circuit") or {}
    adaptive = res.get("adaptive") or {}
    token = (snap.get("external") or {}).get("token") or {}
    wal = (snap.get("infra") or {}).get("wal_mb") or {}

    return {
        "symbol": sym,
        "token_status": {
            "present": bool(token.get("present")),
            "hours_left": token.get("hours_left"),
            "source": token.get("source"),
            "expired": bool(token.get("expired")),
        },
        "circuit_breaker": {
            "state": circuit.get("state") or "UNKNOWN",
            "failure_count": circuit.get("consecutive_failures") or 0,
            "cooldown_remaining": circuit.get("cooldown_remaining"),
            "last_failure": None,
        },
        "resilience": {
            "adaptive_poller_rtt_ms": adaptive.get("rolling_rtt_ms") or 0.0,
            "cache_entries": sum(
                1 for s in ("NIFTY", "BANKNIFTY", "SENSEX")
                if ((snap.get("resilience") or {}).get(s) or {}).get("lkgs", {}).get("has_snapshot")
            ),
            "sqlite_wal_mb": round(sum(float(wal.get(k) or 0.0) for k in wal), 2),
            "wal_mb": wal,
        },
        "timeline_title": title,
        "session_kind": session_kind,
        "timeline_windows": windows,
        "upcoming_expiries": [],
    }


@app.post("/api/ops/reset-circuit-breaker")
async def reset_circuit_breaker():
    from resilience.circuit_breaker import reset_all_circuits
    reset_all_circuits()
    return {"status": "ok", "message": "Circuit breaker reset to CLOSED"}


@app.post("/api/ops/clear-cache")
async def clear_cache():
    from resilience import get_lkgs_manager
    get_lkgs_manager().clear()
    return {"status": "ok", "message": "LKGS memory cache cleared successfully"}


@app.get("/api/ops/sync-status")
async def sync_status():
    """Progress of the manual, 06:30, or token-save Dhan sync. No secrets."""
    from app.dhan_sync import status
    return status()


@app.post("/api/ops/resync-snapshot")
async def resync_snapshot(payload: Optional[dict] = Body(default=None)):
    """Pull every index from Dhan, then the app recomputes the book.

    HTTP returns as soon as the job is queued. While the session is open the
    live chain loop does the pull. Off-market, the sync worker calls
    ``load_dashboard`` itself. The client polls ``/api/ops/sync-status``.
    """
    body = payload or {}
    win = body.get("window") or _ACTIVE_STATE["window"]
    from app.dhan_sync import request_sync
    return request_sync("manual", window=win)


@app.get("/api/watch-episodes")
async def get_watch_episodes(symbol: Optional[str] = None, status: Optional[str] = None):
    """CALL/PUT WATCH ledger: trigger timestamp, kill/target, ACTIVE/TARGET_HIT/INVALIDATED."""
    from analytics.watch_episode import list_active_episodes, _journal_path, WatchEpisode
    import json as _json
    sym = (symbol or "").upper() or None
    want = (status or "").upper() or None
    episodes = []
    if want in (None, "", "ACTIVE"):
        episodes.extend(list_active_episodes(sym))
    # Also surface recently resolved from journal when asked (or always last 40)
    for path in sorted(_journal_path().glob("*.json"), reverse=True)[:80]:
        try:
            data = _json.loads(path.read_text(encoding="utf-8"))
            ep = WatchEpisode(**{k: data[k] for k in WatchEpisode.__dataclass_fields__ if k in data})
        except Exception:
            continue
        if sym and ep.symbol != sym:
            continue
        if want and ep.status != want:
            continue
        if ep.status == "ACTIVE" and any(e.episode_id == ep.episode_id for e in episodes):
            continue
        if ep.status != "ACTIVE":
            episodes.append(ep)
    episodes.sort(key=lambda e: e.triggered_ts, reverse=True)
    return {
        "as_of": _fmt_ist_clock(_get_ist_now()),
        "count": len(episodes),
        "episodes": [e.to_dict() for e in episodes[:40]],
    }


@app.post("/api/commentary/log-market-alert")
async def log_market_alert(payload: dict = Body(...)):
    """Log an institutional market state transition alert into Session Commentary with 30m TTL."""
    sym = (payload.get("symbol") or _ACTIVE_STATE["symbol"]).upper()
    scenario = payload.get("scenario", "ALERT")
    badge = payload.get("badge", "MARKET ALERT")
    outcome = str(payload.get("outcome") or payload.get("body") or "").strip()
    drivers = str(payload.get("drivers") or payload.get("diagnostics") or "").strip()
    risk = str(payload.get("risk") or payload.get("action_advice") or "").strip()
    stance = str(payload.get("stance") or "").strip()
    confidence = str(payload.get("confidence") or "").strip()
    now_ist = _get_ist_now()

    from commentary.models import CommentaryEntry, to_ist
    from commentary.storage.db import save_commentary_entry

    # Avoid duplicate WALL CHASE cards when _log_wall_chase_to_commentary already
    # logged the same wall-chase episode for this symbol within cooldown.
    if "WALL CHASE" in str(badge).upper():
        last_wc = float(_WALL_CHASE_COMMENTARY_AT.get(sym) or 0.0)
        if last_wc and (now_ist.timestamp() - last_wc) < _WALL_CHASE_COMMENTARY_COOLDOWN_S:
            return {
                "status": "ok",
                "deduped": True,
                "reason": "wall_chase_already_logged",
                "logged_at": _fmt_ist_clock(now_ist),
            }

    episode = None
    if stance in ("CALL WATCH", "PUT WATCH"):
        try:
            from analytics.watch_episode import open_watch_episode
            from analytics.wall_chase import chase_side_for_zone
            side = "CALL" if "CALL" in stance else "PUT"
            zone_str = str(payload.get("zone") or "")
            # Only open a WATCH episode when spot is in a matching chase zone
            # (not PINNED between walls — 25-Nov chase audit).
            if chase_side_for_zone(zone_str) == side:
                episode = open_watch_episode(
                    symbol=sym,
                    side=side,
                    stance=stance,
                    spot=float(payload.get("spot") or 0.0),
                    now_ist=now_ist,
                    kill_text=str(payload.get("kill") or payload.get("risk") or ""),
                    trigger_text=str(payload.get("trigger") or ""),
                    call_wall=float(payload.get("call_wall") or 0.0),
                    put_wall=float(payload.get("put_wall") or 0.0),
                    zone=zone_str,
                    source="ALERT_TAPE",
                    book_degraded=_watch_book_degraded(sym),
                )
        except Exception as exc:
            log.debug("alert-tape watch episode: %s", exc)

    entry_id = f"alert-{sym.lower()}-{int(now_ist.timestamp())}"
    trigger_txt = str(payload.get("trigger") or "").strip()
    regime_type = str(payload.get("regime_type") or "").strip()
    playbook = str(payload.get("playbook") or drivers or risk or "").strip()
    message = str(payload.get("message") or outcome or "").strip()
    # Concise regime + playbook card. No Outcome/Drivers/Risk template labels.
    if episode:
        body_parts = (
            message or (f"{regime_type} · {stance}" if regime_type or stance else ""),
            playbook if playbook and playbook not in message else "",
            (
                f"Triggered at {_clock_only(episode.triggered_at)} IST. "
                + (f"{trigger_txt}. " if trigger_txt else "")
                + f"Kill {_fmt_lvl(episode.kill_level)} (ledger). Target {_fmt_lvl(episode.target_level)}."
            ),
        )
    else:
        body_parts = (
            message or (f"{regime_type} · {stance}" if regime_type or stance else ""),
            playbook if playbook and playbook not in (message or "") else "",
        )
    full_body = "\n\n".join(part for part in body_parts if part)

    # A tape-owned card (TAPE_*) is about the tape print. The wall-chase chip describes the
    # wall state, so it stays off that card (the wall-chase card itself is unchanged).
    shown_badge = str(badge)
    if str(scenario or "").upper().startswith("TAPE_") and "WALL CHASE" in shown_badge.upper():
        kept = [p for p in shown_badge.split(" · ") if "WALL CHASE" not in p.upper()]
        shown_badge = " · ".join(kept) if kept else shown_badge

    tags = ["MARKET_STATE_ALERT", scenario]
    if episode:
        tags.append("WATCH_EPISODE")
    entry = CommentaryEntry(
        id=entry_id,
        ts=now_ist,
        phase="MARKET_ALERT",
        event_ids=[f"evt-{int(now_ist.timestamp())}"],
        headline=shown_badge,
        body=full_body,
        tags=tags,
        facts={
            "scenario": scenario,
            "badge": shown_badge,
            "ttl_minutes": 30,
            "diagnostics": drivers,
            "triggered_at": episode.triggered_at if episode else _fmt_ist_clock(now_ist),
            "kill_level": episode.kill_level if episode else None,
            "target_level": episode.target_level if episode else None,
            "episode_id": episode.episode_id if episode else None,
            "watch_status": "ACTIVE" if episode else None,
            "stance": stance,
            "confidence": confidence,
        },
    )

    try:
        saved = save_commentary_entry(entry, symbol=sym)
        if saved is False:
            return {
                "status": "ok",
                "deduped": True,
                "entry_id": entry_id,
                "ttl": "30m",
                "logged_at": _fmt_ist_clock(now_ist),
            }
        out = {
            "status": "ok",
            "entry_id": entry_id,
            "ttl": "30m",
            "logged_at": _fmt_ist_clock(now_ist),
        }
        if episode:
            out.update({
                "triggered_at": episode.triggered_at,
                "episode_id": episode.episode_id,
                "kill_level": episode.kill_level,
                "target_level": episode.target_level,
                "watch_status": "ACTIVE",
            })
        return out
    except Exception as e:
        log.warning("Error saving commentary market alert: %s", e)
        return {"status": "error", "message": str(e)}


def _next_session_levels(call_wall, put_wall):
    """Both walls, or nothing. A missing wall is None, and None > 0 aborts the response."""
    if not call_wall or not put_wall:
        return None
    return f"{call_wall:,.0f} call-gamma / {put_wall:,.0f} put-gamma"


@app.get("/api/session-qa/faqs")
async def get_session_qa_faqs():
    """Curated Session Desk FAQ chips (stable ids + labels)."""
    from analytics.session_qa import list_session_faqs
    return {"faqs": list_session_faqs()}


@app.post("/api/session-qa")
async def post_session_qa(request: Request):
    """Grounded Session Desk ask: FAQ deterministic-first, free-form via local LLM."""
    from analytics.session_qa import (
        acquire_qa_slot,
        ask_session_qa,
        release_qa_slot,
    )

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    sym = str(body.get("symbol") or _ACTIVE_STATE.get("symbol") or "NIFTY").upper()
    question = body.get("question")
    faq_id = body.get("faq_id")
    history = body.get("history") if isinstance(body.get("history"), list) else None

    ok, reason = acquire_qa_slot(sym)
    if not ok:
        raise HTTPException(status_code=429, detail=reason)
    try:
        # Offload blocking Ollama / gather work from the event loop.
        result = await asyncio.to_thread(
            ask_session_qa,
            sym,
            question=str(question) if question is not None else None,
            faq_id=str(faq_id) if faq_id else None,
            history=history,
        )
        return result
    finally:
        release_qa_slot(sym)


# 15-Dec / CI-0050: commentary rebuilt on every Lite poll → 1.5k+ http.slow.
# Mirror liquidation/cockpit: per-(symbol, window) TTL + single-flight.
_COMMENTARY_TTL_S = 4.0
_COMMENTARY_CACHE: Dict[tuple, tuple] = {}  # (sym, win) -> (stored_at, payload)
_COMMENTARY_LOCK = threading.Lock()
_COMMENTARY_INFLIGHT: Dict[tuple, threading.Event] = {}


def _commentary_cached(sym: str, win: str) -> Optional[dict]:
    key = (sym, win)
    with _COMMENTARY_LOCK:
        hit = _COMMENTARY_CACHE.get(key)
        if hit and (time.time() - hit[0]) < _COMMENTARY_TTL_S:
            return dict(hit[1])
    return None


def _reset_commentary_cache() -> None:
    """Tests clear the short TTL + inflight table so cases do not poison each other."""
    with _COMMENTARY_LOCK:
        _COMMENTARY_CACHE.clear()
        _COMMENTARY_INFLIGHT.clear()


@app.get("/api/session-commentary")
async def get_session_commentary(symbol: Optional[str] = None, window: Optional[str] = None):
    """Session Commentary Tab: Strictly single trading session date narrative, Morning Anchor pre-market card, and post-market scorecard."""
    sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    win = window or _ACTIVE_STATE["window"]
    key = (sym, win)
    cached = _commentary_cached(sym, win)
    if cached is not None:
        return cached
    leader = False
    waiter: Optional[threading.Event] = None
    with _COMMENTARY_LOCK:
        waiter = _COMMENTARY_INFLIGHT.get(key)
        if waiter is None:
            waiter = threading.Event()
            _COMMENTARY_INFLIGHT[key] = waiter
            leader = True
    if not leader:
        await asyncio.to_thread(waiter.wait, 8.0)
        cached = _commentary_cached(sym, win)
        if cached is not None:
            return cached
    try:
        dash = await _aload_active_dashboard(sym, win)
        payload = await asyncio.to_thread(_get_session_commentary_sync, sym, dash)
        if isinstance(payload, dict) and not payload.get("error"):
            with _COMMENTARY_LOCK:
                _COMMENTARY_CACHE[key] = (time.time(), dict(payload))
                if len(_COMMENTARY_CACHE) > 24:
                    now = time.time()
                    for old in [k for k, v in _COMMENTARY_CACHE.items()
                                if (now - v[0]) >= _COMMENTARY_TTL_S]:
                        _COMMENTARY_CACHE.pop(old, None)
        return payload
    finally:
        if leader and waiter is not None:
            with _COMMENTARY_LOCK:
                if _COMMENTARY_INFLIGHT.get(key) is waiter:
                    _COMMENTARY_INFLIGHT.pop(key, None)
            waiter.set()


def _get_session_commentary_sync(sym: str, dash: Optional[DashboardData]) -> dict:
    story_mgr = StoryStateManager()
    now_ist = _get_ist_now()
    phase = story_mgr.determine_phase(now_ist).replace("_", " ").title()

    raw_entries = get_recent_commentary_entries(sym, limit=100)
    pinned_cache = get_pinned_commentary_cache()

    from commentary.models import to_ist
    from data.holidays import is_trading_day, roll_back_to_trading_day
    from data.pre_post_market import calculate_pre_market_option_shocks

    today_str = now_ist.strftime("%Y-%m-%d")
    available_dates = sorted(list({to_ist(e["ts"]).strftime("%Y-%m-%d") for e in raw_entries if e.get("ts")}), reverse=True)

    if is_trading_day(now_ist.date()) and (today_str in available_dates or now_ist.hour >= 9):
        active_session_date = today_str
        date_badge_text = f"📅 Today ({now_ist.strftime('%d %b %Y')})"
    elif available_dates:
        active_session_date = available_dates[0]
        try:
            d_obj = datetime.strptime(active_session_date, "%Y-%m-%d")
            date_badge_text = f"📅 Session: {d_obj.strftime('%d %b %Y')} (Last Trading Day)"
        except Exception:
            date_badge_text = f"📅 Session: {active_session_date}"
    else:
        prev_d = roll_back_to_trading_day(now_ist.date() - timedelta(days=1))
        active_session_date = prev_d.strftime("%Y-%m-%d")
        date_badge_text = f"📅 Session: {prev_d.strftime('%d %b %Y')} (Last Trading Day)"

    # Filter raw_entries strictly to active_session_date
    session_entries = [e for e in raw_entries if to_ist(e.get("ts")).strftime("%Y-%m-%d") == active_session_date]

    if len(session_entries) < 5:
        try:
            from commentary.engine import get_session_commentary_engine
            engine = get_session_commentary_engine(sym)
            synth = engine.synthesize_session_narrative(sym, active_session_date)
            if synth:
                raw_entries = get_recent_commentary_entries(sym, limit=100)
                session_entries = [e for e in raw_entries if to_ist(e.get("ts")).strftime("%Y-%m-%d") == active_session_date]
        except Exception as ex:
            log.warning("Commentary synthesis error: %s", ex)

    # Pre-market state & projected shocks for Morning Anchor (whole day on commentary tab)
    # Discovery seal owns walls/flip; live book fills gaps only.
    pm_state = _fill_pm_walls_from_book(dict(get_pre_market_state(sym) or {}), dash)
    # Discovered open is the seal only. Never use live auction LTP as the open.
    try:
        disc_spot = float(pm_state.get("discovered_spot") or 0)
    except (TypeError, ValueError):
        disc_spot = 0.0
    if disc_spot <= 0 and pm_state.get("is_morning_briefing"):
        try:
            disc_spot = float(pm_state.get("prev_close") or 0)
        except (TypeError, ValueError):
            disc_spot = 0.0
    gap_pts = float(pm_state.get("gap_pts") or 0.0)
    try:
        cw = float(pm_state.get("call_wall") or 0) or None
    except (TypeError, ValueError):
        cw = None
    try:
        pw = float(pm_state.get("put_wall") or 0) or None
    except (TypeError, ValueError):
        pw = None
    try:
        flip = float(pm_state.get("gamma_flip") or 0) or None
    except (TypeError, ValueError):
        flip = None
    if not flip:
        flip = _extract_active_gamma_flip(dash, sym)

    empty_shocks = {
        "atm_strike": None,
        "atm_straddle_prev": None,
        "atm_straddle_projected": None,
        "straddle_shock_pct": None,
        "projected_strikes": [],
    }
    from data.pre_post_market import apply_sealed_shocks, save_option_shocks, shocks_usable
    apply_sealed_shocks(pm_state)
    try:
        prev_raw = pm_state.get("prev_close")
        atm_iv_pm = _extract_active_atm_iv(dash)
        dte_pm = _extract_active_dte(dash)
        if (
            not shocks_usable(pm_state)
            and pm_state.get("is_discovered")
            and disc_spot > 0
            and prev_raw
            and atm_iv_pm
            and dte_pm is not None
        ):
            shocks = calculate_pre_market_option_shocks(
                discovered_spot=disc_spot,
                prev_close=float(prev_raw),
                contracts_df=getattr(dash, "contracts", None),
                symbol=sym,
                dte_days=dte_pm,
                atm_iv=atm_iv_pm,
            )
            if shocks_usable(shocks):
                save_option_shocks(sym, shocks, trade_date=pm_state.get("date"))
        elif shocks_usable(pm_state):
            shocks = {
                "atm_strike": None,
                "atm_straddle_prev": pm_state.get("atm_straddle_prev"),
                "atm_straddle_projected": pm_state.get("atm_straddle_projected"),
                "straddle_shock_pct": pm_state.get("straddle_shock_pct"),
                "projected_strikes": list(pm_state.get("projected_strikes") or []),
                "shocks_sealed": True,
            }
        else:
            shocks = dict(empty_shocks)
    except Exception as ex:
        log.warning("calculate_pre_market_option_shocks failed: %s", ex)
        shocks = dict(empty_shocks) if not shocks_usable(pm_state) else {
            "atm_straddle_prev": pm_state.get("atm_straddle_prev"),
            "atm_straddle_projected": pm_state.get("atm_straddle_projected"),
            "straddle_shock_pct": pm_state.get("straddle_shock_pct"),
            "projected_strikes": list(pm_state.get("projected_strikes") or []),
            "shocks_sealed": True,
        }

    pm_state["shocks"] = shocks
    if shocks_usable(shocks):
        pm_state["atm_straddle_prev"] = shocks.get("atm_straddle_prev")
        pm_state["atm_straddle_projected"] = shocks.get("atm_straddle_projected")
        pm_state["straddle_shock_pct"] = shocks.get("straddle_shock_pct")
        pm_state["projected_strikes"] = list(shocks.get("projected_strikes") or [])
        pm_state["shocks_sealed"] = True
    if cw and not float(pm_state.get("call_wall") or 0):
        pm_state["call_wall"] = cw
    if pw and not float(pm_state.get("put_wall") or 0):
        pm_state["put_wall"] = pw
    cw_txt = f"{cw:,.0f}" if cw else "unavailable"
    pw_txt = f"{pw:,.0f}" if pw else "unavailable"
    pm_state["walls"] = f"{cw_txt} / {pw_txt}"
    if pm_state.get("is_morning_briefing") and not pm_state.get("is_discovered"):
        if flip and not float(pm_state.get("gamma_flip") or 0):
            pm_state["gamma_flip"] = flip
        from data.pre_post_market import stamp_morning_briefing
        stamp_morning_briefing(pm_state)
    pm_state["favored_play"] = pm_state.get("favored_play") or "MAP ONLY"
    pm_state["regime_badge"] = pm_state.get("regime_badge") or ("📈 MODERATE GAP" if gap_pts != 0 else "⚖️ FLAT OPEN")
    if not pm_state.get("briefing") and pm_state.get("regime_briefing"):
        pm_state["briefing"] = pm_state["regime_briefing"]
    if not pm_state.get("briefing"):
        # Never invent an open print. Wait for discovery seal (or prev_close proxy).
        if disc_spot > 0:
            if gap_pts > 0:
                pm_state["briefing"] = f"Indicative open at ₹{disc_spot:,.0f} (+{gap_pts:,.1f} pts). Call-gamma strike {cw_txt}. Put-gamma strike {pw_txt}. Neither strike is a floor or a ceiling."
            elif gap_pts < 0:
                pm_state["briefing"] = f"Indicative open at ₹{disc_spot:,.0f} ({gap_pts:,.1f} pts). Put-gamma strike {pw_txt}. Call-gamma strike {cw_txt}. Neither strike is a floor or a ceiling."
            else:
                pm_state["briefing"] = f"Flat open at ₹{disc_spot:,.0f}. Call-gamma strike {cw_txt}. Put-gamma strike {pw_txt}."
        else:
            pm_state["briefing"] = f"Open not sealed yet. Call-gamma strike {cw_txt}. Put-gamma strike {pw_txt}."
    _attach_opening_watch(pm_state, symbol=sym, dash=dash)

    post_state = dict(get_post_market_state(sym, session_date=active_session_date) or {})
    if post_state:
        p_settle = float(post_state.get("settlement_spot") or 0.0)
        p_prev = float(post_state.get("prev_close") or pm_state.get("prev_close") or 0.0)
        if p_settle > 0 and p_prev > 0 and not post_state.get("net_change_pts"):
            diff = round(p_settle - p_prev, 1)
            post_state["net_change_pts"] = diff
            post_state["net_change_pct"] = round((diff / p_prev) * 100.0, 2)
        if not post_state.get("day_range"):
            hi = float(getattr(dash, "day_high", 0.0) or getattr(getattr(dash, "levels", None), "day_high", 0.0) or 0.0)
            lo = float(getattr(dash, "day_low", 0.0) or getattr(getattr(dash, "levels", None), "day_low", 0.0) or 0.0)
            if hi > 0 and lo > 0:
                post_state["day_range"] = f"₹{hi:,.1f} / ₹{lo:,.1f}"
        if not post_state.get("next_key_levels"):
            levels = _next_session_levels(cw, pw)
            if levels:
                post_state["next_key_levels"] = levels

    cards = []
    if session_entries:
        # Newest first: DB already returns ts DESC; keep that after session filter + dedupe.
        clean_entries = []
        seen_texts = set()
        for e in sorted(
            session_entries,
            key=lambda row: str(row.get("ts") or ""),
            reverse=True,
        ):
            t_key = f"{e.get('headline', '')}_{e.get('body', '')[:35]}"
            if t_key not in seen_texts:
                seen_texts.add(t_key)
                clean_entries.append(e)

        for e in clean_entries:
            raw_hl = e.get("headline", "")
            raw_body = e.get("body", "")
            topic = extract_topic_header(raw_hl, e)
            body = str(raw_body).strip()
            if body.lower().startswith(topic.lower()):
                body = body[len(topic):].lstrip(": -—.,").strip()
            if body and not body.endswith((".", "!", "?")):
                body += "."

            hl_lower = (str(raw_hl) + " " + str(topic)).lower()
            if any(k in hl_lower for k in ["gap-up", "high break", "target hit", "bull", "rally", "call squeeze", "reclaim"]):
                card_cls, topic_cls, icon = "comm-card-bullish", "topic-bullish", "🟢"
            elif any(k in hl_lower for k in ["gap-down", "low break", "invalidation", "bear", "selloff", "put breakdown", "loss"]):
                card_cls, topic_cls, icon = "comm-card-bearish", "topic-bearish", "🔴"
            elif any(k in hl_lower for k in ["call wall", "put wall", "wall test", "wall break", "wall migrat", "gamma flip", "gex", "max pain"]):
                card_cls, topic_cls, icon = "comm-card-wall", "topic-wall", "🟣"
            elif any(k in hl_lower for k in ["divergence", "footprint", "absorption", "warning", "unwind", "decay", "vwap 2σ", "vwap 2sigma", "2σ", "2sigma"]):
                card_cls, topic_cls, icon = "comm-card-warning", "topic-warning", "⚡"
            else:
                card_cls, topic_cls, icon = "comm-card-impulse", "topic-impulse", "🌊"

            ts_val = e.get("ts", "")
            try:
                dt_obj = datetime.fromisoformat(ts_val)
                if getattr(dt_obj, "tzinfo", None) is not None:
                    dt_obj = dt_obj.astimezone(IST)
                time_str = dt_obj.strftime("%d-%m-%Y %H:%M:%S IST")
            except Exception:
                time_str = str(ts_val)[:16]

            # Bites
            bites = []
            for b in e.get("bites", []):
                b_type = (b.get("type", "WATCH") if isinstance(b, dict) else getattr(b, "type", "WATCH")).upper()
                b_text = render_bite_template(b)
                if b_text.startswith("Bite:"):
                    b_text = b_text[5:].strip()
                if b_text.startswith(b_type):
                    b_text = b_text[len(b_type):].lstrip(": .—").strip()
                pill_map = {
                    "WATCH": "bite-watch",
                    "PREPARE": "bite-prepare",
                    "ACT-IF": "bite-actif",
                    "TRIGGERED": "bite-triggered",
                    "MANAGE": "bite-manage",
                    "STAND-ASIDE": "bite-standaside",
                    "HEDGE": "bite-watch",
                }
                bites.append({
                    "type": b_type,
                    "pill_class": pill_map.get(b_type, "bite-watch"),
                    "text": b_text,
                })

            facts = e.get("facts") if isinstance(e.get("facts"), dict) else {}
            text_source = str((facts or {}).get("text_source") or "heuristic").lower()
            if e.get("template_fallback") is False:
                text_source = "genai"
            cards.append({
                "time_str": time_str,
                "topic": topic,
                "headline": raw_hl,
                "card_class": card_cls,
                "topic_class": topic_cls,
                "icon": icon,
                "body": body,
                "bites": bites,
                "text_source": text_source,
                "llm_model": (facts or {}).get("llm_model"),
                "template_fallback": bool(e.get("template_fallback", text_source != "genai")),
            })

    if not cards:
        flip_txt = f"{flip:,.0f}" if flip else "unavailable"
        cards = [
            {
                "time_str": f"{now_ist.strftime('%d %b')} · 09:15 IST",
                "topic": "OPENING GAP & GEX STRUCTURE",
                "card_class": "comm-card-bullish",
                "topic_class": "topic-bullish",
                "icon": "🟢",
                "body": (
                    f"Opening print relative to the put-gamma strike ({pw_txt}) "
                    f"and the call-gamma strike ({cw_txt}). Neither strike is a floor."
                ),
                "bites": [{"type": "WATCH", "pill_class": "bite-watch", "text": "Watch whether the open holds relative to the gamma strikes. That is a map, not a squeeze."}],
            },
            {
                "time_str": f"{now_ist.strftime('%d %b')} · 11:30 IST",
                "topic": "MIDDAY VALUE AREA ROTATION",
                "card_class": "comm-card-wall",
                "topic_class": "topic-wall",
                "icon": "🟣",
                "body": f"Spot inside the session VWAP band. Call−put balance at {flip_txt}. That balance is not a hedge.",
                "bites": [{"type": "PREPARE", "pill_class": "bite-prepare", "text": "Prepare for breakout expansion if volume climax crosses 1.8x RVOL."}],
            },
            {
                "time_str": f"{now_ist.strftime('%d %b')} · 14:15 IST",
                "topic": "POWER HOUR INSTITUTIONAL SWEEP",
                "card_class": "comm-card-bullish",
                "topic_class": "topic-bullish",
                "icon": "🟢",
                "body": "Aggressive market buy delta sweeps lifting ask offers into the session close. Short covering observed on upper strikes.",
                "bites": [{"type": "ACT-IF", "pill_class": "bite-actif", "text": "Take profit on T1 long legs as spot touches upper expected move boundary."}],
            },
        ]
        # Template cards, not observations of this session: consumers must not treat them as live.
        for c in cards:
            c["is_placeholder"] = True

    return _attach_spot_sot({
        "symbol": sym,
        "phase": phase,
        "session_date": active_session_date,
        "date_badge_text": date_badge_text,
        "mode": "🟢 LIVE",
        "pinned_cache": pinned_cache,
        "pre_market": pm_state,
        "post_market": post_state,
        "cards": cards,
    }, dash, sym)


@app.get("/chart/tradingview", response_class=HTMLResponse)
async def standalone_tradingview_chart(symbol: str = "NIFTY", timeframe: str = "5m", engine: str = "gex_canvas"):
    """Standalone popout window for index chart with 1m, 5min, 15m timeframes and native GEX Canvas."""
    sym = symbol.upper()
    tf = timeframe.lower() if timeframe.lower() in ("1m", "5m", "15m") else "5m"
    eng = "gex_canvas"
    is_closed = not config.is_market_open()
    status_label = f"{tf} · EOD (CLOSED)" if is_closed else f"{tf} · LIVE"
    status_color = "#94a3b8" if is_closed else "#38bdf8"
    status_bg = "rgba(148,163,184,0.15)" if is_closed else "rgba(56,189,248,0.15)"

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>📈 {sym} GEX Index Chart ({tf}) — Cubera GEX Institutional Terminal</title>
  <link rel="stylesheet" href="/static/css/cockpit.css">
  <script src="/static/lightweight-charts.standalone.js"></script>
  <style>
    body {{
      margin: 0;
      padding: 0;
      background: #080c14;
      color: #e2e8f0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      overflow: hidden;
    }}
    #popout-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 8px 16px;
      background: #0b111e;
      border-bottom: 1px solid rgba(255, 255, 255, 0.08);
      gap: 12px;
      flex-wrap: wrap;
    }}
    .btn-group {{
      display: flex;
      align-items: center;
      gap: 5px;
      background: rgba(15, 23, 42, 0.6);
      padding: 2px 5px;
      border-radius: 6px;
      border: 1px solid rgba(255, 255, 255, 0.08);
    }}
    .tf-btn, .eng-btn {{
      background: #141f33;
      color: #94a3b8;
      border: 1px solid rgba(255, 255, 255, 0.05);
      border-radius: 4px;
      padding: 4px 10px;
      font-size: 0.75rem;
      font-weight: 700;
      cursor: pointer;
      transition: all 0.15s ease;
    }}
    .tf-btn.active, .eng-btn.active {{
      background: #0284c7;
      color: #ffffff;
      border-color: #38bdf8;
    }}
    body.theme-light {{
      background: #F4F1EA;
      color: #141413;
    }}
    body.theme-light #popout-header {{
      background: #ffffff;
      border-bottom: 1px solid rgba(0, 0, 0, 0.1);
    }}
    body.theme-light .btn-group {{
      background: #f8fafc;
      border: 1px solid rgba(0, 0, 0, 0.1);
    }}
    body.theme-light .tf-btn, body.theme-light .eng-btn {{
      background: #ffffff;
      color: #475569;
      border: 1px solid rgba(0, 0, 0, 0.1);
    }}
    body.theme-light .tf-btn.active, body.theme-light .eng-btn.active {{
      background: #0284c7;
      color: #ffffff;
      border-color: #0284c7;
    }}
    body.theme-light #popout-sym {{
      background: #ffffff !important;
      color: #0f172a !important;
      border: 1px solid #cbd5e1 !important;
    }}
    #chart-container {{
      width: 100vw;
      height: calc(100vh - 48px);
      position: relative;
    }}
  </style>
</head>
<body>
  <div id="popout-header">
    <div style="display:flex;align-items:center;gap:10px">
      <h3 style="margin:0;font-size:0.98rem;font-weight:800;color:#38bdf8">📈 {sym} GEX Index Chart</h3>
      <span id="popout-badge" style="background:{status_bg};color:{status_color};padding:2px 7px;border-radius:4px;font-size:0.72rem;font-weight:700">{status_label}</span>
    </div>

    <div style="display:flex;align-items:center;gap:10px">
      <!-- Timeframe Selector (1m, 5min, 15m) -->
      <div class="btn-group">
        <span style="font-size:0.7rem;color:#64748b;font-weight:700;padding-left:4px">TF:</span>
        <button class="tf-btn {'active' if tf == '1m' else ''}" onclick="switchTf('1m')">1m</button>
        <button class="tf-btn {'active' if tf == '5m' else ''}" onclick="switchTf('5m')">5min</button>
        <button class="tf-btn {'active' if tf == '15m' else ''}" onclick="switchTf('15m')">15m</button>
      </div>

      <!-- Engine Badge -->
      <div class="btn-group">
        <span style="font-size:0.72rem;color:#38bdf8;font-weight:750;padding:2px 6px">⚡ GEX Canvas</span>
      </div>

      <!-- Index Switcher & Fit Button -->
      <select id="popout-sym" onchange="switchSym(this.value)" style="background:#0f172a;color:#f8fafc;border:1px solid #334155;border-radius:4px;padding:4px 8px;font-size:0.75rem;font-weight:700">
        <option value="NIFTY" {'selected' if sym == 'NIFTY' else ''}>NIFTY</option>
        <option value="BANKNIFTY" {'selected' if sym == 'BANKNIFTY' else ''}>BANKNIFTY</option>
        <option value="SENSEX" {'selected' if sym == 'SENSEX' else ''}>SENSEX</option>
      </select>
      <button class="tf-btn" style="color:#38bdf8;border-color:rgba(56,189,248,0.4)" title="Fit chart view to recent candles" onclick="fitView()">🎯 Fit</button>
      <button id="btn-popout-theme" class="tf-btn" onclick="togglePopoutTheme()" title="Toggle Dark/Light Mode">🌙 Dark</button>
    </div>
  </div>

  <div id="chart-container">
    <div id="gex-mount" style="width:100%;height:100%;display:block"></div>
  </div>

  <script>
    let currentSym = "{sym}";
    let currentTf = "{tf}";
    let currentEng = "{eng}";
    function resolveThemeAlias(raw) {{
      const t = String(raw || "").trim().toLowerCase();
      if (t === "light" || t === "paper") return "light";
      if (t === "dark" || t === "ink") return "dark";
      return "";
    }}
    let currentTheme = resolveThemeAlias(localStorage.getItem("cubera_theme")) || "dark";
    let gexChart = null;
    let candleSeries = null;
    let vwapSeries = null;
    let ema9Series = null;
    let ema21Series = null;
    let cwLine = null;
    let pwLine = null;
    let flipLine = null;
    let popoutCw = 0;
    let popoutPw = 0;
    let lastCandlesCount = 0;

    function applyPopoutTheme(t) {{
      const next = resolveThemeAlias(t);
      if (!next) return;
      currentTheme = next;
      localStorage.setItem("cubera_theme", next);
      const isL = next === "light";
      document.body.classList.toggle("theme-light", isL);
      document.body.classList.toggle("theme-dark", !isL);
      const btn = document.getElementById("btn-popout-theme");
      if (btn) btn.textContent = isL ? "☀️ Light" : "🌙 Dark";
      if (gexChart) {{
        gexChart.applyOptions({{
          layout: {{ background: {{ color: isL ? "#EBE6DC" : "#0E0D0C" }}, textColor: isL ? "#5C584F" : "#B0AAA0" }},
          grid: {{ vertLines: {{ color: isL ? "rgba(20,20,19,0.06)" : "rgba(244,241,234,0.06)" }}, horzLines: {{ color: isL ? "rgba(20,20,19,0.06)" : "rgba(244,241,234,0.06)" }} }},
          rightPriceScale: {{ borderColor: isL ? "#DFDAD0" : "#2A2824" }}
        }});
      }}
    }}

    function togglePopoutTheme() {{
      applyPopoutTheme(currentTheme === "light" ? "dark" : "light");
    }}

    function renderWidget() {{
      const mount = document.getElementById("tv-mount");
      mount.innerHTML = "";
      const tvSym = currentSym === "SENSEX" ? "BSE:SENSEX" : "NSE:" + currentSym;
      const intervalMap = {{ "1m": "1", "5m": "5", "15m": "15" }};
      const interval = intervalMap[currentTf] || "5";
      const isL = currentTheme === "light";

      if (typeof TradingView !== "undefined" && TradingView.widget) {{
        try {{
          new TradingView.widget({{
            autosize: true,
            symbol: tvSym,
            interval: interval,
            timezone: "Asia/Kolkata",
            theme: isL ? "light" : "dark",
            style: "1",
            locale: "en",
            toolbar_bg: isL ? "#ffffff" : "#0c1424",
            enable_publishing: false,
            allow_symbol_change: false,
            container_id: "tv-mount",
            hide_side_toolbar: false,
            withdateranges: true,
            save_image: false,
            backgroundColor: isL ? "#ffffff" : "#080c14",
            gridColor: isL ? "rgba(15, 23, 42, 0.06)" : "rgba(56, 189, 248, 0.06)",
          }});
          return;
        }} catch(e) {{}}
      }}
      mount.innerHTML = `<iframe src="https://s.tradingview.com/widgetembed/?symbol=${{encodeURIComponent(tvSym)}}&interval=${{interval}}&theme=${{isL ? 'light' : 'dark'}}&style=1&timezone=Asia%2FKolkata&locale=en" style="width:100%;height:100%;border:none;"></iframe>`;
    }}

    async function renderGex() {{
      const mount = document.getElementById("gex-mount");
      if (!window.LightweightCharts) return;
      if (!gexChart) {{
        mount.innerHTML = "";
        const isL = currentTheme === "light";
        gexChart = window.LightweightCharts.createChart(mount, {{
          width: mount.clientWidth || window.innerWidth,
          height: mount.clientHeight || (window.innerHeight - 48),
          layout: {{ background: {{ color: isL ? "#ffffff" : "#080c14" }}, textColor: isL ? "#334155" : "#94a3b8" }},
          grid: {{ vertLines: {{ color: isL ? "rgba(15,23,42,0.06)" : "rgba(56,189,248,0.06)" }}, horzLines: {{ color: isL ? "rgba(15,23,42,0.06)" : "rgba(56,189,248,0.06)" }} }},
          crosshair: {{ mode: window.LightweightCharts.CrosshairMode.Normal }},
          rightPriceScale: {{
            borderColor: isL ? "rgba(203, 213, 225, 0.8)" : "rgba(51, 65, 85, 0.45)",
            autoScale: true,
            scaleMargins: {{ top: 0.08, bottom: 0.20 }},
          }},
          handleScale: {{
            axisPressedMouseMove: {{ time: true, price: true }},
            axisDoubleClickReset: {{ time: true, price: true }},
            mouseWheel: true,
            pinch: true,
          }},
          handleScroll: {{
            mouseWheel: false,
            pressedMouseMove: true,
            horzTouchDrag: true,
            vertTouchDrag: true,
          }},
          timeScale: {{
            timeVisible: true,
            secondsVisible: false,
            borderColor: "rgba(51, 65, 85, 0.45)",
            barSpacing: 12,
            minBarSpacing: 3,
            rightOffset: 6,
          }},
          localization: {{
            timeFormatter: (ts) => {{
              if (typeof ts === "number") {{
                const d = new Date(ts * 1000);
                return `${{String(d.getUTCHours()).padStart(2, "0")}}:${{String(d.getUTCMinutes()).padStart(2, "0")}} IST`;
              }}
              return String(ts);
            }}
          }}
        }});
        candleSeries = gexChart.addCandlestickSeries({{
          upColor: "#10b981",
          downColor: "#ef4444",
          borderVisible: true,
          borderUpColor: "#10b981",
          borderDownColor: "#ef4444",
          wickUpColor: "#10b981",
          wickDownColor: "#ef4444",
          title: "Price",
          autoscaleInfoProvider: (original) => {{
            const res = original();
            if (res !== null && res.priceRange) {{
              let min = res.priceRange.minValue;
              let max = res.priceRange.maxValue;
              const range = Math.max(max - min, 20);
              const cw = popoutCw || 0;
              const pw = popoutPw || 0;
              if (cw > 0 && cw >= min && cw <= max + range * 0.8) {{
                max = Math.max(max, cw + 10);
              }}
              if (pw > 0 && pw <= max && pw >= min - range * 0.8) {{
                min = Math.min(min, pw - 10);
              }}
              return {{
                priceRange: {{ minValue: min, maxValue: max }},
                margins: res.margins,
              }};
            }}
            return res;
          }},
        }});
        vwapSeries = gexChart.addLineSeries({{ color: "#c084fc", lineWidth: 1.5, title: "VWAP" }});
        ema9Series = gexChart.addLineSeries({{ color: "#facc15", lineWidth: 2, title: "EMA 9" }});
        ema21Series = gexChart.addLineSeries({{ color: "#38bdf8", lineWidth: 2, title: "EMA 21" }});
        window.addEventListener("resize", () => {{
          if (gexChart) gexChart.applyOptions({{ width: window.innerWidth, height: window.innerHeight - 48 }});
        }});
      }}

      try {{
        const res = await fetch(`/api/sentinel-tape?symbol=${{encodeURIComponent(currentSym)}}&timeframe=${{encodeURIComponent(currentTf)}}`);
        const data = await res.json();
        const candles = (data.bars || []).map(b => ({{ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close }}));
        candleSeries.setData(candles);
        lastCandlesCount = candles.length;
        vwapSeries.setData((data.bars || []).filter(b => b.vwap > 0).map(b => ({{ time: b.time, value: b.vwap }})));

        let k9 = 2.0 / 10.0, ema9 = candles.length > 0 ? candles[0].close : 0;
        let k21 = 2.0 / 22.0, ema21 = candles.length > 0 ? candles[0].close : 0;
        let e9Arr = [], e21Arr = [];
        for (let i = 0; i < candles.length; i++) {{
          ema9 = candles[i].close * k9 + ema9 * (1.0 - k9);
          ema21 = candles[i].close * k21 + ema21 * (1.0 - k21);
          e9Arr.push({{ time: candles[i].time, value: Math.round(ema9 * 100) / 100 }});
          e21Arr.push({{ time: candles[i].time, value: Math.round(ema21 * 100) / 100 }});
        }}
        ema9Series.setData(e9Arr);
        ema21Series.setData(e21Arr);

        if (cwLine) candleSeries.removePriceLine(cwLine);
        if (pwLine) candleSeries.removePriceLine(pwLine);
        if (flipLine) candleSeries.removePriceLine(flipLine);

        if (data.call_wall > 0) {{
          popoutCw = data.call_wall;
          cwLine = candleSeries.createPriceLine({{ price: data.call_wall, color: "#ef4444", lineWidth: 2, lineStyle: 1, title: "Call Wall" }});
        }}
        if (data.put_wall > 0) {{
          popoutPw = data.put_wall;
          pwLine = candleSeries.createPriceLine({{ price: data.put_wall, color: "#22c55e", lineWidth: 2, lineStyle: 1, title: "Put Wall" }});
        }}
        if (data.gamma_flip > 0) {{
          flipLine = candleSeries.createPriceLine({{ price: data.gamma_flip, color: "#eab308", lineWidth: 1.5, lineStyle: 2, title: "Gamma Flip" }});
        }}

        // Initial Render: Fit most recent 65 candles at a legible size
        const totalBars = candles.length;
        if (totalBars > 0) {{
          const visibleBars = Math.min(totalBars, 65);
          gexChart.timeScale().setVisibleLogicalRange({{
            from: Math.max(0, totalBars - visibleBars),
            to: totalBars + 5,
          }});
        }} else {{
          gexChart.timeScale().fitContent();
        }}
      }} catch(e) {{}}
    }}

    function fitView() {{
      if (!gexChart) return;
      try {{
        gexChart.priceScale("right").applyOptions({{ autoScale: true }});
        const totalBars = lastCandlesCount || 65;
        const visibleBars = Math.min(totalBars, 65);
        gexChart.timeScale().setVisibleLogicalRange({{
          from: Math.max(0, totalBars - visibleBars),
          to: totalBars + 5,
        }});
      }} catch(e) {{
        gexChart.timeScale().fitContent();
      }}
    }}

    function applyActiveView() {{
      const tvMount = document.getElementById("tv-mount");
      const gexMount = document.getElementById("gex-mount");
      document.getElementById("popout-badge").textContent = `${{currentTf}} · LIVE`;
      if (currentEng === "tv_widget") {{
        tvMount.style.display = "block";
        gexMount.style.display = "none";
        renderWidget();
      }} else {{
        tvMount.style.display = "none";
        gexMount.style.display = "block";
        renderGex();
      }}
      document.querySelectorAll(".tf-btn").forEach(b => {{
        b.classList.toggle("active", b.textContent.replace("min", "m") === currentTf);
      }});
      document.getElementById("btn-tv").classList.toggle("active", currentEng === "tv_widget");
      document.getElementById("btn-gex").classList.toggle("active", currentEng === "gex_canvas");
      if (window.history && window.history.replaceState) {{
        window.history.replaceState(null, null, `?symbol=${{currentSym}}&timeframe=${{currentTf}}&engine=${{currentEng}}`);
      }}
    }}

    function switchTf(tf) {{
      currentTf = tf;
      applyActiveView();
    }}

    function switchEngine(eng) {{
      currentEng = eng;
      applyActiveView();
    }}

    function switchSym(s) {{
      currentSym = s;
      applyActiveView();
    }}

    applyPopoutTheme(currentTheme);
    applyActiveView();
  </script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


@app.get("/chart/sentinel", response_class=HTMLResponse)
async def standalone_sentinel_chart(symbol: str = "NIFTY", timeframe: str = "1m", profile: str = "Full"):
    """Standalone popout window for Candlestick & CVD Flow with multi-profile support (Full, Pure, CVD, Trend)."""
    sym = symbol.upper()
    tf = timeframe.lower()
    prof = profile.capitalize() if profile.lower() in ("full", "pure", "cvd", "trend") else "Full"
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>📈 {sym} Candlestick &amp; CVD Flow — Cubera GEX Institutional Terminal</title>
  <link rel="stylesheet" href="/static/css/cockpit.css">
  <script src="/static/lightweight-charts.standalone.js"></script>
  <style>
    body {{
      margin: 0;
      padding: 0;
      background: #080c14;
      color: #e2e8f0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      overflow: hidden;
    }}
    #popout-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 8px 16px;
      background: #0b111e;
      border-bottom: 1px solid rgba(255, 255, 255, 0.08);
      gap: 12px;
      flex-wrap: wrap;
    }}
    .btn-group {{
      display: flex;
      align-items: center;
      gap: 5px;
      background: rgba(15, 23, 42, 0.6);
      padding: 2px 5px;
      border-radius: 6px;
      border: 1px solid rgba(255, 255, 255, 0.08);
    }}
    .prof-btn, .tf-btn {{
      background: #141f33;
      color: #94a3b8;
      border: 1px solid rgba(255, 255, 255, 0.08);
      padding: 4px 9px;
      border-radius: 4px;
      font-size: 0.74rem;
      cursor: pointer;
      font-weight: 700;
      transition: all 0.15s ease;
    }}
    .prof-btn:hover, .tf-btn:hover {{
      background: #1e293b;
      color: #f1f5f9;
      border-color: rgba(56, 189, 248, 0.4);
    }}
    .prof-btn.active {{
      background: #0284c7;
      color: #fff;
      border-color: #38bdf8;
      box-shadow: 0 0 8px rgba(56, 189, 248, 0.3);
    }}
    .tf-btn.active {{
      background: #0284c7;
      color: #fff;
      border-color: #38bdf8;
    }}
    #chart-mount {{
      width: 100vw;
      height: calc(100vh - 56px);
    }}
  </style>
</head>
<body>
  <div id="popout-header">
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
      <b id="popout-title" style="font-size:1.02rem;color:#38bdf8">⚡ {sym} CANDLESTICK &amp; CVD FLOW</b>
      <span id="popout-profile-badge" style="font-size:0.70rem;background:rgba(56,189,248,0.15);color:#38bdf8;padding:2px 8px;border-radius:4px;border:1px solid rgba(56,189,248,0.3);font-family:monospace;font-weight:700">⚡ {prof}</span>
      <span id="popout-quote" style="font-family:monospace;font-size:0.85rem;color:#f8fafc">Spot: ₹24,500.0</span>
      <span id="popout-time" style="font-family:monospace;font-size:0.80rem;color:#38bdf8;background:rgba(56,189,248,0.1);padding:2px 8px;border-radius:4px;border:1px solid rgba(56,189,248,0.25)">--:-- IST</span>
      <span id="popout-hud-extra" style="font-family:monospace;font-size:0.75rem;color:#94a3b8"></span>
    </div>
    <div style="display:flex;align-items:center;gap:10px">
      <div class="btn-group">
        <button class="prof-btn {'active' if prof == 'Full' else ''}" data-profile="Full" onclick="switchProfile('Full')">⚡ Full</button>
        <button class="prof-btn {'active' if prof == 'Pure' else ''}" data-profile="Pure" onclick="switchProfile('Pure')">🎯 Pure</button>
        <button class="prof-btn {'active' if prof == 'CVD' else ''}" data-profile="CVD" onclick="switchProfile('CVD')">🌊 CVD</button>
        <button class="prof-btn {'active' if prof == 'Trend' else ''}" data-profile="Trend" onclick="switchProfile('Trend')">📈 Trend</button>
      </div>
      <div class="btn-group">
        <button class="tf-btn {'active' if tf == '1m' else ''}" onclick="switchTF('1m')">1m</button>
        <button class="tf-btn {'active' if tf == '3m' else ''}" onclick="switchTF('3m')">3m</button>
        <button class="tf-btn {'active' if tf == '5m' else ''}" onclick="switchTF('5m')">5m</button>
        <button class="tf-btn {'active' if tf == '15m' else ''}" onclick="switchTF('15m')">15m</button>
        <button class="tf-btn" onclick="fitView()">⤢ Fit</button>
      </div>
    </div>
  </div>
  <div id="chart-mount"></div>

  <script>
    let currentTf = '{tf}';
    let currentProf = '{prof}';
    const sym = '{sym}';
    let chart, candleSeries, vwapSeries, up1Series, dn1Series, ema9Series, ema21Series, deltaSeries, cvdSeries;
    let callWallLine = null, putWallLine = null, gammaFlipLine = null;
    let currentCw = 0, currentPw = 0, currentFlip = 0;
    let lastBarsCount = 0;
    let initialFitDone = false;

    function initChart() {{
      const mount = document.getElementById('chart-mount');
      chart = LightweightCharts.createChart(mount, {{
        width: mount.clientWidth,
        height: mount.clientHeight,
        layout: {{
          background: {{ color: '#080c14' }},
          textColor: '#94a3b8',
        }},
        grid: {{
          vertLines: {{ color: 'rgba(255, 255, 255, 0.04)' }},
          horzLines: {{ color: 'rgba(255, 255, 255, 0.04)' }},
        }},
        crosshair: {{ mode: LightweightCharts.CrosshairMode.Normal }},
        rightPriceScale: {{
          borderColor: 'rgba(255, 255, 255, 0.1)',
          autoScale: true,
          scaleMargins: {{ top: 0.08, bottom: 0.38 }},
        }},
        handleScale: {{
          axisPressedMouseMove: {{ time: true, price: true }},
          axisDoubleClickReset: {{ time: true, price: true }},
          mouseWheel: true,
          pinch: true,
        }},
        handleScroll: {{
          mouseWheel: false,
          pressedMouseMove: true,
          horzTouchDrag: true,
          vertTouchDrag: true,
        }},
        timeScale: {{
          borderColor: 'rgba(255, 255, 255, 0.1)',
          timeVisible: true,
          secondsVisible: false,
          barSpacing: 12,
          minBarSpacing: 3,
          rightOffset: 6,
        }},
        localization: {{
          timeFormatter: (ts) => {{
            if (typeof ts === 'number') {{
              const d = new Date(ts * 1000);
              return `${{String(d.getUTCHours()).padStart(2, '0')}}:${{String(d.getUTCMinutes()).padStart(2, '0')}} IST`;
            }}
            return String(ts);
          }},
        }},
      }});

      // 1. Candlestick Series
      candleSeries = chart.addCandlestickSeries({{
        upColor: '#10b981',
        downColor: '#ef4444',
        borderVisible: true,
        borderUpColor: '#10b981',
        borderDownColor: '#ef4444',
        wickUpColor: '#10b981',
        wickDownColor: '#ef4444',
        title: 'Price',
        autoscaleInfoProvider: (original) => {{
          const res = original();
          if (res !== null && res.priceRange) {{
            let min = res.priceRange.minValue;
            let max = res.priceRange.maxValue;
            const range = Math.max(max - min, 20);
            if (currentCw > 0 && currentCw >= min && currentCw <= max + range * 0.8) {{
              max = Math.max(max, currentCw + 10);
            }}
            if (currentPw > 0 && currentPw <= max && currentPw >= min - range * 0.8) {{
              min = Math.min(min, currentPw - 10);
            }}
            return {{
              priceRange: {{ minValue: min, maxValue: max }},
              margins: res.margins,
            }};
          }}
          return res;
        }},
      }});

      // 2. Session VWAP & Envelopes
      vwapSeries = chart.addLineSeries({{
        color: '#c084fc',
        lineWidth: 1.5,
        title: 'VWAP',
      }});
      up1Series = chart.addLineSeries({{
        color: 'rgba(192, 132, 252, 0.45)',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle ? LightweightCharts.LineStyle.Dashed : 2,
        title: '+1σ',
      }});
      dn1Series = chart.addLineSeries({{
        color: 'rgba(192, 132, 252, 0.45)',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle ? LightweightCharts.LineStyle.Dashed : 2,
        title: '-1σ',
      }});

      // 3. EMA 9 & 21 Ribbon
      ema9Series = chart.addLineSeries({{
        color: '#facc15',
        lineWidth: 2,
        title: 'EMA 9',
      }});
      ema21Series = chart.addLineSeries({{
        color: '#38bdf8',
        lineWidth: 2,
        title: 'EMA 21',
      }});

      // 4. Volume Delta Histogram Subplot
      deltaSeries = chart.addHistogramSeries({{
        priceFormat: {{ type: 'volume' }},
        priceScaleId: 'delta_pane',
        title: 'Δ Vol',
      }});
      chart.priceScale('delta_pane').applyOptions({{
        scaleMargins: {{ top: 0.85, bottom: 0 }},
      }});

      // 5. Cumulative Volume Delta (CVD) Line Subplot
      cvdSeries = chart.addLineSeries({{
        color: '#06b6d4',
        lineWidth: 2,
        priceScaleId: 'cvd_pane',
        title: 'CVD',
      }});
      chart.priceScale('cvd_pane').applyOptions({{
        scaleMargins: {{ top: 0.68, bottom: 0.02 }},
        borderColor: 'rgba(56, 189, 248, 0.3)',
      }});

      // Crosshair Move Subscriber
      chart.subscribeCrosshairMove((param) => {{
        if (!param || !param.time) return;
        const ts = typeof param.time === 'number' ? param.time : param.time.timestamp;
        if (ts) {{
          const dt = new Date(ts * 1000);
          const tEl = document.getElementById('popout-time');
          if (tEl) tEl.textContent = `${{String(dt.getUTCHours()).padStart(2, '0')}}:${{String(dt.getUTCMinutes()).padStart(2, '0')}} IST`;
        }}
        if (param.seriesData && candleSeries) {{
          const c = param.seriesData.get(candleSeries);
          const v = vwapSeries ? param.seriesData.get(vwapSeries) : null;
          const d = deltaSeries ? param.seriesData.get(deltaSeries) : null;
          const cv = cvdSeries ? param.seriesData.get(cvdSeries) : null;

          if (c) {{
            const qEl = document.getElementById('popout-quote');
            if (qEl) qEl.textContent = `O: ₹${{c.open.toFixed(1)}} H: ₹${{c.high.toFixed(1)}} L: ₹${{c.low.toFixed(1)}} C: ₹${{c.close.toFixed(1)}}`;
          }}
          const hudExtra = document.getElementById('popout-hud-extra');
          if (hudExtra) {{
            let parts = [];
            if (v && v.value != null) parts.push(`VWAP: ₹${{v.value.toFixed(1)}}`);
            if (d && d.value != null) parts.push(`Δ: ${{(d.value || 0).toLocaleString('en-IN')}}`);
            if (cv && cv.value != null) parts.push(`CVD: ${{cv.value >= 0 ? '+' : ''}}${{Math.round(cv.value).toLocaleString('en-IN')}}`);
            hudExtra.textContent = parts.join(' | ');
          }}
        }}
      }});

      window.addEventListener('resize', () => {{
        chart.applyOptions({{ width: mount.clientWidth, height: mount.clientHeight }});
      }});
      loadData();
    }}

    function switchProfile(profile) {{
      currentProf = profile;
      document.querySelectorAll('.prof-btn').forEach(b => {{
        b.classList.toggle('active', b.dataset.profile.toLowerCase() === profile.toLowerCase());
      }});

      const profTitle = {{
        'Full': '⚡ Full OrderFlow',
        'Pure': '🎯 Pure Price',
        'CVD': '🌊 CVD Focus',
        'Trend': '📈 Trend Follower'
      }}[profile] || '⚡ Full OrderFlow';
      const pBadge = document.getElementById('popout-profile-badge');
      if (pBadge) pBadge.textContent = profTitle;

      if (!chart) return;

      if (profile === 'Pure') {{
        // Pure Price: ONLY candles + Call Wall + Put Wall
        if (candleSeries) candleSeries.applyOptions({{ visible: true }});
        if (vwapSeries) vwapSeries.applyOptions({{ visible: false }});
        if (up1Series) up1Series.applyOptions({{ visible: false }});
        if (dn1Series) dn1Series.applyOptions({{ visible: false }});
        if (ema9Series) ema9Series.applyOptions({{ visible: false }});
        if (ema21Series) ema21Series.applyOptions({{ visible: false }});
        if (cvdSeries) cvdSeries.applyOptions({{ visible: false }});
        if (deltaSeries) deltaSeries.applyOptions({{ visible: false }});
        chart.priceScale('right').applyOptions({{ scaleMargins: {{ top: 0.1, bottom: 0.1 }} }});
      }} else if (profile === 'CVD') {{
        // CVD Focus: Candles + VWAP + GEX Walls + Prominent CVD Subplot
        if (candleSeries) candleSeries.applyOptions({{ visible: true }});
        if (vwapSeries) vwapSeries.applyOptions({{ visible: true }});
        if (up1Series) up1Series.applyOptions({{ visible: false }});
        if (dn1Series) dn1Series.applyOptions({{ visible: false }});
        if (ema9Series) ema9Series.applyOptions({{ visible: false }});
        if (ema21Series) ema21Series.applyOptions({{ visible: false }});
        if (cvdSeries) cvdSeries.applyOptions({{ visible: true, lineWidth: 3 }});
        if (deltaSeries) deltaSeries.applyOptions({{ visible: false }});
        chart.priceScale('right').applyOptions({{ scaleMargins: {{ top: 0.08, bottom: 0.38 }} }});
        chart.priceScale('cvd_pane').applyOptions({{ scaleMargins: {{ top: 0.65, bottom: 0.02 }} }});
      }} else if (profile === 'Trend') {{
        // Trend Follower: Candles + EMA 9 & 21 Ribbon + VWAP & Envelopes + Delta Volume
        if (candleSeries) candleSeries.applyOptions({{ visible: true }});
        if (vwapSeries) vwapSeries.applyOptions({{ visible: true }});
        if (up1Series) up1Series.applyOptions({{ visible: true }});
        if (dn1Series) dn1Series.applyOptions({{ visible: true }});
        if (ema9Series) ema9Series.applyOptions({{ visible: true, lineWidth: 2 }});
        if (ema21Series) ema21Series.applyOptions({{ visible: true, lineWidth: 2 }});
        if (cvdSeries) cvdSeries.applyOptions({{ visible: false }});
        if (deltaSeries) deltaSeries.applyOptions({{ visible: true }});
        chart.priceScale('right').applyOptions({{ scaleMargins: {{ top: 0.10, bottom: 0.25 }} }});
        chart.priceScale('delta_pane').applyOptions({{ scaleMargins: {{ top: 0.80, bottom: 0 }} }});
      }} else {{
        // Full OrderFlow: Everything active
        if (candleSeries) candleSeries.applyOptions({{ visible: true }});
        if (vwapSeries) vwapSeries.applyOptions({{ visible: true }});
        if (up1Series) up1Series.applyOptions({{ visible: true }});
        if (dn1Series) dn1Series.applyOptions({{ visible: true }});
        if (ema9Series) ema9Series.applyOptions({{ visible: true, lineWidth: 1.5 }});
        if (ema21Series) ema21Series.applyOptions({{ visible: true, lineWidth: 1.5 }});
        if (cvdSeries) cvdSeries.applyOptions({{ visible: true, lineWidth: 2 }});
        if (deltaSeries) deltaSeries.applyOptions({{ visible: true }});
        chart.priceScale('right').applyOptions({{ scaleMargins: {{ top: 0.08, bottom: 0.38 }} }});
        chart.priceScale('cvd_pane').applyOptions({{ scaleMargins: {{ top: 0.68, bottom: 0.02 }} }});
        chart.priceScale('delta_pane').applyOptions({{ scaleMargins: {{ top: 0.86, bottom: 0 }} }});
      }}
    }}

    function computeEMA(candles, period) {{
      if (!candles || candles.length === 0) return [];
      const k = 2.0 / (period + 1.0);
      let ema = candles[0].close;
      const res = [];
      for (let i = 0; i < candles.length; i++) {{
        const c = candles[i];
        ema = c.close * k + ema * (1.0 - k);
        res.push({{ time: c.time, value: parseFloat(ema.toFixed(1)) }});
      }}
      return res;
    }}

    async function loadData() {{
      try {{
        const res = await fetch(`/api/sentinel-tape?symbol=${{sym}}&timeframe=${{currentTf}}`);
        const data = await res.json();
        const bars = data.bars || data.candles || [];
        if (!bars || bars.length === 0) return;

        currentCw = parseFloat(data.call_wall || 0);
        currentPw = parseFloat(data.put_wall || 0);
        currentFlip = parseFloat(data.gamma_flip || 0);

        const candleData = bars.map(b => ({{ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close }}));
        candleSeries.setData(candleData);
        lastBarsCount = candleData.length;
        if (!initialFitDone && candleData.length > 0) {{
          initialFitDone = true;
          const totalBars = candleData.length;
          const visibleBars = Math.min(totalBars, 65);
          chart.timeScale().setVisibleLogicalRange({{
            from: Math.max(0, totalBars - visibleBars),
            to: totalBars + 5,
          }});
        }}

        if (vwapSeries) vwapSeries.setData(bars.filter(b => b.vwap != null).map(b => ({{ time: b.time, value: b.vwap }})));
        if (up1Series) up1Series.setData(bars.filter(b => b.up1 != null).map(b => ({{ time: b.time, value: b.up1 }})));
        if (dn1Series) dn1Series.setData(bars.filter(b => b.dn1 != null).map(b => ({{ time: b.time, value: b.dn1 }})));

        const ema9Data = (data.ema9 && data.ema9.length) ? data.ema9 : computeEMA(candleData, 9);
        const ema21Data = (data.ema21 && data.ema21.length) ? data.ema21 : computeEMA(candleData, 21);
        if (ema9Series) ema9Series.setData(ema9Data);
        if (ema21Series) ema21Series.setData(ema21Data);

        if (deltaSeries) {{
          deltaSeries.setData(bars.map(b => ({{
            time: b.time,
            value: Math.abs(b.delta || 0),
            color: (b.delta || 0) >= 0 ? "rgba(34, 197, 94, 0.65)" : "rgba(239, 68, 68, 0.65)",
          }})));
        }}

        if (cvdSeries) {{
          cvdSeries.setData(bars.map(b => ({{ time: b.time, value: b.cvd || 0 }})));
        }}

        // GEX Walls
        if (callWallLine) {{ try {{ candleSeries.removePriceLine(callWallLine); }} catch (e) {{}} callWallLine = null; }}
        if (putWallLine) {{ try {{ candleSeries.removePriceLine(putWallLine); }} catch (e) {{}} putWallLine = null; }}
        if (gammaFlipLine) {{ try {{ candleSeries.removePriceLine(gammaFlipLine); }} catch (e) {{}} gammaFlipLine = null; }}

        if (currentCw > 0) {{
          callWallLine = candleSeries.createPriceLine({{
            price: currentCw,
            color: '#ef4444',
            lineWidth: 2,
            lineStyle: LightweightCharts.LineStyle ? LightweightCharts.LineStyle.Dashed : 2,
            axisLabelVisible: true,
            title: `Call Wall ${{Math.round(currentCw).toLocaleString('en-IN')}}`,
          }});
        }}
        if (currentPw > 0) {{
          putWallLine = candleSeries.createPriceLine({{
            price: currentPw,
            color: '#22c55e',
            lineWidth: 2,
            lineStyle: LightweightCharts.LineStyle ? LightweightCharts.LineStyle.Dashed : 2,
            axisLabelVisible: true,
            title: `Put Wall ${{Math.round(currentPw).toLocaleString('en-IN')}}`,
          }});
        }}
        if (currentFlip > 0) {{
          gammaFlipLine = candleSeries.createPriceLine({{
            price: currentFlip,
            color: '#eab308',
            lineWidth: 1.5,
            lineStyle: LightweightCharts.LineStyle ? LightweightCharts.LineStyle.Dotted : 1,
            axisLabelVisible: true,
            title: `Gamma Flip ${{Math.round(currentFlip).toLocaleString('en-IN')}}`,
          }});
        }}

        // Markers
        if (data.signals && data.signals.length) {{
          const markers = [];
          data.signals.forEach((s, idx) => {{
            const sigIdx = Math.max(0, candleData.length - 1 - (idx * 6));
            if (candleData[sigIdx]) {{
              markers.push({{
                time: candleData[sigIdx].time,
                position: s.category === "BEARISH" ? "aboveBar" : "belowBar",
                color: s.category === "BULLISH" ? "#10b981" : (s.category === "BEARISH" ? "#ef4444" : "#f59e0b"),
                shape: s.category === "BEARISH" ? "arrowDown" : "arrowUp",
                text: `${{s.type || s.category}} (${{s.score}})`,
              }});
            }}
          }});
          markers.sort((a, b) => a.time - b.time);
          try {{ candleSeries.setMarkers(markers); }} catch (e) {{}}
        }}

        const last = bars[bars.length - 1];
        document.getElementById('popout-quote').textContent = `Spot: ₹${{last.close.toLocaleString('en-IN', {{minimumFractionDigits: 1}})}}`;

        // Apply current profile rules
        switchProfile(currentProf);
      }} catch (e) {{
        console.error('Error fetching tape data:', e);
      }}
    }}

    function switchTF(newTf) {{
      currentTf = newTf;
      initialFitDone = false;
      document.querySelectorAll('.tf-btn').forEach(b => {{
        b.classList.toggle('active', b.textContent === newTf);
      }});
      loadData();
    }}

    function fitView() {{
      if (!chart) return;
      try {{
        chart.priceScale("right").applyOptions({{ autoScale: true }});
        const totalBars = lastBarsCount || 65;
        const visibleBars = Math.min(totalBars, 65);
        chart.timeScale().setVisibleLogicalRange({{
          from: Math.max(0, totalBars - visibleBars),
          to: totalBars + 5,
        }});
      }} catch (e) {{
        chart.timeScale().fitContent();
      }}
    }}

    window.onload = () => {{
      initChart();
      setInterval(loadData, 2000);
    }};
  </script>
</body>
</html>"""
    return HTMLResponse(content=html_content)


# --------------------------------------------------------------------------
# WebSocket Telemetry Stream
# --------------------------------------------------------------------------
@app.websocket("/ws/telemetry")
@app.websocket("/ws/live")
async def websocket_telemetry(websocket: WebSocket, symbol: Optional[str] = None):
    """Real-time streaming WebSocket connection broadcasting 1s live telemetry ticks."""
    await ws_manager.connect(websocket)
    client_sym = (symbol or _ACTIVE_STATE["symbol"]).upper()
    client_win = _norm_window_key(_ACTIVE_STATE.get("window") or "current_week")
    log.info("WebSocket client connected to /ws/telemetry (symbol: %s window: %s)", client_sym, client_win)
    
    active_sym_box = [client_sym]
    active_win_box = [client_win]
    ob_inst_box = ["FUT"]
    fp_inst_box = ["FUT"]
    fp_bin_box: list[float | None] = [None]
    sym_changed_event = asyncio.Event()

    async def _sync_ws_window():
        try:
            from app.ws_spot_feed import set_active_window
            set_active_window(active_sym_box[0], active_win_box[0])
        except Exception:
            pass

    await _sync_ws_window()

    async def listen_for_client_messages():
        try:
            while True:
                msg = await websocket.receive_text()
                try:
                    data = json.loads(msg)
                    if isinstance(data, dict):
                        changed = False
                        new_sym = data.get("symbol")
                        if new_sym and new_sym.upper() in ("NIFTY", "BANKNIFTY", "SENSEX"):
                            if active_sym_box[0] != new_sym.upper():
                                active_sym_box[0] = new_sym.upper()
                                changed = True
                        new_win = data.get("window")
                        if new_win:
                            norm = _norm_window_key(str(new_win))
                            if active_win_box[0] != norm:
                                active_win_box[0] = norm
                                changed = True
                        new_ob = data.get("ob_instrument")
                        if new_ob and str(new_ob).upper() in ("FUT", "ATM_CE", "ATM_PE"):
                            if ob_inst_box[0] != str(new_ob).upper():
                                ob_inst_box[0] = str(new_ob).upper()
                                changed = True
                        new_fp = data.get("fp_instrument")
                        if new_fp and str(new_fp).upper() in ("FUT", "ATM_CE", "ATM_PE"):
                            if fp_inst_box[0] != str(new_fp).upper():
                                fp_inst_box[0] = str(new_fp).upper()
                                changed = True
                        if "fp_bin_pts" in data:
                            try:
                                bp_v = float(data["fp_bin_pts"]) if data["fp_bin_pts"] else None
                            except (TypeError, ValueError):
                                bp_v = None
                            if fp_bin_box[0] != bp_v:
                                fp_bin_box[0] = bp_v
                                changed = True
                        if changed:
                            await _sync_ws_window()
                            sym_changed_event.set()
                            log.info(
                                "WebSocket client subscription → %s / %s",
                                active_sym_box[0], active_win_box[0],
                            )
                except Exception:
                    pass
        except Exception:
            pass

    listener_task = asyncio.create_task(listen_for_client_messages())

    try:
        last_sig = None
        last_sym = None
        last_win = None
        last_send = 0.0
        latest_bar_dict = None
        client_prev_spot: dict[str, float] = {}
        snap_cache: dict[str, tuple[float, Any]] = {}
        while True:
            sym = active_sym_box[0]
            win = active_win_box[0]
            if sym != last_sym or win != last_win:
                last_sig = None
                last_sym = sym
                last_win = win
                last_send = 0.0

            is_live = config.is_market_open()
            spot_ingest = bool(config.is_spot_ingest_open())

            from app.spot_ticker import latest_quote
            from app.live_fetcher import latest as chain_latest
            quote = latest_quote(sym)
            pub = chain_latest(sym, win) or {}
            # Clone published book — never paint walls from a mutating store object.
            dash = _clone_dash_for_read(pub.get("data")) if pub.get("data") is not None else None
            lv = getattr(dash, "levels", None) if dash is not None else None

            snap = None
            # EXTERNAL serve: quote memory is empty while the published book still
            # has levels — still load ingest SQLite LTP so the header is not held.
            need_snap = (quote is None) and (is_live or spot_ingest or lv is None)
            if need_snap:
                now_mono = time.monotonic()
                cached_snap = snap_cache.get(sym)
                cache_ttl = 1.0 if (is_live or spot_ingest) else 5.0
                if cached_snap is not None and (now_mono - cached_snap[0]) < cache_ttl:
                    snap = cached_snap[1]
                else:
                    from data.market_snapshot import get_snapshot
                    snap = await asyncio.to_thread(get_snapshot, sym)
                    snap_cache[sym] = (now_mono, snap)

            def _ws_px(val):
                try:
                    n = float(val)
                except (TypeError, ValueError):
                    return None
                if n != n or n <= 0:
                    return None
                return n

            chain_vix = None
            iv = getattr(dash, "india_vix", None) if dash is not None else None
            if isinstance(iv, dict):
                chain_vix = iv.get("last")

            # Parse spots through _ws_px so a mangled quote/chain value cannot
            # throw and tear down this client's telemetry socket.
            quote_px = _ws_px((quote or {}).get("spot")) if quote else None
            levels_px = _ws_px(getattr(lv, "spot", None)) if lv is not None else None
            snap_px = _ws_px((snap or {}).get("spot")) if snap else None
            spot_source = None
            spot_stale = False
            try:
                spot_held_s = float(getattr(dash, "spot_held_s", 0) or 0) if dash is not None else 0.0
            except (TypeError, ValueError):
                spot_held_s = 0.0
            quote_live = quote_px is not None
            ingest_quote_live = (
                (not quote_live)
                and snap_px is not None
                and (is_live or spot_ingest)
                and _ingest_snapshot_quote_fresh(snap)
            )
            if quote_live:
                spot = float(quote_px)
                spot_source = "quote"
                fut = _ws_px(quote.get("fut_px")) or _ws_px(getattr(lv, "future_price", None) if lv is not None else None)
                vix_last = _ws_px(quote.get("vix")) or _ws_px(chain_vix) or _ws_px((snap or {}).get("vix"))
                try:
                    vix_pct = float(quote["vix_chg"]) if quote.get("vix_chg") is not None else None
                except (TypeError, ValueError):
                    vix_pct = None
                real_vix = {"last": vix_last, "change": None, "pct_change": vix_pct}
                # Chain-held flag still rides along so the client can de-weight geometry.
                spot_stale = bool(getattr(dash, "spot_stale", False)) if dash is not None else False
            elif ingest_quote_live:
                # Ingest-persisted WS tick — live quote path on EXTERNAL serve.
                spot = float(snap_px)
                spot_source = "quote"
                spot_stale = False
                fut = _ws_px(getattr(lv, "future_price", None) if lv is not None else None)
                real_vix = {
                    "last": _ws_px((snap or {}).get("vix")) or _ws_px(chain_vix),
                    "change": None,
                    "pct_change": None,
                }
            elif levels_px is not None:
                # No quote: this is the published book print, not a live LTP.
                spot = float(levels_px)
                spot_source = "chain"
                spot_stale = True if is_live else bool(getattr(dash, "spot_stale", False))
                fut = _ws_px(getattr(lv, "future_price", None))
                real_vix = {"last": _ws_px(chain_vix), "change": None, "pct_change": None}
            elif snap_px is not None:
                spot = float(snap_px)
                spot_source = "snapshot"
                spot_stale = True if is_live else False
                fut = None
                real_vix = {"last": _ws_px(snap.get("vix")), "change": None, "pct_change": None}
            else:
                await asyncio.sleep(0.25)
                continue

            basis = (fut - spot) if (fut is not None and spot > 0) else None
            # Walls/flip: published chain book only. SQLite KPI rows are a different
            # book and must not paint the header when the live chain is missing.
            cw = float(getattr(lv, "call_wall", 0) or 0) if lv is not None else 0.0
            pw = float(getattr(lv, "put_wall", 0) or 0) if lv is not None else 0.0
            flip = _extract_active_gamma_flip(dash, sym) if dash is not None else None
            chain_spot = _extract_chain_spot(dash) if dash is not None else 0.0

            now_t = time.time()

            if is_live:
                rec_quotes = _live_rec_quotes(sym, spot, win)
                opt_sig = tuple(
                    (q.get("rec_id"), q.get("ltp"), q.get("target_1"), q.get("stop_loss"))
                    for q in rec_quotes
                )
                # Wall-cross edges require a live quote lane. Chain-held prints must
                # never fire call/put wall toasts during a quote gap.
                wall_event = None
                if (quote_live or ingest_quote_live) and not spot_stale:
                    prev_spot = client_prev_spot.get(sym)
                    if prev_spot is not None:
                        if cw and prev_spot < cw <= spot:
                            wall_event = "call_wall_cross"
                        elif pw and prev_spot > pw >= spot:
                            wall_event = "put_wall_cross"
                    client_prev_spot[sym] = spot
                blast_live = None
                try:
                    from app.blast_ticks import live_state as _blast_live_state
                    blast_live = _blast_live_state(sym)
                except Exception:
                    blast_live = None
                cross_ep = (blast_live or {}).get("last_cross", {}) or {}
                cross_sig = cross_ep.get("epoch") if isinstance(cross_ep, dict) else None
                orderbook_tip = None
                try:
                    from app.orderbook_tape import latest_orderbook_tip
                    orderbook_tip = latest_orderbook_tip(sym, ob_inst_box[0], window=win)
                except Exception:
                    orderbook_tip = None
                ob_sig = (
                    (orderbook_tip or {}).get("ts_epoch"),
                    (orderbook_tip or {}).get("is_live"),
                    (orderbook_tip or {}).get("tot_buy_qty"),
                    (orderbook_tip or {}).get("tot_sell_qty"),
                )
                footprint_tip = None
                try:
                    from app.footprint import latest_footprint_tip
                    footprint_tip = latest_footprint_tip(sym, fp_inst_box[0], bin_pts=fp_bin_box[0], window=win)
                except Exception:
                    footprint_tip = None
                fp_bar = (footprint_tip or {}).get("bar") or {}
                fp_sig = (fp_bar.get("bar_ts"), fp_bar.get("tot_vol"), fp_bar.get("delta"), (footprint_tip or {}).get("is_live"))
                sig = (
                    round(spot, 1),
                    None if fut is None else round(fut, 1),
                    int(cw or 0),
                    int(pw or 0),
                    opt_sig,
                    wall_event,
                    cross_sig,
                    ob_sig,
                    fp_sig,
                    spot_source,
                    spot_stale,
                )
                if sig == last_sig and (now_t - last_send) < _WS_HEARTBEAT_S:
                    await asyncio.sleep(_WS_LIVE_SLEEP_S)
                    continue
                tick_payload = {
                    "type": "TICK",
                    "timestamp": now_t,
                    "ist_time": _fmt_ist_clock(),
                    "symbol": sym,
                    "spot": spot,
                    "chain_spot": chain_spot if chain_spot > 0 else None,
                    "spot_source": spot_source,
                    "spot_stale": spot_stale,
                    "spot_held_s": round(spot_held_s, 1) if spot_held_s > 0 else 0.0,
                    "future_price": fut,
                    "basis": basis,
                    "india_vix": real_vix,
                    "call_wall": cw,
                    "put_wall": pw,
                    "gamma_flip": flip,
                    "is_market_open": True,
                    "feed_mode": "LIVE_WEBSOCKET",
                    "latest_bar": latest_bar_dict,
                    "rec_quotes": rec_quotes,
                    "wall_event": wall_event,
                    "blast_live": blast_live,
                    "orderbook_tip": orderbook_tip,
                    "footprint_tip": footprint_tip,
                }
                await asyncio.wait_for(websocket.send_json(tick_payload), timeout=1.0)
                last_sig = sig
                last_send = now_t
                await asyncio.sleep(_WS_LIVE_SLEEP_S)
            else:
                # Off-market hours: calm STATUS heartbeat (no fake TICKs, zero quote flickering)
                status_payload = {
                    "type": "STATUS",
                    "timestamp": time.time(),
                    "ist_time": _fmt_ist_clock(),
                    "symbol": sym,
                    "spot": spot,
                    "chain_spot": chain_spot if chain_spot > 0 else None,
                    "spot_source": spot_source,
                    "spot_stale": spot_stale,
                    "spot_held_s": round(spot_held_s, 1) if spot_held_s > 0 else 0.0,
                    "future_price": fut,
                    "basis": basis,
                    "india_vix": real_vix,
                    "call_wall": cw,
                    "put_wall": pw,
                    "gamma_flip": flip,
                    "is_market_open": False,
                    "feed_mode": "OFFLINE_AUTOSWITCH",
                }
                await websocket.send_json(status_payload)
                try:
                    await asyncio.wait_for(sym_changed_event.wait(), timeout=15.0)
                except asyncio.TimeoutError:
                    pass
                sym_changed_event.clear()
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    except Exception as exc:
        log.warning("WebSocket error: %s", exc)
    finally:
        listener_task.cancel()
        ws_manager.disconnect(websocket)
        log.info("WebSocket client disconnected from /ws/telemetry")


# Mount static assets
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_REPORT_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REPORTS_DIR = ROOT_DIR / "data" / "journal" / "reports"


@app.get("/api/reports")
def list_session_reports():
    """Index of written session reports, newest first."""
    items = []
    if _REPORTS_DIR.is_dir():
        for path in sorted(_REPORTS_DIR.glob("*.json"), reverse=True):
            if not _REPORT_DATE.match(path.stem):
                continue
            summary = "Session report"
            try:
                summary = json.loads(path.read_text(encoding="utf-8")).get("summary") or summary
            except (OSError, json.JSONDecodeError):
                pass
            items.append({
                "date": path.stem,
                "href": f"/reports/{path.stem}",
                "summary": summary,
            })
    return {"reports": items}


@app.get("/reports/{session_date}")
def session_report_page(session_date: str):
    """One written session report."""
    if not _REPORT_DATE.match(session_date):
        raise HTTPException(status_code=404, detail="Report not found")
    path = _REPORTS_DIR / f"{session_date}.html"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Report not found")
    return FileResponse(path, media_type="text/html")


@app.get("/api/health")
async def health_check(ready: int = 0):
    """Liveness + deep readiness.

    Default: always 200 with ``status=ok`` (CD liveness) plus a ``readiness``
    block (chain age, spot age, feed age, circuit state).

    ``?ready=1``: HTTP 503 when the F&O session is open and probes fail, so
    operator / load-balancer readiness checks can fail loud.
    """
    from datetime import datetime
    from fastapi.responses import JSONResponse
    from app.readiness import build_readiness

    now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    market_open = bool(config.is_market_open())
    readiness = build_readiness(market_open=market_open)
    body = {
        "status": "ok" if (not market_open or readiness.get("ready")) else "degraded",
        "app": "Cubera GEX Cockpit",
        "version": APP_VERSION,
        "env": os.environ.get("ENV_MODE", "production"),
        "timestamp": now_ist,
        "market_open": market_open,
        "data_source": config.DATA_SOURCE,
        # Checkout that loaded this process (not getcwd). Topology falls back
        # here when lsof stalls (10 Dec: LIVE|topology.unverified).
        "repo_root": str(Path(__file__).resolve().parent),
        "ready": bool(readiness.get("ready")),
        "readiness": readiness,
    }
    if int(ready or 0) == 1 and market_open and not readiness.get("ready"):
        body["status"] = "not_ready"
        return JSONResponse(body, status_code=503)
    return body


# --------------------------------------------------------------------------
# Documentation & Manuals Library
# --------------------------------------------------------------------------
DOCS_MAP = {
    "user_guide": {
        "title": "📖 Master User Guide & Manual",
        "file": "docs/USER_GUIDE.md",
        "badge": "Master User Guide",
    },
    "orderflow_guide": {
        "title": "⚡ OrderFlow Sentinel Stream — Signals Field Guide",
        "file": "docs/orderflow-signals-guide.md",
        "badge": "Microstructure Sentinel v2.0",
    },
    "gex_playbook": {
        "title": "🗺️ Indian GEX Playbook & Research Manual",
        "file": "docs/gamma-blast-research.md",
        "badge": "Indian Market Mode (SCSP)",
    },
    "gamma_blast_scoring_guide": {
        "title": "⚡ Gamma-Blast Scoring — Live Card & True-vs-Fake Grade",
        "file": "docs/gamma-blast-scoring-guide.md",
        "badge": "Expiry Blast Score (Map + Risk)",
    },
    "wall_chase_guide": {
        "title": "🏃 Wall-Chase Momentum — Successive Breaks & Tape Watch",
        "file": "docs/wall-chase-momentum-guide.md",
        "badge": "Wall Chase × Tape (Map + Watch)",
    },
    "participant_guide": {
        "title": "🧭 Participant Open Interest & Institutional Drift",
        "file": "docs/participant-oi.md",
        "badge": "FII / Pro / Client Flow",
    },
    "signal_efficiency_guide": {
        "title": "📈 Signal Efficiency Analytics & Performance Guide",
        "file": "docs/signal-efficiency-guide.md",
        "badge": "Statistical Edge & MFE/MAE",
    },
    "data_dictionary": {
        "title": "📊 Data Dictionary & Quantitative Calculation Reference",
        "file": "docs/data-dictionary-and-calculations.md",
        "badge": "WebSocket & REST Telemetry",
    },
    "options_strategies_guide": {
        "title": "🎯 Options Recommendation Strategies & Alpha Playbook",
        "file": "docs/options-recommendation-strategies-guide.md",
        "badge": "Institutional Execution Engine",
    },
    "pre_post_market_guide": {
        "title": "🌅 Pre/Post-Market Microstructure & Recommendations Lifecycle Guide",
        "file": "docs/pre-post-market-and-recommendations-guide.md",
        "badge": "Pre-Bell Alpha & CAS 15:40",
    },
    "options_analytics_guide": {
        "title": "🔬 Options Analytics & Microstructure Intelligence Guide (IOAS v3.0)",
        "file": "docs/options-analytics-guide.md",
        "badge": "IOAS v3.0 Microstructure",
    },
    "target_engine_guide": {
        "title": "🎯 Target Engine — Scenario & Repricing Suite Technical Guide",
        "file": "docs/target-engine-guide.md",
        "badge": "Target Engine v1.0",
    },
    "market_intelligence_guide": {
        "title": "🧭 Market Intelligence: Sectorial Performance & News Sentiment Guide",
        "file": "docs/market-intelligence-guide.md",
        "badge": "Sector Breadth & Catalysts",
    },
    "session_commentary_guide": {
        "title": "🎙️ Session Commentary & Suggestion Bites Guide",
        "file": "docs/session-commentary-guide.md",
        "badge": "Narrative Engine v1.0",
    },
    "decisive_go_playbook": {
        "title": "🎯 Decisive GO — Trader Playbook",
        "file": "docs/decisive-go-playbook.md",
        "badge": "FIRE / SCOUT / HOLD Operator Guide",
    },
}


def render_guide_html(doc_id: str) -> HTMLResponse:
    doc_info = DOCS_MAP.get(doc_id)
    if not doc_info:
        doc_id = "user_guide"
        doc_info = DOCS_MAP[doc_id]

    doc_path = ROOT_DIR / doc_info["file"]
    content = ""
    if doc_path.exists():
        content = doc_path.read_text(encoding="utf-8")
    else:
        content = f"# {doc_info['title']}\n\nDocumentation file `{doc_info['file']}` not found on server."

    options_html = "".join([
        f'<option value="{k}" {"selected" if k == doc_id else ""}>{v["title"]}</option>'
        for k, v in DOCS_MAP.items()
    ])

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{doc_info['title']} — Cubera Institutional Reference</title>
  <link rel="stylesheet" href="/static/css/cockpit.css">
  <script src="/static/marked.min.js"></script>
  <style>
    body {{
      background: var(--bg, #090d16);
      color: var(--ink, #f8fafc);
      font-family: var(--font-sans, system-ui, -apple-system, sans-serif);
      margin: 0;
      padding: 0;
      line-height: 1.6;
    }}
    .doc-viewer-wrap {{
      max-width: 1040px;
      margin: 0 auto;
      padding: 24px 20px 80px;
    }}
    .doc-top-bar {{
      position: sticky;
      top: 0;
      z-index: 100;
      background: rgba(15, 23, 42, 0.95);
      backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--line, #1e293b);
      padding: 12px 24px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 16px;
    }}
    .doc-brand {{
      font-weight: 850;
      font-size: 1.05rem;
      color: var(--spark, #38bdf8);
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .doc-header-card {{
      background: var(--surface, #0f172a);
      border: 1px solid var(--line, #1e293b);
      border-radius: 10px;
      padding: 20px 24px;
      margin-bottom: 24px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 14px;
    }}
    .doc-badge {{
      display: inline-block;
      font-size: 0.72rem;
      font-weight: 750;
      text-transform: uppercase;
      color: var(--spark, #38bdf8);
      background: rgba(56, 189, 248, 0.12);
      border: 1px solid rgba(56, 189, 248, 0.3);
      padding: 3px 10px;
      border-radius: 6px;
      margin-bottom: 6px;
    }}
    .doc-content-card {{
      background: var(--surface, #0f172a);
      border: 1px solid var(--line, #1e293b);
      border-radius: 10px;
      padding: 32px 36px;
      box-shadow: 0 10px 30px rgba(0,0,0,0.3);
    }}
    .markdown-body h1 {{
      font-size: 1.8rem;
      font-weight: 850;
      color: #f8fafc;
      border-bottom: 1px solid var(--line, #1e293b);
      padding-bottom: 12px;
      margin-top: 0;
    }}
    .markdown-body h2 {{
      font-size: 1.35rem;
      font-weight: 800;
      color: var(--spark, #38bdf8);
      border-bottom: 1px solid rgba(255,255,255,0.06);
      padding-bottom: 8px;
      margin-top: 28px;
    }}
    .markdown-body h3 {{
      font-size: 1.15rem;
      font-weight: 750;
      color: #e2e8f0;
      margin-top: 22px;
    }}
    .markdown-body p, .markdown-body li {{
      font-size: 0.92rem;
      color: #cbd5e1;
      line-height: 1.68;
    }}
    .markdown-body ul, .markdown-body ol {{
      padding-left: 24px;
    }}
    .markdown-body code {{
      font-family: var(--mono, monospace);
      font-size: 0.85em;
      background: rgba(0,0,0,0.35);
      border: 1px solid rgba(255,255,255,0.08);
      padding: 2px 6px;
      border-radius: 4px;
      color: var(--spark, #38bdf8);
    }}
    .markdown-body pre {{
      background: #020617;
      border: 1px solid var(--line, #1e293b);
      border-radius: 8px;
      padding: 16px;
      overflow-x: auto;
    }}
    .markdown-body pre code {{
      background: transparent;
      border: none;
      padding: 0;
      color: #e2e8f0;
      font-size: 0.86rem;
    }}
    .markdown-body table {{
      width: 100%;
      border-collapse: collapse;
      margin: 18px 0;
      font-size: 0.84rem;
    }}
    .markdown-body th {{
      background: var(--surface-2, #1e293b);
      border: 1px solid var(--line, #334155);
      padding: 8px 12px;
      text-align: left;
      font-weight: 750;
      color: var(--spark, #38bdf8);
    }}
    .markdown-body td {{
      border: 1px solid var(--line, #334155);
      padding: 8px 12px;
      color: #cbd5e1;
    }}
    .markdown-body tr:nth-child(even) td {{
      background: rgba(255,255,255,0.015);
    }}
    .markdown-body blockquote {{
      margin: 16px 0;
      padding: 10px 18px;
      background: rgba(56, 189, 248, 0.05);
      border-left: 4px solid var(--spark, #38bdf8);
      border-radius: 0 6px 6px 0;
      color: #e2e8f0;
    }}
    .doc-nav-select {{
      background: var(--surface-2, #1e293b);
      border: 1px solid var(--line, #334155);
      color: var(--ink, #f8fafc);
      padding: 6px 12px;
      border-radius: 6px;
      font-size: 0.82rem;
      font-weight: 600;
      cursor: pointer;
    }}
  </style>
</head>
<body>
  <div class="doc-top-bar">
    <div class="doc-brand">
      <span>⚡ CUBERA GEX</span>
      <span style="font-size:0.75rem;color:var(--ink-mute, #94a3b8);font-weight:600">Documentation &amp; Manuals Library</span>
    </div>
    <div style="display:flex;align-items:center;gap:12px">
      <label style="font-size:0.74rem;color:var(--ink-mute, #94a3b8);font-weight:700">Quick Guide Jump:</label>
      <select class="doc-nav-select" onchange="window.location.href='/guide/' + this.value">
        {options_html}
      </select>
      <a href="/" class="btn btn-primary" style="font-size:0.76rem;text-decoration:none;padding:6px 14px">🎯 Return to Cockpit</a>
    </div>
  </div>

  <div class="doc-viewer-wrap">
    <div class="doc-header-card">
      <div>
        <span class="doc-badge">{doc_info['badge']}</span>
        <h1 style="font-size:1.4rem;font-weight:850;margin:0;color:#f8fafc">{doc_info['title']}</h1>
        <div style="font-size:0.76rem;color:var(--ink-mute, #94a3b8);margin-top:4px">
          Source: <code style="font-family:var(--mono, monospace)">{doc_info['file']}</code> &nbsp;·&nbsp; Institutional Architecture Reference
        </div>
      </div>
      <div style="display:flex;gap:8px">
        <button class="btn btn-secondary" onclick="window.print()" style="font-size:0.74rem">🖨️ Print / PDF</button>
      </div>
    </div>

    <div class="doc-content-card">
      <div id="guide-content" class="markdown-body">
        Loading guide content...
      </div>
    </div>
  </div>

  <script>
    const rawContent = {json.dumps(content)};
    document.addEventListener("DOMContentLoaded", function() {{
      const target = document.getElementById("guide-content");
      if (typeof marked !== "undefined" && marked.parse) {{
        target.innerHTML = marked.parse(rawContent);
      }} else {{
        target.innerHTML = "<pre style='white-space:pre-wrap;font-family:inherit'>" + rawContent + "</pre>";
      }}
    }});
  </script>
</body>
</html>"""
    return HTMLResponse(content=html)


@app.get("/guide/{guide_id}")
@app.get("/manuals/{guide_id}")
async def get_guide(guide_id: str):
    """Serve formatted HTML documentation page for the requested guide."""
    return render_guide_html(guide_id)


@app.get("/api/docs/{guide_id}")
async def get_doc_api(guide_id: str):
    """API endpoint providing raw documentation metadata and content."""
    if guide_id == "list":
        return {
            "guides": [
                {"id": k, "title": v["title"], "badge": v["badge"], "file": v["file"]}
                for k, v in DOCS_MAP.items()
            ]
        }
    if guide_id not in DOCS_MAP:
        raise HTTPException(status_code=404, detail=f"Guide '{guide_id}' not found.")
    info = DOCS_MAP[guide_id]
    doc_path = ROOT_DIR / info["file"]
    content = doc_path.read_text(encoding="utf-8") if doc_path.exists() else ""
    return {
        "id": guide_id,
        "title": info["title"],
        "badge": info["badge"],
        "file": info["file"],
        "content": content,
    }


@app.get("/")
async def root(view: Optional[str] = None):
    """Serve the single-page application entry point or documentation view."""
    if view and view in DOCS_MAP:
        return render_guide_html(view)

    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return JSONResponse(
            status_code=503,
            content={"error": "UI assets initializing. index.html not yet written."},
        )
    return FileResponse(index_file)


@app.get("/lite")
async def lite_app():
    """Serve Cubera GEX Lite — Home + per-index minimal cockpits."""
    lite_file = STATIC_DIR / "lite.html"
    if not lite_file.exists():
        return JSONResponse(
            status_code=503,
            content={"error": "UI assets initializing. lite.html not yet written."},
        )
    return FileResponse(lite_file)


@app.get("/workflow")
@app.get("/workflow/")
async def workflow_redirect():
    """Redirect bare /workflow URLs to the cockpit Workflow Engine hash tab."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/#workflow")


@app.get("/workflow/guide")
async def workflow_guide_page():
    """Serve the standalone plain-English Workflow Engine Operator Guide."""
    guide_file = STATIC_DIR / "workflow_guide.html"
    if not guide_file.exists():
        return JSONResponse(
            status_code=404,
            content={"error": "workflow_guide.html not found."},
        )
    return FileResponse(guide_file)


# --------------------------------------------------------------------------
# Workflow Engine Router (isolated decision-support tab, /api/workflow/*)
# Skip mounting when running as ingest-only process (COCKPIT_ROLE=ingest)
# so importing boot_broker_ingest_lanes never constructs WorkflowStore.
# --------------------------------------------------------------------------
if getattr(config, "WORKFLOW_ENGINE_ENABLED", True) and os.environ.get("COCKPIT_ROLE", "").lower() != "ingest":
    try:
        from workflow import CockpitWorkflowAdapter as _WFAdapter, IntradayWorkflowEngine as _WFEngine, WorkflowStore as _WFStore
        from workflow.models import IndexSymbol as _WFIndexSymbol
        from workflow.router import create_workflow_router as _create_workflow_router
        import threading as _wf_threading, time as _wf_time

        _wf_store = _WFStore()
        _wf_engine = _WFEngine(store=_wf_store)
        _wf_adapter = _WFAdapter(_wf_engine)
        app.include_router(_create_workflow_router(engine=_wf_engine, adapter=_wf_adapter))

        def _workflow_bg_loop() -> None:
            from datetime import datetime as _wf_dt, timedelta as _wf_td, timezone as _wf_tz
            _wf_ist = _wf_tz(_wf_td(hours=5, minutes=30))
            _wf_was_open = False
            _wf_final_done_date = None
            _wf_last_warn: dict[str, float] = {}
            _wf_boot_checked = False
            _wf_first_pass = True
            while True:
                if _wf_first_pass:
                    _wf_first_pass = False
                else:
                    _wf_time.sleep(60)
                try:
                    _now_ist = _wf_dt.now(_wf_ist)
                    _is_open = bool(config.is_spot_ingest_open())
                    _today = _now_ist.date()
                    if not _is_open:
                        # Handle both normal 15:40 close AND post-15:40 restart EOD catch-up on trading days
                        _past_close_today = (
                            not _wf_boot_checked
                            and _now_ist.weekday() < 5
                            and (_now_ist.hour * 60 + _now_ist.minute) >= getattr(config, "FNO_CLOSE_MIN", 15 * 60 + 40)
                        )
                        _wf_boot_checked = True
                        if (_wf_was_open or _past_close_today) and _wf_final_done_date != _today:
                            _wf_was_open = False
                            _wf_final_done_date = _today
                        else:
                            continue
                    else:
                        _wf_boot_checked = True
                        _wf_was_open = True
                    for _sym in config.INDICES.keys():
                        try:
                            _wf_adapter.refresh_symbol(_sym)
                            _wf_engine.clear_refresh_error(_WFIndexSymbol(_sym), _now_ist)
                        except Exception as _sym_exc:
                            try:
                                _wf_engine.record_refresh_error(_WFIndexSymbol(_sym), str(_sym_exc))
                            except Exception:
                                pass
                            _now_t = _wf_time.time()
                            if _now_t - _wf_last_warn.get(_sym, 0.0) >= 300.0:
                                _wf_last_warn[_sym] = _now_t
                                log.warning("Workflow refresh failed for %s: %s", _sym, _sym_exc)
                except Exception as _loop_exc:
                    _now_t = _wf_time.time()
                    if _now_t - _wf_last_warn.get("_loop", 0.0) >= 300.0:
                        _wf_last_warn["_loop"] = _now_t
                        log.warning("Workflow bg loop error: %s", _loop_exc)

        @app.on_event("startup")
        def _start_workflow_bg_once() -> None:
            # Start ONLY inside uvicorn's active ASGI app startup (never in __main__ pre-import!)
            if not getattr(app.state, "wf_bg_started", False):
                app.state.wf_bg_started = True
                _wf_thread = _wf_threading.Thread(target=_workflow_bg_loop, name="workflow_bg", daemon=True)
                _wf_thread.start()
                log.info("Started Workflow Engine background loop (60s) on active app instance")

        log.info("Mounted Workflow Engine router at /api/workflow/*")
    except Exception as _wf_exc:
        log.warning("Workflow Engine router failed to mount: %s", _wf_exc)


# --------------------------------------------------------------------------
# Main Entry Point
# --------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Cubera GEX Cockpit Web Server")
    parser.add_argument("--port", type=int, default=8640, help="Port to bind (default: 8640)")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Host interface (default: 0.0.0.0)")
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for development")
    parser.add_argument("--dev", action="store_true", help="Explicitly run in development mode")
    args = parser.parse_args()

    os.environ["COCKPIT_PORT"] = str(args.port)
    os.environ.setdefault("COCKPIT_ENV", "prod" if args.port == 8640 else "dev")
    # Prod 8640: hard watchdog (execv on stall). Dev 8650: soft log-only so
    # stalls are visible before they surprise a promote. Explicit env wins.
    if args.port == 8640 and not args.dev and not args.reload:
        os.environ["COCKPIT_WATCHDOG"] = "1"
    elif args.port != 8640 or args.dev:
        os.environ.setdefault("COCKPIT_WATCHDOG", "soft")

    is_dev = args.dev or args.reload or (args.port != 8640)
    if is_dev:
        os.environ["ENV_MODE"] = "development"
    else:
        os.environ.setdefault("ENV_MODE", "production")

    # 23-Nov split-brain: :8640 was bound from the DEV checkout while cron
    # wrote into the prod worktree. Refuse unless explicitly overridden.
    if (
        args.port == 8640
        and not args.dev
        and not args.reload
        and os.environ.get("COCKPIT_ALLOW_DEV_ON_8640") != "1"
    ):
        root = Path(__file__).resolve().parent
        if root.name != "cubera-gex-cockpit-prod":
            log.error(
                "Refusing to bind :8640 from %s — start run_prod.sh from "
                "cubera-gex-cockpit-prod (or set COCKPIT_ALLOW_DEV_ON_8640=1).",
                root,
            )
            raise SystemExit(2)

    # Pre-bind port check: if another process already holds this port, exit
    # BEFORE uvicorn triggers FastAPI @app.on_event("startup") (25-Nov: a
    # duplicate supervisor loop logged 28,776 process.started + lane rows/day
    # before crashing on Errno 48).
    if not args.reload:
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as _probe:
            _probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                _probe.bind((args.host, args.port))
            except OSError as exc:
                log.error(
                    "Port %s:%d already in use (%s) — exiting before app startup.",
                    args.host,
                    args.port,
                    exc,
                )
                raise SystemExit(1)

    # Reloader change notices fire on every SQLite WAL and log write; keep them quiet.
    logging.getLogger("watchfiles.main").setLevel(logging.WARNING)
    log.info(
        "Starting Cubera GEX Cockpit [%s] v%s on http://%s:%d (reload=%s)",
        os.environ["ENV_MODE"].upper(),
        APP_VERSION,
        args.host,
        args.port,
        args.reload,
    )
    if getattr(sys, "frozen", False):
        # A string import makes uvicorn look for web_server.py on disk.
        uvicorn.run(app, host=args.host, port=args.port, reload=False, log_level="info")
    else:
        uvicorn.run(
            "web_server:app",
            host=args.host,
            port=args.port,
            reload=args.reload,
            reload_excludes=["*.db", "*.db-*", "*.db-wal", "*.db-shm", "data/*", "logs/*", "*.log", "*.jsonl"],
            log_level="info",
        )


if __name__ == "__main__":
    main()

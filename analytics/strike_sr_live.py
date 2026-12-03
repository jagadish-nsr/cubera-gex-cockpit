"""Evaluate cash-index strike S/R on closed bars and persist + alert."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import config
from analytics.strike_reject_sr import (
    CountedReject,
    OhlcBar,
    StrikeSrLevel,
    detect_strike_sr,
    level_broken_by_path,
)
from data.journal import strike_sr_store as store

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
# Dedup promote/tier alerts on latest closed 5m tip — break checks always run.
_LAST_PROMOTE_EVAL: dict[str, str] = {}


def _bars_to_ohlc(bars: list[Any]) -> list[OhlcBar]:
    out: list[OhlcBar] = []
    for b in bars:
        try:
            # Skip incomplete HTF buckets (partial 5m/15m).
            if bool(getattr(b, "incomplete", False)):
                continue
            ts = b.start_ts
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=IST)
            out.append(
                OhlcBar(
                    start_ts=ts,
                    open=float(b.open),
                    high=float(b.high),
                    low=float(b.low),
                    close=float(b.close),
                )
            )
        except Exception:
            continue
    out.sort(key=lambda x: x.start_ts)
    return out


def _parse_reject_ts(raw: Any, session_date: str) -> datetime | None:
    if raw is None:
        return None
    try:
        s = str(raw).strip()
        if "T" in s:
            ts = datetime.fromisoformat(s.replace("Z", "+00:00"))
        elif len(s) <= 5:
            ts = datetime.fromisoformat(f"{session_date}T{s}:00+05:30")
        else:
            ts = datetime.fromisoformat(s)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=IST)
        return ts
    except ValueError:
        return None


def _expire_prior_session_actives(sym: str, today: str) -> int:
    """Prior-day active levels must not paint as live S/R."""
    n = 0
    for prev in store.list_active_levels(sym, include_broken_today=False, session_date=None):
        sd = prev.get("session_date") or ""
        if sd and sd < today and (prev.get("status") or "") == "active":
            store.mark_status(
                sym,
                float(prev["strike"]),
                prev["kind"],
                sd,
                "expired",
                invalidate_ts=datetime.now(IST).isoformat(),
            )
            n += 1
    return n


def _reject_time_sources(prev: dict[str, Any]) -> list[Any]:
    """Prefer ISO stamps (meta / raw); fall back to HH:MM for older rows."""
    meta = prev.get("meta") if isinstance(prev.get("meta"), dict) else {}
    for key in ("reject_ts_iso", "reject_times_hhmm"):
        vals = meta.get(key)
        if isinstance(vals, list) and vals:
            return list(vals)
    return list(prev.get("reject_times") or [])


def _apply_breaks(sym: str, b5: list[OhlcBar]) -> int:
    broken = 0
    for prev in store.list_active_levels(sym, include_broken_today=False, session_date="today"):
        rejects: list[CountedReject] = []
        session_date = prev.get("session_date") or ""
        for t in _reject_time_sources(prev):
            ts = _parse_reject_ts(t, session_date)
            if ts is None:
                continue
            rejects.append(
                CountedReject(
                    ts=ts,
                    kind=prev["kind"],
                    trend="DOWN",
                    confirm_5m_ts=ts,
                    ohlc=(0.0, 0.0, 0.0, 0.0),
                )
            )
        if not rejects:
            log.warning(
                "strike_sr: cannot break-check %s %.0f — no parseable reject times",
                sym,
                float(prev.get("strike") or 0),
            )
            continue
        fake = StrikeSrLevel(
            symbol=sym,
            strike=float(prev["strike"]),
            kind=prev["kind"],
            side=prev.get("side") or "R",
            tier=prev.get("tier") or "PROMOTE",
            reject_count=int(prev.get("reject_count") or 0),
            rejects=rejects,
            session_date=session_date,
            status="active",
        )
        if level_broken_by_path(fake, b5):
            store.mark_status(
                sym,
                float(prev["strike"]),
                prev["kind"],
                session_date,
                "broken",
                invalidate_ts=datetime.now(IST).isoformat(),
            )
            broken += 1
    return broken


def evaluate_symbol_cash_sr(
    symbol: str,
    *,
    spot: float | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Run detector on cash Sentinel bars for ``symbol`` (NIFTY/BANKNIFTY/SENSEX).

    Never auto-populate from futures sync — cash bars only.
    """
    sym = config.index_key(symbol)
    from sentinel.storage.db import list_recent_bars

    # Critical: _auto_populate=False — never let ensure_sentinel_session_data
    # write futures OHLC into cash instrument ids.
    bars_5 = list_recent_bars(sym, timeframe="5m", limit=120, session_only=True, _auto_populate=False)
    bars_15 = list_recent_bars(sym, timeframe="15m", limit=80, session_only=True, _auto_populate=False)
    # Prefer synthesizing HTF from cash 1m when stored 5m/15m are empty/incomplete
    if len(bars_5 or []) < 6 or len(bars_15 or []) < 4:
        bars_1m = list_recent_bars(sym, timeframe="1m", limit=500, session_only=True, _auto_populate=False)
        from sentinel.engine.aggregator import aggregate_bars
        if bars_1m:
            bars_5 = [b for b in aggregate_bars(list(bars_1m), target_minutes=5) if not getattr(b, "incomplete", False)]
            bars_15 = [b for b in aggregate_bars(list(bars_1m), target_minutes=15) if not getattr(b, "incomplete", False)]

    b5 = _bars_to_ohlc(list(bars_5 or []))
    b15 = _bars_to_ohlc(list(bars_15 or []))
    if len(b5) < 6:
        return {"symbol": sym, "levels": [], "alerts": [], "reason": "insufficient_cash_bars"}

    today = datetime.now(IST).strftime("%Y-%m-%d")
    try:
        _expire_prior_session_actives(sym, today)
    except Exception:
        log.debug("strike_sr expire prior failed", exc_info=True)

    # Break checks every call (every closed 5m) — not gated on 15m tip.
    try:
        _apply_breaks(sym, b5)
    except Exception:
        log.debug("strike_sr break apply failed", exc_info=True)

    ref_spot = float(spot) if spot and spot > 0 else float(b5[-1].close)

    # Idea lifecycle every 5m close (target / 1-strike-against inval / paper close).
    idea_events: list[dict] = []
    try:
        from analytics.strike_sr_ideas import evaluate_ideas_lifecycle

        idea_events = evaluate_ideas_lifecycle(sym, spot=ref_spot)
    except Exception:
        log.debug("strike_sr ideas lifecycle failed", exc_info=True)

    tip5 = b5[-1].start_ts.isoformat()
    run_promote = force or _LAST_PROMOTE_EVAL.get(sym) != tip5
    if not run_promote:
        return {
            "symbol": sym,
            "levels": [],
            "alerts": [],
            "ideas": [],
            "idea_events": idea_events,
            "reason": "breaks_only",
            "spot": ref_spot,
        }
    _LAST_PROMOTE_EVAL[sym] = tip5

    if len(b15) < 4:
        return {
            "symbol": sym,
            "levels": [],
            "alerts": [],
            "ideas": [],
            "idea_events": idea_events,
            "reason": "insufficient_15m",
            "spot": ref_spot,
        }

    levels = detect_strike_sr(sym, b5, b15, spot=ref_spot)
    alerts: list[dict] = []
    minted: list[dict] = []

    existing = {
        (float(x["strike"]), x["kind"], x.get("session_date")): x
        for x in store.list_active_levels(sym, session_date="today")
    }

    for lv in levels:
        payload = lv.to_dict(spot=ref_spot)
        # Persist HH:MM for UI + ISO for break parsing
        payload["reject_ts"] = [r.ts.isoformat() for r in lv.rejects]
        payload["reject_times"] = [r.ts.strftime("%H:%M") for r in lv.rejects]
        payload["meta"] = {
            "reject_ts_iso": payload["reject_ts"],
            "reject_times_hhmm": payload["reject_times"],
        }
        payload["invalidate_ts"] = None  # clear prior break stamp on re-promote
        key = (lv.strike, lv.kind, lv.session_date)
        prev = existing.get(key)
        store.upsert_level(payload)
        prev_tier = (prev or {}).get("tier")
        prev_n = int((prev or {}).get("reject_count") or 0)
        newly = prev is None or lv.tier != prev_tier or lv.reject_count > prev_n
        if newly:
            msg = (
                f"{sym} {int(lv.strike)} → {lv.tier} "
                f"({lv.reject_count}× wick reject, {lv.side})"
            )
            if lv.tier == "GOLD+" and lv.max_pullback_steps >= 2:
                msg += f" after {lv.max_pullback_steps:.1f}-step pullback"
            eid = store.record_alert(
                symbol=sym,
                strike=lv.strike,
                tier=lv.tier,
                side=lv.side,
                message=msg,
                event_id=(
                    f"sr_{sym}_{int(lv.strike)}_{lv.tier}_{lv.session_date}_"
                    f"{lv.reject_count}_{lv.rejects[-1].ts.strftime('%H%M')}"
                ),
            )
            alerts.append({"event_id": eid, "message": msg, "tier": lv.tier, "strike": lv.strike})
        # Mint / refresh fade idea when spot is near the level (auto paper optional).
        try:
            from analytics.strike_sr_ideas import mint_idea_for_level

            idea = mint_idea_for_level(payload, spot=ref_spot)
            if idea and newly:
                minted.append(idea)
                alerts.append({
                    "event_id": f"idea_{idea['idea_id']}",
                    "message": (
                        f"{sym} idea {int(idea['opt_strike'])}{idea['opt_type']} "
                        f"fade {idea['sr_side']} · tgt {int(idea['spot_target'])} "
                        f"inval {int(idea['spot_invalidation'])}"
                        + (f" · paper {idea['paper_trade_id']}" if idea.get("paper_trade_id") else "")
                    ),
                    "tier": idea.get("tier"),
                    "strike": idea.get("sr_strike"),
                })
        except Exception:
            log.debug("strike_sr idea mint failed", exc_info=True)

    try:
        store.prune_old_sessions()
    except Exception:
        log.debug("strike_sr prune failed", exc_info=True)

    return {
        "symbol": sym,
        "spot": ref_spot,
        "levels": [lv.to_dict(spot=ref_spot) for lv in levels],
        "alerts": alerts,
        "ideas": minted,
        "idea_events": idea_events,
    }

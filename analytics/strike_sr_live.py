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
    mitigation_after_ts,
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


def _reject_time_sources(prev: dict[str, Any]) -> list[Any]:
    """Prefer ISO stamps (meta / raw); fall back to HH:MM for older rows."""
    meta = prev.get("meta") if isinstance(prev.get("meta"), dict) else {}
    for key in ("reject_ts_iso", "reject_times_hhmm"):
        vals = meta.get(key)
        if isinstance(vals, list) and vals:
            return list(vals)
    return list(prev.get("reject_times") or [])


HIST_15M_LIMIT = 400  # ~16 sessions of 25 completed 15m bars (retention is 10 sessions)


def _mitigation_bars(sym: str, today_15m: list[OhlcBar]) -> list[OhlcBar]:
    """Completed cash 15m bars across stored sessions, today's (maybe synthesized) bars on top.

    Carried levels / FVGs / POCs must be checked against every stored bar since they were
    formed, not just today's session: a run or fill during downtime is caught as soon as
    its bars are in the store. Days with no stored bars are surfaced as UNCHECKED by the
    ladder (see ``level_ledger.unchecked_days``), never assumed quiet.
    """
    from sentinel.storage.db import list_recent_bars

    merged: dict[datetime, OhlcBar] = {}
    try:
        hist = list_recent_bars(
            sym, timeframe="15m", limit=HIST_15M_LIMIT, session_only=False, _auto_populate=False
        )
        for b in _bars_to_ohlc(list(hist or [])):
            merged[b.start_ts] = b
    except Exception:
        log.debug("strike_sr history bars failed", exc_info=True)
    for b in today_15m:
        merged[b.start_ts] = b
    # Pre-open (09:00-09:14) and post-close buckets are not continuous trading: they must
    # never sweep, run or fill anything. The first bar that can mitigate is 09:15.
    from analytics.level_ledger import session_bars

    return sorted(session_bars(list(merged.values())), key=lambda x: x.start_ts)


def _apply_fvgs(sym: str, b15: list[OhlcBar], fill_bars: list[OhlcBar] | None = None) -> int:
    """Record new 15m FVGs (from ``b15``) and mark ACTIVE ones FILLED.

    ``fill_bars`` (default ``b15``) may span several sessions so a carried FVG that traded
    filled while unwatched is closed as soon as its bars are stored.
    """
    from analytics.fvg import detect_fvgs, fill_ts

    fill_bars = b15 if fill_bars is None else fill_bars
    step = float(config.strike_step_for(sym))
    for z in detect_fvgs(b15, step):
        store.upsert_fvg(
            symbol=sym,
            direction=z["direction"],
            zone_low=z["zone_low"],
            zone_high=z["zone_high"],
            session_date=z["session_date"],
            formed_ts=z["formed_ts"],
        )
    filled = 0
    for row in store.list_fvgs(sym, statuses=("active",)):
        formed = _parse_reject_ts(row.get("formed_ts"), row.get("session_date") or "")
        if formed is None:
            continue
        ft = fill_ts(
            row["direction"], float(row["zone_low"]), float(row["zone_high"]), formed, fill_bars
        )
        if ft:
            store.mark_fvg_filled(int(row["id"]), ft)
            filled += 1
    return filled


def _apply_obs(sym: str, b15: list[OhlcBar], fill_bars: list[OhlcBar] | None = None) -> int:
    """Record new 15m order blocks (impulse bar of an FVG) and mark ACTIVE ones FILLED."""
    from analytics.order_block import detect_order_blocks, fill_ts

    fill_bars = b15 if fill_bars is None else fill_bars
    step = float(config.strike_step_for(sym))
    for z in detect_order_blocks(b15, step):
        store.upsert_ob(
            symbol=sym,
            direction=z["direction"],
            zone_low=z["zone_low"],
            zone_high=z["zone_high"],
            session_date=z["session_date"],
            formed_ts=z["formed_ts"],
            impulse_ts=z.get("impulse_ts"),
        )
    filled = 0
    for row in store.list_obs(sym, statuses=("active",)):
        formed = _parse_reject_ts(row.get("formed_ts"), row.get("session_date") or "")
        if formed is None:
            continue
        ft = fill_ts(
            row["direction"], float(row["zone_low"]), float(row["zone_high"]), formed, fill_bars
        )
        if ft:
            store.mark_ob_filled(int(row["id"]), ft)
            filled += 1
    return filled


def _last_reject_ts(prev: dict[str, Any]) -> datetime | None:
    """Latest counted reject, advanced past a 45m bucket's interior for mitigation."""
    session_date = prev.get("session_date") or ""
    meta = prev.get("meta") if isinstance(prev.get("meta"), dict) else {}
    tfs = list(meta.get("reject_tfs") or prev.get("reject_tfs") or [])
    paired: list[tuple[datetime, str]] = []
    for i, raw in enumerate(_reject_time_sources(prev)):
        ts = _parse_reject_ts(raw, session_date)
        if ts is None:
            continue
        tf = str(tfs[i]) if i < len(tfs) else (str(tfs[-1]) if tfs else "15m")
        paired.append((ts, tf))
    if not paired:
        return None
    last_ts, last_tf = max(paired, key=lambda x: x[0])
    return mitigation_after_ts(last_ts, last_tf)


def _apply_breaks(
    sym: str,
    b15: list[OhlcBar],
    counted: dict[tuple[float, str, str], datetime] | None = None,
) -> int:
    """Sweep/run mitigation on every ACTIVE level (all sessions) from completed 15m bars.

    Levels stay ACTIVE across sessions until swept or run (see level_ledger).

    ``counted`` maps (strike, kind, session_date) -> timestamp of the latest reject the
    detector currently counts for that level. A wick bar the detector counts as a reject
    extends the level (tier up); it must not also mitigate it, so the mitigation scan starts
    after the later of the stored and the detector's last counted reject. Only a wick-through
    bar that is NOT a counted reject sweeps the level.
    """
    from analytics.level_ledger import classify_mitigation, origin_for_kind

    counted = counted or {}
    step = float(config.strike_step_for(sym))
    n = 0
    try:
        from analytics.level_ledger import heal_out_of_session_level_mitigations

        heal_out_of_session_level_mitigations(sym)
    except Exception:
        log.debug("strike_sr level heal failed", exc_info=True)
    for prev in store.list_active_levels(sym, include_broken_today=False, session_date=None):
        session_date = prev.get("session_date") or ""
        last = _last_reject_ts(prev)
        if last is None:
            log.warning(
                "strike_sr: cannot mitigation-check %s %.0f — no parseable reject times",
                sym,
                float(prev.get("strike") or 0),
            )
            continue
        det_last = counted.get((float(prev["strike"]), str(prev["kind"]), session_date))
        if det_last is not None and det_last > last:
            last = det_last
        res = classify_mitigation(
            float(prev["strike"]), origin_for_kind(prev["kind"]), b15, step, after_ts=last
        )
        if res and res["status"] in ("run", "swept"):
            store.mark_status(
                sym,
                float(prev["strike"]),
                prev["kind"],
                session_date,
                res["status"],
                invalidate_ts=res["ts"],
            )
            n += 1
            continue
        want = res["ts"] if res else None  # possible RUN flag; level stays ACTIVE
        if (prev.get("pending_run_ts") or None) != want:
            store.set_level_pending(
                sym, float(prev["strike"]), prev["kind"], session_date, want
            )
    return n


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

    from analytics.level_ledger import session_bars

    # session_only on the store is date-only: a stored/synthesized 09:00 pre-open bucket can
    # still arrive. Rejects, FVGs and mitigation must all ignore it.
    b5 = session_bars(_bars_to_ohlc(list(bars_5 or [])))
    b15 = session_bars(_bars_to_ohlc(list(bars_15 or [])))
    if len(b5) < 6:
        return {"symbol": sym, "levels": [], "alerts": [], "reason": "insufficient_cash_bars"}

    ref_spot = float(spot) if spot and spot > 0 else float(b5[-1].close)

    # POC + Structural TPO/VP ledger: capture once per closed 5m tip (sealed prior levels persist as ACTIVE).
    try:
        from analytics.level_ledger import capture_pocs_throttled, capture_structural_levels_throttled

        tip_iso = b5[-1].start_ts.isoformat()
        capture_pocs_throttled(sym, ref_spot, tip_iso)
        capture_structural_levels_throttled(sym, ref_spot, tip_iso)
    except Exception:
        log.debug("strike_sr poc/structural capture failed", exc_info=True)

    # Detector output for today's session, computed once: the counted rejects tell the
    # mitigation scan which wick bars extend a level instead of sweeping it.
    levels: list[StrikeSrLevel] = []
    counted: dict[tuple[float, str, str], datetime] = {}
    if len(b15) >= 4:
        levels = detect_strike_sr(sym, b5, b15, spot=ref_spot)
        counted = {}
        for lv in levels:
            last_r = max(lv.rejects, key=lambda r: r.ts)
            counted[(lv.strike, lv.kind, lv.session_date)] = mitigation_after_ts(
                last_r.ts, last_r.timeframe
            )

    # Mitigation (sweep/run on completed 15m) every call — levels + POCs + FVG fills, over
    # every stored session so carried items are checked against all bars since formation.
    mit_bars = _mitigation_bars(sym, b15)
    try:
        _apply_breaks(sym, mit_bars, counted)
    except Exception:
        log.debug("strike_sr mitigation apply failed", exc_info=True)
    try:
        from analytics.level_ledger import apply_poc_mitigation, apply_structural_mitigation

        apply_poc_mitigation(sym, mit_bars)
        apply_structural_mitigation(sym, mit_bars)
    except Exception:
        log.debug("strike_sr poc/structural mitigation failed", exc_info=True)
    try:
        _apply_fvgs(sym, b15, mit_bars)
    except Exception:
        log.debug("strike_sr fvg apply failed", exc_info=True)
    try:
        _apply_obs(sym, b15, mit_bars)
    except Exception:
        log.debug("strike_sr ob apply failed", exc_info=True)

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

    alerts: list[dict] = []
    minted: list[dict] = []

    existing = {
        (float(x["strike"]), x["kind"], x.get("session_date")): x
        for x in store.list_active_levels(sym, session_date="today")
    }

    from analytics.strike_sr_ideas import TIER_RANK

    # Highest tier first: when two opposite fades share one strike box, the stronger mints.
    for lv in sorted(levels, key=lambda x: -TIER_RANK.get(str(x.tier), 0)):
        # A swept/run level stays mitigated: the stateless detector must not resurrect it.
        prev_row = existing.get((lv.strike, lv.kind, lv.session_date))
        if prev_row and (prev_row.get("status") or "active") in store.TERMINAL_STATUSES:
            mit_ts = _parse_reject_ts(prev_row.get("invalidate_ts"), lv.session_date)
            if mit_ts is None or lv.rejects[-1].ts <= mit_ts:
                continue  # no reject newer than the mitigation bar
        payload = lv.to_dict(spot=ref_spot)
        # Persist HH:MM for UI + ISO for break parsing
        payload["reject_ts"] = [r.ts.isoformat() for r in lv.rejects]
        payload["reject_times"] = [r.ts.strftime("%H:%M") for r in lv.rejects]
        payload["meta"] = {
            "reject_ts_iso": payload["reject_ts"],
            "reject_times_hhmm": payload["reject_times"],
            "reject_tfs": [r.timeframe for r in lv.rejects],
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
        from app.archive_manager import daily_archive_prune_lock

        with daily_archive_prune_lock(blocking=False) as acquired:
            if not acquired:
                log.info("strike_sr/orderflow prune skipped — daily archive lock busy")
            else:
                try:
                    store.prune_old_sessions()
                except Exception:
                    log.warning("strike_sr prune failed", exc_info=True)
                try:
                    from app.orderbook_tape import prune_old_tape
                    from app.footprint import prune_old_footprints

                    prune_old_tape()
                    prune_old_footprints()
                except Exception:
                    log.warning("orderflow tape/footprint prune failed", exc_info=True)
    except Exception:
        log.warning("strike_sr/orderflow prune gate failed", exc_info=True)

    return {
        "symbol": sym,
        "spot": ref_spot,
        "levels": [lv.to_dict(spot=ref_spot) for lv in levels],
        "alerts": alerts,
        "ideas": minted,
        "idea_events": idea_events,
    }

"""All automated workflow detectors under strict 4-Gate Hierarchy & CLAUDE.md honesty rules.

Sign convention: ``short_call_short_put`` (call magnitude minus put magnitude).
  * POSITIVE = call-heavy book. NEGATIVE = put-heavy book. Sign is concentration mix only.
  * Absolute GEX rank is the volatility context. Sign is not a direction or fade call.
  * NSE hedging is unmeasured and OI lags. Never claim unconditional dealer defense.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from .models import (
    ActiveTrade,
    Category,
    DepthTier,
    EngineConfig,
    FlightPlan,
    FootprintBar,
    IndexSpec,
    IndexSymbol,
    MarketSnapshot,
    OptionsContext,
    RadarVerdict,
    SessionPhase,
    Severity,
)
from .notifications import NotificationLog, to_ist_naive
from .staircase import RadarReport, compute_radar


@dataclass
class PendingDeepTrade:
    bar_ts: datetime
    side: str          # "BUY" | "SELL"
    zone: str          # "BODY" | "TOP_WICK" | "BOTTOM_WICK"
    qty: float
    high: float
    low: float
    tiny_beyond: bool


@dataclass
class SweepWatch:
    level_name: str
    level_price: float
    side: str          # "LOW" | "HIGH"
    start_ts: datetime
    reclaimed_bars: int = 0
    failed: bool = False


@dataclass
class SymbolSessionState:
    session_date: Optional[date] = None
    current_phase: Optional[SessionPhase] = None
    pre_market_completed: bool = False
    pre_open_logged: bool = False
    afternoon_charm_warned: bool = False
    carryover_logged: bool = False
    closing_logged: bool = False
    eod_magnets_logged: bool = False
    radar: Optional[RadarReport] = None
    scorecard_score: int = 0
    scorecard_label: str = "UNKNOWN"
    charm_quadrant: str = "UNKNOWN"
    vanna_quadrant: str = "UNKNOWN"
    expected_daily_move: Optional[float] = None
    iv_unit: Optional[float] = None
    flight_plans: List[FlightPlan] = field(default_factory=list)
    active_trades: Dict[str, ActiveTrade] = field(default_factory=dict)
    pending_deep_trade: Optional[PendingDeepTrade] = None
    last_deep_trade_pattern: Optional[str] = None
    sweep_watches: List[SweepWatch] = field(default_factory=list)
    last_fp_ts: Optional[datetime] = None
    last_exit_fp_ts: Optional[datetime] = None
    prev_footprint: Optional[FootprintBar] = None
    prev_gamma_flip: Optional[float] = None
    trades_triggered_today: int = 0
    flip_side: Optional[str] = None  # "ABOVE" | "BELOW"
    bridge_fill_bars: int = 0
    bridge_fill_zone: Optional[Tuple[float, float]] = None
    futures_was_stale: bool = False
    futures_stale_emitted: bool = False
    futures_stale_since: Optional[datetime] = None
    options_was_stale: bool = False
    last_conflict_active: bool = False
    last_emitted_day_type: Optional[str] = None
    ib15_fuel_logged: bool = False
    last_oi_cvd_quadrant: Optional[str] = None
    last_cvd_divergence: Optional[str] = None
    mc_drift_active: bool = False
    mc_mode: str = "THRESHOLD"
    mc_p5_dd_r: Optional[float] = None
    mc_live_dd_r: float = 0.0
    last_exit_verdict: str = "HOLD"
    last_gate1_state: str = "WAITING"
    last_gate3_state: str = "WAITING"
    last_pitfall_flags: List[str] = field(default_factory=list)


def expected_move_and_iv_unit(spot: float, atm_iv_pct: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
    """Rule of 16: ``Expected Move = Spot * (ATM_IV% / 100) / 16``; ``1 IV Unit = EM / 9``."""
    if atm_iv_pct is None or not math.isfinite(atm_iv_pct) or atm_iv_pct <= 0 or spot <= 0:
        return None, None
    em = spot * (atm_iv_pct / 100.0) / 16.0
    return em, em / 9.0


def calculate_sizing(
    *,
    spec: IndexSpec,
    max_account_drawdown: float,
    entry_price: float,
    stop_price: float,
    instrument: str = "FUT",
    option_delta: float = 1.0,
    atm_iv_pct: Optional[float] = None,
    iv_rank: Optional[float] = None,
    radar_multiplier: float = 1.0,
) -> Dict[str, Any]:
    """Fixed ``Max DD / 5`` sizing with Indian freeze-qty tranche split & round-trip costs."""
    budget = max(0.0, float(max_account_drawdown) / 5.0) * max(0.0, min(1.0, float(radar_multiplier)))
    stop_pts = abs(float(entry_price) - float(stop_price))
    eff_delta = abs(float(option_delta)) if instrument.upper() == "OPT" else 1.0
    if eff_delta <= 0:
        eff_delta = 1.0

    risk_per_lot = stop_pts * eff_delta * spec.lot_size
    lots = int(budget // risk_per_lot) if risk_per_lot > 0 else 0
    total_qty = lots * spec.lot_size
    # Always split by whole-lot multiples <= exchange freeze_qty (never fractional lots!)
    max_lots_per_order = max(1, spec.freeze_qty // spec.lot_size) if spec.lot_size > 0 else 1
    tranches: List[int] = []
    remaining_lots = lots
    while remaining_lots > 0:
        chunk_lots = min(remaining_lots, max_lots_per_order)
        tranches.append(chunk_lots * spec.lot_size)
        remaining_lots -= chunk_lots

    est_cost = lots * spec.roundtrip_cost_per_lot
    em, iv_unit = expected_move_and_iv_unit(float(entry_price), atm_iv_pct)
    iv_warning = None
    if iv_rank is not None and iv_rank >= 70.0:
        iv_warning = f"High IV Rank ({iv_rank:.0f}): widen stop toward expected-move noise & cut lots (never shrink stop)."
    elif iv_rank is not None and iv_rank <= 25.0:
        iv_warning = f"Low IV Rank ({iv_rank:.0f}): avoid chasing breakouts lacking vol fuel."

    return {
        "symbol": spec.symbol.value,
        "lot_size": spec.lot_size,
        "freeze_qty": spec.freeze_qty,
        "instrument": instrument.upper(),
        "effective_delta": round(eff_delta, 4),
        "risk_budget": round(budget, 2),
        "stop_pts": round(stop_pts, 2),
        "risk_per_lot": round(risk_per_lot, 2),
        "recommended_lots": lots,
        "total_qty": total_qty,
        "freeze_tranches": tranches,
        "requires_split": len(tranches) > 1,
        "est_roundtrip_cost": round(est_cost, 2),
        "net_risk_budget_after_cost": round(max(0.0, budget - est_cost), 2),
        "expected_daily_move": round(em, 2) if em is not None else None,
        "iv_unit": round(iv_unit, 2) if iv_unit is not None else None,
        "iv_warning": iv_warning,
        "sign_model": "short_call_short_put",
    }


class RegimeMonitor:
    """Layer 2: Weather — positioning scorecard, Charm/Vanna quadrants & IV Surface."""

    def compute_scorecard(self, snapshot: MarketSnapshot, spec: IndexSpec) -> Tuple[int, str]:
        opts = snapshot.options
        if opts.is_stale or opts.net_gex is None:
            return 0, "DEGRADED"
        score = 0
        # 1. Book balance sign under short_call_short_put
        score += 1 if opts.net_gex > 0 else (-1 if opts.net_gex < 0 else 0)
        # 2. Spot vs Flip (same balance evaluated at current price)
        if opts.gamma_flip is not None:
            diff = snapshot.spot_price - opts.gamma_flip
            if diff > spec.flip_hysteresis_pts:
                score += 1
            elif diff < -spec.flip_hysteresis_pts:
                score -= 1
        # 3. Wall proximity (concentration map only — check call and put walls symmetrically)
        if opts.call_wall is not None and abs(snapshot.spot_price - opts.call_wall) <= spec.level_proximity_pts * 2:
            score += 1 if opts.net_gex > 0 else -1
        elif opts.put_wall is not None and abs(snapshot.spot_price - opts.put_wall) <= spec.level_proximity_pts * 2:
            score += 1 if opts.net_gex > 0 else -1

        if opts.book_flip_conflict or opts.gex_dex_conflict:
            return score, "CONFLICT_DESIZE"
        if score >= 2:
            return score, "CALL_HEAVY"
        if score <= -2:
            return score, "PUT_HEAVY"
        return score, "MIXED_CAUTION"

    def evaluate(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        phase: SessionPhase,
        config: EngineConfig,
        spec: IndexSpec,
        log: NotificationLog,
    ) -> None:
        opts = snapshot.options
        ts = to_ist_naive(snapshot.timestamp)

        if opts.is_stale or opts.age_seconds > config.options_stale_limit_sec or opts.net_gex is None:
            state.scorecard_score = 0
            state.scorecard_label = "DEGRADED"
            state.charm_quadrant = "DEGRADED"
            state.vanna_quadrant = "DEGRADED"
            # Edge-triggered & market-hours only (skip post-15:30 expiry CLOSING_SESSION & off-hours!)
            active_opt_phases = (
                SessionPhase.PRE_OPEN_AUCTION,
                SessionPhase.OPEN_AND_IB,
                SessionPhase.ACTIVE_AUCTION,
                SessionPhase.AFTERNOON_CHARM_AND_CLOSE,
            )
            if not opts.is_expiry_day:
                active_opt_phases = active_opt_phases + (SessionPhase.CLOSING_SESSION,)
            if phase in active_opt_phases and not state.options_was_stale:
                state.options_was_stale = True
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.WARNING,
                    category=Category.HEALTH,
                    title="Options Context Degraded / Stale",
                    message=(
                        f"Options age={opts.age_seconds:.0f}s (TTL {config.options_stale_limit_sec:.0f}s). "
                        "Serving no fabricated GEX/IV."
                    ),
                    dedupe_key="options_feed_stale",
                    cooldown_seconds=900,
                    kb_source="gtDzB3R_un8",
                )
            return
        if state.options_was_stale:
            state.options_was_stale = False
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.INFO,
                category=Category.HEALTH,
                title="Options Context Recovered",
                message=f"Options age={opts.age_seconds:.0f}s (≤ TTL {config.options_stale_limit_sec:.0f}s).",
                dedupe_key="options_feed_recovered",
                cooldown_seconds=0,
            )

        score, label = self.compute_scorecard(snapshot, spec)
        state.scorecard_score = score
        state.scorecard_label = label

        em, iv_unit = expected_move_and_iv_unit(snapshot.spot_price, opts.atm_iv)
        state.expected_daily_move = em
        state.iv_unit = iv_unit

        # Book / Flip or GEX / DEX conflict — alert ONCE on transition (avoid 10m static spam)
        conflict_now = bool(opts.book_flip_conflict or opts.gex_dex_conflict)
        if conflict_now and not state.last_conflict_active:
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.WARNING,
                category=Category.REGIME,
                title="Book/Flip or GEX/DEX Sign Conflict — De-Size",
                message=(
                    f"short_call_short_put conflict (book_flip={opts.book_flip_conflict}, "
                    f"gex_dex={opts.gex_dex_conflict}). Positioning map disagrees; reduce size."
                ),
                dedupe_key="book_dex_conflict",
                cooldown_seconds=1800,
                evidence={"book_flip_conflict": opts.book_flip_conflict, "gex_dex_conflict": opts.gex_dex_conflict},
                kb_source="gtDzB3R_un8",
            )
        state.last_conflict_active = conflict_now

        # 0DTE vs All-Expiries divergence — compare SAME-PASS totals (never mix two engines on expiry day!)
        all_same_pass = (
            (opts.gex_0dte + opts.all_minus_0dte_gex)
            if (opts.gex_0dte is not None and opts.all_minus_0dte_gex is not None)
            else None
        )
        if (spec.has_weekly or opts.is_expiry_day) and opts.gex_0dte is not None and all_same_pass is not None and all_same_pass != 0:
            if (opts.gex_0dte * all_same_pass < 0) and (abs(opts.gex_0dte) > 0.25 * abs(all_same_pass)):
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.WARNING,
                    category=Category.REGIME,
                    title="0DTE vs All-Expiries Book Divergence",
                    message=(
                        f"0DTE GEX ({opts.gex_0dte:,.0f}) opposes same-pass All-Expiries ({all_same_pass:,.0f}). "
                        "Use All-Expiries as primary context; 0DTE concentration shifts faster late-day (hedging unmeasured)."
                    ),
                    dedupe_key="0dte_regime_div",
                    cooldown_seconds=900,
                    kb_source="bPtuMpO7rDU",
                )

        # Gamma x Charm quadrant (under short_call_short_put; hedging unmeasured & OI lags).
        g_lbl = "Call-Heavy" if opts.net_gex >= 0 else "Put-Heavy"
        if opts.charm_net is None or opts.charm_net == 0:
            c_lbl = "Charm Neutral"
        elif opts.charm_net < 0:
            c_lbl = "Charm Negative (− model sign; unmeasured)"
        else:
            c_lbl = "Charm Positive (+ model sign; unmeasured)"
        state.charm_quadrant = f"{g_lbl} × {c_lbl}"

        # Vanna x IV 4 scenarios
        iv_chg = opts.iv_change_since_open
        if opts.vanna_net is None:
            state.vanna_quadrant = "Vanna N/A"
        elif opts.vanna_net < 0 and iv_chg >= 1.5:
            state.vanna_quadrant = "-Vanna + IV Rising (Snap-back watch)"
        elif opts.vanna_net < 0 and iv_chg <= -1.5:
            state.vanna_quadrant = "-Vanna + IV Falling (Downward weight)"
        elif opts.vanna_net > 0 and iv_chg >= 1.5:
            state.vanna_quadrant = "+Vanna + IV Rising (Fear headwind)"
        elif opts.vanna_net > 0 and iv_chg <= -1.5:
            state.vanna_quadrant = "+Vanna + IV Falling (Vol-crush tailwind)"
        else:
            state.vanna_quadrant = f"{'+Vanna' if opts.vanna_net >= 0 else '-Vanna'} · IV Δ {iv_chg:+.1f}"

        # Flip crossing with hysteresis
        if opts.gamma_flip is not None:
            new_side = None
            if snapshot.spot_price > opts.gamma_flip + spec.flip_hysteresis_pts:
                new_side = "ABOVE"
            elif snapshot.spot_price < opts.gamma_flip - spec.flip_hysteresis_pts:
                new_side = "BELOW"
            if new_side and state.flip_side and new_side != state.flip_side:
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.ACTIONABLE,
                    category=Category.REGIME,
                    title=f"Spot Crossed Balance Flip -> {new_side}",
                    message=(
                        f"Spot {snapshot.spot_price:.1f} crossed Flip {opts.gamma_flip:.1f} "
                        f"(±{spec.flip_hysteresis_pts:.0f}pt hysteresis). Border, not S/R."
                    ),
                    dedupe_key=f"flip_cross_{new_side}",
                    cooldown_seconds=300,
                    kb_source="vT3javtAde8",
                )
            if new_side:
                state.flip_side = new_side

        # Term structure inversion & IV Rank extremes
        if opts.front_iv is not None and opts.back_iv is not None and opts.front_iv > opts.back_iv + 0.5:
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.ACTIONABLE,
                category=Category.REGIME,
                title="Inverted IV Term Structure (Near-Term Stress)",
                message=f"Front IV {opts.front_iv:.1f}% > Back IV {opts.back_iv:.1f}% — expect wider swings.",
                dedupe_key="iv_term_inverted",
                cooldown_seconds=1800,
                kb_source="QH3f6eKz8kg",
            )


class FlightPlanEngine:
    """Pre-bell Radar & 4 human-confirmed Flight Plans."""

    def run_pre_market(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        config: EngineConfig,
        spec: IndexSpec,
        log: NotificationLog,
        store: Any = None,
    ) -> None:
        if state.pre_market_completed:
            return
        ts = to_ist_naive(snapshot.timestamp)
        if snapshot.monthly_bars or snapshot.weekly_bars or snapshot.daily_bars:
            radar = compute_radar(
                snapshot.monthly_bars,
                snapshot.weekly_bars,
                snapshot.daily_bars,
                balance_pause_threshold=config.balance_pause_threshold,
                confirm_closes=config.balance_confirm_closes,
                edge_pct=config.balance_edge_pct,
                current_price=snapshot.futures_price,
            )
            state.radar = radar
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=SessionPhase.PRE_MARKET,
                severity=Severity.INFO,
                category=Category.RADAR,
                title=f"Pre-Bell Staircase Radar -> {radar.verdict.value}",
                message=f"{radar.summary} | Size scalar: {radar.size_multiplier:.1f}×.",
                dedupe_key="radar_pre_market",
                cooldown_seconds=14400,
                evidence=radar.to_dict(),
                kb_source="68IXpd8yOdE",
            )

        # Auto-seed 4 draft Flight Plans if none exist yet (user edits/confirms manually)
        if not state.flight_plans:
            prof = snapshot.profile
            opts = snapshot.options
            cw_f = None if opts.is_stale else (snapshot.spot_to_futures(opts.call_wall) if opts.call_wall else None)
            pw_f = None if opts.is_stale else (snapshot.spot_to_futures(opts.put_wall) if opts.put_wall else None)
            fl_f = None if opts.is_stale else (snapshot.spot_to_futures(opts.gamma_flip) if opts.gamma_flip else None)
            # Guard same-strike Call/Put Wall collapse (e.g. both on ATM strike)
            walls_collapsed = (
                cw_f is not None
                and pw_f is not None
                and abs(cw_f - pw_f) <= 0.5 * spec.level_proximity_pts
            )
            fp1_lvl = prof.pd_val if (walls_collapsed and prof.pd_val) else (pw_f or prof.pd_val)
            fp1_lbl = (
                "PD VAL"
                if (walls_collapsed and prof.pd_val)
                else ("Put Wall / PD VAL" if (pw_f and prof.pd_val) else ("Put Wall" if pw_f else "PD VAL"))
            )
            fp3_lvl = prof.pd_vah if (walls_collapsed and prof.pd_vah) else (cw_f or prof.pd_vah)
            fp3_lbl = (
                "PD VAH"
                if (walls_collapsed and prof.pd_vah)
                else ("Call Wall / PD VAH" if (cw_f and prof.pd_vah) else ("Call Wall" if cw_f else "PD VAH"))
            )
            plans: List[FlightPlan] = []
            if fp1_lvl:
                lvl = fp1_lvl
                plans.append(
                    FlightPlan(
                        plan_id=f"{snapshot.symbol.value}-FP1",
                        direction="BULLISH",
                        trigger_level_name=fp1_lbl,
                        trigger_price=round(lvl, 1),
                        required_confirmation="Catch (absorption) + 3× buy imb + 5m close reclaim",
                        target_price=prof.pd_poc,
                        invalidation=f"Sustained close < {lvl - spec.level_proximity_pts:.1f}",
                    )
                )
            if prof.pd_vah:
                plans.append(
                    FlightPlan(
                        plan_id=f"{snapshot.symbol.value}-FP2",
                        direction="BULLISH",
                        trigger_level_name="PD VAH Break & Hold",
                        trigger_price=round(prof.pd_vah, 1),
                        required_confirmation="2 closes above + RelVol ≥1.2× + light retest (<0.85×)",
                        target_price=round(cw_f, 1) if (cw_f and not walls_collapsed) else None,
                        invalidation="Return inside Value Area with volume",
                    )
                )
            if fp3_lvl and (fp1_lvl is None or abs(fp3_lvl - fp1_lvl) > 0.5 * spec.level_proximity_pts):
                lvl = fp3_lvl
                plans.append(
                    FlightPlan(
                        plan_id=f"{snapshot.symbol.value}-FP3",
                        direction="BEARISH",
                        trigger_level_name=fp3_lbl,
                        trigger_price=round(lvl, 1),
                        required_confirmation="Stall ratio ≥10 / candle POC drop + 5m close back inside",
                        target_price=prof.pd_poc,
                        invalidation=f"Sustained close > {lvl + spec.level_proximity_pts:.1f}",
                    )
                )
            if fl_f or prof.pd_val:
                lvl = fl_f or prof.pd_val or 0.0
                plans.append(
                    FlightPlan(
                        plan_id=f"{snapshot.symbol.value}-FP4",
                        direction="BEARISH",
                        trigger_level_name="Balance Flip Break" if fl_f else "PD VAL Break",
                        trigger_price=round(lvl, 1),
                        required_confirmation="Break & hold with expanding 5m ranges + aligned flow",
                        target_price=round(pw_f, 1) if pw_f else None,
                        invalidation=f"Reclaim & hold above {lvl:.1f}",
                    )
                )
            state.flight_plans = plans
            if store is not None:
                s_date = ts.date().isoformat()
                for p in plans:
                    try:
                        store.upsert_flight_plan(snapshot.symbol, s_date, p)
                    except Exception:
                        pass

        state.pre_market_completed = True

    def update_plan_statuses(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        spec: IndexSpec,
        phase: SessionPhase,
        log: NotificationLog,
        store: Any = None,
        recent_events: Optional[List[NotificationEvent]] = None,
    ) -> None:
        """Advance Flight Plan FSM: ARMED -> VALIDATED -> TRIGGERED / INVALIDATED."""
        if not snapshot.has_valid_futures or not state.flight_plans:
            return
        fut_px = float(snapshot.futures_price)  # type: ignore[arg-type]
        ts = to_ist_naive(snapshot.timestamp)
        s_date = ts.date().isoformat()
        evs = recent_events or []
        ev_keys = {e.dedupe_key: e for e in evs}

        def _match_trigger(p: FlightPlan, is_bull: bool) -> Optional[str]:
            is_break = "BREAK" in p.trigger_level_name.upper()
            if is_bull:
                if is_break:
                    for k in ("ib15_retest_UP", "ib15_bo_UP", "flip_momentum_up"):
                        if k in ev_keys:
                            return k
                    return None
                if state.last_gate3_state == "THE_CATCH":
                    return "THE_CATCH"
                for k, ev in ev_keys.items():
                    if k.startswith(("sweep_confirm_", "punch_")) and (ev.evidence or {}).get("direction") == "LONG":
                        return k
                return None
            else:
                if is_break:
                    for k in ("flip_momentum_down", "ib15_retest_DOWN", "ib15_bo_DOWN"):
                        if k in ev_keys:
                            return k
                    return None
                if state.last_gate3_state == "THE_STALL":
                    return "THE_STALL"
                if "candle_poc_drop_trap" in ev_keys:
                    return "candle_poc_drop_trap"
                for k, ev in ev_keys.items():
                    if k.startswith(("sweep_confirm_", "punch_")) and (ev.evidence or {}).get("direction") == "SHORT":
                        return k
                return None

        for p in state.flight_plans:
            if p.status in ("TRIGGERED", "INVALIDATED", "EXPIRED"):
                continue
            prev_status = p.status
            near_trigger = abs(fut_px - p.trigger_price) <= spec.level_proximity_pts
            is_bull = p.direction == "BULLISH"
            is_break = "BREAK" in p.trigger_level_name.upper()
            trig_reason = _match_trigger(p, is_bull) if p.status == "VALIDATED" else None
            # A5: Only invalidate breakout/breakdown plans (FP2/FP4) AFTER they have been tagged (VALIDATED),
            # never simply because the market opened below PD VAH or above Flip!
            can_invalidate = (p.status == "VALIDATED") or (not is_break)
            if can_invalidate and is_bull and fut_px < p.trigger_price - 2.5 * spec.level_proximity_pts:
                p.status = "INVALIDATED"
                log.emit(
                    timestamp=ts, symbol=snapshot.symbol, phase=phase,
                    severity=Severity.INFO, category=Category.SETUP,
                    title=f"Flight Plan {p.plan_id} -> INVALIDATED",
                    message=f"Futures {fut_px:.1f} moved decisively below {p.trigger_price:.1f}.",
                    dedupe_key=f"fp_inv_{p.plan_id}", cooldown_seconds=3600,
                    flight_plan_ref=p.plan_id,
                )
            elif can_invalidate and (not is_bull) and fut_px > p.trigger_price + 2.5 * spec.level_proximity_pts:
                p.status = "INVALIDATED"
                log.emit(
                    timestamp=ts, symbol=snapshot.symbol, phase=phase,
                    severity=Severity.INFO, category=Category.SETUP,
                    title=f"Flight Plan {p.plan_id} -> INVALIDATED",
                    message=f"Futures {fut_px:.1f} moved decisively above {p.trigger_price:.1f}.",
                    dedupe_key=f"fp_inv_{p.plan_id}", cooldown_seconds=3600,
                    flight_plan_ref=p.plan_id,
                )
            elif p.status == "ARMED" and near_trigger:
                p.status = "VALIDATED"
                log.emit(
                    timestamp=ts, symbol=snapshot.symbol, phase=phase,
                    severity=Severity.ACTIONABLE, category=Category.SETUP,
                    title=f"Flight Plan {p.plan_id} -> VALIDATED (At Trigger)",
                    message=f"Price arrived at {p.trigger_level_name} ({p.trigger_price:.1f}). Awaiting: {p.required_confirmation}.",
                    dedupe_key=f"fp_val_{p.plan_id}", cooldown_seconds=900,
                    flight_plan_ref=p.plan_id,
                )
            elif p.status == "VALIDATED" and (
                (is_bull and (fut_px > p.trigger_price + 2.5 * spec.level_proximity_pts or (p.target_price is not None and fut_px >= p.target_price)))
                or ((not is_bull) and (fut_px < p.trigger_price - 2.5 * spec.level_proximity_pts or (p.target_price is not None and fut_px <= p.target_price)))
            ):
                p.status = "EXPIRED"
                log.emit(
                    timestamp=ts, symbol=snapshot.symbol, phase=phase,
                    severity=Severity.INFO, category=Category.SETUP,
                    title=f"Flight Plan {p.plan_id} -> EXPIRED (Move Extended Past Target)",
                    message=f"Futures {fut_px:.1f} already extended past trigger {p.trigger_price:.1f} / target {p.target_price} before confirmation.",
                    dedupe_key=f"fp_ext_{p.plan_id}", cooldown_seconds=3600,
                    flight_plan_ref=p.plan_id,
                )
            elif p.status == "VALIDATED" and trig_reason is not None and abs(fut_px - p.trigger_price) <= 2.5 * spec.level_proximity_pts:
                p.status = "TRIGGERED"
                log.emit(
                    timestamp=ts, symbol=snapshot.symbol, phase=phase,
                    severity=Severity.SIGNAL, category=Category.SETUP,
                    title=f"Flight Plan {p.plan_id} -> TRIGGERED (Human Confirms)",
                    message=f"{p.trigger_level_name} confirmed via {trig_reason}. Target: {p.target_price}.",
                    dedupe_key=f"fp_trg_{p.plan_id}", cooldown_seconds=3600,
                    evidence={
                        "direction": "LONG" if is_bull else "SHORT",
                        "entry_price": fut_px,
                        "plan_id": p.plan_id,
                        "trigger_reason": trig_reason,
                    },
                    flight_plan_ref=p.plan_id,
                )
            if store is not None and p.status != prev_status:
                try:
                    store.upsert_flight_plan(snapshot.symbol, s_date, p)
                except Exception:
                    pass


class IBAndDayTypeMonitor:
    """Layer 1: Initial Balance fuel gate & Day Type diagnostics."""

    def evaluate(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        phase: SessionPhase,
        config: EngineConfig,
        spec: IndexSpec,
        log: NotificationLog,
    ) -> None:
        prof = snapshot.profile
        ts = to_ist_naive(snapshot.timestamp)
        hhmm = (ts.hour, ts.minute)

        if not state.ib15_fuel_logged and prof.ib15_high is not None and prof.ib15_low is not None and hhmm >= (9, 30):
            ib15_w = prof.ib15_high - prof.ib15_low
            if snapshot.empirical_median_range_pts is not None and snapshot.empirical_median_range_pts > 0:
                ref = snapshot.empirical_median_range_pts
                ref_src = "empirical median"
            else:
                ref = 0.5 * (spec.pos_gex_median_range_pts + spec.neg_gex_median_range_pts)
                ref_src = "neutral config fallback"
            ratio = (ib15_w / ref) if ref > 0 else 0.0
            if ratio >= config.ib_fuel_warn_ratio:
                state.ib15_fuel_logged = True
                # Distinguish open-drive trend expansion ONLY during IB window with verified 09:15 bar & real CVD
                drive_mode = "NEUTRAL"
                bars = snapshot.recent_5m_bars
                cvd = snapshot.flow.cvd_current
                if bars and ib15_w > 0 and hhmm <= (10, 15) and cvd is not None:
                    b0_ts = to_ist_naive(bars[0].timestamp)
                    if (b0_ts.hour, b0_ts.minute) in ((9, 15), (9, 16), (9, 17), (9, 18), (9, 19), (9, 20)):
                        day_open = bars[0].open
                        open_pos = (day_open - prof.ib15_low) / ib15_w
                        if 0.0 <= open_pos <= 1.0:
                            if open_pos >= 0.85 and cvd < 0:
                                drive_mode = "OPEN_DRIVE_DOWN"
                            elif open_pos <= 0.15 and cvd > 0:
                                drive_mode = "OPEN_DRIVE_UP"
                is_drive = drive_mode != "NEUTRAL"
                title = (
                    f"IB15 Wide ({ratio:.0%} of {ref_src}) — {drive_mode.replace('_', ' ')} Risk"
                    if is_drive
                    else f"IB15 Fuel Check: Wide ({ratio:.0%} of {ref_src})"
                )
                msg = (
                    f"IB15={ib15_w:.1f} pts vs {ref:.1f} ({ref_src}) with open-drive & CVD alignment — trend expansion risk, do NOT blindly fade."
                    if is_drive
                    else f"IB15 width={ib15_w:.1f} pts vs {ref:.1f} ({ref_src}) — check CVD/acceptance before assuming fade."
                )
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.ACTIONABLE,
                    category=Category.LEVEL,
                    title=title,
                    message=msg,
                    dedupe_key="ib15_wide_fuel",
                    cooldown_seconds=28800,
                    evidence={
                        "ib15_width": round(ib15_w, 2),
                        "ref_range": round(ref, 2),
                        "ref_source": ref_src,
                        "drive_mode": drive_mode,
                    },
                    kb_source="2xHSakFev-M",
                )

        if prof.day_type and hhmm >= (10, 15) and prof.day_type != state.last_emitted_day_type:
            state.last_emitted_day_type = prof.day_type
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.INFO,
                category=Category.LEVEL,
                title=f"Day Type Working Hypothesis -> {prof.day_type}",
                message=f"60m IB: {prof.ib60_low}-{prof.ib60_high} | Tails H/L: {prof.has_tail_high}/{prof.has_tail_low}.",
                dedupe_key=f"day_type_{prof.day_type}",
                cooldown_seconds=28800,
                kb_source="xA7lpZDprQs",
            )


class VWAPMonitor:
    """VWAP + TWAP directional alignment (Futures domain only)."""

    def evaluate(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        phase: SessionPhase,
        log: NotificationLog,
    ) -> None:
        if not snapshot.has_valid_futures:
            return
        fut_px = float(snapshot.futures_price)  # type: ignore[arg-type]
        fl = snapshot.flow
        if fl.vwap is None or fl.twap is None:
            return
        ts = to_ist_naive(snapshot.timestamp)
        if fl.vwap_upper_2sd is not None and fut_px >= fl.vwap_upper_2sd:
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.ACTIONABLE,
                category=Category.LEVEL,
                title="Futures at VWAP +2σ Band",
                message=f"Fut {fut_px:.1f} ≥ +2σ ({fl.vwap_upper_2sd:.1f}). In put-heavy books, do not fade blindly.",
                dedupe_key="vwap_plus_2sd",
                cooldown_seconds=600,
                kb_source="IRFr3qjZ0aY",
            )
        elif fl.vwap_lower_2sd is not None and fut_px <= fl.vwap_lower_2sd:
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.ACTIONABLE,
                category=Category.LEVEL,
                title="Futures at VWAP -2σ Band",
                message=f"Fut {fut_px:.1f} ≤ -2σ ({fl.vwap_lower_2sd:.1f}). Require absorption + reclaim before fading.",
                dedupe_key="vwap_minus_2sd",
                cooldown_seconds=600,
                kb_source="IRFr3qjZ0aY",
            )


class OrderFlowAndWallEngine:
    """Layer 3: Strictly level-gated Footprint, OI+CVD, 8 Punches, Walls & Pitfalls."""

    def _named_levels(self, snapshot: MarketSnapshot) -> Dict[str, float]:
        prof = snapshot.profile
        opts = snapshot.options
        out: Dict[str, float] = {}
        for name, val in (
            ("PD_VAH", prof.pd_vah),
            ("PD_POC", prof.pd_poc),
            ("PD_VAL", prof.pd_val),
            ("IB15_H", prof.ib15_high),
            ("IB15_L", prof.ib15_low),
            ("IB60_H", prof.ib60_high),
            ("IB60_L", prof.ib60_low),
            ("ONH", prof.overnight_high),
            ("ONL", prof.overnight_low),
            ("VWAP", snapshot.flow.vwap),
            # A4: Omit options-derived walls/flip when options context is stale/degraded
            ("CALL_WALL", None if opts.is_stale else snapshot.spot_to_futures(opts.call_wall)),
            ("PUT_WALL", None if opts.is_stale else snapshot.spot_to_futures(opts.put_wall)),
            ("GAMMA_FLIP", None if opts.is_stale else snapshot.spot_to_futures(opts.gamma_flip)),
        ):
            if val is not None and math.isfinite(val):
                out[name] = float(val)
        return out

    def nearest_level(self, snapshot: MarketSnapshot, spec: IndexSpec) -> Tuple[Optional[str], Optional[float], Optional[float]]:
        if not snapshot.has_valid_futures:
            return None, None, None
        fut_px = float(snapshot.futures_price)  # type: ignore[arg-type]
        levels = self._named_levels(snapshot)
        if not levels:
            return None, None, None
        best_name, best_lvl = min(levels.items(), key=lambda kv: abs(kv[1] - fut_px))
        dist = abs(best_lvl - fut_px)
        if dist <= spec.level_proximity_pts:
            return best_name, best_lvl, dist
        return None, None, dist

    def evaluate(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        phase: SessionPhase,
        config: EngineConfig,
        spec: IndexSpec,
        log: NotificationLog,
    ) -> None:
        if not snapshot.has_valid_futures:
            state.last_gate1_state = "NO_FUT"
            state.last_gate3_state = "HALTED"
            return

        ts = to_ist_naive(snapshot.timestamp)
        fl = snapshot.flow
        lvl_name, lvl_px, dist = self.nearest_level(snapshot, spec)
        state.last_gate1_state = f"AT_{lvl_name}" if lvl_name else "MID_RANGE"

        # Pitfalls (run even without a new footprint bar)
        pitfalls: List[str] = []
        hhmm = (ts.hour, ts.minute)
        if config.lunch_start_hhmm <= hhmm <= config.lunch_end_hhmm:
            pitfalls.append("LUNCH_LOW_LIQ_12_1315")
        if abs(fl.breadth_ratio) >= config.program_breadth_extreme and fl.relative_volume >= config.program_vol_mult:
            pitfalls.append("PROGRAM_DAY_BREADTH")
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.WARNING,
                category=Category.PITFALL,
                title=f"Program Day Breadth Extreme ({fl.breadth_ratio:+.2f})",
                message=(
                    f"Heavyweights breadth={fl.breadth_ratio:+.2f} with RelVol {fl.relative_volume:.1f}×. "
                    "Institutional basket flow likely — avoid counter-trend fades."
                ),
                dedupe_key="program_day_breadth",
                cooldown_seconds=900,
                kb_source="td_K0Bn-_S8",
            )

        # Synthetic wall alerts (respect depth_tier / low_confidence)
        for ev in snapshot.heatmap_events:
            if ev.status == "PULLED":
                sev = Severity.INFO if ev.low_confidence else Severity.WARNING
                conf_note = " [LOW CONFIDENCE: 5L/THIN DEPTH]" if ev.low_confidence else ""
                pitfalls.append("PULLED_WALL")
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=sev,
                    category=Category.PITFALL,
                    title=f"Synthetic Pulled {ev.side} Wall @ {ev.price:.1f}{conf_note}",
                    message=f"Visible qty dropped ≥70% near price ({ev.depth_tier.value}). Wall did not hold.",
                    dedupe_key=f"pulled_{ev.side}_{int(round(ev.price))}",
                    cooldown_seconds=300,
                    evidence={"depth_tier": ev.depth_tier.value, "low_confidence": ev.low_confidence},
                    kb_source="jJDaP7A3dbg",
                )
            elif ev.status == "ICEBERG" and lvl_name:
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.ACTIONABLE,
                    category=Category.LEVEL,
                    title=f"Synthetic {ev.side} Iceberg @ {ev.price:.1f} ({lvl_name})",
                    message=f"Traded {ev.traded_qty:,.0f} vs visible {ev.visible_qty:,.0f} ({ev.depth_tier.value}).",
                    dedupe_key=f"iceberg_{ev.side}_{int(round(ev.price))}",
                    cooldown_seconds=300,
                    evidence={"depth_tier": ev.depth_tier.value, "low_confidence": ev.low_confidence},
                    kb_source="td_K0Bn-_S8",
                )

        # Stop-Run CVD spike pitfall warning
        if fl.cvd_spike_only_at_break:
            pitfalls.append("STOP_RUN_CVD_SPIKE")
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.WARNING,
                category=Category.PITFALL,
                title="Stop-Run CVD Spike at Break",
                message="Vertical CVD spike concentrated only at break price — trap/stop-run risk without sustained follow-through.",
                dedupe_key="stop_run_cvd_spike",
                cooldown_seconds=600,
                kb_source="zyESydYaySE",
            )

        # Intraday OI + CVD 4-quadrant matrix
        if fl.futures_oi_change is not None and fl.cvd_swing_trend in ("HH", "HL", "LH", "LL"):
            cvd_up = fl.cvd_swing_trend in ("HH", "HL")
            oi_up = fl.futures_oi_change > 0
            quad = (
                "OI↑+CVD↑ (New Longs)" if (oi_up and cvd_up)
                else "OI↑+CVD↓ (New Shorts)" if (oi_up and not cvd_up)
                else "OI↓+CVD↑ (Short Covering — fade risk)" if (not oi_up and cvd_up)
                else "OI↓+CVD↓ (Long Liquidation)"
            )
            state.last_oi_cvd_quadrant = quad
            if not oi_up and cvd_up:
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.ACTIONABLE,
                    category=Category.PITFALL,
                    title="Intraday OI↓ + CVD↑ — Short-Covering Check",
                    message="Rally with falling Futures OI often fades without fresh participation.",
                    dedupe_key="oi_cvd_short_cover",
                    cooldown_seconds=600,
                    kb_source="zyESydYaySE",
                )

        state.last_pitfall_flags = pitfalls

        # Evaluate completed 5m Footprint bar strictly once per bar
        fp = snapshot.latest_footprint
        if fp is None or not fp.is_closed:
            return
        if state.last_fp_ts == fp.timestamp:
            return
        prev_fp = state.prev_footprint
        state.prev_footprint = fp
        state.last_fp_ts = fp.timestamp

        # All 4 CVD Divergences (zyESydYaySE)
        p_tr = fl.price_swing_trend
        c_tr = fl.cvd_swing_trend
        div_label = None
        if p_tr == "LH" and c_tr == "HH":
            div_label = "BUYING_ABSORPTION_BEAR"
        elif p_tr == "HL" and c_tr == "LL":
            div_label = "SELLING_ABSORPTION_BULL"
        elif p_tr == "HH" and c_tr == "LH":
            div_label = "BUYING_EXHAUSTION_WARN"
        elif p_tr == "LL" and c_tr == "HL":
            div_label = "SELLING_EXHAUSTION_WARN"
        state.last_cvd_divergence = div_label
        if div_label and lvl_name:
            log.emit(
                timestamp=ts, symbol=snapshot.symbol, phase=phase,
                severity=Severity.ACTIONABLE if "ABSORPTION" in div_label else Severity.WARNING,
                category=Category.PITFALL,
                title=f"CVD Divergence @ {lvl_name}: {div_label}",
                message=f"Price swing={p_tr} vs CVD swing={c_tr}. Confirm with closed 5m reaction.",
                dedupe_key=f"cvd_div_{div_label}", cooldown_seconds=600,
                kb_source="zyESydYaySE",
            )

        # Unfinished Auction magnet warning (ratio <= 3.0) — location-gated to avoid mid-range noise
        if lvl_name and fp.top_ratio is not None and 0 < fp.top_ratio <= config.footprint_ratio_unfinished:
            log.emit(
                timestamp=ts, symbol=snapshot.symbol, phase=phase,
                severity=Severity.INFO, category=Category.PITFALL,
                title=f"Unfinished Auction High @ {lvl_name} (ratio={fp.top_ratio:.2f})",
                message="Both sides active at bar high — magnet/revisit watch, not an entry trigger.",
                dedupe_key="unfinished_high", cooldown_seconds=900,
                kb_source="VH1jUV33G2c",
            )
        if lvl_name and fp.bottom_ratio is not None and 0 < fp.bottom_ratio <= config.footprint_ratio_unfinished:
            log.emit(
                timestamp=ts, symbol=snapshot.symbol, phase=phase,
                severity=Severity.INFO, category=Category.PITFALL,
                title=f"Unfinished Auction Low @ {lvl_name} (ratio={fp.bottom_ratio:.2f})",
                message="Both sides active at bar low — magnet/revisit watch, not an entry trigger.",
                dedupe_key="unfinished_low", cooldown_seconds=900,
                kb_source="VH1jUV33G2c",
            )

        # Candle POC Drop Trap (hzrMggHLaOM): strictly location-gated at resistance/VWAP (not mid-trend!)
        if (
            lvl_name in ("PD_VAH", "CALL_WALL", "IB60_H", "ONH", "VWAP")
            and prev_fp is not None
            and (prev_fp.heavy_ask_at_high or (prev_fp.top_ratio is not None and prev_fp.top_ratio >= config.footprint_ratio_exhaustion))
            and fp.close < prev_fp.candle_poc
            and fp.bar_delta < 0
        ):
            log.emit(
                timestamp=ts, symbol=snapshot.symbol, phase=phase,
                severity=Severity.SIGNAL, category=Category.SETUP,
                title=f"Candle POC Drop Trap @ {lvl_name} (Trapped Top Buyers)",
                message=f"Closed {fp.close:.1f} below prior bar candle POC {prev_fp.candle_poc:.1f} beneath top sponge.",
                dedupe_key="candle_poc_drop_trap", cooldown_seconds=600,
                evidence={"direction": "SHORT", "entry_price": fp.close, "level": lvl_name, "candle_poc": prev_fp.candle_poc},
                kb_source="hzrMggHLaOM",
            )

        # Double-Distribution Single-Print Bridge Fill Alert (ONLY after 10:15 IB lock & DD day type!)
        if hhmm >= (10, 15) and snapshot.profile.day_type == "DOUBLE_DISTRIBUTION":
            matched_zone = next(
                ((lo_z, hi_z) for lo_z, hi_z in snapshot.profile.single_print_zones if lo_z <= fp.close <= hi_z),
                None,
            )
            if matched_zone is not None:
                if state.bridge_fill_zone == matched_zone:
                    state.bridge_fill_bars += 1
                else:
                    state.bridge_fill_zone = matched_zone
                    state.bridge_fill_bars = 1
                if state.bridge_fill_bars >= 2:
                    lo_z, hi_z = matched_zone
                    log.emit(
                        timestamp=ts, symbol=snapshot.symbol, phase=phase,
                        severity=Severity.WARNING, category=Category.LEVEL,
                        title="Double-Dist Single-Print Bridge Filling",
                        message=f"Price spent {state.bridge_fill_bars} closed 5m bars inside bridge [{lo_z:.1f}-{hi_z:.1f}]. Conviction lost.",
                        dedupe_key="dd_bridge_fill", cooldown_seconds=1800,
                        evidence={"zone_low": lo_z, "zone_high": hi_z, "bars": state.bridge_fill_bars},
                        kb_source="xA7lpZDprQs",
                    )
            else:
                state.bridge_fill_zone = None
                state.bridge_fill_bars = 0
        else:
            state.bridge_fill_zone = None
            state.bridge_fill_bars = 0

        # Liquidity Sweep 3-Check Evaluator (3Vxgq_wnH8E) — 6 x 5m = 30m reclaim hold
        self._update_sweeps(snapshot, state, fp, config, spec, phase, ts, log)

        # 3-Check Breakout Filter + IB15 WHERE/IF/WHEN + Gamma x Charm matrix (VHg75UuIOBg / 2xHSakFev-M)
        self._check_breakout_filter(snapshot, state, fp, config, spec, phase, ts, log)

        # Zero-Gamma Flip Momentum Setup (vT3javtAde8) — both breakdown & upside reclaim/break
        fl_fut = None if snapshot.options.is_stale else snapshot.spot_to_futures(snapshot.options.gamma_flip)
        prev_fl_fut = state.prev_gamma_flip
        if fl_fut is not None:
            state.prev_gamma_flip = fl_fut
        flip_jumped = (
            prev_fl_fut is not None
            and fl_fut is not None
            and abs(fl_fut - prev_fl_fut) > 2.0 * spec.flip_hysteresis_pts
        )
        max_flip_chase = max(2.5 * spec.flip_hysteresis_pts, 1.5 * spec.level_proximity_pts)
        if (
            fl_fut is not None
            and not snapshot.options.is_stale
            and not flip_jumped
            and snapshot.options.net_gex is not None
            and prev_fp is not None
            and (fp.high - fp.low) > 1.2 * max(0.01, prev_fp.high - prev_fp.low)
            and abs(fp.close - fl_fut) <= max_flip_chase
        ):
            if prev_fp.close >= fl_fut and fp.close < fl_fut - spec.flip_hysteresis_pts:
                pw_fut_ev = snapshot.spot_to_futures(snapshot.options.put_wall) if snapshot.options.put_wall else None
                dist_pw = (fp.close - pw_fut_ev) if pw_fut_ev is not None else None
                # Require known Put Wall with >= 1.0x level_proximity_pts room; demoted to WARNING (watch-only)
                if dist_pw is not None and dist_pw >= spec.level_proximity_pts:
                    log.emit(
                        timestamp=ts, symbol=snapshot.symbol, phase=phase,
                        severity=Severity.WARNING, category=Category.SETUP,
                        title="Zero-Gamma Flip Cross Below (Watch-Only)",
                        message=f"Expanding-range break below Flip border {fl_fut:.1f} (watch-only; negative historical edge pending n≥100 re-eval).",
                        dedupe_key="flip_momentum_down", cooldown_seconds=600,
                        evidence={
                            "direction": "SHORT",
                            "entry_price": fp.close,
                            "flip": fl_fut,
                            "dist_from_flip_pts": round(fp.close - fl_fut, 2),
                            "dist_to_put_wall_pts": round(dist_pw, 2),
                        },
                        kb_source="vT3javtAde8",
                    )
            elif snapshot.options.net_gex > 0 and prev_fp.close <= fl_fut and fp.close > fl_fut + spec.flip_hysteresis_pts and fp.bar_delta > 0:
                cw_fut_ev = snapshot.spot_to_futures(snapshot.options.call_wall) if snapshot.options.call_wall else None
                dist_cw = (cw_fut_ev - fp.close) if cw_fut_ev is not None else None
                # Require known Call Wall with >= 1.0x level_proximity_pts room & call-heavy book
                if dist_cw is not None and dist_cw >= spec.level_proximity_pts:
                    log.emit(
                        timestamp=ts, symbol=snapshot.symbol, phase=phase,
                        severity=Severity.SIGNAL, category=Category.SETUP,
                        title="Zero-Gamma Flip Upside Reclaim Momentum",
                        message=f"Expanding-range break above Flip {fl_fut:.1f} with positive delta. Target Call Wall; invalidate on close back below Flip.",
                        dedupe_key="flip_momentum_up", cooldown_seconds=600,
                        evidence={
                            "direction": "LONG",
                            "entry_price": fp.close,
                            "flip": fl_fut,
                            "dist_from_flip_pts": round(fp.close - fl_fut, 2),
                            "dist_to_call_wall_pts": round(dist_cw, 2),
                        },
                        kb_source="vT3javtAde8",
                    )

        # 3 Judges: 1.15 IV-Unit Stretch Reversion & Iceberg Break ("The Ice Broke")
        if state.iv_unit and state.iv_unit > 0 and snapshot.flow.vwap is not None:
            stretch_units = (fp.close - snapshot.flow.vwap) / state.iv_unit
            if abs(stretch_units) >= 1.15:
                s_dir = "ABOVE" if stretch_units > 0 else "BELOW"
                log.emit(
                    timestamp=ts, symbol=snapshot.symbol, phase=phase,
                    severity=Severity.ACTIONABLE, category=Category.LEVEL,
                    title=f"3 Judges Stretch: {stretch_units:+.2f} IV-Units {s_dir} VWAP",
                    message=f"Price stretched beyond 1.15 IV-Units ({1.15 * state.iv_unit:.1f} pts) from VWAP {snapshot.flow.vwap:.1f} — watch exhaustion/mean-reversion.",
                    dedupe_key=f"iv_unit_stretch_{s_dir}", cooldown_seconds=1800,
                    evidence={"iv_units": round(stretch_units, 2), "iv_unit_pts": round(state.iv_unit, 2)},
                    kb_source="td_K0Bn-_S8",
                )
            for hev in snapshot.heatmap_events:
                if hev.status == "ICEBERG" and not hev.low_confidence:
                    if abs(fp.close - hev.price) >= 1.0 * state.iv_unit:
                        b_dir = "UP" if fp.close > hev.price else "DOWN"
                        log.emit(
                            timestamp=ts, symbol=snapshot.symbol, phase=phase,
                            severity=Severity.ACTIONABLE, category=Category.SETUP,
                            title=f"The Ice Broke ({b_dir}) — ≥1.0 IV-Unit Past Iceberg",
                            message=f"Closed {abs(fp.close - hev.price):.1f} pts beyond iceberg @ {hev.price:.1f} (1.15 IV-Unit stop={1.15 * state.iv_unit:.1f} pts).",
                            dedupe_key=f"ice_broke_{b_dir}_{int(round(hev.price))}", cooldown_seconds=1800,
                            evidence={"iceberg_price": hev.price, "iv_unit_pts": round(state.iv_unit, 2)},
                            kb_source="td_K0Bn-_S8",
                        )

        # Next-candle resolution for pending Big-Trade Bubble (8 Punch Patterns)
        if state.pending_deep_trade is not None:
            p = state.pending_deep_trade
            state.pending_deep_trade = None
            pat = self._classify_punch(p, fp)
            state.last_deep_trade_pattern = pat
            if pat:
                punch_dir = "LONG" if pat.endswith("_BULL") else "SHORT"
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.SIGNAL,
                    category=Category.SETUP,
                    title=f"Deep-Trade Punch Resolved: {pat}",
                    message=f"Confirmed on next closed 5m bar after {p.side} bubble in {p.zone} ({p.qty:,.0f}).",
                    dedupe_key=f"punch_{pat}",
                    cooldown_seconds=300,
                    evidence={"direction": punch_dir, "entry_price": fp.close, "pattern": pat},
                    kb_source="GUVgptvqzsk",
                )

        if fp.big_trade_side and fp.big_trade_zone:
            state.pending_deep_trade = PendingDeepTrade(
                bar_ts=fp.timestamp,
                side=fp.big_trade_side,
                zone=fp.big_trade_zone,
                qty=fp.big_trade_qty,
                high=fp.high,
                low=fp.low,
                tiny_beyond=fp.tiny_volume_beyond_extreme,
            )

        # Gate 1: No marked level = keep footprint trigger gate closed
        if not lvl_name or lvl_px is None:
            state.last_gate3_state = "CLOSED_MID_RANGE"
            return

        # Gate 2: Require extra confirmation in CONFLICT_DESIZE (book/flip or GEX/DEX conflict)
        strict_weather = state.scorecard_label == "CONFLICT_DESIZE"

        # 5/5 Initiative Candle block at VAL/Put Wall
        if (
            lvl_name in ("PD_VAL", "PUT_WALL")
            and fp.volume_at_all_prices
            and fp.stacked_sell_imbalances >= 3
            and fp.close <= fp.low + 0.15 * max(0.01, fp.high - fp.low)
        ):
            state.last_gate3_state = "INITIATIVE_BLOCK"
            log.emit(
                timestamp=ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.WARNING,
                category=Category.PITFALL,
                title=f"5/5 Initiative Sell Candle at {lvl_name} — Skip First Touch",
                message="Strong sell drive with volume at all prices & stacked sell imbalances.",
                dedupe_key=f"init_block_{lvl_name}",
                cooldown_seconds=300,
                kb_source="qONdqiBzUkI",
            )
            return

        # Catch (Absorption) at Support
        if (
            lvl_name in ("PD_VAL", "PUT_WALL", "IB60_L", "ONL")
            and (fp.heavy_bid_at_low or (fp.bottom_ratio is not None and fp.bottom_ratio >= config.footprint_ratio_exhaustion))
            and fp.close > lvl_px
            and fp.stacked_buy_imbalances >= (3 if not strict_weather else 4)
        ):
            state.last_gate3_state = "THE_CATCH"
            if state.trades_triggered_today < config.max_trades_per_session:
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.SIGNAL,
                    category=Category.SETUP,
                    title=f"VAL / Key Level Reaction ('The Catch') @ {lvl_name}",
                    message=(
                        f"Closed 5m reclaim above {lvl_px:.1f} with {fp.stacked_buy_imbalances} stacked buy imb "
                        f"(bot_ratio={fp.bottom_ratio}). Conditional under short_call_short_put; OI lags. Human confirms."
                    ),
                    dedupe_key=f"catch_{lvl_name}",
                    cooldown_seconds=300,
                    evidence={"direction": "LONG", "entry_price": fp.close, "level": lvl_name, "price": lvl_px, "bar_delta": fp.bar_delta, "bot_ratio": fp.bottom_ratio},
                    kb_source="c93E8XrfQ4o",
                )
            return

        # Stall (Exhaustion) at Resistance
        if (
            lvl_name in ("PD_VAH", "CALL_WALL", "IB60_H", "ONH")
            and (fp.shrinking_asks_to_top or (fp.top_ratio is not None and fp.top_ratio >= config.footprint_ratio_exhaustion))
            and fp.close < lvl_px
            and fp.stacked_sell_imbalances >= (3 if not strict_weather else 4)
        ):
            state.last_gate3_state = "THE_STALL"
            if state.trades_triggered_today < config.max_trades_per_session:
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.SIGNAL,
                    category=Category.SETUP,
                    title=f"VAH / Key Level Exhaustion ('The Stall') @ {lvl_name}",
                    message=(
                        f"Closed 5m reject below {lvl_px:.1f} with {fp.stacked_sell_imbalances} stacked sell imb "
                        f"(top_ratio={fp.top_ratio}). Conditional under short_call_short_put; OI lags. Human confirms."
                    ),
                    dedupe_key=f"stall_{lvl_name}",
                    cooldown_seconds=300,
                    evidence={"direction": "SHORT", "entry_price": fp.close, "level": lvl_name, "price": lvl_px, "bar_delta": fp.bar_delta, "top_ratio": fp.top_ratio},
                    kb_source="VH1jUV33G2c",
                )
            return

        state.last_gate3_state = "WATCHING_LEVEL"

    def _update_sweeps(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        fp: FootprintBar,
        config: EngineConfig,
        spec: IndexSpec,
        phase: SessionPhase,
        ts: datetime,
        log: NotificationLog,
    ) -> None:
        prof = snapshot.profile
        sweep_lvls = [
            ("PD_VAL", prof.pd_val, "LOW"),
            ("PDL", prof.pd_low, "LOW"),
            ("ONL", prof.overnight_low, "LOW"),
            ("PD_VAH", prof.pd_vah, "HIGH"),
            ("PDH", prof.pd_high, "HIGH"),
            ("ONH", prof.overnight_high, "HIGH"),
        ]
        for eq_px in (prof.equal_lows or []):
            sweep_lvls.append(("EQL", eq_px, "LOW"))
        for eq_px in (prof.equal_highs or []):
            sweep_lvls.append(("EQH", eq_px, "HIGH"))
        # Age existing watches first so a newly created watch is NOT double-counted on bar 1
        # (reclaimed_bars=1 on creation bar, confirming on bar 6 truly equals 6x5m = 30 min).
        active: List[SweepWatch] = []
        max_sweep_drift = 2.5 * spec.level_proximity_pts
        for w in state.sweep_watches:
            held = (fp.close > w.level_price) if w.side == "LOW" else (fp.close < w.level_price)
            if not held:
                w.failed = True
                log.emit(
                    timestamp=ts, symbol=snapshot.symbol, phase=phase,
                    severity=Severity.WARNING, category=Category.PITFALL,
                    title=f"Sweep Failed @ {w.level_name} ({w.level_price:.1f})",
                    message="Price lost swept level before 30m reclaim hold — breakdown/breakout trap risk.",
                    dedupe_key=f"sweep_fail_{w.level_name}", cooldown_seconds=600,
                    kb_source="3Vxgq_wnH8E",
                )
                continue
            w.reclaimed_bars += 1
            if w.reclaimed_bars == config.sweep_reclaim_hold_bars:
                sweep_dir = "LONG" if w.side == "LOW" else "SHORT"
                drift_pts = abs(fp.close - w.level_price)
                if drift_pts > max_sweep_drift:
                    log.emit(
                        timestamp=ts, symbol=snapshot.symbol, phase=phase,
                        severity=Severity.INFO, category=Category.PITFALL,
                        title=f"Sweep Hold Extended @ {w.level_name} (Skipped Late Signal)",
                        message=f"Reclaim held {w.reclaimed_bars}×5m, but close {fp.close:.1f} drifted {drift_pts:.1f} pts from {w.level_price:.1f} (max {max_sweep_drift:.1f}).",
                        dedupe_key=f"sweep_extended_{w.level_name}", cooldown_seconds=1800,
                        evidence={"level": w.level_name, "drift_pts": round(drift_pts, 2), "max_drift_pts": max_sweep_drift},
                        kb_source="3Vxgq_wnH8E",
                    )
                else:
                    log.emit(
                        timestamp=ts, symbol=snapshot.symbol, phase=phase,
                        severity=Severity.SIGNAL, category=Category.SETUP,
                        title=f"Liquidity Sweep 3/3 Confirmed @ {w.level_name}",
                        message=f"Location + Non-pulled + Reclaim held {w.reclaimed_bars}×5m (30 min).",
                        dedupe_key=f"sweep_confirm_{w.level_name}", cooldown_seconds=1800,
                        evidence={
                            "direction": sweep_dir,
                            "entry_price": fp.close,
                            "level": w.level_name,
                            "level_price": w.level_price,
                            "drift_pts": round(drift_pts, 2),
                            "sweep_side": w.side,
                        },
                        kb_source="3Vxgq_wnH8E",
                    )
            else:
                active.append(w)

        # Start new watch on bar 1 when bar pokes beyond key level & rejects back inside with absorption
        pulled_nearby = any(e.status == "PULLED" and not e.low_confidence for e in snapshot.heatmap_events)
        for nm, px, side in sweep_lvls:
            if px is None:
                continue
            already = any(w.level_name == nm and not w.failed for w in active)
            if already or pulled_nearby:
                continue
            if side == "LOW" and fp.low < px < fp.close and fp.bar_delta > 0:
                active.append(SweepWatch(nm, float(px), "LOW", ts, reclaimed_bars=1))
            elif side == "HIGH" and fp.high > px > fp.close and fp.bar_delta < 0:
                active.append(SweepWatch(nm, float(px), "HIGH", ts, reclaimed_bars=1))
        state.sweep_watches = active

    def _check_breakout_filter(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        fp: FootprintBar,
        config: EngineConfig,
        spec: IndexSpec,
        phase: SessionPhase,
        ts: datetime,
        log: NotificationLog,
    ) -> None:
        prof = snapshot.profile
        fl = snapshot.flow
        # IB15 breakout cannot fire before 09:30 IST while IB15 is still forming
        if (ts.hour, ts.minute) < (9, 30):
            return
        if prof.ib15_high is None or prof.ib15_low is None or fl.vwap is None:
            return
        if len(snapshot.recent_5m_bars) < 2:
            return
        prev_b = snapshot.recent_5m_bars[-2]
        broke_up = fp.close > prof.ib15_high and prev_b.close > prof.ib15_high and fp.close > fl.vwap
        broke_dn = fp.close < prof.ib15_low and prev_b.close < prof.ib15_low and fp.close < fl.vwap
        if not (broke_up or broke_dn):
            return
        # Fail-closed when options weather is DEGRADED (do not silently bypass charm context)
        if state.charm_quadrant == "DEGRADED":
            return
        # Model charm sign is a context tag only. NSE hedging is unmeasured, so it
        # must not block the IB15 3-check watch.
        if broke_up and "Call-Heavy × Charm Positive" in state.charm_quadrant:
            log.emit(
                timestamp=ts, symbol=snapshot.symbol, phase=phase,
                severity=Severity.WARNING, category=Category.PITFALL,
                title="UP Breakout Tagged (Call-Heavy × +Charm Context)",
                message="Upside IB15 break coincides with positive model charm sign (NSE hedging unmeasured; context tag only).",
                dedupe_key="bo_blocked_charm_up", cooldown_seconds=1800,
                kb_source="2xHSakFev-M",
            )
        if broke_dn and "Put-Heavy × Charm Negative" in state.charm_quadrant:
            log.emit(
                timestamp=ts, symbol=snapshot.symbol, phase=phase,
                severity=Severity.WARNING, category=Category.PITFALL,
                title="DOWN Breakout Tagged (Put-Heavy × −Charm Context)",
                message="Downside IB15 break coincides with negative model charm sign (NSE hedging unmeasured; context tag only).",
                dedupe_key="bo_blocked_charm_dn", cooldown_seconds=1800,
                kb_source="2xHSakFev-M",
            )
        if fl.relative_volume >= 1.2:
            dir_s = "UP" if broke_up else "DOWN"
            log.emit(
                timestamp=ts, symbol=snapshot.symbol, phase=phase,
                severity=Severity.ACTIONABLE, category=Category.SETUP,
                title=f"IB15 Breakout 3-Check Watch ({dir_s})",
                message=f"2 closes outside IB15 + VWAP aligned + RelVol {fl.relative_volume:.2f}×. Wait for light retest (<0.85×).",
                dedupe_key=f"ib15_bo_{dir_s}", cooldown_seconds=900,
                kb_source="VHg75UuIOBg",
            )
        elif fl.relative_volume < 0.85:
            # Light-volume retest holding broken IB15 edge
            if broke_up and abs(fp.low - prof.ib15_high) <= spec.level_proximity_pts:
                log.emit(
                    timestamp=ts, symbol=snapshot.symbol, phase=phase,
                    severity=Severity.ACTIONABLE, category=Category.SETUP,
                    title="IB15 Light-Volume Retest Hold (UP)",
                    message=f"RelVol {fl.relative_volume:.2f}× retest held broken IB15_H {prof.ib15_high:.1f}.",
                    dedupe_key="ib15_retest_UP", cooldown_seconds=900,
                    kb_source="VHg75UuIOBg",
                )
            elif broke_dn and abs(fp.high - prof.ib15_low) <= spec.level_proximity_pts:
                log.emit(
                    timestamp=ts, symbol=snapshot.symbol, phase=phase,
                    severity=Severity.ACTIONABLE, category=Category.SETUP,
                    title="IB15 Light-Volume Retest Hold (DOWN)",
                    message=f"RelVol {fl.relative_volume:.2f}× retest held broken IB15_L {prof.ib15_low:.1f}.",
                    dedupe_key="ib15_retest_DOWN", cooldown_seconds=900,
                    kb_source="VHg75UuIOBg",
                )

    def _classify_punch(self, p: PendingDeepTrade, nxt: FootprintBar) -> Optional[str]:
        bull_close = nxt.close > p.high
        bear_close = nxt.close < p.low
        if p.side == "SELL" and p.zone == "BODY" and bull_close:
            return "1_RAISED_GUARD_BULL"
        if p.side == "BUY" and p.zone == "BODY" and bull_close:
            return "2_CLEAN_PUNCH_BULL"
        if p.side == "BUY" and p.zone == "TOP_WICK" and bear_close:
            return "3_PUNCH_TO_WALL_BEAR"
        if p.side == "SELL" and p.zone == "TOP_WICK" and bear_close:
            return "4_COUNTER_PUNCH_BEAR"
        if p.side == "BUY" and p.zone == "BODY" and bear_close:
            return "5_RAISED_GUARD_BEAR"
        if p.side == "SELL" and p.zone == "BODY" and bear_close:
            return "6_CLEAN_PUNCH_BEAR"
        if p.side == "SELL" and p.zone == "BOTTOM_WICK" and bull_close:
            return "7_TRAPPED_SELL_WALL_BULL"
        if p.side == "BUY" and p.zone == "BOTTOM_WICK" and bull_close:
            return "8_COUNTER_PUNCH_BULL"
        return None


class TradeExitMonitor:
    """Evaluates user-registered ActiveTrades via 4 Exit Questions + Smoke Break / Loud Room / Options Override."""

    def evaluate(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        phase: SessionPhase,
        config: EngineConfig,
        log: NotificationLog,
        store: Any = None,
    ) -> None:
        fp = snapshot.latest_footprint
        if fp is None or not fp.is_closed:
            return
        if state.last_exit_fp_ts == fp.timestamp:
            return
        state.last_exit_fp_ts = fp.timestamp

        # Sync any trades supplied on the snapshot while preserving runtime stall counters
        for incoming in snapshot.active_trades:
            if incoming.trade_id not in state.active_trades:
                state.active_trades[incoming.trade_id] = incoming

        if not state.active_trades:
            state.last_exit_verdict = "NO_POSITION"
            return

        ts = to_ist_naive(snapshot.timestamp)
        rel_vol = snapshot.flow.relative_volume
        opts = snapshot.options
        s_date = ts.date().isoformat()

        verdict_rank = {
            "HOLD": 0,
            "SMOKE_BREAK_HOLD": 1,
            "OPT_HEADWIND_CAUTION": 2,
            "LOUD_ROOM_EXIT": 3,
            "STOP_BREACHED_EXIT": 4,
        }
        agg_verdict = "HOLD"

        for trade in state.active_trades.values():
            is_long = trade.side.upper() == "LONG"
            # A6: Check registered stop_price FIRST on every closed bar (never print SMOKE_BREAK_HOLD after stop hit!)
            stop_hit = (
                trade.stop_price is not None
                and trade.stop_price > 0
                and ((is_long and fp.low <= trade.stop_price) or ((not is_long) and fp.high >= trade.stop_price))
            )
            if stop_hit:
                trade.last_exit_verdict = "STOP_BREACHED_EXIT"
                state.last_exit_verdict = "STOP_BREACHED_EXIT"
                if verdict_rank["STOP_BREACHED_EXIT"] > verdict_rank.get(agg_verdict, 0):
                    agg_verdict = "STOP_BREACHED_EXIT"
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.CRITICAL,
                    category=Category.EXIT,
                    title=f"Trade {trade.trade_id}: STOP BREACHED — Exit Review",
                    message=(
                        f"Bar traded through registered stop {trade.stop_price:.1f} "
                        f"({'low ' + f'{fp.low:.1f}' if is_long else 'high ' + f'{fp.high:.1f}'})."
                    ),
                    dedupe_key=f"stop_hit_{trade.trade_id}",
                    cooldown_seconds=300,
                    kb_source="rscCaTGd9-I",
                )
                continue
            aligned_delta = (fp.bar_delta > 0) if is_long else (fp.bar_delta < 0)
            curr_ext = fp.high if is_long else fp.low
            made_new_ext = False
            if trade.best_favorable_price is None:
                trade.best_favorable_price = curr_ext
                made_new_ext = True
            elif (is_long and curr_ext > trade.best_favorable_price) or (not is_long and curr_ext < trade.best_favorable_price):
                trade.best_favorable_price = curr_ext
                made_new_ext = True

            # Symmetric Options Headwind Override (skip when options context is stale/degraded!)
            opt_headwind = False
            if (not opts.is_stale) and opts.net_gex is not None and opts.net_gex < 0 and opts.charm_net is not None:
                if is_long and opts.charm_net > 0:
                    opt_headwind = True
                elif (not is_long) and opts.charm_net < 0:
                    opt_headwind = True
            if (not opts.is_stale) and (not is_long) and opts.vanna_net is not None and opts.vanna_net > 0 and opts.iv_change_since_open <= -1.5:
                opt_headwind = True

            # Trap 1: Smoke Break (low volume, aligned delta -> HOLD)
            if rel_vol < 0.80 and aligned_delta:
                trade.last_exit_verdict = "SMOKE_BREAK_HOLD"
                state.last_exit_verdict = "SMOKE_BREAK_HOLD"
                log.emit(
                    timestamp=ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.INFO,
                    category=Category.EXIT,
                    title=f"Trade {trade.trade_id}: Smoke Break — Hold",
                    message=f"Quiet bar (RelVol {rel_vol:.2f}×) with aligned delta ({fp.bar_delta:+.0f}).",
                    dedupe_key=f"smoke_break_{trade.trade_id}",
                    cooldown_seconds=300,
                    kb_source="rscCaTGd9-I",
                )
            else:
                # Trap 2: Loud Room Stopped Moving (2 heavy aligned bars without new extreme)
                if rel_vol >= 1.25 and aligned_delta and not made_new_ext:
                    trade.bars_stalled_with_heavy_flow += 1
                elif made_new_ext:
                    trade.bars_stalled_with_heavy_flow = 0

                if trade.bars_stalled_with_heavy_flow >= 2:
                    trade.last_exit_verdict = "LOUD_ROOM_EXIT"
                    state.last_exit_verdict = "LOUD_ROOM_EXIT"
                    log.emit(
                        timestamp=ts,
                        symbol=snapshot.symbol,
                        phase=phase,
                        severity=Severity.CRITICAL,
                        category=Category.EXIT,
                        title=f"CRITICAL EXIT CHECK — {trade.trade_id}: Loud Room Stalled",
                        message=(
                            f"{trade.bars_stalled_with_heavy_flow} heavy-volume bars with aligned delta "
                            "failed to print a new extreme (possible passive absorption)."
                        ),
                        dedupe_key=f"loud_room_{trade.trade_id}",
                        cooldown_seconds=120,
                        kb_source="rscCaTGd9-I",
                    )
                elif opt_headwind:
                    trade.last_exit_verdict = "OPT_HEADWIND_CAUTION"
                    state.last_exit_verdict = "OPT_HEADWIND_CAUTION"
                    log.emit(
                        timestamp=ts,
                        symbol=snapshot.symbol,
                        phase=phase,
                        severity=Severity.WARNING,
                        category=Category.EXIT,
                        title=f"Trade {trade.trade_id}: Symmetric Options Headwind",
                        message="Put-heavy book with opposing signed charm — consider tightening stop / partials.",
                        dedupe_key=f"opt_headwind_{trade.trade_id}",
                        cooldown_seconds=600,
                        kb_source="bPtuMpO7rDU",
                    )
                else:
                    trade.last_exit_verdict = "HOLD"
                    state.last_exit_verdict = "HOLD"

            if verdict_rank.get(trade.last_exit_verdict, 0) >= verdict_rank.get(agg_verdict, 0):
                agg_verdict = trade.last_exit_verdict
            if store is not None:
                try:
                    store.upsert_trade(trade, s_date, status="OPEN")
                except Exception:
                    pass
        if state.active_trades:
            state.last_exit_verdict = agg_verdict


class MonteCarloMonitor:
    """Monitors live R-unit equity drawdown via seeded 1,000-path bootstrap reshuffle."""

    def _compute_p5_dd(self, rs: List[float], n_paths: int = 1000, seed: int = 42) -> float:
        import random
        rng = random.Random(seed)
        k = len(rs)
        dds: List[float] = []
        for _ in range(n_paths):
            eq = pk = dd = 0.0
            for _ in range(k):
                eq += rs[rng.randrange(k)]
                if eq > pk:
                    pk = eq
                cur_dd = pk - eq
                if cur_dd > dd:
                    dd = cur_dd
            dds.append(dd)
        dds.sort()
        idx = int(0.95 * (n_paths - 1))  # 95th pct max DD = 5th pct equity floor
        return round(dds[idx], 2)

    def evaluate(
        self,
        snapshot: MarketSnapshot,
        state: SymbolSessionState,
        phase: SessionPhase,
        config: EngineConfig,
        log: NotificationLog,
    ) -> None:
        rs = [float(x) for x in snapshot.closed_trade_r_results if math.isfinite(float(x))]
        if not rs:
            state.mc_mode = "NO_TRADES"
            state.mc_live_dd_r = 0.0
            state.mc_p5_dd_r = config.monte_carlo_dd_cone_r
            state.mc_drift_active = False
            return
        equity = peak = max_dd = 0.0
        for r in rs:
            equity += r
            if equity > peak:
                peak = equity
            if (peak - equity) > max_dd:
                max_dd = peak - equity
        state.mc_live_dd_r = round(max_dd, 2)

        if len(rs) >= 10:
            state.mc_mode = "BOOTSTRAP_1000"
            floor_r = self._compute_p5_dd(rs)
        else:
            state.mc_mode = "THRESHOLD"
            floor_r = float(config.monte_carlo_dd_cone_r)
        state.mc_p5_dd_r = round(floor_r, 2)

        if max_dd >= floor_r and floor_r > 0:
            state.mc_drift_active = True
            log.emit(
                timestamp=to_ist_naive(snapshot.timestamp),
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.CRITICAL,
                category=Category.RISK,
                title="EDGE_OR_REGIME_DRIFT — Lower Monte Carlo Cone Breached",
                message=f"Live R-drawdown {max_dd:.2f}R ≥ cone floor {floor_r:.2f}R ({state.mc_mode}). Pause & review.",
                dedupe_key="mc_cone_breach",
                cooldown_seconds=3600,
                kb_source="Qr0ZwIyTqOw",
            )
        else:
            state.mc_drift_active = False

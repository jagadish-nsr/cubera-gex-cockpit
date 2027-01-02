"""End-to-end automated intraday workflow orchestrator."""

from __future__ import annotations

import math
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import config

_log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

from .detectors import (
    FlightPlanEngine,
    IBAndDayTypeMonitor,
    MonteCarloMonitor,
    OrderFlowAndWallEngine,
    RegimeMonitor,
    SymbolSessionState,
    TradeExitMonitor,
    VWAPMonitor,
)
from .models import (
    ActiveTrade,
    Category,
    EngineConfig,
    FlightPlan,
    IndexSymbol,
    MarketSnapshot,
    NotificationEvent,
    SIGN_MODEL,
    SessionPhase,
    Severity,
)
from .notifications import NotificationLog, to_ist_naive
from .store import WorkflowStore


def resolve_session_phase(ts: datetime, *, is_expiry: bool = False) -> SessionPhase:
    """Map any timestamp (converted to IST) to NSE/BSE session phase using ``config.py``.

    Respects CAS 2.0 (2026-12-07):
      * Expiring index derivatives cease at ``config.EXPIRING_INDEX_CEASE_MIN`` (15:30 IST).
      * Non-expiring F&O runs through ``config.FNO_CLOSE_MIN`` (15:40 IST).
      * Muhurat special sessions use ``data.session_calendar.clock_for``.
    """
    ist = to_ist_naive(ts)
    t_min = ist.hour * 60 + ist.minute

    open_min = int(getattr(config, "MARKET_OPEN_MIN", 9 * 60 + 15))
    cash_close_min = int(getattr(config, "CASH_CLOSE_MIN", 15 * 60 + 30))
    fno_close_min = int(getattr(config, "FNO_CLOSE_MIN", 15 * 60 + 40))
    exp_cease_min = int(getattr(config, "EXPIRING_INDEX_CEASE_MIN", 15 * 60 + 30))
    preopen_min = 9 * 60

    try:
        from data.session_calendar import clock_for, is_muhurat_session
        if is_muhurat_session(ist.date()):
            clk = clock_for(ist.date())
            open_min = int(getattr(clk, "open_min", open_min))
            preopen_min = int(getattr(clk, "preopen_min", max(0, open_min - 15)))
            fno_close_min = int(getattr(clk, "fno_close_min", fno_close_min))
            cash_close_min = fno_close_min
            exp_cease_min = fno_close_min
    except Exception:
        pass

    close_cut = exp_cease_min if is_expiry else cash_close_min
    if t_min < preopen_min:
        return SessionPhase.PRE_MARKET
    if t_min < open_min:
        return SessionPhase.PRE_OPEN_AUCTION
    if t_min < open_min + 60:
        return SessionPhase.OPEN_AND_IB
    if t_min < min(14 * 60, close_cut):
        return SessionPhase.ACTIVE_AUCTION
    if t_min < close_cut:
        return SessionPhase.AFTERNOON_CHARM_AND_CLOSE
    if t_min < fno_close_min:
        return SessionPhase.CLOSING_SESSION
    return SessionPhase.POST_MARKET


class IntradayWorkflowEngine:
    """Orchestrates pre-market, pre-open, IB, active auction, afternoon charm, and exit checks."""

    def __init__(
        self,
        config: Optional[EngineConfig] = None,
        log_path: Optional[Path] = None,
        store: Optional[WorkflowStore] = None,
    ) -> None:
        self.config = config or EngineConfig()
        self.store = store
        self.log = NotificationLog(
            default_cooldown_seconds=self.config.default_cooldown_seconds,
            jsonl_path=log_path,
            on_persist=(store.save_notification if store is not None else None),
        )
        self._states: Dict[IndexSymbol, SymbolSessionState] = {}
        self._latest_snapshots: Dict[IndexSymbol, MarketSnapshot] = {}
        self._locks_guard = threading.Lock()
        self._symbol_locks: Dict[IndexSymbol, threading.RLock] = {}
        self._boot_restored = False
        self._refresh_errors: Dict[IndexSymbol, str] = {}
        self._last_refresh_ts: Dict[IndexSymbol, str] = {}

        self._regime = RegimeMonitor()
        self._flight_plans = FlightPlanEngine()
        self._ib_day = IBAndDayTypeMonitor()
        self._vwap = VWAPMonitor()
        self._order_flow = OrderFlowAndWallEngine()
        self._exit_monitor = TradeExitMonitor()
        self._mc_monitor = MonteCarloMonitor()

    def _symbol_lock(self, symbol: IndexSymbol) -> threading.RLock:
        with self._locks_guard:
            lk = self._symbol_locks.get(symbol)
            if lk is None:
                lk = threading.RLock()
                self._symbol_locks[symbol] = lk
            return lk

    def _ensure_boot_restored(self) -> None:
        if self._boot_restored or self.store is None:
            return
        with self._locks_guard:
            if self._boot_restored:
                return
            self._boot_restored = True
            try:
                self.log.seed_seq(self.store.max_seq())
            except Exception as exc:
                _log.warning("Workflow boot seq restore failed: %s", exc)
            try:
                since = (datetime.now(IST).replace(tzinfo=None) - timedelta(hours=24)).isoformat()
                self.log.seed_cooldowns(self.store.load_recent_cooldowns(since))
            except Exception as exc:
                _log.warning("Workflow boot cooldown restore failed: %s", exc)

    def record_refresh_error(self, symbol: IndexSymbol, error_msg: str) -> None:
        with self._symbol_lock(symbol):
            self._refresh_errors[symbol] = str(error_msg)

    def clear_refresh_error(self, symbol: IndexSymbol, ts: Optional[datetime] = None) -> None:
        with self._symbol_lock(symbol):
            self._refresh_errors.pop(symbol, None)
            stamp = (ts or datetime.now(IST)).isoformat()
            self._last_refresh_ts[symbol] = stamp

    def get_state(self, symbol: IndexSymbol) -> SymbolSessionState:
        with self._symbol_lock(symbol):
            if symbol not in self._states:
                self._states[symbol] = SymbolSessionState()
            return self._states[symbol]

    def get_latest_snapshot(self, symbol: IndexSymbol) -> Optional[MarketSnapshot]:
        with self._symbol_lock(symbol):
            return self._latest_snapshots.get(symbol)

    def register_flight_plan(self, symbol: IndexSymbol, plan: FlightPlan, session_date: str) -> FlightPlan:
        with self._symbol_lock(symbol):
            self._ensure_boot_restored()
            state = self.get_state(symbol)
            state.flight_plans = [p for p in state.flight_plans if p.plan_id != plan.plan_id]
            state.flight_plans.append(plan)
            if self.store is not None:
                self.store.upsert_flight_plan(symbol, session_date, plan)
            return plan

    def register_trade(self, trade: ActiveTrade, session_date: str) -> ActiveTrade:
        with self._symbol_lock(trade.symbol):
            self._ensure_boot_restored()
            state = self.get_state(trade.symbol)
            is_new = trade.trade_id not in state.active_trades
            state.active_trades[trade.trade_id] = trade
            if is_new:
                state.trades_triggered_today += 1
            if self.store is not None:
                self.store.upsert_trade(trade, session_date, status="OPEN")
                try:
                    self.store.merge_session_state(
                        trade.symbol,
                        session_date,
                        {"trades_triggered_today": state.trades_triggered_today},
                    )
                except Exception:
                    pass
            return trade

    def close_trade(self, symbol: IndexSymbol, trade_id: str, r_result: float) -> bool:
        with self._symbol_lock(symbol):
            self._ensure_boot_restored()
            state = self.get_state(symbol)
            existed = state.active_trades.pop(trade_id, None) is not None
            if self.store is not None:
                existed = self.store.close_trade(trade_id, r_result, symbol=symbol.value) or existed
            return existed

    def process_snapshot(self, snapshot: MarketSnapshot) -> List[NotificationEvent]:
        with self._symbol_lock(snapshot.symbol):
            return self._process_snapshot_locked(snapshot)

    def _process_snapshot_locked(self, snapshot: MarketSnapshot) -> List[NotificationEvent]:
        self._ensure_boot_restored()
        start_seq = self.log.current_seq
        ist_ts = to_ist_naive(snapshot.timestamp)
        phase = resolve_session_phase(ist_ts, is_expiry=snapshot.options.is_expiry_day)
        state = self.get_state(snapshot.symbol)
        spec = self.config.spec_for(snapshot.symbol)

        if state.session_date != ist_ts.date():
            state = SymbolSessionState(session_date=ist_ts.date())
            self._states[snapshot.symbol] = state
            if self.store is not None:
                try:
                    for fp in self.store.load_flight_plans(snapshot.symbol, ist_ts.date().isoformat()):
                        state.flight_plans.append(fp)
                    for tr in self.store.load_open_trades(snapshot.symbol):
                        state.active_trades[tr.trade_id] = tr
                    saved = self.store.load_session_state(snapshot.symbol, ist_ts.date().isoformat())
                    if isinstance(saved, dict):
                        state.trades_triggered_today = int(saved.get("trades_triggered_today", 0))
                        raw_fp_ts = saved.get("last_fp_ts")
                        if raw_fp_ts:
                            try:
                                state.last_fp_ts = to_ist_naive(datetime.fromisoformat(str(raw_fp_ts)))
                            except Exception:
                                pass
                except Exception:
                    pass

        if not math.isfinite(snapshot.spot_price) or snapshot.spot_price <= 0:
            self.log.emit(
                timestamp=ist_ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.CRITICAL,
                category=Category.HEALTH,
                title="Invalid Spot Price in Snapshot",
                message=f"Rejected snapshot with non-finite/non-positive spot={snapshot.spot_price}.",
                dedupe_key="invalid_spot_price",
                cooldown_seconds=60,
            )
            return self.log.list_since(start_seq, symbol=snapshot.symbol)

        self._latest_snapshots[snapshot.symbol] = snapshot

        # Skip all phase/feed/signal alerts on non-session days while allowing Muhurat sessions (fail-closed!)
        try:
            try:
                from data.session_calendar import is_live_session_day
                is_trading_today = bool(is_live_session_day(ist_ts.date()))
            except ImportError:
                from data.holidays import is_trading_day
                is_trading_today = bool(is_trading_day(ist_ts.date()))
        except Exception as exc:
            _log.warning("Workflow holiday check failed for %s (failing closed): %s", ist_ts.date(), exc)
            is_trading_today = False
        if not is_trading_today:
            state.current_phase = phase
            return self.log.list_since(start_seq, symbol=snapshot.symbol)

        if state.current_phase != phase:
            state.current_phase = phase
            self.log.emit(
                timestamp=ist_ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.INFO,
                category=Category.SESSION,
                title=f"Session Phase -> {phase.value}",
                message=f"{snapshot.symbol.value} entered {phase.value} @ {ist_ts.strftime('%H:%M:%S')} IST.",
                dedupe_key=f"phase_{phase.value}",
                cooldown_seconds=3600,
            )

        if phase in (SessionPhase.PRE_MARKET, SessionPhase.PRE_OPEN_AUCTION) or not state.pre_market_completed:
            self._flight_plans.run_pre_market(snapshot, state, self.config, spec, self.log, store=self.store)

        if phase == SessionPhase.PRE_OPEN_AUCTION and not state.pre_open_logged:
            state.pre_open_logged = True
            self.log.emit(
                timestamp=ist_ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.INFO,
                category=Category.SESSION,
                title="NSE/BSE Pre-Open Equilibrium Window (09:00-09:15 IST)",
                message="Collecting indicative equilibrium price & gap vs prior Value Area before 09:15 F&O open.",
                dedupe_key="pre_open_auction",
                cooldown_seconds=1800,
            )

        self._regime.evaluate(snapshot, state, phase, self.config, spec, self.log)

        fut_limit = self.config.futures_stale_limit_for(snapshot.symbol)
        # Two-tier freshness: depth heartbeat must be fresh AND LTP must not be frozen (>3x quiet-tape limit)
        ltp_hard_limit = max(3.0 * fut_limit, 60.0)
        if snapshot.futures_depth_age_sec is not None:
            depth_ok = snapshot.futures_depth_age_sec <= fut_limit
            ltp_ok = snapshot.futures_feed_age_sec <= ltp_hard_limit
            eff_age = max(snapshot.futures_depth_age_sec, snapshot.futures_feed_age_sec if not ltp_ok else 0.0)
            futures_healthy = snapshot.has_valid_futures and depth_ok and ltp_ok
        else:
            eff_age = snapshot.futures_feed_age_sec
            futures_healthy = snapshot.has_valid_futures and eff_age <= fut_limit
        if not futures_healthy and phase in (
            SessionPhase.OPEN_AND_IB,
            SessionPhase.ACTIVE_AUCTION,
            SessionPhase.AFTERNOON_CHARM_AND_CLOSE,
        ):
            # Fail-safe gating is IMMEDIATE on tick 1; CRITICAL alert debounces on ELAPSED stale time
            # (poll-rate independent: same behavior whether polled every 15s or 60s).
            state.last_gate1_state = "FUT_STALE"
            state.last_gate3_state = "HALTED"
            if state.futures_stale_since is None:
                state.futures_stale_since = ist_ts
            stale_elapsed = max(0.0, (ist_ts - state.futures_stale_since).total_seconds())
            should_alert = (not snapshot.has_valid_futures) or (stale_elapsed >= self.config.futures_stale_alert_delay_sec)
            if should_alert and not state.futures_was_stale:
                state.futures_was_stale = True
                ev_stale = self.log.emit(
                    timestamp=ist_ts,
                    symbol=snapshot.symbol,
                    phase=phase,
                    severity=Severity.CRITICAL,
                    category=Category.HEALTH,
                    title="Futures Feed Missing/Stale — Order Flow & VWAP Halted",
                    message=(
                        f"has_futures={snapshot.has_valid_futures}, depth_age={snapshot.futures_depth_age_sec}, "
                        f"ltp_age={snapshot.futures_feed_age_sec:.1f}s (limit {fut_limit:.1f}s / hard {ltp_hard_limit:.0f}s, "
                        f"stale_for={stale_elapsed:.0f}s). Spot is NOT substituted."
                    ),
                    dedupe_key="futures_feed_stale",
                    cooldown_seconds=300,
                    kb_source="jJDaP7A3dbg",
                )
                state.futures_stale_emitted = ev_stale is not None
        elif futures_healthy:
            state.futures_stale_since = None
            if state.last_gate3_state == "HALTED":
                state.last_gate3_state = "WATCHING"
            if state.futures_was_stale:
                state.futures_was_stale = False
                was_emitted = state.futures_stale_emitted
                state.futures_stale_emitted = False
                if was_emitted:
                    self.log.emit(
                        timestamp=ist_ts,
                        symbol=snapshot.symbol,
                        phase=phase,
                        severity=Severity.INFO,
                        category=Category.HEALTH,
                        title="Futures Feed Recovered — Order Flow & VWAP Resumed",
                        message=f"Futures heartbeat age={eff_age:.1f}s (≤ {fut_limit:.1f}s).",
                        dedupe_key="futures_feed_recovered",
                        cooldown_seconds=0,
                    )

        if futures_healthy and phase in (
            SessionPhase.OPEN_AND_IB,
            SessionPhase.ACTIVE_AUCTION,
            SessionPhase.AFTERNOON_CHARM_AND_CLOSE,
        ):
            self._ib_day.evaluate(snapshot, state, phase, self.config, spec, self.log)
            self._vwap.evaluate(snapshot, state, phase, self.log)
            prev_bar_ts = state.last_fp_ts
            self._order_flow.evaluate(snapshot, state, phase, self.config, spec, self.log)
            if self.store is not None and state.last_fp_ts is not None and state.last_fp_ts != prev_bar_ts:
                try:
                    self.store.merge_session_state(
                        snapshot.symbol,
                        ist_ts.date().isoformat(),
                        {"last_fp_ts": state.last_fp_ts.isoformat()},
                    )
                except Exception:
                    pass
            tick_events = self.log.list_since(start_seq, symbol=snapshot.symbol)
            self._flight_plans.update_plan_statuses(
                snapshot, state, spec, phase, self.log, store=self.store, recent_events=tick_events
            )
            self._exit_monitor.evaluate(snapshot, state, phase, self.config, self.log, store=self.store)
            self._check_index_divergence(snapshot, ist_ts, phase)

        if phase in (
            SessionPhase.AFTERNOON_CHARM_AND_CLOSE,
            SessionPhase.CLOSING_SESSION,
            SessionPhase.POST_MARKET,
        ):
            self._run_afternoon_and_eod(snapshot, state, ist_ts, phase)

        self._mc_monitor.evaluate(snapshot, state, phase, self.config, self.log)
        emitted = self.log.list_since(start_seq, symbol=snapshot.symbol)

        # Automated signal outcome tracker (mirrors sentinel.db signal_outcomes)
        if self.store is not None and snapshot.has_valid_futures:
            s_date = ist_ts.date().isoformat()
            fut_px = float(snapshot.futures_price)  # type: ignore[arg-type]
            for ev in emitted:
                if ev.severity == Severity.SIGNAL and ev.category == Category.SETUP:
                    dir_hint = str((ev.evidence or {}).get("direction") or "").upper()
                    if not dir_hint:
                        hay = f"{ev.title} {ev.dedupe_key}".upper()
                        if any(tok in hay for tok in ("STALL", "DROP TRAP", "BREAKDOWN", "BEAR", "(DOWN)", "_DOWN", "_DN", "SELL", "BELOW")):
                            dir_hint = "SHORT"
                        elif any(tok in hay for tok in ("CATCH", "BREAKOUT", "BULL", "(UP)", "_UP", "BUY", "ABOVE")):
                            dir_hint = "LONG"
                        else:
                            _log.warning("Skipping outcome entry for ambiguous direction: %s (%s)", ev.dedupe_key, ev.title)
                            continue
                    try:
                        self.store.record_signal_entry(
                            event_id=ev.event_id,
                            symbol=ev.symbol.value,
                            session_date=s_date,
                            signal_ts=ev.timestamp.isoformat(),
                            dedupe_key=ev.dedupe_key,
                            title=ev.title,
                            direction=dir_hint,
                            entry_price=float((ev.evidence or {}).get("entry_price") or fut_px),
                        )
                    except Exception:
                        pass
            try:
                # Freeze ret_eod once POST_MARKET is reached (only update during active/closing session)
                if phase != SessionPhase.POST_MARKET:
                    self.store.update_signal_outcomes(snapshot.symbol.value, s_date, ist_ts, fut_px)
            except Exception:
                pass

        return emitted

    def _check_index_divergence(self, snapshot: MarketSnapshot, ist_ts: datetime, phase: SessionPhase) -> None:
        if len(self._latest_snapshots) < 2:
            return
        pos_syms = [
            s.value for s, snap in self._latest_snapshots.items()
            if (not snap.options.is_stale) and snap.options.net_gex is not None and snap.options.net_gex > 0
        ]
        neg_syms = [
            s.value for s, snap in self._latest_snapshots.items()
            if (not snap.options.is_stale) and snap.options.net_gex is not None and snap.options.net_gex < 0
        ]
        if pos_syms and neg_syms:
            self.log.emit(
                timestamp=ist_ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.ACTIONABLE,
                category=Category.REGIME,
                title="Cross-Index Book-Balance Divergence",
                message=f"Call-heavy=[{','.join(pos_syms)}] vs Put-heavy=[{','.join(neg_syms)}].",
                dedupe_key="cross_index_gex_div",
                cooldown_seconds=900,
                kb_source="bTa14W6jll8",
            )

    def _run_afternoon_and_eod(
        self, snapshot: MarketSnapshot, state: SymbolSessionState, ist_ts: datetime, phase: SessionPhase
    ) -> None:
        opts = snapshot.options
        cur_min = ist_ts.hour * 60 + ist_ts.minute
        # Respect Muhurat / non-standard session clocks when available
        charm_start_min, carry_min, eod_min = 14 * 60, 14 * 60 + 45, 15 * 60 + 25
        try:
            from data.session_calendar import clock_for
            clk = clock_for(ist_ts.date())
            if clk is not None and getattr(clk, "close_cut", None) is not None and clk.close_cut != 15 * 60 + 30:
                close_m = int(clk.close_cut)
                charm_start_min = close_m - 30
                carry_min = close_m - 15
                eod_min = close_m - 5
        except Exception:
            pass

        if (not opts.is_stale) and (not state.afternoon_charm_warned) and cur_min >= charm_start_min and phase == SessionPhase.AFTERNOON_CHARM_AND_CLOSE:
            state.afternoon_charm_warned = True
            expiry_note = "EXPIRY DAY (0DTE concentration / higher swing risk)! " if opts.is_expiry_day else ""
            self.log.emit(
                timestamp=ist_ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.WARNING if opts.is_expiry_day else Severity.ACTIONABLE,
                category=Category.REGIME,
                title="Afternoon Charm Acceleration Window (14:00-15:30 IST)",
                message=f"{expiry_note}Signed charm={opts.charm_net} (short_call_short_put).",
                dedupe_key="afternoon_charm_accel",
                cooldown_seconds=7200,
                kb_source="bPtuMpO7rDU",
            )

        if (not opts.is_stale) and (not state.carryover_logged) and cur_min >= carry_min and opts.all_minus_0dte_gex is not None:
            state.carryover_logged = True
            carry_dir = "CALL_HEAVY" if opts.all_minus_0dte_gex >= 0 else "PUT_HEAVY"
            self.log.emit(
                timestamp=ist_ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.INFO,
                category=Category.REGIME,
                title=f"Carryover Book Preview (All - 0DTE): {carry_dir}",
                message=f"Ex-0DTE net GEX = {opts.all_minus_0dte_gex:,.0f}.",
                dedupe_key="carryover_gex_preview",
                cooldown_seconds=14400,
                kb_source="bPtuMpO7rDU",
            )

        if phase == SessionPhase.CLOSING_SESSION and not state.closing_logged:
            state.closing_logged = True
            self.log.emit(
                timestamp=ist_ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.INFO,
                category=Category.SESSION,
                title="Closing Session (15:30-15:40 IST) — Entries Halted",
                message="F&O closed; cash closing adjustment active. 15:00-15:30 prints excluded from tails.",
                dedupe_key="closing_session_halt",
                cooldown_seconds=14400,
            )

        if not state.eod_magnets_logged and (
            cur_min >= eod_min or phase in (SessionPhase.CLOSING_SESSION, SessionPhase.POST_MARKET)
        ):
            state.eod_magnets_logged = True
            prof = snapshot.profile
            for p in state.flight_plans:
                if p.status in ("ARMED", "VALIDATED"):
                    p.status = "EXPIRED"
                    if self.store is not None:
                        try:
                            self.store.upsert_flight_plan(snapshot.symbol, ist_ts.date().isoformat(), p)
                        except Exception:
                            pass
            self.log.emit(
                timestamp=ist_ts,
                symbol=snapshot.symbol,
                phase=phase,
                severity=Severity.INFO,
                category=Category.SESSION,
                title="EOD Unfinished Business & Magnets Logged",
                message=(
                    f"nPOCs={prof.naked_pocs}, SinglePrints={prof.single_print_zones}, "
                    f"PoorH={prof.poor_highs}, PoorL={prof.poor_lows}."
                ),
                dedupe_key="eod_magnets_logged",
                cooldown_seconds=14400,
            )

    def build_state_payload(self, symbol: IndexSymbol) -> Dict[str, Any]:
        with self._symbol_lock(symbol):
            return self._build_state_payload_locked(symbol)

    def _build_state_payload_locked(self, symbol: IndexSymbol) -> Dict[str, Any]:
        """Serialize the complete UI state for ``GET /api/workflow/state``."""
        spec = self.config.spec_for(symbol)
        state = self.get_state(symbol)
        snap = self._latest_snapshots.get(symbol)
        rs = (
            self.store.load_closed_r_results(symbol)
            if self.store is not None
            else (list(snap.closed_trade_r_results) if snap else [])
        )
        return {
            "symbol": spec.symbol.value,
            "label": spec.label,
            "lot_size": spec.lot_size,
            "has_weekly": spec.has_weekly,
            "exchange": spec.exchange,
            "strike_step": spec.strike_step,
            "freeze_qty": spec.freeze_qty,
            "roundtrip_cost_per_lot": spec.roundtrip_cost_per_lot,
            "sign_model": SIGN_MODEL,
            "no_auto_exec": True,
            "disclaimer": "Decision-support only. NSE dealer hedging is unmeasured; OI lags.",
            "phase": (state.current_phase or resolve_session_phase(datetime.now(IST), is_expiry=(snap.options.is_expiry_day if snap else False))).value,
            "spot_price": snap.spot_price if snap else None,
            "futures_price": snap.futures_price if snap else None,
            "has_valid_futures": snap.has_valid_futures if snap else False,
            "basis": round(snap.basis, 2) if (snap and snap.basis is not None) else None,
            "futures_feed_age_sec": snap.futures_feed_age_sec if snap else None,
            "futures_depth_age_sec": snap.futures_depth_age_sec if snap else None,
            "futures_stale_limit_sec": self.config.futures_stale_limit_for(symbol),
            "depth_tier": snap.depth_tier.value if snap else spec.depth_tier_default.value,
            "depth_slice_count": snap.depth_slice_count if snap else 0,
            "gates": {
                "map": state.last_gate1_state,
                "weather_score": state.scorecard_score,
                "weather_label": state.scorecard_label,
                "trigger": state.last_gate3_state,
                "exit": state.last_exit_verdict,
                "risk_budget": round(self.config.max_account_drawdown / 5.0, 2),
                "trades_today": state.trades_triggered_today,
                "max_trades": self.config.max_trades_per_session,
                "mc_drift": state.mc_drift_active,
                "mc_mode": state.mc_mode,
                "mc_p5_dd_r": state.mc_p5_dd_r,
                "mc_live_dd_r": state.mc_live_dd_r,
            },
            "options": (
                {
                    "net_gex": snap.options.net_gex,
                    "gex_0dte": snap.options.gex_0dte,
                    "all_minus_0dte_gex": snap.options.all_minus_0dte_gex,
                    "net_dex": snap.options.net_dex,
                    "gamma_flip": snap.options.gamma_flip,
                    "call_wall": snap.options.call_wall,
                    "put_wall": snap.options.put_wall,
                    "call_wall_fut": snap.spot_to_futures(snap.options.call_wall),
                    "put_wall_fut": snap.spot_to_futures(snap.options.put_wall),
                    "gamma_flip_fut": snap.spot_to_futures(snap.options.gamma_flip),
                    "charm_net": snap.options.charm_net,
                    "vanna_net": snap.options.vanna_net,
                    "atm_iv": snap.options.atm_iv,
                    "iv_change_since_open": snap.options.iv_change_since_open,
                    "iv_rank": snap.options.iv_rank,
                    "front_iv": snap.options.front_iv,
                    "back_iv": snap.options.back_iv,
                    "put_call_skew": snap.options.put_call_skew,
                    "rich_vs_fit_spread": snap.options.rich_vs_fit_spread,
                    "net_premium_flow": snap.options.net_premium_flow,
                    "is_expiry_day": snap.options.is_expiry_day,
                    "book_flip_conflict": snap.options.book_flip_conflict,
                    "gex_dex_conflict": snap.options.gex_dex_conflict,
                    "is_stale": snap.options.is_stale,
                    "age_seconds": snap.options.age_seconds,
                    "oi_timestamp": snap.options.oi_timestamp,
                    "options_window": snap.options.options_window,
                    "charm_quadrant": state.charm_quadrant,
                    "vanna_quadrant": state.vanna_quadrant,
                    "expected_daily_move": round(state.expected_daily_move, 2) if state.expected_daily_move else None,
                    "iv_unit": round(state.iv_unit, 2) if state.iv_unit else None,
                }
                if snap
                else None
            ),
            "profile": (
                {
                    "pd_vah": snap.profile.pd_vah,
                    "pd_poc": snap.profile.pd_poc,
                    "pd_val": snap.profile.pd_val,
                    "pd_high": snap.profile.pd_high,
                    "pd_low": snap.profile.pd_low,
                    "overnight_gap_pct": snap.profile.overnight_gap_pct,
                    "equal_highs": snap.profile.equal_highs,
                    "equal_lows": snap.profile.equal_lows,
                    "archetype_poc": snap.profile.archetype_poc,
                    "tpo_poc": snap.profile.tpo_poc,
                    "vpoc": snap.profile.vpoc,
                    "dev_vah": snap.profile.dev_vah,
                    "dev_val": snap.profile.dev_val,
                    "ib15_high": snap.profile.ib15_high,
                    "ib15_low": snap.profile.ib15_low,
                    "ib60_high": snap.profile.ib60_high,
                    "ib60_low": snap.profile.ib60_low,
                    "day_type": snap.profile.day_type,
                    "has_tail_high": snap.profile.has_tail_high,
                    "has_tail_low": snap.profile.has_tail_low,
                    "poor_highs": snap.profile.poor_highs,
                    "poor_lows": snap.profile.poor_lows,
                    "single_print_zones": snap.profile.single_print_zones,
                    "naked_pocs": snap.profile.naked_pocs,
                    "session_mode": snap.profile.session_mode,
                    "two_period_accept_above": snap.profile.two_period_accept_above,
                    "two_period_accept_below": snap.profile.two_period_accept_below,
                }
                if snap
                else None
            ),
            "flow": (
                {
                    "vwap": snap.flow.vwap,
                    "twap": snap.flow.twap,
                    "vwap_upper_2sd": snap.flow.vwap_upper_2sd,
                    "vwap_lower_2sd": snap.flow.vwap_lower_2sd,
                    "cvd_current": snap.flow.cvd_current,
                    "cvd_swing_trend": snap.flow.cvd_swing_trend,
                    "price_swing_trend": snap.flow.price_swing_trend,
                    "futures_oi_change": snap.flow.futures_oi_change,
                    "oi_cvd_quadrant": state.last_oi_cvd_quadrant,
                    "relative_volume": snap.flow.relative_volume,
                    "breadth_ratio": snap.flow.breadth_ratio,
                    "pitfall_flags": state.last_pitfall_flags,
                    "last_cvd_divergence": state.last_cvd_divergence,
                    "last_deep_trade_pattern": state.last_deep_trade_pattern,
                    "sweep_watches": len(state.sweep_watches),
                }
                if snap
                else None
            ),
            "latest_footprint": (
                {
                    "timestamp": snap.latest_footprint.timestamp.isoformat(),
                    "open": snap.latest_footprint.open,
                    "high": snap.latest_footprint.high,
                    "low": snap.latest_footprint.low,
                    "close": snap.latest_footprint.close,
                    "total_volume": snap.latest_footprint.total_volume,
                    "bar_delta": snap.latest_footprint.bar_delta,
                    "candle_poc": snap.latest_footprint.candle_poc,
                    "top_ratio": snap.latest_footprint.top_ratio,
                    "bottom_ratio": snap.latest_footprint.bottom_ratio,
                    "stacked_buy_imbalances": snap.latest_footprint.stacked_buy_imbalances,
                    "stacked_sell_imbalances": snap.latest_footprint.stacked_sell_imbalances,
                    "is_closed": snap.latest_footprint.is_closed,
                }
                if (snap and snap.latest_footprint)
                else None
            ),
            "radar": state.radar.to_dict() if state.radar else None,
            "flight_plans": [p.to_dict() for p in state.flight_plans],
            "active_trades": [t.to_dict() for t in state.active_trades.values()],
            "heatmap_events": [
                {
                    "price": e.price,
                    "side": e.side,
                    "visible_qty": e.visible_qty,
                    "traded_qty": e.traded_qty,
                    "status": e.status,
                    "depth_tier": e.depth_tier.value,
                    "low_confidence": e.low_confidence,
                }
                for e in (snap.heatmap_events if snap else [])
            ],
            "closed_trade_r_results": rs,
            "empirical_median_range_pts": snap.empirical_median_range_pts if snap else None,
            "has_live_snapshot": snap is not None,
            "refresh_error": self._refresh_errors.get(symbol),
            "last_refresh_ts": self._last_refresh_ts.get(symbol),
            "data_stale": bool(self._refresh_errors.get(symbol) or (snap is not None and snap.options.is_stale)),
            "is_last_good": bool(self._refresh_errors.get(symbol) and snap is not None),
        }

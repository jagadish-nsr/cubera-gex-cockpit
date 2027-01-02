"""Core data models, enums, and config-backed index specs for the Workflow Engine.

Operating rules (CLAUDE.md):
  * Index options only (NIFTY, BANKNIFTY, SENSEX).
  * Single source of truth for lot size, expiry, exchange, strike step: ``config.INDICES``.
    Never hardcode Nifty 75 / Bank Nifty 35 / Sensex 10, and never branch on
    ``"NIFTY" in symbol``.
  * One GEX sign convention: ``short_call_short_put`` (call magnitude minus put magnitude).
    POSITIVE = call-heavy, NEGATIVE = put-heavy. Hedging on NSE is unmeasured; OI lags.
  * Fail loud: never silently substitute Spot for missing/stale Futures.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

import config

SIGN_MODEL = "short_call_short_put"


class IndexSymbol(str, Enum):
    NIFTY = "NIFTY"
    BANKNIFTY = "BANKNIFTY"
    SENSEX = "SENSEX"


class SessionPhase(str, Enum):
    PRE_MARKET = "PRE_MARKET"                               # < 09:00 IST
    PRE_OPEN_AUCTION = "PRE_OPEN_AUCTION"                   # 09:00 - 09:15 IST
    OPEN_AND_IB = "OPEN_AND_IB"                             # 09:15 - 10:15 IST
    ACTIVE_AUCTION = "ACTIVE_AUCTION"                       # 10:15 - 14:00 IST
    AFTERNOON_CHARM_AND_CLOSE = "AFTERNOON_CHARM_AND_CLOSE" # 14:00 - 15:30 IST
    CLOSING_SESSION = "CLOSING_SESSION"                     # 15:30 - 15:40 IST
    POST_MARKET = "POST_MARKET"                             # > 15:40 IST


class Severity(str, Enum):
    INFO = "INFO"
    ACTIONABLE = "ACTIONABLE"
    SIGNAL = "SIGNAL"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class Category(str, Enum):
    RADAR = "RADAR"
    REGIME = "REGIME"
    LEVEL = "LEVEL"
    SETUP = "SETUP"
    PITFALL = "PITFALL"
    EXIT = "EXIT"
    RISK = "RISK"
    SESSION = "SESSION"
    HEALTH = "HEALTH"


class BarSignal(str, Enum):
    STEP_UP = "STEP_UP"
    STEP_DOWN = "STEP_DOWN"
    PAUSE = "PAUSE"


class TimeframeRegime(str, Enum):
    TRENDING_UP = "TRENDING_UP"
    RESTING_UP = "RESTING_UP"
    TRENDING_DOWN = "TRENDING_DOWN"
    RESTING_DOWN = "RESTING_DOWN"
    BALANCE = "BALANCE"


class RadarVerdict(str, Enum):
    CLEAR_SKY = "CLEAR_SKY"
    STORM = "STORM"
    MIXED_WEATHER = "MIXED_WEATHER"


class DepthTier(str, Enum):
    MBP_20 = "20L_MBP"
    MBP_5 = "5L_MBP"
    THIN = "THIN"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class IndexSpec:
    """Index specification backed directly by ``config.INDICES`` + ``WORKFLOW_INDEX_PARAMS``."""

    symbol: IndexSymbol
    label: str
    lot_size: int
    has_weekly: bool
    exchange: str
    strike_step: int
    freeze_qty: int
    tick_size: float
    level_proximity_pts: float
    flip_hysteresis_pts: float
    iceberg_min_qty: int
    stoprun_min_qty: int
    pos_gex_median_range_pts: float
    neg_gex_median_range_pts: float
    roundtrip_cost_per_lot: float
    depth_tier_default: DepthTier


def get_index_spec(symbol: IndexSymbol | str) -> IndexSpec:
    """Build an ``IndexSpec`` from ``config.INDICES`` (never hardcoded lots; raises on unknown)."""
    raw = symbol.value if isinstance(symbol, IndexSymbol) else str(symbol)
    norm = raw.upper().replace("-FUT", "").strip()
    if norm not in config.INDICES:
        raise ValueError(f"Unknown index symbol {symbol!r}; expected one of {list(config.INDICES.keys())}")
    key = config.index_key(norm)
    idx = config.INDICES[key]
    params = config.WORKFLOW_INDEX_PARAMS[key]
    default_depth = DepthTier.MBP_20 if idx.exchange.upper() == "NSE" else DepthTier.MBP_5
    return IndexSpec(
        symbol=IndexSymbol(key),
        label=idx.label,
        lot_size=int(idx.lot_size),
        has_weekly=bool(idx.has_weekly),
        exchange=idx.exchange,
        strike_step=int(idx.strike_step),
        freeze_qty=int(params["freeze_qty"]),
        tick_size=float(params["tick_size"]),
        level_proximity_pts=float(params["level_proximity_pts"]),
        flip_hysteresis_pts=float(params["flip_hysteresis_pts"]),
        iceberg_min_qty=int(params["iceberg_min_qty"]),
        stoprun_min_qty=int(params["stoprun_min_qty"]),
        pos_gex_median_range_pts=float(params["pos_gex_median_range_pts"]),
        neg_gex_median_range_pts=float(params["neg_gex_median_range_pts"]),
        roundtrip_cost_per_lot=float(params["roundtrip_cost_per_lot"]),
        depth_tier_default=default_depth,
    )


@dataclass(frozen=True)
class EngineConfig:
    """Global risk, feed-health, and detector thresholds."""

    max_account_drawdown: float = 100000.0
    max_trades_per_session: int = 2
    balance_pause_threshold: int = 3
    balance_confirm_closes: int = 2
    balance_edge_pct: float = 0.15
    default_cooldown_seconds: int = 180
    footprint_ratio_exhaustion: float = 10.0
    footprint_ratio_unfinished: float = 3.0
    ib_fuel_warn_ratio: float = 0.55
    high_iv_rank_threshold: float = 70.0
    low_iv_rank_threshold: float = 25.0
    program_vol_mult: float = 1.8
    program_breadth_extreme: float = 0.80
    futures_stale_limit_sec: float = 20.0       # NSE quiet-tape tolerance (was 5.0 -> false halts)
    sensex_futures_stale_limit_sec: float = 60.0 # BSE thinner futures print cadence
    futures_stale_alert_delay_sec: float = 90.0  # Elapsed stale time before CRITICAL alert (poll-rate independent)
    options_stale_limit_sec: float = 180.0
    monte_carlo_dd_cone_r: float = 8.0
    lunch_start_hhmm: Tuple[int, int] = (12, 0)
    lunch_end_hhmm: Tuple[int, int] = (13, 15)
    sweep_reclaim_hold_bars: int = 6  # 6 x 5m = 30 min

    def spec_for(self, symbol: IndexSymbol | str) -> IndexSpec:
        return get_index_spec(symbol)

    def futures_stale_limit_for(self, symbol: IndexSymbol | str) -> float:
        key = config.index_key(symbol.value if isinstance(symbol, IndexSymbol) else str(symbol))
        return self.sensex_futures_stale_limit_sec if key == "SENSEX" else self.futures_stale_limit_sec


@dataclass(frozen=True)
class Candle:
    """OHLC bar with mandatory completion flag."""

    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    is_closed: bool = True


@dataclass(frozen=True)
class OptionsContext:
    """Options positioning & IV surface metrics under ``short_call_short_put``."""

    net_gex: Optional[float] = None         # Call mag - Put mag (>0 call-heavy, <0 put-heavy)
    gex_0dte: Optional[float] = None
    net_dex: Optional[float] = None
    gamma_flip: Optional[float] = None      # Spot domain
    call_wall: Optional[float] = None       # Spot domain
    call_wall_2: Optional[float] = None
    put_wall: Optional[float] = None        # Spot domain
    put_wall_2: Optional[float] = None
    magnet: Optional[float] = None
    charm_net: Optional[float] = None       # Signed BS portfolio charm (short_call_short_put)
    vanna_net: Optional[float] = None       # Signed BS portfolio vanna (short_call_short_put)
    net_premium_flow: float = 0.0
    atm_iv: Optional[float] = None          # Annualized IV in percent (e.g. 14.5)
    iv_change_since_open: float = 0.0
    iv_rank: Optional[float] = None         # 0..100
    front_iv: Optional[float] = None
    back_iv: Optional[float] = None
    put_call_skew: Optional[float] = None   # 25d Put IV - 25d Call IV
    rich_vs_fit_spread: Optional[float] = None
    all_minus_0dte_gex: Optional[float] = None
    dte_days: Optional[float] = None
    is_expiry_day: bool = False
    book_flip_conflict: bool = False
    gex_dex_conflict: bool = False
    is_stale: bool = False
    age_seconds: float = 0.0
    sign_model: str = SIGN_MODEL
    oi_timestamp: Optional[str] = None
    options_window: Optional[str] = None


@dataclass(frozen=True)
class ProfileLevels:
    """Prior-day and developing TPO / Volume Profile levels (Futures domain)."""

    pd_vah: Optional[float] = None
    pd_poc: Optional[float] = None
    pd_val: Optional[float] = None
    pd_high: Optional[float] = None
    pd_low: Optional[float] = None
    tpo_poc: Optional[float] = None
    vpoc: Optional[float] = None
    dev_vah: Optional[float] = None
    dev_val: Optional[float] = None
    overnight_high: Optional[float] = None
    overnight_low: Optional[float] = None
    overnight_gap_pct: Optional[float] = None
    overnight_heavy_volume: bool = False
    naked_pocs: List[float] = field(default_factory=list)
    single_print_zones: List[Tuple[float, float]] = field(default_factory=list)
    poor_highs: List[float] = field(default_factory=list)
    poor_lows: List[float] = field(default_factory=list)
    equal_highs: List[float] = field(default_factory=list)
    equal_lows: List[float] = field(default_factory=list)
    lvn_levels: List[float] = field(default_factory=list)
    has_tail_high: bool = False
    has_tail_low: bool = False
    day_type: Optional[str] = None
    ib15_high: Optional[float] = None
    ib15_low: Optional[float] = None
    ib60_high: Optional[float] = None
    ib60_low: Optional[float] = None
    archetype_poc: Optional[str] = None     # REGULARS | RUSH | CAMPER | BIG_SPENDER
    session_mode: str = "RTH"               # RTH | ETH
    two_period_accept_above: bool = False
    two_period_accept_below: bool = False


@dataclass(frozen=True)
class FootprintBar:
    """Completed 5-minute Futures footprint bar summary."""

    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    total_volume: float
    bid_volume: float
    ask_volume: float
    bar_delta: float
    candle_poc: float
    top_ratio: Optional[float] = None
    bottom_ratio: Optional[float] = None
    stacked_buy_imbalances: int = 0
    stacked_sell_imbalances: int = 0
    volume_at_all_prices: bool = False
    heavy_bid_at_low: bool = False
    heavy_ask_at_high: bool = False
    shrinking_asks_to_top: bool = False
    shrinking_bids_to_bottom: bool = False
    tiny_volume_beyond_extreme: bool = False
    big_trade_side: Optional[str] = None    # "BUY" | "SELL" | None
    big_trade_qty: float = 0.0
    big_trade_zone: Optional[str] = None    # "BODY" | "TOP_WICK" | "BOTTOM_WICK"
    is_closed: bool = True


@dataclass(frozen=True)
class HeatmapWallEvent:
    """Synthetic MBP liquidity event near current Futures price."""

    price: float
    side: str               # "BID" | "ASK"
    visible_qty: float
    traded_qty: float = 0.0
    status: str = "HOLDING"  # "HOLDING" | "REFILLING" | "PULLED" | "EATEN" | "ICEBERG"
    ticks_away_when_pulled: Optional[int] = None
    is_persistent: bool = False
    stop_run_qty: float = 0.0
    depth_tier: DepthTier = DepthTier.MBP_20
    low_confidence: bool = False


@dataclass(frozen=True)
class FlowState:
    """Futures VWAP/TWAP, CVD, intraday OI, tape speed, and breadth metrics."""

    vwap: Optional[float] = None
    twap: Optional[float] = None
    vwap_upper_1sd: Optional[float] = None
    vwap_lower_1sd: Optional[float] = None
    vwap_upper_2sd: Optional[float] = None
    vwap_lower_2sd: Optional[float] = None
    cvd_current: Optional[float] = None
    cvd_swing_trend: Optional[str] = None   # "HH" | "LH" | "HL" | "LL"
    price_swing_trend: Optional[str] = None # "HH" | "LH" | "HL" | "LL"
    cvd_spike_only_at_break: bool = False
    cvd_built_before_break: bool = False
    futures_oi_change: Optional[float] = None
    relative_volume: float = 1.0
    tape_speed_state: str = "STEADY"        # "ACCELERATING" | "FADING" | "STEADY"
    breadth_ratio: float = 0.0              # -1.0 to +1.0 from heavyweights/sectors


@dataclass
class ActiveTrade:
    """User-registered open position monitored by TradeExitMonitor (no auto-exec)."""

    trade_id: str
    symbol: IndexSymbol
    side: str                # "LONG" | "SHORT"
    entry_price: float
    stop_price: float
    target_1: Optional[float] = None
    target_2: Optional[float] = None
    lots: int = 1
    option_delta: float = 1.0
    entry_time: Optional[datetime] = None
    bars_stalled_with_heavy_flow: int = 0
    best_favorable_price: Optional[float] = None
    last_exit_verdict: str = "HOLD"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "symbol": self.symbol.value,
            "side": self.side,
            "entry_price": self.entry_price,
            "stop_price": self.stop_price,
            "target_1": self.target_1,
            "target_2": self.target_2,
            "lots": self.lots,
            "option_delta": self.option_delta,
            "entry_time": self.entry_time.isoformat() if self.entry_time else None,
            "bars_stalled_with_heavy_flow": self.bars_stalled_with_heavy_flow,
            "best_favorable_price": self.best_favorable_price,
            "last_exit_verdict": self.last_exit_verdict,
        }


@dataclass
class FlightPlan:
    """Pre-bell conditional scenario with runtime lifecycle tracking (human-confirmed)."""

    plan_id: str
    direction: str           # "BULLISH" | "BEARISH"
    trigger_level_name: str
    trigger_price: float
    required_confirmation: str
    target_price: Optional[float]
    invalidation: str
    status: str = "ARMED"    # "ARMED" | "VALIDATED" | "TRIGGERED" | "INVALIDATED" | "EXPIRED"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "direction": self.direction,
            "trigger_level_name": self.trigger_level_name,
            "trigger_price": self.trigger_price,
            "required_confirmation": self.required_confirmation,
            "target_price": self.target_price,
            "invalidation": self.invalidation,
            "status": self.status,
        }


@dataclass(frozen=True)
class MarketSnapshot:
    """Normalized market frame from existing cockpit feeds & analytics."""

    symbol: IndexSymbol
    timestamp: datetime
    spot_price: float
    options: OptionsContext
    profile: ProfileLevels
    flow: FlowState
    futures_price: Optional[float] = None
    futures_feed_age_sec: float = 0.0
    futures_depth_age_sec: Optional[float] = None
    depth_tier: DepthTier = DepthTier.MBP_20
    depth_slice_count: int = 0
    latest_footprint: Optional[FootprintBar] = None
    recent_5m_bars: List[Candle] = field(default_factory=list)
    recent_footprints: List[FootprintBar] = field(default_factory=list)
    tpo_30m_bars: List[Candle] = field(default_factory=list)
    monthly_bars: List[Candle] = field(default_factory=list)
    weekly_bars: List[Candle] = field(default_factory=list)
    daily_bars: List[Candle] = field(default_factory=list)
    heatmap_events: List[HeatmapWallEvent] = field(default_factory=list)
    active_trades: List[ActiveTrade] = field(default_factory=list)
    closed_trade_r_results: List[float] = field(default_factory=list)
    empirical_median_range_pts: Optional[float] = None

    @property
    def has_valid_futures(self) -> bool:
        return (
            self.futures_price is not None
            and math.isfinite(self.futures_price)
            and self.futures_price > 0
        )

    @property
    def basis(self) -> Optional[float]:
        """Return live ``futures_price - spot_price``, or ``None`` if Futures unavailable.

        Never silently substitutes Spot for Futures (CLAUDE.md fail-loud rule).
        """
        if not self.has_valid_futures or not math.isfinite(self.spot_price) or self.spot_price <= 0:
            return None
        return float(self.futures_price) - float(self.spot_price)

    def spot_to_futures(self, spot_level: Optional[float]) -> Optional[float]:
        b = self.basis
        if spot_level is None or b is None or not math.isfinite(spot_level) or spot_level <= 0:
            return None
        return float(spot_level) + b


@dataclass(frozen=True)
class NotificationEvent:
    """Canonical event emitted to the UI notification log, SQLite WAL, and SSE stream."""

    event_id: str
    seq: int
    timestamp: datetime
    symbol: IndexSymbol
    phase: SessionPhase
    severity: Severity
    category: Category
    title: str
    message: str
    dedupe_key: str
    evidence: Dict[str, Any] = field(default_factory=dict)
    action_guidance: Optional[str] = None
    invalidation: Optional[str] = None
    flight_plan_ref: Optional[str] = None
    kb_source: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "seq": self.seq,
            "timestamp": self.timestamp.isoformat(),
            "symbol": self.symbol.value,
            "phase": self.phase.value,
            "severity": self.severity.value,
            "category": self.category.value,
            "title": self.title,
            "message": self.message,
            "dedupe_key": self.dedupe_key,
            "evidence": self.evidence,
            "action_guidance": self.action_guidance,
            "invalidation": self.invalidation,
            "flight_plan_ref": self.flight_plan_ref,
            "kb_source": self.kb_source,
        }

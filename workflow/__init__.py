"""Workflow Engine package — isolated 4-Gate decision-support module for Cubera GEX Cockpit."""

from .adapter import CockpitWorkflowAdapter
from .detectors import calculate_sizing
from .engine import IntradayWorkflowEngine, resolve_session_phase
from .models import (
    ActiveTrade,
    BarSignal,
    Candle,
    Category,
    DepthTier,
    EngineConfig,
    FlightPlan,
    FlowState,
    FootprintBar,
    HeatmapWallEvent,
    IndexSpec,
    IndexSymbol,
    MarketSnapshot,
    NotificationEvent,
    OptionsContext,
    ProfileLevels,
    RadarVerdict,
    SIGN_MODEL,
    SessionPhase,
    Severity,
    TimeframeRegime,
    get_index_spec,
)
from .notifications import NotificationLog
from .staircase import RadarReport, TimeframeState, analyze_timeframe, classify_bar, compute_radar
from .store import WorkflowStore
from .synthetic_wall import SyntheticWallTracker
from .tpo30_and_ib import TPO30Summary, analyze_tpo_30m, bucket_to_30m_bars, compute_ib_levels

__all__ = [
    "ActiveTrade",
    "BarSignal",
    "Candle",
    "Category",
    "CockpitWorkflowAdapter",
    "DepthTier",
    "EngineConfig",
    "FlightPlan",
    "FlowState",
    "FootprintBar",
    "HeatmapWallEvent",
    "IndexSpec",
    "IndexSymbol",
    "IntradayWorkflowEngine",
    "MarketSnapshot",
    "NotificationEvent",
    "NotificationLog",
    "OptionsContext",
    "ProfileLevels",
    "RadarReport",
    "RadarVerdict",
    "SIGN_MODEL",
    "SessionPhase",
    "Severity",
    "SyntheticWallTracker",
    "TPO30Summary",
    "TimeframeRegime",
    "TimeframeState",
    "WorkflowStore",
    "analyze_timeframe",
    "analyze_tpo_30m",
    "bucket_to_30m_bars",
    "calculate_sizing",
    "classify_bar",
    "compute_ib_levels",
    "compute_radar",
    "get_index_spec",
    "resolve_session_phase",
]

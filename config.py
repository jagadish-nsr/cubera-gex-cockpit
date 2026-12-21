"""Named, explicit configuration for the Nifty / Bank Nifty / Sensex GEX engine.

Anything that changes a number the user might trade on lives here as a named
constant and is echoed onto every output. Lot size and the expiry calendar are
marked VERIFY. They come from the current NSE or BSE circular, not from memory.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Load .env (if present) before reading any os.environ values below.
# python-dotenv is optional — if not installed the .env is simply ignored and
# credentials must be set in the shell environment instead.
try:
    from dotenv import load_dotenv as _load_dotenv  # type: ignore
    _load_dotenv(override=True)  # Overwrite existing shell env vars so daemon reloads pick up new token
except ImportError:
    pass  # python-dotenv not installed: rely on shell environment


# --- Tradable indices (the per-index landmines) -----------------------------
# Each index carries ONLY what differs between indices: the option-chain
# symbol, the contract multiplier (lot size), whether the index has WEEKLY
# expiries, and the per-strike OI band half-width. The pure GEX engine is
# index-agnostic and reused unchanged; only these knobs change.
#
# Current contract lots. This table is the only source. Do not hardcode a lot,
# and do not branch on `"NIFTY" in symbol` — that string is also inside BANKNIFTY.
#
#   NIFTY      65    every Tuesday
#   BANKNIFTY  30    last Tuesday of the month (no weeklies)
#   SENSEX     20    every Thursday
#
# User-confirmed 2026-10-24. Retired sizes that must not come back: Nifty 75,
# Bank Nifty 35, Sensex 10. NSE and BSE still change these by circular; if a
# circular moves one, change it here and only here.
#
# If the scheduled expiry is an exchange holiday, use the previous trading day
# (data/expiry.py + data/holidays.py). Do not leave it on the holiday, and do
# not roll it forward. Sensex borrows Nifty's vanna gauge (regime_proxy="NIFTY").
@dataclass(frozen=True)
class Index:
    symbol: str        # option-chain symbol ("NIFTY" / "BANKNIFTY" / "SENSEX")
    label: str         # display name
    lot_size: int      # contract multiplier — VERIFY against the current circular
    has_weekly: bool   # are weekly expiries served? (drives the expiry window/fetch)
    band_pts: float    # per-strike OI band: keep strikes within ± this of spot
    exchange: str = "NSE"         # "NSE" (NFO) or "BSE" (BFO) — for expiry routing
    regime_proxy: str | None = None  # borrow this index's |vanna| regime.
    strike_step: int = 50         # standard strike interval (Nifty: 50, Bank Nifty: 100, Sensex: 100)


# CONFIRMED against the table above. Do not duplicate these numbers elsewhere.
INDICES: dict[str, Index] = {
    "NIFTY":     Index("NIFTY",     "Nifty 50",   65,  True,  2000, "NSE", strike_step=50),
    "BANKNIFTY": Index("BANKNIFTY", "Bank Nifty", 30,  False, 4000, "NSE", strike_step=100),
    "SENSEX":    Index("SENSEX",    "Sensex",     20,  True,  6000, "BSE", regime_proxy="NIFTY", strike_step=100),
}
DEFAULT_INDEX = "NIFTY"

# Margin-stress map. SPAN plus exposure, as a fraction of futures notional.
# Exposure margin, as a fraction of futures notional. NSE margins page: "3% of the
# notional value of a futures contract" for index futures. Checked 2026-11-24;
# the page showed no revision date, so re-check against the current circular.
FUTURES_EXPOSURE_FRAC: float = 0.03

# SPAN part of r comes from NSE Clearing's end-of-day file nsccl.YYYYMMDD.s.spn,
# read from this folder (kept out of git under data/journal/).
SPAN_DIR = Path(__file__).resolve().parent / "data" / "journal" / "span"
# Fraction of the posted margin used up before a broker squares off. Not published
# by NSE; a modelling choice. 1.0 = the whole margin is gone (user choice 2026-11-24).
FUTURES_SQUARE_OFF_FRAC: float | None = 1.0


def index_key(symbol: str | None) -> str:
    """Map a symbol or a futures id such as NIFTY-FUT to NIFTY, BANKNIFTY, or SENSEX.

    BANKNIFTY is tested before NIFTY. The shorter name is contained in the longer one.
    """
    raw = (symbol or "").upper().replace("-FUT", "").strip()
    if raw in INDICES:
        return raw
    for key in ("BANKNIFTY", "SENSEX", "NIFTY"):
        if key in raw:
            return key
    return DEFAULT_INDEX


def strike_step_for(symbol: str | None) -> int:
    """Listed strike step from INDICES. Never branch on a NIFTY substring."""
    return int(INDICES[index_key(symbol)].strike_step)


def fallback_spot_for(symbol: str | None) -> float:
    """Last-resort display spot when every live source is empty. Not a quote."""
    return {"NIFTY": 24500.0, "BANKNIFTY": 54000.0, "SENSEX": 73000.0}[index_key(symbol)]


def chain_spot_is_placeholder(symbol: str | None, chain_spot: float) -> bool:
    """True when the chain spot is the display placeholder for this index."""
    try:
        spot = float(chain_spot)
    except (TypeError, ValueError):
        return False
    if spot <= 0:
        return False
    return abs(spot - fallback_spot_for(symbol)) < 1.0


def placeholder_disagrees_with_quote(
    symbol: str | None,
    chain_spot: float,
    quote_spot: float,
    band: float = 0.06,
) -> bool:
    """True when a placeholder chain and a live quote are not the same index.

    The 6% band is the same one used to reject a foreign prior close. A missing
    quote does not count as disagreement: there is nothing to compare.
    """
    if not chain_spot_is_placeholder(symbol, chain_spot):
        return False
    try:
        quote = float(quote_spot)
        chain = float(chain_spot)
    except (TypeError, ValueError):
        return False
    if quote <= 0 or chain <= 0:
        return False
    return abs(quote - chain) / chain > band


# A quote confirms a placeholder print only when it sits on that print.
# Six percent of 24,500 is about 1,470 Nifty points, wide enough to treat a
# 23,092 cash print as confirmation of the display placeholder.
_PLACEHOLDER_CONFIRM_PTS = 25.0


def withhold_placeholder_ideas(
    symbol: str | None,
    chain_spot: float,
    quote_spot: float,
) -> bool:
    """A placeholder chain is an idea book only when the live quote is on that print."""
    if not chain_spot_is_placeholder(symbol, chain_spot):
        return False
    try:
        quote = float(quote_spot or 0)
        chain = float(chain_spot)
    except (TypeError, ValueError):
        return True
    if quote <= 0 or chain <= 0:
        return True
    return abs(quote - chain) > _PLACEHOLDER_CONFIRM_PTS


# Quote-vs-chain spot gap. Walls, flip and OI are computed at ``chain_spot`` (the chain
# refreshes every 60 s); the GO desk and the header price off the quote LTP. A healthy gap is
# about a minute of price movement. More than this many listed strike steps means the chain is
# stale, the chain spot print is held, or the two feeds disagree, so the wall/flip distances
# are measured from the wrong spot. VERIFY against a few live sessions before tightening.
SPOT_GAP_STEPS = 2.0


def spot_gap_check(
    symbol: str | None,
    chain_spot: float,
    quote_spot: float,
    *,
    max_steps: float = SPOT_GAP_STEPS,
) -> dict:
    """Is the live quote on the same print the book geometry was computed at?

    ``status``: ``ok`` | ``gap`` | ``chain_missing`` | ``no_quote``.
    ``ok`` is False only for ``gap`` and ``chain_missing``. ``no_quote`` means there is
    nothing to compare (the display print IS the chain print), so it is not a refusal.
    A missing chain spot under a live quote is never collapsed onto the quote: that is how
    a quote/book divergence stayed invisible.
    """
    try:
        chain = float(chain_spot or 0.0)
    except (TypeError, ValueError):
        chain = 0.0
    try:
        quote = float(quote_spot or 0.0)
    except (TypeError, ValueError):
        quote = 0.0
    step = strike_step_for(symbol)
    limit = float(max_steps) * step
    out = {
        "status": "ok",
        "ok": True,
        "gap_pts": 0.0,
        "limit_pts": limit,
        "chain_spot": chain,
        "quote_spot": quote,
    }
    if quote <= 0:
        out["status"] = "no_quote"
        return out
    if chain <= 0:
        out.update(status="chain_missing", ok=False)
        return out
    gap = abs(quote - chain)
    out["gap_pts"] = round(gap, 2)
    if gap > limit:
        out.update(status="gap", ok=False)
    return out


def spot_gap_note(check: dict | None) -> str:
    """One line for the thesis / tag. Empty when the check is fine or absent."""
    if not check or check.get("ok", True):
        return ""
    if check.get("status") == "chain_missing":
        return "chain spot missing, wall and flip distances unverified"
    return (
        f"quote {check['quote_spot']:.0f} is {check['gap_pts']:.0f} pts off the chain print "
        f"{check['chain_spot']:.0f} (limit {check['limit_pts']:.0f})"
    )


def get_index(symbol: str | None) -> Index:
    """Resolve a symbol to its Index (None -> the default). Fails loud on an
    unknown symbol rather than silently trading the wrong contract."""
    sym = (symbol or DEFAULT_INDEX).upper()
    try:
        return INDICES[sym]
    except KeyError:
        raise ValueError(
            f"unknown index {sym!r}; known: {sorted(INDICES)}"
        ) from None


# ---------------------------------------------------------------------------
# DATA SOURCE FEATURE FLAG
# ---------------------------------------------------------------------------
# Controls which data provider is used for option-chain fetches.
#   "auto"         — DEFAULT. Uses Dhan when token is present, else NSE backup.
#   "dhan"         — Dhan broker API (requires DHAN_CLIENT_ID + DHAN_ACCESS_TOKEN).
#   "nse"          — Legacy: scrapes official NSE endpoint.
DATA_SOURCE: str = os.environ.get("DATA_SOURCE", "auto").strip().lower()
LIVE_SOURCE = DATA_SOURCE

VALID_DATA_SOURCES = {"nse", "dhan", "auto"}
if DATA_SOURCE not in VALID_DATA_SOURCES:
    raise ValueError(
        f"Unknown DATA_SOURCE={DATA_SOURCE!r}; valid: {sorted(VALID_DATA_SOURCES)}"
    )


# --- Dhan API credentials ---------------------------------------------------
DHAN_CLIENT_ID:    str | None = os.environ.get("DHAN_CLIENT_ID")
DHAN_ACCESS_TOKEN: str | None = os.environ.get("DHAN_ACCESS_TOKEN")

# --- Dealer gamma sign convention -------------------------------------------
# short_call_short_put stores both legs negative. Regime, flip, and the net-GEX
# KPI then use call magnitude minus put magnitude (writer imbalance). That is a
# book-balance ratio for a writer-heavy market. It is NOT a validated claim that
# a hedging dealer is short both sides, and it does not mean the tape will pin
# or break. Findings in docs/findings-summary.md: signed GEX direction is null;
# |GEX| versus forward vol is the sign-free result that held.
DEALER_SIGN_MODEL = os.environ.get("DEALER_SIGN_MODEL", "short_call_short_put")

# --- Contract multiplier (default index lot size) ---------------------------
# ⚠️ VERIFY LIVE. NSE revises lot sizes by circular. This scales EVERY GEX number.
# Back-compat aliases for the default index; per-index code reads Index.lot_size
# off the INDICES registry above (the single source of truth).
NIFTY_LOT_SIZE = INDICES[DEFAULT_INDEX].lot_size  # VERIFY against the current NSE circular
CONTRACT_SIZE = NIFTY_LOT_SIZE

# --- Expiry window ----------------------------------------------------------
# The engine will fetch all expiries in this window, aggregate their gamma,
# and plot a single surface. Default expiry window on startup (see data/expiry.py for logic).
# For Indian markets, "weekly" is the safest default because options do not expire
# every day. If "0dte" is used on a non-expiry day, the chain will be empty.
EXPIRY_WINDOW_DEFAULT = "weekly"

# --- Gamma-flip profile grid ------------------------------------------------
FLIP_GRID_RANGE = 0.10   # +/- 10% around spot
FLIP_GRID_STEP = 0.0025  # 0.25% steps

# --- Expiry weighting -------------------------------------------------------
# Near-dated gamma drives intraday action, so weight each contract's GEX by its
# days-to-expiry. Explicit + logged + tunable (gex/weighting.py). 'equal' = off.
#   'exp' with a 5-day half-life: a 5-DTE contract counts half a 0-DTE one.
# Checked 2026-10-24 on the 2026-10-23 chains. The live window is one expiry
# (Nifty Tuesday, Bank Nifty month-end Tuesday, Sensex Thursday), so equal and
# exp print the same walls and the same flip. Nifty "all" (27 Oct + 3 Nov) moved
# the flip by about 3 points and left both walls where they were. Leave this
# on "equal" until a multi-expiry book actually moves a wall.
EXPIRY_WEIGHTING = "equal"           # equal | exp | inverse | nearest
EXPIRY_WEIGHT_HALFLIFE_DAYS = 5.0  # only used by 'exp'

# --- OI staleness -----------------------------------------------------------
OI_STALE_HOURS = 30  # NSE OI is end-of-day lagging; flag beyond ~1 trading day

# --- Per-strike OI/ΔOI capture ----------------------------------------------
# Phase A also logs per-strike OI / ΔOI (to test whether price respects the
# strike where OI builds — the question aggregate ΔOI can't answer). To bound
# the file, only strikes within this many points of spot are kept (the walls
# always sit well inside this band; far-OTM strikes carry negligible OI).
# Back-compat alias for the default index (per-index code reads Index.band_pts).
OI_STRIKE_BAND_PTS = INDICES[DEFAULT_INDEX].band_pts

# --- Market / timezone ------------------------------------------------------
MARKET_TZ = "Asia/Kolkata"
UNDERLYING = INDICES[DEFAULT_INDEX].symbol   # back-compat alias for the default index

# NSE session, minutes-since-midnight IST. ⚠️ VERIFY-LIVE landmine (CLAUDE.md): from
# 2026-08-03 NSE extended EQUITY-DERIVATIVES (F&O: index/stock futures + options) trading
# to 15:40 (was 15:30), to align with the cash Closing-Auction-Session (15:15–15:35). Open
# is unchanged 09:15. Data collectors of FUTURES/OPTIONS ticks use FNO_CLOSE_MIN so they don't
# stop 10 min early and miss the peak expiry-settlement window. NSE circular 2026-05-30.
MARKET_OPEN_MIN = 9 * 60 + 15        # 09:15
FNO_CLOSE_MIN = 15 * 60 + 40         # 15:40 (F&O), effective 2026-08-03; was 15:30
CASH_CLOSE_MIN = 15 * 60 + 30        # 15:30 continuous cash (CAS auction 15:15–15:35 sets the close)
# VERIFY-LIVE: from 2026-12-07, trading in *expiring* index derivatives ceases at
# 15:30 on expiry day (NSE CAS 2.0 FAQ / BSE notice). Non-expiring F&O still uses
# FNO_CLOSE_MIN until the separate 15:45 clock ticket. Confirm on the circular
# and a live broker screen before treating this as settled.
EXPIRING_INDEX_CEASE_MIN = 15 * 60 + 30  # 15:30 expiry-day cease for the expiring ladder


def blast_close_min(*, is_expiry: bool) -> int:
    """Last minute the gamma-blast watch may score this book.

    Expiry day: the expiring index ladder ceases at EXPIRING_INDEX_CEASE_MIN.
    Other days: the cockpit F&O close. Logged on every blast print.
    """
    if is_expiry:
        return int(EXPIRING_INDEX_CEASE_MIN)
    return int(FNO_CLOSE_MIN)

# --- Risk-free / dividend sourcing ------------------------------------------
# r and q are IMPLIED per-expiry from put-call parity off the same chain — no
# Indian rate feed (MIBOR/T-bill) or dividend assumption needed.
RISK_FREE_FALLBACK = None


def is_market_open(now: datetime | None = None, include_fno_extended: bool = True) -> bool:
    """Return True if currently during live Indian market trading hours.

    Regular weekdays: FnO 09:15–15:40 IST (or cash to 15:30 when
    include_fno_extended=False). Muhurat days (see data.session_calendar)
    open on their listed window even when the date is a Sunday or a
    Laxmi-Pujan holiday for expiry roll-back.
    """
    from datetime import datetime, timezone, timedelta
    from data.session_calendar import clock_for, is_muhurat_session

    ist = timezone(timedelta(hours=5, minutes=30))
    if now is None:
        now = datetime.now(ist)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=ist)
    else:
        now = now.astimezone(ist)

    clock = clock_for(now.date())
    t_min = now.hour * 60 + now.minute
    close_min = clock.fno_close_min if include_fno_extended else clock.cash_close_min

    if is_muhurat_session(now.date()):
        return clock.open_min <= t_min < close_min

    if now.weekday() >= 5:  # Saturday or Sunday
        return False

    # Check NSE F&O trading holiday calendar (Muhurat dates already handled)
    try:
        from data.holidays import is_holiday
        if is_holiday(now.date()):
            return False
    except Exception:
        pass

    return clock.open_min <= t_min < close_min


def is_chain_ingest_open(now: datetime | None = None) -> bool:
    """True from NSE pre-market discovery (~09:07) through FNO close.

    Background chain lanes should fetch in this window so the first post-open
    cockpit poll is not a cold 503. Continuous cash/FnO open is still
    :func:`is_market_open` (09:15).
    """
    from datetime import datetime, timezone, timedelta
    from data.session_calendar import clock_for, is_muhurat_session

    ist = timezone(timedelta(hours=5, minutes=30))
    if now is None:
        now = datetime.now(ist)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=ist)
    else:
        now = now.astimezone(ist)

    clock = clock_for(now.date())
    t_min = now.hour * 60 + now.minute
    close_min = int(getattr(clock, "fno_close_min", 15 * 60 + 40))
    discovery_min = int(getattr(clock, "discovery_min", max(0, int(getattr(clock, "open_min", 9 * 60 + 15)) - 8)))

    if is_muhurat_session(now.date()):
        return discovery_min <= t_min < close_min
    if now.weekday() >= 5:
        return False
    try:
        from data.holidays import is_holiday
        if is_holiday(now.date()):
            return False
    except Exception:
        pass
    return discovery_min <= t_min < close_min


def is_spot_ingest_open(now: datetime | None = None) -> bool:
    """True from cash pre-open (~09:00) through FNO close.

    Index spot / VIX may print in the auction window. This gate is for the
    spot WebSocket and REST poller only. It is **not** continuous-session
    open — that remains :func:`is_market_open` (09:15). Futures Full and
    FNO option subscribe must still wait for :func:`is_market_open`.
    """
    from datetime import datetime, timezone, timedelta
    from data.session_calendar import clock_for, is_muhurat_session

    ist = timezone(timedelta(hours=5, minutes=30))
    if now is None:
        now = datetime.now(ist)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=ist)
    else:
        now = now.astimezone(ist)

    clock = clock_for(now.date())
    t_min = now.hour * 60 + now.minute
    close_min = int(getattr(clock, "fno_close_min", 15 * 60 + 40))
    preopen_min = int(getattr(clock, "preopen_min", 9 * 60))

    if is_muhurat_session(now.date()):
        return preopen_min <= t_min < close_min
    if now.weekday() >= 5:
        return False
    try:
        from data.holidays import is_holiday
        if is_holiday(now.date()):
            return False
    except Exception:
        pass
    return preopen_min <= t_min < close_min


# --- Workflow Engine parameters (per-index, explicit VERIFY/CALIBRATE) -------
# Lot sizes, expiry rules, exchange, and strike step are NEVER duplicated here;
# always read them from INDICES[index_key(symbol)].
WORKFLOW_ENGINE_ENABLED: bool = os.getenv("WORKFLOW_ENGINE_ENABLED", "1").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)
WORKFLOW_INR_RISK_FREE_RATE: float = 0.068  # VERIFY periodically against T-bill / RBI curve.
WORKFLOW_INDEX_PARAMS: dict[str, dict[str, float | int]] = {
    "NIFTY": {
        "freeze_qty": 1755,               # 27 x 65 lots (NSE cap <=1800, rounded to lot multiple); VERIFY circular
        "tick_size": 0.05,
        "level_proximity_pts": 15.0,      # CALIBRATE from live history
        "flip_hysteresis_pts": 10.0,
        "iceberg_min_qty": 15000,
        "stoprun_min_qty": 10000,
        "pos_gex_median_range_pts": 140.0,  # CALIBRATE rolling 100-session median
        "neg_gex_median_range_pts": 220.0,
        "roundtrip_cost_per_lot": 120.0,  # VERIFY brokerage + STT + exchange + SEBI + GST + stamp
    },
    "BANKNIFTY": {
        "freeze_qty": 600,                # 20 x 30 lots (NSE/FAOP/77683 effective 2026-12-01); VERIFY circular
        "tick_size": 0.05,
        "level_proximity_pts": 35.0,      # CALIBRATE
        "flip_hysteresis_pts": 25.0,
        "iceberg_min_qty": 7500,
        "stoprun_min_qty": 5000,
        "pos_gex_median_range_pts": 320.0,
        "neg_gex_median_range_pts": 520.0,
        "roundtrip_cost_per_lot": 150.0,
    },
    "SENSEX": {
        "freeze_qty": 1000,               # VERIFY against current BSE circular
        "tick_size": 0.05,
        "level_proximity_pts": 45.0,      # CALIBRATE
        "flip_hysteresis_pts": 30.0,
        "iceberg_min_qty": 6000,
        "stoprun_min_qty": 4000,
        "pos_gex_median_range_pts": 420.0,
        "neg_gex_median_range_pts": 680.0,
        "roundtrip_cost_per_lot": 140.0,
    },
}

"""Premium-bloat Phases 1–5: mid IV → gates → percentiles → validation → CLI.

Pure math in this module. No network. No trade suggestions. The cockpit
card is intentionally not wired here — Phase 5 is a CLI/report only until
validation has enough independent expiries to claim power.

Phase 1 — pricing core (mid, parity F, Black-76 IV, gates, bump flag).
Phase 2 — visible inputs; raw ATM IV / straddle / skew / VRP(when RV given).
Phase 3 — DTE/time percentiles; levels roll-up; WITHHELD on thin history.
Phase 4 — point-in-time validation: IV_t − RV_to_expiry and straddle P&L
          by band, with 95% CIs. Low-N reports uncertainty; never overclaims.
Phase 5 — surface via scripts/report_premium_bloat.py (research disclaimer).

Convention note: GEX elsewhere uses short_call_short_put. This module
does not touch GEX. Walls are concentration, not floors — a rich score
at the call wall means the premium is rich, not that the wall holds.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any, Optional

import numpy as np
import pandas as pd

from target_engine.pricer import greeks, implied_vol, price as b76_price

# Near-ATM window used by the forward-aware audit: liquid, tight spreads.
NEAR_ATM_BAND_PTS = 150.0
# Band for the parity forward itself (tighter than the IV window).
FORWARD_BAND_PTS = 75.0
# Intrinsic tolerance in index points (same as the quote audit).
INTRINSIC_TOL_PTS = 1.0
# Spread / mid above this → withhold. Calibrate later; 15% is a start.
MAX_SPREAD_FRAC = 0.15
# |LTP − mid| / mid above this → withhold when LTP is present.
MAX_LTP_MID_FRAC = 0.10
# Minimum OI (lots) when the column is present. Calibrate later.
MIN_OI_LOTS = 50.0
# Minimum volume when the column is present. 0 = do not gate on volume.
MIN_VOLUME = 0.0
# Snapshot age above this (seconds) → snapshot-level refuse. Calibrate later.
MAX_AGE_S = 180.0
# |T − T_calendar| / max(T_calendar, ε) above this → refuse. Calibrate later.
MAX_T_REL_ERR = 0.25
# Residual vs local neighbour median that raises a bump flag (vol points).
BUMP_FLAG_VP = 2.0
# Neighbour half-width in strikes for the local IV median.
BUMP_NEIGHBOUR_HALFW = 2
DEFAULT_R = 0.065
# Phase 3: minimum trailing points in the same bucket before a percentile
# is trusted. Below this the score is WITHHELD (research / thin history).
MIN_HISTORY = 20
# √(2/π) — ATM straddle ≈ this × S × σ × √T under Black-Scholes.
STRADDLE_EM_FACTOR = math.sqrt(2.0 / math.pi)
# Named levels the cockpit already knows. Strikes are supplied by the caller
# (from GEX); this module does not recompute walls.
LEVEL_ORDER = ("ATM", "call_wall", "put_wall", "magnet", "max_pain")
# Composite bands. BLOATED = top fifth of comparable history.
BANDS: tuple[tuple[float, float, str], ...] = (
    (0.0, 20.0, "CHEAP"),
    (20.0, 40.0, "LEAN_CHEAP"),
    (40.0, 60.0, "FAIR"),
    (60.0, 80.0, "RICH"),
    (80.0, 100.0, "BLOATED"),
)
# Phase 4: minimum scored ATM rows before validation may claim a pass.
# Weekly Nifty ≈ 50 expiries/year — even this bar is low power.
MIN_VALIDATION_N = 30
# z for a normal 95% CI on the mean.
_Z95 = 1.96


@dataclass(frozen=True)
class StrikeSideIV:
    strike: float
    side: str                 # "CE" | "PE"
    mid: float
    bid: float
    ask: float
    spread_frac: float
    iv: Optional[float]       # decimal, or None when withheld
    gate: str                 # "PASS" or a short refuse reason
    residual_vp: Optional[float] = None  # vs local neighbour median, vol points
    bumped: bool = False
    ltp: Optional[float] = None
    oi: Optional[float] = None
    volume: Optional[float] = None


@dataclass(frozen=True)
class RawComponents:
    """Raw (not percentile) components. Missing pieces stay None + gate note."""
    atm_strike: Optional[float]
    atm_call_iv: Optional[float]
    atm_put_iv: Optional[float]
    atm_iv: Optional[float]
    atm_straddle_mid: Optional[float]
    atm_skew_vp: Optional[float]          # (put_iv − call_iv) × 100 at ATM
    mean_abs_residual_vp: Optional[float]
    max_residual_vp: Optional[float]
    forecast_rv: Optional[float]
    vrp: Optional[float]                  # atm_iv / forecast_rv
    vrp_gate: str                         # PASS | rv_not_supplied | atm_iv_missing


@dataclass
class PricingSnapshot:
    spot: float
    forward: Optional[float]
    T: float
    r: float
    expiry: str
    n_paired: int
    forward_note: str
    sides: list[StrikeSideIV] = field(default_factory=list)
    # Phase 2 inputs — always filled so a log line can dump the state.
    symbol: str = "NIFTY"
    lot_size: int = 65
    timestamp_utc: str = ""
    q: Optional[float] = None
    carry: Optional[float] = None         # F − S in points
    age_s: Optional[float] = None
    snapshot_gate: str = "PASS"           # snapshot-level refuse reason or PASS
    T_calendar: Optional[float] = None
    components: Optional[RawComponents] = None

    @property
    def passed(self) -> list[StrikeSideIV]:
        return [s for s in self.sides if s.gate == "PASS" and s.iv is not None]

    @property
    def bumped(self) -> list[StrikeSideIV]:
        return [s for s in self.sides if s.bumped]

    def inputs_log(self) -> dict[str, Any]:
        """Flat dict of every pricing input. Safe to print or journal."""
        return {
            "timestamp_utc": self.timestamp_utc,
            "symbol": self.symbol,
            "lot_size": self.lot_size,
            "spot": self.spot,
            "forward": self.forward,
            "carry_pts": self.carry,
            "T": self.T,
            "T_calendar": self.T_calendar,
            "r": self.r,
            "q": self.q,
            "expiry": self.expiry,
            "age_s": self.age_s,
            "n_paired": self.n_paired,
            "forward_note": self.forward_note,
            "snapshot_gate": self.snapshot_gate,
            "n_passed": len(self.passed),
            "n_bumped": len(self.bumped),
            "components": None if self.components is None else asdict(self.components),
        }


def mid_from_bid_ask(bid: float, ask: float) -> Optional[float]:
    """(bid+ask)/2 when both sides are quoted and positive; else None."""
    try:
        b = float(bid)
        a = float(ask)
    except (TypeError, ValueError):
        return None
    if not (b > 0.0 and a > 0.0 and a >= b):
        return None
    return 0.5 * (b + a)


def lot_size_for(symbol: str) -> int:
    """Index lot from config.INDICES. Raises on unknown symbol — no silent 75/100.

    Does not use index_key's DEFAULT_INDEX fallback: an unknown name must fail
    loud so a wrong lot never enters the log.
    """
    from config import INDICES
    raw = (symbol or "").upper().replace("-FUT", "").strip()
    if raw not in INDICES:
        # BANKNIFTY before NIFTY: "NIFTY" is a substring of "BANKNIFTY".
        matched = None
        for key in ("BANKNIFTY", "SENSEX", "NIFTY"):
            if key in raw:
                matched = key
                break
        if matched is None:
            raise KeyError(
                f"unknown index {symbol!r}; known: {sorted(INDICES)}"
            )
        raw = matched
    return int(INDICES[raw].lot_size)


def T_from_dates(asof: date, expiry: date) -> float:
    """Calendar-year fraction from as-of date to expiry. Loud on non-positive."""
    days = (expiry - asof).days
    if days < 0:
        raise ValueError(f"expiry {expiry} is before asof {asof}")
    if days == 0:
        # Same-day: keep a tiny positive so Black-76 can still invert near the
        # close; caller must still decide whether 0-DTE scoring is allowed.
        return 1.0 / 365.0
    return days / 365.0


def implied_q(spot: float, forward: float, T: float, r: float) -> Optional[float]:
    """q from F = S · e^{(r−q)T}. None when T or S is unusable."""
    if not (spot > 0 and forward > 0 and T > 1e-8):
        return None
    return r - math.log(forward / spot) / T


def parity_forward_from_mids(
    strikes: np.ndarray,
    call_mids: np.ndarray,
    put_mids: np.ndarray,
    spot: float,
    band_pts: float = FORWARD_BAND_PTS,
) -> tuple[Optional[float], str]:
    """Median of K + C − P on paired near-ATM strikes.

    Returns (F, note). F is None when fewer than one usable pair exists.
    This is the same construction as the sampler/audit forward check.
    """
    k = np.asarray(strikes, dtype=float)
    c = np.asarray(call_mids, dtype=float)
    p = np.asarray(put_mids, dtype=float)
    ok = np.isfinite(k) & np.isfinite(c) & np.isfinite(p) & (c > 0) & (p > 0)
    if spot and np.isfinite(spot):
        ok &= np.abs(k - spot) <= band_pts
    k, c, p = k[ok], c[ok], p[ok]
    if len(k) < 1:
        return None, "no paired near-ATM mids for parity forward"
    fvals = k + c - p
    F = float(np.median(fvals))
    if not (F > 0):
        return None, f"non-physical forward F={F}"
    return F, f"median K+C-P on {len(k)} near-ATM pairs; F-S={F - spot:.1f}"


def _num(row, *keys) -> Optional[float]:
    for k in keys:
        if k in row.index and pd.notna(row[k]):
            try:
                v = float(row[k])
            except (TypeError, ValueError):
                continue
            if math.isfinite(v):
                return v
    return None


def _gate_side(
    mid: Optional[float],
    bid: float,
    ask: float,
    strike: float,
    side: str,
    F: float,
    T: float,
    r: float,
    ltp: Optional[float] = None,
    oi: Optional[float] = None,
    volume: Optional[float] = None,
) -> tuple[Optional[float], str, float]:
    """Return (iv_or_None, gate, spread_frac)."""
    if mid is None:
        return None, "no_mid", float("nan")
    spread = float(ask) - float(bid)
    spread_frac = spread / mid if mid > 0 else float("inf")
    if spread_frac > MAX_SPREAD_FRAC:
        return None, f"spread {spread_frac:.0%} of mid", spread_frac

    if ltp is not None and mid > 0:
        ltp_frac = abs(ltp - mid) / mid
        if ltp_frac > MAX_LTP_MID_FRAC:
            return None, f"ltp_vs_mid {ltp_frac:.0%}", spread_frac

    if oi is not None and oi < MIN_OI_LOTS:
        return None, f"oi {oi:g}<{MIN_OI_LOTS:g}", spread_frac

    if volume is not None and MIN_VOLUME > 0 and volume < MIN_VOLUME:
        return None, f"volume {volume:g}<{MIN_VOLUME:g}", spread_frac

    df = float(np.exp(-r * T))
    if side == "CE":
        intrinsic = df * max(0.0, F - strike)
    else:
        intrinsic = df * max(0.0, strike - F)
    if mid < intrinsic - INTRINSIC_TOL_PTS:
        return None, "below_forward_intrinsic", spread_frac

    iv = implied_vol(mid, F, strike, T, r, side)
    if iv is None:
        return None, "no_arb_iv", spread_frac
    return float(iv), "PASS", spread_frac


def _attach_bump_flags(sides: list[StrikeSideIV]) -> list[StrikeSideIV]:
    """Flag a side whose IV sits ≥ BUMP_FLAG_VP above the local neighbour median."""
    by_side: dict[str, list[StrikeSideIV]] = {"CE": [], "PE": []}
    for s in sides:
        if s.gate == "PASS" and s.iv is not None:
            by_side[s.side].append(s)

    out: list[StrikeSideIV] = []
    for s in sides:
        if s.gate != "PASS" or s.iv is None:
            out.append(s)
            continue
        peers = sorted(by_side[s.side], key=lambda x: x.strike)
        idxs = [i for i, p in enumerate(peers) if p.strike == s.strike]
        if not idxs:
            out.append(s)
            continue
        i0 = idxs[0]
        lo = max(0, i0 - BUMP_NEIGHBOUR_HALFW)
        hi = min(len(peers), i0 + BUMP_NEIGHBOUR_HALFW + 1)
        neigh = [peers[i].iv for i in range(lo, hi) if i != i0 and peers[i].iv is not None]
        if len(neigh) < 2:
            out.append(StrikeSideIV(
                strike=s.strike, side=s.side, mid=s.mid, bid=s.bid, ask=s.ask,
                spread_frac=s.spread_frac, iv=s.iv, gate=s.gate,
                residual_vp=None, bumped=False, ltp=s.ltp, oi=s.oi, volume=s.volume,
            ))
            continue
        med = float(np.median(neigh))
        resid_vp = (s.iv - med) * 100.0
        out.append(StrikeSideIV(
            strike=s.strike, side=s.side, mid=s.mid, bid=s.bid, ask=s.ask,
            spread_frac=s.spread_frac, iv=s.iv, gate=s.gate,
            residual_vp=resid_vp,
            bumped=resid_vp + 1e-9 >= BUMP_FLAG_VP,
            ltp=s.ltp, oi=s.oi, volume=s.volume,
        ))
    return out


def _raw_components(
    snap_sides: list[StrikeSideIV],
    forward: float,
    forecast_rv: Optional[float],
) -> RawComponents:
    passed = [s for s in snap_sides if s.gate == "PASS" and s.iv is not None]
    if not passed:
        return RawComponents(
            None, None, None, None, None, None, None, None,
            forecast_rv, None,
            "atm_iv_missing" if forecast_rv is not None else "rv_not_supplied",
        )

    atm_strike = min(passed, key=lambda s: abs(s.strike - forward)).strike
    ce = next((s for s in passed if s.strike == atm_strike and s.side == "CE"), None)
    pe = next((s for s in passed if s.strike == atm_strike and s.side == "PE"), None)
    atm_call_iv = ce.iv if ce else None
    atm_put_iv = pe.iv if pe else None
    ivs = [v for v in (atm_call_iv, atm_put_iv) if v is not None]
    atm_iv = float(np.mean(ivs)) if ivs else None
    straddle = None
    if ce is not None and pe is not None and math.isfinite(ce.mid) and math.isfinite(pe.mid):
        straddle = ce.mid + pe.mid
    skew = None
    if atm_call_iv is not None and atm_put_iv is not None:
        skew = (atm_put_iv - atm_call_iv) * 100.0

    resid = [s.residual_vp for s in passed if s.residual_vp is not None]
    mean_abs = float(np.mean(np.abs(resid))) if resid else None
    max_resid = float(np.max(resid)) if resid else None

    if forecast_rv is None:
        vrp, vrp_gate = None, "rv_not_supplied"
    elif not (forecast_rv > 0):
        vrp, vrp_gate = None, "rv_non_positive"
    elif atm_iv is None:
        vrp, vrp_gate = None, "atm_iv_missing"
    else:
        vrp, vrp_gate = atm_iv / forecast_rv, "PASS"

    return RawComponents(
        atm_strike=atm_strike,
        atm_call_iv=atm_call_iv,
        atm_put_iv=atm_put_iv,
        atm_iv=atm_iv,
        atm_straddle_mid=straddle,
        atm_skew_vp=skew,
        mean_abs_residual_vp=mean_abs,
        max_residual_vp=max_resid,
        forecast_rv=forecast_rv,
        vrp=vrp,
        vrp_gate=vrp_gate,
    )


def _snapshot_gate(
    T: float,
    T_calendar: Optional[float],
    age_s: Optional[float],
    forward: Optional[float],
) -> str:
    if T <= 1e-8:
        return "T<=0"
    if forward is None:
        return "no_forward"
    if age_s is not None and age_s > MAX_AGE_S:
        return f"stale age_s={age_s:.0f}>{MAX_AGE_S:g}"
    if T_calendar is not None and T_calendar > 1e-8:
        rel = abs(T - T_calendar) / T_calendar
        if rel > MAX_T_REL_ERR:
            return f"T_mismatch rel={rel:.0%}"
    return "PASS"


def price_from_mids(
    df: pd.DataFrame,
    spot: float,
    T: float,
    r: float = DEFAULT_R,
    expiry: str = "",
    band_pts: float = NEAR_ATM_BAND_PTS,
    symbol: str = "NIFTY",
    lot_size: Optional[int] = None,
    timestamp_utc: str = "",
    age_s: Optional[float] = None,
    T_calendar: Optional[float] = None,
    forecast_rv: Optional[float] = None,
) -> PricingSnapshot:
    """Invert mid IVs for near-ATM strikes of one expiry.

    Expected columns (wide form, one row per strike):
      strike, call_bid, call_ask, put_bid, put_ask
    Optional: call_src, put_src (only 'mid' when present),
              call_ltp, put_ltp, call_oi, put_oi, call_vol, put_vol.

    forecast_rv must be supplied by the caller when VRP is wanted. This
    module never invents an RV.
    """
    try:
        lot = int(lot_size) if lot_size is not None else lot_size_for(symbol)
    except Exception as exc:  # noqa: BLE001 — surface unknown symbol loudly
        lot = 0
        empty = PricingSnapshot(
            spot=spot, forward=None, T=T, r=r, expiry=expiry,
            n_paired=0, forward_note=f"lot_size unavailable: {exc}",
            symbol=symbol, lot_size=0, timestamp_utc=timestamp_utc,
            age_s=age_s, snapshot_gate="lot_size_unavailable",
            T_calendar=T_calendar,
        )
        return empty

    empty = PricingSnapshot(
        spot=spot, forward=None, T=T, r=r, expiry=expiry,
        n_paired=0, forward_note="insufficient input",
        symbol=symbol, lot_size=lot, timestamp_utc=timestamp_utc,
        age_s=age_s, T_calendar=T_calendar,
    )
    if df is None or df.empty or not (spot > 0):
        empty.snapshot_gate = "insufficient input"
        return empty
    if T <= 1e-8:
        empty.forward_note = "T<=0 — refuse (expiry at/past settlement)"
        empty.snapshot_gate = "T<=0"
        return empty

    need = {"strike", "call_bid", "call_ask", "put_bid", "put_ask"}
    if not need.issubset(df.columns):
        empty.forward_note = f"missing columns {sorted(need - set(df.columns))}"
        empty.snapshot_gate = "missing_columns"
        return empty

    rows = df.copy()
    rows["strike"] = pd.to_numeric(rows["strike"], errors="coerce")
    rows = rows.dropna(subset=["strike"])
    rows = rows[np.abs(rows["strike"] - spot) <= band_pts]
    if rows.empty:
        empty.forward_note = f"no strikes within {band_pts:g} pts of spot"
        empty.snapshot_gate = "no_near_atm_strikes"
        return empty

    def _side_mid(row, side: str) -> Optional[float]:
        src_col = f"{side}_src"
        if src_col in row.index and pd.notna(row[src_col]) and str(row[src_col]) != "mid":
            return None
        return mid_from_bid_ask(row[f"{side}_bid"], row[f"{side}_ask"])

    call_mids, put_mids, strikes = [], [], []
    for _, row in rows.iterrows():
        cm = _side_mid(row, "call")
        pm = _side_mid(row, "put")
        if cm is None or pm is None:
            continue
        strikes.append(float(row["strike"]))
        call_mids.append(cm)
        put_mids.append(pm)

    F, note = parity_forward_from_mids(
        np.array(strikes), np.array(call_mids), np.array(put_mids), spot,
    )
    snap_gate = _snapshot_gate(T, T_calendar, age_s, F)
    if F is None:
        empty.forward_note = note
        empty.n_paired = len(strikes)
        empty.snapshot_gate = snap_gate if snap_gate != "PASS" else "no_forward"
        return empty

    q = implied_q(spot, F, T, r)
    carry = F - spot

    sides: list[StrikeSideIV] = []
    for _, row in rows.iterrows():
        k = float(row["strike"])
        for side, pfx in (("CE", "call"), ("PE", "put")):
            bid = row[f"{pfx}_bid"]
            ask = row[f"{pfx}_ask"]
            try:
                bid_f, ask_f = float(bid), float(ask)
            except (TypeError, ValueError):
                sides.append(StrikeSideIV(
                    k, side, float("nan"), float("nan"), float("nan"),
                    float("nan"), None, "no_quote",
                ))
                continue
            mid = _side_mid(row, pfx)
            ltp = _num(row, f"{pfx}_ltp")
            oi = _num(row, f"{pfx}_oi")
            vol = _num(row, f"{pfx}_vol")
            # Snapshot-level refuse still prices sides so the log shows them,
            # but marks every side withheld under the snapshot gate.
            if snap_gate != "PASS":
                sides.append(StrikeSideIV(
                    strike=k, side=side,
                    mid=float(mid) if mid is not None else float("nan"),
                    bid=bid_f, ask=ask_f,
                    spread_frac=((ask_f - bid_f) / mid) if mid else float("nan"),
                    iv=None, gate=f"snapshot:{snap_gate}",
                    ltp=ltp, oi=oi, volume=vol,
                ))
                continue
            iv, gate, spr = _gate_side(
                mid, bid_f, ask_f, k, side, F, T, r,
                ltp=ltp, oi=oi, volume=vol,
            )
            sides.append(StrikeSideIV(
                strike=k, side=side,
                mid=float(mid) if mid is not None else float("nan"),
                bid=bid_f, ask=ask_f, spread_frac=spr,
                iv=iv, gate=gate, ltp=ltp, oi=oi, volume=vol,
            ))

    if snap_gate == "PASS":
        sides = _attach_bump_flags(sides)
        comps = _raw_components(sides, F, forecast_rv)
    else:
        comps = _raw_components([], F, forecast_rv)

    return PricingSnapshot(
        spot=spot, forward=F, T=T, r=r, expiry=expiry,
        n_paired=len(strikes), forward_note=note, sides=sides,
        symbol=symbol, lot_size=lot, timestamp_utc=timestamp_utc,
        q=q, carry=carry, age_s=age_s, snapshot_gate=snap_gate,
        T_calendar=T_calendar, components=comps,
    )


def synthetic_chain(
    F: float,
    strikes: list[float],
    sigma: float,
    T: float,
    r: float = DEFAULT_R,
    spread: float = 0.5,
    bump: Optional[tuple[float, str, float]] = None,
    oi: float = 500.0,
    volume: float = 100.0,
) -> pd.DataFrame:
    """Build a wide mid chain from Black-76 for hand-checkable tests.

    bump = (strike, side, sigma_bumped) optionally lifts one contract's mid
    to the price of a higher vol, leaving neighbours on the base sigma.
    """
    rows = []
    for k in strikes:
        caps = {}
        for side in ("CE", "PE"):
            sig = sigma
            if bump and bump[0] == k and bump[1] == side:
                sig = bump[2]
            mid = b76_price(F, k, T, sig, r, side)
            half = spread / 2.0
            pfx = "call" if side == "CE" else "put"
            caps[f"{pfx}_bid"] = mid - half
            caps[f"{pfx}_ask"] = mid + half
            caps[f"{pfx}_src"] = "mid"
            caps[f"{pfx}_ltp"] = mid
            caps[f"{pfx}_oi"] = oi
            caps[f"{pfx}_vol"] = volume
        rows.append({"strike": k, **caps})
    return pd.DataFrame(rows)


def vega_per_vol_point(F: float, K: float, T: float, sigma: float,
                       r: float = DEFAULT_R, side: str = "CE") -> float:
    return greeks(F, K, T, sigma, r, side).vega


def age_seconds(timestamp_utc: str, now_utc: Optional[datetime] = None) -> Optional[float]:
    """Seconds between an ISO timestamp and now. None if unparseable."""
    if not timestamp_utc:
        return None
    try:
        ts = timestamp_utc.replace("Z", "+00:00")
        then = datetime.fromisoformat(ts)
        if then.tzinfo is None:
            from datetime import timezone
            then = then.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if now_utc is None:
        from datetime import timezone
        now_utc = datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        from datetime import timezone
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    return max(0.0, (now_utc - then).total_seconds())


# ---- Phase 3: buckets, history, percentiles, levels ------------------------


def dte_bucket(T: float) -> str:
    """Calendar-day DTE bucket from year fraction T."""
    days = int(round(max(0.0, T) * 365.0))
    if days <= 0:
        return "0d"
    if days <= 2:
        return "1-2d"
    if days <= 7:
        return "3-7d"
    if days <= 14:
        return "8-14d"
    return "15d+"


def tod_bucket(timestamp_utc: str) -> str:
    """IST session bucket from a UTC ISO timestamp. Off-session → 'off'."""
    if not timestamp_utc:
        return "off"
    try:
        ts = timestamp_utc.replace("Z", "+00:00")
        then = datetime.fromisoformat(ts)
        if then.tzinfo is None:
            from datetime import timezone
            then = then.replace(tzinfo=timezone.utc)
        from datetime import timedelta, timezone
        ist = then.astimezone(timezone(timedelta(hours=5, minutes=30)))
        hm = ist.hour * 60 + ist.minute
    except ValueError:
        return "off"
    if 9 * 60 + 15 <= hm < 10 * 60 + 30:
        return "open"
    if 10 * 60 + 30 <= hm < 14 * 60:
        return "mid"
    if 14 * 60 <= hm < 15 * 60 + 30:
        return "close"
    return "off"


def band_for(score: Optional[float]) -> str:
    if score is None:
        return "WITHHELD"
    for lo, hi, name in BANDS:
        if lo <= score < hi or (hi == 100.0 and score <= 100.0 and score >= lo):
            return name
    return "WITHHELD"


def percentile_rank(value: float, history: list[float]) -> Optional[float]:
    """Empirical percentile of value in history, on [0, 100].

    Fraction of history strictly below value, plus half the ties.
    None when history is empty.
    """
    if not history:
        return None
    arr = np.asarray(history, dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) == 0:
        return None
    below = float(np.sum(arr < value))
    ties = float(np.sum(arr == value))
    return 100.0 * (below + 0.5 * ties) / len(arr)


def straddle_expected_move_ratio(
    straddle_mid: float,
    spot: float,
    forecast_rv: float,
    T: float,
) -> Optional[float]:
    """ATM straddle mid / (√(2/π) · S · σ_RV · √T). None when inputs unusable."""
    if not (straddle_mid > 0 and spot > 0 and forecast_rv > 0 and T > 1e-8):
        return None
    em = STRADDLE_EM_FACTOR * spot * forecast_rv * math.sqrt(T)
    if em <= 0:
        return None
    return straddle_mid / em


@dataclass(frozen=True)
class BookObservation:
    timestamp_utc: str
    symbol: str
    dte_bucket: str
    tod_bucket: str
    vrp: Optional[float]
    straddle_em: Optional[float]
    atm_skew_vp: Optional[float]
    max_residual_vp: Optional[float]


@dataclass(frozen=True)
class StrikeObservation:
    timestamp_utc: str
    symbol: str
    dte_bucket: str
    tod_bucket: str
    strike: float
    side: str
    residual_vp: float


@dataclass(frozen=True)
class LevelScore:
    level: str
    strike: Optional[float]
    score: Optional[float]
    band: str
    gate: str
    history_depth: int
    components: dict[str, Optional[float]]  # component → percentile


@dataclass
class BloatReport:
    symbol: str
    timestamp_utc: str
    dte_bucket: str
    tod_bucket: str
    snapshot_gate: str
    score_gate: str
    levels: list[LevelScore] = field(default_factory=list)
    inputs: dict[str, Any] = field(default_factory=dict)

    def as_table(self) -> str:
        """Plain-text table for CLI / research logs."""
        lines = [
            f"{self.symbol} · {self.timestamp_utc or 'no-ts'} · "
            f"bucket {self.dte_bucket}/{self.tod_bucket} · "
            f"snap={self.snapshot_gate} · score={self.score_gate}",
            f"{'LEVEL':<12} {'STRIKE':>8} {'SCORE':>6} {'BAND':<11} {'DEPTH':>5}  GATE",
        ]
        for lv in self.levels:
            strike = "—" if lv.strike is None else f"{lv.strike:.0f}"
            score = "—" if lv.score is None else f"{lv.score:.0f}"
            lines.append(
                f"{lv.level:<12} {strike:>8} {score:>6} {lv.band:<11} "
                f"{lv.history_depth:>5}  {lv.gate}"
            )
        return "\n".join(lines)


class BloatHistory:
    """In-memory trailing history for percentile ranks. Pure; no I/O."""

    def __init__(self) -> None:
        self.book: list[BookObservation] = []
        self.strike: list[StrikeObservation] = []

    def observe(self, snap: PricingSnapshot) -> None:
        """Append one snapshot. Skips when the snapshot gate failed."""
        if snap.snapshot_gate != "PASS" or snap.components is None:
            return
        dte_b = dte_bucket(snap.T)
        tod_b = tod_bucket(snap.timestamp_utc)
        c = snap.components
        straddle_em = None
        if (
            c.atm_straddle_mid is not None
            and c.forecast_rv is not None
            and c.forecast_rv > 0
            and snap.spot > 0
            and snap.T > 1e-8
        ):
            straddle_em = straddle_expected_move_ratio(
                c.atm_straddle_mid, snap.spot, c.forecast_rv, snap.T,
            )
        self.book.append(BookObservation(
            timestamp_utc=snap.timestamp_utc,
            symbol=snap.symbol,
            dte_bucket=dte_b,
            tod_bucket=tod_b,
            vrp=c.vrp if c.vrp_gate == "PASS" else None,
            straddle_em=straddle_em,
            atm_skew_vp=c.atm_skew_vp,
            max_residual_vp=c.max_residual_vp,
        ))
        for s in snap.passed:
            if s.residual_vp is None:
                continue
            self.strike.append(StrikeObservation(
                timestamp_utc=snap.timestamp_utc,
                symbol=snap.symbol,
                dte_bucket=dte_b,
                tod_bucket=tod_b,
                strike=s.strike,
                side=s.side,
                residual_vp=s.residual_vp,
            ))

    def _book_values(
        self, symbol: str, dte_b: str, tod_b: str, field_name: str,
    ) -> list[float]:
        out = []
        for row in self.book:
            if row.symbol != symbol or row.dte_bucket != dte_b or row.tod_bucket != tod_b:
                continue
            v = getattr(row, field_name)
            if v is not None and math.isfinite(v):
                out.append(float(v))
        return out

    def _strike_values(
        self, symbol: str, dte_b: str, tod_b: str, strike: float, side: str,
    ) -> list[float]:
        out = []
        for row in self.strike:
            if (
                row.symbol == symbol
                and row.dte_bucket == dte_b
                and row.tod_bucket == tod_b
                and row.strike == strike
                and row.side == side
            ):
                out.append(float(row.residual_vp))
        return out

    def rank(
        self, symbol: str, dte_b: str, tod_b: str, field_name: str, value: Optional[float],
    ) -> tuple[Optional[float], int, str]:
        """Return (percentile, history_depth, gate)."""
        hist = self._book_values(symbol, dte_b, tod_b, field_name)
        n = len(hist)
        if value is None:
            return None, n, f"{field_name}_missing"
        if n < MIN_HISTORY:
            return None, n, f"thin_history n={n}<{MIN_HISTORY}"
        pct = percentile_rank(value, hist)
        return pct, n, "PASS"

    def rank_strike_residual(
        self, symbol: str, dte_b: str, tod_b: str,
        strike: float, side: str, residual_vp: Optional[float],
    ) -> tuple[Optional[float], int, str]:
        hist = self._strike_values(symbol, dte_b, tod_b, strike, side)
        n = len(hist)
        if residual_vp is None:
            return None, n, "residual_missing"
        if n < MIN_HISTORY:
            return None, n, f"thin_history n={n}<{MIN_HISTORY}"
        return percentile_rank(residual_vp, hist), n, "PASS"


def _average(vals: list[float]) -> Optional[float]:
    return float(np.mean(vals)) if vals else None


def score_levels(
    snap: PricingSnapshot,
    history: BloatHistory,
    levels: Optional[dict[str, float]] = None,
    *,
    record: bool = False,
) -> BloatReport:
    """Percentile-score named levels against trailing history in the same bucket.

    ``levels`` maps level name → strike. ATM defaults to the snapshot's
    ATM strike when omitted. Call wall / put wall / magnet / max pain must
    be supplied by the caller (from GEX); missing ones are WITHHELD.

    When ``record`` is True the snapshot is appended to history **after**
    scoring, so the current print is not in its own reference set
    (point-in-time).
    """
    dte_b = dte_bucket(snap.T)
    tod_b = tod_bucket(snap.timestamp_utc)
    report = BloatReport(
        symbol=snap.symbol,
        timestamp_utc=snap.timestamp_utc,
        dte_bucket=dte_b,
        tod_bucket=tod_b,
        snapshot_gate=snap.snapshot_gate,
        score_gate="PASS",
        inputs=snap.inputs_log(),
    )

    if snap.snapshot_gate != "PASS" or snap.components is None:
        report.score_gate = f"snapshot:{snap.snapshot_gate}"
        for name in LEVEL_ORDER:
            report.levels.append(LevelScore(
                level=name, strike=None, score=None, band="WITHHELD",
                gate=report.score_gate, history_depth=0, components={},
            ))
        return report

    c = snap.components
    straddle_em = None
    if c.atm_straddle_mid is not None and c.forecast_rv is not None:
        straddle_em = straddle_expected_move_ratio(
            c.atm_straddle_mid, snap.spot, c.forecast_rv, snap.T,
        )

    # Book-level component percentiles (shared by every level that uses them).
    book_fields = {
        "vrp": c.vrp if c.vrp_gate == "PASS" else None,
        "straddle_em": straddle_em,
        "atm_skew_vp": c.atm_skew_vp,
        "max_residual_vp": c.max_residual_vp,
    }
    book_pcts: dict[str, Optional[float]] = {}
    book_depths: list[int] = []
    book_gates: list[str] = []
    for name, val in book_fields.items():
        pct, n, gate = history.rank(snap.symbol, dte_b, tod_b, name, val)
        book_pcts[name] = pct
        book_depths.append(n)
        if gate != "PASS" and val is not None:
            book_gates.append(f"{name}:{gate}")
        elif val is None:
            book_gates.append(f"{name}:missing")

    level_strikes: dict[str, Optional[float]] = {
        "ATM": c.atm_strike,
        "call_wall": None,
        "put_wall": None,
        "magnet": None,
        "max_pain": None,
    }
    if levels:
        for k, v in levels.items():
            if k in level_strikes and v is not None:
                level_strikes[k] = float(v)

    for name in LEVEL_ORDER:
        strike = level_strikes.get(name)
        if strike is None:
            report.levels.append(LevelScore(
                level=name, strike=None, score=None, band="WITHHELD",
                gate="strike_not_supplied", history_depth=0, components={},
            ))
            continue

        ce = next((s for s in snap.passed if s.strike == strike and s.side == "CE"), None)
        pe = next((s for s in snap.passed if s.strike == strike and s.side == "PE"), None)
        if ce is None and pe is None:
            report.levels.append(LevelScore(
                level=name, strike=strike, score=None, band="WITHHELD",
                gate="strike_not_in_passed", history_depth=0, components={},
            ))
            continue

        comps: dict[str, Optional[float]] = {}
        depths: list[int] = []
        gates: list[str] = []

        # Strike residual percentiles — richness vs neighbours at this strike.
        # ATM skips these in the composite: a parallel IV shift leaves
        # residuals flat and would dilute VRP / straddle_em. Walls and the
        # other named levels keep them, because local richness is the point.
        if name != "ATM":
            for side_obj, side in ((ce, "CE"), (pe, "PE")):
                if side_obj is None:
                    continue
                key = f"resid_{side.lower()}"
                pct, n, gate = history.rank_strike_residual(
                    snap.symbol, dte_b, tod_b, strike, side, side_obj.residual_vp,
                )
                comps[key] = pct
                depths.append(n)
                if gate != "PASS":
                    gates.append(f"{key}:{gate}")

        # Book components apply to every named level (same expiry surface).
        for k, pct in book_pcts.items():
            comps[k] = pct
        depths.extend(book_depths)

        usable = [v for v in comps.values() if v is not None]
        depth = min(depths) if depths else 0
        if not usable:
            gate = "; ".join(gates + book_gates) or "no_components"
            if depth < MIN_HISTORY:
                gate = f"thin_history n={depth}<{MIN_HISTORY}"
            report.levels.append(LevelScore(
                level=name, strike=strike, score=None, band="WITHHELD",
                gate=gate, history_depth=depth, components=comps,
            ))
            continue

        score = _average(usable)
        report.levels.append(LevelScore(
            level=name, strike=strike, score=score, band=band_for(score),
            gate="PASS", history_depth=depth, components=comps,
        ))
    if record:
        history.observe(snap)
    return report


# ---- Phase 4: point-in-time validation ------------------------------------


def realized_vol_to_expiry(spot_t: float, spot_expiry: float, T: float) -> float:
    """Annualised close-to-close RV from spot_t to spot_expiry over year-fraction T.

    Fails loud on bad inputs. Never returns the realized_vol module's 0.15 fallback.
    """
    if not (spot_t > 0 and spot_expiry > 0 and T > 1e-8):
        raise ValueError(
            f"realized_vol_to_expiry needs spot_t>0, spot_expiry>0, T>0; "
            f"got {spot_t}, {spot_expiry}, {T}"
        )
    return abs(math.log(spot_expiry / spot_t)) / math.sqrt(T)


def straddle_pnl_pts(
    straddle_mid: float,
    spot_t: float,
    spot_expiry: float,
) -> float:
    """Rough long-ATM-straddle P&L in index points: |S_exp − S_t| − premium paid.

    Settlement proxy uses the spot move against the premium paid at t.
    Decision-support only — not a filled trade mark.
    """
    if not (straddle_mid >= 0 and spot_t > 0 and spot_expiry > 0):
        raise ValueError("straddle_pnl_pts needs non-negative mid and positive spots")
    return abs(spot_expiry - spot_t) - straddle_mid


@dataclass(frozen=True)
class ScoredOutcome:
    timestamp_utc: str
    score: float
    band: str
    atm_iv: float
    rv_to_expiry: float
    iv_minus_rv: float
    straddle_pnl: Optional[float]
    T: float


@dataclass(frozen=True)
class BandOutcome:
    band: str
    n: int
    mean_iv_minus_rv: Optional[float]
    ci95_lo: Optional[float]
    ci95_hi: Optional[float]
    mean_straddle_pnl: Optional[float]


@dataclass
class ValidationReport:
    n_scored: int
    n_skipped: int
    bands: list[BandOutcome]
    decile_means: list[tuple[int, int, float]]  # (decile 1..10, n, mean iv-rv)
    monotonic_deciles: Optional[bool]
    power_note: str
    claim_ok: bool  # True only when n_scored >= MIN_VALIDATION_N and monotonicity holds

    def as_text(self) -> str:
        lines = [
            f"validation · scored={self.n_scored} skipped={self.n_skipped} · "
            f"claim_ok={self.claim_ok}",
            self.power_note,
            f"{'BAND':<12} {'N':>5} {'IV-RV':>8} {'CI95':>18} {'STRDL_PNL':>10}",
        ]
        for b in self.bands:
            iv = "—" if b.mean_iv_minus_rv is None else f"{b.mean_iv_minus_rv:+.3f}"
            if b.ci95_lo is None or b.ci95_hi is None:
                ci = "—"
            else:
                ci = f"[{b.ci95_lo:+.3f},{b.ci95_hi:+.3f}]"
            pnl = "—" if b.mean_straddle_pnl is None else f"{b.mean_straddle_pnl:+.1f}"
            lines.append(f"{b.band:<12} {b.n:>5} {iv:>8} {ci:>18} {pnl:>10}")
        if self.decile_means:
            lines.append("decile means (IV−RV):")
            for d, n, m in self.decile_means:
                lines.append(f"  D{d}: n={n} mean={m:+.3f}")
            lines.append(f"decile monotonic (rising IV−RV with score): {self.monotonic_deciles}")
        return "\n".join(lines)


def _mean_ci(vals: list[float]) -> tuple[Optional[float], Optional[float], Optional[float]]:
    if not vals:
        return None, None, None
    arr = np.asarray(vals, dtype=float)
    mean = float(np.mean(arr))
    if len(arr) < 2:
        return mean, None, None
    se = float(np.std(arr, ddof=1) / math.sqrt(len(arr)))
    return mean, mean - _Z95 * se, mean + _Z95 * se


def collect_outcomes(
    rows: list[dict[str, Any]],
) -> list[ScoredOutcome]:
    """Build outcomes from dicts with keys:

    timestamp_utc, score, band, atm_iv, spot_t, spot_expiry, T,
    and optional straddle_mid.

    Skips rows that cannot produce a realized vol (raises are not swallowed
    per row — bad T/spot on a row is skipped via explicit checks).
    """
    out: list[ScoredOutcome] = []
    for row in rows:
        score = row.get("score")
        band = row.get("band")
        atm_iv = row.get("atm_iv")
        spot_t = row.get("spot_t")
        spot_expiry = row.get("spot_expiry")
        T = row.get("T")
        if score is None or band in (None, "WITHHELD") or atm_iv is None:
            continue
        try:
            rv = realized_vol_to_expiry(float(spot_t), float(spot_expiry), float(T))
        except (TypeError, ValueError):
            continue
        pnl = None
        sm = row.get("straddle_mid")
        if sm is not None:
            try:
                pnl = straddle_pnl_pts(float(sm), float(spot_t), float(spot_expiry))
            except (TypeError, ValueError):
                pnl = None
        out.append(ScoredOutcome(
            timestamp_utc=str(row.get("timestamp_utc") or ""),
            score=float(score),
            band=str(band),
            atm_iv=float(atm_iv),
            rv_to_expiry=rv,
            iv_minus_rv=float(atm_iv) - rv,
            straddle_pnl=pnl,
            T=float(T),
        ))
    return out


def validate_outcomes(
    outcomes: list[ScoredOutcome],
    *,
    n_skipped: int = 0,
) -> ValidationReport:
    """Summarise IV−RV and straddle P&L by band; check decile monotonicity.

    claim_ok is True only when n_scored >= MIN_VALIDATION_N and the decile
    means of IV−RV are non-decreasing in score (richer score → IV more above
    realized). With weekly Nifty history this bar is rarely cleared early on;
    the report still prints so uncertainty is visible.
    """
    band_order = [name for _, _, name in BANDS]
    by_band: dict[str, list[ScoredOutcome]] = {b: [] for b in band_order}
    for o in outcomes:
        by_band.setdefault(o.band, []).append(o)

    bands: list[BandOutcome] = []
    for name in band_order:
        grp = by_band.get(name, [])
        ivs = [o.iv_minus_rv for o in grp]
        pnls = [o.straddle_pnl for o in grp if o.straddle_pnl is not None]
        mean, lo, hi = _mean_ci(ivs)
        pnl_mean = float(np.mean(pnls)) if pnls else None
        bands.append(BandOutcome(
            band=name, n=len(grp),
            mean_iv_minus_rv=mean, ci95_lo=lo, ci95_hi=hi,
            mean_straddle_pnl=pnl_mean,
        ))

    decile_means: list[tuple[int, int, float]] = []
    monotonic: Optional[bool] = None
    if outcomes:
        scores = np.asarray([o.score for o in outcomes], dtype=float)
        ivrv = np.asarray([o.iv_minus_rv for o in outcomes], dtype=float)
        # Decile edges on score; require at least one point per occupied bin.
        edges = np.percentile(scores, np.linspace(0, 100, 11))
        edges[0] = -np.inf
        edges[-1] = np.inf
        means = []
        for d in range(10):
            lo_e, hi_e = edges[d], edges[d + 1]
            if d < 9:
                mask = (scores >= lo_e) & (scores < hi_e)
            else:
                mask = (scores >= lo_e) & (scores <= hi_e)
            n = int(mask.sum())
            if n == 0:
                continue
            m = float(np.mean(ivrv[mask]))
            decile_means.append((d + 1, n, m))
            means.append(m)
        if len(means) >= 2:
            monotonic = all(means[i] <= means[i + 1] + 1e-12 for i in range(len(means) - 1))

    n = len(outcomes)
    if n < MIN_VALIDATION_N:
        power = (
            f"LOW POWER: n_scored={n} < MIN_VALIDATION_N={MIN_VALIDATION_N}. "
            f"Weekly Nifty gives ~50 independent expiries/year — do not overclaim."
        )
        claim = False
    elif monotonic is not True:
        power = (
            f"n_scored={n} meets the count bar, but decile IV−RV is not monotonic "
            f"rising with score (monotonic={monotonic}). claim_ok=False."
        )
        claim = False
    else:
        power = (
            f"n_scored={n} and decile IV−RV rises with score. Still one market/"
            f"sample — treat as research, not a licence to size up."
        )
        claim = True

    return ValidationReport(
        n_scored=n,
        n_skipped=n_skipped,
        bands=bands,
        decile_means=decile_means,
        monotonic_deciles=monotonic,
        power_note=power,
        claim_ok=claim,
    )


def outcomes_from_reports(
    items: list[tuple[BloatReport, float, float, float, Optional[float]]],
) -> tuple[list[ScoredOutcome], int]:
    """(report, spot_t, spot_expiry, T, straddle_mid|None) → outcomes, n_skipped."""
    rows = []
    skipped = 0
    for report, spot_t, spot_expiry, T, straddle_mid in items:
        atm = next((lv for lv in report.levels if lv.level == "ATM"), None)
        if atm is None or atm.score is None or atm.band == "WITHHELD":
            skipped += 1
            continue
        atm_iv = None
        if report.inputs and report.inputs.get("components"):
            atm_iv = report.inputs["components"].get("atm_iv")
        if atm_iv is None:
            skipped += 1
            continue
        rows.append({
            "timestamp_utc": report.timestamp_utc,
            "score": atm.score,
            "band": atm.band,
            "atm_iv": atm_iv,
            "spot_t": spot_t,
            "spot_expiry": spot_expiry,
            "T": T,
            "straddle_mid": straddle_mid,
        })
    return collect_outcomes(rows), skipped


# ---- Live cockpit helpers (Options Analytics) ------------------------------


def wide_from_contracts(
    contracts: pd.DataFrame,
) -> tuple[Optional[pd.DataFrame], float, str]:
    """Pivot long contracts (CE/PE rows) to the wide form price_from_mids expects.

    Uses the nearest expiry. When bid/ask are missing but mid is present,
    both sides are set to mid and src=mid (zero spread). Returns
    (wide_df|None, T, expiry_iso).
    """
    if contracts is None or getattr(contracts, "empty", True):
        return None, 0.0, ""
    need = {"strike", "type"}
    if not need.issubset(contracts.columns):
        return None, 0.0, ""

    df = contracts.copy()
    df["type"] = df["type"].astype(str).str.upper()
    df["type"] = df["type"].replace({"CALL": "CE", "C": "CE", "PUT": "PE", "P": "PE"})
    if "expiry" not in df.columns or df["expiry"].dropna().empty:
        return None, 0.0, ""
    expiries = sorted(df["expiry"].dropna().unique(), key=lambda x: str(x))
    near = expiries[0]
    near_df = df[df["expiry"] == near]
    if "T" in near_df.columns and near_df["T"].notna().any():
        T = float(near_df["T"].dropna().iloc[0])
    else:
        T = 0.0
    if hasattr(near, "strftime"):
        expiry_iso = near.strftime("%Y-%m-%d")
    else:
        expiry_iso = str(near)[:10]

    rows = []
    for strike, g in near_df.groupby("strike"):
        cell: dict[str, Any] = {"strike": float(strike)}
        for side, pfx in (("CE", "call"), ("PE", "put")):
            sub = g[g["type"] == side]
            if sub.empty:
                continue
            r = sub.iloc[0]
            bid = r["bid"] if "bid" in sub.columns and pd.notna(r.get("bid")) else None
            ask = r["ask"] if "ask" in sub.columns and pd.notna(r.get("ask")) else None
            mid = r["mid"] if "mid" in sub.columns and pd.notna(r.get("mid")) else None
            if (bid is None or ask is None or float(bid) <= 0 or float(ask) <= 0) and mid is not None and float(mid) > 0:
                bid = float(mid)
                ask = float(mid)
            if bid is None or ask is None:
                continue
            try:
                bid_f, ask_f = float(bid), float(ask)
            except (TypeError, ValueError):
                continue
            if not (bid_f > 0 and ask_f > 0):
                continue
            cell[f"{pfx}_bid"] = bid_f
            cell[f"{pfx}_ask"] = ask_f
            cell[f"{pfx}_src"] = "mid"
            if "oi" in sub.columns and pd.notna(r.get("oi")):
                cell[f"{pfx}_oi"] = float(r["oi"])
            if mid is not None:
                cell[f"{pfx}_ltp"] = float(mid)
            elif "price" in sub.columns and pd.notna(r.get("price")):
                cell[f"{pfx}_ltp"] = float(r["price"])
        if "call_bid" in cell and "put_bid" in cell:
            rows.append(cell)
    if not rows:
        return None, T, expiry_iso
    return pd.DataFrame(rows), T, expiry_iso


def report_payload(report: BloatReport, *, research: bool = True) -> dict[str, Any]:
    """JSON-serialisable payload for Options Analytics."""
    levels = []
    for lv in report.levels:
        levels.append({
            "level": lv.level,
            "strike": None if lv.strike is None else round(float(lv.strike), 1),
            "score": None if lv.score is None else round(float(lv.score), 1),
            "band": lv.band,
            "gate": lv.gate,
            "history_depth": int(lv.history_depth),
            "components": {
                k: (None if v is None else round(float(v), 1))
                for k, v in (lv.components or {}).items()
            },
        })
    comps = (report.inputs or {}).get("components") or {}
    return {
        "research": bool(research),
        "disclaimer": (
            "Research / decision-support only. Band = premium richness vs this "
            "index's own recent history in the same DTE and session bucket — "
            "not a direction call, not that a wall holds, not a trade to take."
        ),
        "symbol": report.symbol,
        "timestamp_utc": report.timestamp_utc,
        "dte_bucket": report.dte_bucket,
        "tod_bucket": report.tod_bucket,
        "snapshot_gate": report.snapshot_gate,
        "score_gate": report.score_gate,
        "claim_ok": False,  # cockpit stays research until Phase 4 clears in ops
        "levels": levels,
        "raw": {
            "atm_iv": comps.get("atm_iv"),
            "atm_straddle_mid": comps.get("atm_straddle_mid"),
            "atm_skew_vp": comps.get("atm_skew_vp"),
            "vrp": comps.get("vrp"),
            "vrp_gate": comps.get("vrp_gate"),
            "forward": (report.inputs or {}).get("forward"),
            "carry_pts": (report.inputs or {}).get("carry_pts"),
            "lot_size": (report.inputs or {}).get("lot_size"),
            "T": (report.inputs or {}).get("T"),
        },
    }


def empty_bloat_payload(reason: str, symbol: str = "NIFTY") -> dict[str, Any]:
    return {
        "research": True,
        "disclaimer": (
            "Research / decision-support only. Premium richness vs own history — "
            "not a direction call and not a trade to take."
        ),
        "symbol": symbol,
        "timestamp_utc": "",
        "dte_bucket": "",
        "tod_bucket": "",
        "snapshot_gate": reason,
        "score_gate": reason,
        "claim_ok": False,
        "levels": [],
        "raw": {},
        "error": reason,
    }

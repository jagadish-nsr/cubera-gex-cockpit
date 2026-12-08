"""Premium-bloat Phases 1–2: mid IV off the parity forward, gates, raw components.

Pure math. No network. No percentile score yet (that is Phase 3).

Phase 1
-------
1. Mid from bid/ask when both sides are quoted and positive.
2. Parity forward F from near-ATM mids (K + C − P).
3. Black-76 IV invert for each near-ATM call and put mid against that F.
4. Quality gates that withhold a number rather than invent one.
5. Bump flag when a side sits ≥ BUMP_FLAG_VP above its local neighbours.

Phase 2
-------
6. Every snapshot carries its inputs in the open: timestamp, symbol, lot,
   T, F, r, q, spot, expiry, age, forward note.
7. Extra gates when the columns exist: LTP vs mid, min OI, min volume,
   snapshot age, calendar-T disagreement.
8. Raw components (not percentiles): ATM IV, ATM straddle mid, ATM skew,
   residual stats, and VRP only when forecast_rv is supplied explicitly.
   The realized-vol helper's silent 0.15 fallback is never used here.

Convention note: GEX elsewhere uses short_call_short_put. This module
does not touch GEX. It only prices premiums.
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

"""Premium-bloat Phase 1: implied vol from mid, priced off the parity forward.

Pure math. No network. No percentile score yet (that is Phase 3).

What this module does
---------------------
1. Build a mid from bid/ask when both sides are quoted and positive.
2. Fit a parity forward F from near-ATM mids (K + C − P).
3. Invert Black-76 IV for each near-ATM call and put mid against that F.
4. Gate rows that fail quality checks (withhold, do not invent a number).
5. Flag a strike whose IV sits ≥ BUMP_FLAG_VP vol-points above its local
   neighbours — the hand-check that a +2vp bump is visible.

What it does not do
-------------------
- Percentile scoring, VRP, straddle expected-move, cockpit card.
- Vendor IV. Mid + F only.
- Deep ITM. Those strikes stay outside NEAR_ATM_BAND_PTS; their wide
  spreads made the earlier intrinsic audit look broken.

Convention note: GEX elsewhere uses short_call_short_put. This module
does not touch GEX. It only prices premiums.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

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

    @property
    def passed(self) -> list[StrikeSideIV]:
        return [s for s in self.sides if s.gate == "PASS" and s.iv is not None]

    @property
    def bumped(self) -> list[StrikeSideIV]:
        return [s for s in self.sides if s.bumped]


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


def _gate_side(
    mid: Optional[float],
    bid: float,
    ask: float,
    strike: float,
    side: str,
    F: float,
    T: float,
    r: float,
) -> tuple[Optional[float], str, float]:
    """Return (iv_or_None, gate, spread_frac)."""
    if mid is None:
        return None, "no_mid", float("nan")
    spread = float(ask) - float(bid)
    spread_frac = spread / mid if mid > 0 else float("inf")
    if spread_frac > MAX_SPREAD_FRAC:
        return None, f"spread {spread_frac:.0%} of mid", spread_frac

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
    """Flag a side whose IV sits ≥ BUMP_FLAG_VP above the local neighbour median.

    Neighbours = the nearest BUMP_NEIGHBOUR_HALFW strikes on the same side that
    also PASS. The strike itself is excluded from the median.
    """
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
        # indices of peers within half-width in strike rank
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
                residual_vp=None, bumped=False,
            ))
            continue
        med = float(np.median(neigh))
        resid_vp = (s.iv - med) * 100.0  # vol points
        # 1e-9 absorbs the invert→median float dust that left a true +2vp
        # residual at 1.999… on the hand-check fixture.
        out.append(StrikeSideIV(
            strike=s.strike, side=s.side, mid=s.mid, bid=s.bid, ask=s.ask,
            spread_frac=s.spread_frac, iv=s.iv, gate=s.gate,
            residual_vp=resid_vp, bumped=resid_vp + 1e-9 >= BUMP_FLAG_VP,
        ))
    return out


def price_from_mids(
    df: pd.DataFrame,
    spot: float,
    T: float,
    r: float = DEFAULT_R,
    expiry: str = "",
    band_pts: float = NEAR_ATM_BAND_PTS,
) -> PricingSnapshot:
    """Invert mid IVs for near-ATM strikes of one expiry.

    Expected columns (wide form, one row per strike):
      strike, call_bid, call_ask, put_bid, put_ask
    Optional: call_src, put_src (only 'mid' rows are priced when present).

    Returns a PricingSnapshot. Forward failure → sides empty, forward None.
    """
    empty = PricingSnapshot(
        spot=spot, forward=None, T=T, r=r, expiry=expiry,
        n_paired=0, forward_note="insufficient input",
    )
    if df is None or df.empty or not (spot > 0) or not (T > 1e-8):
        if T <= 1e-8:
            empty.forward_note = "T<=0 — refuse (expiry at/past settlement)"
        return empty

    need = {"strike", "call_bid", "call_ask", "put_bid", "put_ask"}
    if not need.issubset(df.columns):
        empty.forward_note = f"missing columns {sorted(need - set(df.columns))}"
        return empty

    rows = df.copy()
    rows["strike"] = pd.to_numeric(rows["strike"], errors="coerce")
    rows = rows.dropna(subset=["strike"])
    rows = rows[np.abs(rows["strike"] - spot) <= band_pts]
    if rows.empty:
        empty.forward_note = f"no strikes within {band_pts:g} pts of spot"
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
    if F is None:
        empty.forward_note = note
        empty.n_paired = len(strikes)
        return empty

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
            iv, gate, spr = _gate_side(mid, bid_f, ask_f, k, side, F, T, r)
            sides.append(StrikeSideIV(
                strike=k, side=side,
                mid=float(mid) if mid is not None else float("nan"),
                bid=bid_f, ask=ask_f, spread_frac=spr,
                iv=iv, gate=gate,
            ))

    sides = _attach_bump_flags(sides)
    return PricingSnapshot(
        spot=spot, forward=F, T=T, r=r, expiry=expiry,
        n_paired=len(strikes), forward_note=note, sides=sides,
    )


def synthetic_chain(
    F: float,
    strikes: list[float],
    sigma: float,
    T: float,
    r: float = DEFAULT_R,
    spread: float = 0.5,
    bump: Optional[tuple[float, str, float]] = None,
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
        rows.append({"strike": k, **caps})
    return pd.DataFrame(rows)


# Re-export greeks helper so a caller can turn residual_vp into rupees later
# without importing the pricer directly. Phase 1 does not score rupees yet.
def vega_per_vol_point(F: float, K: float, T: float, sigma: float,
                       r: float = DEFAULT_R, side: str = "CE") -> float:
    return greeks(F, K, T, sigma, r, side).vega

"""GEX / DEX flips as price-profile zero-crossings — NOT static strikes.

Approach (gex-math skill):
  1. Hold each contract's market IV, K, T, and parity-implied r/q fixed
     (sticky-strike assumption — logged on output).
  2. Build a spot grid S' in spot * [1-range .. 1+range] at fixed steps.
  3. At each S', RECOMPUTE BS γ or δ; apply short_call_short_put; sum.
  4. The flip = price where the curve crosses zero (linear interpolation).

Fail loud: no crossing in range → flip=None + flag. Multiple crossings →
return the one nearest spot, flag the rest. Never fabricate a level.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from gex.bs import bs_delta, bs_gamma


@dataclass
class FlipResult:
    flip: float | None
    profile: pd.DataFrame  # columns: spot + total_gex or total_dex
    crossings: list[float] = field(default_factory=list)
    flagged: bool = False
    note: str = ""


def _crossing_result(
    grid: np.ndarray,
    totals: np.ndarray,
    spot: float,
    *,
    profile: pd.DataFrame,
    kind: str,
    grid_range: float,
) -> FlipResult:
    """Nearest zero-crossing on ``totals`` vs ``grid``, or a flagged miss."""
    crossings: list[float] = []
    n_steps = len(grid)
    for i in range(n_steps - 1):
        y0, y1 = float(totals[i]), float(totals[i + 1])
        if y0 == 0.0:
            crossings.append(float(grid[i]))
        elif y0 * y1 < 0:
            x0, x1 = float(grid[i]), float(grid[i + 1])
            crossings.append(float(x0 - y0 * (x1 - x0) / (y1 - y0)))
    if float(totals[-1]) == 0.0:
        crossings.append(float(grid[-1]))

    if not crossings:
        return FlipResult(
            flip=None,
            profile=profile,
            crossings=[],
            flagged=True,
            note=(
                f"Aggregate {kind} never crosses zero within "
                f"+/-{grid_range:.0%} of spot - no {kind} flip in range (NOT fabricated)."
            ),
        )

    nearest = min(crossings, key=lambda x: abs(x - spot))
    flagged = len(crossings) > 1
    note = (
        f"Multiple {kind} zero-crossings {[round(c, 2) for c in crossings]}; "
        f"returning the one nearest spot ({nearest:.2f})."
        if flagged
        else ""
    )
    return FlipResult(
        flip=nearest, profile=profile, crossings=crossings, flagged=flagged, note=note
    )


def _flip_inputs(
    contracts: pd.DataFrame,
    dealer_sign_model: str,
) -> tuple[pd.DataFrame, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    from gex.core import _require_sign

    _require_sign(dealer_sign_model)
    required = {"strike", "type", "oi", "iv", "T", "r", "q"}
    missing = required - set(contracts.columns)
    if missing:
        raise ValueError(f"contracts missing columns for flip: {sorted(missing)}")

    df = contracts.copy()
    df["type"] = df["type"].str.upper()
    K = df["strike"].to_numpy(dtype=float)
    T = df["T"].to_numpy(dtype=float)
    iv = df["iv"].to_numpy(dtype=float)
    oi = df["oi"].to_numpy(dtype=float)
    r = df["r"].to_numpy(dtype=float)
    q = df["q"].to_numpy(dtype=float)
    weight = df["weight"].to_numpy(dtype=float) if "weight" in df.columns else np.ones(len(df))
    return df, K, T, iv, oi, r, q, weight


def gamma_flip_profile(
    contracts: pd.DataFrame,
    spot: float,
    contract_size: int = 1,
    grid_range: float = 0.10,
    grid_step: float = 0.0025,
    dealer_sign_model: str = "short_call_short_put",
) -> FlipResult:
    """Call−put gamma balance zero-crossing. Not a long-gamma pin.

    ``contract_size`` scales the profile and does not move a zero-crossing.
    The only accepted sign model is ``short_call_short_put``.
    """
    df, K, T, iv, oi, r, q, weight = _flip_inputs(contracts, dealer_sign_model)

    n_steps = int(round(2 * grid_range / grid_step)) + 1
    grid = spot * (1 - grid_range + grid_step * np.arange(n_steps))

    totals = np.empty(n_steps)
    types = df["type"].to_numpy()
    for i, s_hyp in enumerate(grid):
        g = bs_gamma(s_hyp, K, T, iv, r, q)
        # Call magnitude minus put magnitude — book-balance price.
        sign = np.where(types == "C", 1.0, -1.0)
        gex = sign * g * oi * weight * contract_size * s_hyp * s_hyp * 0.01
        totals[i] = gex.sum()

    profile = pd.DataFrame({"spot": grid, "total_gex": totals})
    return _crossing_result(
        grid, totals, spot, profile=profile, kind="GEX", grid_range=grid_range
    )


def dex_flip_profile(
    contracts: pd.DataFrame,
    spot: float,
    contract_size: int = 1,
    grid_range: float = 0.10,
    grid_step: float = 0.0025,
    dealer_sign_model: str = "short_call_short_put",
) -> FlipResult:
    """Net DEX inventory zero-crossing under short_call_short_put.

    At each hypothetical spot S', recompute BS δ (sticky IV), then
    inventory = −δ · OI · (S' · 0.01 · lot) · weight. The flip is where
    Σ inventory crosses zero. Inventory map only — not a direction call.
    ``contract_size`` scales the profile and does not move a zero-crossing.
    """
    df, K, T, iv, oi, r, q, weight = _flip_inputs(contracts, dealer_sign_model)

    n_steps = int(round(2 * grid_range / grid_step)) + 1
    grid = spot * (1 - grid_range + grid_step * np.arange(n_steps))
    types = df["type"].to_numpy()

    totals = np.empty(n_steps)
    for i, s_hyp in enumerate(grid):
        delta = bs_delta(s_hyp, K, T, iv, r, q, option_type=types)
        scale = float(s_hyp) * 0.01 * float(contract_size)
        # Same inventory greek as per_strike_dex: −δ · OI · scale · weight
        totals[i] = float((-delta * oi * scale * weight).sum())

    profile = pd.DataFrame({"spot": grid, "total_dex": totals})
    return _crossing_result(
        grid, totals, spot, profile=profile, kind="DEX", grid_range=grid_range
    )

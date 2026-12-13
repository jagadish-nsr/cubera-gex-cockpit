"""Orchestrator: OptionsSnapshot -> Levels.

Single source of truth for gamma and delta: we RECOMPUTE per-contract greeks
from IV at the current spot (gex.bs.bs_gamma / bs_delta) using parity-implied
r/q, rather than trusting the vendor's static greeks. Vendor values are kept
only as an optional cross-check. Every assumption used is carried onto the
Levels object so cli.py can log it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from data.parity import attach_parity_rates
from data.schema import OptionsSnapshot
from gex import core
from gex.bs import bs_delta, bs_gamma
from gex.flip import FlipResult, dex_flip_profile, gamma_flip_profile

log = logging.getLogger(__name__)

IV_PARITY_GAP_FLAG_PTS = 2.0
IV_PARITY_GAP_BAND = 0.03
_IV_GAP_WARNED_AT: dict[str, float] = {}


def vendor_iv_put_call_gap(contracts: pd.DataFrame, spot: float,
                           band: float = IV_PARITY_GAP_BAND) -> dict[str, float]:
    """Median (put IV − call IV) in vol points over strikes within ±band of spot, per expiry.

    Only strikes quoting both legs count. An expiry with no such strike is omitted.
    """
    if contracts is None or contracts.empty or not spot:
        return {}
    near = contracts[(contracts["strike"] >= spot * (1 - band)) & (contracts["strike"] <= spot * (1 + band))]
    out: dict[str, float] = {}
    for exp, sub in near.groupby("expiry"):
        piv = sub.pivot_table(index="strike", columns="type", values="iv", aggfunc="first")
        if "C" not in piv or "P" not in piv:
            continue
        both = piv[["C", "P"]].dropna()
        both = both[(both["C"] > 0) & (both["P"] > 0)]
        if both.empty:
            continue
        out[str(exp)] = round(float((both["P"] - both["C"]).median()) * 100.0, 2)
    return out


@dataclass
class Levels:
    spot: float
    call_wall: float
    put_wall: float
    magnet: float
    flip: float | None
    max_pain: float
    total_net_gex: float
    regime: str
    # provenance / assumptions (logged on every output)
    dealer_sign_model: str
    expiry_window: str
    oi_timestamp: object
    oi_stale: bool
    source: str
    expiry_weighting: str = "equal"
    parity_fits: dict = field(default_factory=dict)
    flip_result: FlipResult | None = None
    flags: list[str] = field(default_factory=list)
    per_strike: pd.DataFrame | None = None
    atm_iv: float | None = None
    pcr_oi: float | None = None
    pcr_near: float | None = None
    near_book_expired: bool = False
    # Median vendor IV (put − call) in vol points at the same strike, ±3% of spot, per expiry.
    iv_parity_gap: dict = field(default_factory=dict)
    # DEX map (inventory, not a direction forecast)
    total_net_dex: float = 0.0
    call_delta_wall: float = 0.0
    put_delta_wall: float = 0.0
    dex_flip: float | None = None
    dex_flip_result: FlipResult | None = None
    underlying: str = "NIFTY"


def compute_levels(
    snapshot: OptionsSnapshot,
    contract_size: int | None = None,
    grid_range: float = 0.10,
    grid_step: float = 0.0025,
    oi_stale_hours: float = 30.0,
    expiry_weighting: str = "equal",
    weight_halflife_days: float = 5.0,
) -> Levels:
    if contract_size is None or int(contract_size) <= 0:
        raise ValueError("contract_size is the index lot size. Pass Index.lot_size.")
    snapshot.validate()
    flags: list[str] = []
    spot = snapshot.spot

    # 1. Imply the FORWARD per expiry from put-call parity, and derive gamma's
    # rate inputs from it. The forward is robust (it's the x-intercept where
    # C-P=0); the slope-implied *rate* is NOT (fragile for short-dated options).
    # Gamma's d1 needs only the carry c = ln(F/S)/T, which the robust forward
    # gives -> set r=c, q=0 (the e^{-qT} dividend prefactor ~1 for short-dated
    # index options is negligible). Market-implied, but without the fragile rate.
    contracts, parity_fits = attach_parity_rates(snapshot.contracts, spot)
    flagged_expiries = [str(e) for e, f in parity_fits.items() if f.flagged]
    if flagged_expiries:
        flags.append(f"parity fit failed for expiries: {flagged_expiries}")

    contracts = contracts.copy()
    contracts["r"] = np.nan
    contracts["q"] = 0.0
    for exp, fit in parity_fits.items():
        if fit.flagged or not fit.forward:
            continue
        mask = contracts["expiry"] == exp
        T = contracts.loc[mask, "T"].clip(lower=1e-6)
        contracts.loc[mask, "r"] = np.log(fit.forward / spot) / T  # implied carry

    # Sanity check on the FORWARD (robust, T-independent): a forward sitting far
    # from spot means stale/illiquid prices. Replaces the old slope-rate flag.
    bad_fwd = [
        str(exp) for exp, fit in parity_fits.items()
        if not fit.flagged and fit.forward and abs(fit.forward / spot - 1) > 0.03
    ]
    if bad_fwd:
        flags.append(
            f"implied forward >3% from spot for {len(bad_fwd)} expiries "
            "— likely stale/illiquid prices; re-run during market hours"
        )

    # Drop rows whose expiry parity failed (no forward) so we never compute on a
    # bad fit. Fall back gracefully (r=0, forward≈spot) when ALL fits fail — this
    # happens post-close on expiry day (T≤0) or when prices are all stale/zero.
    # A loud flag is added so the user knows not to trade on this.
    usable = contracts[contracts["r"].notna()].copy()
    if usable.empty:
        flags.append(
            "ALL parity fits failed (T≤0 or stale prices) — using r=0/F=spot fallback. "
            "This is expected post-close on expiry day. Reload during market hours for live GEX."
        )
        # Fall back: assign r=0 for all contracts so downstream code can proceed.
        # gamma is computed from IV only (rate barely matters for short-dated options).
        usable = contracts.copy()
        usable["r"] = 0.0
        usable["q"] = 0.0
        if usable.empty:
            raise ValueError(
                "no expiry produced a usable parity forward — cannot compute GEX. "
                "Data is likely entirely empty. Try switching to 'weekly' or 'all' window."
            )

    # Put and call at one strike and expiry share one IV under the parity forward. A large
    # vendor gap means gamma inherits an inconsistent sigma (26-Nov BN Dec: puts +3.7 pts).
    iv_parity_gap = vendor_iv_put_call_gap(usable, spot)
    wide = {e: g for e, g in iv_parity_gap.items() if abs(g) >= IV_PARITY_GAP_FLAG_PTS}
    if wide:
        msg = (f"vendor IV put−call gap ≥{IV_PARITY_GAP_FLAG_PTS:g} vol pts near the money "
               f"(gamma uses vendor IV): {wide}")
        flags.append(msg)
        import time as _time
        if _time.time() - _IV_GAP_WARNED_AT.get(snapshot.underlying, 0.0) > 1800:
            _IV_GAP_WARNED_AT[snapshot.underlying] = _time.time()
            log.warning("%s %s", snapshot.underlying, msg)

    # 2. Back out IV from mid price where the vendor omitted it (flag the count).
    n_missing_iv = int(usable["iv"].isna().sum())
    if n_missing_iv:
        flags.append(f"{n_missing_iv} contracts missing vendor IV (derive from price)")
        usable = _fill_missing_iv(usable, spot)
        still = int(usable["iv"].isna().sum())
        if still:
            flags.append(f"{still} contracts still lack IV after inversion — excluded")
            usable = usable[usable["iv"].notna()].copy()

    # 3. Recompute gamma and delta at current spot from IV (single source of truth).
    usable["gamma"] = bs_gamma(
        spot,
        usable["strike"].to_numpy(float),
        usable["T"].to_numpy(float),
        usable["iv"].to_numpy(float),
        usable["r"].to_numpy(float),
        usable["q"].to_numpy(float),
    )
    usable["delta"] = bs_delta(
        spot,
        usable["strike"].to_numpy(float),
        usable["T"].to_numpy(float),
        usable["iv"].to_numpy(float),
        usable["r"].to_numpy(float),
        usable["q"].to_numpy(float),
        option_type=usable["type"].to_numpy(),
    )

    # 3b. Expiry weight per contract (near-dated gamma weighted up). Explicit +
    # logged. Single-expiry chains get a uniform weight -> no effect on levels.
    from gex.weighting import expiry_weights

    days = usable["T"].to_numpy(float) * 365.25
    usable["weight"] = expiry_weights(
        days, scheme=expiry_weighting, halflife_days=weight_halflife_days
    )
    if expiry_weighting != "equal":
        flags.append(
            f"expiry weighting = {expiry_weighting}"
            + (f" (half-life {weight_halflife_days:g}d)" if expiry_weighting == "exp" else "")
            + " — near-dated walls weighted up"
        )

    # 4. Per-strike GEX + DEX, walls, magnet, regime.
    per_gex = core.per_strike_gex(
        usable[["strike", "type", "gamma", "oi", "weight"]],
        spot=spot,
        contract_size=contract_size,
        dealer_sign_model=snapshot.dealer_sign_model,
    )
    per_dex = core.per_strike_dex(
        usable[["strike", "type", "delta", "oi", "weight"]],
        spot=spot,
        contract_size=contract_size,
        dealer_sign_model=snapshot.dealer_sign_model,
    )
    per_strike = core.merge_gex_dex(per_gex, per_dex)

    # 5. Gamma / DEX flips as zero-crossing profiles (recompute γ / δ over the grid).
    flip_cols = usable[["strike", "type", "oi", "iv", "T", "r", "q", "weight"]]
    flip_res = gamma_flip_profile(
        flip_cols,
        spot=spot,
        contract_size=contract_size,
        grid_range=grid_range,
        grid_step=grid_step,
        dealer_sign_model=snapshot.dealer_sign_model,
    )
    if flip_res.flagged:
        flags.append(f"flip: {flip_res.note}")
    dex_flip_res = dex_flip_profile(
        flip_cols,
        spot=spot,
        contract_size=contract_size,
        grid_range=grid_range,
        grid_step=grid_step,
        dealer_sign_model=snapshot.dealer_sign_model,
    )
    if dex_flip_res.flagged:
        flags.append(f"dex_flip: {dex_flip_res.note}")

    # 6. Max pain (over OI only).
    from gex.maxpain import max_pain

    mp = max_pain(usable[["strike", "type", "oi"]], contract_size=contract_size)

    # 7. OI staleness.
    oi_stale = snapshot.oi_is_stale(oi_stale_hours)
    if oi_stale:
        flags.append(
            f"OI is {snapshot.oi_age_hours():.1f}h old (> {oi_stale_hours}h threshold) — stale"
        )

    # 8. Compute authentic ATM IV and PCR from contract set
    calc_atm_iv = None
    calc_pcr_oi = None
    calc_pcr_near = None
    try:
        c_df = snapshot.contracts
        if c_df is not None and not c_df.empty:
            c_oi = float(c_df[c_df["type"] == "C"]["oi"].sum())
            p_oi = float(c_df[c_df["type"] == "P"]["oi"].sum())
            if c_oi > 0:
                calc_pcr_oi = round(p_oi / c_oi, 4)

            # Near-spot PCR (nearest expiry, 21 closest strikes) — what traders
            # actually watch. Full-chain PCR is dominated by far-OTM call junk.
            near_exp = c_df["expiry"].min()
            near_df = c_df[c_df["expiry"] == near_exp].copy()
            near_strikes = sorted(near_df["strike"].unique(), key=lambda k: abs(float(k) - spot))[:21]
            band = near_df[near_df["strike"].isin(near_strikes)]
            band_c = float(band[band["type"] == "C"]["oi"].sum())
            band_p = float(band[band["type"] == "P"]["oi"].sum())
            if band_c > 0:
                calc_pcr_near = round(band_p / band_c, 4)

            # The book gamma used `usable`, which already holds IVs backed out of
            # the mid when the vendor omitted them. snapshot.contracts is still
            # the pre-fill column, so reading it reports no ATM IV while the
            # walls are named. Do not substitute a default vol.
            iv_frame = usable
            c_valid = iv_frame.dropna(subset=["iv"])
            c_valid = c_valid[c_valid["iv"] > 0.01]
            if not c_valid.empty:
                near_exp_iv = c_valid["expiry"].min()
                near_iv_df = c_valid[c_valid["expiry"] == near_exp_iv].copy()
                near_iv_df["_dist"] = (near_iv_df["strike"] - spot).abs()
                atm_rows = near_iv_df.nsmallest(4, "_dist")
                iv_s = atm_rows["iv"].dropna()
                if not iv_s.empty:
                    calc_atm_iv = round(float(iv_s.mean()), 4)
    except Exception:
        pass

    sign_model = snapshot.dealer_sign_model
    from config import strike_step_for
    named = core.live_walls(per_gex, spot, strike_step_for(snapshot.underlying))
    if named["near_book_expired"]:
        flags.append(
            "near book expired — gamma near spot is gone, so no wall is named"
        )
    call_d_wall = core.call_delta_wall(per_dex) if not per_dex.empty else 0.0
    put_d_wall = core.put_delta_wall(per_dex) if not per_dex.empty else 0.0
    return Levels(
        spot=spot,
        call_wall=float(named["call_wall"] or 0.0),
        put_wall=float(named["put_wall"] or 0.0),
        magnet=float(named["magnet"] or 0.0),
        flip=flip_res.flip,
        max_pain=mp,
        total_net_gex=core.writer_imbalance_net(per_gex, sign_model),
        regime=core.regime(per_gex, sign_model),
        dealer_sign_model=snapshot.dealer_sign_model,
        expiry_window=snapshot.expiry_window,
        oi_timestamp=snapshot.oi_timestamp,
        oi_stale=oi_stale,
        source=snapshot.source,
        expiry_weighting=expiry_weighting,
        parity_fits=parity_fits,
        flip_result=flip_res,
        flags=flags,
        per_strike=per_strike,
        atm_iv=calc_atm_iv,
        pcr_oi=calc_pcr_oi,
        pcr_near=calc_pcr_near,
        near_book_expired=bool(named["near_book_expired"]),
        iv_parity_gap=iv_parity_gap,
        total_net_dex=core.total_net_dex(per_dex) if not per_dex.empty else 0.0,
        call_delta_wall=float(call_d_wall or 0.0),
        put_delta_wall=float(put_d_wall or 0.0),
        dex_flip=dex_flip_res.flip,
        dex_flip_result=dex_flip_res,
        underlying=str(getattr(snapshot, "underlying", None) or "NIFTY"),
    )


def ensure_dex(
    levels: Levels,
    contracts: pd.DataFrame | None,
    contract_size: int | None,
) -> Levels:
    """Backfill DEX / DEX-flip on a Levels object pickled before those shipped.

    Live ``compute_levels`` already fills these. Off-session / mirrored snaps
    often still carry a pre-DEX ``Levels`` with ``total_net_dex=0`` and no
    ``net_dex`` column — the cockpit then shows ``DEX 0``. Pre-DEX-flip snaps
    may already have walls but no ``dex_flip_result``. Recompute δ from IV
    (r/q from columns when present, else 0) and attach without touching GEX.
    """
    existing = float(getattr(levels, "total_net_dex", 0.0) or 0.0)
    ps = getattr(levels, "per_strike", None)
    has_col = ps is not None and hasattr(ps, "columns") and "net_dex" in ps.columns
    need_dex = not (abs(existing) > 0 and has_col)
    need_flip = getattr(levels, "dex_flip_result", None) is None
    if not need_dex and not need_flip:
        return levels
    if contract_size is None or int(contract_size) <= 0:
        return levels
    if contracts is None or getattr(contracts, "empty", True):
        return levels

    need = {"strike", "type", "oi", "iv", "T"}
    if need - set(contracts.columns):
        return levels

    usable = contracts.copy()
    usable = usable[usable["iv"].notna() & (usable["iv"].astype(float) > 0)]
    usable = usable[usable["T"].notna() & (usable["T"].astype(float) > 0)]
    if usable.empty:
        return levels
    if "r" not in usable.columns:
        usable["r"] = 0.0
    else:
        usable["r"] = usable["r"].fillna(0.0)
    if "q" not in usable.columns:
        usable["q"] = 0.0
    else:
        usable["q"] = usable["q"].fillna(0.0)
    if "weight" not in usable.columns:
        usable["weight"] = 1.0

    spot = float(levels.spot)
    sign = getattr(levels, "dealer_sign_model", None) or core.SIGN_MODEL
    flags = list(getattr(levels, "flags", None) or [])

    if need_dex:
        usable["delta"] = bs_delta(
            spot,
            usable["strike"].to_numpy(float),
            usable["T"].to_numpy(float),
            usable["iv"].to_numpy(float),
            usable["r"].to_numpy(float),
            usable["q"].to_numpy(float),
            option_type=usable["type"].to_numpy(),
        )
        try:
            per_dex = core.per_strike_dex(
                usable[["strike", "type", "delta", "oi", "weight"]],
                spot=spot,
                contract_size=int(contract_size),
                dealer_sign_model=sign,
            )
        except ValueError:
            return levels
        if per_dex.empty:
            return levels

        if ps is None or not hasattr(ps, "columns"):
            levels.per_strike = per_dex
        elif "net_dex" not in ps.columns:
            levels.per_strike = core.merge_gex_dex(ps, per_dex)
        else:
            # Column present but aggregate was zero — refresh from recompute
            levels.per_strike = core.merge_gex_dex(
                ps.drop(columns=["call_dex", "put_dex", "net_dex"], errors="ignore"),
                per_dex,
            )

        levels.total_net_dex = core.total_net_dex(per_dex)
        levels.call_delta_wall = float(core.call_delta_wall(per_dex))
        levels.put_delta_wall = float(core.put_delta_wall(per_dex))
        note = "DEX backfilled on serve (pre-DEX snapshot)"
        if note not in flags:
            flags.append(note)

    if need_flip:
        try:
            dex_flip_res = dex_flip_profile(
                usable[["strike", "type", "oi", "iv", "T", "r", "q", "weight"]],
                spot=spot,
                contract_size=int(contract_size),
                dealer_sign_model=sign,
            )
            levels.dex_flip = dex_flip_res.flip
            levels.dex_flip_result = dex_flip_res
            if dex_flip_res.flagged:
                note_flip = f"dex_flip: {dex_flip_res.note}"
                if note_flip not in flags:
                    flags.append(note_flip)
            note_flip_bf = "DEX flip backfilled on serve"
            if note_flip_bf not in flags:
                flags.append(note_flip_bf)
        except Exception:
            pass

    levels.flags = flags
    return levels


def _fill_missing_iv(contracts: pd.DataFrame, spot: float) -> pd.DataFrame:
    """Back out IV from mid price for rows where iv is NaN (calls and puts).

    Uses put-call parity's r/q. For puts we convert to the synthetic call price
    via parity (C = P + DF*(F - K)) and invert that, since bs invert is on calls.
    """
    from gex.bs import implied_vol_call_vec

    df = contracts.copy()
    mask = df["iv"].isna() & df["mid"].notna()
    if not mask.any():
        return df

    # Extract arrays for the missing subset
    r = df.loc[mask, "r"].to_numpy(dtype=float)
    q = df.loc[mask, "q"].to_numpy(dtype=float)
    T = df.loc[mask, "T"].to_numpy(dtype=float)
    K = df.loc[mask, "strike"].to_numpy(dtype=float)
    mid = df.loc[mask, "mid"].to_numpy(dtype=float)
    is_call = (df.loc[mask, "type"].str.upper() == "C").to_numpy()

    DF = np.exp(-r * T)
    F = spot * np.exp((r - q) * T)

    # Convert put mid prices to synthetic call prices using put-call parity
    call_prices = np.where(is_call, mid, mid + DF * (F - K))

    # Compute vectorized IV
    iv_arr = implied_vol_call_vec(call_prices, np.full_like(K, spot), K, T, r, q)
    df.loc[mask, "iv"] = iv_arr

    return df

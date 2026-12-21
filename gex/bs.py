"""Vectorised Black-Scholes gamma/delta and implied-vol inversion.

Gamma and delta are recomputed here for the exposure maps (gex-math skill:
never reuse a vendor's static greek across hypothetical spots). All functions
are pure and operate elementwise on numpy arrays.

BS with continuous dividend yield q:

    d1    = [ln(S/K) + (r - q + sigma^2 / 2) * T] / (sigma * sqrt(T))
    gamma = e^(-q*T) * N'(d1) / (S * sigma * sqrt(T))
    call δ = e^(-q*T) * N(d1)
    put  δ = call δ - e^(-q*T)

gamma is identical for calls and puts at the same (S, K, T, sigma, r, q).
"""

from __future__ import annotations

import numpy as np
from scipy.stats import norm


def _bs_d1(S, K, T, sigma, r=0.0, q=0.0):
    """Shared d1 / validity mask for gamma and delta. Degenerate -> invalid."""
    S = np.asarray(S, dtype=float)
    K = np.asarray(K, dtype=float)
    T = np.asarray(T, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    r = np.asarray(r, dtype=float)
    q = np.asarray(q, dtype=float)

    valid = (T > 0) & (sigma > 0) & (S > 0) & (K > 0)
    Ts = np.where(valid, T, 1.0)
    sig = np.where(valid, sigma, 1.0)
    Ss = np.where(valid, S, 1.0)
    Ks = np.where(valid, K, 1.0)
    sqrtT = np.sqrt(Ts)
    d1 = (np.log(Ss / Ks) + (r - q + 0.5 * sig**2) * Ts) / (sig * sqrtT)
    return d1, Ts, Ss, sig, q, valid


def bs_gamma(S, K, T, sigma, r=0.0, q=0.0):
    """Per-1-share Black-Scholes gamma. Inputs broadcast as numpy arrays.

    Degenerate inputs (T<=0, sigma<=0, S<=0, K<=0) yield gamma 0 rather than
    nan/inf — an expired or zero-vol contract contributes no hedging gamma.
    """
    d1, Ts, Ss, sig, q_arr, valid = _bs_d1(S, K, T, sigma, r, q)
    gamma = np.exp(-q_arr * Ts) * norm.pdf(d1) / (Ss * sig * np.sqrt(Ts))
    return np.where(valid, gamma, 0.0)


def bs_delta(S, K, T, sigma, r=0.0, q=0.0, option_type="C"):
    """Per-1-share Black-Scholes delta. ``option_type`` is 'C' or 'P' (broadcastable).

    Degenerate inputs yield delta 0 — same fail-soft rule as ``bs_gamma``.
    """
    d1, Ts, _, _, q_arr, valid = _bs_d1(S, K, T, sigma, r, q)
    disc_q = np.exp(-q_arr * Ts)
    call_delta = disc_q * norm.cdf(d1)
    put_delta = call_delta - disc_q

    typ = np.asarray(option_type)
    if typ.dtype.kind in ("U", "S", "O"):
        is_call = np.char.upper(np.asarray(typ, dtype=str)) == "C"
    else:
        is_call = np.asarray(typ) == "C"
    # Scalar option_type broadcasts cleanly via where.
    delta = np.where(is_call, call_delta, put_delta)
    return np.where(valid, delta, 0.0)


def bs_vanna(S, K, T, sigma, r=0.0, q=0.0):
    """Per-1-share Black-Scholes Vanna: d(delta)/d(sigma) = -e^(-q*T) * N'(d1) * d2 / sigma.

    Identical for calls and puts. Degenerate inputs (T<=0, sigma<=0, S<=0, K<=0)
    yield 0.0 (matching bs_gamma / bs_delta fail-soft semantics).
    """
    d1, Ts, _, sig, q_arr, valid = _bs_d1(S, K, T, sigma, r, q)
    sqrtT = np.sqrt(Ts)
    d2 = d1 - sig * sqrtT
    vanna = -np.exp(-q_arr * Ts) * norm.pdf(d1) * (d2 / sig)
    return np.where(valid, vanna, 0.0)


def bs_charm(S, K, T, sigma, r=0.0, q=0.0, option_type="C"):
    """Per-1-share Black-Scholes Charm (delta change as calendar time passes, T -> T - dt).

    Defined as ``charm = -d(delta)/dT`` (per year). When ``r = q = 0``, simplifies to
    ``+N'(d1) * d2 / (2 * T)`` (identical for calls and puts):
      * OTM call (d2 < 0) loses delta as time passes -> negative charm.
      * ITM call (d2 > 0) gains delta toward 1.0 -> positive charm.
      * OTM put  (d2 > 0) moves from negative toward 0.0 -> positive charm.

    NOTE: This is pure option sensitivity. Always apply sign convention explicitly at the
    portfolio/exposure aggregation layer (``short_call_short_put``).
    """
    d1, Ts, _, sig, q_arr, valid = _bs_d1(S, K, T, sigma, r, q)
    r_arr = np.asarray(r, dtype=float)
    sqrtT = np.sqrt(Ts)
    d2 = d1 - sig * sqrtT
    disc_q = np.exp(-q_arr * Ts)
    common = -disc_q * norm.pdf(d1) * (2.0 * (r_arr - q_arr) * Ts - d2 * sig * sqrtT) / (2.0 * Ts * sig * sqrtT)
    call_charm = q_arr * disc_q * norm.cdf(d1) + common
    put_charm = -q_arr * disc_q * norm.cdf(-d1) + common

    typ = np.asarray(option_type)
    if typ.dtype.kind in ("U", "S", "O"):
        is_call = np.char.upper(np.asarray(typ, dtype=str)) == "C"
    else:
        is_call = np.asarray(typ) == "C"
    charm = np.where(is_call, call_charm, put_charm)
    return np.where(valid, charm, 0.0)


def bs_call_price(S, K, T, sigma, r=0.0, q=0.0):
    """Black-Scholes call price (used to back out IV when a vendor omits it)."""
    S = np.asarray(S, dtype=float)
    K = np.asarray(K, dtype=float)
    T = np.asarray(T, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    sqrtT = np.sqrt(np.where(T > 0, T, 1.0))
    d1 = (np.log(S / K) + (r - q + 0.5 * sigma**2) * T) / (sigma * sqrtT)
    d2 = d1 - sigma * sqrtT
    return S * np.exp(-q * T) * norm.cdf(d1) - K * np.exp(-r * T) * norm.cdf(d2)


def implied_vol_call(price, S, K, T, r=0.0, q=0.0, lo=1e-4, hi=5.0, tol=1e-6, iters=100):
    """Back out IV for a single call via bisection. Returns nan if no bracket.

    Used only as a fallback when the vendor does not populate implied_volatility.
    Scalar inputs (one contract at a time) — keep it dumb and inspectable.
    """
    if not (price > 0 and S > 0 and K > 0 and T > 0):
        return float("nan")
    f = lambda s: float(bs_call_price(S, K, T, s, r, q)) - price
    flo, fhi = f(lo), f(hi)
    if flo * fhi > 0:
        return float("nan")  # price outside model range -> FLAG upstream
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        fmid = f(mid)
        if abs(fmid) < tol:
            return mid
        if flo * fmid < 0:
            hi, fhi = mid, fmid
        else:
            lo, flo = mid, fmid
    return 0.5 * (lo + hi)


def implied_vol_call_vec(price, S, K, T, r=0.0, q=0.0, lo=1e-4, hi=5.0, tol=1e-6, iters=50):
    """Vectorised IV bisection for an array of calls. Returns nan where no bracket exists."""
    price = np.asarray(price, dtype=float)
    S = np.asarray(S, dtype=float)
    K = np.asarray(K, dtype=float)
    T = np.asarray(T, dtype=float)
    r = np.asarray(r, dtype=float)
    q = np.asarray(q, dtype=float)

    # Initial valid mask
    valid = (price > 0) & (S > 0) & (K > 0) & (T > 0)

    # Initialize bounds
    lo_arr = np.full_like(price, lo)
    hi_arr = np.full_like(price, hi)

    # Check brackets
    flo = bs_call_price(S, K, T, lo_arr, r, q) - price
    fhi = bs_call_price(S, K, T, hi_arr, r, q) - price
    
    valid &= (flo * fhi <= 0)
    
    mid_arr = np.where(valid, 0.5 * (lo_arr + hi_arr), np.nan)
    
    for _ in range(iters):
        if not np.any(valid):
            break
            
        fmid = bs_call_price(S, K, T, mid_arr, r, q) - price
        
        # If flo * fmid < 0, roots are in lower half -> hi_arr = mid_arr
        mask = (flo * fmid < 0) & valid
        hi_arr = np.where(mask, mid_arr, hi_arr)
        fhi = np.where(mask, fmid, fhi)
        
        # Else roots are in upper half -> lo_arr = mid_arr
        mask_upper = (~mask) & valid
        lo_arr = np.where(mask_upper, mid_arr, lo_arr)
        flo = np.where(mask_upper, fmid, flo)
        
        mid_arr = np.where(valid, 0.5 * (lo_arr + hi_arr), mid_arr)
        
        # Check tolerance (early exit not strictly necessary but good if fully converged)
        valid &= (np.abs(fmid) >= tol)

    return np.where((price > 0) & (S > 0) & (K > 0) & (T > 0) & (flo * fhi <= 0), mid_arr, np.nan)

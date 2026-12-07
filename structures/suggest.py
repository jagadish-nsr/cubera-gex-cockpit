"""Map absolute-GEX concentration and the gamma strikes to an illustrative structure.

The input is the |GEX| bucket (high / low / mid), not the call−put sign. High concentration
has meant calmer forward vol in the sample; low concentration, wider swings. A short strike,
when one is used, sits one step outside the call-gamma or put-gamma concentration. Every
suggestion carries a forced exit and a defined-risk width. The broker shows the actual
credit or debit. The user confirms. No order is sent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class CandidateStructure:
    name: str
    legs: list[tuple] = field(default_factory=list)  # (action, type, strike): ("SELL","P",23700)
    rationale: str = ""
    risk_note: str = ""
    exit_by: str = ""
    expiry_note: str = ""   # set on expiry day (vol context and blast location, never a pin call)
    illustrative: bool = True
    pricing: dict | None = None  # credit / BEs / payoff note when premiums are available


def _round_strike(x: float, step: int = 50) -> int:
    return int(round(x / step) * step)


def suggest_structure(
    levels,
    vol_regime,
    lot_size: int = 65,
    spread_width: int = 100,
    nearest_expiry=None,
    is_expiry_day: bool = False,
    bias_score: float | None = None,
    sentinel_signals: list[Any] | None = None,
    strike_step: int = 50,
    blast: dict | None = None,
) -> CandidateStructure:
    """Return the primary candidate structure (backwards-compatible)."""
    return suggest_structures(
        levels,
        vol_regime,
        lot_size=lot_size,
        spread_width=spread_width,
        nearest_expiry=nearest_expiry,
        is_expiry_day=is_expiry_day,
        bias_score=bias_score,
        sentinel_signals=sentinel_signals,
        strike_step=strike_step,
        blast=blast,
    )[0]


def suggest_structures(
    levels,
    vol_regime,
    lot_size: int = 65,
    spread_width: int = 100,
    nearest_expiry=None,
    is_expiry_day: bool = False,
    bias_score: float | None = None,
    sentinel_signals: list[Any] | None = None,
    strike_step: int = 50,
    blast: dict | None = None,
    near_atm_iv: float | None = None,
    next_atm_iv: float | None = None,
    prefer_term: bool = False,
) -> list[CandidateStructure]:
    """Return 1-2 candidate structures: primary + optional alternate structure.

    When ``prefer_term`` or front IV is rich vs next (near > next by ≥1 vol pt),
    a calendar/diagonal candidate may replace the alternate. Legs may be 4-tuples
    ``(action, type, strike, expiry_tag)`` with expiry_tag in {near, next}.
    """
    from app.blast_risk import blast_risk_adjust

    spot = float(getattr(levels, "spot", 0.0) or 0.0)
    blast_adj = blast_risk_adjust(blast, spot) if (is_expiry_day or blast) else {
        "applies": False, "size_mult": 1.0, "tag": "", "risk_line": "",
        "active": False, "coiling": False, "pin": False, "primary_strike": None,
    }

    candidates = _base_structures(
        levels, vol_regime, lot_size, spread_width, nearest_expiry,
        bias_score=bias_score, strike_step=strike_step,
        blast_primary=blast_adj.get("primary_strike"),
    )
    term_alt = _term_structure_candidate(
        levels,
        vol_regime,
        lot_size=lot_size,
        spread_width=spread_width,
        strike_step=strike_step,
        nearest_expiry=nearest_expiry,
        bias_score=bias_score,
        near_atm_iv=near_atm_iv,
        next_atm_iv=next_atm_iv,
        prefer_term=prefer_term,
    )
    if term_alt is not None and candidates:
        # Keep primary; swap/append term structure as alternate (or sole alt)
        if len(candidates) == 1:
            candidates.append(term_alt)
        else:
            candidates[1] = term_alt
        if prefer_term:
            # Promote calendar/diagonal to primary when explicitly preferred
            candidates = [term_alt] + [c for c in candidates if c is not term_alt][:1]
    if is_expiry_day:
        note = _expiry_note(vol_regime, blast_adj)
        for cs in candidates:
            cs.expiry_note = note
            if blast_adj.get("applies") and blast_adj.get("risk_line"):
                if blast_adj["risk_line"] not in (cs.risk_note or ""):
                    base = cs.risk_note or ""
                    cs.risk_note = f"{base} {blast_adj['risk_line']}".strip() if base and base != "—" else blast_adj["risk_line"]

    # Enrich with OrderFlow Sentinel signals if available
    if sentinel_signals:
        high_conf = [s for s in sentinel_signals if getattr(s, "score", 0) >= 65]
        if high_conf:
            top_sig = high_conf[0]
            sig_name = getattr(top_sig, "type", "")
            score = getattr(top_sig, "score", 0)
            rvol = getattr(top_sig, "rvol_tod", 1.0)
            for cs in candidates:
                if "call" in cs.name.lower() and "BEAR" in sig_name:
                    cs.rationale += f" [⚡ Confirmed by Sentinel: {sig_name} at Resistance (Score: {score}, RVol: {rvol:.1f}×)]"
                elif "put" in cs.name.lower() and "BULL" in sig_name:
                    cs.rationale += f" [⚡ Confirmed by Sentinel: {sig_name} at Support (Score: {score}, RVol: {rvol:.1f}×)]"
                elif "condor" in cs.name.lower() and ("ABSORPTION" in sig_name or "EXHAUSTION" in sig_name):
                    cs.rationale += f" [⚡ Confirmed by Sentinel: {sig_name} inside the range (Score: {score})]"

    return candidates



def _expiry_note(vol_regime, blast_adj: dict | None = None) -> str:
    """Expiry-day reading. Concentration is the vol context. It is not a pin call."""
    adj = blast_adj or {}
    if adj.get("active"):
        return (
            "EXPIRY DAY · GAMMA BLAST ACTIVE: spot is through / at a gamma strike on the book. "
            "That is a location, not a measured hedge. De-size. Do not sell the magnet. "
            "Shorts stay one step beyond the call/put walls."
        )
    if adj.get("coiling"):
        return (
            "EXPIRY DAY · GAMMA BLAST COILING: spot is near a gamma concentration. "
            "Nearness is a map, not a coil that must break. Mild de-size. Do not sell the magnet."
        )
    if vol_regime == "calm":
        return ("EXPIRY DAY: HIGH gamma concentration. In the research sample this bucket had "
                "calmer forward volatility. That is a vol context, not a pin forecast, and a late "
                "break through a gamma strike can still become a GAMMA BLAST. "
                "Do not sell the magnet.")
    if vol_regime == "wild":
        return ("EXPIRY DAY + LOW gamma concentration -> GAMMA-BLAST risk: moves can widen in "
                "the last hour. Buying beyond the concentration is a low-probability lottery "
                "(theta crush is brutal) — tiny size only, if at all.")
    return ("EXPIRY DAY: mixed gamma concentration. The volatility context is unclear, "
            "so there is no read either way. Wait.")


def _beyond(wall: float, step: int, side: int) -> int:
    """One listed strike outside the gamma concentration. side +1 is above, -1 is below."""
    return _round_strike(wall, step) + side * step


def _term_structure_candidate(
    levels,
    vol_regime,
    *,
    lot_size: int,
    spread_width: int,
    strike_step: int,
    nearest_expiry=None,
    bias_score: float | None,
    near_atm_iv: float | None,
    next_atm_iv: float | None,
    prefer_term: bool,
) -> CandidateStructure | None:
    """Calendar / diagonal when front week is rich vs next (near IV > next IV).

    IV args are decimals (0.14) or percent (>1.5). Threshold: ≥1.0 vol point.
    Not a forecast — term map only. Short never on the magnet.
    """
    if near_atm_iv is None or next_atm_iv is None:
        return None
    near = float(near_atm_iv)
    nxt = float(next_atm_iv)
    if near > 1.5:
        near /= 100.0
    if nxt > 1.5:
        nxt /= 100.0
    # Front rich (typical for weeklies): near > next → classic calendar
    edge_pts = (near - nxt) * 100.0
    if edge_pts < 1.0 and not prefer_term:
        return None
    if edge_pts < 0.25 and prefer_term:
        return None

    step = int(strike_step) if int(strike_step) > 0 else 0
    if step <= 0:
        return None  # never invent Nifty-50 step for BN/Sensex
    spot = float(getattr(levels, "spot", 0) or 0)
    if spot <= 0:
        return None
    atm = _round_strike(spot, step)
    magnet = getattr(levels, "magnet", None)
    raw_cw = getattr(levels, "call_wall", None)
    if raw_cw is None or float(raw_cw or 0) <= 0:
        return None  # never invent call_wall = ATM
    cw = _round_strike(float(raw_cw), step)
    exit_by = "manage near-week theta; exit near leg ≥1 day before its expiry" + (
        f" ({nearest_expiry})" if nearest_expiry else ""
    )
    risk_def = f"debit-defined · lot {lot_size}"

    # Mild lean → diagonal (OTM near short); else ATM calendar
    lean_up = bias_score is not None and float(bias_score) > 0.8
    lean_dn = bias_score is not None and float(bias_score) < -0.8
    if vol_regime == "wild" and edge_pts >= 1.5:
        # Reverse-ish: long near gamma when wild + very rich front is rare; skip
        return None

    if lean_up:
        near_k = _nudge_short_off_magnet(atm + step, magnet, step, +1)
        near_k = _nudge_short_off_magnet(near_k, cw, step, +1)
        next_k = atm
        legs = [
            ("SELL", "C", near_k, "near"),
            ("BUY", "C", next_k, "next"),
        ]
        name = "Call diagonal (sell near / buy next)"
        rationale = (
            f"Front ATM IV rich vs next by ~{edge_pts:.1f} vol pts. "
            f"Sell near {near_k:,} CE, buy next {next_k:,} CE. "
            f"Term map only — not a pin forecast. You confirm."
        )
    elif lean_dn:
        near_k = _nudge_short_off_magnet(atm - step, magnet, step, -1)
        legs = [
            ("SELL", "P", near_k, "near"),
            ("BUY", "P", atm, "next"),
        ]
        name = "Put diagonal (sell near / buy next)"
        rationale = (
            f"Front ATM IV rich vs next by ~{edge_pts:.1f} vol pts. "
            f"Sell near {near_k:,} PE, buy next {atm:,} PE. "
            f"Term map only — not a pin forecast. You confirm."
        )
    else:
        legs = [
            ("SELL", "C", atm, "near"),
            ("BUY", "C", atm, "next"),
        ]
        # Nudge short off magnet
        if magnet is not None and _round_strike(float(magnet), step) == atm:
            near_k = atm + step
            legs = [
                ("SELL", "C", near_k, "near"),
                ("BUY", "C", atm, "next"),
            ]
            name = "Call diagonal (magnet-safe)"
            rationale = (
                f"Front rich ~{edge_pts:.1f} vol pts; ATM sits on magnet — "
                f"short near {near_k:,} CE, long next {atm:,} CE."
            )
        else:
            name = "Call calendar (sell near / buy next)"
            rationale = (
                f"Front ATM IV rich vs next by ~{edge_pts:.1f} vol pts "
                f"(near {near * 100:.1f}% / next {nxt * 100:.1f}%). "
                f"Same-strike {atm:,} CE calendar. Term map only. You confirm."
            )

    return CandidateStructure(
        name=name,
        legs=legs,
        rationale=rationale,
        risk_note=f"{risk_def}. Max loss ≈ debit paid (calendar) until assignment risk on short near.",
        exit_by=exit_by,
    )


def _nudge_short_off_magnet(short_k: int, magnet: float | None, step: int, side: int) -> int:
    """If a short would sit on the blast/magnet strike, push it one more step beyond."""
    if magnet is None or step <= 0:
        return short_k
    try:
        mag = _round_strike(float(magnet), step)
    except (TypeError, ValueError):
        return short_k
    if short_k == mag:
        return short_k + side * step
    return short_k


def price_short_strangle(
    oi_strikes,
    call_k: int,
    put_k: int,
    lot_size: int,
) -> dict | None:
    """Net credit, ₹ credit, and expiry break-evens for an illustrative short strangle.

    Uses live call/put LTPs at the wall strikes. None when either premium is missing.
    """
    if not oi_strikes or lot_size <= 0:
        return None
    call_ltp = put_ltp = None
    for row in oi_strikes or []:
        try:
            k = int(float(row.get("strike")))
        except (TypeError, ValueError):
            continue
        if k == int(call_k) and row.get("call_ltp") is not None:
            try:
                call_ltp = float(row["call_ltp"])
            except (TypeError, ValueError):
                pass
        if k == int(put_k) and row.get("put_ltp") is not None:
            try:
                put_ltp = float(row["put_ltp"])
            except (TypeError, ValueError):
                pass
    if call_ltp is None or put_ltp is None or call_ltp < 0 or put_ltp < 0:
        return None
    credit = round(call_ltp + put_ltp, 2)
    return {
        "call_ltp": round(call_ltp, 2),
        "put_ltp": round(put_ltp, 2),
        "credit_pts": credit,
        "credit_inr": round(credit * int(lot_size), 0),
        "breakeven_low": round(float(put_k) - credit, 1),
        "breakeven_high": round(float(call_k) + credit, 1),
        "payoff_note": (
            f"Max credit {credit:g} pts (₹{credit * int(lot_size):,.0f}/lot). "
            f"Break-evens {float(put_k) - credit:,.1f} / {float(call_k) + credit:,.1f}. "
            f"Loss wings beyond those. Paper only."
        ),
    }



def _base_structures(
    levels,
    vol_regime,
    lot_size: int = 65,
    spread_width: int = 100,
    nearest_expiry=None,
    bias_score: float | None = None,
    strike_step: int = 50,
    blast_primary: float | None = None,
) -> list[CandidateStructure]:
    exit_by = "exit at least 1 trading day before expiry" + (
        f" ({nearest_expiry})" if nearest_expiry else ""
    )
    step = int(strike_step) if int(strike_step) > 0 else 0
    if step <= 0:
        return []  # never invent Nifty-50 step
    cw = _round_strike(levels.call_wall, step)
    pw = _round_strike(levels.put_wall, step)
    magnet = getattr(levels, "magnet", None)
    avoid = blast_primary if blast_primary is not None else magnet
    short_call = _nudge_short_off_magnet(_beyond(levels.call_wall, step, +1), avoid, step, +1)
    short_put = _nudge_short_off_magnet(_beyond(levels.put_wall, step, -1), avoid, step, -1)
    # Also never sit on the raw magnet / walls themselves
    short_call = _nudge_short_off_magnet(short_call, magnet, step, +1)
    short_put = _nudge_short_off_magnet(short_put, magnet, step, -1)
    short_call = _nudge_short_off_magnet(short_call, cw, step, +1)
    short_put = _nudge_short_off_magnet(short_put, pw, step, -1)
    spot = levels.spot
    risk_def = f"{spread_width} x {lot_size} = Rs {spread_width * lot_size:,}"

    # --- MID / unclear regime -> wait --------------------------------------
    if vol_regime not in ("calm", "wild"):
        return [
            CandidateStructure(
                name="No trade — wait",
                rationale="Absolute GEX is in the middle bucket. De-size and wait. "
                "The call−put label is not a trade.",
                risk_note="—",
                exit_by=exit_by,
            )
        ]

    # --- CALM (high |GEX|) -> illustrative short strangle at the walls; IC as defined-risk companion --
    if vol_regime == "calm":
        if pw <= spot <= cw:
            # PRD: sell call at call wall, put at put wall. Coincident walls step out one listed strike.
            strangle_cw, strangle_pw = cw, pw
            coincident_note = ""
            if strangle_cw == strangle_pw:
                strangle_cw = cw + step
                strangle_pw = pw - step
                coincident_note = (
                    f" Call and put walls share {cw:,}; stepped each leg one strike outward "
                    f"({strangle_pw:,} put / {strangle_cw:,} call) so the credit band is non-zero."
                )
            strangle_cw = _nudge_short_off_magnet(strangle_cw, avoid, step, +1)
            strangle_pw = _nudge_short_off_magnet(strangle_pw, avoid, step, -1)
            if strangle_cw <= strangle_pw:
                strangle_cw = strangle_pw + step
            priced = None
            try:
                oi = getattr(levels, "oi_strikes", None)
            except Exception:
                oi = None
            # levels may be a plain object; caller can attach oi_strikes on it for pricing
            if oi is None:
                oi = getattr(levels, "_oi_strikes", None)
            priced = price_short_strangle(oi, strangle_cw, strangle_pw, lot_size)
            if priced:
                risk = (
                    f"{priced['payoff_note']} Wings undefined without a hedge. Lot {lot_size}."
                )
            else:
                risk = (
                    f"Illustrative. Max loss on either wing is undefined without a hedge. "
                    f"Break-evens ≈ {strangle_pw:,} − credit and {strangle_cw:,} + credit "
                    f"once premiums price. Lot {lot_size}."
                )
            primary = CandidateStructure(
                name="Short strangle (sell walls)",
                legs=[("SELL", "C", strangle_cw), ("SELL", "P", strangle_pw)],
                rationale=(
                    f"Absolute GEX is in the high-concentration bucket, which has meant "
                    f"calmer forward vol. Illustrative short strangle at the put-gamma strike "
                    f"{strangle_pw:,} and the call-gamma strike {strangle_cw:,}."
                    f"{coincident_note} Paper only — wings are undefined risk. You confirm."
                ),
                risk_note=risk,
                exit_by=exit_by,
                pricing=priced,
            )

            ic_legs = [
                ("SELL", "C", short_call), ("BUY", "C", short_call + spread_width),
                ("SELL", "P", short_put), ("BUY", "P", short_put - spread_width),
            ]
            alt = CandidateStructure(
                name="Iron condor (defined-risk companion)",
                legs=ic_legs,
                rationale=(
                    f"Defined-risk companion to the wall strangle. Shorts sit one step outside "
                    f"the concentrations ({short_put:,} put / {short_call:,} call). You confirm."
                ),
                risk_note=f"Defined risk per side ~ {risk_def} minus the credit collected.",
                exit_by=exit_by,
            )
            return [primary, alt]

        return [
            CandidateStructure(
                name="Wait — no clean range setup",
                rationale=f"High concentration, but spot is outside the gamma strikes "
                f"({pw:,}-{cw:,}). Wait until spot is back between them before selling premium.",
                risk_note="—",
                exit_by=exit_by,
            )
        ]

    # --- WILD (low |GEX|) -> buy convexity. Direction is not a forecast. --
    strangle_legs = [("BUY", "C", cw), ("BUY", "P", pw)]
    primary = CandidateStructure(
        name="Long strangle (buy premium, either way)",
        legs=strangle_legs,
        rationale=f"Absolute GEX is in the low-concentration bucket, which has meant wider "
        f"swings. Direction is not a forecast. Buy the put-gamma strike {pw:,} and the "
        f"call-gamma strike {cw:,}.",
        risk_note="Defined risk = debit paid. Theta bleeds if quiet — small size only.",
        exit_by=exit_by,
    )

    bullish = (bias_score is not None and bias_score > 1.0) or (spot > (pw + cw) / 2.0)
    if bullish:
        alt_legs = [("BUY", "C", pw), ("SELL", "C", short_call)]
        alt_name = "Bull call debit spread (alt: momentum break)"
        alt_rationale = (
            f"Alternative to the strangle. Buy the {pw:,} call and sell {short_call:,}, "
            f"one step above the call-gamma strike. Direction is still not a forecast."
        )
    else:
        alt_legs = [("BUY", "P", cw), ("SELL", "P", short_put)]
        alt_name = "Bear put debit spread (alt: breakdown)"
        alt_rationale = (
            f"Alternative to the strangle. Buy the {cw:,} put and sell {short_put:,}, "
            f"one step below the put-gamma strike. Direction is still not a forecast."
        )

    alt = CandidateStructure(
        name=alt_name,
        legs=alt_legs,
        rationale=alt_rationale,
        risk_note="Defined risk = debit paid.",
        exit_by=exit_by,
    )
    return [primary, alt]

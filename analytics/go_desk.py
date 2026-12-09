"""Decisive GO desk — unify Trade Ideas + Sentinel + structures into FIRE/SCOUT/HOLD.

Phase 0 façade. No auto-execution. GEX is a map, not a dealer-defense forecast.
Every FIRE/SCOUT carries an evidence pack the trader can double-check.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

GoState = Literal["FIRE", "SCOUT", "HOLD"]
GoMode = Literal["directional", "structure", "writer"]
EnterRule = Literal["NOW_CLOSE", "VWAP_RECLAIM", "WALL_HOLD", "OPEN_AUCTION_PLAN"]
SizeTier = Literal["FULL", "HALF", "SCOUT"]

FIRE_MIN = 75
SCOUT_MIN = 65

DIRECTIONAL_WEIGHTS = {
    "sentinel_or_idea": 0.40,
    "trade_idea": 0.25,
    "cvd_vwap": 0.15,
    "breadth": 0.10,
    "target_engine": 0.10,
}

STRUCTURE_WEIGHTS = {
    "abs_gex_fit": 0.45,
    "corridor": 0.20,
    "iv_context": 0.15,
    "sentinel_fit": 0.10,
    "blast_safety": 0.10,
}

WRITER_WEIGHTS = {
    "abs_gex_calm": 0.35,
    "iv_rv": 0.25,
    "distance_beyond_walls": 0.15,
    "catalyst_clear": 0.15,
    "tape_ok": 0.10,
}

STRATEGY_TYPES = (
    "NAKED_LONG",
    "NAKED_SHORT",
    "VERTICAL",
    "IRON_CONDOR",
    "STRADDLE",
    "STRANGLE",
    "CALENDAR",
    "DIAGONAL",
    "CUSTOM",
)


@dataclass
class EvidenceItem:
    factor: str
    label: str
    value: Any
    threshold: str
    pass_: bool
    weight: float
    source_ref: str
    note: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["pass"] = d.pop("pass_")
        return d


@dataclass
class GoLeg:
    action: str  # BUY | SELL
    opt_type: str  # CE | PE
    strike: float
    expiry: str = ""
    delta_target: float | None = None
    ltp: float | None = None
    bid: float | None = None
    ask: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class GoDecision:
    id: str
    state: GoState
    mode: GoMode
    symbol: str
    score: float
    score_weights: dict[str, float]
    strategy_key: str
    thesis: str
    evidence: list[EvidenceItem] = field(default_factory=list)
    soft_flags: list[str] = field(default_factory=list)
    hard_blocks: list[str] = field(default_factory=list)
    invalidation: dict = field(default_factory=dict)
    enter_rule: EnterRule = "NOW_CLOSE"
    size_tier: SizeTier = "FULL"
    contracts: list[GoLeg] = field(default_factory=list)
    risk: dict = field(default_factory=dict)
    targets: dict = field(default_factory=dict)
    context: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    deep_links: dict = field(default_factory=dict)
    expires_at: str = ""
    emitted_at: str = ""
    strategy_type: str = "CUSTOM"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "mode": self.mode,
            "symbol": self.symbol,
            "score": round(float(self.score), 1),
            "score_weights": dict(self.score_weights),
            "strategy_key": self.strategy_key,
            "thesis": self.thesis,
            "evidence": [e.to_dict() for e in self.evidence],
            "soft_flags": list(self.soft_flags),
            "hard_blocks": list(self.hard_blocks),
            "invalidation": dict(self.invalidation),
            "enter_rule": self.enter_rule,
            "size_tier": self.size_tier,
            "contracts": [c.to_dict() for c in self.contracts],
            "risk": dict(self.risk),
            "targets": dict(self.targets),
            "context": dict(self.context),
            "sources": dict(self.sources),
            "deep_links": dict(self.deep_links),
            "expires_at": self.expires_at,
            "emitted_at": self.emitted_at,
            "strategy_type": self.strategy_type,
        }


def _ist_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=5, minutes=30)))


def _iso(dt: datetime | None = None) -> str:
    return (dt or _ist_now()).isoformat(timespec="seconds")


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(x)))


def _ev(
    factor: str,
    label: str,
    value: Any,
    threshold: str,
    passed: bool,
    weight: float,
    source_ref: str,
    note: str = "",
) -> EvidenceItem:
    return EvidenceItem(
        factor=factor,
        label=label,
        value=value,
        threshold=threshold,
        pass_=bool(passed),
        weight=float(weight),
        source_ref=source_ref,
        note=note,
    )


def _evidence_pass(item: Any) -> bool:
    if isinstance(item, EvidenceItem):
        return bool(item.pass_)
    if isinstance(item, dict):
        return bool(item.get("pass", item.get("pass_", False)))
    return bool(getattr(item, "pass_", getattr(item, "pass", False)))


def _evidence_factor(item: Any) -> str:
    if isinstance(item, EvidenceItem):
        return str(item.factor or "")
    if isinstance(item, dict):
        return str(item.get("factor") or "")
    return str(getattr(item, "factor", "") or "")


def _evidence_weight(item: Any) -> float:
    if isinstance(item, EvidenceItem):
        return float(item.weight or 0.0)
    if isinstance(item, dict):
        return float(item.get("weight") or 0.0)
    return float(getattr(item, "weight", 0.0) or 0.0)


def evidence_pack_complete(evidence: list[Any] | None, *, strategy_key: str = "") -> bool:
    """True when weighted evidence that matters for FIRE is actually green.

    Empty pack = incomplete. Primary setup must pass. VANNA-CHARM also needs
    CVD/VWAP alignment (11 Nov: VANNA flooded FIRE with tape factors red).
    """
    if not evidence:
        return False
    by_factor = {_evidence_factor(e): e for e in evidence}
    primary = by_factor.get("sentinel_or_idea") or by_factor.get("trade_idea")
    if primary is not None and not _evidence_pass(primary):
        return False
    weighted = [e for e in evidence if _evidence_weight(e) > 0]
    if weighted:
        passed = sum(_evidence_weight(e) for e in weighted if _evidence_pass(e))
        total = sum(_evidence_weight(e) for e in weighted)
        if total > 0 and (passed / total) < 0.50:
            return False
    sk = (strategy_key or "").upper().replace(" ", "_")
    if "VANNA" in sk:
        tape = by_factor.get("cvd_vwap")
        if tape is not None and not _evidence_pass(tape):
            return False
    return True


def decisive_gate(
    *,
    state: GoState,
    contracts: list[GoLeg],
    risk: dict,
    evidence: list[EvidenceItem],
    context: dict,
    hard_blocks: list[str],
    strategy_key: str = "",
) -> list[str]:
    """Return hard blocks that strip FIRE. SCOUT/HOLD may keep incomplete packs."""
    blocks = list(hard_blocks)
    if state != "FIRE":
        return blocks
    if not contracts:
        blocks.append("missing_contracts")
    else:
        # FIRE needs a live premium on every leg — never invent T1/SL from a blank LTP.
        unpaid = []
        for c in contracts:
            try:
                ltp = float(getattr(c, "ltp", None) if not isinstance(c, dict) else c.get("ltp"))
            except (TypeError, ValueError):
                ltp = 0.0
            if ltp is None or ltp <= 0:
                unpaid.append(c)
        if unpaid:
            blocks.append("missing_premium")
    max_loss = risk.get("max_loss_inr")
    if max_loss is None or float(max_loss) <= 0:
        # Writers may use margin_est; allow if margin present
        if risk.get("margin_est_inr") is None and risk.get("credit_or_debit") is None:
            blocks.append("missing_risk")
    if not evidence:
        blocks.append("missing_evidence")
    elif not evidence_pack_complete(evidence, strategy_key=strategy_key):
        blocks.append("incomplete_evidence")
    if not context.get("oi_ts") and context.get("oi_stale") is True:
        blocks.append("stale_oi")
    if not context.get("lot_size"):
        blocks.append("missing_lot_size")
    sk = (strategy_key or "").upper().replace(" ", "_")
    if "VANNA" in sk:
        # Charm map without tape confluence is SCOUT material, not FIRE.
        by_factor = {_evidence_factor(e): e for e in (evidence or [])}
        tape = by_factor.get("cvd_vwap")
        if tape is not None and not _evidence_pass(tape):
            blocks.append("vanna_without_tape_confluence")
    return blocks


def edge_keeps_scout(idea: Any) -> bool:
    """A published ~1% touch with negative expected value stays SCOUT.

    Missing touch or EV is not this gate. A zero default must not demote a
    pack that never priced the touch.
    """
    if idea is None:
        return False
    raw_p = getattr(idea, "p_touch_target_1", None)
    raw_ev = getattr(idea, "net_ev_pts", None)
    if raw_p is None or raw_ev is None:
        return False
    try:
        return float(raw_p) <= 0.05 and float(raw_ev) < 0
    except (TypeError, ValueError):
        return False


def state_from_score(score: float, hard_blocks: list[str]) -> GoState:
    if hard_blocks:
        return "HOLD"
    if score >= FIRE_MIN:
        return "FIRE"
    if score >= SCOUT_MIN:
        return "SCOUT"
    return "HOLD"


def apply_book_conflict_cap(
    *,
    levels: Any,
    state: GoState,
    size: SizeTier,
    soft: list[str],
    thesis: str,
) -> tuple[GoState, SizeTier, str]:
    """Book/flip or GEX↔DEX conflict means no new risk at full size (CLAUDE.md).

    Always records the soft flag so the trader sees the conflict. Only FIRE is
    capped: a conflicted book may still be SCOUT (small, human-confirmed) but never
    FIRE, and a non-HOLD size drops to SCOUT. This is a de-size, not a direction
    call, and it never promotes a state.
    """
    from regime.classify import conflict_flags

    book_conflict, dex_conflict = conflict_flags(levels)
    if not (book_conflict or dex_conflict):
        return state, size, thesis
    reasons: list[str] = []
    if book_conflict:
        if "book_flip_conflict" not in soft:
            soft.append("book_flip_conflict")
        reasons.append("book/flip conflict")
    if dex_conflict:
        if "gex_dex_conflict" not in soft:
            soft.append("gex_dex_conflict")
        reasons.append("GEX/DEX conflict")
    if state == "HOLD":
        return state, size, thesis
    new_size: SizeTier = "SCOUT"
    if state == "FIRE":
        thesis = f"SCOUT — {' + '.join(reasons)}, de-size and wait for confirmation. " + thesis
        return "SCOUT", new_size, thesis
    return state, new_size, thesis


def apply_spot_gap_cap(
    *,
    spot_gap: dict | None,
    state: GoState,
    size: SizeTier,
    soft: list[str],
    thesis: str,
) -> tuple[GoState, SizeTier, str]:
    """Quote and chain disagree (or chain spot is missing): the wall/flip distances are
    measured from the wrong spot, so no FIRE.

    Same shape as ``apply_book_conflict_cap``: the soft flag is always recorded, only
    FIRE is capped to SCOUT, a non-HOLD size drops to SCOUT, HOLD stays HOLD and nothing
    is ever promoted. ``spot_gap`` None means the caller did not check, so no change.
    """
    import config

    if not spot_gap or spot_gap.get("ok", True):
        return state, size, thesis
    flag = "chain_spot_missing" if spot_gap.get("status") == "chain_missing" else "quote_chain_gap"
    if flag not in soft:
        soft.append(flag)
    if state == "HOLD":
        return state, size, thesis
    new_size: SizeTier = "SCOUT"
    if state == "FIRE":
        thesis = f"SCOUT — {config.spot_gap_note(spot_gap)}, wait for the chain to catch up. " + thesis
        return "SCOUT", new_size, thesis
    return state, new_size, thesis


def apply_playbook_health_cap(
    *,
    health: dict | None,
    mode: str,
    strategy_key: str,
    state: GoState,
    size: SizeTier,
    soft: list[str],
    thesis: str,
) -> tuple[GoState, SizeTier, str]:
    """A playbook with enough closed trades and a losing record is de-sized, visibly.

    ``health`` is ``go_efficiency.playbook_health()``: ``mode|strategy_key`` to a verdict.
    Only ``suspend`` acts, and only as the other caps do: FIRE becomes SCOUT, a non-HOLD size
    drops to SCOUT, HOLD stays HOLD, nothing is promoted. It never refuses (a human can still
    confirm a SCOUT) and it is a de-size on the record, not a forecast. None or an unknown
    playbook means no history, so no change.
    """
    if not health:
        return state, size, thesis
    row = health.get(f"{mode}|{strategy_key}")
    if not row or row.get("verdict") != "suspend":
        return state, size, thesis
    if "playbook_underperforming" not in soft:
        soft.append("playbook_underperforming")
    if state == "HOLD":
        return state, size, thesis
    new_size: SizeTier = "SCOUT"
    if state == "FIRE":
        note = (
            f"{strategy_key} is {row['wins']}/{row['n']} winners, net "
            f"₹{row['net_pnl_inr']:,.0f} over the last {int(row.get('window_days') or 0)} days (live-priced exits), "
            "de-size and wait for confirmation"
        )
        return "SCOUT", new_size, f"SCOUT — {note}. " + thesis
    return state, new_size, thesis


def _inside_corridor(spot: float, put_wall: float, call_wall: float, step: float) -> bool:
    if put_wall <= 0 or call_wall <= 0 or step <= 0:
        return False
    lo, hi = min(put_wall, call_wall), max(put_wall, call_wall)
    if hi - lo < step:
        return False  # shared / collapsed gamma strike — not a usable corridor
    return (lo + step) < spot < (hi - step)


def _shared_gamma_strike(put_wall: float, call_wall: float, step: float) -> bool:
    """True when call and put gamma peak at the same (or one-step) strike.

    Authentic on some sessions (e.g. BN 12-Nov both at 60500). Not an invented
    corridor — surface it so writer/corridor plays do not treat width 0 as calm.
    """
    if put_wall <= 0 or call_wall <= 0 or step <= 0:
        return False
    return abs(float(call_wall) - float(put_wall)) < float(step)


def delta_otm_steps(delta_pref: float) -> int:
    """Listed steps OTM from the Ideas latch / ATM for the delta chip.

    0.50 → 0 (ATM/latch). 0.35 → 1 step. 0.25 → 2 steps.
    Soft preference — not a live δ solve from the smile.
    """
    try:
        d = float(delta_pref)
    except (TypeError, ValueError):
        return 0
    if d <= 0.30:
        return 2
    if d <= 0.40:
        return 1
    return 0


def nudge_strike_for_delta(
    strike: float,
    *,
    side: str,
    strike_step: float,
    delta_pref: float,
) -> float:
    """Shift ``strike`` OTM by ``delta_otm_steps`` for CE (+step) / PE (−step)."""
    try:
        base = float(strike)
        step = float(strike_step)
    except (TypeError, ValueError):
        return float(strike or 0)
    n = delta_otm_steps(delta_pref)
    if n <= 0 or base <= 0 or step <= 0:
        return base
    side_u = str(side or "CE").upper()
    return base + (n * step if side_u == "CE" else -n * step)


def _price_in_level(level: dict, price: float, tol: float = 0.0) -> bool:
    """True when ``price`` sits inside a band (or within ``tol`` of a point)."""
    if not level or price is None:
        return False
    try:
        px = float(price)
    except (TypeError, ValueError):
        return False
    lo, hi = level.get("lo"), level.get("hi")
    try:
        if lo is not None and hi is not None:
            return (float(lo) - tol) <= px <= (float(hi) + tol)
        anchor = float(level.get("price") or 0)
    except (TypeError, ValueError):
        return False
    return abs(anchor - px) <= tol


def _unmitigated_sd_levels(structural_map: dict | None) -> list[dict]:
    """Supply/demand bands that are still live (mitigated=False)."""
    if not structural_map or not isinstance(structural_map, dict):
        return []
    out: list[dict] = []
    for lv in list(structural_map.get("levels") or []):
        if not isinstance(lv, dict):
            continue
        lid = str(lv.get("id") or "")
        side = str(lv.get("side") or "").lower()
        if not (lid.startswith("supply_") or lid.startswith("demand_") or side in ("supply", "demand")):
            continue
        if bool(lv.get("mitigated")):
            continue
        out.append(lv)
    # Fall back to raw supply_demand list when levels were not expanded.
    if not out:
        for zone in list(structural_map.get("supply_demand") or []):
            if not isinstance(zone, dict):
                continue
            if bool(zone.get("mitigated")):
                continue
            side = str(zone.get("side") or "").lower()
            if side not in ("supply", "demand"):
                continue
            out.append(
                {
                    "id": f"{side}_raw",
                    "side": side,
                    "lo": zone.get("lo"),
                    "hi": zone.get("hi"),
                    "price": zone.get("mid") or zone.get("price"),
                    "mitigated": False,
                    "label": f"{side.title()} zone",
                }
            )
    return out


def assess_structural_context(
    structural_map: dict | None,
    *,
    spot: float,
    side: str | None = None,
    strike: float | None = None,
    short_call: float | None = None,
    short_put: float | None = None,
    strike_step: float = 50.0,
    sentinel_type: str | None = None,
    strategy_key: str | None = None,
) -> dict[str, Any]:
    """Map Home structural zones onto GO soft/hard + invalidation hints.

    Zone conflict sizes down; hard only when spot is clearly trapped in an
    opposing unmitigated S/D band without a break template. Missing map is
    not invented as a pass or a block — evidence notes unavailable.
    """
    soft: list[str] = []
    hard: list[str] = []
    if not structural_map or not isinstance(structural_map, dict):
        return {
            "available": False,
            "pass": True,
            "soft": soft,
            "hard": hard,
            "summary": "Structural map unavailable — weight excluded.",
            "opposing_zone": None,
            "overlap_near": [],
            "invalidation_level": None,
        }

    step = float(strike_step or 50.0)
    tol = max(step * 0.25, 1.0)
    side_u = str(side or "").upper()
    sent_u = str(sentinel_type or strategy_key or "").upper()
    is_break = "BREAK" in sent_u
    zones = _unmitigated_sd_levels(structural_map)
    overlaps = [o for o in list(structural_map.get("overlaps") or []) if isinstance(o, dict)]

    opposing: dict | None = None
    probe_prices = [p for p in (spot, strike) if p is not None and float(p or 0) > 0]
    for zone in zones:
        zside = str(zone.get("side") or "").lower()
        hits = any(_price_in_level(zone, float(p), tol=tol) for p in probe_prices)
        if not hits:
            continue
        if side_u == "CE" and zside == "supply":
            opposing = zone
            soft.append("supply_overhead")
            break
        if side_u == "PE" and zside == "demand":
            opposing = zone
            soft.append("demand_underfoot")
            break

    if short_call is not None and float(short_call) > 0:
        for zone in zones:
            if str(zone.get("side") or "").lower() == "supply" and _price_in_level(
                zone, float(short_call), tol=tol
            ):
                soft.append("short_call_in_supply")
                break
    if short_put is not None and float(short_put) > 0:
        for zone in zones:
            if str(zone.get("side") or "").lower() == "demand" and _price_in_level(
                zone, float(short_put), tol=tol
            ):
                soft.append("short_put_in_demand")
                break

    overlap_near: list[dict] = []
    anchor = float(strike or spot or 0)
    if anchor > 0:
        for row in overlaps:
            mid = row.get("mid")
            try:
                mid_f = float(mid) if mid is not None else None
            except (TypeError, ValueError):
                mid_f = None
            if mid_f is None:
                continue
            if abs(mid_f - anchor) <= step:
                overlap_near.append(row)
        if len(overlap_near) >= 1:
            soft.append("structural_overlap_near")

    # Hard: spot clearly inside opposing band (not just edge) and no break template.
    if opposing is not None and not is_break and spot > 0:
        lo = opposing.get("lo")
        hi = opposing.get("hi")
        try:
            if lo is not None and hi is not None:
                lo_f, hi_f = float(lo), float(hi)
                interior_lo = lo_f + tol
                interior_hi = hi_f - tol
                if interior_lo < interior_hi and interior_lo <= float(spot) <= interior_hi:
                    hard.append("structural_zone_conflict")
        except (TypeError, ValueError):
            pass

    inval = None
    if opposing is not None:
        try:
            if side_u == "CE":
                inval = float(opposing.get("hi") or opposing.get("price") or 0) or None
            elif side_u == "PE":
                inval = float(opposing.get("lo") or opposing.get("price") or 0) or None
            else:
                inval = float(opposing.get("price") or 0) or None
        except (TypeError, ValueError):
            inval = None

    passed = opposing is None and "structural_zone_conflict" not in hard
    summary = str(structural_map.get("summary") or "")
    if opposing is not None:
        label = opposing.get("label") or opposing.get("id") or "opposing zone"
        summary = f"Opposing {label} near entry — size down."
    elif overlap_near:
        summary = f"{len(overlap_near)} structural overlap(s) near entry."
    elif not summary:
        summary = "No opposing unmitigated S/D at entry."

    return {
        "available": True,
        "pass": passed,
        "soft": soft,
        "hard": hard,
        "summary": summary,
        "opposing_zone": opposing,
        "overlap_near": overlap_near,
        "invalidation_level": inval,
    }


# End of the opening window a NO BOOK TRADE plan covers (09:30 IST). VERIFY.
OPENING_NO_BOOK_UNTIL_MIN = 9 * 60 + 30
# Hard auto-FIRE blackout from cash open until this minute, regardless of plan
# wording. VERIFY. 8-Dec: Nifty WATCH THE CALL STRIKE staged at 09:15 with
# tape_incomplete. Only the open→09:30 band — not overnight / pre-open clocks
# (those either hit session_closed or are outside the continuous session).
OPENING_AUTO_FIRE_FROM_MIN = 9 * 60 + 15
OPENING_AUTO_FIRE_UNTIL_MIN = OPENING_NO_BOOK_UNTIL_MIN


def opening_auto_fire_blocked(now: datetime | None = None) -> bool:
    """True in the cash-open → 09:30 window when auto-stage must not paper FIRE."""
    t = now or _ist_now()
    mins = t.hour * 60 + t.minute
    return OPENING_AUTO_FIRE_FROM_MIN <= mins < OPENING_AUTO_FIRE_UNTIL_MIN


def chain_book_is_nse_scrape(symbol: str) -> bool:
    """True when the published book for ``symbol`` is the NSE scrape fallback."""
    sym = str(symbol or "").upper().replace("-FUT", "")
    if not sym:
        return False
    try:
        from app import live_fetcher
        rec = live_fetcher.latest(sym) or {}
        data = rec.get("data")
        src = str(getattr(data, "source", "") or "")
        return "nse" in src.lower()
    except Exception:
        return False


def assess_opening_context(
    opening_watch: dict | None,
    *,
    catalyst_risk_level: str | None = None,
    side: str | None = None,
    market_open: bool = True,
    mode: str = "directional",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Premarket / opening watch → catalyst_clear + optional OPEN_AUCTION_PLAN.

    HIGH_SHOCK and NO BOOK TRADE clear the catalyst flag. Writers hard-block on
    that; directional sizes HALF (spec 4.2) unless a break template is already
    carrying the tape. STAGED watches aligned with the GO side set enter_rule.
    NO BOOK TRADE is an opening plan: it holds pre-open and until
    ``OPENING_NO_BOOK_UNTIL_MIN``, then clears (the watch keeps its favored play all day).
    """
    soft: list[str] = []
    hard: list[str] = []
    watch = opening_watch if isinstance(opening_watch, dict) else {}
    status = str(watch.get("status") or "").upper()
    regime = str(watch.get("regime") or "").upper()
    favored = str(watch.get("favored_play") or "")
    fav_u = favored.upper()
    side_hint = str(watch.get("side_hint") or "NONE").upper()
    side_u = str(side or "").upper()
    risk = str(catalyst_risk_level or "").upper()
    mode_u = str(mode or "directional").lower()

    no_book = any(tok in fav_u for tok in ("NO BOOK", "MAP ONLY — NO FADE", "MAP ONLY — NO BOUNCE"))
    if no_book and market_open:
        t = now or _ist_now()
        no_book = (t.hour * 60 + t.minute) < OPENING_NO_BOOK_UNTIL_MIN
    high_shock = risk == "HIGH_SHOCK"
    catalyst_clear = not (high_shock or no_book)

    if high_shock:
        soft.append("high_shock_catalyst")
    if no_book:
        soft.append("opening_no_book")
    if not catalyst_clear and mode_u == "writer":
        hard.append("high_shock_catalyst")

    enter: EnterRule | None = None
    if status == "STAGED" and not market_open:
        soft.append("auction_plan_active")
        if side_hint in ("CE", "PE") and side_u in ("CE", "PE") and side_hint != side_u:
            soft.append("auction_side_conflict")
        else:
            enter = "OPEN_AUCTION_PLAN"
    elif status == "STAGED" and market_open:
        # Rare: market flagged open but watch still STAGED — keep plan soft only.
        soft.append("auction_plan_stale")

    if side_hint in ("CE", "PE") and side_u in ("CE", "PE") and side_hint != side_u and status in (
        "STAGED",
        "SUPERSEDED",
    ):
        if "auction_side_conflict" not in soft:
            soft.append("auction_side_conflict")

    passed = catalyst_clear and "auction_side_conflict" not in soft
    return {
        "available": bool(watch) or bool(risk),
        "pass": passed,
        "soft": soft,
        "hard": hard,
        "catalyst_clear": catalyst_clear,
        "enter_rule": enter,
        "status": status or None,
        "regime": regime or None,
        "side_hint": side_hint,
        "favored_play": favored or None,
        "catalyst_risk_level": risk or None,
        "summary": (
            f"Opening {status or 'n/a'} · {regime or '—'} · catalyst "
            f"{'clear' if catalyst_clear else 'blocked'}"
        ),
    }


def _apply_structural_opening(
    *,
    evidence: list[EvidenceItem],
    soft: list[str],
    hard: list[str],
    invalidation: dict,
    context: dict,
    structural: dict | None,
    opening: dict | None,
    size: SizeTier,
    enter: EnterRule,
) -> tuple[SizeTier, EnterRule]:
    """Merge structural/opening assessments into evidence, flags, size, enter."""
    size_out = size
    enter_out = enter

    if structural is not None:
        available = bool(structural.get("available"))
        evidence.append(
            _ev(
                "structural_zones",
                "Structural S/D / overlap",
                {
                    "summary": structural.get("summary"),
                    "opposing": (structural.get("opposing_zone") or {}).get("id")
                    if structural.get("opposing_zone")
                    else None,
                    "overlaps_near": len(structural.get("overlap_near") or []),
                },
                "no opposing unmitigated zone at entry" if available else "unavailable — not invented",
                bool(structural.get("pass")) if available else False,
                0.0,
                "structural_map",
                note="" if available else "map missing — weight excluded",
            )
        )
        for flag in structural.get("soft") or []:
            if flag not in soft:
                soft.append(flag)
        for flag in structural.get("hard") or []:
            if flag not in hard:
                hard.append(flag)
        context["structural_summary"] = structural.get("summary")
        inval_lv = structural.get("invalidation_level")
        if inval_lv and isinstance(invalidation, dict):
            invalidation.setdefault("structural_level", float(inval_lv))
            rule = str(invalidation.get("rule") or "")
            if "structural" not in rule.lower():
                invalidation["rule"] = (rule + " · structural zone").strip(" ·")

    if opening is not None:
        available = bool(opening.get("available"))
        evidence.append(
            _ev(
                "opening_watch",
                "Opening watch / catalyst",
                {
                    "status": opening.get("status"),
                    "regime": opening.get("regime"),
                    "side_hint": opening.get("side_hint"),
                    "catalyst_risk": opening.get("catalyst_risk_level"),
                    "catalyst_clear": opening.get("catalyst_clear"),
                },
                "catalyst clear; auction side aligned" if available else "unavailable — not invented",
                bool(opening.get("pass")) if available else False,
                0.0,
                "pre_open_watch|market_intelligence",
                note="" if available else "opening pack missing — weight excluded",
            )
        )
        for flag in opening.get("soft") or []:
            if flag not in soft:
                soft.append(flag)
        for flag in opening.get("hard") or []:
            if flag not in hard:
                hard.append(flag)
        context["opening_status"] = opening.get("status")
        context["catalyst_clear"] = opening.get("catalyst_clear")
        if opening.get("enter_rule") == "OPEN_AUCTION_PLAN":
            enter_out = "OPEN_AUCTION_PLAN"

    # Soft risk → HALF (do not invent SCOUT demotion beyond existing gates).
    size_risk = {
        "supply_overhead",
        "demand_underfoot",
        "short_call_in_supply",
        "short_put_in_demand",
        "high_shock_catalyst",
        "opening_no_book",
        "auction_side_conflict",
        "structural_zone_conflict",
    }
    if size_out == "FULL" and any(f in soft or f in hard for f in size_risk):
        size_out = "HALF"
    return size_out, enter_out


def _pick_best_idea(ideas: list[Any]) -> Any | None:
    if not ideas:
        return None
    return max(ideas, key=lambda i: int(getattr(i, "quality_score", 0) or 0))


def is_continuation_key(strategy_key: str | None) -> bool:
    return "CONTINUATION" in str(strategy_key or "").upper()


# |session CVD| on the index future that counts as one-sided flow. Same scale as the
# session-cumulative 1m bar ``cvd`` (its last bar equals ``closing_cvd``).
# VERIFY: set from two sessions (4-Dec, 7-Dec), not calibrated.
STRONG_FLOW_CVD = {
    "NIFTY": 40_000.0,
    "BANKNIFTY": 100_000.0,
    "SENSEX": 500.0,
}
FLOW_BAR_MAX_AGE_MIN = 5


def live_session_flow(symbol: str, now: datetime | None = None) -> dict | None:
    """Latest COMPLETED 1m futures bar of today's session, as of ``now``.

    Point-in-time: a bar counts only once ``start + 1m <= now``; nothing written after
    the close (closing_cvd, thesis_outcome, orderflow_bias) is read. None when there is
    no completed bar today or the newest one is older than ``FLOW_BAR_MAX_AGE_MIN``.
    """
    sym = str(symbol or "").upper()
    ist = timezone(timedelta(hours=5, minutes=30))
    now = (now or _ist_now()).astimezone(ist)
    latest_start = now - timedelta(minutes=1)
    try:
        from sentinel.storage.db import _get_read_conn

        con = _get_read_conn()
        try:
            row = con.execute(
                "SELECT start_ts, cvd, close, vwap FROM sentinel_bars "
                "WHERE instrument_id = ? AND timeframe = '1m' "
                "AND start_ts >= ? AND start_ts <= ? "
                "ORDER BY start_ts DESC LIMIT 1",
                (f"{sym}-FUT", now.strftime("%Y-%m-%d"), latest_start.isoformat()),
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return None
    if row is None or row["cvd"] is None:
        return None
    try:
        bar_start = datetime.fromisoformat(str(row["start_ts"])).astimezone(ist)
    except ValueError:
        return None
    if now - bar_start > timedelta(minutes=FLOW_BAR_MAX_AGE_MIN + 1):
        return None
    return {
        "bar_ts": bar_start.isoformat(),
        "cvd": float(row["cvd"]),
        "close": float(row["close"]) if row["close"] is not None else None,
        "vwap": float(row["vwap"]) if row["vwap"] is not None else None,
    }


def leg_direction(contracts: list[dict] | None) -> int:
    """+1 net bullish legs, -1 net bearish, 0 mixed or none. BUY CE / SELL PE are bullish."""
    score = 0
    for leg in contracts or []:
        action = str(leg.get("action") or "").upper()
        opt = str(leg.get("opt_type") or leg.get("type") or "").upper()
        if action not in ("BUY", "SELL") or opt not in ("CE", "PE"):
            continue
        bull = (action == "BUY") == (opt == "CE")
        score += 1 if bull else -1
    return (score > 0) - (score < 0)


def counter_flow_veto(
    symbol: str,
    contracts: list[dict] | None,
    now: datetime | None = None,
) -> dict | None:
    """Soft-veto an auto-stage whose net legs lean against strong live session flow.

    Bearish legs while futures session CVD >= +floor, or bullish legs while it is
    <= -floor. Auto-stage only: a human can still confirm, and the opposite side is
    never staged. Returns {detail, cvd, floor, bar_ts} when it fires, else None.
    """
    sym = str(symbol or "").upper()
    floor = STRONG_FLOW_CVD.get(sym)
    if floor is None:
        return None
    direction = leg_direction(contracts)
    if direction == 0:
        return None
    flow = live_session_flow(sym, now)
    if flow is None:
        return None
    cvd = flow["cvd"]
    if direction < 0 and cvd >= floor:
        detail = "counter_flow_bearish_leg"
    elif direction > 0 and cvd <= -floor:
        detail = "counter_flow_bullish_leg"
    else:
        return None
    return {"detail": detail, "cvd": cvd, "floor": floor, "bar_ts": flow["bar_ts"]}


def sentinel_side_from_bias(
    *,
    bias: str | None = None,
    category: str | None = None,
    sentinel_type: str | None = None,
) -> str | None:
    """Map Sentinel bias → CE/PE. Never infer from 'BULL' substring alone.

    EXHAUSTION_DOWN is LONG / BULLISH but the type name has no 'BULL' — the old
    `"BULL" in type else PE` path staged the wrong side. Returns None when side
    cannot be determined (callers must not invent CE).
    """
    b = str(bias or "").upper()
    if b == "LONG":
        return "CE"
    if b == "SHORT":
        return "PE"
    cat = str(category or "").upper()
    if cat == "BULLISH":
        return "CE"
    if cat == "BEARISH":
        return "PE"
    t = str(sentinel_type or "").upper()
    if t == "EXHAUSTION_DOWN" or "BULL" in t:
        return "CE"
    if t == "EXHAUSTION_UP" or "BEAR" in t:
        return "PE"
    return None


def continuation_confirmed(
    strategy_key: str | None,
    *,
    confirming_types: list[str] | None = None,
    sentinel_type: str | None = None,
    trigger_speed: str | None = None,
) -> bool:
    """Same-side ABSORPTION / CVD_DIVERGENCE unlocks CONT FIRE.

    MICRO_BURST / INSTANT_TAPE never counts as confirmed — 13-Nov wall sweeps
    were 20% WR vs confirmed-bar CONT 71%.
    """
    sk = str(strategy_key or "").upper()
    if "CONTINUATION" not in sk:
        return True
    speed = str(trigger_speed or "").upper()
    if speed == "MICRO_BURST":
        return False
    want_bull = "BULL" in sk
    want_bear = "BEAR" in sk
    pool: list[str] = []
    for t in list(confirming_types or []):
        if t:
            pool.append(str(t).upper())
    if sentinel_type:
        pool.append(str(sentinel_type).upper())
    for u in pool:
        side_ok = (want_bull and "BULL" in u) or (want_bear and "BEAR" in u)
        if not side_ok:
            continue
        if u.startswith("ABSORPTION_") or u.startswith("CVD_DIVERGENCE_"):
            return True
    return False


def sentinel_spot_targets(
    *,
    side: str,
    entry: float | None,
    spot: float,
    t1_pts: float | None,
    t2_pts: float | None = None,
    invalidation: float | None = None,
) -> dict:
    """Spot T1/T2/SL from a live Sentinel signal — never LTP×ratio fiction.

    Ideas latch still owns premium ``t1``/``t2``/``sl``. Sentinel-led GO fills
    ``spot_t*`` so the card is not blank when the Ideas publisher is dark.
    """
    side_u = str(side or "CE").upper()
    bull = side_u == "CE"
    try:
        entry_f = float(entry) if entry is not None and float(entry) > 0 else float(spot or 0)
    except (TypeError, ValueError):
        entry_f = float(spot or 0)
    if entry_f <= 0:
        return {}
    out: dict = {"source": "sentinel_spot", "unit": "spot", "entry_spot": round(entry_f, 1)}
    try:
        t1 = float(t1_pts) if t1_pts is not None else 0.0
    except (TypeError, ValueError):
        t1 = 0.0
    if t1 > 0:
        out["spot_t1"] = round(entry_f + t1 if bull else entry_f - t1, 1)
        out["t1_pts"] = round(t1, 1)
    try:
        t2 = float(t2_pts) if t2_pts is not None else 0.0
    except (TypeError, ValueError):
        t2 = 0.0
    if t2 > 0:
        out["spot_t2"] = round(entry_f + t2 if bull else entry_f - t2, 1)
        out["t2_pts"] = round(t2, 1)
    try:
        inv = float(invalidation) if invalidation is not None else 0.0
    except (TypeError, ValueError):
        inv = 0.0
    if inv > 0:
        out["spot_sl"] = round(inv, 1)
    out["trail_rule"] = "spot_invalidation"
    return out if ("spot_t1" in out or "spot_sl" in out) else {}


def build_directional_decision(
    *,
    symbol: str,
    lot_size: int,
    strike_step: int,
    levels: Any,
    trade_ideas: list[Any] | None = None,
    sentinel_score: float | None = None,
    sentinel_type: str | None = None,
    cvd_aligned: bool | None = None,
    above_vwap: bool | None = None,
    breadth_aligned: bool | None = None,
    target_confluence: float | None = None,
    oi_ts: str | None = None,
    oi_stale: bool = False,
    chain_ok: bool = True,
    lunch_chop: bool = False,
    blast_tag: str | None = None,
    delta_pref: float = 0.50,
    alert_headline: str | None = None,
    mtf_leans: dict[str, str] | None = None,
    unusual_strike: dict | None = None,
    chain_ltp: float | None = None,
    confirming_types: list[str] | None = None,
    trigger_speed: str | None = None,
    structural_map: dict | None = None,
    opening_watch: dict | None = None,
    catalyst_risk_level: str | None = None,
    market_open: bool = True,
    sentinel_entry: float | None = None,
    sentinel_target_1_pts: float | None = None,
    sentinel_target_2_pts: float | None = None,
    sentinel_invalidation: float | None = None,
    sentinel_bias: str | None = None,
    sentinel_category: str | None = None,
    spot_gap: dict | None = None,
) -> GoDecision:
    """Build directional GO from idea/sentinel confluence inputs.

    ``spot_gap`` is ``config.spot_gap_check(...)``; a failing check caps FIRE to SCOUT.

    ``chain_ltp`` fills the ATM (or idea) premium when the latch has no LTP —
    required for sentinel-led FIRE (risk + auto-stage).
    ``trigger_speed`` (e.g. MICRO_BURST) demotes unconfirmed CONT below FIRE.
    ``structural_map`` / ``opening_watch`` feed soft zone + auction evidence.
    Sentinel spot targets (``sentinel_target_1_pts`` …) fill ``targets.spot_t*``
    when Ideas latch is absent — never fabricate option premium multiples.
    """
    weights = dict(DIRECTIONAL_WEIGHTS)
    evidence: list[EvidenceItem] = []
    soft: list[str] = []
    hard: list[str] = []

    spot = float(getattr(levels, "spot", 0) or 0)
    cw = float(getattr(levels, "call_wall", 0) or 0)
    pw = float(getattr(levels, "put_wall", 0) or 0)
    flip = float(getattr(levels, "flip", 0) or 0)
    magnet = float(getattr(levels, "magnet", 0) or 0)

    if not chain_ok or spot <= 0:
        hard.append("placeholder_or_missing_spot")
    if oi_stale:
        hard.append("stale_oi")

    idea = _pick_best_idea(list(trade_ideas or []))
    idea_score = float(getattr(idea, "quality_score", 0) or 0) if idea else 0.0
    sent = float(sentinel_score or 0.0)
    primary = max(idea_score, sent)
    # When Trade Ideas is empty but Sentinel clears SCOUT, fold the idea weight
    # into the primary so a dark Ideas publisher cannot permanently cap FIRE.
    sentinel_led = idea is None and sent >= SCOUT_MIN
    w_primary = weights["sentinel_or_idea"] + (weights["trade_idea"] if sentinel_led else 0.0)
    w_idea = 0.0 if sentinel_led else weights["trade_idea"]
    side_guess = str(getattr(idea, "side", "") or "").upper()
    if not side_guess and (sentinel_type or sentinel_bias or sentinel_category):
        side_guess = sentinel_side_from_bias(
            bias=sentinel_bias,
            category=sentinel_category,
            sentinel_type=sentinel_type,
        ) or ""
    if not side_guess and idea is not None:
        side_guess = "CE"
    evidence.append(
        _ev(
            "sentinel_or_idea",
            "Primary setup score",
            round(primary, 1),
            f"≥ {FIRE_MIN} FIRE / ≥ {SCOUT_MIN} SCOUT",
            primary >= SCOUT_MIN,
            w_primary,
            "trade_ideas|sentinel",
            note=str(sentinel_type or getattr(idea, "play_badge", "") or "")
            + (" · sentinel-led" if sentinel_led else ""),
        )
    )
    evidence.append(
        _ev(
            "trade_idea",
            "Trade Ideas quality",
            round(idea_score, 1),
            "≥ 65 contributes" if not sentinel_led else "optional — sentinel-led",
            True if sentinel_led else idea_score >= SCOUT_MIN,
            w_idea,
            "analytics.trade_ideas",
            note="latch absent — Sentinel carries weight" if sentinel_led else "",
        )
    )

    # Optional factors: unknown → weight excluded (fold into primary). Never invent.
    tape_known = cvd_aligned is not None or above_vwap is not None
    cvd_ok = bool(cvd_aligned) if cvd_aligned is not None else False
    vwap_ok = bool(above_vwap) if above_vwap is not None else False
    tape_pts = 100.0 if (cvd_ok and vwap_ok) else (55.0 if (cvd_ok or vwap_ok) else 20.0)
    w_tape = 0.0 if not tape_known else weights["cvd_vwap"]
    evidence.append(
        _ev(
            "cvd_vwap",
            "CVD / VWAP alignment",
            {"cvd": cvd_aligned, "above_vwap": above_vwap},
            "both preferred" if tape_known else "unavailable — not invented",
            cvd_ok and vwap_ok if tape_known else False,
            w_tape,
            "sentinel.tape",
            note="" if tape_known else "no tape factors — weight excluded",
        )
    )
    br_missing = breadth_aligned is None
    br_ok = bool(breadth_aligned) if not br_missing else False
    br_pts = 100.0 if br_ok else 40.0
    w_breadth = 0.0 if br_missing else weights["breadth"]
    evidence.append(
        _ev(
            "breadth",
            "Sector breadth alignment",
            breadth_aligned,
            "aligned with side" if not br_missing else "unavailable — not invented",
            br_ok if not br_missing else False,
            w_breadth,
            "market_intelligence",
            note="" if not br_missing else "no breadth — weight excluded",
        )
    )
    te_missing = target_confluence is None
    te = 0.0 if te_missing else float(target_confluence)
    w_te = 0.0 if te_missing else weights["target_engine"]
    evidence.append(
        _ev(
            "target_engine",
            "Target Engine confluence",
            None if te_missing else round(te, 1),
            "≥ 50 contributes / ≥ 65 strong" if not te_missing else "unavailable — not invented",
            False if te_missing else te >= 50,
            w_te,
            "target_engine",
            note="no dial — weight excluded" if te_missing else "",
        )
    )

    mtf = multi_tf_confluence_boost(side=side_guess, tf_leans=mtf_leans)
    evidence.append(
        _ev(
            "multi_tf",
            "Multi-TF lean confluence",
            mtf.get("leans"),
            f"≥2 aligned with {mtf.get('want')} (soft +{MTF_BOOST_MAX:.0f} max)",
            bool(mtf.get("pass")),
            0.0,  # soft boost outside weights
            "sentinel.multi_tf",
            note=f"aligned {mtf.get('aligned')}/{mtf.get('known')} boost +{mtf.get('boost')}",
        )
    )
    if unusual_strike and unusual_strike.get("pass"):
        evidence.append(
            _ev(
                "unusual_oi_vol",
                "Unusual OI/volume at strike",
                unusual_strike.get("detail"),
                "OI or vol ≫ session median",
                True,
                0.0,
                "chain.oi_volume",
            )
        )
        soft.append("unusual_oi_vol")

    # Fold unused optional weight into primary so missing TE/breadth/tape cannot
    # permanently floor a green Sentinel print below FIRE (12-Nov SCOUT ceiling).
    optional_slack = (
        (weights["cvd_vwap"] if not tape_known else 0.0)
        + (weights["breadth"] if br_missing else 0.0)
        + (weights["target_engine"] if te_missing else 0.0)
    )
    score = _clamp(
        (w_primary + optional_slack) * primary
        + w_idea * idea_score
        + w_tape * tape_pts
        + w_breadth * br_pts
        + w_te * te
        + float(mtf.get("boost") or 0.0)
    )

    step = float(strike_step or 50)
    in_corr = _inside_corridor(spot, pw, cw, step)
    if in_corr and not (sentinel_type and "BREAK" in str(sentinel_type).upper()):
        soft.append("inside_corridor")
    if _shared_gamma_strike(pw, cw, step):
        soft.append("shared_gamma_strike")
    if lunch_chop:
        soft.append("lunch_chop")
    if blast_tag and str(blast_tag).upper() in ("ACTIVE", "COILING"):
        soft.append(f"blast_{str(blast_tag).lower()}")

    contracts: list[GoLeg] = []
    targets: dict = {}
    invalidation: dict = {}
    risk: dict = {}
    strategy_key = "HOLD"
    thesis = "No directional setup cleared the decisive gate."
    enter: EnterRule = "NOW_CLOSE"
    sources: dict = {}
    strategy_type = "NAKED_LONG"

    if idea is not None:
        side = str(getattr(idea, "side", "CE") or "CE").upper()
        latch_strike = float(getattr(idea, "strike", 0) or 0)
        strike = nudge_strike_for_delta(
            latch_strike, side=side, strike_step=step, delta_pref=delta_pref
        )
        # Idea LTP prices the latch strike only — drop it when we stepped OTM.
        ltp = float(getattr(idea, "current_ltp", 0) or 0)
        if abs(strike - latch_strike) > 1e-6:
            try:
                ltp = float(chain_ltp) if chain_ltp is not None and float(chain_ltp) > 0 else 0.0
            except (TypeError, ValueError):
                ltp = 0.0
        contracts = [
            GoLeg(
                action="BUY",
                opt_type=side,
                strike=strike,
                delta_target=delta_pref,
                ltp=ltp or None,
            )
        ]
        strategy_key = str(getattr(idea, "play_badge", "MOMENTUM") or "MOMENTUM").replace(" ", "_")
        thesis = str(getattr(idea, "rationale", "") or "")[:220] or (
            f"{strategy_key} {side} — map + tape confluence."
        )
        invalidation = {
            "rule": str(getattr(idea, "spot_invalidation_text", "") or "spot invalidation"),
            "spot_level": float(getattr(idea, "spot_invalidation", 0) or 0),
        }
        targets = {
            "t1": float(getattr(idea, "target_1", 0) or 0),
            "t2": float(getattr(idea, "target_2", 0) or 0),
            "sl": float(getattr(idea, "stop_loss", 0) or 0),
            "touch_p": float(getattr(idea, "p_touch_target_1", 0) or 0),
            "ev": float(getattr(idea, "net_ev_pts", 0) or 0),
            "trail_rule": "after_+30pct_premium",
        }
        max_loss = max(ltp, float(getattr(idea, "stop_loss", 0) or 0)) * float(lot_size)
        if max_loss <= 0 and ltp > 0:
            max_loss = ltp * float(lot_size)
        risk = {
            "max_loss_inr": round(max_loss, 0),
            "credit_or_debit": -ltp if ltp else None,
            "rr": getattr(idea, "risk_reward_ratio", None),
        }
        sources = {
            "trade_idea_id": getattr(idea, "rec_id", None),
            "sentinel_type": sentinel_type,
            "alert_tape_headline": alert_headline,
            "confirming_types": list(confirming_types or []),
        }
        # Enter rule heuristic
        trigger = str(getattr(idea, "entry_trigger", "") or "").lower()
        if "vwap" in trigger:
            enter = "VWAP_RECLAIM"
        elif "wall" in trigger:
            enter = "WALL_HOLD"
        else:
            enter = "NOW_CLOSE"
    elif sent >= SCOUT_MIN and sentinel_type:
        side = sentinel_side_from_bias(
            bias=sentinel_bias,
            category=sentinel_category,
            sentinel_type=sentinel_type,
        )
        if not side:
            soft.append("sentinel_side_unknown")
            side = "CE"  # contracts require a side; soft flag keeps trader honest
        atm = round(spot / step) * step if step else spot
        strike = nudge_strike_for_delta(
            float(atm), side=side, strike_step=step, delta_pref=delta_pref
        )
        try:
            ltp_fill = float(chain_ltp) if chain_ltp is not None and float(chain_ltp) > 0 else 0.0
        except (TypeError, ValueError):
            ltp_fill = 0.0
        contracts = [
            GoLeg(
                action="BUY",
                opt_type=side,
                strike=float(strike),
                delta_target=delta_pref,
                ltp=ltp_fill or None,
            )
        ]
        strategy_key = str(sentinel_type).replace(" ", "_")
        sources = {
            "sentinel_type": sentinel_type,
            "alert_tape_headline": alert_headline,
            "confirming_types": list(confirming_types or []),
        }
        if ltp_fill > 0:
            # Live premium + Sentinel spot levels — never invent LTP×ratio option T1/SL.
            wall_inval = (pw if side == "CE" else cw) or 0.0
            try:
                sig_inval = float(sentinel_invalidation) if sentinel_invalidation else 0.0
            except (TypeError, ValueError):
                sig_inval = 0.0
            inval_level = sig_inval if sig_inval > 0 else float(wall_inval or 0)
            invalidation = {
                "rule": (
                    f"Sentinel {sentinel_type} invalidation"
                    if sig_inval > 0
                    else f"Sentinel {sentinel_type} invalidation / spot through opposite gamma strike"
                ),
                "spot_level": float(inval_level) if inval_level > 0 else 0.0,
            }
            targets = sentinel_spot_targets(
                side=side,
                entry=sentinel_entry,
                spot=spot,
                t1_pts=sentinel_target_1_pts,
                t2_pts=sentinel_target_2_pts,
                invalidation=inval_level if inval_level > 0 else None,
            )
            risk = {
                "max_loss_inr": round(ltp_fill * float(lot_size), 0),
                "credit_or_debit": -ltp_fill,
            }
            if targets.get("spot_t1"):
                thesis = (
                    f"Sentinel {sentinel_type} — Ideas latch absent; live ATM premium ₹{ltp_fill:.1f}; "
                    f"spot T1 {targets['spot_t1']:.0f} (signal pts, not option premium)."
                )
            else:
                thesis = (
                    f"Sentinel {sentinel_type} — Ideas latch absent; live ATM premium ₹{ltp_fill:.1f} filled "
                    "(spot targets unavailable on signal)."
                )
        else:
            thesis = (
                f"Sentinel {sentinel_type} without a Trade Ideas latch — "
                "SCOUT until live premium filled."
            )
            risk = {"max_loss_inr": None}
            soft.append("premium_unfilled")

    size: SizeTier = "FULL"
    if "inside_corridor" in soft or "lunch_chop" in soft:
        size = "HALF"
    # CONT without ABS/CVD (or MICRO_BURST) stays SCOUT — 13-Nov chop proof.
    cont_ok = continuation_confirmed(
        strategy_key,
        confirming_types=confirming_types,
        sentinel_type=sentinel_type,
        trigger_speed=trigger_speed,
    )
    if is_continuation_key(strategy_key) and not cont_ok:
        soft.append("continuation_unconfirmed")
        size = "SCOUT"
    # Rolling type expectancy suspend — last-10d regime flips (CONT_BULL / CVD_BULL).
    # Fail-closed: lookup errors use cached/fallback suspend set (never invent clear).
    from sentinel.engine.efficiency import (
        is_signal_type_suspended,
        session_tape_completeness,
    )

    type_suspended = bool(
        sentinel_type and is_signal_type_suspended(sentinel_type, None)
    )
    if type_suspended:
        soft.append("sentinel_type_suspended")
        size = "SCOUT"
    tape_comp = session_tape_completeness(lookback_days=10)
    if not bool(tape_comp.get("complete", True)):
        soft.append("tape_incomplete")
    if score < FIRE_MIN:
        size = "SCOUT"

    provisional = state_from_score(score, [])
    context = {
        "oi_ts": oi_ts,
        "oi_stale": oi_stale,
        "lot_size": int(lot_size),
        "call_wall": cw,
        "put_wall": pw,
        "flip": flip,
        "magnet": magnet,
        "spot": spot,
        "abs_gex_bucket": None,
        "blast_tag": blast_tag,
        "dealer_sign_model": "short_call_short_put",
        "continuation_confirmed": cont_ok if is_continuation_key(strategy_key) else None,
        "trigger_speed": str(trigger_speed or "") or None,
        "tape_completeness": tape_comp,
    }
    # Only run FIRE completeness gate when score would otherwise FIRE
    gate_state: GoState = "FIRE" if provisional == "FIRE" else provisional
    # Unconfirmed CONT / suspended types must not enter the FIRE completeness path.
    if is_continuation_key(strategy_key) and not cont_ok and gate_state == "FIRE":
        gate_state = "SCOUT"
    if type_suspended and gate_state == "FIRE":
        gate_state = "SCOUT"
    hard = decisive_gate(
        state=gate_state,
        contracts=contracts,
        risk=risk,
        evidence=evidence,
        context=context,
        hard_blocks=hard,
        strategy_key=strategy_key,
    )
    state = state_from_score(score, hard)
    if is_continuation_key(strategy_key) and not cont_ok and state == "FIRE":
        state = "SCOUT"
        size = "SCOUT"
        thesis = (
            f"SCOUT — continuation unconfirmed"
            f"{' (micro burst)' if str(trigger_speed or '').upper() == 'MICRO_BURST' else ''}"
            f". Need same-side ABS/CVD. "
        ) + thesis
    if type_suspended and state == "FIRE":
        state = "SCOUT"
        size = "SCOUT"
        thesis = (
            f"SCOUT — {sentinel_type} suspended (rolling confirmed ≥70 expectancy < 0). "
        ) + thesis

    entry_side = None
    entry_strike = None
    if contracts:
        entry_side = contracts[0].opt_type
        entry_strike = contracts[0].strike
    elif side_guess:
        entry_side = side_guess
    structural = assess_structural_context(
        structural_map,
        spot=spot,
        side=entry_side,
        strike=entry_strike,
        strike_step=step,
        sentinel_type=sentinel_type,
        strategy_key=strategy_key,
    )
    opening = assess_opening_context(
        opening_watch,
        catalyst_risk_level=catalyst_risk_level,
        side=entry_side,
        market_open=market_open,
        mode="directional",
    )
    size, enter = _apply_structural_opening(
        evidence=evidence,
        soft=soft,
        hard=hard,
        invalidation=invalidation,
        context=context,
        structural=structural,
        opening=opening,
        size=size,
        enter=enter,
    )
    # Re-evaluate state after structural/opening hard blocks land.
    if hard and state != "HOLD":
        state = state_from_score(score, hard)
    if state == "FIRE" and edge_keeps_scout(idea):
        state = "SCOUT"
        size = "SCOUT"
        soft.append("improbable_negative_ev")
        thesis = (
            "SCOUT — touch probability is about 1% and expected value is negative. "
        ) + thesis
    state, size, thesis = apply_book_conflict_cap(
        levels=levels, state=state, size=size, soft=soft, thesis=thesis,
    )
    state, size, thesis = apply_spot_gap_cap(
        spot_gap=spot_gap, state=state, size=size, soft=soft, thesis=thesis,
    )

    if state == "HOLD":
        size = "SCOUT"
        thesis = thesis if hard else "Score below SCOUT — stand aside."
        if hard:
            thesis = f"HOLD — {', '.join(hard)}. " + thesis

    return GoDecision(
        id=str(uuid.uuid4()),
        state=state,
        mode="directional",
        symbol=symbol.upper(),
        score=score,
        score_weights=weights,
        strategy_key=strategy_key,
        thesis=thesis[:280],
        evidence=evidence,
        soft_flags=soft,
        hard_blocks=hard,
        invalidation=invalidation,
        enter_rule=enter,
        size_tier=size,
        contracts=contracts,
        risk=risk,
        targets=targets,
        context=context,
        sources=sources,
        deep_links={
            "sentinel": "/?view=sentinel",
            "target_engine": "/?view=target_engine",
            "recommendations": "/?view=recommendations",
        },
        expires_at=_iso(_ist_now() + timedelta(minutes=5)),
        emitted_at=_iso(),
        strategy_type=strategy_type,
    )


def build_structure_decision(
    *,
    symbol: str,
    lot_size: int,
    strike_step: int,
    levels: Any,
    vol_regime: str,
    structure: Any | None,
    oi_ts: str | None = None,
    oi_stale: bool = False,
    iv_rank_ok: bool | None = None,
    sentinel_range_ok: bool | None = None,
    blast_safe: bool = True,
    alert_headline: str | None = None,
    leg_ltps: dict[tuple[str, float], float] | None = None,
    # Optional keyed by (opt, strike, expiry_tag) for calendars; falls back to (opt, strike)
    leg_ltps_dated: dict[tuple[str, float, str], float] | None = None,
    near_atm_iv: float | None = None,
    next_atm_iv: float | None = None,
    structural_map: dict | None = None,
    opening_watch: dict | None = None,
    catalyst_risk_level: str | None = None,
    market_open: bool = True,
    spot_gap: dict | None = None,
) -> GoDecision:
    weights = dict(STRUCTURE_WEIGHTS)
    evidence: list[EvidenceItem] = []
    soft: list[str] = []
    hard: list[str] = []
    ltp_map = leg_ltps or {}
    ltp_dated = leg_ltps_dated or {}

    spot = float(getattr(levels, "spot", 0) or 0)
    cw = float(getattr(levels, "call_wall", 0) or 0)
    pw = float(getattr(levels, "put_wall", 0) or 0)
    flip = float(getattr(levels, "flip", 0) or 0)
    magnet = float(getattr(levels, "magnet", 0) or 0)
    step = float(strike_step or 50)
    vr = (vol_regime or "mid").lower()

    if spot <= 0:
        hard.append("placeholder_or_missing_spot")
    if oi_stale:
        hard.append("stale_oi")

    fit = 100.0 if vr in ("calm", "wild") else 35.0
    evidence.append(
        _ev("abs_gex_fit", "Absolute GEX bucket", vr, "calm|wild", vr in ("calm", "wild"), weights["abs_gex_fit"], "structures.suggest")
    )
    shared = _shared_gamma_strike(pw, cw, step)
    if shared:
        soft.append("shared_gamma_strike")
    corr = False if shared else (_inside_corridor(spot, pw, cw, step) if vr == "calm" else True)
    if vr == "calm" and not corr:
        soft.append("spot_outside_corridor")
    evidence.append(
        _ev(
            "corridor",
            "Corridor geometry",
            {"spot": spot, "pw": pw, "cw": cw, "shared_gamma": shared},
            "inside for calm short-vol" if not shared else "shared gamma strike — no corridor width",
            corr,
            weights["corridor"],
            "gex.levels",
        )
    )
    iv_ok = True if iv_rank_ok is None else bool(iv_rank_ok)
    term_edge = None
    if near_atm_iv is not None and next_atm_iv is not None:
        n = float(near_atm_iv)
        x = float(next_atm_iv)
        if n > 1.5:
            n /= 100.0
        if x > 1.5:
            x /= 100.0
        term_edge = round((n - x) * 100.0, 1)
        if term_edge >= 1.0:
            iv_ok = True
    evidence.append(
        _ev(
            "iv_context",
            "IV / term context",
            {"iv_rank_ok": iv_rank_ok, "front_rich_pts": term_edge},
            "optional · front-rich ≥1pt enables calendar alt",
            iv_ok,
            weights["iv_context"],
            "iv_skew",
        )
    )
    sent_ok = True if sentinel_range_ok is None else bool(sentinel_range_ok)
    evidence.append(
        _ev("sentinel_fit", "Tape fit for structure", sentinel_range_ok, "range/break agrees", sent_ok, weights["sentinel_fit"], "sentinel")
    )
    evidence.append(
        _ev("blast_safety", "Blast safety", blast_safe, "not active near magnet short", blast_safe, weights["blast_safety"], "gammablast")
    )
    if not blast_safe:
        hard.append("blast_active_near_short")

    score = _clamp(
        weights["abs_gex_fit"] * fit
        + weights["corridor"] * (100.0 if corr else 25.0)
        + weights["iv_context"] * (100.0 if iv_ok else 40.0)
        + weights["sentinel_fit"] * (100.0 if sent_ok else 40.0)
        + weights["blast_safety"] * (100.0 if blast_safe else 0.0)
    )

    contracts: list[GoLeg] = []
    risk: dict = {}
    strategy_key = "NO_TRADE"
    thesis = "Absolute GEX mid — wait."
    strategy_type = "CUSTOM"
    name = getattr(structure, "name", "") if structure else ""

    if structure and getattr(structure, "legs", None):
        for leg in structure.legs:
            action, typ, strike = leg[0], leg[1], leg[2]
            exp_tag = str(leg[3]) if len(leg) > 3 else ""
            opt = "CE" if str(typ).upper().startswith("C") else "PE"
            k = float(strike)
            px = None
            if exp_tag and (opt, k, exp_tag) in ltp_dated:
                px = ltp_dated[(opt, k, exp_tag)]
            if px is None:
                px = ltp_map.get((opt, k))
            if px is None:
                px = ltp_map.get((opt[0], k))
            contracts.append(
                GoLeg(
                    action=str(action).upper(),
                    opt_type=opt,
                    strike=k,
                    expiry=exp_tag,
                    ltp=float(px) if px is not None else None,
                )
            )
        strategy_key = str(name).upper().replace(" ", "_")
        thesis = str(getattr(structure, "rationale", "") or name)[:220]
        econ = structure_economics(contracts, int(lot_size))
        risk = {
            "max_loss_inr": econ.get("max_loss_inr"),
            "max_profit_inr": econ.get("max_profit_inr"),
            "credit_or_debit": econ.get("credit_or_debit"),
            "breakeven_low": econ.get("breakeven_low"),
            "breakeven_high": econ.get("breakeven_high"),
            "call_width": econ.get("call_width"),
            "put_width": econ.get("put_width"),
            "risk_note": getattr(structure, "risk_note", ""),
            "exit_by": getattr(structure, "exit_by", ""),
            "term_edge_pts": term_edge,
        }
        if risk.get("max_loss_inr") is None:
            width = abs(float(contracts[0].strike) - float(contracts[1].strike)) if len(contracts) >= 2 else float(strike_step)
            # Calendars: same strike → max loss ≈ |debit| * lot when priced
            if width < 1 and econ.get("credit_or_debit") is not None and float(econ["credit_or_debit"]) < 0:
                risk["max_loss_inr"] = round(abs(float(econ["credit_or_debit"])) * float(lot_size), 0)
            else:
                risk["max_loss_inr"] = round(width * float(lot_size), 0)
        if "CONDOR" in strategy_key:
            strategy_type = "IRON_CONDOR"
        elif "STRANGLE" in strategy_key:
            strategy_type = "STRANGLE"
        elif "CALENDAR" in strategy_key:
            strategy_type = "CALENDAR"
        elif "DIAGONAL" in strategy_key:
            strategy_type = "DIAGONAL"
        elif "SPREAD" in strategy_key:
            strategy_type = "VERTICAL"
        # shorts on magnet → hard block
        for leg in contracts:
            if leg.action == "SELL" and magnet and abs(leg.strike - magnet) < step * 0.5:
                hard.append("short_on_magnet")

    size: SizeTier = "FULL" if score >= FIRE_MIN else ("HALF" if score >= SCOUT_MIN else "SCOUT")
    provisional = state_from_score(score, [])
    context = {
        "oi_ts": oi_ts,
        "oi_stale": oi_stale,
        "lot_size": int(lot_size),
        "call_wall": cw,
        "put_wall": pw,
        "flip": flip,
        "magnet": magnet,
        "spot": spot,
        "abs_gex_bucket": vr,
        "blast_tag": None if blast_safe else "ACTIVE",
        "dealer_sign_model": "short_call_short_put",
    }
    hard = decisive_gate(
        state="FIRE" if provisional == "FIRE" else provisional,
        contracts=contracts,
        risk=risk,
        evidence=evidence,
        context=context,
        hard_blocks=hard,
        strategy_key=strategy_key,
    )
    if "No trade" in str(name) or not contracts:
        hard.append("no_structure")

    short_c = next((c.strike for c in contracts if c.action == "SELL" and c.opt_type == "CE"), None)
    short_p = next((c.strike for c in contracts if c.action == "SELL" and c.opt_type == "PE"), None)
    struct_side = None
    for c in contracts:
        if c.action == "BUY":
            struct_side = c.opt_type
            break
    invalidation = {"rule": "corridor break, flip cross, or blast active"}
    structural = assess_structural_context(
        structural_map,
        spot=spot,
        side=struct_side,
        strike=float(contracts[0].strike) if contracts else None,
        short_call=short_c,
        short_put=short_p,
        strike_step=step,
        strategy_key=strategy_key,
    )
    opening = assess_opening_context(
        opening_watch,
        catalyst_risk_level=catalyst_risk_level,
        side=struct_side,
        market_open=market_open,
        mode="structure",
    )
    enter: EnterRule = "NOW_CLOSE"
    size, enter = _apply_structural_opening(
        evidence=evidence,
        soft=soft,
        hard=hard,
        invalidation=invalidation,
        context=context,
        structural=structural,
        opening=opening,
        size=size,
        enter=enter,
    )
    state = state_from_score(score, hard)
    state, size, thesis = apply_book_conflict_cap(
        levels=levels, state=state, size=size, soft=soft, thesis=thesis,
    )
    state, size, thesis = apply_spot_gap_cap(
        spot_gap=spot_gap, state=state, size=size, soft=soft, thesis=thesis,
    )
    if state == "HOLD" and hard:
        thesis = f"HOLD — {', '.join(hard)}. " + thesis

    return GoDecision(
        id=str(uuid.uuid4()),
        state=state,
        mode="structure",
        symbol=symbol.upper(),
        score=score,
        score_weights=weights,
        strategy_key=strategy_key,
        thesis=thesis[:280],
        evidence=evidence,
        soft_flags=soft,
        hard_blocks=hard,
        invalidation=invalidation,
        enter_rule=enter,
        size_tier=size if state != "HOLD" else "SCOUT",
        contracts=contracts,
        risk=risk,
        targets={
            "breakeven_low": risk.get("breakeven_low"),
            "breakeven_high": risk.get("breakeven_high"),
            "max_profit_inr": risk.get("max_profit_inr"),
        },
        context=context,
        sources={"structure_name": name, "alert_tape_headline": alert_headline},
        deep_links={"recommendations": "/?view=recommendations"},
        expires_at=_iso(_ist_now() + timedelta(minutes=10)),
        emitted_at=_iso(),
        strategy_type=strategy_type,
    )


def build_writer_decision(
    *,
    symbol: str,
    lot_size: int,
    strike_step: int,
    levels: Any,
    vol_regime: str,
    iv: float | None = None,
    rv: float | None = None,
    catalyst_clear: bool = True,
    tape_ok: bool = True,
    oi_ts: str | None = None,
    oi_stale: bool = False,
    blast_safe: bool = True,
    short_call: float | None = None,
    short_put: float | None = None,
    credit_call: float | None = None,
    credit_put: float | None = None,
    margin_est_inr: float | None = None,
    alert_headline: str | None = None,
    structural_map: dict | None = None,
    opening_watch: dict | None = None,
    catalyst_risk_level: str | None = None,
    market_open: bool = True,
    spot_gap: dict | None = None,
) -> GoDecision:
    weights = dict(WRITER_WEIGHTS)
    evidence: list[EvidenceItem] = []
    soft: list[str] = []
    hard: list[str] = []

    spot = float(getattr(levels, "spot", 0) or 0)
    cw = float(getattr(levels, "call_wall", 0) or 0)
    pw = float(getattr(levels, "put_wall", 0) or 0)
    flip = float(getattr(levels, "flip", 0) or 0)
    magnet = float(getattr(levels, "magnet", 0) or 0)
    step = float(strike_step or 50)
    vr = (vol_regime or "mid").lower()

    opening = assess_opening_context(
        opening_watch,
        catalyst_risk_level=catalyst_risk_level,
        side=None,
        market_open=market_open,
        mode="writer",
    )
    if opening_watch is not None or catalyst_risk_level is not None:
        catalyst_clear = bool(catalyst_clear) and bool(opening.get("catalyst_clear", True))

    if spot <= 0:
        hard.append("placeholder_or_missing_spot")
    if oi_stale:
        hard.append("stale_oi")
    if not catalyst_clear:
        hard.append("high_shock_catalyst")
    if not blast_safe:
        hard.append("blast_active_near_short")

    calm = vr == "calm"
    evidence.append(
        _ev("abs_gex_calm", "Calm |GEX| bucket", vr, "calm", calm, weights["abs_gex_calm"], "structures.suggest")
    )
    iv_v = float(iv) if iv is not None else None
    rv_v = float(rv) if rv is not None else None
    iv_rv = (iv_v - rv_v) if (iv_v is not None and rv_v is not None) else None
    iv_ok = bool(iv_rv is not None and iv_rv > 0)
    evidence.append(
        _ev("iv_rv", "IV − RV edge", None if iv_rv is None else round(iv_rv, 2), "> 0", iv_ok, weights["iv_rv"], "realized_vol")
    )

    # default shorts one step beyond walls
    sc = float(short_call) if short_call is not None else (cw + step if cw else 0)
    sp = float(short_put) if short_put is not None else (pw - step if pw else 0)
    shared = _shared_gamma_strike(pw, cw, step)
    if shared:
        soft.append("shared_gamma_strike")
    # Shared peak: both legs must sit outside the single strike; put short above it fails.
    dist_ok = (sc > cw and sp < pw) if (cw and pw and not shared) else False
    evidence.append(
        _ev(
            "distance_beyond_walls",
            "Shorts beyond walls",
            {"short_call": sc, "short_put": sp, "cw": cw, "pw": pw, "shared_gamma": shared},
            "beyond call/put concentration" if not shared else "shared gamma strike — no two-sided beyond",
            dist_ok,
            weights["distance_beyond_walls"],
            "gex.levels",
        )
    )
    evidence.append(
        _ev("catalyst_clear", "Catalyst clear", catalyst_clear, "not HIGH_SHOCK", catalyst_clear, weights["catalyst_clear"], "market_intelligence")
    )
    evidence.append(
        _ev("tape_ok", "Tape not breaking walls", tape_ok, "no continuation through wall", tape_ok, weights["tape_ok"], "sentinel")
    )

    score = _clamp(
        weights["abs_gex_calm"] * (100.0 if calm else 25.0)
        + weights["iv_rv"] * (100.0 if iv_ok else (50.0 if iv_rv is None else 10.0))
        + weights["distance_beyond_walls"] * (100.0 if dist_ok else 20.0)
        + weights["catalyst_clear"] * (100.0 if catalyst_clear else 0.0)
        + weights["tape_ok"] * (100.0 if tape_ok else 20.0)
    )

    contracts: list[GoLeg] = []
    if sc > 0:
        contracts.append(GoLeg(action="SELL", opt_type="CE", strike=sc, ltp=credit_call))
    if sp > 0:
        contracts.append(GoLeg(action="SELL", opt_type="PE", strike=sp, ltp=credit_put))
    for leg in contracts:
        if magnet and abs(leg.strike - magnet) < step * 0.5:
            hard.append("short_on_magnet")

    credit = (float(credit_call or 0) + float(credit_put or 0)) or None
    risk = {
        "max_loss_inr": None,
        "margin_est_inr": margin_est_inr,
        "credit_or_debit": credit,
        "iv_rv": iv_rv,
    }
    thesis = (
        f"Write beyond walls. IV−RV {iv_rv:+.1f}." if iv_rv is not None else "Write beyond walls when calm."
    )
    if not calm:
        thesis = "Not calm |GEX| — new naked shorts suppressed."

    provisional = state_from_score(score, [])
    context = {
        "oi_ts": oi_ts,
        "oi_stale": oi_stale,
        "lot_size": int(lot_size),
        "call_wall": cw,
        "put_wall": pw,
        "flip": flip,
        "magnet": magnet,
        "spot": spot,
        "abs_gex_bucket": vr,
        "blast_tag": None if blast_safe else "ACTIVE",
        "dealer_sign_model": "short_call_short_put",
    }
    hard = decisive_gate(
        state="FIRE" if provisional == "FIRE" else provisional,
        contracts=contracts,
        risk=risk,
        evidence=evidence,
        context=context,
        hard_blocks=hard,
        strategy_key="WRITE_OTM",
    )
    invalidation = {"rule": "wall shift inside short, blast active, or CVD break through wall"}
    structural = assess_structural_context(
        structural_map,
        spot=spot,
        short_call=sc if sc > 0 else None,
        short_put=sp if sp > 0 else None,
        strike_step=step,
        strategy_key="WRITE_OTM",
    )
    size: SizeTier = "FULL" if provisional == "FIRE" else "SCOUT"
    enter: EnterRule = "NOW_CLOSE"
    size, enter = _apply_structural_opening(
        evidence=evidence,
        soft=soft,
        hard=hard,
        invalidation=invalidation,
        context=context,
        structural=structural,
        opening=opening if (opening_watch is not None or catalyst_risk_level is not None) else None,
        size=size,
        enter=enter,
    )
    state = state_from_score(score, hard)
    state, size, thesis = apply_book_conflict_cap(
        levels=levels, state=state, size=size, soft=soft, thesis=thesis,
    )
    state, size, thesis = apply_spot_gap_cap(
        spot_gap=spot_gap, state=state, size=size, soft=soft, thesis=thesis,
    )
    if state == "HOLD" and hard:
        thesis = f"HOLD — {', '.join(hard)}. " + thesis
    if state != "FIRE":
        size = "SCOUT"

    return GoDecision(
        id=str(uuid.uuid4()),
        state=state,
        mode="writer",
        symbol=symbol.upper(),
        score=score,
        score_weights=weights,
        strategy_key="WRITE_OTM",
        thesis=thesis[:280],
        evidence=evidence,
        soft_flags=soft,
        hard_blocks=hard,
        invalidation=invalidation,
        enter_rule=enter,
        size_tier=size,
        contracts=contracts,
        risk=risk,
        targets={},
        context=context,
        sources={"alert_tape_headline": alert_headline},
        deep_links={"analytics": "/?view=analytics"},
        expires_at=_iso(_ist_now() + timedelta(minutes=10)),
        emitted_at=_iso(),
        strategy_type="NAKED_SHORT",
    )


def rank_feed(decisions: list[GoDecision]) -> list[GoDecision]:
    order = {"FIRE": 0, "SCOUT": 1, "HOLD": 2}
    return sorted(decisions, key=lambda d: (order.get(d.state, 9), -d.score))


def structure_economics(
    contracts: list[GoLeg],
    lot_size: int,
) -> dict:
    """Net credit/debit, wing widths, breakevens, max loss/profit in ₹.

    Uses leg LTPs when present. Missing LTP → economics partial (widths only).
    Hand-checkable: iron condor / vertical / long strangle.
    """
    lot = int(lot_size or 0)
    if not contracts or lot <= 0:
        return {}

    priced = all(c.ltp is not None and float(c.ltp) >= 0 for c in contracts)
    net_pts = 0.0
    if priced:
        for c in contracts:
            px = float(c.ltp or 0)
            net_pts += px if c.action == "SELL" else -px

    calls = [c for c in contracts if c.opt_type.startswith("C")]
    puts = [c for c in contracts if c.opt_type.startswith("P")]
    short_calls = sorted([c for c in calls if c.action == "SELL"], key=lambda x: x.strike)
    long_calls = sorted([c for c in calls if c.action == "BUY"], key=lambda x: x.strike)
    short_puts = sorted([c for c in puts if c.action == "SELL"], key=lambda x: x.strike)
    long_puts = sorted([c for c in puts if c.action == "BUY"], key=lambda x: x.strike)

    call_width = put_width = None
    if short_calls and long_calls:
        call_width = abs(float(long_calls[-1].strike) - float(short_calls[0].strike))
    if short_puts and long_puts:
        put_width = abs(float(short_puts[-1].strike) - float(long_puts[0].strike))

    out: dict[str, Any] = {
        "credit_or_debit": round(net_pts, 2) if priced else None,
        "call_width": call_width,
        "put_width": put_width,
    }

    if not priced:
        # Width-only max loss (credit unknown) — conservative wing * lot
        wing = max([w for w in (call_width, put_width) if w is not None], default=None)
        if wing is not None:
            out["max_loss_inr"] = round(float(wing) * lot, 0)
        return out

    credit = net_pts  # >0 credit, <0 debit
    wing = max([w for w in (call_width, put_width) if w is not None], default=None)

    if credit >= 0 and wing is not None:
        # Short premium defined-risk
        max_profit = credit * lot
        max_loss = max(wing - credit, 0.0) * lot
        out["max_profit_inr"] = round(max_profit, 0)
        out["max_loss_inr"] = round(max_loss, 0)
        if short_calls:
            out["breakeven_high"] = round(float(short_calls[0].strike) + credit, 1)
        if short_puts:
            out["breakeven_low"] = round(float(short_puts[-1].strike) - credit, 1)
    elif credit < 0:
        # Long premium — max loss is debit paid
        debit = abs(credit)
        out["max_loss_inr"] = round(debit * lot, 0)
        out["max_profit_inr"] = None  # uncapped / width-limited separately
        if long_calls and not short_calls:
            # long call only or strangle — BE ≈ strike + debit for single; skip multi
            if len(contracts) == 1:
                out["breakeven_high"] = round(float(long_calls[0].strike) + debit, 1)
        if long_puts and not short_puts and len(contracts) == 1:
            out["breakeven_low"] = round(float(long_puts[0].strike) - debit, 1)
        if long_calls and short_calls and call_width is not None:
            # debit call spread
            out["max_profit_inr"] = round(max(call_width - debit, 0.0) * lot, 0)
            out["breakeven_high"] = round(float(long_calls[0].strike) + debit, 1)
        if long_puts and short_puts and put_width is not None:
            out["max_profit_inr"] = round(max(put_width - debit, 0.0) * lot, 0)
            out["breakeven_low"] = round(float(long_puts[-1].strike) - debit, 1)

    return out


def evaluate_trail(
    *,
    entry_ltp: float,
    mark_ltp: float,
    arm_pct: float = 0.20,
    lock_pct_of_entry: float = 0.10,
    peak_ltp: float | None = None,
    prior_stop: float | None = None,
    giveback_pct_from_peak: float = 0.25,
) -> dict:
    """Directional premium trail with ratchet (B5).

    Arms after +arm_pct from entry (default 20% — 2-Dec losers peaked 8–23%
    and never armed at 30%). Floor lock = entry*(1+lock). Once armed the stop
    ratchets with the peak: max(floor, peak*(1−giveback), prior_stop).

    11 Nov Sensex VANNA −₹3.2k: entry ~398, MFE +328 (peak ~726), fixed stop
    stuck at entry*1.10 (~438) then settled through the stop at ~241. Ratchet +
    fill-at-stop in ``mark_open`` are the fix.

    Example: entry 72, arm 20% → arm at 86.4; floor lock 10% → 79.2. Peak 120 →
    stop max(79.2, 120*0.75)=90.
    """
    entry = float(entry_ltp or 0)
    mark = float(mark_ltp or 0)
    if entry <= 0:
        return {
            "armed": False,
            "pnl_pct": None,
            "trail_stop": None,
            "stopped": False,
            "reason": "no_entry",
        }
    peak = max(entry, mark, float(peak_ltp) if peak_ltp is not None else mark)
    pnl_pct = (mark - entry) / entry
    peak_pnl = (peak - entry) / entry
    # Compare in premium space so entry*1.20 float noise cannot miss the arm tick
    # (Bugbot: peak_pnl >= arm_pct failed at exactly +20% on 398.3).
    arm_ltp = entry * (1.0 + float(arm_pct))
    armed = bool(prior_stop is not None) or peak + 1e-9 >= arm_ltp
    floor_stop = entry * (1.0 + float(lock_pct_of_entry))
    peak_stop = peak * (1.0 - float(giveback_pct_from_peak))
    trail_stop = None
    if armed:
        candidates = [floor_stop, peak_stop]
        if prior_stop is not None:
            try:
                candidates.append(float(prior_stop))
            except (TypeError, ValueError):
                pass
        trail_stop = round(max(candidates), 2)
    stopped = bool(armed and trail_stop is not None and mark <= float(trail_stop))
    return {
        "armed": armed,
        "pnl_pct": round(pnl_pct * 100.0, 1),
        "trail_stop": trail_stop,
        "stopped": stopped,
        "arm_pct": arm_pct,
        "lock_pct_of_entry": lock_pct_of_entry,
        "giveback_pct_from_peak": giveback_pct_from_peak,
        "peak_ltp": round(peak, 2),
    }


def update_excursion(
    *,
    entry_premium: float,
    mark_premium: float,
    mfe: float | None,
    mae: float | None,
) -> tuple[float, float]:
    """Update max favorable / adverse excursion in premium points from entry."""
    entry = float(entry_premium or 0)
    mark = float(mark_premium or 0)
    fav = mark - entry
    adv = entry - mark
    mfe_v = float(mfe) if mfe is not None else 0.0
    mae_v = float(mae) if mae is not None else 0.0
    if fav > mfe_v:
        mfe_v = fav
    if adv > mae_v:
        mae_v = adv
    return round(mfe_v, 2), round(mae_v, 2)


def _intrinsic(spot: float, strike: float, opt_type: str) -> float:
    ot = str(opt_type or "").upper()
    s, k = float(spot), float(strike)
    if ot.startswith("C"):
        return max(0.0, s - k)
    if ot.startswith("P"):
        return max(0.0, k - s)
    return 0.0


def _net_credit_pts(contracts: list[GoLeg]) -> float | None:
    if not contracts or any(c.ltp is None for c in contracts):
        return None
    net = 0.0
    for c in contracts:
        px = float(c.ltp or 0)
        net += px if str(c.action).upper() == "SELL" else -px
    return round(net, 2)


def structure_payoff_curve(
    contracts: list[GoLeg],
    *,
    lot_size: int,
    spot: float | None = None,
    n_points: int = 41,
    pad_steps: int = 4,
    strike_step: float = 50.0,
) -> dict:
    """Expiry P&L curve in ₹ for multi-leg GO. Hand-checkable on verticals/IC.

    pnl_inr(S) = (credit_or_debit + Σ BUY intrinsic − Σ SELL intrinsic) × lot
    """
    lot = int(lot_size or 0)
    if not contracts or lot <= 0:
        return {"points": [], "spot": spot, "credit_or_debit": None}

    strikes = [float(c.strike) for c in contracts]
    step = float(strike_step or 50.0)
    lo = min(strikes) - pad_steps * step
    hi = max(strikes) + pad_steps * step
    if spot is not None and float(spot) > 0:
        lo = min(lo, float(spot) - pad_steps * step)
        hi = max(hi, float(spot) + pad_steps * step)
    n = max(5, int(n_points))
    credit = _net_credit_pts(contracts)
    credit_v = float(credit) if credit is not None else 0.0

    points = []
    for i in range(n):
        s = lo + (hi - lo) * (i / (n - 1))
        intrinsic_net = 0.0
        for c in contracts:
            inn = _intrinsic(s, c.strike, c.opt_type)
            if str(c.action).upper() == "BUY":
                intrinsic_net += inn
            else:
                intrinsic_net -= inn
        pnl_pts = credit_v + intrinsic_net
        points.append({
            "spot": round(s, 1),
            "pnl_pts": round(pnl_pts, 2),
            "pnl_inr": round(pnl_pts * lot, 0),
        })

    be_crossings = []
    for a, b in zip(points, points[1:]):
        if a["pnl_pts"] == 0:
            be_crossings.append(a["spot"])
        elif a["pnl_pts"] * b["pnl_pts"] < 0:
            # linear interpolate
            t = abs(a["pnl_pts"]) / (abs(a["pnl_pts"]) + abs(b["pnl_pts"]))
            be_crossings.append(round(a["spot"] + t * (b["spot"] - a["spot"]), 1))

    return {
        "points": points,
        "spot": float(spot) if spot is not None else None,
        "credit_or_debit": credit,
        "breakevens": be_crossings,
        "max_pnl_inr": max((p["pnl_inr"] for p in points), default=None),
        "min_pnl_inr": min((p["pnl_inr"] for p in points), default=None),
        "lot_size": lot,
    }


def net_greeks(
    contracts: list[GoLeg],
    *,
    spot: float,
    lot_size: int,
    iv: float | None = None,
    dte_days: float = 3.0,
    r: float = 0.065,
) -> dict:
    """Signed net Black-76 Greeks for the package (BUY +, SELL −), × lot.

    IV is decimal and required. Missing IV → empty (never default 0.14).
    Missing LTP does not block Greek calc. VERIFY: F≈spot proxy.
    """
    from target_engine.pricer import greeks as bs_greeks

    lot = int(lot_size or 0)
    s = float(spot or 0)
    if not contracts or lot <= 0 or s <= 0 or iv is None or float(iv) <= 0:
        return {}
    T = max(float(dte_days) / 365.0, 1e-4)
    sigma = float(iv) if float(iv) < 1.5 else float(iv) / 100.0
    sigma = max(sigma, 0.05)

    tot = {"delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    per_leg = []
    for c in contracts:
        g = bs_greeks(s, float(c.strike), T, sigma, r=r, option_type=c.opt_type)
        sign = 1.0 if str(c.action).upper() == "BUY" else -1.0
        leg = {
            "action": c.action,
            "opt_type": c.opt_type,
            "strike": c.strike,
            "delta": round(sign * float(g.delta) * lot, 2),
            "gamma": round(sign * float(g.gamma) * lot, 4),
            "vega": round(sign * float(g.vega) * lot, 2),
            "theta": round(sign * float(g.theta) * lot, 2),
        }
        per_leg.append(leg)
        for k in tot:
            tot[k] += leg[k]

    credit = _net_credit_pts(contracts)
    return {
        "net": {k: round(v, 4 if k == "gamma" else 2) for k, v in tot.items()},
        "per_leg": per_leg,
        "lot_size": lot,
        "iv_used": round(sigma, 4),
        "dte_days": dte_days,
        "spot": s,
        "credit_or_debit": credit,
        "note": "F≈spot Black-76 proxy; not exchange SPAN",
    }


def mark_mtm(
    contracts: list[GoLeg],
    *,
    mark_ltps: dict[tuple[str, float], float] | None = None,
    lot_size: int,
    entry_credit: float | None = None,
) -> dict:
    """Multi-leg MTM vs entry credit/debit. mark_ltps keyed by (CE|PE, strike)."""
    lot = int(lot_size or 0)
    if not contracts or lot <= 0:
        return {}
    entry = entry_credit if entry_credit is not None else _net_credit_pts(contracts)
    marks: list[GoLeg] = []
    for c in contracts:
        px = c.ltp
        if mark_ltps:
            key = (str(c.opt_type).upper(), float(c.strike))
            alt = (str(c.opt_type).upper()[:1], float(c.strike))
            if key in mark_ltps:
                px = mark_ltps[key]
            elif alt in mark_ltps:
                px = mark_ltps[alt]
        marks.append(GoLeg(c.action, c.opt_type, c.strike, ltp=px))
    mark_net = _net_credit_pts(marks)
    if entry is None or mark_net is None:
        return {"entry_credit": entry, "mark_credit": mark_net, "pnl_pts": None, "pnl_inr": None}
    # Short credit: profit when mark_net falls; long debit: profit when mark_net rises (more neg → wait)
    # Unified with go_efficiency: pnl_pts = entry − mark for signed SELL−BUY net
    pnl_pts = float(entry) - float(mark_net)
    return {
        "entry_credit": entry,
        "mark_credit": mark_net,
        "pnl_pts": round(pnl_pts, 2),
        "pnl_inr": round(pnl_pts * lot, 0),
        "pct_of_credit": (
            round(100.0 * pnl_pts / abs(float(entry)), 1) if entry else None
        ),
    }


def suggest_manage_actions(
    decision: dict | GoDecision,
    *,
    open_row: dict | None = None,
    strike_step: float = 50.0,
) -> list[dict]:
    """Stageable manage actions — never auto-execute. ₹ impact is estimate."""
    if isinstance(decision, GoDecision):
        d = decision.to_dict()
    else:
        d = dict(decision or {})
    mode = str(d.get("mode") or "")
    risk = d.get("risk") or {}
    contracts = d.get("contracts") or []
    step = float(strike_step or 50)
    actions: list[dict] = []

    if mode == "directional":
        actions.append({
            "action": "trail",
            "label": "Arm / refresh trail",
            "detail": "Trail after +30% premium; lock +10% of entry",
            "impact_note": "Journal note only until broker confirm",
        })
        actions.append({
            "action": "flatten",
            "label": "Flatten long",
            "detail": "Stage opposite SELL of current contract",
            "impact_note": "Closes paper GO; confirm at broker",
        })
    elif mode == "structure":
        actions.append({
            "action": "flatten",
            "label": "Flatten structure",
            "detail": "Stage reverse of all legs",
            "impact_note": f"Max loss ref ₹{risk.get('max_loss_inr') or '—'}",
        })
        # Widen short wing one step if IC / credit structure
        shorts = [c for c in contracts if str(c.get("action") if isinstance(c, dict) else c.action).upper() == "SELL"]
        if shorts:
            actions.append({
                "action": "roll_wing",
                "label": "Roll short wing +1 step",
                "detail": f"Nudge short strikes {step:.0f} pts further OTM",
                "impact_note": "Usually costs debit; stage only",
            })
        actions.append({
            "action": "adjust",
            "label": "Convert / tighten",
            "detail": "Stage defined-risk adjust (buy wing / roll)",
            "impact_note": "Uses current corridor; confirm fills",
        })
    elif mode == "writer":
        actions.append({
            "action": "hedge",
            "label": "Buy wing hedge",
            "detail": "Stage long wing one step beyond short",
            "impact_note": "Converts toward defined-risk; margin ↓ estimate",
        })
        actions.append({
            "action": "flatten",
            "label": "Flatten shorts",
            "detail": "Stage buy-to-close of short strikes",
            "impact_note": "Kill latency path — confirm at broker",
        })
        actions.append({
            "action": "roll_wing",
            "label": "Roll out / away",
            "detail": "Stage roll shorts further OTM or next expiry hint",
            "impact_note": "DTE roll when ≤7d (hint only)",
        })

    if open_row and open_row.get("trail_armed"):
        actions.insert(0, {
            "action": "trail",
            "label": "Trail armed — manage stop",
            "detail": f"Stop {open_row.get('trail_stop')} · MFE {open_row.get('mfe')} / MAE {open_row.get('mae')}",
            "impact_note": "Mark via /api/go/mark; flatten if hit",
        })

    # % max profit take for credit structures
    max_profit = risk.get("max_profit_inr")
    if open_row and max_profit and open_row.get("mfe") is not None and float(max_profit) > 0:
        # mfe is premium pts; rough % if credit known
        credit = risk.get("credit_or_debit")
        if credit and float(credit) > 0:
            pct = 100.0 * float(open_row["mfe"]) / float(credit)
            if pct >= 50:
                actions.insert(0, {
                    "action": "flatten",
                    "label": f"Take profit ~{pct:.0f}% of credit",
                    "detail": "MFE ≥ 50% of entry credit — consider flatten",
                    "impact_note": "Alert only; stage flatten to act",
                })

    return actions


def build_manage_legs(decision: dict, action: str, *, strike_step: float = 50.0) -> list[dict]:
    """Build opposite / hedge legs for staging. No broker send."""
    contracts = decision.get("contracts") or []
    step = float(strike_step or 50)
    act = str(action or "").lower()
    out: list[dict] = []

    if act == "flatten":
        for c in contracts:
            out.append({
                "action": "SELL" if str(c.get("action")).upper() == "BUY" else "BUY",
                "opt_type": c.get("opt_type"),
                "strike": c.get("strike"),
                "ltp": c.get("ltp"),
            })
    elif act == "hedge":
        for c in contracts:
            if str(c.get("action")).upper() != "SELL":
                continue
            ot = str(c.get("opt_type") or "").upper()
            k = float(c.get("strike") or 0)
            wing = k + step if ot.startswith("C") else k - step
            out.append({"action": "BUY", "opt_type": ot, "strike": wing, "ltp": None})
    elif act == "roll_wing":
        for c in contracts:
            if str(c.get("action")).upper() != "SELL":
                continue
            ot = str(c.get("opt_type") or "").upper()
            k = float(c.get("strike") or 0)
            new_k = k + step if ot.startswith("C") else k - step
            out.append({"action": "BUY", "opt_type": ot, "strike": k, "ltp": c.get("ltp")})  # close
            out.append({"action": "SELL", "opt_type": ot, "strike": new_k, "ltp": None})  # open further
    elif act == "adjust":
        # Buy missing wings one step beyond shorts
        return build_manage_legs(decision, "hedge", strike_step=step)
    elif act == "trail":
        return []  # trail is mark/state, not new legs
    return out


# --- Phase 3 helpers ---------------------------------------------------------

MTF_BOOST_MAX = 10.0  # soft points added to directional score (not a hard gate)


def multi_tf_confluence_boost(
    *,
    side: str,
    tf_leans: dict[str, str] | None = None,
) -> dict:
    """Soft score boost when 1m/5m/15m leans agree with the GO side.

    Not extra UI homework — evidence factor + small score add only.
    Leans: UP/DOWN/FLAT/NA. CE expects UP; PE expects DOWN.
    """
    side_u = str(side or "CE").upper()
    want = "UP" if side_u.startswith("C") else "DOWN"
    leans = tf_leans or {}
    keys = ["1m", "5m", "15m"]
    aligned = 0
    known = 0
    detail = {}
    for k in keys:
        lean = str(leans.get(k) or "NA").upper()
        detail[k] = lean
        if lean in ("UP", "DOWN"):
            known += 1
            if lean == want:
                aligned += 1
    if known == 0:
        return {"boost": 0.0, "aligned": 0, "known": 0, "want": want, "leans": detail, "pass": False}
    # 2/2 or 3/3 → full boost; 2/3 → partial; 1 → tiny
    if aligned >= 3 or (aligned == 2 and known == 2):
        boost = MTF_BOOST_MAX
    elif aligned == 2:
        boost = 6.0
    elif aligned == 1 and known >= 2:
        boost = 3.0
    else:
        boost = 0.0
    return {
        "boost": boost,
        "aligned": aligned,
        "known": known,
        "want": want,
        "leans": detail,
        "pass": aligned >= 2,
    }


def scenario_whatif(
    contracts: list[GoLeg],
    *,
    spot: float,
    lot_size: int,
    iv: float | None = None,
    dte_days: float = 3.0,
    shocks: list[float] | None = None,
    r: float = 0.065,
) -> dict:
    """Black-76 package MTM at spot shocks. shocks are fractional (e.g. -0.01, 0, +0.01).

    Returns pnl_inr vs entry credit (SELL−BUY) at each shock. VERIFY: F≈spot proxy.
    IV is required — never defaults to 0.14.
    """
    from target_engine.pricer import price as bs_price

    lot = int(lot_size or 0)
    s0 = float(spot or 0)
    if not contracts or lot <= 0 or s0 <= 0 or iv is None or float(iv) <= 0:
        return {"scenarios": [], "spot": s0, "error": "implied_vol_unavailable" if iv is None or (iv is not None and float(iv) <= 0) else None}
    entry = _net_credit_pts(contracts)
    entry_v = float(entry) if entry is not None else 0.0
    T = max(float(dte_days) / 365.0, 1e-4)
    sigma = float(iv) if float(iv) < 1.5 else float(iv) / 100.0
    sigma = max(sigma, 0.05)
    shock_list = shocks if shocks is not None else [-0.015, -0.01, -0.005, 0.0, 0.005, 0.01, 0.015]
    rows = []
    for sh in shock_list:
        s = s0 * (1.0 + float(sh))
        mark = 0.0
        for c in contracts:
            px = float(bs_price(s, float(c.strike), T, sigma, r=r, option_type=c.opt_type))
            mark += px if str(c.action).upper() == "SELL" else -px
        pnl_pts = entry_v - mark
        rows.append({
            "shock_pct": round(float(sh) * 100.0, 2),
            "spot": round(s, 1),
            "mark_credit": round(mark, 2),
            "pnl_pts": round(pnl_pts, 2),
            "pnl_inr": round(pnl_pts * lot, 0),
        })
    return {
        "spot": s0,
        "entry_credit": entry,
        "iv_used": round(sigma, 4),
        "dte_days": dte_days,
        "scenarios": rows,
        "note": "F≈spot Black-76 what-if; not a forecast",
    }


def book_side(
    *,
    strategy_key: str = "",
    contracts: list | None = None,
) -> str:
    """Coarse book side for conflict checks: bull | bear | neutral.

    Uses strategy_key tokens first, then leg vote (BUY CE / SELL PE → bull;
    BUY PE / SELL CE → bear). Multi-leg balanced books → neutral.
    """
    sk = str(strategy_key or "").upper()
    if any(t in sk for t in ("BULL", "CONTINUATION_BULL", "BREAK_UP", "CALL_BUY")):
        if "BEAR" not in sk and "PUT_BUY" not in sk:
            return "bull"
    if any(t in sk for t in ("BEAR", "CONTINUATION_BEAR", "BREAK_DOWN", "PUT_BUY")):
        if "BULL" not in sk:
            return "bear"
    vote = 0
    n = 0
    for c in contracts or []:
        if isinstance(c, dict):
            action = str(c.get("action") or "").upper()
            opt = str(c.get("opt_type") or "").upper()
        else:
            action = str(getattr(c, "action", "") or "").upper()
            opt = str(getattr(c, "opt_type", "") or "").upper()
        if not action or not opt:
            continue
        n += 1
        is_call = opt.startswith("C")
        if action == "BUY":
            vote += 1 if is_call else -1
        elif action == "SELL":
            vote += -1 if is_call else 1
    if n == 0:
        return "neutral"
    if vote > 0:
        return "bull"
    if vote < 0:
        return "bear"
    return "neutral"


def sides_conflict(a: str | None, b: str | None) -> bool:
    """True when one side is bull and the other bear (neutral never conflicts)."""
    sa = str(a or "neutral")
    sb = str(b or "neutral")
    return {sa, sb} == {"bull", "bear"}


def sides_same(a: str | None, b: str | None) -> bool:
    """True when both sides are the same directional book (bull/bull or bear/bear)."""
    sa = str(a or "neutral")
    sb = str(b or "neutral")
    return sa in ("bull", "bear") and sa == sb


def working_fire_advisory(
    *,
    strip_decision: dict,
    open_rows: list[dict],
) -> dict | None:
    """Sticky open-FIRE advisory when strip recomputes but paper books are still OPEN.

    Strip = may I take *new* risk. Open row = risk already taken — manage it.
    """
    if not open_rows:
        return None
    strip = strip_decision or {}
    strip_state = str(strip.get("state") or "HOLD")
    strip_sk = str(strip.get("strategy_key") or "")
    strip_side = book_side(
        strategy_key=strip_sk,
        contracts=strip.get("contracts") or [],
    )
    opens_out = []
    conflict_with = None
    for row in open_rows:
        decision = row.get("decision") if isinstance(row.get("decision"), dict) else {}
        if not decision and row.get("decision_json"):
            try:
                import json as _json
                decision = _json.loads(row["decision_json"] or "{}")
            except Exception:
                decision = {}
        sk = str(row.get("strategy_key") or decision.get("strategy_key") or "")
        contracts = decision.get("contracts") or row.get("contracts") or []
        side = book_side(strategy_key=sk, contracts=contracts)
        item = {
            "decision_id": row.get("decision_id"),
            "mode": row.get("mode"),
            "strategy_key": sk or "—",
            "side": side,
            "mfe": row.get("mfe"),
            "mae": row.get("mae"),
            "trail_armed": bool(row.get("trail_armed")),
            "unrealized_pnl_inr": row.get("unrealized_pnl_inr"),
        }
        opens_out.append(item)
        if strip_state == "FIRE" and sides_conflict(side, strip_side):
            conflict_with = item

    primary = opens_out[0]
    if conflict_with is not None:
        advisory = "conflict"
        message = (
            f"Working open · {conflict_with['strategy_key']} ({conflict_with['side']}) "
            f"conflicts with new FIRE {strip_sk or '—'} ({strip_side}) — "
            f"flatten or hedge before staging opposite"
        )
    elif strip_state in ("SCOUT", "HOLD"):
        advisory = "strip_softened"
        message = (
            f"Working FIRE · {primary['strategy_key']} · strip now {strip_state} — "
            f"manage open book, don't re-enter from the strip"
        )
    elif strip_state == "FIRE" and strip_sk and strip_sk != primary["strategy_key"]:
        advisory = "new_candidate"
        message = (
            f"Working open · {primary['strategy_key']} still LIVE · strip FIRE is "
            f"{strip_sk} — manage first book; stage second only if deliberate add"
        )
    else:
        advisory = "manage"
        message = (
            f"Working FIRE · {primary['strategy_key']} still OPEN — "
            f"manage by trail / invalidate / target; strip is new-risk only"
        )

    return {
        "advisory": advisory,
        "message": message,
        "strip_state": strip_state,
        "strip_strategy_key": strip_sk or None,
        "strip_side": strip_side,
        "open": opens_out,
        "open_count": len(opens_out),
    }


def fire_template_slice(
    events: list[dict],
    open_rows: list[dict] | None = None,
) -> dict:
    """Descriptive backtest-style slice of FIRE templates from efficiency ledger.

    Point-in-time: uses only recorded emit/stage/skip + open MFE/MAE. No look-ahead
    fill simulation beyond stored marks.
    """
    by_key: dict[str, dict] = {}
    for ev in events or []:
        if str(ev.get("state") or "") != "FIRE" and str(ev.get("event_type")) == "EMIT":
            continue
        key = str(ev.get("strategy_key") or "—")
        mode = str(ev.get("mode") or "")
        bucket = by_key.setdefault(key, {
            "strategy_key": key,
            "mode": mode,
            "emit_fire": 0,
            "staged": 0,
            "skipped": 0,
        })
        et = str(ev.get("event_type") or "")
        if et == "EMIT" and str(ev.get("state")) == "FIRE":
            bucket["emit_fire"] += 1
            if not bucket.get("mode"):
                bucket["mode"] = mode
        elif et == "STAGE":
            bucket["staged"] += 1
        elif et == "SKIP":
            bucket["skipped"] += 1

    mfe_by: dict[str, list[float]] = {}
    mae_by: dict[str, list[float]] = {}
    for row in open_rows or []:
        sk = str(row.get("strategy_key") or "—")
        mfe_by.setdefault(sk, []).append(float(row.get("mfe") or 0))
        mae_by.setdefault(sk, []).append(float(row.get("mae") or 0))

    templates = []
    for key, b in by_key.items():
        mfes = mfe_by.get(key) or []
        maes = mae_by.get(key) or []
        avg_mfe = round(sum(mfes) / len(mfes), 2) if mfes else None
        avg_mae = round(sum(maes) / len(maes), 2) if maes else None
        edge = (
            round(avg_mfe / avg_mae, 2)
            if avg_mfe is not None and avg_mae and avg_mae > 0
            else None
        )
        templates.append({
            **b,
            "stage_rate": round(b["staged"] / b["emit_fire"], 3) if b["emit_fire"] else None,
            "avg_mfe": avg_mfe,
            "avg_mae": avg_mae,
            "edge_ratio": edge,
            "n_marked": len(mfes),
        })
    templates.sort(key=lambda x: (-(x["emit_fire"]), x["strategy_key"]))
    return {
        "templates": templates,
        "fire_emits": sum(t["emit_fire"] for t in templates),
        "staged": sum(t["staged"] for t in templates),
        "skipped": sum(t["skipped"] for t in templates),
    }


def unusual_oi_volume_flag(
    *,
    strike: float,
    oi: float | None,
    volume: float | None,
    median_oi: float | None,
    median_vol: float | None,
    oi_mult: float = 2.5,
    vol_mult: float = 3.0,
) -> dict:
    """Evidence helper: strike OI/volume unusual vs session median (soft factor)."""
    oi_v = float(oi) if oi is not None else None
    vol_v = float(volume) if volume is not None else None
    moi = float(median_oi) if median_oi not in (None, 0) else None
    mvol = float(median_vol) if median_vol not in (None, 0) else None
    oi_flag = bool(oi_v is not None and moi and oi_v >= oi_mult * moi)
    vol_flag = bool(vol_v is not None and mvol and vol_v >= vol_mult * mvol)
    return {
        "strike": float(strike),
        "oi": oi_v,
        "volume": vol_v,
        "oi_unusual": oi_flag,
        "vol_unusual": vol_flag,
        "pass": oi_flag or vol_flag,
        "detail": (
            f"OI×{oi_v / moi:.1f}" if oi_flag and moi else
            (f"Vol×{vol_v / mvol:.1f}" if vol_flag and mvol else "normal")
        ),
    }

"""Strike S/R fade ideas → paper trades for efficiency measurement.

Locked rules (cash wick-reject levels only):
  - Fade the level: R (upper) → BUY PE; S (lower) → BUY CE at the S/R strike.
  - Spot invalidation = one strike against the fade
      R/PE: strike + step (5m close above)
      S/CE: strike − step (5m close below)
  - Spot target = two strikes toward the originating side
      R/PE: strike − 2×step ; S/CE: strike + 2×step
  - Option target ≈ 1.5× entry; option SL display ≈ 0.5× entry (stop is spot inval).
  - Max loss ₹ = entry × lot (shown before paper opens).
  - Auto paper is measurement-only (exit_by=STRIKE_SR_ENGINE). No broker send.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

import config
from data.journal import strike_sr_store as store
from data.journal import store as journal_store

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
EXIT_BY = "STRIKE_SR_ENGINE"
NEAR_STEPS = 1.5  # enter only when spot is within this many steps of the level
TARGET_STEPS = 2.0
OPT_TARGET_MULT = 1.5
OPT_SL_MULT = 0.5
# No new fade this close to the cash close: it cannot reach a 2-strike target in session.
MINT_CUTOFF_BEFORE_CLOSE_MIN = 5
TIER_RANK = {"PROMOTE": 1, "GOLD": 2, "GOLD+": 3}

_AUTO_LOCK = threading.Lock()
_PAPER_LOCK = threading.Lock()
# Short TTL so multi-worker toggles converge without forever-stale process cache.
_AUTO_PAPER_CACHE: bool | None = None
_AUTO_PAPER_CACHE_AT: float = 0.0
_AUTO_PAPER_TTL_S = 2.0


def is_auto_paper_enabled() -> bool:
    global _AUTO_PAPER_CACHE, _AUTO_PAPER_CACHE_AT
    import time

    now = time.monotonic()
    with _AUTO_LOCK:
        if _AUTO_PAPER_CACHE is not None and (now - _AUTO_PAPER_CACHE_AT) < _AUTO_PAPER_TTL_S:
            return bool(_AUTO_PAPER_CACHE)
    try:
        val = bool(store.get_pref("auto_paper", default=True))
    except Exception:
        val = True
    with _AUTO_LOCK:
        _AUTO_PAPER_CACHE = val
        _AUTO_PAPER_CACHE_AT = time.monotonic()
        return bool(_AUTO_PAPER_CACHE)


def set_auto_paper_enabled(enabled: bool) -> bool:
    global _AUTO_PAPER_CACHE, _AUTO_PAPER_CACHE_AT
    import time

    val = bool(enabled)
    try:
        store.set_pref("auto_paper", val)
    except Exception:
        log.debug("strike_sr auto_paper pref persist failed", exc_info=True)
    with _AUTO_LOCK:
        _AUTO_PAPER_CACHE = val
        _AUTO_PAPER_CACHE_AT = time.monotonic()
    return val


def _now_ist() -> datetime:
    return datetime.now(IST)


def mint_block_reason(symbol: str, strike: float, opt_type: str) -> str | None:
    """Why a NEW fade idea must not be minted now, else None.

    - ``after_mint_cutoff``: within ``MINT_CUTOFF_BEFORE_CLOSE_MIN`` of the cash close.
    - ``opposite_idea_in_box``: an ACTIVE opposite-side idea sits within one strike.
      An R-PE and an S-CE inside one box are a long strangle, not two fades.
    """
    from data.session_calendar import clock_for

    now = _now_ist()
    t_min = now.hour * 60 + now.minute
    if t_min >= int(clock_for(now.date()).cash_close_min) - MINT_CUTOFF_BEFORE_CLOSE_MIN:
        return "after_mint_cutoff"
    step = _step(symbol)
    for other in store.list_ideas(symbol, session_date="today", status="ACTIVE", limit=50):
        if str(other.get("opt_type") or "").upper() == opt_type.upper():
            continue
        if abs(float(other.get("sr_strike") or 0) - float(strike)) <= step:
            return "opposite_idea_in_box"
    return None


def _step(symbol: str) -> int:
    idx = config.get_index(symbol)
    step = int(getattr(idx, "strike_step", 0) or 0)
    if step <= 0:
        raise ValueError(f"No strike step for {symbol}")
    return step


def _lot(symbol: str) -> int:
    idx = config.get_index(symbol)
    lot = int(getattr(idx, "lot_size", 0) or 0)
    if lot <= 0:
        raise ValueError(f"No lot size for {symbol}")
    return lot


def _idea_id(symbol: str, strike: float, kind: str, session_date: str) -> str:
    return f"sri_{session_date.replace('-', '')}_{symbol}_{int(strike)}_{kind}"


def levels_for_fade(level: dict[str, Any], *, spot: float, step: int) -> dict[str, float]:
    """Map an S/R level to spot entry / target / 1-strike-against invalidation."""
    strike = float(level["strike"])
    kind = str(level.get("kind") or "").lower()
    side = str(level.get("side") or "").upper()
    if kind == "upper" or side == "R":
        # Fade resistance → long put; break = close through one strike above
        return {
            "spot_entry": float(spot),
            "spot_target": strike - TARGET_STEPS * step,
            "spot_invalidation": strike + step,
        }
    # Fade support → long call; break = close through one strike below
    return {
        "spot_entry": float(spot),
        "spot_target": strike + TARGET_STEPS * step,
        "spot_invalidation": strike - step,
    }


def opt_side_for_level(level: dict[str, Any]) -> str:
    kind = str(level.get("kind") or "").lower()
    side = str(level.get("side") or "").upper()
    if kind == "upper" or side == "R":
        return "PE"
    return "CE"


def _resolve_option_ltp(symbol: str, strike: float, opt_type: str) -> float | None:
    try:
        from analytics.sentinel_recommendations import _resolve_option_entry_ltp

        return _resolve_option_entry_ltp(symbol, strike, opt_type)
    except Exception:
        log.debug("strike_sr option ltp failed", exc_info=True)
        return None


def _expiry_tag(symbol: str) -> str:
    try:
        from analytics.sentinel_recommendations import _resolve_contract_context

        ctx = _resolve_contract_context(symbol)
        if ctx:
            return str(ctx.get("expiry_tag") or ctx.get("expiry") or "")
    except Exception:
        pass
    return ""


def build_idea_from_level(
    level: dict[str, Any],
    *,
    spot: float,
    force: bool = False,
) -> dict[str, Any] | None:
    """Build a fade idea when spot is near an active promoted level."""
    if spot <= 0:
        return None
    sym = config.index_key(str(level.get("symbol") or ""))
    if not sym:
        return None
    if str(level.get("status") or "active").lower() != "active":
        return None
    step = _step(sym)
    strike = float(level["strike"])
    dist_steps = abs(float(spot) - strike) / step
    if not force and dist_steps > NEAR_STEPS:
        return None

    opt_type = opt_side_for_level(level)
    levels = levels_for_fade(level, spot=spot, step=step)
    entry = _resolve_option_ltp(sym, strike, opt_type)
    if entry is None or entry <= 0:
        return None

    lot = _lot(sym)
    session_date = str(level.get("session_date") or datetime.now(IST).strftime("%Y-%m-%d"))
    idea_id = _idea_id(sym, strike, str(level.get("kind") or "x"), session_date)
    max_loss = round(entry * lot, 2)
    return {
        "idea_id": idea_id,
        "symbol": sym,
        "sr_strike": strike,
        "kind": str(level.get("kind") or ""),
        "sr_side": str(level.get("side") or ""),
        "tier": str(level.get("tier") or "PROMOTE"),
        "opt_type": opt_type,
        "opt_strike": strike,
        "status": "ACTIVE",
        "session_date": session_date,
        "spot_entry": round(levels["spot_entry"], 2),
        "spot_target": round(levels["spot_target"], 2),
        "spot_invalidation": round(levels["spot_invalidation"], 2),
        "option_entry": round(entry, 2),
        "option_target": round(entry * OPT_TARGET_MULT, 2),
        "option_sl": round(max(0.05, entry * OPT_SL_MULT), 2),
        "max_loss_inr": max_loss,
        "lot_size": lot,
        "expiry": _expiry_tag(sym),
        "current_ltp": round(entry, 2),
        "current_spot": round(spot, 2),
        "pnl_pts": 0.0,
        "meta": {
            "thesis": "fade_wick_reject",
            "near_steps": round(dist_steps, 2),
            "reject_count": int(level.get("reject_count") or 0),
            "inval_rule": "1-strike against on completed 5m close",
            "target_rule": f"{TARGET_STEPS:g}-strike toward origin",
        },
    }


def _open_paper(
    idea: dict[str, Any],
    *,
    force: bool = False,
    fill_ltp: float | None = None,
    fill_spot: float | None = None,
) -> str | None:
    """Open the paper leg. ``fill_*`` override the frozen mint fill for a late attach."""
    if not force and not is_auto_paper_enabled():
        return None
    fill_px = float(fill_ltp) if fill_ltp and fill_ltp > 0 else float(idea["option_entry"])
    fill_sp = float(fill_spot) if fill_spot and fill_spot > 0 else float(idea["spot_entry"])
    with _PAPER_LOCK:
        sym = idea["symbol"]
        strike = float(idea["opt_strike"])
        opt_type = idea["opt_type"]
        today = datetime.now(IST).strftime("%Y-%m-%d")
        for t in journal_store.list_open_trades(sym):
            if t.exit_by != EXIT_BY or not str(t.entry_ts).startswith(today):
                continue
            leg = (t.legs or [{}])[0]
            if float(leg.get("strike") or 0) == strike and str(leg.get("type") or "").upper() == opt_type:
                return t.trade_id
        try:
            pt = journal_store.open_trade(
                symbol=sym,
                strategy_name=(
                    f"StrikeSR {idea.get('tier')} {int(strike)}{opt_type} "
                    f"fade-{idea.get('sr_side')}"
                ),
                legs=[{
                    "action": "BUY",
                    "type": opt_type,
                    "strike": strike,
                    "ltp": fill_px,
                    "expiry": idea.get("expiry") or "",
                }],
                entry_spot=fill_sp,
                entry_levels={
                    "spot": fill_sp,
                    "spot_target": float(idea["spot_target"]),
                    "spot_invalidation": float(idea["spot_invalidation"]),
                    "option_target": float(idea["option_target"]),
                    "option_sl": float(idea["option_sl"]),
                    "sr_strike": float(idea["sr_strike"]),
                    "sr_tier": idea.get("tier"),
                    "sr_kind": idea.get("kind"),
                },
                entry_regime={
                    "strategy": "STRIKE_SR",
                    "thesis": "fade_wick_reject",
                    "tier": idea.get("tier"),
                    "reject_count": (idea.get("meta") or {}).get("reject_count"),
                },
                entry_net_premium=-fill_px,
                lot_size=int(idea.get("lot_size") or _lot(sym)),
                notes=(
                    f"Strike S/R fade {idea['idea_id']}. "
                    f"Tgt spot {idea['spot_target']}, inval {idea['spot_invalidation']} "
                    f"(1-strike against). Max loss ₹{idea.get('max_loss_inr')}"
                ),
                exit_by=EXIT_BY,
                strategy_type="STRIKE_SR",
            )
            return pt.trade_id
        except Exception as err:
            log.warning("Strike S/R paper open failed: %s", err)
            return None


def mint_idea_for_level(
    level: dict[str, Any],
    *,
    spot: float,
    open_paper: bool | None = None,
) -> dict[str, Any] | None:
    """Persist a fade idea (and optionally auto-open paper) for a promoted level.

    First mint freezes entry / target / inval / option levels for the study.
    Later 5m passes only refresh marks and may attach a missing paper row —
    they must not rewrite the frozen fill used for efficiency.
    """
    sym = config.index_key(str(level.get("symbol") or ""))
    if not sym:
        return None
    session_date = str(level.get("session_date") or datetime.now(IST).strftime("%Y-%m-%d"))
    idea_id = _idea_id(sym, float(level["strike"]), str(level.get("kind") or "x"), session_date)
    existing = store.get_idea(idea_id)
    if existing and str(existing.get("status") or "").upper() != "ACTIVE":
        # Already settled today — do not re-open
        return existing

    want_paper = is_auto_paper_enabled() if open_paper is None else bool(open_paper)

    if existing and str(existing.get("status") or "").upper() == "ACTIVE":
        # Freeze study fill: marks + live meta only; optional late paper attach.
        # ``tier`` and ``meta.reject_count`` stay as minted — a later reject must not
        # relabel the entry (tier stats would carry look-ahead).
        curr = _resolve_option_ltp(sym, float(existing["opt_strike"]), str(existing["opt_type"]))
        entry = float(existing.get("option_entry") or 0)
        disp = float(curr) if curr and curr > 0 else float(existing.get("current_ltp") or entry)
        pnl = round(disp - entry, 2) if entry > 0 else 0.0
        pt_id = existing.get("paper_trade_id")
        if want_paper and not pt_id and mint_block_reason(
            sym, float(existing["sr_strike"]), str(existing["opt_type"]),
        ) != "after_mint_cutoff" and curr and curr > 0:
            # Late attach fills at the premium and spot seen now, never the frozen
            # mint fill from earlier in the session.
            pt_id = _open_paper(
                existing, force=False, fill_ltp=float(curr),
                fill_spot=float(spot) if spot > 0 else None,
            )
        meta = dict(existing.get("meta") or {}) if isinstance(existing.get("meta"), dict) else {}
        if level.get("reject_count") is not None:
            meta["reject_count_now"] = int(level.get("reject_count") or 0)
        if level.get("tier"):
            meta["tier_now"] = str(level.get("tier"))
        store.update_idea_outcome(
            idea_id,
            status="ACTIVE",
            current_ltp=disp,
            current_spot=float(spot) if spot > 0 else float(existing.get("current_spot") or 0),
            pnl_pts=pnl,
            paper_trade_id=pt_id if pt_id else None,
            meta=meta,
        )
        refreshed = store.get_idea(idea_id) or existing
        if pt_id:
            refreshed["paper_trade_id"] = pt_id
        return refreshed

    blocked = mint_block_reason(sym, float(level["strike"]), opt_side_for_level(level))
    if blocked:
        log.info("Strike S/R idea not minted %s %d: %s", sym, int(float(level["strike"])), blocked)
        return None

    idea = build_idea_from_level(level, spot=spot)
    if idea is None:
        return None

    pt_id = _open_paper(idea, force=False) if want_paper else None
    if pt_id:
        idea["paper_trade_id"] = pt_id
    store.upsert_idea(idea)
    log.info(
        "Strike S/R idea %s %s %d%s entry=%.1f tgt_spot=%.0f inval=%.0f paper=%s",
        idea["idea_id"],
        idea["symbol"],
        int(idea["opt_strike"]),
        idea["opt_type"],
        idea["option_entry"],
        idea["spot_target"],
        idea["spot_invalidation"],
        pt_id or "pending",
    )
    return idea


def confirm_paper_for_idea(idea_id: str) -> dict[str, Any] | None:
    idea = store.get_idea(idea_id)
    if idea is None or str(idea.get("status") or "").upper() != "ACTIVE":
        return None
    if idea.get("paper_trade_id"):
        return idea
    curr = _resolve_option_ltp(
        str(idea["symbol"]), float(idea["opt_strike"]), str(idea["opt_type"]),
    )
    pt_id = _open_paper(
        idea, force=True, fill_ltp=float(curr) if curr and curr > 0 else None,
        fill_spot=float(idea.get("current_spot") or 0) or None,
    )
    if not pt_id:
        return None
    store.update_idea_outcome(idea_id, status="ACTIVE", paper_trade_id=pt_id)
    idea["paper_trade_id"] = pt_id
    return idea


def evaluate_ideas_lifecycle(symbol: str, *, spot: float) -> list[dict[str, Any]]:
    """Target on touch; stop on completed 5m close through 1-strike-against invalidation."""
    if spot <= 0 or not config.is_market_open():
        return []
    sym = config.index_key(symbol)
    ideas = store.list_ideas(sym, session_date="today", status="ACTIVE", limit=50)
    if not ideas:
        return []

    # Completed cash 5m closes for spot inval
    bars_5: list[Any] = []
    try:
        from sentinel.storage.db import list_recent_bars

        bars_5 = list(
            list_recent_bars(sym, timeframe="5m", limit=40, session_only=True, _auto_populate=False)
            or []
        )
    except Exception:
        log.debug("strike_sr ideas: 5m bars unavailable", exc_info=True)

    events: list[dict[str, Any]] = []
    for idea in ideas:
        idea_id = idea["idea_id"]
        opt_type = str(idea["opt_type"]).upper()
        strike = float(idea["opt_strike"])
        entry = float(idea["option_entry"])
        opt_tgt = float(idea["option_target"])
        spot_tgt = float(idea["spot_target"])
        spot_inval = float(idea["spot_invalidation"])
        pt_id = idea.get("paper_trade_id")

        curr = _resolve_option_ltp(sym, strike, opt_type)
        has_ltp = curr is not None and curr > 0
        if has_ltp:
            store.update_idea_outcome(
                idea_id,
                status="ACTIVE",
                current_ltp=float(curr),
                current_spot=spot,
                pnl_pts=round(float(curr) - entry, 2),
            )
        else:
            # No premium this pass: keep the last real mark, move only the spot.
            store.update_idea_outcome(idea_id, status="ACTIVE", current_spot=spot)

        target_leg = None
        if has_ltp and opt_tgt > 0 and float(curr) >= opt_tgt:
            target_leg = "option"
        elif opt_type == "CE" and spot >= spot_tgt > 0:
            target_leg = "spot"
        elif opt_type == "PE" and 0 < spot <= spot_tgt:
            target_leg = "spot"

        if target_leg:
            # Book the premium actually seen. A spot-leg target with the option still
            # below its premium target must not be filled at the premium target.
            if has_ltp:
                exit_px, basis = float(curr), "observed"
            elif target_leg == "option":
                exit_px, basis = opt_tgt, "assumed_option_target"
            else:
                exit_px, basis = float(idea.get("current_ltp") or entry), "last_mark"
            _close_idea(
                idea_id, pt_id, exit_px, "TARGET", target_leg=target_leg, exit_basis=basis
            )
            events.append({
                "idea_id": idea_id,
                "status": "TARGET_HIT",
                "exit_price": exit_px,
                "target_leg": target_leg,
                "exit_basis": basis,
            })
            continue

        # 1-strike-against: completed 5m close through invalidation
        after = str(idea.get("created_ts") or "")
        inval_hit = False
        for b in bars_5:
            if bool(getattr(b, "incomplete", False)):
                continue
            end = getattr(b, "start_ts", None)
            if end is None:
                continue
            if after and end.isoformat()[:16] <= after[:16]:
                continue
            c = float(b.close)
            if opt_type == "CE" and c < spot_inval:
                inval_hit = True
                break
            if opt_type == "PE" and c > spot_inval:
                inval_hit = True
                break

        # Also stop if the underlying level was marked broken/expired today
        if not inval_hit:
            for lv in store.list_active_levels(sym, session_date="today"):
                if abs(float(lv["strike"]) - float(idea["sr_strike"])) > 0.1:
                    continue
                if str(lv.get("kind") or "") != str(idea.get("kind") or ""):
                    continue
                # RUN = 15m close ≥1 strike beyond → fade failed. SWEPT (wick through,
                # close back) does not stop a fade idea.
                if str(lv.get("status") or "") in ("run", "broken", "invalidated", "expired"):
                    inval_hit = True
                    break

        if inval_hit:
            # Prefer a live premium; then the last real mark on the idea; only then the
            # stop level (which is assumed, not a fill).
            last_mark = float(idea.get("current_ltp") or 0)
            if has_ltp:
                exit_px, basis = float(curr), "observed"
            elif last_mark > 0:
                exit_px, basis = last_mark, "last_mark"
            else:
                exit_px, basis = float(idea.get("option_sl") or entry), "assumed_option_sl"
            _close_idea(idea_id, pt_id, exit_px, "SPOT_INVAL", exit_basis=basis)
            events.append({
                "idea_id": idea_id, "status": "INVALIDATED", "exit_price": exit_px,
                "exit_basis": basis,
            })

    return events


def settle_unfilled_ideas(now: datetime | None = None) -> list[dict[str, Any]]:
    """Close ACTIVE ideas that have no paper trade once their session is over.

    Paper settlement only closes an idea through its paper trade, and the live lifecycle
    stops at the cash close. An idea with no paper trade (auto paper off, or minted too
    late to fill) would otherwise stay ACTIVE forever. It closes as ``SESSION_END`` at the
    last real premium mark it had; it never invents an exit price.
    Idempotent. An idea of the current session is left alone until the cash close.
    """
    from data.session_calendar import clock_for

    when = now or datetime.now(IST)
    when = when.replace(tzinfo=IST) if when.tzinfo is None else when.astimezone(IST)
    today = when.date().isoformat()
    minute = when.hour * 60 + when.minute
    after_close = minute >= int(clock_for(when.date()).cash_close_min)
    out: list[dict[str, Any]] = []
    for idea in store.list_ideas(None, session_date=None, status="ACTIVE", limit=500):
        if idea.get("paper_trade_id"):
            continue  # settled with its paper trade (data/journal/paper_settlement.py)
        day = str(idea.get("session_date") or "")
        if day > today or (day == today and not after_close):
            continue
        mark = float(idea.get("current_ltp") or 0)
        meta = dict(idea.get("meta") or {}) if isinstance(idea.get("meta"), dict) else {}
        if mark > 0:
            meta["exit_basis"] = "last_mark"
        store.update_idea_outcome(
            idea["idea_id"],
            status="SESSION_END",
            exit_price=mark if mark > 0 else None,
            exit_reason="SESSION_END",
            meta=meta if mark > 0 else None,
        )
        log.info(
            "Strike S/R idea %s settled SESSION_END without a paper trade (last mark %s)",
            idea["idea_id"], f"{mark:.2f}" if mark > 0 else "none",
        )
        out.append({
            "idea_id": idea["idea_id"], "status": "SESSION_END",
            "exit_price": mark or None,
            "exit_basis": "last_mark" if mark > 0 else None,
        })
    return out


def _close_idea(
    idea_id: str,
    pt_id: str | None,
    exit_px: float,
    reason: str,
    *,
    target_leg: str | None = None,
    exit_basis: str | None = None,
) -> None:
    """Close the idea (and its paper leg). ``exit_basis`` says where ``exit_px`` came from:
    ``observed`` (a live premium), ``last_mark`` (the last real mark) or ``assumed_*`` (no
    premium was available, a level was booked). The card shows assumed exits as such."""
    meta = None
    if target_leg or exit_basis:
        existing = store.get_idea(idea_id) or {}
        meta = dict(existing.get("meta") or {}) if isinstance(existing.get("meta"), dict) else {}
        if target_leg:
            meta["target_leg"] = target_leg
        if exit_basis:
            meta["exit_basis"] = exit_basis
    store.update_idea_outcome(
        idea_id,
        status="TARGET_HIT" if reason == "TARGET" else "INVALIDATED",
        exit_price=exit_px,
        exit_reason=reason,
        current_ltp=exit_px,
        pnl_pts=None,
        meta=meta,
    )
    if pt_id:
        try:
            journal_store.close_trade(pt_id, exit_net_premium=-float(exit_px), exit_reason=reason)
        except Exception:
            log.warning("Strike S/R paper close failed %s", pt_id, exc_info=True)


def mint_from_promoted_levels(
    symbol: str,
    levels: list[dict[str, Any]],
    *,
    spot: float,
) -> list[dict[str, Any]]:
    """Mint ideas for newly relevant promoted levels near spot."""
    out: list[dict[str, Any]] = []
    for lv in levels:
        idea = mint_idea_for_level(lv, spot=spot)
        if idea and str(idea.get("status") or "").upper() == "ACTIVE":
            out.append(idea)
    return out


def efficiency_metrics(symbol: str | None = None, *, session_date: str | None = None) -> dict[str, Any]:
    """Paper-trade efficiency for STRIKE_SR_ENGINE (wins / net / expectancy)."""
    today = datetime.now(IST).strftime("%Y-%m-%d")
    day = today if session_date in (None, "today") else session_date
    closed = journal_store.list_closed_trades(limit=2000)
    open_rows = journal_store.list_open_trades(symbol) if symbol else journal_store.list_open_trades()
    rows = []
    for t in list(closed) + list(open_rows):
        if t.exit_by != EXIT_BY:
            continue
        if symbol and t.symbol.upper() != symbol.upper().replace("-FUT", ""):
            continue
        if day and not str(t.entry_ts).startswith(day):
            continue
        rows.append(t)

    wins = [t for t in rows if t.status == "CLOSED" and (t.net_realized_pnl or 0) > 0]
    losses = [t for t in rows if t.status == "CLOSED" and (t.net_realized_pnl or 0) <= 0]
    closed_n = len(wins) + len(losses)
    net = sum(float(t.net_realized_pnl or 0) for t in rows if t.status == "CLOSED")
    by_reason: dict[str, int] = {}
    by_tier: dict[str, dict[str, Any]] = {}
    for t in rows:
        if t.status != "CLOSED":
            continue
        r = str(t.exit_reason or "UNKNOWN")
        by_reason[r] = by_reason.get(r, 0) + 1
        tier = str((t.entry_regime or {}).get("tier") or "UNKNOWN")
        b = by_tier.setdefault(tier, {"n": 0, "wins": 0, "net_pnl": 0.0})
        b["n"] += 1
        b["wins"] += int((t.net_realized_pnl or 0) > 0)
        b["net_pnl"] = round(b["net_pnl"] + float(t.net_realized_pnl or 0), 2)
    return {
        "strategy": "STRIKE_SR",
        "exit_by": EXIT_BY,
        "session_date": day,
        "symbol": symbol,
        "open": sum(1 for t in rows if t.status == "OPEN"),
        "closed": closed_n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / closed_n, 3) if closed_n else None,
        "net_pnl": round(net, 2),
        "avg_pnl": round(net / closed_n, 2) if closed_n else None,
        "by_exit_reason": by_reason,
        "by_entry_tier": by_tier,
        "auto_paper": is_auto_paper_enabled(),
    }

"""Stateful level ledger: strike S/R rejects + POCs stay ACTIVE until mitigated.

Mitigation is judged on COMPLETED cash 15m candles:

  * origin BELOW (level sits above price):
      RUN     = a 15m close >= level + step (one strike beyond the level)
      SWEPT   = a 15m high strictly above the level by ANY amount, close back at/below it
      RUN?    = a wick through the level whose close sits between the level and one strike
                beyond. A possible RUN: the level stays ACTIVE and is flagged until a later
                close confirms the RUN (one strike beyond) or closes back (a SWEPT).
  * origin ABOVE mirrors it.
  * A touch (high exactly at the level) changes nothing.

POC kinds (all on the cash-index basis so they compare directly with spot):
  TPO_POC  from the 1-minute cash spot path (``app.market_profile``).
  VPOC     from futures volume, shifted by the logged futures-minus-cash basis of
           that same day. No basis -> not stored (fail loud, never unadjusted).

This is a positioning map, not a forecast. "Chase target" only names the next
unmitigated level in the direction the last mitigation points; it does not say
price will get there.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

import config

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))

BASIS_MAX_FRAC = 0.02  # |futures - cash| / spot above this is implausible -> reject VPOC
_LAST_CAPTURE: dict[str, str] = {}


# ── pure logic ──────────────────────────────────────────────────────────────

def classify_mitigation(
    price: float,
    origin: str,
    bars_15m: Sequence[Any],
    step: float,
    *,
    after_ts: datetime | None = None,
) -> dict[str, Any] | None:
    """Scan completed 15m bars (start_ts > ``after_ts``) in time order.

    ``origin``: "BELOW" if price approached from below (level above), else "ABOVE".

    Returns the first decisive event:
      * ``{"status": "run", ...}``   a close one strike beyond the level.
      * ``{"status": "swept", ...}`` a wick through the level that closes back on the origin side.
      * ``{"status": "pending", ...}`` a possible RUN, not yet confirmed: a wick through the
        level whose close sits between the level and one strike beyond. The level stays ACTIVE
        and the pending bar is reported as ``ts``. A later close one strike beyond confirms the
        RUN; a later close back on the origin side makes it a SWEPT.
    Returns None when nothing has happened yet.
    """
    if step <= 0:
        raise ValueError("step must be positive")
    if origin not in ("BELOW", "ABOVE"):
        raise ValueError(f"origin must be BELOW or ABOVE, got {origin!r}")
    through = price + step if origin == "BELOW" else price - step
    pending: dict[str, Any] | None = None
    for b in sorted(bars_15m, key=lambda x: x.start_ts):
        if after_ts is not None and b.start_ts <= after_ts:
            continue
        close = float(b.close)
        ts = b.start_ts.isoformat()
        if origin == "BELOW":
            wick = b.high > price           # traded through the level
            back = close <= price           # closed on the origin side
            run = close >= through          # closed one strike beyond
        else:
            wick = b.low < price
            back = close >= price
            run = close <= through
        if run:
            return {"status": "run", "ts": ts, "close": close}
        if pending is not None:
            if back:
                return {"status": "swept", "ts": ts, "close": close}
            continue
        if wick and back:
            return {"status": "swept", "ts": ts, "close": close}
        if wick:
            pending = {"status": "pending", "ts": ts, "close": close}
    return pending


def origin_for_kind(kind: str) -> str:
    """Reject kind -> side price came from. upper wick = approached from below."""
    return "BELOW" if str(kind).lower() == "upper" else "ABOVE"


def origin_vs_spot(price: float, spot: float) -> str:
    return "BELOW" if float(spot) < float(price) else "ABOVE"


def chase_direction(origin: str, status: str) -> str | None:
    """RUN continues away from the origin side; SWEPT snaps back toward it."""
    if status not in ("run", "swept") or origin not in ("BELOW", "ABOVE"):
        return None
    up = (origin == "BELOW") == (status == "run")
    return "UP" if up else "DOWN"


def _parse_iso(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=IST)


# ── POC capture (cash basis) ────────────────────────────────────────────────

def _sentinel_cash_day(sym: str, day: str):
    """Cash 1m closes for one past day from the Sentinel store (09:15-15:30 IST only)."""
    import pandas as pd
    from sentinel.storage.db import _get_read_conn

    rows = _get_read_conn().execute(
        "SELECT start_ts, close FROM sentinel_bars "
        "WHERE instrument_id=? AND timeframe='1m' AND start_ts>=? AND start_ts<? "
        "ORDER BY start_ts",
        (sym, day, f"{day}\uffff"),
    ).fetchall()
    data = [(str(r[0])[11:16], float(r[1])) for r in rows if "09:15" <= str(r[0])[11:16] <= "15:30"]
    if not data:
        return None
    return pd.DataFrame(data, columns=["time_ist", "close"])


def _cash_frame(sym: str, day: str):
    """Cash-index 1m closes for ``day``: dhan_index store, else the Sentinel cash store."""
    try:
        from data.dhan import load_index_intraday_day

        fr = load_index_intraday_day(sym, day)
        if fr is not None and not getattr(fr, "empty", True) and "close" in fr.columns:
            return fr.sort_values("time_ist") if "time_ist" in fr.columns else fr
    except Exception:
        log.debug("level_ledger dhan_index read failed", exc_info=True)
    try:
        return _sentinel_cash_day(sym, day)
    except Exception:
        log.debug("level_ledger sentinel day read failed", exc_info=True)
        return None


def _day_basis(sym: str, day: str, spot_now: float | None = None) -> float | None:
    """Futures close minus cash close at the last minute both have (live spot for today).

    None when either side is missing or the gap is implausible (> BASIS_MAX_FRAC).
    """
    from analytics.structural_tape import load_futures_bars

    fut = load_futures_bars(sym, day)
    if fut is None or "close" not in getattr(fut, "columns", ()):
        return None
    if "time_ist" in fut.columns:
        fut = fut.sort_values("time_ist")
    today = datetime.now(IST).strftime("%Y-%m-%d")
    fut_px: float | None = None
    cash: float | None = None
    if day == today:
        if spot_now and spot_now > 0:
            fut_px, cash = float(fut["close"].iloc[-1]), float(spot_now)
    else:
        cf = _cash_frame(sym, day)
        if cf is not None and "time_ist" in fut.columns and "time_ist" in cf.columns:
            both = fut[["time_ist", "close"]].merge(
                cf[["time_ist", "close"]], on="time_ist", suffixes=("_f", "_c")
            )
            if len(both):
                fut_px, cash = float(both["close_f"].iloc[-1]), float(both["close_c"].iloc[-1])
    if not fut_px or not cash or cash <= 0 or fut_px <= 0:
        return None
    basis = fut_px - cash
    if abs(basis) / cash > BASIS_MAX_FRAC:
        log.warning("level_ledger: implausible basis %s %s: %.1f", sym, day, basis)
        return None
    return basis


def _vpoc_for_day(sym: str, day: str, step: float) -> float | None:
    from analytics.structural_tape import load_futures_bars
    from analytics.volume_profile import bin_pts_for, profile_from_bars

    bars = load_futures_bars(sym, day)
    if bars is None:
        return None
    prof = profile_from_bars(
        bars, symbol=sym, bin_pts=bin_pts_for(sym, step), strike_step=step, day=day
    )
    return float(prof["vpoc"]) if prof and prof.get("vpoc") else None


def _tpo_poc(closes: Any, sym: str) -> float | None:
    from app.market_profile import BIN_PTS, tpo_histogram

    h = tpo_histogram(closes, BIN_PTS.get(sym, 5.0))
    return float(h["poc"]) if h and h.get("poc") else None


def _today_cash_closes(sym: str):
    """Today's cash 1m closes from the Sentinel store (cash only, never auto-populated)."""
    from sentinel.storage.db import list_recent_bars

    bars = list_recent_bars(sym, timeframe="1m", limit=500, session_only=True, _auto_populate=False)
    return [float(b.close) for b in bars or [] if not getattr(b, "incomplete", False)]


def capture_pocs(sym: str, spot: float, *, today: str | None = None) -> dict[str, Any]:
    """Persist today's developing POCs and seal the prior session's as ACTIVE.

    The prior session is ``prior_futures_day`` (the freshest synced trading day). A POC
    from any older day is NOT sealed: its mitigation in the unseen days is unknown.
    Best-effort per source; every skip is logged and returned (never raises).
    """
    from analytics.structural_tape import prior_futures_day
    from data.journal import strike_sr_store as store

    today = today or datetime.now(IST).strftime("%Y-%m-%d")
    step = float(config.strike_step_for(sym))
    now_iso = datetime.now(IST).isoformat()
    out: dict[str, Any] = {"developing": [], "sealed": [], "skipped": []}
    prior_day = prior_futures_day(sym, today)

    # ── TPO POC (cash) ──
    try:
        closes = _today_cash_closes(sym)
        px_t = _tpo_poc(closes, sym) if len(closes) >= 30 else None
        if px_t:
            store.upsert_developing_poc(
                symbol=sym, level_type="TPO_POC", session_date=today, price=px_t,
                meta={"source": "cash_1m_tpo", "n_bars": len(closes)},
            )
            out["developing"].append(("TPO_POC", px_t))
    except Exception:
        log.debug("level_ledger today TPO failed", exc_info=True)
        out["skipped"].append("TPO_today")
    if prior_day:
        try:
            cf = _cash_frame(sym, prior_day)
            px_p = _tpo_poc(cf["close"], sym) if cf is not None else None
            if px_p is None:
                out["skipped"].append(f"TPO_prior:no_cash_day_{prior_day}")
                log.warning("level_ledger: prior TPO %s %s skipped — no cash bars", sym, prior_day)
            elif store.seal_poc(
                symbol=sym, level_type="TPO_POC", session_date=prior_day, price=px_p,
                origin=origin_vs_spot(px_p, spot), anchor_ts=now_iso,
                meta={"source": "cash_1m_tpo", "sealed_at": now_iso},
            ):
                out["sealed"].append(("TPO_POC", prior_day, px_p))
        except Exception:
            log.debug("level_ledger prior TPO failed", exc_info=True)
            out["skipped"].append("TPO_prior")

    # ── VPOC (futures volume → cash basis; never stored unadjusted) ──
    try:
        if prior_day:
            raw = _vpoc_for_day(sym, prior_day, step)
            basis = _day_basis(sym, prior_day) if raw else None
            if raw and basis is not None:
                px = raw - basis
                if store.seal_poc(
                    symbol=sym, level_type="VPOC", session_date=prior_day, price=px,
                    raw_price=raw, basis=basis, origin=origin_vs_spot(px, spot),
                    anchor_ts=now_iso,
                    meta={"source": "futures_volume", "basis_day": prior_day, "sealed_at": now_iso},
                ):
                    out["sealed"].append(("VPOC", prior_day, px))
            elif raw:
                out["skipped"].append("VPOC_prior:no_basis")
                log.warning("level_ledger: prior VPOC %s %s skipped — no cash basis", sym, prior_day)
        raw_t = _vpoc_for_day(sym, today, step)
        if raw_t:
            basis_t = _day_basis(sym, today, spot_now=spot)
            if basis_t is not None:
                px_v = raw_t - basis_t
                store.upsert_developing_poc(
                    symbol=sym, level_type="VPOC", session_date=today, price=px_v,
                    raw_price=raw_t, basis=basis_t,
                    meta={"source": "futures_volume", "basis_day": today},
                )
                out["developing"].append(("VPOC", px_v))
            else:
                out["skipped"].append("VPOC_today:no_basis")
    except Exception:
        log.debug("level_ledger VPOC capture failed", exc_info=True)
        out["skipped"].append("VPOC")
    return out


def capture_pocs_throttled(sym: str, spot: float, tip: str) -> dict[str, Any] | None:
    """One capture per closed-5m tip per symbol."""
    if _LAST_CAPTURE.get(sym) == tip:
        return None
    _LAST_CAPTURE[sym] = tip
    return capture_pocs(sym, spot)


def apply_poc_mitigation(sym: str, bars_15m: Sequence[Any]) -> list[dict[str, Any]]:
    """Sweep/run check on every ACTIVE POC using completed 15m bars."""
    from data.journal import strike_sr_store as store

    step = float(config.strike_step_for(sym))
    events: list[dict[str, Any]] = []
    for p in store.list_pocs(sym, statuses=("active",)):
        origin = p.get("origin")
        if origin not in ("BELOW", "ABOVE"):
            continue
        res = classify_mitigation(
            float(p["price"]), origin, bars_15m, step, after_ts=_parse_iso(p.get("anchor_ts"))
        )
        if res and res["status"] in ("run", "swept"):
            store.mark_poc(int(p["id"]), res["status"], res["ts"])
            events.append({"type": p["level_type"], "price": p["price"], **res})
        else:
            want = res["ts"] if res else None
            if (p.get("pending_run_ts") or None) != want:
                store.set_poc_pending(int(p["id"]), want)
    return events


# ── cockpit ladder ──────────────────────────────────────────────────────────

_POC_LABEL = {"TPO_POC": "TPO POC", "VPOC": "VPOC"}


def build_ladder(
    spot: float | None,
    step: float,
    sr_rows: Sequence[dict[str, Any]],
    poc_rows: Sequence[dict[str, Any]],
    *,
    today: str,
    fvg_rows: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Normalise levels, POCs and 15m FVG zones into one price-sorted ladder (pure).

    FVG zones are map-only: they never become NEXT or CHASE targets.
    """
    items: list[dict[str, Any]] = []
    for lv in sr_rows:
        status = str(lv.get("status") or "active")
        if status == "broken":
            status = "run"  # legacy rows
        if status not in ("active", "swept", "run"):
            continue
        items.append({
            "type": "SR",
            "label": f"{lv.get('side') or ''}×{lv.get('reject_count') or ''} {lv.get('tier') or ''}".strip(),
            "price": float(lv["strike"]),
            "status": status,
            "tier": lv.get("tier"),
            "origin": origin_for_kind(lv.get("kind") or ""),
            "session_date": lv.get("session_date"),
            "mitigated_ts": lv.get("invalidate_ts") if status != "active" else None,
            "pending_run_ts": lv.get("pending_run_ts") if status == "active" else None,
            "reject_times": list(lv.get("reject_times") or []),
            "max_pullback_steps": lv.get("max_pullback_steps"),
            "carried": (lv.get("session_date") or "") < today,
        })
    for p in poc_rows:
        status = str(p.get("status") or "")
        if status not in ("developing", "active", "swept", "run"):
            continue
        sealed = status != "developing"
        when = "prior" if (p.get("session_date") or "") < today else "today"
        items.append({
            "type": p["level_type"],
            "label": f"{_POC_LABEL.get(p['level_type'], p['level_type'])} ({when}"
                     f"{'' if sealed else ', developing'})",
            "price": float(p["price"]),
            "status": status,
            "tier": None,
            "origin": p.get("origin"),
            "session_date": p.get("session_date"),
            "mitigated_ts": p.get("mitigated_ts"),
            "pending_run_ts": p.get("pending_run_ts") if status == "active" else None,
            "basis": p.get("basis"),
        })
    for g in fvg_rows:
        status = str(g.get("status") or "")
        if status not in ("active", "filled"):
            continue
        lo, hi = float(g["zone_low"]), float(g["zone_high"])
        hhmm = str(g.get("formed_ts") or "")[11:16]
        items.append({
            "type": "FVG",
            "label": f"{'Bull' if g.get('direction') == 'BULL' else 'Bear'} FVG 15m ({hhmm})",
            "price": round((lo + hi) / 2.0, 2),
            "zone_low": lo,
            "zone_high": hi,
            "direction": g.get("direction"),
            "status": status,
            "tier": None,
            "origin": None,
            "session_date": g.get("session_date"),
            "mitigated_ts": g.get("filled_ts") if status == "filled" else None,
            "pending_run_ts": None,
            "basis": None,
        })

    # Show only today's mitigations; keep every ACTIVE/developing level.
    items = [
        it for it in items
        if it["status"] in ("active", "developing")
        or str(it.get("mitigated_ts") or "")[:10] == today
    ]
    for it in items:
        if spot and spot > 0:
            it["distance_pts"] = round(it["price"] - float(spot), 1)
            it["distance_steps"] = round((it["price"] - float(spot)) / step, 1)
    items.sort(key=lambda x: -x["price"])

    nxt_up = nxt_dn = None
    chase = None
    if spot and spot > 0:
        live = [it for it in items if it["status"] == "active" and it["type"] != "FVG"]
        above = [it for it in live if it["price"] >= spot]
        below = [it for it in live if it["price"] < spot]
        nxt_up = min(above, key=lambda x: x["price"]) if above else None
        nxt_dn = max(below, key=lambda x: x["price"]) if below else None
        events = [it for it in items if it["status"] in ("swept", "run") and it.get("origin")]
        if events:
            last = max(events, key=lambda x: str(x.get("mitigated_ts") or ""))
            d = chase_direction(last["origin"], last["status"])
            if d:
                target = nxt_up if d == "UP" else nxt_dn
                hhmm = str(last.get("mitigated_ts") or "")[11:16]
                chase = {
                    "direction": d,
                    "because": f"{last['status'].upper()} of {last['price']:.0f} {last['label']} ({hhmm})",
                    "target": target,
                }
    return {
        "spot": spot,
        "step": step,
        "items": items,
        "next_above": nxt_up,
        "next_below": nxt_dn,
        "chase": chase,
        "rule": "Mitigation on completed 15m: SWEPT = wick through the level, close back; "
                "RUN = close >=1 strike beyond; RUN? = wick through, close inside one strike "
                "(stays ACTIVE until confirmed). FVG = 15m fair value gap >=1 strike, FILLED when "
                "a 15m bar trades into it; never a NEXT or CHASE target. "
                "Map only, not a forecast.",
    }


def ladder_payload(sym: str, spot: float | None) -> dict[str, Any]:
    from data.journal import strike_sr_store as store

    today = datetime.now(IST).strftime("%Y-%m-%d")
    step = float(config.strike_step_for(sym))
    sr_rows = list(store.list_active_levels(sym, session_date=None))
    sr_rows += [
        lv for lv in store.list_active_levels(sym, session_date="today")
        if (lv.get("status") or "active") != "active"
    ]
    # Newest session wins per (strike, kind, active?).
    dedup: dict[tuple, dict] = {}
    for lv in sorted(sr_rows, key=lambda x: str(x.get("session_date") or ""), reverse=True):
        dedup.setdefault(
            (float(lv["strike"]), lv.get("kind"), (lv.get("status") or "active") == "active"), lv
        )
    poc_rows = store.list_pocs(sym)
    fvg_rows = store.list_fvgs(sym, statuses=("active", "filled"))
    return build_ladder(
        float(spot) if spot else None, step, list(dedup.values()), poc_rows, today=today,
        fvg_rows=fvg_rows,
    )

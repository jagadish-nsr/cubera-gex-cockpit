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
MAX_FUT_LAG_MIN = 30  # today's futures bars older than this vs the cash tape -> no developing VPOC
MIN_FULL_DAY_15M = 20  # a regular session has 25 completed 15m bars; fewer = partial coverage
_LAST_CAPTURE: dict[str, str] = {}
_LAST_STRUCT_CAPTURE: dict[str, str] = {}

STRUCTURAL_TARGET_ELIGIBLE = frozenset({
    "TPO_POC", "TPO_VAH", "TPO_VAL",
    "VPOC", "VP_VAH", "VP_VAL",
    "VP_HVN_1", "VP_HVN_2", "VP_HVN_3",
})


# ── pure logic ──────────────────────────────────────────────────────────────

def in_session(ts: datetime) -> bool:
    """True when a bar starting at ``ts`` lies inside that day's cash session.

    The pre-open call auction (09:00-09:14) and anything from the cash close on are not
    continuous trading, so they must never sweep or run a level. The window comes from the
    session calendar (regular 09:15-15:30; Muhurat per its pinned hours), never a literal.
    """
    from data.session_calendar import IST as _CAL_IST, clock_for

    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=_CAL_IST)
    ts = ts.astimezone(_CAL_IST)
    clock = clock_for(ts.date())
    minute = ts.hour * 60 + ts.minute
    return clock.open_min <= minute < clock.cash_close_min


def session_bars(bars: Sequence[Any]) -> list[Any]:
    """Keep only bars that start inside their day's cash session (see ``in_session``)."""
    return [b for b in bars if in_session(b.start_ts)]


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

    Only bars inside the cash session count (``session_bars``): the 09:00 pre-open bucket is
    ignored, so the first bar that can mitigate a level is the 09:15 bar.
    """
    if step <= 0:
        raise ValueError("step must be positive")
    if origin not in ("BELOW", "ABOVE"):
        raise ValueError(f"origin must be BELOW or ABOVE, got {origin!r}")
    through = price + step if origin == "BELOW" else price - step
    pending: dict[str, Any] | None = None
    for b in sorted(session_bars(bars_15m), key=lambda x: x.start_ts):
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


def _hhmm_minutes(raw: Any) -> int | None:
    s = str(raw)
    s = s[11:16] if "T" in s or " " in s.strip() else s[:5]
    try:
        h, m = s.split(":")[:2]
        return int(h) * 60 + int(m)
    except (ValueError, TypeError):
        return None


def _day_basis(sym: str, day: str) -> float | None:
    """Futures close minus cash close at the last MINUTE BOTH tapes have, for any day.

    Today uses the same rule as past days (never live spot against an older futures bar,
    which would fold all spot movement since the futures sync into the basis). If today's
    futures tape lags the cash tape by more than ``MAX_FUT_LAG_MIN`` the profile itself is
    stale, so no basis (and no developing VPOC) is produced.

    None when either side is missing, they share no minute, or the gap is implausible
    (> BASIS_MAX_FRAC).
    """
    from analytics.structural_tape import load_futures_bars

    fut = load_futures_bars(sym, day)
    if fut is None or "close" not in getattr(fut, "columns", ()) or "time_ist" not in fut.columns:
        return None
    fut = fut.sort_values("time_ist")
    cf = _cash_frame(sym, day)
    if cf is None or "time_ist" not in cf.columns:
        return None
    both = fut[["time_ist", "close"]].merge(
        cf[["time_ist", "close"]], on="time_ist", suffixes=("_f", "_c")
    )
    if not len(both):
        return None
    today = datetime.now(IST).strftime("%Y-%m-%d")
    if day == today:
        fut_last = _hhmm_minutes(fut["time_ist"].iloc[-1])
        cash_last = _hhmm_minutes(cf["time_ist"].iloc[-1])
        if fut_last is None or cash_last is None or cash_last - fut_last > MAX_FUT_LAG_MIN:
            log.warning(
                "level_ledger: today's futures tape lags cash for %s (fut=%s cash=%s) — no VPOC",
                sym, fut_last, cash_last,
            )
            return None
    fut_px, cash = float(both["close_f"].iloc[-1]), float(both["close_c"].iloc[-1])
    if not fut_px or not cash or cash <= 0 or fut_px <= 0:
        return None
    basis = fut_px - cash
    if abs(basis) / cash > BASIS_MAX_FRAC:
        log.warning("level_ledger: implausible basis %s %s: %.1f", sym, day, basis)
        return None
    return basis


def _vpoc_for_day(sym: str, day: str, step: float) -> float | None:
    prof = _vp_profile_for_day(sym, day, step)
    return float(prof["vpoc"]) if prof and prof.get("vpoc") else None


def _vp_profile_for_day(sym: str, day: str, step: float) -> dict | None:
    from analytics.structural_tape import load_futures_bars
    from analytics.volume_profile import bin_pts_for, profile_from_bars

    bars = load_futures_bars(sym, day)
    if bars is None:
        return None
    return profile_from_bars(
        bars, symbol=sym, bin_pts=bin_pts_for(sym, step), strike_step=step, day=day
    )


def _tpo_poc(closes: Any, sym: str) -> float | None:
    h = _tpo_profile(closes, sym)
    return float(h["poc"]) if h and h.get("poc") else None


def _tpo_profile(closes: Any, sym: str) -> dict | None:
    from app.market_profile import BIN_PTS, day_profile

    return day_profile(closes, BIN_PTS.get(sym, 5.0))


def _bar_day(b: Any) -> str:
    ts = b.start_ts
    ts = ts.astimezone(IST) if ts.tzinfo else ts.replace(tzinfo=IST)
    return ts.strftime("%Y-%m-%d")


def _today_cash_closes(sym: str, today: str | None = None):
    """Cash 1m closes dated TODAY from the Sentinel store (cash only, never auto-populated).

    ``list_recent_bars(session_only=True)`` falls back to the newest COMPLETED session when
    today has no bars (weekend, pre-open). Those bars are filtered out: they must never be
    stored as today's developing POC.
    """
    from sentinel.storage.db import list_recent_bars

    today = today or datetime.now(IST).strftime("%Y-%m-%d")
    bars = list_recent_bars(sym, timeframe="1m", limit=500, session_only=True, _auto_populate=False)
    return [
        float(b.close) for b in bars or []
        if not getattr(b, "incomplete", False) and _bar_day(b) == today
    ]


def _last_close(frame: Any) -> float | None:
    try:
        return float(frame["close"].iloc[-1])
    except Exception:
        return None


def _prior_session_end(day: str) -> str:
    """Anchor for a sealed prior-session POC: that session's close, so every later bar counts."""
    return f"{day}T15:30:00+05:30"


def capture_pocs(sym: str, spot: float, *, today: str | None = None) -> dict[str, Any]:
    """Persist today's developing POCs and seal the prior session's as ACTIVE.

    The prior session is ``prior_futures_day`` (the freshest synced trading day). A POC
    from any older day is NOT sealed: its mitigation in the unseen days is unknown.
    Developing rows exist only while TODAY's own cash bars (TPO) / a fresh futures tape
    (VPOC) support them; otherwise they are removed. ``spot`` is accepted for API
    compatibility; sealed origins use the prior session's close, not live spot.
    Best-effort per source; every skip is logged and returned (never raises).
    """
    from analytics.structural_tape import prior_futures_day
    from data.journal import strike_sr_store as store

    today = today or datetime.now(IST).strftime("%Y-%m-%d")
    step = float(config.strike_step_for(sym))
    now_iso = datetime.now(IST).isoformat()
    out: dict[str, Any] = {"developing": [], "sealed": [], "skipped": []}
    prior_day = prior_futures_day(sym, today)

    # Prior-session POCs are anchored at THAT session's close, so a gap open through the
    # POC (bars from today's first candle) still counts as a sweep/run. Their origin is the
    # prior session's last cash close vs the POC, never today's live spot.

    # ── TPO POC (cash) ──
    try:
        closes = _today_cash_closes(sym, today)
        px_t = _tpo_poc(closes, sym) if len(closes) >= 30 else None
        if px_t:
            store.upsert_developing_poc(
                symbol=sym, level_type="TPO_POC", session_date=today, price=px_t,
                meta={"source": "cash_1m_tpo", "n_bars": len(closes)},
            )
            out["developing"].append(("TPO_POC", px_t))
        else:
            # Not enough of TODAY's cash bars: nothing is developing. Drop any older write.
            store.delete_developing_poc(sym, "TPO_POC", today)
            out["skipped"].append("TPO_today:not_enough_today_bars")
    except Exception:
        log.debug("level_ledger today TPO failed", exc_info=True)
        out["skipped"].append("TPO_today")
    prior_close: float | None = None
    if prior_day:
        try:
            cf = _cash_frame(sym, prior_day)
            px_p = _tpo_poc(cf["close"], sym) if cf is not None else None
            prior_close = _last_close(cf) if cf is not None else None
            if px_p is None or prior_close is None:
                out["skipped"].append(f"TPO_prior:no_cash_day_{prior_day}")
                log.warning("level_ledger: prior TPO %s %s skipped — no cash bars", sym, prior_day)
            elif store.seal_poc(
                symbol=sym, level_type="TPO_POC", session_date=prior_day, price=px_p,
                origin=origin_vs_spot(px_p, prior_close), anchor_ts=_prior_session_end(prior_day),
                meta={"source": "cash_1m_tpo", "sealed_at": now_iso, "prior_close": prior_close},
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
            if raw and prior_close is None:
                prior_close = _last_close(_cash_frame(sym, prior_day))
            if raw and basis is not None and prior_close is not None:
                px = raw - basis
                if store.seal_poc(
                    symbol=sym, level_type="VPOC", session_date=prior_day, price=px,
                    raw_price=raw, basis=basis, origin=origin_vs_spot(px, prior_close),
                    anchor_ts=_prior_session_end(prior_day),
                    meta={"source": "futures_volume", "basis_day": prior_day,
                          "sealed_at": now_iso, "prior_close": prior_close},
                ):
                    out["sealed"].append(("VPOC", prior_day, px))
            elif raw:
                out["skipped"].append("VPOC_prior:no_basis_or_prior_close")
                log.warning(
                    "level_ledger: prior VPOC %s %s skipped — no cash basis / prior close",
                    sym, prior_day,
                )
        raw_t = _vpoc_for_day(sym, today, step)
        basis_t = _day_basis(sym, today) if raw_t else None
        if raw_t and basis_t is not None:
            px_v = raw_t - basis_t
            store.upsert_developing_poc(
                symbol=sym, level_type="VPOC", session_date=today, price=px_v,
                raw_price=raw_t, basis=basis_t,
                meta={"source": "futures_volume", "basis_day": today},
            )
            out["developing"].append(("VPOC", px_v))
        else:
            store.delete_developing_poc(sym, "VPOC", today)
            out["skipped"].append("VPOC_today:no_fresh_futures_or_basis")
    except Exception:
        log.debug("level_ledger VPOC capture failed", exc_info=True)
        out["skipped"].append("VPOC")

    # A developing POC is only valid on its own day. Anything left from a past session was
    # never sealed (unknown history) and must not read as a forming POC.
    try:
        n_stale = store.delete_stale_developing_pocs(sym, today)
        if n_stale:
            log.warning("level_ledger: dropped %d stale developing POC row(s) for %s", n_stale, sym)
            out["skipped"].append(f"stale_developing_dropped:{n_stale}")
    except Exception:
        log.debug("level_ledger stale developing cleanup failed", exc_info=True)
    return out


def capture_pocs_throttled(sym: str, spot: float, tip: str) -> dict[str, Any] | None:
    """One capture per closed-5m tip per symbol."""
    if _LAST_CAPTURE.get(sym) == tip:
        return None
    _LAST_CAPTURE[sym] = tip
    return capture_pocs(sym, spot)


def heal_out_of_session_poc_mitigations(sym: str) -> list[dict[str, Any]]:
    """Reopen POCs whose swept/run stamp came from a bar outside the cash session.

    Rows written before the session filter existed could be mitigated by the 09:00 pre-open
    bucket. They go back to ACTIVE here and the normal scan re-decides them from session
    bars only. Idempotent: a row stamped by a session bar is never touched.
    """
    from data.journal import strike_sr_store as store

    healed: list[dict[str, Any]] = []
    for p in store.list_pocs(sym, statuses=("swept", "run")):
        ts = _parse_iso(p.get("mitigated_ts"))
        if ts is None or in_session(ts):
            continue
        store.reopen_poc(int(p["id"]))
        healed.append(
            {"id": p["id"], "type": p["level_type"], "price": p["price"],
             "was": p["status"], "mitigated_ts": p.get("mitigated_ts")}
        )
        log.warning(
            "strike_sr poc healed: %s %s %.2f was %s at %s (outside cash session) -> active",
            sym, p["level_type"], float(p["price"]), p["status"], p.get("mitigated_ts"),
        )
    return healed


def heal_out_of_session_level_mitigations(sym: str) -> list[dict[str, Any]]:
    """Reopen strike levels whose swept/run stamp came from a bar outside the cash session.

    Same heal as for POCs: a legacy 09:00 pre-open mitigation must not leave a level terminal
    forever. The next ``_apply_breaks`` pass re-decides it from session bars only.
    """
    from data.journal import strike_sr_store as store

    healed: list[dict[str, Any]] = []
    for lv in store.list_mitigated_levels(sym, statuses=("swept", "run")):
        ts = _parse_iso(lv.get("invalidate_ts"))
        if ts is None or in_session(ts):
            continue
        store.reopen_level(
            str(lv["symbol"]), float(lv["strike"]), str(lv["kind"]), str(lv["session_date"]),
        )
        healed.append(
            {"symbol": lv["symbol"], "strike": lv["strike"], "kind": lv["kind"],
             "session_date": lv["session_date"], "was": lv["status"],
             "invalidate_ts": lv.get("invalidate_ts")}
        )
        log.warning(
            "strike_sr level healed: %s %.0f %s was %s at %s (outside cash session) -> active",
            lv["symbol"], float(lv["strike"]), lv["kind"], lv["status"], lv.get("invalidate_ts"),
        )
    return healed


def apply_poc_mitigation(sym: str, bars_15m: Sequence[Any]) -> list[dict[str, Any]]:
    """Sweep/run check on every ACTIVE POC using completed 15m bars (session bars only)."""
    from data.journal import strike_sr_store as store

    heal_out_of_session_poc_mitigations(sym)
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


# ── coverage: which past sessions did the app actually see? ────────────────

def covered_session_days(sym: str) -> set[str]:
    """Dates with (near) complete stored cash 15m coverage. Raises on a store read error.

    A regular session has 25 completed 15m bars (``MIN_FULL_DAY_15M`` tolerates a few
    missing); a Muhurat session needs only one.
    """
    from data.session_calendar import is_muhurat_session
    from sentinel.storage.db import _get_read_conn

    rows = _get_read_conn().execute(
        "SELECT substr(start_ts, 1, 10) AS d, COUNT(*) AS n FROM sentinel_bars "
        "WHERE instrument_id=? AND timeframe='15m' GROUP BY d",
        (sym,),
    ).fetchall()
    out: set[str] = set()
    for r in rows:
        day, n = str(r[0]), int(r[1])
        try:
            need = 1 if is_muhurat_session(datetime.fromisoformat(day).date()) else MIN_FULL_DAY_15M
        except ValueError:
            continue
        if n >= need:
            out.add(day)
    return out


def unchecked_days(
    anchor_day: str, today: str, covered: set[str], *, include_anchor: bool = True
) -> list[str]:
    """Trading days between a level's anchor and today with no stored 15m coverage.

    A level carried over such a day may have been swept/run/filled there with nobody
    watching, so it cannot be called verified-ACTIVE. ``today`` itself is never listed
    (the live session is checked bar by bar).
    """
    from data.session_calendar import is_live_session_day

    try:
        d = datetime.fromisoformat(anchor_day[:10]).date()
        end = datetime.fromisoformat(today[:10]).date()
    except ValueError:
        return []
    if not include_anchor:
        d += timedelta(days=1)
    missing: list[str] = []
    while d < end:
        day = d.strftime("%Y-%m-%d")
        if is_live_session_day(d) and day not in covered:
            missing.append(day)
        d += timedelta(days=1)
    return missing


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
    ob_rows: Sequence[dict[str, Any]] = (),
    covered_days: set[str] | None = None,
) -> dict[str, Any]:
    """Normalise levels, POCs, 15m FVG and OB zones into one price-sorted ladder (pure).

    FVG / OB zones are map-only: they never become NEXT or CHASE targets.
    ``covered_days`` (dates with stored cash 15m bars): when given, an ACTIVE item carried
    across a trading day with no coverage gets ``unverified`` + ``unchecked_days`` — it may
    have been mitigated unseen. ``None`` skips the check (pure tests).
    """
    items: list[dict[str, Any]] = []
    for lv in sr_rows:
        status = str(lv.get("status") or "active")
        if status == "broken":
            status = "run"  # legacy rows
        if status not in ("active", "swept", "run"):
            continue
        strike = float(lv["strike"])
        # R/S follows where spot is NOW, not where the level stood when it was detected.
        side = (
            ("R" if strike >= float(spot) else "S")
            if spot and float(spot) > 0
            else (lv.get("side") or "")
        )
        meta = lv.get("meta") if isinstance(lv.get("meta"), dict) else {}
        tfs = list(meta.get("reject_tfs") or lv.get("reject_tfs") or [])
        tf_tag = ""
        if tfs and all(str(t) == "45m" for t in tfs):
            tf_tag = " 45m"
        items.append({
            "type": "SR",
            "side": side,
            "label": f"{side}×{lv.get('reject_count') or ''} {lv.get('tier') or ''}{tf_tag}".strip(),
            "price": float(lv["strike"]),
            "status": status,
            "tier": lv.get("tier"),
            "origin": origin_for_kind(lv.get("kind") or ""),
            "session_date": lv.get("session_date"),
            "mitigated_ts": lv.get("invalidate_ts") if status != "active" else None,
            "pending_run_ts": lv.get("pending_run_ts") if status == "active" else None,
            "reject_times": list(lv.get("reject_times") or []),
            "reject_tfs": tfs,
            "max_pullback_steps": lv.get("max_pullback_steps"),
            "carried": (lv.get("session_date") or "") < today,
        })
    for p in poc_rows:
        status = str(p.get("status") or "")
        if status not in ("developing", "active", "swept", "run"):
            continue
        if status == "developing" and (p.get("session_date") or "") != today:
            continue  # a developing POC is only meaningful on its own day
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
    for g in ob_rows:
        status = str(g.get("status") or "")
        if status not in ("active", "filled"):
            continue
        lo, hi = float(g["zone_low"]), float(g["zone_high"])
        hhmm = str(g.get("formed_ts") or "")[11:16]
        items.append({
            "type": "OB",
            "label": f"{'Bull' if g.get('direction') == 'BULL' else 'Bear'} OB 15m ({hhmm})",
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
    if covered_days is not None:
        for it in items:
            it["unchecked_days"] = []
            it["unverified"] = False
            if it["status"] != "active":
                continue
            sd = str(it.get("session_date") or "")
            if not sd or sd >= today:
                continue
            # SR / FVG / OB: the day itself must be covered too (formed mid-day). A sealed POC
            # is anchored at that day's close, so only the days after it matter.
            miss = unchecked_days(
                sd, today, covered_days, include_anchor=it["type"] in ("SR", "FVG", "OB")
            )
            if miss:
                it["unchecked_days"] = miss
                it["unverified"] = True
    for it in items:
        if spot and spot > 0:
            it["distance_pts"] = round(it["price"] - float(spot), 1)
            it["distance_steps"] = round((it["price"] - float(spot)) / step, 1)
    items.sort(key=lambda x: -x["price"])

    nxt_up = nxt_dn = None
    chase = None
    if spot and spot > 0:
        live = [
            it for it in items
            if it["status"] == "active" and it["type"] not in ("FVG", "OB")
        ]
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
                "(stays ACTIVE until confirmed). Rejects: two same-TF wicks (two 15m or two "
                "standalone 45m); never mixed. If 15m already promoted a strike, a 45m "
                "promote of the same strike is dropped. "
                "FVG / OB = 15m map zones >=1 strike FVG, FILLED when a 15m bar trades into "
                "them; never a NEXT or CHASE target. "
                "A wick bar the detector counts as a reject of the level extends it (tier up); "
                "it does not mitigate it. UNCHECKED = carried across a trading day with no "
                "stored cash 15m bars, so it may have been mitigated unseen. "
                "Map only, not a forecast.",
    }


def ladder_payload(sym: str, spot: float | None) -> dict[str, Any]:
    from data.journal import strike_sr_store as store

    today = datetime.now(IST).strftime("%Y-%m-%d")
    step = float(config.strike_step_for(sym))
    # Every ACTIVE level + levels mitigated TODAY (by mitigation date, any forming session).
    sr_rows = store.list_display_levels(sym)
    poc_rows = store.list_pocs(sym)
    fvg_rows = store.list_fvgs(sym, statuses=("active", "filled"))
    ob_rows = store.list_obs(sym, statuses=("active", "filled"))
    try:
        covered: set[str] | None = covered_session_days(sym)
    except Exception:
        # Coverage unknown -> fail loud: every carried item reads as unchecked.
        log.warning("level_ledger: coverage read failed for %s", sym, exc_info=True)
        covered = set()
    return build_ladder(
        float(spot) if spot else None, step, sr_rows, poc_rows, today=today,
        fvg_rows=fvg_rows, ob_rows=ob_rows, covered_days=covered,
    )


# ── Structural Map 10-session chase ledger & daily snapshots ────────────────


def _vp_entries_from_profile(prof: dict | None, basis: float | None) -> list[tuple[str, float, float, bool]]:
    """Extract (level_type, cash_price, raw_price, target_eligible) from a VP profile."""
    if not prof or basis is None:
        return []
    b = float(basis)
    out: list[tuple[str, float, float, bool]] = []
    for key, ltype in (("vpoc", "VPOC"), ("vah", "VP_VAH"), ("val", "VP_VAL")):
        raw = prof.get(key)
        if raw is not None and float(raw) > 0:
            r = float(raw)
            out.append((ltype, round(r - b, 1), round(r, 1), True))
    for i, node in enumerate((prof.get("hvns") or [])[:3], start=1):
        raw = node.get("price")
        if raw is not None and float(raw) > 0:
            r = float(raw)
            out.append((f"VP_HVN_{i}", round(r - b, 1), round(r, 1), True))
    for i, node in enumerate((prof.get("lvns") or [])[:2], start=1):
        raw = node.get("price")
        if raw is not None and float(raw) > 0:
            r = float(raw)
            out.append((f"VP_LVN_{i}", round(r - b, 1), round(r, 1), False))
    return out


_ALL_VP_TYPES = (
    "VPOC", "VP_VAH", "VP_VAL",
    "VP_HVN_1", "VP_HVN_2", "VP_HVN_3",
    "VP_LVN_1", "VP_LVN_2",
)
_ALL_TPO_TYPES = ("TPO_POC", "TPO_VAH", "TPO_VAL")


def capture_structural_levels(
    sym: str,
    spot: float,
    *,
    today: str | None = None,
    snapshot_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist today's developing TPO/VP levels, seal prior day's as ACTIVE, and archive daily snapshot."""
    from analytics.structural_tape import prior_futures_day
    from data.journal import strike_sr_store as store

    sym_u = config.index_key(sym)
    today = today or datetime.now(IST).strftime("%Y-%m-%d")
    step = float(config.strike_step_for(sym_u))
    now_iso = datetime.now(IST).isoformat()
    out: dict[str, Any] = {"developing": [], "sealed": [], "skipped": []}
    prior_day = prior_futures_day(sym_u, today)

    # ── Today TPO (POC, VAH, VAL) ──
    tpo_today = None
    try:
        closes = _today_cash_closes(sym_u, today)
        tpo_today = _tpo_profile(closes, sym_u) if len(closes) >= 30 else None
        if tpo_today and tpo_today.get("poc"):
            for key, ltype in (("poc", "TPO_POC"), ("vah", "TPO_VAH"), ("val", "TPO_VAL")):
                px = tpo_today.get(key)
                if px is not None and float(px) > 0:
                    store.upsert_developing_structural_level(
                        symbol=sym_u,
                        level_type=ltype,
                        session_date=today,
                        price=float(px),
                        target_eligible=True,
                        meta={"source": "cash_1m_tpo", "n_bars": len(closes)},
                    )
                    out["developing"].append((ltype, float(px)))
        else:
            for ltype in _ALL_TPO_TYPES:
                store.delete_developing_structural_level(sym_u, ltype, today)
            out["skipped"].append("TPO_today:not_enough_today_bars")
    except Exception:
        log.debug("level_ledger structural today TPO failed", exc_info=True)
        out["skipped"].append("TPO_today")

    # ── Prior sealed TPO (POC, VAH, VAL) ──
    tpo_prior = None
    prior_close: float | None = None
    if prior_day:
        try:
            cf = _cash_frame(sym_u, prior_day)
            tpo_prior = _tpo_profile(cf["close"], sym_u) if cf is not None else None
            prior_close = _last_close(cf) if cf is not None else None
            if not tpo_prior or prior_close is None:
                out["skipped"].append(f"TPO_prior:no_cash_day_{prior_day}")
            else:
                for key, ltype in (("poc", "TPO_POC"), ("vah", "TPO_VAH"), ("val", "TPO_VAL")):
                    px = tpo_prior.get(key)
                    if px is not None and float(px) > 0:
                        px_f = float(px)
                        if store.seal_structural_level(
                            symbol=sym_u,
                            level_type=ltype,
                            session_date=prior_day,
                            price=px_f,
                            origin=origin_vs_spot(px_f, prior_close),
                            anchor_ts=_prior_session_end(prior_day),
                            target_eligible=True,
                            meta={"source": "cash_1m_tpo", "sealed_at": now_iso, "prior_close": prior_close},
                        ):
                            out["sealed"].append((ltype, prior_day, px_f))
        except Exception:
            log.debug("level_ledger structural prior TPO failed", exc_info=True)
            out["skipped"].append("TPO_prior")

    # ── Prior sealed VP & Today developing VP (cash-basis adjusted; fail loud if no basis) ──
    vp_prior = None
    basis_prior: float | None = None
    vp_today = None
    basis_today: float | None = None
    try:
        if prior_day:
            vp_prior = _vp_profile_for_day(sym_u, prior_day, step)
            basis_prior = _day_basis(sym_u, prior_day) if vp_prior else None
            if vp_prior and prior_close is None:
                prior_close = _last_close(_cash_frame(sym_u, prior_day))
            if vp_prior and basis_prior is not None and prior_close is not None:
                for ltype, px, raw_px, elig in _vp_entries_from_profile(vp_prior, basis_prior):
                    if store.seal_structural_level(
                        symbol=sym_u,
                        level_type=ltype,
                        session_date=prior_day,
                        price=px,
                        raw_price=raw_px,
                        basis=basis_prior,
                        origin=origin_vs_spot(px, prior_close),
                        anchor_ts=_prior_session_end(prior_day),
                        target_eligible=elig,
                        meta={"source": "futures_volume", "basis_day": prior_day,
                              "sealed_at": now_iso, "prior_close": prior_close},
                    ):
                        out["sealed"].append((ltype, prior_day, px))
            elif vp_prior:
                out["skipped"].append("VP_prior:no_basis_or_prior_close")

        vp_today = _vp_profile_for_day(sym_u, today, step)
        basis_today = _day_basis(sym_u, today) if vp_today else None
        if vp_today and basis_today is not None:
            seen_types: set[str] = set()
            for ltype, px, raw_px, elig in _vp_entries_from_profile(vp_today, basis_today):
                seen_types.add(ltype)
                store.upsert_developing_structural_level(
                    symbol=sym_u,
                    level_type=ltype,
                    session_date=today,
                    price=px,
                    raw_price=raw_px,
                    basis=basis_today,
                    target_eligible=elig,
                    meta={"source": "futures_volume", "basis_day": today},
                )
                out["developing"].append((ltype, px))
            for ltype in _ALL_VP_TYPES:
                if ltype not in seen_types:
                    store.delete_developing_structural_level(sym_u, ltype, today)
        else:
            for ltype in _ALL_VP_TYPES:
                store.delete_developing_structural_level(sym_u, ltype, today)
            out["skipped"].append("VP_today:no_fresh_futures_or_basis")
    except Exception:
        log.debug("level_ledger structural VP capture failed", exc_info=True)
        out["skipped"].append("VP")

    try:
        n_stale = store.delete_stale_developing_structural_levels(sym_u, today)
        if n_stale:
            out["skipped"].append(f"stale_developing_structural_dropped:{n_stale}")
    except Exception:
        log.debug("level_ledger stale structural cleanup failed", exc_info=True)

    # ── Daily snapshot archive (permanent record in structural_daily_snapshots) ──
    try:
        spot_f = float(spot) if spot and float(spot) > 0 else None
        inside_tpo = (
            bool(float(tpo_prior["val"]) <= spot_f <= float(tpo_prior["vah"]))
            if (spot_f and tpo_prior and tpo_prior.get("val") is not None and tpo_prior.get("vah") is not None)
            else None
        )
        inside_vp = None
        if spot_f and vp_prior and basis_prior is not None and vp_prior.get("val") and vp_prior.get("vah"):
            vp_lo = float(vp_prior["val"]) - float(basis_prior)
            vp_hi = float(vp_prior["vah"]) - float(basis_prior)
            inside_vp = bool(vp_lo <= spot_f <= vp_hi)

        shape_str = None
        if tpo_today:
            from app.market_profile import profile_regime
            reg = profile_regime(tpo_today)
            if reg:
                shape_str = f"{reg['shape']} · {reg['pin']}"

        snap_payload: dict[str, Any] = {
            "symbol": sym_u,
            "session_date": today,
            "prior_day": prior_day,
            "tpo_today": tpo_today,
            "tpo_prior": tpo_prior,
            "vp_today": vp_today,
            "vp_today_basis": basis_today,
            "vp_prior": vp_prior,
            "vp_prior_basis": basis_prior,
        }
        if isinstance(snapshot_context, dict):
            snap_payload.update(snapshot_context)
        store.upsert_structural_daily_snapshot(
            symbol=sym_u,
            session_date=today,
            spot=spot_f,
            basis=basis_today if basis_today is not None else basis_prior,
            inside_tpo_va=inside_tpo,
            inside_vp_va=inside_vp,
            tpo_shape=shape_str,
            payload=snap_payload,
        )
    except Exception:
        log.debug("level_ledger structural daily snapshot failed", exc_info=True)

    return out


def capture_structural_levels_throttled(
    sym: str,
    spot: float,
    tip: str,
    *,
    snapshot_context: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """One structural capture per closed-5m tip per symbol."""
    if _LAST_STRUCT_CAPTURE.get(sym) == tip:
        return None
    _LAST_STRUCT_CAPTURE[sym] = tip
    return capture_structural_levels(sym, spot, snapshot_context=snapshot_context)


def heal_out_of_session_structural_mitigations(sym: str) -> list[dict[str, Any]]:
    """Reopen structural levels whose swept/run stamp came from an out-of-session bar."""
    from data.journal import strike_sr_store as store

    healed: list[dict[str, Any]] = []
    for row in store.list_structural_levels(sym, statuses=("swept", "run")):
        ts = _parse_iso(row.get("mitigated_ts"))
        if ts is None or in_session(ts):
            continue
        store.reopen_structural_level(int(row["id"]))
        healed.append({
            "id": row["id"], "type": row["level_type"], "price": row["price"],
            "was": row["status"], "mitigated_ts": row.get("mitigated_ts"),
        })
    return healed


def apply_structural_mitigation(sym: str, bars_15m: Sequence[Any]) -> list[dict[str, Any]]:
    """Sweep/run check on every ACTIVE structural level using completed 15m cash bars."""
    from data.journal import strike_sr_store as store

    heal_out_of_session_structural_mitigations(sym)
    step = float(config.strike_step_for(sym))
    events: list[dict[str, Any]] = []
    for row in store.list_structural_levels(sym, statuses=("active",)):
        origin = row.get("origin")
        if origin not in ("BELOW", "ABOVE"):
            continue
        res = classify_mitigation(
            float(row["price"]), origin, bars_15m, step, after_ts=_parse_iso(row.get("anchor_ts"))
        )
        if res and res["status"] in ("run", "swept"):
            store.mark_structural_level(int(row["id"]), res["status"], res["ts"])
            events.append({"type": row["level_type"], "price": row["price"], **res})
        else:
            want = res["ts"] if res else None
            if (row.get("pending_run_ts") or None) != want:
                store.set_structural_level_pending(int(row["id"]), want)
    return events


_STRUCT_LABEL = {
    "TPO_POC": "TPO POC",
    "TPO_VAH": "TPO VAH",
    "TPO_VAL": "TPO VAL",
    "VPOC": "VPOC",
    "VP_VAH": "VP VAH",
    "VP_VAL": "VP VAL",
    "VP_HVN_1": "HVN 1",
    "VP_HVN_2": "HVN 2",
    "VP_HVN_3": "HVN 3",
    "VP_LVN_1": "LVN 1",
    "VP_LVN_2": "LVN 2",
}


def structural_chase_state(
    sym: str,
    spot: float | None,
    *,
    today: str | None = None,
    covered_days: set[str] | None = None,
) -> dict[str, Any]:
    """Return 10-session carried/developing/mitigated TPO+VP levels and NEXT/CHASE state."""
    from data.journal import strike_sr_store as store

    sym_u = config.index_key(sym)
    today = today or datetime.now(IST).strftime("%Y-%m-%d")
    step = float(config.strike_step_for(sym_u))
    rows = store.list_structural_levels(sym_u, statuses=("developing", "active", "swept", "run"))
    if covered_days is None:
        try:
            covered_days = covered_session_days(sym_u)
        except Exception:
            log.warning("level_ledger: structural coverage read failed for %s", sym_u, exc_info=True)
            covered_days = set()

    items: list[dict[str, Any]] = []
    for r in rows:
        status = str(r.get("status") or "")
        sd = str(r.get("session_date") or "")
        if status == "developing" and sd != today:
            continue
        if status in ("swept", "run") and str(r.get("mitigated_ts") or "")[:10] != today:
            continue
        ltype = str(r.get("level_type") or "")
        is_dev = status == "developing"
        when = "today" if sd == today else "prior"
        base_lbl = _STRUCT_LABEL.get(ltype, ltype)
        if is_dev:
            tag = (
                "dPOC" if ltype == "TPO_POC" else
                "dVAH" if ltype == "TPO_VAH" else
                "dVAL" if ltype == "TPO_VAL" else
                "sVPOC" if ltype == "VPOC" else
                "sVAH" if ltype == "VP_VAH" else
                "sVAL" if ltype == "VP_VAL" else
                base_lbl.replace("HVN", "sHVN").replace("LVN", "sLVN")
            )
        else:
            tag = base_lbl
        miss: list[str] = []
        if status == "active" and sd and sd < today and covered_days is not None:
            miss = unchecked_days(sd, today, covered_days, include_anchor=False)
        px = float(r["price"])
        items.append({
            "id": f"ledger_{ltype.lower()}_{sd}",
            "level_type": ltype,
            "tag": tag,
            "label": f"{base_lbl} ({when}{', developing' if is_dev else ''})",
            "kind": "tpo" if ltype.startswith("TPO_") else "vp",
            "price": round(px, 1),
            "raw_price": r.get("raw_price"),
            "basis": r.get("basis"),
            "origin": r.get("origin"),
            "status": status,
            "target_eligible": bool(r.get("target_eligible", 1)) and status == "active",
            "map_only": ltype.startswith("VP_LVN") or is_dev,
            "session_date": sd,
            "mitigated_ts": r.get("mitigated_ts") if status in ("swept", "run") else None,
            "pending_run_ts": r.get("pending_run_ts") if status == "active" else None,
            "unchecked_days": miss,
            "unverified": bool(miss),
            "distance_pts": round(px - float(spot), 1) if (spot and float(spot) > 0) else None,
            "distance_steps": round((px - float(spot)) / step, 1) if (spot and float(spot) > 0) else None,
        })

    items.sort(key=lambda x: -float(x["price"]))
    nxt_up = nxt_dn = None
    chase = None
    if spot and float(spot) > 0:
        spot_f = float(spot)
        eligible = [it for it in items if it["status"] == "active" and it["target_eligible"]]
        above = [it for it in eligible if it["price"] >= spot_f]
        below = [it for it in eligible if it["price"] < spot_f]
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
                    "because": f"{last['status'].upper()} of {last['price']:.0f} {last['tag']} ({hhmm})",
                    "target": target,
                }
    return {
        "spot": float(spot) if spot else None,
        "step": step,
        "items": items,
        "next_above": nxt_up,
        "next_below": nxt_dn,
        "chase": chase,
    }

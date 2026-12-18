"""Expiry-desk final-window measurements. Pure, hand-checkable, no verdict.

Synthetic forward is put-call parity at the listed strike nearest spot:
``K + call − put``. On expiry day the discount is treated as 1 and that
assumption is logged. These numbers locate the book. They are not an entry.
"""
from __future__ import annotations

from datetime import datetime, timedelta

# Afternoon box: look back this many minutes; refuse a width until the tape
# actually spans AFTERNOON_BOX_MIN_SPAN_MIN. Named so 90–120 cannot drift.
AFTERNOON_BOX_LOOKBACK_MIN = 120
AFTERNOON_BOX_MIN_SPAN_MIN = 90
# Same magnitude as the blast defending cap: a 5% OI drop is a real fall.
TWO_SIDED_COVER = -0.05
FUT_STALE_MIN = 10
DF_EXPIRY_NOTE = "DF≈1 on expiry day (discount ignored)"


def _num(value):
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:  # NaN
        return None
    return out


def leg_price(row: dict | None, side: str) -> tuple[float | None, str | None]:
    """Mid when bid and ask are both present; otherwise last. Blank if neither."""
    if not row:
        return None, None
    bid = _num(row.get(f"{side}_bid"))
    ask = _num(row.get(f"{side}_ask"))
    if bid is not None and ask is not None and ask >= bid and ask > 0:
        return round((bid + ask) / 2.0, 4), "mid"
    last = _num(row.get(f"{side}_ltp"))
    if last is not None and last > 0:
        return last, "last"
    return None, None


def nearest_strike_row(oi_strikes, spot: float) -> dict | None:
    if not oi_strikes or not spot:
        return None
    best = None
    best_d = None
    for row in oi_strikes:
        strike = _num(row.get("strike") if isinstance(row, dict) else None)
        if strike is None:
            continue
        dist = abs(strike - float(spot))
        if best_d is None or dist < best_d:
            best, best_d = row, dist
    return best


def listed_strikes(oi_strikes) -> list[float]:
    out = []
    for row in oi_strikes or []:
        strike = _num(row.get("strike") if isinstance(row, dict) else None)
        if strike is not None:
            out.append(strike)
    return out


def synthetic_atm(strikes, forward: float) -> float | None:
    ks = [float(k) for k in strikes if k is not None]
    if not ks or forward is None:
        return None
    return min(ks, key=lambda k: abs(k - float(forward)))


def row_at(oi_strikes, strike) -> dict | None:
    if strike is None:
        return None
    for row in oi_strikes or []:
        got = _num(row.get("strike") if isinstance(row, dict) else None)
        if got is not None and abs(got - float(strike)) < 1e-6:
            return row
    return None


def synthetic_pack(oi_strikes, spot: float) -> dict:
    """Synthetic forward, ATM, straddle. Missing premium → blank fields, never a guess."""
    blank = {
        "k": None,
        "call": None,
        "put": None,
        "call_src": None,
        "put_src": None,
        "forward": None,
        "spot_gap": None,
        "atm": None,
        "straddle": None,
        "straddle_pct": None,
        "df_note": DF_EXPIRY_NOTE,
        "note": "synthetic blank — call or put missing at the nearest strike",
    }
    row = nearest_strike_row(oi_strikes, spot)
    if row is None:
        blank["note"] = "synthetic blank — no listed strike near spot"
        return blank
    strike = _num(row.get("strike"))
    call, call_src = leg_price(row, "call")
    put, put_src = leg_price(row, "put")
    if strike is None or call is None or put is None:
        blank["k"] = strike
        blank["call"] = call
        blank["put"] = put
        blank["call_src"] = call_src
        blank["put_src"] = put_src
        return blank
    forward = round(strike + call - put, 2)
    atm = synthetic_atm(listed_strikes(oi_strikes), forward)
    atm_row = row_at(oi_strikes, atm)
    ac, _ = leg_price(atm_row, "call") if atm_row else (None, None)
    ap, _ = leg_price(atm_row, "put") if atm_row else (None, None)
    straddle = None if ac is None or ap is None else round(ac + ap, 2)
    pct = None if straddle is None or forward <= 0 else round(100.0 * straddle / forward, 4)
    gap = None if not spot else round(float(spot) - forward, 2)
    return {
        "k": strike,
        "call": call,
        "put": put,
        "call_src": call_src,
        "put_src": put_src,
        "forward": forward,
        "spot_gap": gap,
        "atm": atm,
        "straddle": straddle,
        "straddle_pct": pct,
        "df_note": DF_EXPIRY_NOTE,
        "note": "",
    }


def afternoon_box(samples: list[dict], now: datetime) -> dict:
    """High−low of synthetic over the lookback. Incomplete tape → blank width."""
    out = {
        "lookback_min": AFTERNOON_BOX_LOOKBACK_MIN,
        "min_span_min": AFTERNOON_BOX_MIN_SPAN_MIN,
        "high": None,
        "low": None,
        "pts": None,
        "span_min": None,
        "n": 0,
        "note": "afternoon box blank — synthetic tape missing",
    }
    if now is None:
        return out
    floor = now - timedelta(minutes=AFTERNOON_BOX_LOOKBACK_MIN)
    kept = []
    for sample in samples or []:
        ts = sample.get("ts")
        fwd = _num(sample.get("fwd"))
        if ts is None or fwd is None:
            continue
        if ts < floor or ts > now:
            continue
        kept.append((ts, fwd))
    out["n"] = len(kept)
    if len(kept) < 2:
        return out
    kept.sort(key=lambda x: x[0])
    span = (kept[-1][0] - kept[0][0]).total_seconds() / 60.0
    out["span_min"] = round(span, 1)
    high = max(v for _, v in kept)
    low = min(v for _, v in kept)
    out["high"] = round(high, 2)
    out["low"] = round(low, 2)
    if span + 1e-9 < AFTERNOON_BOX_MIN_SPAN_MIN:
        out["note"] = (
            f"afternoon box blank — tape spans {span:.0f} min, "
            f"need {AFTERNOON_BOX_MIN_SPAN_MIN}"
        )
        return out
    out["pts"] = round(high - low, 2)
    out["note"] = ""
    return out


def two_sided_decay(call_cover, put_cover) -> bool | None:
    """True when both sides' short-window OI fell. Settlement-decay context, not ignition."""
    c = _num(call_cover)
    p = _num(put_cover)
    if c is None or p is None:
        return None
    return bool(c <= TWO_SIDED_COVER and p <= TWO_SIDED_COVER)


def max_oi_strikes(oi_strikes) -> tuple[float | None, float | None]:
    call_k = put_k = None
    call_oi = put_oi = None
    for row in oi_strikes or []:
        strike = _num(row.get("strike"))
        if strike is None:
            continue
        c = _num(row.get("call_oi")) or 0.0
        p = _num(row.get("put_oi")) or 0.0
        if call_oi is None or c > call_oi:
            call_k, call_oi = strike, c
        if put_oi is None or p > put_oi:
            put_k, put_oi = strike, p
    return call_k, put_k


def concentration_distances(forward, levels, oi_strikes) -> dict:
    """Points from synthetic to gamma walls and to max OI strikes. Walls stay gamma."""
    fwd = _num(forward)
    call_wall = _num(getattr(levels, "call_wall", None) if levels is not None else None)
    put_wall = _num(getattr(levels, "put_wall", None) if levels is not None else None)
    max_call, max_put = max_oi_strikes(oi_strikes)

    def dist(level):
        if fwd is None or level is None or level <= 0:
            return None
        return round(fwd - float(level), 2)

    return {
        "call_wall": call_wall if call_wall and call_wall > 0 else None,
        "put_wall": put_wall if put_wall and put_wall > 0 else None,
        "max_call_oi": max_call,
        "max_put_oi": max_put,
        "synth_minus_call_wall": dist(call_wall),
        "synth_minus_put_wall": dist(put_wall),
        "synth_minus_max_call_oi": dist(max_call),
        "synth_minus_max_put_oi": dist(max_put),
    }


def _parse_hhmm(day: str, hhmm: str) -> datetime | None:
    try:
        parts = str(hhmm).strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        s = int(float(parts[2])) if len(parts) > 2 else 0
        y, mo, d = [int(x) for x in str(day)[:10].split("-")]
        return datetime(y, mo, d, h, m, s)
    except (TypeError, ValueError, IndexError):
        return None


def futures_five_min(rows: list[dict], day: str, now: datetime, box: dict | None) -> dict:
    """Last completed 5-minute futures bucket vs the synthetic afternoon box.

    Snapshot tape is often ~5-min already. Close is the last price in the bucket.
    Missing tape fails loud. This is a location vs the box, not a breakout call.
    """
    out = {
        "close": None,
        "bucket": None,
        "rvol": None,
        "rvol_note": "",
        "vs_box": None,
        "note": "futures 5-min close unavailable",
        "age_min": None,
    }
    timed = []
    for row in rows or []:
        ts = _parse_hhmm(day, row.get("time_ist") or "")
        px = _num(row.get("price"))
        vol = _num(row.get("volume"))
        if ts is None or px is None:
            continue
        if ts > now:
            continue
        timed.append((ts, px, vol))
    if not timed:
        return out
    timed.sort(key=lambda x: x[0])
    last_ts, last_px, last_vol = timed[-1]
    age = (now - last_ts).total_seconds() / 60.0
    out["age_min"] = round(age, 1)
    if age > FUT_STALE_MIN:
        out["note"] = f"futures tape stale — last print {age:.0f} min ago"
        out["close"] = round(last_px, 2)
        return out

    # Completed bucket: floor last print to 5 minutes; if the last print is inside
    # the current unfinished bucket, use the previous completed one when present.
    def bucket_start(ts: datetime) -> datetime:
        minute = (ts.minute // 5) * 5
        return ts.replace(minute=minute, second=0, microsecond=0)

    last_bucket = bucket_start(last_ts)
    current_bucket = bucket_start(now)
    use_bucket = last_bucket if last_bucket < current_bucket else (
        last_bucket - timedelta(minutes=5)
    )
    bucket_rows = [item for item in timed if use_bucket <= item[0] < use_bucket + timedelta(minutes=5)]
    if not bucket_rows:
        # Tape is coarser than 5 min: use the last print as the close and say so.
        close_px = last_px
        out["bucket"] = last_ts.strftime("%H:%M")
        out["note"] = "futures close from last snapshot (tape coarser than 5 min)"
    else:
        close_px = bucket_rows[-1][1]
        out["bucket"] = use_bucket.strftime("%H:%M")
        out["note"] = ""
    out["close"] = round(float(close_px), 2)

    if len(timed) >= 2 and last_vol is not None and timed[-2][2] is not None:
        dt_min = max((timed[-1][0] - timed[-2][0]).total_seconds() / 60.0, 1.0)
        dvol = last_vol - timed[-2][2]
        if dvol > 0:
            per_min = dvol / dt_min
            try:
                from sentinel.engine.rvol import compute_tod_rvol
                inst = str((rows[0] or {}).get("symbol") or "NIFTY")
                out["rvol"] = compute_tod_rvol(last_ts, per_min, instrument=inst)
                out["rvol_note"] = "approx from snapshot Δvolume / minutes"
            except Exception:
                out["rvol"] = None
                out["rvol_note"] = "RVOL unavailable"
        else:
            out["rvol_note"] = "RVOL blank — snapshot volume did not rise"
    else:
        out["rvol_note"] = "RVOL blank — need two futures snapshots"

    box = box or {}
    high, low, pts = _num(box.get("high")), _num(box.get("low")), _num(box.get("pts"))
    if pts is None or high is None or low is None or out["close"] is None:
        out["vs_box"] = None
        if not out["note"]:
            out["note"] = "box incomplete — futures close not compared"
    elif out["close"] > high:
        out["vs_box"] = "above"
    elif out["close"] < low:
        out["vs_box"] = "below"
    else:
        out["vs_box"] = "inside"
    return out

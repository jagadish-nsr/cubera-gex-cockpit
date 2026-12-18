"""Expiry-tab read and the every-day session strip.

The location score in ``evaluate_dashboard_gamma_blast`` is unchanged. This
module adds the crossover grade, the Nifty study gate, and the cockpit strip.
It does not place an order. Lots and steps come from ``config.INDICES``.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config
from app.gammablast import (
    detect_crossovers_spot,
    grade_blast,
    next_strike,
    pick_anchors,
    spot_series_for,
)

_IST = timezone(timedelta(hours=5, minutes=30))


class NotExpiryError(ValueError):
    """Freeze is an expiry-day action. Off expiry nothing is written."""

_LOCK = threading.Lock()
_STORE: dict[str, dict] = {}
_HELD: dict[str, tuple[datetime, dict]] = {}
HOLD_GRACE_S = 90
_ROOT = Path(__file__).resolve().parents[1] / "data" / "journal" / "expiry_desk"


def reset_expiry_desk() -> None:
    """Tests start from an empty book."""
    with _LOCK:
        _STORE.clear()
        _HELD.clear()


def _key(symbol: str) -> str:
    return config.index_key(symbol)


def _ist(now) -> datetime:
    """Same clock rule as evaluate_dashboard_gamma_blast: a naive stamp is UTC."""
    if now is None:
        now = datetime.utcnow()
    if getattr(now, "tzinfo", None) is None:
        return now + timedelta(hours=5, minutes=30)
    return now.astimezone(_IST).replace(tzinfo=None, microsecond=0)


def expiry_session(symbol: str, dt: datetime) -> bool:
    """Calendar truth for the freeze gate (data.session_flags). Fail loud on error."""
    from data.session_flags import is_expiry_day

    return bool(is_expiry_day(symbol, dt.strftime("%Y-%m-%d")))


def _mins(dt: datetime) -> int:
    return dt.hour * 60 + dt.minute


def _hhmm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def _stamp(dt: datetime) -> str:
    """Second-resolution print key so sub-minute polls do not overwrite each other."""
    return dt.strftime("%H:%M:%S")


def _flock_desk(lock_file) -> bool:
    """Best-effort exclusive flock (no-op when unavailable)."""
    try:
        import fcntl

        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        return True
    except (ImportError, OSError, AttributeError):
        return False


def _read_book_unlocked(path: Path, day: str) -> dict:
    fresh = {"date": day, "freeze": None, "points": {}}
    if not path.exists():
        return fresh
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("date") == day:
            return raw
    except (OSError, json.JSONDecodeError):
        pass
    return fresh


def _write_book_unlocked(path: Path, book: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(book), encoding="utf-8")
    tmp.replace(path)


def _with_book(symbol: str, day: str, fn):
    """Load → ``fn(book)`` → save under thread lock + per-symbol file flock.

    Headless capture and the cockpit both mutate the desk JSON; without a file
    flock concurrent writers can clobber each other's points/cross.
    ``fn`` may mutate ``book`` in place and optionally return a value.
    """
    key = _key(symbol)
    path = _ROOT / f"{key}.json"
    lock_path = _ROOT / f".{key}.desk.lock"
    _ROOT.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        with lock_path.open("a+", encoding="utf-8") as lock_file:
            _flock_desk(lock_file)
            book = _read_book_unlocked(path, day)
            out = fn(book)
            _write_book_unlocked(path, book)
            _STORE[key] = book
            return book if out is None else out


def _load(symbol: str, day: str) -> dict:
    """Fresh on-disk book for ``day`` (under flock). Updates the in-process cache."""
    key = _key(symbol)
    path = _ROOT / f"{key}.json"
    lock_path = _ROOT / f".{key}.desk.lock"
    _ROOT.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        with lock_path.open("a+", encoding="utf-8") as lock_file:
            _flock_desk(lock_file)
            book = _read_book_unlocked(path, day)
            _STORE[key] = book
            return book


def _save(symbol: str) -> None:
    """Persist the cached book under flock. Prefer ``_with_book`` for mutations."""
    key = _key(symbol)
    book = _STORE.get(key)
    if not book:
        return
    day = str(book.get("date") or "")
    if not day:
        return
    path = _ROOT / f"{key}.json"
    lock_path = _ROOT / f".{key}.desk.lock"
    try:
        _ROOT.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with lock_path.open("a+", encoding="utf-8") as lock_file:
                _flock_desk(lock_file)
                # Re-merge points from disk so a concurrent writer is not clobbered
                # when a legacy caller still does load→mutate→_save.
                disk = _read_book_unlocked(path, day)
                if disk.get("points") or book.get("points"):
                    merged_pts = dict(disk.get("points") or {})
                    merged_pts.update(book.get("points") or {})
                    book = dict(book)
                    book["points"] = merged_pts
                    if disk.get("freeze") and not book.get("freeze"):
                        book["freeze"] = disk["freeze"]
                    if disk.get("cross") and not book.get("cross"):
                        book["cross"] = disk["cross"]
                _write_book_unlocked(path, book)
                _STORE[key] = book
    except OSError:
        return


def _premiums(oi_strikes, strike):
    if strike is None:
        return None, None, None, None
    for row in oi_strikes or []:
        try:
            if float(row.get("strike")) != float(strike):
                continue
        except (TypeError, ValueError):
            continue
        return row.get("call_ltp"), row.get("put_ltp"), row.get("call_oi"), row.get("put_oi")
    return None, None, None, None


def parity_strike(oi_strikes, spot: float) -> float | None:
    """Listed strike that minimises |call − put|. Nearest spot when premiums are missing."""
    best_k = None
    best_d = None
    nearest = None
    nearest_d = None
    for row in oi_strikes or []:
        try:
            k = float(row.get("strike"))
        except (TypeError, ValueError):
            continue
        if spot and spot > 0:
            dist = abs(k - float(spot))
            if nearest_d is None or dist < nearest_d:
                nearest, nearest_d = k, dist
        call, put = row.get("call_ltp"), row.get("put_ltp")
        if call is None or put is None:
            continue
        try:
            gap = abs(float(call) - float(put))
        except (TypeError, ValueError):
            continue
        if best_d is None or gap < best_d:
            best_k, best_d = k, gap
    return best_k if best_k is not None else nearest


def freeze_now(symbol: str, oi_strikes, spot: float, magnet: float, now=None) -> dict:
    """Lock ATM, magnet, and the parity strike immediately. Manual, before 13:45.

    Expiry days only. Off expiry this raises NotExpiryError and writes nothing.
    """
    dt = _ist(now)
    if not expiry_session(symbol, dt):
        raise NotExpiryError("not_expiry")
    day = dt.strftime("%Y-%m-%d")
    anchors = pick_anchors(oi_strikes, float(spot or 0), float(magnet or 0) if magnet else None)
    parity = parity_strike(oi_strikes, float(spot or 0))

    def mut(book):
        book["freeze"] = {
            "atm": anchors.get("atm"),
            "magnet": anchors.get("magnet"),
            "parity": parity,
            "manual": True,
            "hhmm": _hhmm(dt),
        }
        return dict(book["freeze"])

    return _with_book(symbol, day, mut)


def _ensure_freeze(symbol: str, oi_strikes, spot: float, magnet: float, dt: datetime) -> dict | None:
    day = dt.strftime("%Y-%m-%d")
    if _mins(dt) < 13 * 60 + 45:
        book = _load(symbol, day)
        return book.get("freeze")
    anchors = pick_anchors(oi_strikes, float(spot or 0), float(magnet or 0) if magnet else None)
    parity = parity_strike(oi_strikes, float(spot or 0))

    def mut(book):
        if book.get("freeze"):
            return book["freeze"]
        book["freeze"] = {
            "atm": anchors.get("atm"),
            "magnet": anchors.get("magnet"),
            "parity": parity,
            "manual": False,
            "hhmm": "13:45",
        }
        return book["freeze"]

    return _with_book(symbol, day, mut)


def _note_point(symbol: str, day: str, stamp: str, strike: float, spot: float, oi_strikes) -> None:
    call, put, coi, poi = _premiums(oi_strikes, strike)
    if not spot:
        return
    ahead_up = next_strike(oi_strikes, float(strike), "up")
    ahead_dn = next_strike(oi_strikes, float(strike), "down")
    _, _, up_c, _ = _premiums(oi_strikes, ahead_up) if ahead_up is not None else (None, None, None, None)
    _, _, _, dn_p = _premiums(oi_strikes, ahead_dn) if ahead_dn is not None else (None, None, None, None)

    def mut(book):
        nonlocal call, put, coi, poi
        pts = book.setdefault("points", {})
        # Thin polls must not open desk holes — carry last premiums under the flock.
        if call is None or put is None:
            if not pts:
                return False
            from app.blast_study import _mins as _m
            last_key = max(pts, key=lambda t: _m(t))
            prior = pts.get(last_key) or {}
            if call is None:
                call = prior.get("call_ltp")
            if put is None:
                put = prior.get("put_ltp")
            if coi is None:
                coi = prior.get("call_oi")
            if poi is None:
                poi = prior.get("put_oi")
            if call is None or put is None:
                return False
        pts[stamp] = {
            "spot": float(spot),
            "call_ltp": float(call),
            "put_ltp": float(put),
            "call_oi": None if coi is None else float(coi),
            "put_oi": None if poi is None else float(poi),
            "ahead_up": None if ahead_up is None else float(ahead_up),
            "ahead_dn": None if ahead_dn is None else float(ahead_dn),
            "ahead_up_call_oi": None if up_c is None else float(up_c),
            "ahead_dn_put_oi": None if dn_p is None else float(dn_p),
        }
        return True

    _with_book(symbol, day, mut)


def _disp_series(points: dict, k: float) -> tuple[list[tuple[str, float]], str]:
    """(stamp, displacement) per print. Spot − K once two prints carry spot, else call − put
    (parity: C − P ≈ S − K). The basis is returned so the UI can say which one it used."""
    from app.blast_study import _mins as _m

    timed = sorted(points, key=lambda t: _m(t))
    spot_prints = [t for t in timed if points[t].get("spot") is not None]
    if len(spot_prints) >= 2:
        return [(t, float(points[t]["spot"]) - float(k)) for t in spot_prints], "spot"
    out = []
    for t in timed:
        c, p = points[t].get("call_ltp"), points[t].get("put_ltp")
        if c is None or p is None:
            continue
        out.append((t, float(c) - float(p)))
    return out, "premium"


def _cross(points: dict, k: float, *, symbol: str | None = None,
           since: datetime | None = None) -> dict:
    """Latest sign change of the displacement. Prefer the ~10s spot lane when dense enough."""
    if symbol and k is not None:
        spot_lane = spot_series_for(symbol, since=since)
        if len(spot_lane) >= 2:
            evs = detect_crossovers_spot(spot_lane, float(k))
            if evs:
                last = evs[-1]
                direction = "up" if last.get("to") == "call_rich" else "down"
                return {
                    "state": "crossed",
                    "basis": "spot_lane",
                    "hhmm": str(last.get("time_ist") or "")[:8],
                    "direction": direction,
                }
    series, basis = _disp_series(points, k)
    prev = None
    found = None
    for stamp, disp in series:
        sign = 1 if disp > 0 else -1 if disp < 0 else 0
        if sign == 0:
            continue
        if prev is not None and sign != prev:
            found = {"hhmm": stamp, "direction": "up" if sign > 0 else "down"}
        prev = sign
    if not found:
        return {"state": "no_cross", "basis": basis}
    return {"state": "crossed", "basis": basis, **found}


def _cross_state(points: dict, k: float, *, step: float | None = None,
                 symbol: str | None = None, since: datetime | None = None) -> dict:
    """Confirm from the study persistence break; keep grading that break after chop.

    A raw sign flip is only an unconfirmed hint. Once ``persistence_cross`` fires,
    that break (time + direction) is the cross of record for the rest of the
    session — matching ``hero_verdict_at`` / FADE on a failed first break.

    Sensex 10 Dec: first persistence was up ~13:46; later flips went down while
    chop hugged K. Requiring latest flip == first break dropped ``confirmed``,
    froze ``book.cross`` at 13:54, and left afternoon ``cross_score`` blank even
    though desk points kept writing through 15:40.
    """
    from app.blast_study import persistence_cross, series_from_points, study_margin_pts

    frame = series_from_points(points, k)
    margin = study_margin_pts(step)
    brk = persistence_cross(frame, margin=margin) if frame is not None else None
    if brk:
        # Grade window starts when the break first cleared the margin (arm start),
        # not when the 45s dwell completed.
        hhmm = str(brk.get("time_ist") or "")
        try:
            arm_start = float(brk.get("mins"))
            match = frame.loc[(frame["mins"] - arm_start).abs() < 1e-6]
            if len(match):
                hhmm = str(match.iloc[0]["time_ist"])
        except (TypeError, ValueError, KeyError):
            pass
        return {
            "state": "crossed",
            "confirmed": True,
            "basis": "persistence",
            "hhmm": hhmm[:8] if len(hhmm) >= 5 else hhmm,
            "direction": brk["direction"],
        }
    cross = _cross(points, k, symbol=symbol, since=since)
    if cross.get("state") != "crossed":
        return {**cross, "confirmed": False}
    return {**cross, "confirmed": False}


def _grade_cross(points: dict, cross: dict, k: float, oi_strikes, step: float) -> dict | None:
    if cross.get("state") != "crossed":
        return None
    from app.blast_study import _mins as _m

    direction = cross["direction"]
    side = "call" if direction == "up" else "put"
    cross_key = cross["hhmm"]
    ordered_keys = [t for t in sorted(points, key=lambda x: _m(x)) if _m(t) >= _m(cross_key)]
    ordered = [points[t] for t in ordered_keys]
    if len(ordered) < 1:
        return None
    oi_key = f"{side}_oi"
    px_key = f"{side}_ltp"
    start, end = ordered[0], ordered[-1]
    oi0, oi1 = start.get(oi_key), end.get(oi_key)
    p0, p1 = start.get(px_key), end.get(px_key)
    if not oi0:
        return None
    cover = (float(oi1) - float(oi0)) / float(oi0) if oi1 is not None else 0.0
    prem = (float(p1) / float(p0) - 1.0) if (p0 and p1) else None
    ahead = next_strike(oi_strikes, float(k), direction)
    if ahead is None and step:
        ahead = float(k) + step if direction == "up" else float(k) - step
    _, _, ahead_c, ahead_p = _premiums(oi_strikes, ahead) if ahead is not None else (None, None, None, None)
    _, _, here_c, here_p = _premiums(oi_strikes, k)
    ahead_oi = ahead_c if direction == "up" else ahead_p
    here_oi = here_c if direction == "up" else here_p
    wall_ratio = None
    if ahead_oi and here_oi and float(here_oi) > 0:
        wall_ratio = float(ahead_oi) / float(here_oi)
    ahead_key = "ahead_up_call_oi" if direction == "up" else "ahead_dn_put_oi"
    a0, a1 = start.get(ahead_key), end.get(ahead_key)
    wall_frac = None
    try:
        if a0 is not None and float(a0) > 0 and a1 is not None:
            wall_frac = (float(a1) - float(a0)) / float(a0)
    except (TypeError, ValueError):
        wall_frac = None
    graded = grade_blast(cover, prem, wall_ratio, wall_frac)
    last_key = ordered_keys[-1] if ordered_keys else cross_key
    elapsed = _hhmm_delta(cross_key, last_key)
    clock = None
    notice = False
    if graded["score"] >= 60 and elapsed is not None and elapsed <= 5:
        clock = "fast"
    elif graded["score"] >= 60:
        clock = "slow"
    elif elapsed is not None and elapsed <= 5:
        clock = "watching"
        notice = graded["score"] >= 45
    else:
        clock = "none"
    return {
        "grade": graded["grade"],
        "score": graded["score"],
        "cover_frac": round(cover, 4),
        "wall_frac": None if wall_frac is None else round(wall_frac, 4),
        "clock": clock,
        "notice": notice,
        "cross_hhmm": cross_key[:5],
        "direction": direction,
        "elapsed_min": elapsed,
        "weights": {
            "ignition": round(50.0 * float(graded["ignition"]), 1),
            "thrust": round(20.0 * float(graded["thrust"]), 1),
            "path": round(30.0 * float(graded["path"]), 1),
        },
    }


def _hhmm_delta(a: str, b: str) -> int | None:
    try:
        ah, am = str(a)[:5].split(":")
        bh, bm = str(b)[:5].split(":")
        return (int(bh) * 60 + int(bm)) - (int(ah) * 60 + int(am))
    except (ValueError, AttributeError):
        return None


def _study(points: dict, k: float, *, step: float | None = None) -> dict | None:
    """Live study uses the same point-in-time engine as offline replay (incl. trail / flat exits)."""
    from app.blast_study import FLAT_BY, TRAIL_PTS, replay_series, series_from_points, study_margin_pts

    frame = series_from_points(points, k)
    if frame is None:
        return None
    margin = study_margin_pts(step)
    rows = replay_series(frame, k, margin=margin, step=step)
    if not rows:
        return None
    last = rows[-1]
    state = last.get("state") or "WATCH"
    trade = str(last.get("action") or "—")
    trail = int(TRAIL_PTS)
    try:
        if step is not None and float(step) > 0:
            from app.blast_study import STEP
            trail = int(round(float(TRAIL_PTS) * (float(step) / float(STEP))))
    except (TypeError, ValueError):
        trail = int(TRAIL_PTS)
    if trade.startswith("ENTER"):
        action = f"Paper {trade}. Trail {trail}. Flat {FLAT_BY}. Nothing is staged."
    elif trade.startswith("HOLD"):
        action = f"Paper HOLD. Trail {trail} from best excursion. Flat {FLAT_BY}. Nothing is staged."
    elif trade.startswith("EXIT"):
        action = f"Paper {trade}. Nothing is staged."
    elif state == "FADE":
        action = "Paper flat. The break failed. Nothing is staged."
    else:
        action = f"No entry yet. Trail {trail}. Flat {FLAT_BY}."
    return {
        "state": state,
        "dir": last.get("dir"),
        "rdelta": last.get("rdelta"),
        "move3": last.get("move3"),
        "action": action,
        "trade": trade,
        "step": None if step is None else float(step),
    }


def _hold(symbol: str, blast: dict, now: datetime) -> dict:
    key = _key(symbol)
    score = blast.get("score")
    if score is not None and blast.get("is_expiry"):
        with _LOCK:
            _HELD[key] = (now, dict(blast))
        blast = dict(blast)
        blast["held"] = False
        blast["age_s"] = 0
        return blast
    with _LOCK:
        prev = _HELD.get(key)
    if not prev or not blast.get("is_expiry"):
        return blast
    then, saved = prev
    age = (now - then).total_seconds()
    if age > HOLD_GRACE_S:
        out = dict(blast)
        out["held"] = False
        out["stale"] = True
        out["age_s"] = int(age)
        return out
    out = dict(saved)
    out["held"] = True
    out["age_s"] = int(age)
    out["description"] = f"Last complete read, {int(age)}s old. {saved.get('description') or ''}"
    return out


def _anchor_rows(freeze: dict | None, oi_strikes, spot: float) -> list[dict]:
    """Three labelled rows (ATM, parity, magnet) even when they share a strike. Premiums are
    the current print at each strike; gap = call − put (parity: ≈ spot − strike)."""
    if not freeze:
        return []
    rows = []
    for label, key in (("ATM", "atm"), ("Parity", "parity"), ("Magnet", "magnet")):
        strike = freeze.get(key)
        if strike is None:
            rows.append({"label": label, "strike": None, "call_ltp": None, "put_ltp": None, "gap": None})
            continue
        call, put, _, _ = _premiums(oi_strikes, float(strike))
        gap = None if call is None or put is None else round(float(call) - float(put), 2)
        rows.append({"label": label, "strike": float(strike),
                     "call_ltp": call, "put_ltp": put, "gap": gap,
                     "spot_minus_strike": round(float(spot) - float(strike), 1) if spot else None})
    return rows


def _next_expiry_label(symbol: str, dt: datetime) -> dict | None:
    """Next scheduled expiry date (holidays respected) from config.INDICES + data.expiry."""
    try:
        from data.expiry import next_monthly_expiry, next_weekly_expiry

        spec = config.INDICES[_key(symbol)]
        ref = dt.date() + timedelta(days=1)
        nxt = (
            next_weekly_expiry(ref, exchange=spec.exchange)
            if spec.has_weekly
            else next_monthly_expiry(ref, exchange=spec.exchange)
        )
        return {"iso": nxt.isoformat(), "label": nxt.strftime("%a %-d %b")}
    except Exception:
        return None


def _oi_strikes_day_df(symbol: str, day: str, source: str | None = None):
    """Load today's per-strike OI CSV (Dhan or NSE journal), or None."""
    try:
        import pandas as pd
        from app.timeseries import OISTRIKES_DHAN_DIR, OISTRIKES_DIR

        key = _key(symbol)
        dirs = (
            [OISTRIKES_DHAN_DIR, OISTRIKES_DIR]
            if str(source or "").lower() == "dhan" or not source
            else [OISTRIKES_DIR, OISTRIKES_DHAN_DIR]
        )
        for base in dirs:
            p = base / key / f"{day}.csv"
            if p.is_file():
                df = pd.read_csv(p)
                if not df.empty:
                    return df
    except Exception:
        return None
    return None


def _premium_series(points: dict, day: str, symbol: str, strike: float | None,
                    source: str | None = None, limit: int = 40) -> list[dict]:
    """Time-ordered {t, call_ltp, put_ltp, spot} at strike for the Expiry line chart."""
    out: list[dict] = []
    for t in sorted(points or {}):
        p = points[t]
        c, pu = p.get("call_ltp"), p.get("put_ltp")
        if c is None or pu is None:
            continue
        out.append({"t": str(t)[:5], "call_ltp": round(float(c), 2),
                    "put_ltp": round(float(pu), 2), "spot": p.get("spot")})
    if len(out) >= 2 or strike is None:
        return out[-limit:]
    df = _oi_strikes_day_df(symbol, day, source)
    if df is None or "strike" not in df.columns or "time_ist" not in df.columns:
        return out
    try:
        import pandas as pd

        sub = df[pd.to_numeric(df["strike"], errors="coerce") == float(strike)].copy()
        if sub.empty:
            return out
        sub = sub.sort_values("time_ist").drop_duplicates("time_ist")
        rows = []
        for _, r in sub.iterrows():
            c = pd.to_numeric(r.get("call_ltp"), errors="coerce")
            pu = pd.to_numeric(r.get("put_ltp"), errors="coerce")
            sp = pd.to_numeric(r.get("spot"), errors="coerce")
            if c != c or pu != pu:
                continue
            rows.append({
                "t": str(r["time_ist"])[:5],
                "call_ltp": round(float(c), 2),
                "put_ltp": round(float(pu), 2),
                "spot": None if sp != sp else round(float(sp), 2),
            })
        return rows[-limit:]
    except Exception:
        return out


def _wall_px(raw) -> float | None:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def _ladder_rows(freeze: dict | None, oi_strikes, levels, spot: float) -> list[dict]:
    """Price-ordered anchor ladder (high to low) for Morning or Afternoon Expiry views.

    ATM, parity, and magnet are always three rows when frozen, even when they share a
    strike or a premium is missing. Walls with no live print are kept as blank rows
    so the subtitle 'three anchors' never outruns the ladder.
    """
    rows: list[dict] = []
    if freeze:
        cw = _wall_px(getattr(levels, "call_wall", None) if levels is not None else None)
        pw = _wall_px(getattr(levels, "put_wall", None) if levels is not None else None)
        hhmm = freeze.get("hhmm") or "13:45"
        rows.append({
            "price": cw, "label": "Call wall" if cw is not None else "Call wall · near book expired",
            "mark": False, "role": "wall",
        })
        rows.append({
            "price": None if freeze.get("parity") is None else float(freeze["parity"]),
            "label": "Study K · minimum |call − put|", "mark": True, "role": "parity",
        })
        rows.append({
            "price": round(float(spot), 1) if spot else None,
            "label": "Spot now", "mark": True, "role": "spot",
        })
        rows.append({
            "price": None if freeze.get("atm") is None else float(freeze["atm"]),
            "label": f"ATM frozen {hhmm} · nearest spot", "mark": True, "role": "atm",
        })
        rows.append({
            "price": None if freeze.get("magnet") is None else float(freeze["magnet"]),
            "label": "Magnet", "mark": False, "role": "magnet",
        })
        rows.append({
            "price": pw, "label": "Put wall" if pw is not None else "Put wall · near book expired",
            "mark": False, "role": "wall",
        })
    else:
        mag = getattr(levels, "magnet", None) if levels is not None else None
        live = pick_anchors(oi_strikes, float(spot or 0), float(mag or 0) if mag else None) if oi_strikes else {}
        rows.append({
            "price": round(float(spot), 1) if spot else None,
            "label": "Spot · anchors not frozen", "mark": True, "role": "spot",
        })
        rows.append({
            "price": None if live.get("atm") is None else float(live["atm"]),
            "label": "Live nearest strike", "mark": False, "role": "atm",
        })
        rows.append({
            "price": None if live.get("magnet") is None else float(live["magnet"]),
            "label": "Live magnet", "mark": False, "role": "magnet",
        })
    priced = [r for r in rows if r.get("price") is not None]
    blank = [r for r in rows if r.get("price") is None]
    priced.sort(key=lambda r: float(r["price"]), reverse=True)
    return priced + blank


def attach_expiry(symbol: str, dash, blast: dict, now=None) -> dict:
    """Add expiry-tab fields onto a location-score card. Non-expiry writes nothing."""
    blast = dict(blast or {})
    dt = _ist(now or getattr(dash, "fetched_at", None))
    cal_expiry = False
    try:
        cal_expiry = expiry_session(symbol, dt)
    except Exception:
        cal_expiry = False
    if not blast.get("is_expiry") and not cal_expiry:
        blast["study_gate"] = "off"
        blast["held"] = False
        blast["expiry_stage"] = "quiet"
        blast["next_expiry"] = _next_expiry_label(symbol, dt)
        blast["lot"] = int(config.INDICES[_key(symbol)].lot_size)
        return blast
    if not blast.get("is_expiry") and cal_expiry:
        # After the F&O close the evaluator can return is_expiry=False even on
        # a calendar expiry day. Keep score/state intact (siren off) while
        # marking the session as an expiry day for the Expiry tab.
        blast["is_expiry"] = True
        blast["session_closed"] = True
    oi = getattr(dash, "oi_strikes", None) or []
    levels = getattr(dash, "levels", None)
    spot = float(getattr(levels, "spot", 0.0) or 0.0)
    magnet = float(getattr(levels, "magnet", 0.0) or 0.0)
    step = float(config.strike_step_for(symbol))
    day = dt.strftime("%Y-%m-%d")
    freeze = _ensure_freeze(symbol, oi, spot, magnet, dt)
    blast["study_gate"] = "on"
    blast["anchors"] = freeze or {}
    blast["frozen"] = bool(freeze)
    blast["watching"] = freeze is None and _mins(dt) < 13 * 60 + 45
    blast["expiry_stage"] = "morning" if blast["watching"] else "afternoon"
    blast["lot"] = int(config.INDICES[_key(symbol)].lot_size)
    blast["step"] = int(step)
    blast["anchor_rows"] = _anchor_rows(freeze, oi, spot)
    blast["ladder_rows"] = _ladder_rows(freeze, oi, levels, spot)
    live_strike = (freeze or {}).get("atm") or (pick_anchors(oi, spot, magnet or None).get("atm") if oi and spot else None)
    book_points = _load(symbol, day).get("points") or {}
    if freeze and freeze.get("parity"):
        k = float(freeze["parity"])
        # Feed the fast spot lane whenever evaluate_dashboard already sampled it.
        try:
            from app.gammablast import _note_spot_sample
            if spot:
                _note_spot_sample(symbol, float(spot), dt)
        except Exception:
            pass
        _note_point(symbol, day, _stamp(dt), k, spot, oi)
        points = _load(symbol, day).get("points") or {}
        book_points = points
        freeze_since = None
        try:
            fh = str((freeze or {}).get("hhmm") or "13:45")
            freeze_since = dt.replace(
                hour=int(fh[:2]), minute=int(fh[3:5]), second=0, microsecond=0,
            )
        except (TypeError, ValueError):
            freeze_since = None
        cross = _cross_state(
            points, k, step=step, symbol=symbol, since=freeze_since,
        )
        if cross.get("state") == "no_cross":
            blast["cross_state"] = "no_cross"
        elif cross.get("confirmed"):
            blast["cross_state"] = "confirmed"
        else:
            blast["cross_state"] = "unconfirmed"
        blast["cross_basis"] = cross.get("basis")
        graded = _grade_cross(points, cross, k, oi, step) if cross.get("confirmed") else None
        if graded:
            cross_row = {**graded, "poll": _stamp(dt)}

            def _mut_cross(book):
                book["cross"] = cross_row

            _with_book(symbol, day, _mut_cross)
            blast["cross_state"] = "confirmed"
            blast["cross_grade"] = graded["grade"]
            blast["cross_score"] = graded["score"]
            blast["cross_cover_frac"] = graded["cover_frac"]
            blast["cross_weights"] = graded["weights"]
            blast["cross_elapsed_min"] = graded["elapsed_min"]
            blast["cross_hhmm"] = graded["cross_hhmm"]
            blast["cross_direction"] = graded["direction"]
            blast["ignition_clock"] = graded["clock"]
            blast["ignition_notice"] = bool(graded["notice"])
            blast["ignition_key"] = f"{day}|{graded['cross_hhmm']}|{freeze['parity']}"
            # The siren's FAKE check reads sustain_grade. From the cross, not the 10-minute tape.
            blast["sustain_grade"] = graded["grade"]
            blast["sustain_score"] = graded["score"]
        study = _study(points, float(freeze["parity"]), step=step)
        if study:
            blast["study_state"] = study["state"]
            blast["study_dir"] = study["dir"]
            blast["study_rdelta"] = study["rdelta"]
            blast["study_move3"] = study["move3"]
            blast["study_action"] = study["action"]
            blast["study_trade"] = study.get("trade")
        else:
            blast["study_state"] = None
            blast["study_action"] = "Study gate waiting until three timed prints exist at the parity strike."
            blast["study_trade"] = None
        # PRD Feature 3: after a confirmed cross, the 0–100 crossover grade is the primary verdict.
        # Location score stays on the card as a separate map (not overwritten for siren gates).
        if blast.get("cross_score") is not None:
            blast["verdict_primary"] = "cross"
            blast["location_score"] = blast.get("score")
        else:
            blast["verdict_primary"] = "location"
            blast["location_score"] = blast.get("score")
    chart_strike = (freeze or {}).get("atm") or live_strike
    blast["premium_series_strike"] = chart_strike
    blast["premium_series"] = _premium_series(
        book_points, day, symbol, chart_strike, getattr(dash, "source", None)
    )
    blast["pin_flag"] = _pin_flag(symbol, dash, dt)
    blast.update(_final_window(symbol, dash, blast, dt, oi, levels, spot))
    return _hold(symbol, blast, dt)


def _note_synth(symbol: str, day: str, stamp: str, fwd: float) -> list[dict]:
    """Keep a same-day synthetic tape on the desk book. Returns samples with ts."""

    def mut(book):
        tape = list(book.get("synth") or [])
        tape.append({"stamp": stamp, "fwd": float(fwd)})
        # One session of 10s-ish polls would be large; keep unique stamps, last 3h.
        by_stamp = {}
        for item in tape:
            key = str(item.get("stamp") or "")
            if key:
                by_stamp[key] = item
        kept = [by_stamp[k] for k in sorted(by_stamp)]
        book["synth"] = kept[-1200:]
        return list(book["synth"])

    raw = _with_book(symbol, day, mut) or []
    out = []
    for item in raw:
        ts = None
        try:
            hhmmss = str(item.get("stamp") or "")
            parts = hhmmss.split(":")
            ts = datetime.strptime(day, "%Y-%m-%d").replace(
                hour=int(parts[0]), minute=int(parts[1]),
                second=int(float(parts[2])) if len(parts) > 2 else 0,
            )
        except (TypeError, ValueError, IndexError):
            continue
        out.append({"ts": ts, "fwd": item.get("fwd")})
    return out


def _futures_rows(symbol: str, day: str, source: str | None) -> list[dict]:
    try:
        from app.futures_buildup import (
            futures_intraday_dir_for,
            load_futures_intraday_day,
        )
        frame = load_futures_intraday_day(
            day, _key(symbol), directory=futures_intraday_dir_for(source),
        )
        if frame is None or getattr(frame, "empty", True):
            other = "dhan" if not str(source or "").lower().startswith("dhan") else "nse"
            frame = load_futures_intraday_day(
                day, _key(symbol), directory=futures_intraday_dir_for(other),
            )
        if frame is None or getattr(frame, "empty", True):
            return []
        return frame.to_dict("records")
    except Exception:
        return []


def _final_window(symbol, dash, blast, dt, oi, levels, spot) -> dict:
    """Anchors + four measurements. Location only — no ALIGNED flag."""
    from app.expiry_anchors import (
        afternoon_box,
        concentration_distances,
        futures_five_min,
        synthetic_pack,
        two_sided_decay,
    )
    from app.gammablast import window_cover_frac

    pack = synthetic_pack(oi, float(spot or 0.0))
    day = dt.strftime("%Y-%m-%d")
    samples = []
    if pack.get("forward") is not None:
        samples = _note_synth(symbol, day, _stamp(dt), float(pack["forward"]))
    # afternoon_box compares naive datetimes; desk dt is IST-naive.
    now_naive = dt.replace(tzinfo=None) if getattr(dt, "tzinfo", None) else dt
    box = afternoon_box(samples, now_naive)
    conc = concentration_distances(pack.get("forward"), levels, oi)
    strike = pack.get("atm") or blast.get("primary_strike")
    call_cover = put_cover = None
    if strike is not None:
        try:
            call_cover = window_cover_frac(symbol, float(strike), "call", dt)
            put_cover = window_cover_frac(symbol, float(strike), "put", dt)
        except Exception:
            call_cover = put_cover = None
    decay = two_sided_decay(call_cover, put_cover)
    fut = futures_five_min(
        _futures_rows(symbol, day, getattr(dash, "source", None)),
        day, now_naive, box,
    )
    oi_ts = getattr(dash, "oi_timestamp", None) or getattr(dash, "fetched_at", None)
    close_min = int(config.blast_close_min(is_expiry=True))
    return {
        "blast_close": f"{close_min // 60:02d}:{close_min % 60:02d}",
        "synthetic": pack.get("forward"),
        "spot_synth_gap": pack.get("spot_gap"),
        "synth_k": pack.get("k"),
        "synth_call": pack.get("call"),
        "synth_put": pack.get("put"),
        "synth_px_src": (
            f"call {pack.get('call_src') or '—'} / put {pack.get('put_src') or '—'}"
        ),
        "synth_atm": pack.get("atm"),
        "synth_straddle": pack.get("straddle"),
        "synth_straddle_pct": pack.get("straddle_pct"),
        "synth_note": pack.get("note") or pack.get("df_note"),
        "df_note": pack.get("df_note"),
        "box_high": box.get("high"),
        "box_low": box.get("low"),
        "box_pts": box.get("pts"),
        "box_span_min": box.get("span_min"),
        "box_note": box.get("note"),
        "synth_minus_call_wall": conc.get("synth_minus_call_wall"),
        "synth_minus_put_wall": conc.get("synth_minus_put_wall"),
        "synth_minus_max_call_oi": conc.get("synth_minus_max_call_oi"),
        "synth_minus_max_put_oi": conc.get("synth_minus_max_put_oi"),
        "max_call_oi_strike": conc.get("max_call_oi"),
        "max_put_oi_strike": conc.get("max_put_oi"),
        "cover_call": None if call_cover is None else round(float(call_cover), 4),
        "cover_put": None if put_cover is None else round(float(put_cover), 4),
        "two_sided_decay": decay,
        "fut_close_5m": fut.get("close"),
        "fut_bucket": fut.get("bucket"),
        "fut_rvol": fut.get("rvol"),
        "fut_vs_box": fut.get("vs_box"),
        "fut_note": fut.get("note") or fut.get("rvol_note"),
        "oi_timestamp": None if oi_ts is None else str(oi_ts),
        "final_window_note": (
            "Location map. Four measurements, no combined verdict. "
            "OI is not flow. Walls are concentration."
        ),
    }


def _pin_flag(symbol: str, dash, dt: datetime) -> str | None:
    """PINNED or UN-PINNED from max pain versus today's value area. No lean word."""
    levels = getattr(dash, "levels", None)
    pin = getattr(levels, "max_pain", None) if levels is not None else None
    if pin is None:
        return None
    try:
        from app.market_profile import BIN_PTS, _spot_for, day_profile

        series = _spot_for(symbol, dt.strftime("%Y-%m-%d"), getattr(dash, "source", None))
        if series is None or len(series) < 30:
            return None
        prof = day_profile(series, bin_pts=BIN_PTS.get(_key(symbol), 5.0))
    except Exception:
        return None
    if not prof:
        return None
    val, vah = prof.get("val"), prof.get("vah")
    if val is None or vah is None:
        return None
    return "PINNED" if float(val) <= float(pin) <= float(vah) else "UN-PINNED"


def _futures_windows(symbol: str, day: str, now: datetime, expiry: bool,
                     source: str | None = None) -> dict:
    try:
        from app.futures_buildup import (
            FUTURES_INTRADAY_DHAN_DIR,
            FUTURES_INTRADAY_DIR,
            classify_futures_buildup,
            load_futures_intraday_day,
        )
    except Exception:
        return {"waiting": True, "windows": [], "quadrant": None}
    key = _key(symbol)
    dirs = (
        [FUTURES_INTRADAY_DHAN_DIR, FUTURES_INTRADAY_DIR]
        if str(source or "").lower() == "dhan" or not source
        else [FUTURES_INTRADAY_DIR, FUTURES_INTRADAY_DHAN_DIR]
    )
    frame = None
    for d in dirs:
        cand = load_futures_intraday_day(day, key, directory=d)
        if cand is not None and not getattr(cand, "empty", True) and len(cand) >= 2:
            frame = cand
            break
    if frame is None or getattr(frame, "empty", True) or len(frame) < 2:
        return {"waiting": True, "windows": [], "quadrant": None}
    import pandas as pd

    df = frame.sort_values("time_ist").drop_duplicates("time_ist")
    last = df.iloc[-1]
    try:
        lh, lm = str(last["time_ist"])[:5].split(":")
        last_m = int(lh) * 60 + int(lm)
    except (ValueError, AttributeError):
        last_m = _mins(now)
    ref_m = min(_mins(now), last_m)

    def _row_at(target: int):
        best = None
        best_m = None
        for _, row in df.iterrows():
            try:
                hh, mm = str(row["time_ist"])[:5].split(":")
                m = int(hh) * 60 + int(mm)
            except (ValueError, AttributeError):
                continue
            if m <= target and (best_m is None or m > best_m):
                best, best_m = row, m
        return best

    def _num(row, col):
        if row is None:
            return None
        v = pd.to_numeric(row.get(col), errors="coerce")
        return float(v) if v == v else None

    def _one(name: str, base, dim: bool) -> dict:
        p0, p1 = _num(base, "price"), _num(last, "price")
        o0, o1 = _num(base, "agg_oi"), _num(last, "agg_oi")
        v0, v1 = _num(base, "agg_vol"), _num(last, "agg_vol")
        dp = None if p0 is None or p1 is None else round(p1 - p0, 1)
        doi = None if o0 is None or o1 is None else round(o1 - o0, 0)
        doi_pct = None if not o0 or doi is None else round(doi / o0 * 100.0, 2)
        turn = None
        if v0 is not None and v1 is not None and o1:
            turn = round((v1 - v0) / o1 * 100.0, 1)
        return {
            "name": name,
            "label": classify_futures_buildup(dp, doi) or "Flat",
            "dprice": dp,
            "doi": doi,
            "doi_pct": doi_pct,
            "turnover_pct": turn,
            "dim": dim,
        }

    open_win = _one("Open", df.iloc[0], False)
    windows = [open_win]
    for minutes in (60, 30, 15, 5):
        base = _row_at(ref_m - minutes)
        if base is None:
            continue
        windows.append(_one(f"{minutes}m", base, expiry and minutes <= 15))
    return {"waiting": False, "quadrant": open_win["label"], "windows": windows}


def _infer_oi_unit(df, lot: int, source: str | None = None) -> str:
    """Lots vs shares for ₹ turnover. Live Dhan is lot-normalized; raw share archives divide evenly by lot."""
    try:
        lot_i = int(lot)
    except (TypeError, ValueError):
        return "lots"
    if lot_i <= 1:
        return "lots"
    col = "call_oi_near" if "call_oi_near" in getattr(df, "columns", []) else (
        "call_oi" if "call_oi" in getattr(df, "columns", []) else None
    )
    if col is None:
        return "lots"
    try:
        import pandas as pd

        vals = pd.to_numeric(df[col], errors="coerce").dropna()
        vals = vals[vals > 0]
        if len(vals) < 8:
            return "lots"
        sample = vals.tail(min(40, len(vals)))
        divisible = (sample % lot_i == 0).mean()
        # Raw Dhan shares: almost always exact multiples of lot and typically >> lot.
        if divisible >= 0.85 and float(sample.median()) >= lot_i * 10:
            src = str(source or "").lower()
            # Prefer shares only when the journal is the Dhan partition (or source says dhan)
            # and the magnitude looks share-denominated. Lot-normalized Dhan is usually smaller.
            if "dhan" in src or float(sample.median()) >= lot_i * 50:
                return "shares"
    except Exception:
        return "lots"
    return "lots"


def _flow_windows(symbol: str, day: str, spot: float, band: float, lot: int,
                  is_expiry: bool, source: str | None = None) -> dict:
    """Rupees added (nearest expiry) across Since open, 60m, 30m, 15m, 5m + day leader.
    Flow names only: put-writing, put-buying, call-writing, call-buying, balanced, thin."""
    df = _oi_strikes_day_df(symbol, day, source)
    if df is None or getattr(df, "empty", True):
        return {"waiting": True, "windows": [], "day_leader": None}
    try:
        from app.oi_footprint import window_footprint
    except Exception:
        return {"waiting": True, "windows": [], "day_leader": None}

    oi_unit = _infer_oi_unit(df, lot, source)
    specs = [("Since open", 420.0, False), ("60m", 60.0, False), ("30m", 30.0, False),
             ("15m", 15.0, is_expiry), ("5m", 5.0, is_expiry)]
    windows = []
    day_leader = None
    for name, mins, dim in specs:
        res = window_footprint(
            df, mins, spot=spot or None, band_pts=band,
            lot_size=float(lot), oi_unit=oi_unit,
        )
        if not res:
            windows.append({"name": name, "cr": 0.0, "label": "thin", "frac": 0.0, "dim": dim})
            continue
        unit = res.get("unit")
        div = 1e7 if unit == "inr" else 1.0
        total_add = float(res.get("put_add") or 0.0) + float(res.get("call_add") or 0.0)
        dom_val = float(res.get("flow_val") or 0.0)
        cr = round(dom_val / div, 2) if unit == "inr" else round(total_add, 0)
        peak_val = res.get("peak_val")
        peak_cr = None if peak_val is None else (round(float(peak_val) / div, 2) if unit == "inr" else round(float(peak_val), 0))
        item = {
            "name": name,
            "cr": cr,
            "total_cr": round(total_add / div, 2) if unit == "inr" else round(total_add, 0),
            "unit": unit,
            "label": res.get("label") or "thin",
            "frac": round(float(res.get("frac") or 0.0) * 100.0, 1),
            "peak_strike": res.get("peak_strike"),
            "peak_side": res.get("peak_side"),
            "peak_kind": res.get("peak_kind"),
            "peak_cr": peak_cr,
            "dim": dim,
        }
        windows.append(item)
        if name == "Since open" and res.get("peak_strike") is not None and peak_cr:
            day_leader = {
                "strike": res.get("peak_strike"),
                "side": res.get("peak_side"),
                "kind": res.get("peak_kind"),
                "cr": peak_cr,
                "unit": unit,
            }
    return {"waiting": False, "windows": windows, "day_leader": day_leader}


def _big_money_profile(symbol: str, day: str, spot: float, *, allow_basis: bool = True) -> dict:
    """Dominant futures contract price-binned profile (single prints >= ₹1 cr; bursts stay out).

    Spot-equivalent translation is suppressed when ``allow_basis`` is False (historical replay
    whose live spot is not the replayed session day).
    """
    try:
        from app.big_money_analysis import PRICE_BIN, analyse
    except Exception:
        return {"waiting": True}
    key = _key(symbol)
    step = float(PRICE_BIN.get(key, 25.0))
    try:
        res = analyse(day, key)
    except Exception:
        res = None
    if not res or not res.get("value_profile"):
        return {"waiting": True, "step": int(step)}
    vp = res["value_profile"]
    heaviest = max(vp, key=lambda r: float(r.get("total") or 0.0))
    top_bins = sorted(vp, key=lambda r: float(r.get("total") or 0.0), reverse=True)[:5]
    top_bins.sort(key=lambda r: float(r["price"]), reverse=True)
    fut_ref = res.get("vp_fut_ref")
    basis = None
    spot_equiv = None
    if allow_basis and fut_ref and spot:
        basis = round(float(fut_ref) - float(spot), 1)
        spot_equiv = round(float(heaviest["price"]) - basis, 1)
    return {
        "waiting": False,
        "expiry": res.get("vp_expiry"),
        "step": int(step),
        "basis": basis,
        "heaviest": {
            "price": heaviest["price"],
            "spot_equiv": spot_equiv,
            "buy": heaviest["buy"],
            "sell": heaviest["sell"],
            "mid": heaviest["mid"],
            "total": heaviest["total"],
        },
        "top_bins": top_bins,
        "n_print": res.get("n_print", 0),
        "sum_cr": res.get("sum_cr", 0.0),
    }


def session_value_scale(op: float, hi: float, lo: float) -> dict:
    """TPO candle axis + off-scale threshold from session OHLC.

    Half-range is floored at 0.4% of the open (PRD). ``axis_*`` expands a tight
    day so the candle scale matches the same floor used for off-scale pins.
    """
    half = max((float(hi) - float(lo)) / 2.0, 0.004 * float(op))
    mid = (float(hi) + float(lo)) / 2.0
    return {
        "half_range": half,
        "mid": mid,
        "axis_high": max(float(hi), mid + half),
        "axis_low": min(float(lo), mid - half),
    }


def session_off_scale(levels, mid: float, half: float) -> list[dict]:
    """Walls/magnet more than 2× half-range from mid are off the TPO candle axis."""
    off = []
    for name in ("call_wall", "put_wall", "magnet"):
        raw = getattr(levels, name, None) if levels is not None else None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if val and abs(val - mid) > 2.0 * half:
            off.append({"label": name.replace("_", " "), "price": round(val, 1)})
    return off


def _bucket_histogram_bins(
    centers,
    weights,
    bin_pts: float,
    *,
    weight_key: str,
    max_rungs: int = 14,
) -> list[dict]:
    """Collapse raw histogram centers into ≤ max_rungs visual rungs (same as TPO).

    ``centers`` / ``weights`` may be list or numpy array — never truth-test them
    (``arr or []`` raises on multi-element ndarrays and blanked the TPO card).
    """
    raw = [] if centers is None else list(centers)
    wts = [] if weights is None else list(weights)
    if not raw or len(raw) != len(wts):
        return []
    bp = float(bin_pts)
    group = max(1, (len(raw) + max_rungs - 1) // max_rungs)
    bins: list[dict] = []
    for i in range(0, len(raw), group):
        px_slice = raw[i : i + group]
        wt_slice = wts[i : i + group]
        bins.append({
            "price": round(float(sum(px_slice) / len(px_slice)), 1),
            "lo": round(float(min(px_slice)) - bp / 2.0, 1),
            "hi": round(float(max(px_slice)) + bp / 2.0, 1),
            weight_key: round(float(sum(wt_slice)), 1),
        })
    bins.sort(key=lambda r: r["price"], reverse=True)
    return bins


def _shared_session_bins(
    tpo_centers,
    tpo_counts,
    vp_centers,
    vp_volumes,
    bin_pts: float,
    *,
    max_rungs: int = 14,
) -> list[dict]:
    """One cash-price ladder with both TPO minutes and VP volume on matching bins.

    Snap every center onto the ``bin_pts`` grid (needed after futures→cash basis
    shift), accumulate both series, then collapse to ≤ ``max_rungs`` visual rows.
    """
    import math

    bp = float(bin_pts)
    if bp <= 0:
        return []
    grid: dict[float, dict[str, float]] = {}

    def _add(centers, weights, key: str) -> None:
        if centers is None or weights is None:
            return
        raw_c = list(centers)
        raw_w = list(weights)
        if not raw_c or len(raw_c) != len(raw_w):
            return
        for c, w in zip(raw_c, raw_w):
            try:
                px = float(c)
                wt = float(w)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(px) or not math.isfinite(wt) or wt <= 0:
                continue
            mid = round((math.floor(px / bp) * bp) + 0.5 * bp, 1)
            cell = grid.setdefault(mid, {"minutes": 0.0, "volume": 0.0})
            cell[key] += wt

    _add(tpo_centers, tpo_counts, "minutes")
    _add(vp_centers, vp_volumes, "volume")
    if not grid:
        return []

    centers = sorted(grid.keys())
    group = max(1, (len(centers) + max_rungs - 1) // max_rungs)
    bins: list[dict] = []
    for i in range(0, len(centers), group):
        slice_c = centers[i : i + group]
        minutes = sum(grid[c]["minutes"] for c in slice_c)
        volume = sum(grid[c]["volume"] for c in slice_c)
        bins.append({
            "price": round(float(sum(slice_c) / len(slice_c)), 1),
            "lo": round(float(min(slice_c)) - bp / 2.0, 1),
            "hi": round(float(max(slice_c)) + bp / 2.0, 1),
            "minutes": int(round(minutes)),
            "volume": round(volume, 1),
        })
    bins.sort(key=lambda r: r["price"], reverse=True)
    return bins


def _session_volume_desk(symbol: str, day: str, *, allow_basis: bool = True) -> dict:
    """Today's futures volume-at-price histogram for the session map card."""
    from analytics.structural_tape import load_futures_bars
    from analytics.volume_profile import bin_pts_for, volume_histogram

    key = _key(symbol)
    step = float(config.strike_step_for(symbol))
    bp = bin_pts_for(key, step)
    bars = load_futures_bars(key, day)
    n_bars = 0 if bars is None else int(len(bars))
    if bars is None or n_bars < 20:
        return {"waiting": True, "n_bars": n_bars, "bin_pts": bp}
    hist = volume_histogram(bars, bin_pts=bp)
    if not hist:
        return {"waiting": True, "n_bars": n_bars, "bin_pts": bp}

    basis = None
    if allow_basis:
        try:
            from analytics.level_ledger import _day_basis

            basis = _day_basis(key, day)
        except Exception:
            basis = None
    shift = float(basis) if basis is not None else 0.0
    centers = [float(c) - shift for c in hist["centers"]]
    volumes = [float(v) for v in hist["volumes"]]

    def _shift(px):
        if px is None:
            return None
        return round(float(px) - shift, 1)

    return {
        "waiting": False,
        "n_bars": int(hist.get("n_bars") or n_bars),
        "bin_pts": bp,
        "vpoc": _shift(hist.get("vpoc")),
        "vah": _shift(hist.get("vah")),
        "val": _shift(hist.get("val")),
        "total_volume": hist.get("total_volume"),
        "basis": round(float(basis), 1) if basis is not None else None,
        "basis_adjusted": basis is not None,
        "source": "futures_volume",
        # Raw cash-shifted series — merged onto the shared TPO/VP ladder below.
        "_raw_centers": centers,
        "_raw_volumes": volumes,
        "bins": [],
    }


def build_session_desk(symbol: str, dash, now=None, is_expiry: bool = False) -> dict:
    """Every-day strip: big-money profile, value map, standing OI + flow, futures board."""
    dt = _ist(now or getattr(dash, "fetched_at", None))
    day = dt.strftime("%Y-%m-%d")
    key = _key(symbol)
    levels = getattr(dash, "levels", None)
    spot = float(getattr(levels, "spot", 0.0) or 0.0) if levels is not None else 0.0
    oi = getattr(dash, "oi_strikes", None) or []
    lot = int(config.INDICES[key].lot_size)
    step = int(config.strike_step_for(symbol))
    band = float(config.INDICES[key].band_pts)
    source = getattr(dash, "source", None)
    out: dict = {
        "lot": lot,
        "step": step,
        "sign": "short_call_short_put",
        "is_expiry": bool(is_expiry),
        "day": day,
    }
    weighted = None
    try:
        from app.oi_footprint import oi_weighted_levels

        w = oi_weighted_levels(oi, spot=spot or None, band_pts=band)
        if w:
            weighted = {k: (None if v is None else round(float(v), 1)) for k, v in w.items()}
    except Exception:
        weighted = None
    out["levels"] = weighted

    tpo_raw_centers = None
    tpo_raw_counts = None
    tpo_bin_pts = None
    try:
        from app.market_profile import BIN_PTS, _spot_for, overlay_profiles, profile_regime

        bp = BIN_PTS.get(key, 5.0)
        tpo_bin_pts = bp
        series = _spot_for(key, day, source)
        if series is None or len(series) < 30:
            out["value"] = {"waiting": True, "n_bars": 0 if series is None else int(len(series))}
        else:
            bundle = overlay_profiles(key, source, day, bin_pts=bp, weekly=True, live_spot=spot or None)
            prof = bundle.get("today")
            prior = bundle.get("prior")
            weekly = bundle.get("weekly")
            shape = profile_regime(prof) or {}
            hi = float(series.max())
            lo = float(series.min())
            op = float(series.iloc[0])
            close_px = spot or float(series.iloc[-1])
            hi = max(hi, close_px)
            lo = min(lo, close_px)
            scale = session_value_scale(op, hi, lo)
            half = scale["half_range"]
            mid = scale["mid"]
            axis_hi = scale["axis_high"]
            axis_lo = scale["axis_low"]
            off = session_off_scale(levels, mid, half)
            if prof and prof.get("centers") is not None and prof.get("counts") is not None:
                tpo_raw_centers = prof["centers"]
                tpo_raw_counts = prof["counts"]
            def _level_px(raw):
                try:
                    val = float(raw)
                except (TypeError, ValueError):
                    return None
                return round(val, 1) if val > 0 else None

            # Levels.flip = GEX zero-crossing; Levels.dex_flip = DEX inventory zero-crossing.
            flip_raw = None
            dex_flip_raw = None
            if levels is not None:
                flip_raw = getattr(levels, "flip", None)
                if flip_raw is None:
                    flip_raw = getattr(levels, "gamma_flip", None)
                dex_flip_raw = getattr(levels, "dex_flip", None)
            book_levels = {
                "call_wall": _level_px(getattr(levels, "call_wall", None) if levels is not None else None),
                "call_delta_wall": _level_px(
                    getattr(levels, "call_delta_wall", None) if levels is not None else None
                ),
                "resistance_w": (weighted or {}).get("resistance_w"),
                "magnet": _level_px(getattr(levels, "magnet", None) if levels is not None else None),
                "flip": _level_px(flip_raw),
                "dex_flip": _level_px(dex_flip_raw),
                "max_pain": _level_px(getattr(levels, "max_pain", None) if levels is not None else None),
                "support_w": (weighted or {}).get("support_w"),
                "put_delta_wall": _level_px(
                    getattr(levels, "put_delta_wall", None) if levels is not None else None
                ),
                "put_wall": _level_px(getattr(levels, "put_wall", None) if levels is not None else None),
                "support_top": (weighted or {}).get("support_top"),
                "resistance_top": (weighted or {}).get("resistance_top"),
                "expired_note": bool(is_expiry) and (
                    _level_px(getattr(levels, "call_wall", None) if levels is not None else None) is None
                    or _level_px(getattr(levels, "put_wall", None) if levels is not None else None) is None
                ),
            }
            out["value"] = {
                "waiting": False,
                "n_bars": int(len(series)),
                "bin_pts": bp,
                "poc": prof.get("poc") if prof else None,
                "vah": prof.get("vah") if prof else None,
                "val": prof.get("val") if prof else None,
                "open": round(op, 1),
                "high": round(hi, 1),
                "low": round(lo, 1),
                "axis_high": round(axis_hi, 1),
                "axis_low": round(axis_lo, 1),
                "half_range": round(half, 1),
                "close": round(close_px, 1),
                "live_spot": round(spot, 1) if spot else None,
                "shape": shape.get("shape"),
                "concentration": shape.get("pin"),
                "off_scale": off,
                "bins": [],
                "prior": ({
                    "day": bundle.get("prior_day"),
                    "poc": prior.get("poc"),
                    "val": prior.get("val"),
                    "vah": prior.get("vah"),
                } if prior else None),
                "weekly": ({
                    "poc": weekly.get("poc"),
                    "val": weekly.get("val"),
                    "vah": weekly.get("vah"),
                } if weekly else None),
                "book_levels": book_levels,
            }
    except Exception:
        out["value"] = {"waiting": True, "n_bars": 0}

    allow_basis = not bool(
        getattr(dash, "is_replay", False)
        or getattr(dash, "replay_mode", False)
        or str(getattr(dash, "mode", "") or "").lower() == "replay"
    )
    try:
        out["volume"] = _session_volume_desk(symbol, day, allow_basis=allow_basis)
    except Exception:
        out["volume"] = {"waiting": True, "n_bars": 0}

    # One shared visual ladder: TPO minutes + VP volume on matching cash bins.
    vol = out.get("volume") or {}
    shared_bp = float(
        (out.get("value") or {}).get("bin_pts")
        or vol.get("bin_pts")
        or tpo_bin_pts
        or 5.0
    )
    shared = _shared_session_bins(
        tpo_raw_centers,
        tpo_raw_counts,
        None if vol.get("waiting") else vol.pop("_raw_centers", None),
        None if vol.get("waiting") else vol.pop("_raw_volumes", None),
        shared_bp,
    )
    vol.pop("_raw_centers", None)
    vol.pop("_raw_volumes", None)
    if shared:
        if out.get("value") is not None and not out["value"].get("waiting"):
            out["value"]["bins"] = shared
        if not vol.get("waiting"):
            vol["bins"] = shared
    elif out.get("value") is not None and not out["value"].get("waiting") and tpo_raw_centers is not None:
        # TPO-only fallback if VP absent
        alone = _bucket_histogram_bins(
            tpo_raw_centers, tpo_raw_counts, shared_bp, weight_key="minutes",
        )
        for row in alone:
            row["minutes"] = int(round(float(row.pop("minutes", 0))))
            row["volume"] = 0.0
        out["value"]["bins"] = alone

    out["big_money"] = _big_money_profile(symbol, day, spot, allow_basis=allow_basis)
    out["flow"] = _flow_windows(symbol, day, spot, band, lot, is_expiry, source)
    out["futures"] = _futures_windows(symbol, day, dt, is_expiry, source)
    return out

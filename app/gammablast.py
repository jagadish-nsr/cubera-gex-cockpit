"""Gamma-blast helpers — pure functions for the expiry-day crossover watch.

The signal (decoded via put-call parity): at a FIXED strike K near expiry,
    call_premium - put_premium = DF*(F - K) ≈ spot - K,
so the ATM call and put premiums CROSS exactly when spot crosses K. We anchor two
fixed strikes (the magnet and the 1:45pm ATM), watch their call vs put, and flag
the crossover = spot crossing that level (a breakout pivot; near expiry the high
gamma can amplify the continuation — a 'gamma blast').

Everything here is pure + sign-free (parity only — no dealer-sign assumption). It
LOCATES candidate strikes and detects crossings; it does NOT claim pin-vs-blast
direction (that depends on the UNVALIDATED India dealer sign — see CLAUDE.md).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import json
import os
import threading

# |call - put| within this many points counts as "at the crossover" (spot ≈ K).
CROSS_TOL_PTS = 5.0

# The 0-DTE "blast window" starts here — the afternoon cut the retail gamma-blast play lives in.
# Studies historically froze it at 13:45 (the 1:45pm ATM anchor). Overridable via the env var
# BLAST_AFT_CUT='HH:MM' so the whole study suite can be re-run at a different freeze (e.g. 14:30)
# from one place, without editing each script's default. Returns (minutes_since_midnight, label).
BLAST_AFT_CUT_DEFAULT = "13:45"


def afternoon_cut():
    """(minutes_since_midnight, 'HH:MM') for the blast-window start; env BLAST_AFT_CUT overrides."""
    s = os.environ.get("BLAST_AFT_CUT", BLAST_AFT_CUT_DEFAULT).strip()
    h, m = s.split(":")
    return int(h) * 60 + int(m), f"{int(h):02d}:{int(m):02d}"


def atm_strike(strikes, spot: float):
    """The listed strike nearest to spot (the ATM strike), or None if empty."""
    ks = [float(k) for k in strikes if k is not None]
    return min(ks, key=lambda k: abs(k - spot)) if ks else None


def _snap(strikes, target):
    """Snap a (possibly off-grid) level to the nearest listed strike."""
    return atm_strike(strikes, target) if target is not None else None


def pick_anchors(oi_strikes, spot: float, magnet: float) -> dict:
    """Two FIXED strikes to watch: the magnet (peak-GEX pin) and the ATM strike,
    each snapped to a listed strike. Returns {"magnet": K|None, "atm": K|None}."""
    strikes = [s.get("strike") for s in (oi_strikes or [])]
    return {"magnet": _snap(strikes, magnet), "atm": atm_strike(strikes, spot)}


def strike_premiums(oi_strikes, strike) -> tuple:
    """(call_ltp, put_ltp) for a strike from the per-strike list, or (None, None)."""
    if strike is None:
        return (None, None)
    for s in oi_strikes or []:
        if s.get("strike") == strike:
            return (s.get("call_ltp"), s.get("put_ltp"))
    return (None, None)


def strike_oi(oi_strikes, strike) -> tuple:
    """(call_oi, put_oi) for a strike from the per-strike list, or (None, None)."""
    if strike is None:
        return (None, None)
    for s in oi_strikes or []:
        if s.get("strike") == strike:
            return (s.get("call_oi"), s.get("put_oi"))
    return (None, None)


def next_strike(oi_strikes, strike, direction: str):
    """The next listed strike in the travel direction ('up' → above, 'down' → below)
    the crossed ``strike`` — the wall that can cap a continuation. None if none."""
    if strike is None:
        return None
    ks = sorted(float(s["strike"]) for s in (oi_strikes or []) if s.get("strike") is not None)
    above = [k for k in ks if k > strike]
    below = [k for k in ks if k < strike]
    return (above[0] if above else None) if direction == "up" else (below[-1] if below else None)


def crossover_state(call, put, tol: float = CROSS_TOL_PTS) -> dict | None:
    """Where is spot relative to the anchored strike, read off the premiums?

    Returns {"diff": call-put, "side": "call_rich"|"put_rich"|"at_cross",
    "label": <plain text>} or None if either premium is missing. By parity
    diff ≈ spot - K, so call_rich => spot above K, put_rich => spot below K.
    """
    if call is None or put is None:
        return None
    diff = float(call) - float(put)
    if abs(diff) <= tol:
        side, label = "at_cross", "AT crossover — spot ≈ strike (pivot)"
    elif diff > 0:
        side, label = "call_rich", "spot ABOVE strike (call richer)"
    else:
        side, label = "put_rich", "spot BELOW strike (put richer)"
    return {"diff": diff, "side": side, "label": label}


def detect_crossovers(series: list[dict], tol: float = CROSS_TOL_PTS) -> list[dict]:
    """Find crossover events in a time-ordered premium series for one anchored
    strike. ``series`` items: {"time_ist": str, "call": float, "put": float}.

    A crossover is a SIGN CHANGE of (call - put) between consecutive points (spot
    passing through the strike). Returns [{"time_ist", "from", "to"}], where
    from/to are "call_rich"/"put_rich" sides.
    """
    pts = [(p["time_ist"], float(p["call"]) - float(p["put"]))
           for p in series if p.get("call") is not None and p.get("put") is not None]
    events: list[dict] = []
    prev_side = None
    for t, diff in pts:
        side = "call_rich" if diff > 0 else "put_rich" if diff < 0 else None
        if side is None:
            continue
        if prev_side is not None and side != prev_side:
            events.append({"time_ist": t, "from": prev_side, "to": side})
        prev_side = side
    return events


def detect_crossovers_spot(series: list[dict], strike: float) -> list[dict]:
    """The SAME crossover, timed off SPOT instead of the premium pair.

    Put-call parity: ``call − put = S − K·e^(−rT)``, so the sign change of (call − put) *is* spot
    crossing the (discounted) strike. On expiry day T≈0, so S vs K is exact to within carry — and
    this is an expiry-day feature. Sign-free, no dealer-sign assumption, same as the premium form.

    Why it exists: the premium series moves at the OPTION-CHAIN cadence (1-5 min), so a cross could
    only ever be timed to ±one chain pull — which blurs the §7d "Fast TRUE within 5 min of the
    cross" classification that the whole read hangs on. Spot has its own ~10s lane, so feeding it
    here times the cross an order of magnitude more precisely for free.

    ``series`` items: {"time_ist": str, "spot": float}. Returns the same shape as
    ``detect_crossovers`` — [{"time_ist", "from", "to"}] with "call_rich" (spot above K) /
    "put_rich" (spot below K), so callers are unchanged.
    """
    pts = [(p["time_ist"], float(p["spot"]) - float(strike))
           for p in series if p.get("spot") is not None]
    events: list[dict] = []
    prev_side = None
    for t, diff in pts:
        side = "call_rich" if diff > 0 else "put_rich" if diff < 0 else None
        if side is None:
            continue
        if prev_side is not None and side != prev_side:
            events.append({"time_ist": t, "from": prev_side, "to": side})
        prev_side = side
    return events


# --- True-vs-fake blast scoring -------------------------------------------------
# As spot crosses a fixed strike K, the option side that goes ITM is the writers'
# pain side (calls when spot rises through K, puts when spot falls through K). A
# SUSTAINING ("true") break shows those writers COVERING (that side's OI falling)
# and its premium EXPANDING — the wall is capitulating, which fuels continuation. A
# FAKE break shows writers DEFENDING (OI flat/rising) and/or a big INTACT opposite
# wall one strike ahead absorbing the move → spot reverts to the pin. All sign-free
# (raw OI + premium; no dealer-sign assumption). Heuristic, decision-support only.
_ITM_SIDE = {"up": "call", "down": "put"}   # side going ITM AND the continuation-wall side ahead

# Calibration scales (fraction at which a component saturates), set from the two
# captured expiry events: 07-02 up-cross of 24150 (cover −0.12, prem +0.21, intact
# wall ahead → WEAK/capped, ran +42 then faded) vs 07-03 down-cross of 24350 (cover
# −0.36, prem +0.18, wall ahead eroding → TRUE, ran ~90). Tiny sample — see docs.
_FULL_COVER = 0.30      # ITM-side OI shrinking 30% over the window = full ignition
_FULL_THRUST = 0.20     # ITM-side premium expanding 20% = full thrust confirmation


def _clip(x, lo=0.0, hi=1.0):
    return lo if x < lo else hi if x > hi else x


def grade_blast(cover_frac: float, prem_exp: float | None,
                wall_ratio: float | None = None, wall_frac: float | None = None,
                full_cover: float = _FULL_COVER, full_thrust: float = _FULL_THRUST) -> dict:
    """Score + grade a crossing from its COMPONENT values (the single grading source,
    shared by the live ``blast_score`` and offline dataset analysis so they can never
    drift). ``cover_frac`` <0 = ITM-side writers covering (fuel), >+0.05 = defending;
    ``prem_exp`` = ITM-side premium expansion; ``wall_ratio``/``wall_frac`` describe the
    wall one strike ahead (None ⇒ clear path). Returns {score, grade, ignition, thrust,
    path} — same 0.5/0.2/0.3 weighting and TRUE/WEAK/FAKE thresholds as before."""
    ignition = _clip(-cover_frac / full_cover)
    thrust = _clip((prem_exp or 0.0) / full_thrust)
    path = 1.0                                    # clear path unless a wall says otherwise
    if wall_ratio is not None:
        intact = _clip(wall_ratio / 3.0) * (1.0 if (wall_frac or 0.0) > -0.15 else 0.3)
        path = 1.0 - intact
    score = round(100 * (0.5 * ignition + 0.2 * thrust + 0.3 * path))
    if cover_frac > 0.05:
        grade = "FAKE-leaning (writers defending K)"
    elif score >= 60:
        grade = "TRUE-leaning (break sustaining)"
    elif score >= 35:
        grade = "WEAK / unconfirmed"
    else:
        grade = "FAKE-leaning (pin/cap)"
    return {"score": score, "grade": grade, "ignition": ignition, "thrust": thrust, "path": path}


def secondary_sustain_grade(
    *,
    cover_frac: float,
    cover_known: bool,
    pin_geometry: bool = False,
    prem_exp: float | None = None,
    wall_ratio: float | None = None,
    wall_frac: float | None = None,
) -> dict | None:
    """Research true-vs-fake grade as a *secondary* read on the live card.

    Does not replace the location/covering dashboard score. Collapsed walls
    (call == put) force an intact-wall path block so pin days grade FAKE/WEAK
    even when the location score is ACTIVE. None until cover tape exists.
    """
    if not cover_known:
        return None
    wr, wf = wall_ratio, wall_frac
    if pin_geometry:
        # Shared strike = no clear path ahead; treat as a large intact wall.
        wr = max(float(wr or 0.0), 3.0)
        wf = 0.0 if wf is None else float(wf)
    graded = grade_blast(cover_frac, prem_exp, wr, wf)
    if pin_geometry:
        # Location score may still be ACTIVE; sustain read must not say TRUE.
        graded = dict(graded)
        graded["grade"] = "FAKE-leaning (pin/cap)"
        graded["path"] = 0.0
        graded["score"] = min(int(graded["score"]), 34)
    return graded


def _wall_ahead_from_book(
    oi_strikes: list,
    primary: float,
    side: str,
    step: float,
    symbol: str | None = None,
    now: datetime | None = None,
) -> tuple[float | None, float | None]:
    """Same-side OI at the next **listed** strike vs primary (live path component).

    ``wall_ratio`` is ahead/primary from the current book. ``wall_frac`` is the OI drift
    at the ahead strike from the shared cover tape when ``symbol`` + ``now`` are given
    (None when the tape is too short — Path then uses the size-only branch).
    """
    if not oi_strikes or primary <= 0:
        return None, None
    direction = "up" if side == "call" else "down"
    ahead_k = next_strike(oi_strikes, float(primary), direction)
    if ahead_k is None and step and step > 0:
        ahead_k = float(primary) + (step if direction == "up" else -step)
    if ahead_k is None:
        return None, None
    by_k: dict[float, dict] = {}
    for row in oi_strikes:
        try:
            by_k[float(row["strike"])] = row
        except (KeyError, TypeError, ValueError):
            continue
    prim = by_k.get(float(primary))
    ahead = by_k.get(float(ahead_k))
    if not prim or not ahead:
        return None, None
    key = f"{side}_oi"
    try:
        oi_p = float(prim.get(key) or 0.0)
        oi_a = float(ahead.get(key) or 0.0)
    except (TypeError, ValueError):
        return None, None
    if oi_p <= 0 or oi_a <= 0:
        return None, None
    wall_ratio = oi_a / oi_p
    wall_frac = None
    if symbol and now is not None:
        try:
            wall_frac = window_cover_frac(symbol, float(ahead_k), side, now)
        except Exception:
            wall_frac = None
    return wall_ratio, wall_frac


def _seq_ends(seq, key):
    """First and last non-null value of ``key`` across a time-ordered list of dicts."""
    vals = [s.get(key) for s in seq
            if s.get(key) is not None and s.get(key) == s.get(key)]
    return (float(vals[0]), float(vals[-1])) if vals else (None, None)


def blast_score(direction: str, crossed: list[dict], ahead: list[dict] | None = None,
                full_cover: float = _FULL_COVER, full_thrust: float = _FULL_THRUST) -> dict | None:
    """Grade a strike-crossing as a TRUE (sustaining) vs FAKE (pin/cap) blast.

    ``direction`` is 'up'/'down' (how spot crossed the strike). ``crossed`` is the
    time-ordered snapshot list for the crossed strike (dicts with ``call_oi``,
    ``put_oi``, ``call_ltp``, ``put_ltp``), spanning from ~the crossing forward.
    ``ahead`` is the same for the NEXT listed strike in the travel direction (its
    same-side OI is the wall that can cap the move); pass a single-snapshot list (or
    None) when only the current wall is known — then only its size, not its drift,
    is used. Returns component fractions + a 0–100 sustain ``score`` and a ``grade``:

      ignition = ITM-side writers covering  (−cover_frac, saturating at full_cover)
      thrust   = ITM-side premium expansion (saturating at full_thrust)
      path     = 1 − wall-ahead intactness  (big, non-eroding wall ahead ⇒ cap)
      score    = 100·(0.5·ignition + 0.2·thrust + 0.3·path)

    Writers ADDING OI at K (cover_frac > +0.05) forces a FAKE grade (active defence).
    Sign-free, heuristic; None if inputs are unusable.
    """
    if direction not in _ITM_SIDE or not crossed:
        return None
    side = _ITM_SIDE[direction]
    oi0, oi1 = _seq_ends(crossed, f"{side}_oi")
    p0, p1 = _seq_ends(crossed, f"{side}_ltp")
    if not oi0:                                   # need a non-zero starting OI
        return None
    cover_frac = (oi1 - oi0) / oi0                # <0 = covering (fuel); >0 = defending
    prem_exp = (p1 / p0 - 1.0) if (p0 and p1) else None

    wall_ratio = wall_frac = None
    if ahead:
        aoi0, aoi1 = _seq_ends(ahead, f"{side}_oi")
        if aoi1 and oi1:
            wall_ratio = aoi1 / oi1               # wall size relative to the crossed strike
            wall_frac = (aoi1 - aoi0) / aoi0 if aoi0 else 0.0

    g = grade_blast(cover_frac, prem_exp, wall_ratio, wall_frac, full_cover, full_thrust)
    return {"direction": direction, "itm_side": side, **g,
            "cover_frac": cover_frac, "prem_exp": prem_exp,
            "wall_ratio": wall_ratio, "wall_frac": wall_frac}


# A blast is a few minutes of covering. The day's open-interest change stays
# positive on a normal expiry morning, and that must not count as defense.
# 90s min base: the nearest-expiry blast lane polls ~10s; waiting a full 3 minutes
# left afternoon breaches stuck at the unknown-cover cap (COILING@59) on 9 Nov.
_COVER_MIN_BASE = timedelta(seconds=90)
_COVER_WINDOW = timedelta(minutes=10)
_COVER_KEEP = timedelta(minutes=30)
_COVER_SAMPLE_GAP = timedelta(seconds=20)
_OI_HISTORY: dict[str, list[tuple[datetime, dict[float, tuple[float, float]]]]] = {}
_OI_LOCK = threading.Lock()
OI_TAPE_DIR = (
    Path(__file__).resolve().parents[1] / "data" / "journal" / "gamma_blast_oi_tape"
)

# Late-session sticky spot (Nov 17 Nifty: 15:16–15:28 locked while K thrashed).
_SPOT_SAMPLES: dict[str, list[tuple[datetime, float]]] = {}
_STALL_FREEZE: dict[str, dict] = {}  # symbol -> {primary, since, spot}
_SPOT_SAMPLE_GAP = timedelta(seconds=5)
_SPOT_STALL_HOLD = timedelta(seconds=60)
_SPOT_STALL_KEEP = timedelta(minutes=5)
_LATE_STALL_BEFORE_CLOSE_MIN = 20  # final 20 minutes of F&O session


def reset_strike_oi_history() -> None:
    """Drop the in-process strike-OI tape. Tests start from an empty book."""
    with _OI_LOCK:
        _OI_HISTORY.clear()
        _SPOT_SAMPLES.clear()
        _STALL_FREEZE.clear()


def _oi_tape_path(symbol: str) -> Path:
    return OI_TAPE_DIR / f"{(symbol or 'NIFTY').upper()}.json"


def _as_ist_naive(dt: datetime) -> datetime:
    """Blast cover tape is an IST session clock (matches evaluate_dashboard dt_ist)."""
    if getattr(dt, "tzinfo", None) is None:
        return dt.replace(microsecond=0)
    ist = timezone(timedelta(hours=5, minutes=30))
    return dt.astimezone(ist).replace(tzinfo=None, microsecond=0)


def _hist_to_disk(hist: list[tuple[datetime, dict[float, tuple[float, float]]]]) -> list:
    out = []
    for ts, book in hist:
        wall = _as_ist_naive(ts)
        out.append({
            "ts": wall.strftime("%Y-%m-%dT%H:%M:%S"),
            "book": {str(k): [float(v[0]), float(v[1])] for k, v in book.items()},
        })
    return out


def _hist_from_disk(raw: list) -> list[tuple[datetime, dict[float, tuple[float, float]]]]:
    out: list[tuple[datetime, dict[float, tuple[float, float]]]] = []
    for item in raw or []:
        try:
            raw_ts = item["ts"]
            if raw_ts.endswith("Z"):
                ts = _as_ist_naive(
                    datetime.strptime(raw_ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                )
            else:
                ts = datetime.strptime(raw_ts[:19], "%Y-%m-%dT%H:%M:%S")
            book = {
                float(k): (float(v[0]), float(v[1]))
                for k, v in (item.get("book") or {}).items()
            }
        except (KeyError, TypeError, ValueError):
            continue
        if book:
            out.append((ts, book))
    return out


def _merge_hist(
    primary: list[tuple[datetime, dict[float, tuple[float, float]]]],
    secondary: list[tuple[datetime, dict[float, tuple[float, float]]]],
) -> list[tuple[datetime, dict[float, tuple[float, float]]]]:
    """Union two tapes by IST wall second; later write wins on equal second."""
    by_sec: dict[str, tuple[datetime, dict[float, tuple[float, float]]]] = {}
    for ts, book in list(secondary) + list(primary):
        wall = _as_ist_naive(ts)
        by_sec[wall.strftime("%Y-%m-%dT%H:%M:%S")] = (wall, book)
    return [by_sec[k] for k in sorted(by_sec)]


def _flock_exclusive(lock_file) -> bool:
    """Best-effort exclusive flock (no-op when unavailable)."""
    try:
        import fcntl

        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        return True
    except (ImportError, OSError, AttributeError):
        return False


def _read_oi_tape_unlocked(path: Path) -> list[tuple[datetime, dict[float, tuple[float, float]]]]:
    """Read the JSON tape. Caller must hold the per-symbol flock when racing writers."""
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return _hist_from_disk(raw if isinstance(raw, list) else [])


def _write_oi_tape_unlocked(path: Path, hist) -> None:
    """Atomic replace of the JSON tape. Caller must hold the per-symbol flock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(_hist_to_disk(hist), separators=(",", ":"))
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)


def _with_oi_tape_lock(symbol: str, fn):
    """Run ``fn(path)`` under thread lock + per-symbol flock (cross-process)."""
    key = (symbol or "NIFTY").upper()
    path = _oi_tape_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with _OI_LOCK:
        with lock_path.open("a+", encoding="utf-8") as lock_file:
            _flock_exclusive(lock_file)
            return fn(key, path)


def note_strike_oi(symbol: str, oi_strikes, now: datetime) -> None:
    """Remember absolute call and put OI at each strike.

    A second print inside ``_COVER_SAMPLE_GAP`` replaces the latest sample, so a
    cockpit poll does not fill the tape. Samples older than 30 minutes are
    dropped. The tape is also flushed to ``OI_TAPE_DIR`` so web + timeseries +
    blast loop share covering history across processes.

    Concurrency: in-process ``_OI_LOCK`` + per-symbol flock around
    load→merge→append→atomic replace so two processes cannot drop each other's
    samples (last-writer-wins without merge).
    """
    book: dict[float, tuple[float, float]] = {}
    for row in oi_strikes or []:
        strike = row.get("strike")
        if strike is None:
            continue
        try:
            book[float(strike)] = (
                float(row.get("call_oi") or 0.0),
                float(row.get("put_oi") or 0.0),
            )
        except (TypeError, ValueError):
            continue
    if not book or now is None:
        return
    now = _as_ist_naive(now)

    def _commit(key: str, path: Path) -> None:
        disk = _read_oi_tape_unlocked(path)
        hist = _merge_hist(_OI_HISTORY.get(key) or [], disk)
        if hist and now - hist[-1][0] < _COVER_SAMPLE_GAP:
            hist[-1] = (now, book)
        else:
            hist.append((now, book))
        cutoff = now - _COVER_KEEP
        hist = [(ts, b) for ts, b in hist if ts >= cutoff]
        _OI_HISTORY[key] = hist
        try:
            _write_oi_tape_unlocked(path, hist)
        except OSError:
            pass

    _with_oi_tape_lock(symbol, _commit)


def window_cover_frac(symbol: str, strike: float, side: str, now: datetime) -> float | None:
    """OI change at ``strike`` over the last ~1.5–10 minutes, as a fraction of the base.

    Positive means open interest rose (writers adding). Negative means it fell
    (covering). None until a sample at least ``_COVER_MIN_BASE`` old exists. The
    day's open-interest change is not this number. Merges the on-disk shared tape
    so a freshly started process inherits covering history.
    """
    if strike is None or now is None:
        return None
    now = _as_ist_naive(now)
    idx = 0 if side == "call" else 1
    target = now - _COVER_WINDOW

    def _snapshot(key: str, path: Path):
        disk = _read_oi_tape_unlocked(path)
        hist = _merge_hist(_OI_HISTORY.get(key) or [], disk)
        if hist:
            _OI_HISTORY[key] = hist
        return list(hist)

    hist = _with_oi_tape_lock(symbol, _snapshot)
    if len(hist) < 2:
        return None
    latest = hist[-1][1].get(float(strike))
    if not latest or latest[idx] <= 0:
        return None
    base = None
    base_at = None
    for ts, book in hist:
        if now - ts < _COVER_MIN_BASE:
            continue
        row = book.get(float(strike))
        if not row or row[idx] <= 0:
            continue
        if base is None or abs((ts - target).total_seconds()) < abs((base_at - target).total_seconds()):
            base = row[idx]
            base_at = ts
    if base is None:
        return None
    return (latest[idx] - base) / base


def gamma_concentration(oi_strikes, spot: float, n: int = 6,
                        band_pts: float = 600.0) -> list[dict]:
    """Candidate gamma-blast strikes: those near spot with the largest gamma
    EXPOSURE (|net_gex|), each with its fresh OI build (ΔOI). High |net_gex| +
    growing OI near spot = where the energy is concentrated. Sign-free (it locates
    energy; whether it pins or blasts is the unvalidated dealer-sign question).

    Returns up to ``n`` dicts {strike, net_gex, call_doi, put_doi, dist} sorted by
    |net_gex| desc, restricted to |strike - spot| <= band_pts.
    """
    near = [s for s in (oi_strikes or [])
            if s.get("net_gex") is not None and abs(s["strike"] - spot) <= band_pts]
    near.sort(key=lambda s: abs(float(s["net_gex"])), reverse=True)
    out = []
    for s in near[:n]:
        out.append({
            "strike": s["strike"], "net_gex": float(s["net_gex"]),
            "call_doi": s.get("call_doi"), "put_doi": s.get("put_doi"),
            "dist": s["strike"] - spot,
        })
    return out


def _blast_card(
    *,
    state: str,
    badge: str,
    description: str,
    score,
    is_expiry: bool,
    in_blast_window: bool,
    primary_strike=None,
    cover_frac=None,
    cover_known=None,
    cover_side=None,
    ignition_pts=None,
    proximity_pts=None,
    regime_pts=None,
    sustain_score=None,
    sustain_grade=None,
    pin_geometry=None,
    spot_stalled=None,
) -> dict:
    """Uniform blast-card payload so journals always see the same keys."""
    return {
        "state": state,
        "badge": badge,
        "description": description,
        "score": score,
        "is_expiry": is_expiry,
        "in_blast_window": in_blast_window,
        "primary_strike": primary_strike,
        "cover_frac": cover_frac,
        "cover_known": cover_known,
        "cover_side": cover_side,
        "ignition_pts": ignition_pts,
        "proximity_pts": proximity_pts,
        "regime_pts": regime_pts,
        "sustain_score": sustain_score,
        "sustain_grade": sustain_grade,
        "pin_geometry": pin_geometry,
        "spot_stalled": bool(spot_stalled) if spot_stalled is not None else False,
    }



def blast_components_complete(blast: dict | None) -> bool:
    """True when afternoon fields needed for a trusted ACTIVE print are present."""
    gb = blast or {}
    if gb.get("ignition_pts") is None or gb.get("proximity_pts") is None or gb.get("regime_pts") is None:
        return False
    if gb.get("cover_known") is not True:
        return False
    if gb.get("primary_strike") is None:
        return False
    return True


def blast_is_pin(blast: dict | None) -> bool:
    """Collapsed call==put walls / PIN badge — concentration map, not expansion."""
    gb = blast or {}
    if gb.get("pin_geometry") is True:
        return True
    badge = str(gb.get("badge") or "").upper()
    return "GAMMA PIN" in badge or "COMPRESS" in badge


def blast_primary_score(blast: dict | None) -> int:
    """Desk-primary 0–100: confirmed crossover grade when present, else location score.

    Coil nearness still reads location ``score`` separately. Siren/alert display and the
    expansion ACTIVE gate use this once ``verdict_primary`` is ``cross`` (or cross_score
    is attached on expiry).
    """
    gb = blast or {}
    use_cross = str(gb.get("verdict_primary") or "").lower() == "cross"
    if not use_cross and gb.get("is_expiry") and gb.get("cross_score") not in (None, ""):
        use_cross = True
    if use_cross:
        try:
            return int(float(gb.get("cross_score")))
        except (TypeError, ValueError):
            pass
    try:
        return int(float(gb.get("score") or 0))
    except (TypeError, ValueError):
        return 0


def _blast_cover_frac(blast: dict | None) -> float | None:
    gb = blast or {}
    try:
        if gb.get("cover_frac") in (None, ""):
            return None
        return float(gb.get("cover_frac"))
    except (TypeError, ValueError):
        return None


def blast_pin_trusted(blast: dict | None) -> bool:
    """Trusted PIN/COMPRESS print (complete components). Risk map only — not a blast siren."""
    gb = blast or {}
    if not gb.get("is_expiry") or gb.get("spot_stalled"):
        return False
    if not blast_is_pin(gb):
        return False
    try:
        score = int(gb.get("score") or 0)
    except (TypeError, ValueError):
        return False
    if score < 60:
        return False
    state = str(gb.get("state") or "").upper()
    if state != "TRIGGERED" and "COMPRESS" not in str(gb.get("badge") or "").upper():
        return False
    return blast_components_complete(gb)


def blast_expansion_trusted(blast: dict | None) -> bool:
    """Loud EXPIRY BLAST / siren gate: trusted ACTIVE that is **not** pin/compress.

    Sensex 19 Nov: 14/15 TRIGGERED first-prints were PIN:COMPRESS + FAKE sustain.
    Those are location concentration, not an expansion cue — do not siren them.
    After a confirmed cross, the primary 0–100 is the crossover grade (not location).
    """
    gb = blast or {}
    if not gb.get("is_expiry") or gb.get("spot_stalled"):
        return False
    if blast_is_pin(gb):
        return False
    if blast_primary_score(gb) < 60:
        return False
    state = str(gb.get("state") or "").upper()
    badge = str(gb.get("badge") or "").upper()
    if state != "TRIGGERED" and ": ACTIVE" not in badge:
        return False
    grade = str(gb.get("sustain_grade") or gb.get("cross_grade") or "").upper()
    if "FAKE" in grade:
        return False
    if not _study_allows_siren(gb):
        return False
    return blast_components_complete(gb)


def blast_imminent_coil(blast: dict | None) -> bool:
    """True when COILING deserves an imminent heartbeat (not every nearness print).

    Requires cover known, writers covering (ΔOI < 0), location score in the upper coil
    band, and not pin geometry. Low-score COILING stays a quiet map. Coil is a nearness
    map — it always uses location ``score``, never the crossover grade.
    """
    gb = blast or {}
    if not gb.get("is_expiry") or gb.get("spot_stalled"):
        return False
    if blast_is_pin(gb):
        return False
    state = str(gb.get("state") or "").upper()
    badge = str(gb.get("badge") or "").upper()
    if state != "COILING" and "COILING" not in badge and "IMMINENT" not in badge:
        return False
    if gb.get("cover_known") is not True:
        return False
    try:
        score = int(gb.get("score") or 0)
    except (TypeError, ValueError):
        return False
    if score < 50 or score >= 60:
        return False
    frac = _blast_cover_frac(gb)
    if frac is None or frac >= -0.05:
        return False
    cross = gb.get("cross_cover_frac")
    try:
        if cross is not None and cross != "" and float(cross) > 0.05:
            return False
    except (TypeError, ValueError):
        pass
    grade = str(gb.get("cross_grade") or "").upper()
    if "FAKE" in grade:
        return False
    return True


def _study_allows_siren(blast: dict | None) -> bool:
    """Study gate when the expiry desk is running the study model (``on`` / legacy ``nifty``).

    WATCH (no persistence break yet), WATCH+ (pre-15:00 break), and FADE (failed
    break) block the loud siren so settlement OI decay on pins does not false-fire.
    LEAN and RUN leave the existing location-score siren allowed. Unknown state
    (<3 prints) does not block. ``off`` / unlabeled leave today's rules alone.
    """
    gb = blast or {}
    gate = str(gb.get("study_gate") or "").lower()
    if gate not in {"on", "nifty"}:
        return True
    state = gb.get("study_state")
    if state in (None, ""):
        return True
    return str(state).upper() in {"LEAN", "RUN"}


def blast_signal_trusted(blast: dict | None) -> bool:
    """Loud alert/siren gate — expansion ACTIVE only (not PIN/COMPRESS).

    Kept as the primary name used by market_alert / cockpit. PIN prints use
    :func:`blast_pin_trusted` for risk annotation without the blast siren.
    """
    return blast_expansion_trusted(blast)


def _note_spot_sample(symbol: str, spot: float, now: datetime) -> None:
    """Remember recent spots for late-session stall detection."""
    if spot <= 0 or now is None:
        return
    key = (symbol or "NIFTY").upper()
    wall = _as_ist_naive(now)
    with _OI_LOCK:
        hist = list(_SPOT_SAMPLES.get(key) or [])
        if hist and wall - hist[-1][0] < _SPOT_SAMPLE_GAP:
            hist[-1] = (wall, float(spot))
        else:
            hist.append((wall, float(spot)))
        cutoff = wall - _SPOT_STALL_KEEP
        _SPOT_SAMPLES[key] = [(ts, s) for ts, s in hist if ts >= cutoff]


def spot_series_for(symbol: str, *, since: datetime | None = None) -> list[dict]:
    """Fast-lane spot samples for expiry crossover timing: [{time_ist, spot}, ...] IST."""
    key = (symbol or "NIFTY").upper()
    with _OI_LOCK:
        hist = list(_SPOT_SAMPLES.get(key) or [])
    out: list[dict] = []
    floor = _as_ist_naive(since) if since is not None else None
    for ts, spot in hist:
        if floor is not None and ts < floor:
            continue
        out.append({"time_ist": ts.strftime("%H:%M:%S"), "spot": float(spot)})
    return out


def _spot_is_stalled(symbol: str, spot: float, now: datetime, step: float) -> bool:
    """True when spot has not moved materially for ``_SPOT_STALL_HOLD``."""
    if spot <= 0 or now is None:
        return False
    key = (symbol or "NIFTY").upper()
    wall = _as_ist_naive(now)
    eps = max(5.0, float(step) * 0.1)
    with _OI_LOCK:
        hist = list(_SPOT_SAMPLES.get(key) or [])
    recent = [(ts, s) for ts, s in hist if wall - ts <= _SPOT_STALL_KEEP]
    if len(recent) < 2:
        return False
    oldest_ok = None
    for ts, s in recent:
        if abs(float(s) - float(spot)) <= eps:
            if oldest_ok is None:
                oldest_ok = ts
        else:
            oldest_ok = None
    if oldest_ok is None:
        return False
    return (wall - oldest_ok) >= _SPOT_STALL_HOLD


def _apply_late_spot_stall(
    *,
    symbol: str,
    spot: float,
    now: datetime,
    step: float,
    fno_close_min: int,
    primary_strike,
    state: str,
    badge: str,
    score: int,
    description: str,
) -> tuple:
    """Freeze primary / demote ACTIVE when spot is sticky in the final 20 minutes."""
    _note_spot_sample(symbol, spot, now)
    ist_min = now.hour * 60 + now.minute
    in_late = ist_min >= max(0, int(fno_close_min) - _LATE_STALL_BEFORE_CLOSE_MIN)
    stalled = bool(in_late and _spot_is_stalled(symbol, spot, now, step))
    key = (symbol or "NIFTY").upper()
    if not stalled:
        with _OI_LOCK:
            _STALL_FREEZE.pop(key, None)
        return primary_strike, state, badge, score, description, False

    with _OI_LOCK:
        freeze = _STALL_FREEZE.get(key)
        if (
            freeze is None
            or abs(float(freeze.get("spot") or 0) - float(spot)) > max(5.0, step * 0.1)
        ):
            freeze = {
                "primary": primary_strike,
                "spot": float(spot),
                "since": _as_ist_naive(now),
            }
            _STALL_FREEZE[key] = freeze
        frozen_primary = freeze.get("primary")

    if frozen_primary is not None:
        primary_strike = frozen_primary
    stall_note = (
        f" Spot stalled near ₹{spot:,.0f} in the final session window — "
        "primary frozen (sticky tape, not a fresh expansion)."
    )
    if state == "TRIGGERED" or int(score) >= 60:
        score = min(int(score), 58)
        state = "COILING"
        if "PIN" in (badge or "").upper() or "COMPRESS" in (badge or "").upper():
            badge = "GAMMA PIN: COILING"
        else:
            badge = "GAMMA BLAST: COILING"
    if "stalled" not in (description or "").lower():
        description = f"{description}{stall_note}"
    return primary_strike, state, badge, score, description, True


def evaluate_dashboard_gamma_blast(dash, symbol: str = "NIFTY") -> dict:
    """Evaluate point-in-time Expiry Gamma Blast status and 0-100 score for Cockpit.

    Pure, robust function that evaluates:
      1. Expiry Status (0-DTE vs non-expiry session).
      2. Session Window (Morning Pin vs 13:00+ Afternoon Blast Window).
      3. Wall Proximity & Breaches (Call Wall short squeeze vs Put Wall trapdoor breakdown).
      4. Writer Ignition & Defense (OI covering vs building from oi_strikes).
      5. GEX / Regime Confluence (Spot < Flip negative accelerator zone).

    Returns a dict with:
      - state: 'TRIGGERED' | 'COILING' | 'NO_TRIGGER'
      - badge: 'GAMMA BLAST: ACTIVE' | 'GAMMA BLAST: COILING' | 'GAMMA BLAST: INACTIVE'
      - description: Plain text diagnostic summary.
      - score: int (0 to 100)
      - is_expiry: bool
      - in_blast_window: bool
      - primary_strike: float | None
      - cover_frac / cover_known / cover_side, ignition_pts / proximity_pts /
        regime_pts (afternoon components; often None/empty off-window)
      - sustain_score / sustain_grade / pin_geometry when computed
    """
    levels = getattr(dash, "levels", None)
    spot = float(getattr(levels, "spot", 0.0) or 0.0)
    if spot <= 0:
        return _blast_card(
            state="NO_TRIGGER",
            badge="GAMMA BLAST: INACTIVE",
            description="No spot on the book. The gamma-blast watch has nothing to mark.",
            score=None,
            is_expiry=False,
            in_blast_window=False,
            primary_strike=None,
        )

    call_wall = float(getattr(levels, "call_wall", 0.0) or 0.0)
    put_wall = float(getattr(levels, "put_wall", 0.0) or 0.0)
    flip = float(getattr(levels, "flip", 0.0) or 0.0)
    magnet = float(getattr(levels, "magnet", 0.0) or 0.0)
    net_gex = float(getattr(levels, "total_net_gex", 0.0) or 0.0)
    regime = str(getattr(getattr(dash, "view", None), "regime", "NEUTRAL") or "NEUTRAL").upper()
    oi_strikes = list(getattr(dash, "oi_strikes", None) or [])
    # Prefer the 10s nearest-expiry blast lane for covering/premium when it is live —
    # the full-window chain is minutes-old fuel on a 0-DTE afternoon.
    try:
        from app.blast_ticker import latest as _blast_lane

        lane = _blast_lane(symbol)
    except Exception:
        lane = None
    if lane:
        by_k = {
            float(r["strike"]): dict(r)
            for r in oi_strikes
            if r.get("strike") is not None
        }
        for k, cell in lane.items():
            try:
                strike = float(k)
            except (TypeError, ValueError):
                continue
            if not isinstance(cell, dict):
                continue
            row = by_k.get(strike, {"strike": strike})
            for fld in ("call_oi", "put_oi", "call_ltp", "put_ltp"):
                if cell.get(fld) is not None:
                    row[fld] = cell[fld]
            by_k[strike] = row
        oi_strikes = list(by_k.values())

    # 1. IST Datetime & Session Window
    fetched_at = getattr(dash, "fetched_at", None)
    if fetched_at:
        if getattr(fetched_at, "tzinfo", None) is None:
            dt_ist = fetched_at + timedelta(hours=5, minutes=30)
        else:
            dt_ist = fetched_at.astimezone(timezone(timedelta(hours=5, minutes=30)))
    else:
        dt_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))

    ist_min = dt_ist.hour * 60 + dt_ist.minute
    import config

    # 2. 0-DTE Expiry Gate — needed before the close so the expiring ladder
    # can cease at 15:30 while non-expiry F&O still uses FNO_CLOSE_MIN.
    dte_now = getattr(dash, "dte_now", None)
    expiries = getattr(dash, "expiries", []) or []
    is_expiry = False
    if dte_now is not None:
        is_expiry = float(dte_now) < 0.6
    elif expiries:
        first_exp = expiries[0]
        if hasattr(first_exp, "strftime"):
            is_expiry = (first_exp.strftime("%Y-%m-%d") == dt_ist.strftime("%Y-%m-%d"))
        elif isinstance(first_exp, str):
            is_expiry = first_exp.startswith(dt_ist.strftime("%Y-%m-%d"))
    else:
        try:
            from data.session_flags import is_expiry_day
            is_expiry = is_expiry_day(symbol, dt_ist.strftime("%Y-%m-%d"))
        except Exception:
            pass

    cal_expiry = False
    try:
        from data.session_flags import is_expiry_day
        cal_expiry = bool(is_expiry_day(symbol, dt_ist.strftime("%Y-%m-%d")))
    except Exception:
        cal_expiry = False

    # Cease uses the calendar as well: after 15:30 the nearest listed expiry
    # can roll to next week, which would otherwise look like a non-expiry book.
    expiry_for_close = bool(is_expiry or cal_expiry)
    blast_close = int(config.blast_close_min(is_expiry=expiry_for_close))
    in_blast_window = 13 * 60 <= ist_min < blast_close

    # Expiring index ladder ceases at 15:30 on expiry day. Do not score it
    # through the later cockpit F&O close.
    if expiry_for_close and ist_min >= blast_close:
        cease = f"{blast_close // 60:02d}:{blast_close % 60:02d}"
        return _blast_card(
            state="NO_TRIGGER",
            badge="GAMMA BLAST: SESSION CONCLUDED",
            description=(
                f"Expiring index contracts ceased at {cease} IST. "
                "The gamma-blast watch on this ladder is off."
            ),
            score=0,
            is_expiry=True,
            in_blast_window=False,
            primary_strike=None,
        )

    # Off-market hours safety gate: the blast watch is an open-session read.
    if not config.is_market_open(dt_ist):
        fno_close = int(getattr(config, "FNO_CLOSE_MIN", 15 * 60 + 40))
        close_lbl = f"{fno_close // 60:02d}:{fno_close % 60:02d}"
        return _blast_card(
            state="NO_TRIGGER",
            badge="GAMMA BLAST: SESSION CONCLUDED",
            description=f"Market session closed at {close_lbl} IST (F&O close). The gamma-blast watch is off.",
            score=0,
            is_expiry=False,
            in_blast_window=False,
            primary_strike=None,
        )

    try:
        from config import strike_step_for
        step = float(strike_step_for(symbol))
    except Exception:
        step = 50.0 if str(symbol or "").upper() == "NIFTY" else 100.0

    # 3. Wall Proximity & Target Strike
    cw_dist = call_wall - spot if call_wall > 0 else 9999.0
    pw_dist = spot - put_wall if put_wall > 0 else 9999.0

    cw_breach = (call_wall > 0 and spot >= call_wall - 5.0)
    cw_testing = (call_wall > 0 and spot >= call_wall - step * 0.6)
    pw_breach = (put_wall > 0 and spot <= put_wall + 5.0)
    pw_testing = (put_wall > 0 and spot <= put_wall + step * 0.6)

    # 4. Covering is the change in strike OI over the last few minutes.
    # The day's call_doi stays positive after a normal morning build, and that
    # is not writers defending the blast.
    note_strike_oi(symbol, oi_strikes, dt_ist)
    cover_frac = 0.0
    primary_strike = None
    cover_side = "call"
    if cw_testing or (cw_dist <= pw_dist and call_wall > 0):
        primary_strike = call_wall
        cover_side = "call"
    elif pw_testing or put_wall > 0:
        primary_strike = put_wall
        cover_side = "put"
    cover_known = False
    if primary_strike:
        recent = window_cover_frac(symbol, float(primary_strike), cover_side, dt_ist)
        if recent is not None:
            cover_frac = recent
            cover_known = True

    # 5. Non-Expiry Session
    if not is_expiry:
        score = 22
        if cw_testing or pw_testing:
            score += 6
        if regime == "NEGATIVE" or (flip > 0 and spot < flip):
            score += 4
        score = max(10, min(32, score))

        dte_str = f"{dte_now:.1f}d" if (dte_now is not None and dte_now > 0) else "off-cycle"
        return _blast_card(
            state="NO_TRIGGER",
            badge="GAMMA BLAST: INACTIVE (NON-EXPIRY)",
            description=f"Non-expiry session ({dte_str} to nearest expiry). 0-DTE blast inactive.",
            score=score,
            is_expiry=False,
            in_blast_window=in_blast_window,
            primary_strike=primary_strike,
            cover_frac=cover_frac if cover_known else None,
            cover_known=cover_known,
            cover_side=cover_side if primary_strike else None,
        )

    raw_flags = getattr(levels, "flags", None)
    flags = raw_flags if isinstance(raw_flags, (list, tuple)) else []
    if any("near book expired" in str(flag) for flag in flags):
        return _blast_card(
            state="NO_TRIGGER",
            badge="GAMMA BLAST: INACTIVE",
            description="Near gamma has gone to dust. No strike is named as a wall.",
            score=12,
            is_expiry=True,
            in_blast_window=in_blast_window,
            primary_strike=None,
        )

    # 6. Expiry Session: Pre-Blast Window (< 13:00 IST)
    if not in_blast_window and ist_min < 13 * 60:
        base_score = 24
        if cw_testing or pw_testing:
            base_score = 38
            state = "COILING"
            badge = "GAMMA BLAST: COILING (PRE-BLAST)"
            desc = f"0-DTE morning session. Spot testing {'Call' if cw_testing else 'Put'} barrier ({primary_strike:,.0f}). Blast acceleration window opens at 13:00 IST."
        else:
            state = "NO_TRIGGER"
            badge = "GAMMA BLAST: INACTIVE (MORNING)"
            desc = "0-DTE morning. No blast trigger yet. The blast window is 13:00–15:30 IST."
        return _blast_card(
            state=state,
            badge=badge,
            description=desc,
            score=base_score,
            is_expiry=True,
            in_blast_window=False,
            primary_strike=primary_strike,
            cover_frac=cover_frac if cover_known else None,
            cover_known=cover_known,
            cover_side=cover_side if primary_strike else None,
        )

    # 7. Expiry Session: Afternoon Blast Window (13:00 through the F&O close)
    # Ignition points (0 to 40)
    if cover_frac < 0:
        # Writers covering! Saturates at 30% covering
        ignition_pts = min(40.0, (-cover_frac / _FULL_COVER) * 40.0)
    elif cover_frac > 0.05:
        # Writers actively defending (adds resistance)
        ignition_pts = 0.0
    else:
        ignition_pts = 12.0

    # Proximity & Breach points (0 to 40)
    if cw_breach:
        progress = min(1.0, max(0.0, (spot - call_wall + 10.0) / (step * 0.8)))
        proximity_pts = 26.0 + progress * 14.0
    elif pw_breach:
        progress = min(1.0, max(0.0, (put_wall + 10.0 - spot) / (step * 0.8)))
        proximity_pts = 26.0 + progress * 14.0
    elif cw_testing:
        proximity_pts = 14.0 + (1.0 - max(0.0, cw_dist) / (step * 0.6)) * 12.0
    elif pw_testing:
        proximity_pts = 14.0 + (1.0 - max(0.0, pw_dist) / (step * 0.6)) * 12.0
    else:
        proximity_pts = 6.0

    # Regime & Accelerator points (0 to 20)
    regime_pts = 0.0
    if regime == "NEGATIVE":
        regime_pts += 10.0
    if flip > 0 and spot < flip:
        regime_pts += 10.0
    elif net_gex < -100_000_000.0:
        regime_pts += 5.0

    raw_score = round(ignition_pts + proximity_pts + regime_pts)

    # Defending cap: open interest rising at the strike over the last few minutes.
    if cover_known and cover_frac > 0.05:
        raw_score = min(raw_score, 34)
    # A breach with no recent open-interest tape is a location, not a blast yet.
    elif not cover_known:
        raw_score = min(raw_score, 59)

    score = max(12, min(96, raw_score))

    # Hard rule: never report TRIGGERED without a known covering tape.
    if not cover_known and score >= 60:
        score = 59

    # Collapsed walls (call == put) are pin/compress geometry — same score math,
    # different badge so ACTIVE is not read as an expansion cue.
    pin_geometry = (
        call_wall > 0
        and put_wall > 0
        and abs(call_wall - put_wall) < 1e-6
    )

    # Secondary research grade (sustain vs pin). Location score is the nearness map;
    # after a confirmed cross the expiry desk primary is cross_score.
    wall_ratio, wall_frac = None, None
    if primary_strike and cover_side:
        wall_ratio, wall_frac = _wall_ahead_from_book(
            oi_strikes, float(primary_strike), cover_side, step,
            symbol=symbol, now=dt_ist,
        )
    sustain = secondary_sustain_grade(
        cover_frac=cover_frac,
        cover_known=cover_known,
        pin_geometry=pin_geometry,
        prem_exp=None,  # LTP history not in the short-window OI tape yet
        wall_ratio=wall_ratio,
        wall_frac=wall_frac,
    )
    sustain_score = None if sustain is None else sustain.get("score")
    sustain_grade = None if sustain is None else sustain.get("grade")

    if score >= 60 and cover_known:
        state = "TRIGGERED"
        if pin_geometry:
            badge = "GAMMA PIN: COMPRESS"
            desc = (
                f"Call and put gamma concentrate at ₹{call_wall:,.0f}. "
                "That is a location and concentration map, not an expansion cue."
            )
        elif cw_breach or spot > (call_wall + put_wall) / 2:
            badge = "GAMMA BLAST: ACTIVE"
            desc = f"Spot is through the call-gamma strike at ₹{call_wall:,.0f}. That is a location on the book, not a measured hedge."
        else:
            badge = "GAMMA BLAST: ACTIVE"
            desc = f"Spot is through the put-gamma strike at ₹{put_wall:,.0f}. That is a location on the book, not a measured hedge."
    elif score >= 35:
        state = "COILING"
        if pin_geometry:
            badge = "GAMMA PIN: COILING"
            desc = (
                f"Spot is within {abs(spot - call_wall):.0f} pts of the shared "
                f"₹{call_wall:,.0f} gamma strike. Nearness is a map, not a coil that must break."
            )
        elif (
            score >= 50
            and cover_known
            and cover_frac is not None
            and cover_frac < -0.05
        ):
            # Upper coil + covering tape = the only "imminent" language.
            # Sensex 19 Nov spent much of the afternoon in 35–54 COILING without
            # expansion; calling that IMMINENT trained the wrong alert habit.
            badge = "GAMMA BLAST: IMMINENT"
            target_name = "Call Wall" if cw_testing else ("Put Wall" if pw_testing else "barrier")
            desc = (
                f"Spot is within {abs(spot - (primary_strike or spot)):.0f} pts of the {target_name} "
                f"with writers covering ({cover_frac:.0%}). That is an imminent watch on the map, "
                "not a paid direction."
            )
        else:
            badge = "GAMMA BLAST: COILING"
            target_name = "Call Wall" if cw_testing else ("Put Wall" if pw_testing else "barrier")
            desc = f"Spot is within {abs(spot - (primary_strike or spot)):.0f} pts of the {target_name}. Nearness is a map, not a coil that must break."
    else:
        state = "NO_TRIGGER"
        badge = "GAMMA BLAST: INACTIVE"
        desc = f"No blast trigger. Put-gamma strike {put_wall:,.0f}, call-gamma strike {call_wall:,.0f}. Concentration is a map, not a pin."

    if sustain_grade and state == "TRIGGERED":
        desc = (
            f"{desc} Sustain read: {sustain_grade} "
            f"(research grade {sustain_score}/100 — not a direction call)."
        )

    primary_strike, state, badge, score, desc, spot_stalled = _apply_late_spot_stall(
        symbol=symbol,
        spot=spot,
        now=dt_ist,
        step=step,
        fno_close_min=blast_close,
        primary_strike=primary_strike,
        state=state,
        badge=badge,
        score=int(score),
        description=desc,
    )

    return _blast_card(
        state=state,
        badge=badge,
        description=desc,
        score=score,
        is_expiry=True,
        in_blast_window=in_blast_window,
        primary_strike=primary_strike,
        cover_frac=cover_frac if cover_known else None,
        cover_known=cover_known,
        cover_side=cover_side if primary_strike else None,
        ignition_pts=round(ignition_pts, 2),
        proximity_pts=round(proximity_pts, 2),
        regime_pts=round(regime_pts, 2),
        sustain_score=sustain_score,
        sustain_grade=sustain_grade,
        pin_geometry=pin_geometry,
        spot_stalled=spot_stalled,
    )


_SCORE_FIELDS = (
    "timestamp_utc", "time_ist", "date_ist", "symbol", "spot",
    "score", "state", "primary_strike", "badge",
    "call_wall", "put_wall", "in_blast_window",
    "cover_frac", "cover_known", "cover_side",
    "ignition_pts", "proximity_pts", "regime_pts",
    "pin_geometry", "sustain_score", "sustain_grade",
    "spot_stalled",
    # Desk-enriched (after attach_expiry). Empty on pre-desk morning prints.
    "location_score", "cross_score", "verdict_primary",
    "study_state", "study_trade", "study_action",
    "near_book_expired",
    # Final-window measurements (desk). Empty off expiry / before attach.
    "blast_close",
    "synthetic",
    "spot_synth_gap",
    "synth_atm",
    "synth_straddle",
    "box_pts",
    "two_sided_decay",
    "fut_close_5m",
    "fut_vs_box",
)
_score_written: dict[str, tuple] = {}
BLAST_SCORE_DIR = (
    Path(__file__).resolve().parents[1] / "data" / "journal" / "gamma_blast_score"
)
BLAST_SCORE_MINUTE_DIR = (
    Path(__file__).resolve().parents[1] / "data" / "journal" / "gamma_blast_score_minute"
)


def _score_minute_present(path: Path, minute: str) -> bool:
    """True if ``time_ist`` already appears in the CSV (any schema)."""
    import csv

    if not path.exists() or path.stat().st_size == 0:
        return False
    with path.open("r", newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            if (row.get("time_ist") or "") == minute:
                return True
    return False


def _migrate_score_csv_header(path: Path) -> None:
    """Rewrite an on-disk score CSV to ``_SCORE_FIELDS`` when the header drifted."""
    import csv

    if not path.exists() or path.stat().st_size == 0:
        return
    with path.open("r", newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        old_fields = list(reader.fieldnames or [])
        if old_fields == list(_SCORE_FIELDS):
            return
        rows = list(reader)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_SCORE_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            out = {k: row.get(k, "") for k in _SCORE_FIELDS}
            writer.writerow(out)
    tmp.replace(path)


def _row_components_complete(row: dict) -> bool:
    """CSV / card row has the afternoon fields a trusted TRIGGERED print needs."""
    if row.get("ignition_pts") in (None, ""):
        return False
    if row.get("proximity_pts") in (None, ""):
        return False
    if row.get("regime_pts") in (None, ""):
        return False
    ck = row.get("cover_known")
    if ck in (None, "", 0, "0", False, "False", "false"):
        return False
    if row.get("primary_strike") in (None, ""):
        return False
    return True


def _desk_fields_richer(new: dict, prior: dict) -> bool:
    """True when ``new`` carries desk columns that ``prior`` still has blank.

    Allows same-minute backfill of cross/study without replacing the first
    location-score print (first TRIGGERED / score trajectory stays).
    """
    for key in (
        "cross_score", "verdict_primary", "study_state", "study_trade",
        "location_score", "study_action",
        "synthetic", "box_pts", "fut_close_5m",
    ):
        if new.get(key) not in (None, "") and prior.get(key) in (None, ""):
            return True
    return False


def _rewrite_score_csv(path: Path, rows: list[dict]) -> None:
    """Atomic rewrite of a daily score CSV under the caller's flock."""
    import csv

    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_SCORE_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in _SCORE_FIELDS})
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    tmp.replace(path)


def journal_blast_read(symbol: str, spot: float, result: dict, fetched_at=None) -> bool:
    """Append one card reading per IST minute (headless + UI share this path).

    Cross-process safe: an on-disk flock + CSV scan enforce one row per
    symbol per minute even when web_server, log_timeseries, and
    log_gamma_blast all evaluate the same card. Returns True when a row
    was written. Incomplete TRIGGERED prints are refused; a complete print
    may replace an incomplete same-minute row. Directory:
    ``data/journal/gamma_blast_score/<SYMBOL>``.
    """
    import csv

    if not result or result.get("score") is None:
        return False

    # Fail loud: never journal ACTIVE/TRIGGERED without covering components.
    state = str(result.get("state") or "").upper()
    badge = str(result.get("badge") or "").upper()
    active_like = state == "TRIGGERED" or ": ACTIVE" in badge or "COMPRESS" in badge
    if active_like and not blast_components_complete(result):
        return False

    if fetched_at is None:
        fetched_at = datetime.now(timezone.utc)
    elif getattr(fetched_at, "tzinfo", None) is None:
        fetched_at = fetched_at.replace(tzinfo=timezone.utc)
    # Slow pulls: fetched_at can lag the write clock by >1 minute. Stamping the
    # score tape with the fetch minute then advancing due to "now" orphans the
    # write minute (Dec-8 class hole). When lag is in (45s, 10m], bucket by
    # write-clock IST so a successful journalable capture still lands in that
    # minute. Larger lag keeps fetched_at (replay / clock skew / old stamps).
    # Incomplete TRIGGERED/COMPRESS still refuse above — this does not invent rows.
    _IST = timezone(timedelta(hours=5, minutes=30))
    write_now = datetime.now(timezone.utc)
    lag_s = (write_now - fetched_at).total_seconds()
    stamp = write_now if 45.0 < lag_s <= 600.0 else fetched_at
    ist = stamp.astimezone(_IST)
    minute = ist.strftime("%H:%M")
    day = ist.strftime("%Y-%m-%d")
    key = (day, minute)
    sym = (symbol or "NIFTY").upper()

    levels = result.get("levels") or {}
    call_wall = result.get("call_wall", levels.get("call_wall") if isinstance(levels, dict) else None)
    put_wall = result.get("put_wall", levels.get("put_wall") if isinstance(levels, dict) else None)
    directory = BLAST_SCORE_DIR / sym
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{day}.csv"
    lock_path = directory / f".{day}.score.lock"

    def _fmt(val):
        if val is None or val == "":
            return ""
        if isinstance(val, bool):
            return int(val)
        if isinstance(val, float):
            return round(val, 6)
        return val

    row = {
        "timestamp_utc": stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "time_ist": minute,
        "date_ist": day,
        "symbol": sym,
        "spot": round(float(spot), 2) if spot else "",
        "score": result.get("score"),
        "state": result.get("state"),
        "primary_strike": "" if result.get("primary_strike") is None else result.get("primary_strike"),
        "badge": result.get("badge") or "",
        "call_wall": "" if call_wall in (None, "") else call_wall,
        "put_wall": "" if put_wall in (None, "") else put_wall,
        "in_blast_window": int(bool(result.get("in_blast_window"))),
        "cover_frac": _fmt(result.get("cover_frac")),
        "cover_known": _fmt(result.get("cover_known")),
        "cover_side": result.get("cover_side") or "",
        "ignition_pts": _fmt(result.get("ignition_pts")),
        "proximity_pts": _fmt(result.get("proximity_pts")),
        "regime_pts": _fmt(result.get("regime_pts")),
        "pin_geometry": _fmt(result.get("pin_geometry")),
        "sustain_score": _fmt(result.get("sustain_score")),
        "sustain_grade": result.get("sustain_grade") or "",
        "spot_stalled": _fmt(bool(result.get("spot_stalled"))),
        "location_score": _fmt(result.get("location_score", result.get("score"))),
        "cross_score": _fmt(result.get("cross_score")),
        "verdict_primary": result.get("verdict_primary") or "",
        "study_state": result.get("study_state") or "",
        "study_trade": result.get("study_trade") or "",
        "study_action": (result.get("study_action") or "")[:160],
        "near_book_expired": _fmt(bool(result.get("near_book_expired"))),
        "blast_close": result.get("blast_close") or "",
        "synthetic": _fmt(result.get("synthetic")),
        "spot_synth_gap": _fmt(result.get("spot_synth_gap")),
        "synth_atm": _fmt(result.get("synth_atm")),
        "synth_straddle": _fmt(result.get("synth_straddle")),
        "box_pts": _fmt(result.get("box_pts")),
        "two_sided_decay": _fmt(result.get("two_sided_decay")),
        "fut_close_5m": _fmt(result.get("fut_close_5m")),
        "fut_vs_box": result.get("fut_vs_box") or "",
    }

    # Cross-process critical section: flock → load → replace-or-append.
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        locked = _flock_exclusive(lock_file)
        _migrate_score_csv_header(path)
        existing: list[dict] = []
        if path.exists() and path.stat().st_size > 0:
            with path.open("r", newline="", encoding="utf-8") as handle:
                existing = list(csv.DictReader(handle))
        same = [r for r in existing if (r.get("time_ist") or "") == minute]
        if same:
            prior = same[0]
            upgrade = (not _row_components_complete(prior)) and _row_components_complete(row)
            enrich = _desk_fields_richer(row, prior)
            if upgrade or enrich:
                if enrich and not upgrade:
                    # Keep the first print's trajectory; fill blank desk columns only.
                    merged = dict(prior)
                    for k in (
                        "location_score", "cross_score", "verdict_primary",
                        "study_state", "study_trade", "study_action", "near_book_expired",
                        "blast_close", "synthetic", "spot_synth_gap", "synth_atm",
                        "synth_straddle", "box_pts", "two_sided_decay",
                        "fut_close_5m", "fut_vs_box",
                    ):
                        if row.get(k) not in (None, "") and merged.get(k) in (None, ""):
                            merged[k] = row[k]
                    row = merged
                kept = [r for r in existing if (r.get("time_ist") or "") != minute]
                kept.append(row)
                kept.sort(key=lambda r: (r.get("time_ist") or "", r.get("timestamp_utc") or ""))
                _rewrite_score_csv(path, kept)
                _score_written[sym] = key
                return True
            _score_written[sym] = key
            return False

        new_file = not path.exists() or path.stat().st_size == 0
        with path.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=_SCORE_FIELDS, extrasaction="ignore")
            if new_file:
                writer.writeheader()
            writer.writerow(row)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        _score_written[sym] = key
        if not locked:
            pass
        return True


def journal_blast_from_dashboard(dash, symbol: str = "NIFTY") -> bool:
    """Evaluate + journal from a live pull (timeseries / blast loop). Fail soft."""
    try:
        result = capture_expiry_blast_tape(dash, symbol, journal=True)
    except Exception:
        return False
    return bool(result.get("_score_journaled"))


def capture_expiry_blast_tape(dash, symbol: str = "NIFTY", *, journal: bool = True) -> dict:
    """Evaluate → attach expiry desk → optional score journal.

    Headless capture (log_timeseries / log_gamma_blast) and the cockpit share this
    path so desk points and cross/study fields do not depend on a browser tab.
    Returns the desk-enriched blast card. ``_score_journaled`` is True when a
    score-tape row was written this call.
    """
    symbol = (symbol or getattr(dash, "symbol", None) or "NIFTY").upper()
    try:
        result = evaluate_dashboard_gamma_blast(dash, symbol)
    except Exception:
        return {"is_expiry": False, "_score_journaled": False}
    result = dict(result or {})
    eval_expiry = bool(result.get("is_expiry"))
    levels = getattr(dash, "levels", None)
    result["call_wall"] = float(getattr(levels, "call_wall", 0.0) or 0.0) or None
    result["put_wall"] = float(getattr(levels, "put_wall", 0.0) or 0.0) or None
    result["near_book_expired"] = bool(getattr(levels, "near_book_expired", False))
    # attach_expiry marks calendar-expiry after cash close and writes desk points on
    # freeze — always run it so headless capture stays tab-free.
    attach_ok = True
    try:
        from app.expiry_desk import attach_expiry
        result = attach_expiry(symbol, dash, result)
    except Exception as attach_exc:
        attach_ok = False
        result["_attach_failed"] = True
        result["attach_error"] = str(attach_exc)
        try:
            import logging
            logging.getLogger(__name__).warning(
                "expiry desk attach failed for %s: %s", symbol, attach_exc,
            )
        except Exception:
            pass
    if result.get("location_score") is None and result.get("score") is not None:
        result["location_score"] = result.get("score")
    try:
        import config
        close_min = int(config.blast_close_min(is_expiry=bool(result.get("is_expiry"))))
        result["blast_close"] = f"{close_min // 60:02d}:{close_min % 60:02d}"
    except Exception:
        result["blast_close"] = result.get("blast_close") or ""
    wrote = False
    # Score tape: evaluator expiry + successful desk attach (no silent empty desk cols).
    if journal and eval_expiry and attach_ok and result.get("score") is not None:
        try:
            spot = float(getattr(levels, "spot", 0.0) or 0.0)
            wrote = bool(journal_blast_read(
                symbol, spot, result, getattr(dash, "fetched_at", None),
            ))
        except Exception:
            wrote = False
    elif journal and eval_expiry and not attach_ok:
        result["study_action"] = (
            result.get("study_action")
            or "Desk attach failed — score tape skipped this poll."
        )
    result["_score_journaled"] = wrote
    return result


def collapse_blast_score_first_print(rows: list[dict]) -> list[dict]:
    """Keep the earliest ``timestamp_utc`` row per ``time_ist`` (research grid).

    Multi-writer pollution left TRIGGERED and NO_TRIGGER in the same minute;
    studies must use the first print, not the max score in the minute.
    """
    best: dict[str, dict] = {}
    for row in rows or []:
        minute = row.get("time_ist") or ""
        if not minute:
            continue
        prev = best.get(minute)
        if prev is None:
            best[minute] = row
            continue
        if (row.get("timestamp_utc") or "") < (prev.get("timestamp_utc") or ""):
            best[minute] = row
    return [best[m] for m in sorted(best)]


def write_blast_score_minute_grid(
    symbol: str,
    day: str,
    *,
    src_dir: Path | None = None,
    dst_dir: Path | None = None,
) -> Path | None:
    """Collapse a polluted daily score CSV into a one-row-per-minute grid.

    Writes ``gamma_blast_score_minute/<SYM>/<day>.csv`` by default. Returns the
    output path, or None when the source file is missing.
    """
    import csv

    sym = (symbol or "NIFTY").upper()
    src_root = Path(src_dir) if src_dir is not None else BLAST_SCORE_DIR
    dst_root = Path(dst_dir) if dst_dir is not None else BLAST_SCORE_MINUTE_DIR
    src = src_root / sym / f"{day}.csv"
    if not src.exists():
        return None
    with src.open("r", newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    collapsed = collapse_blast_score_first_print(rows)
    out_dir = dst_root / sym
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{day}.csv"
    # Preserve source columns; pad any missing research fields.
    fieldnames = list(_SCORE_FIELDS)
    for row in collapsed:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in collapsed:
            writer.writerow({k: row.get(k, "") for k in fieldnames})
    return out

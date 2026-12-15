"""Wall strength, challenger, and expiry-scoped migration ledger.

Walls remain concentration under ``short_call_short_put`` — not floors,
ceilings, or dealer-defend claims. This module answers: is the named wall
still dominant, is it weakening, and where is a same-side challenger forming
for the *active expiry* until settlement. Prior-expiry seals are context only.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

import pandas as pd

from gex.core import NEAR_STRIKES, SIGN_MODEL

# Transparent ratios — retune only after journal audit.
DOMINANT_MIN = 0.65
CONTESTED_MIN = 0.55
RUNNER_SHARE_CONTESTED = 0.80  # runner_mag / wall_mag >= this → contested
DWELL_DOMINANT_MIN = 15.0
CHALLENGER_WINDOW_MIN = 30.0
PEAK_DELTA_WEAKEN = -0.08


@dataclass
class SideSnapshot:
    side: str  # CALL | PUT
    wall_strike: float | None
    wall_mag: float
    runner_strike: float | None
    runner_mag: float
    dominance: float | None  # wall / (wall + runner); None if no wall
    near_book_expired: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SideMigration:
    side: str
    expiry: str
    state: str
    dominance: float | None
    dwell_min: float
    wall_strike: float | None
    wall_mag: float = 0.0
    runner_strike: float | None = None
    runner_dominance_gap: float | None = None
    challenger_strike: float | None = None
    challenger_doi_confirm: bool = False
    peak_delta_30m: float | None = None
    character: str | None = None
    oi_asof: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _col_for_side(side: str) -> str:
    s = (side or "").upper()
    if s in ("CALL", "C", "CW", "CALL_WALL"):
        return "call_gex"
    if s in ("PUT", "P", "PW", "PUT_WALL"):
        return "put_gex"
    raise ValueError(f"side must be CALL or PUT; got {side!r}")


def _side_label(side: str) -> str:
    return "CALL" if _col_for_side(side) == "call_gex" else "PUT"


def _near_band(per_strike: pd.DataFrame, spot: float, step: float) -> pd.DataFrame:
    band = float(step) * NEAR_STRIKES
    return per_strike[(per_strike["strike"] - float(spot)).abs() <= band + 1e-6].copy()


def wall_side_snapshot(
    per_strike: pd.DataFrame,
    side: str,
    spot: float,
    step: float,
    *,
    wall_strike: float | None = None,
    near_book_expired: bool = False,
) -> SideSnapshot:
    """Runner-up and dominance for one side inside the near band.

    ``wall_strike`` should already be the live named wall (post-``live_walls``).
    When blanked / expired, dominance is None.
    """
    label = _side_label(side)
    col = _col_for_side(side)
    if near_book_expired or per_strike is None or per_strike.empty:
        return SideSnapshot(
            side=label,
            wall_strike=None,
            wall_mag=0.0,
            runner_strike=None,
            runner_mag=0.0,
            dominance=None,
            near_book_expired=True,
        )

    near = _near_band(per_strike, spot, step)
    if near.empty:
        near = per_strike

    ranked = near.assign(_mag=near[col].abs()).sort_values("_mag", ascending=False)
    if wall_strike is None or float(wall_strike) <= 0:
        # Fall back to band peak if caller has not named a wall.
        if ranked.empty or float(ranked.iloc[0]["_mag"]) <= 0:
            return SideSnapshot(
                side=label, wall_strike=None, wall_mag=0.0,
                runner_strike=None, runner_mag=0.0, dominance=None,
            )
        wall_strike = float(ranked.iloc[0]["strike"])

    wall_rows = ranked[(ranked["strike"] - float(wall_strike)).abs() < 1e-6]
    wall_mag = float(wall_rows["_mag"].iloc[0]) if not wall_rows.empty else 0.0

    runners = ranked[(ranked["strike"] - float(wall_strike)).abs() >= 1e-6]
    if runners.empty or float(runners.iloc[0]["_mag"]) <= 0:
        runner_strike = None
        runner_mag = 0.0
        dominance = 1.0 if wall_mag > 0 else None
    else:
        runner_strike = float(runners.iloc[0]["strike"])
        runner_mag = float(runners.iloc[0]["_mag"])
        denom = wall_mag + runner_mag
        dominance = (wall_mag / denom) if denom > 0 else None

    return SideSnapshot(
        side=label,
        wall_strike=float(wall_strike) if wall_strike else None,
        wall_mag=wall_mag,
        runner_strike=runner_strike,
        runner_mag=runner_mag,
        dominance=dominance,
        near_book_expired=False,
    )


def classify_state(
    *,
    dominance: float | None,
    dwell_min: float,
    prev_dominance: float | None = None,
    peak_delta: float | None = None,
    challenger_rising: bool = False,
    near_book_expired: bool = False,
    title_just_changed: bool = False,
) -> str:
    if near_book_expired or dominance is None:
        return "EXPIRED"
    if title_just_changed:
        return "MIGRATING"

    weakening = False
    if prev_dominance is not None and dominance < prev_dominance - 0.02:
        weakening = True
    if peak_delta is not None and peak_delta <= PEAK_DELTA_WEAKEN and challenger_rising:
        weakening = True
    if weakening:
        return "WEAKENING"

    # runner_mag / wall_mag >= RUNNER_SHARE_CONTESTED → contested even if dom looks high.
    runner_ratio = (1.0 - dominance) / max(dominance, 1e-9)
    if runner_ratio >= RUNNER_SHARE_CONTESTED or dominance < DOMINANT_MIN:
        return "CONTESTED"
    if dwell_min >= DWELL_DOMINANT_MIN:
        return "DOMINANT"
    return "DOMINANT"  # high dominance, short dwell still names dominant peak


def format_dwell(dwell_min: float) -> str:
    if dwell_min < 60:
        return f"{int(round(dwell_min))}m"
    hours = dwell_min / 60.0
    if hours < 10:
        return f"{hours:.1f}h"
    return f"{int(round(hours))}h"


def format_kpi_sub(
    state: str,
    dominance: float | None,
    dwell_min: float,
    *,
    challenger_strike: float | None = None,
    base_sub: str | None = None,
) -> str:
    if state == "EXPIRED":
        return base_sub or "Near book expired"
    bits: list[str] = [state]
    if dominance is not None:
        bits.append(f"dom {int(round(dominance * 100))}%")
    if dwell_min > 0:
        bits.append(format_dwell(dwell_min))
    if challenger_strike and state in ("CONTESTED", "WEAKENING", "MIGRATING"):
        bits.append(f"next {int(round(float(challenger_strike)))}")
    return " · ".join(bits)


def migration_character(
    *,
    old_strike: float | None,
    new_strike: float | None,
    spot: float,
    side: str,
    near_book_was_expired: bool = False,
    in_blast_window: bool = False,
) -> str | None:
    if near_book_was_expired:
        return "DUST_COLLAPSE"
    if old_strike is None or new_strike is None:
        return None
    if abs(float(old_strike) - float(new_strike)) < 1e-6:
        return None
    if in_blast_window:
        return "EXPIRY_UNWIND"
    label = _side_label(side)
    # Chase: spot already through the old wall in the break direction.
    if label == "CALL" and spot > float(old_strike) and float(new_strike) > float(old_strike):
        return "CHASE"
    if label == "PUT" and spot < float(old_strike) and float(new_strike) < float(old_strike):
        return "CHASE"
    return "RELOCATE"


def _parse_ts(ts: Any) -> datetime | None:
    if ts is None or ts == "":
        return None
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    s = str(ts).strip()
    if s.endswith("Z"):
        try:
            return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def dwell_minutes_for_strike(
    history: Sequence[dict[str, Any]],
    *,
    wall_key: str,
    strike: float | None,
    now: datetime | None = None,
) -> float:
    """Minutes the current strike has held the title, walking history newest-last.

    ``history`` rows need ``timestamp_utc`` (or ``ts``) and ``wall_key`` strike.
    Counts contiguous trailing snapshots equal to ``strike``.
    """
    if strike is None or float(strike) <= 0 or not history:
        return 0.0
    target = float(strike)
    trailing: list[datetime] = []
    for row in reversed(list(history)):
        try:
            w = float(row.get(wall_key) or 0)
        except (TypeError, ValueError):
            break
        if abs(w - target) >= 1e-6:
            break
        ts = _parse_ts(row.get("timestamp_utc") or row.get("ts"))
        if ts is None:
            continue
        trailing.append(ts)
    if not trailing:
        return 0.0
    oldest = min(trailing)
    newest = max(trailing)
    end = now or newest
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return max(0.0, (end - oldest).total_seconds() / 60.0)


def peak_delta_vs_baseline(
    history: Sequence[dict[str, Any]],
    *,
    mag_key: str,
    lookback_min: float = 30.0,
    now: datetime | None = None,
) -> float | None:
    """Relative change in wall magnitude vs the oldest point inside the lookback."""
    if not history:
        return None
    end = now or _parse_ts(history[-1].get("timestamp_utc") or history[-1].get("ts"))
    if end is None:
        return None
    window: list[float] = []
    for row in history:
        ts = _parse_ts(row.get("timestamp_utc") or row.get("ts"))
        if ts is None:
            continue
        age_min = (end - ts).total_seconds() / 60.0
        if age_min > lookback_min:
            continue
        try:
            m = float(row.get(mag_key) or 0)
        except (TypeError, ValueError):
            continue
        if m > 0:
            window.append(m)
    if len(window) < 2:
        return None
    base, last = window[0], window[-1]
    if base <= 0:
        return None
    return (last - base) / base


def challenger_from_strike_tape(
    frames: Iterable[pd.DataFrame],
    *,
    side: str,
    spot: float,
    step: float,
    wall_strike: float | None,
    expiry: str | None,
    window_min: float = CHALLENGER_WINDOW_MIN,
) -> tuple[float | None, bool]:
    """Same-side challenger = largest near-band Δ|net_gex proxy| over the window.

    Uses ``net_gex`` magnitude change as a stand-in when per-leg gex is absent
    from oi_strikes; prefers call_oi_near / put_oi_near Δ for DOI confirm.
    Returns (challenger_strike, doi_confirm).
    """
    label = _side_label(side)
    oi_col = "call_oi_near" if label == "CALL" else "put_oi_near"
    doi_col = "call_doi_near" if label == "CALL" else "put_doi_near"
    gex_col = "net_gex"

    parts = [f for f in frames if f is not None and not f.empty]
    if not parts:
        return None, False
    df = pd.concat(parts, ignore_index=True)
    if expiry:
        exp = str(expiry)
        if "expiry" in df.columns:
            mask = df["expiry"].astype(str) == exp
            # Also accept blank expiry rows (legacy journals) when filtering would empty.
            if mask.any():
                df = df[mask | (df["expiry"].astype(str).str.strip() == "")]

    if "timestamp_utc" not in df.columns or "strike" not in df.columns:
        return None, False
    df = df.copy()
    df["_ts"] = pd.to_datetime(df["timestamp_utc"], utc=True, errors="coerce")
    df = df.dropna(subset=["_ts"])
    if df.empty:
        return None, False
    t_end = df["_ts"].max()
    t_start = t_end - pd.Timedelta(minutes=window_min)
    win = df[df["_ts"] >= t_start]
    if win.empty:
        return None, False

    band = float(step) * NEAR_STRIKES
    win = win[(win["strike"].astype(float) - float(spot)).abs() <= band + 1e-6]
    if win.empty:
        return None, False

    # Magnitude proxy: |net_gex| when present; else near OI.
    def _mag(row) -> float:
        try:
            g = abs(float(row.get(gex_col) or 0))
            if g > 0:
                return g
        except (TypeError, ValueError):
            pass
        try:
            return abs(float(row.get(oi_col) or 0))
        except (TypeError, ValueError):
            return 0.0

    first = win.sort_values("_ts").groupby("strike", as_index=False).first()
    last = win.sort_values("_ts").groupby("strike", as_index=False).last()
    first["_mag0"] = first.apply(_mag, axis=1)
    last["_mag1"] = last.apply(_mag, axis=1)
    merged = first[["strike", "_mag0"]].merge(last[["strike", "_mag1"]], on="strike")
    merged["_dmag"] = merged["_mag1"] - merged["_mag0"]

    wall = float(wall_strike) if wall_strike else None
    cands = merged
    if wall is not None:
        cands = cands[(cands["strike"].astype(float) - wall).abs() >= 1e-6]
    cands = cands[cands["_dmag"] > 0]
    if cands.empty:
        return None, False
    top = cands.sort_values("_dmag", ascending=False).iloc[0]
    chal = float(top["strike"])

    # DOI confirm from last row at challenger.
    last_chal = last[(last["strike"].astype(float) - chal).abs() < 1e-6]
    doi_ok = False
    if not last_chal.empty:
        row = last_chal.iloc[0]
        try:
            if doi_col in row.index and row.get(doi_col) is not None and str(row.get(doi_col)) != "":
                doi_ok = float(row[doi_col]) > 0
            elif oi_col in first.columns:
                m0 = first[(first["strike"].astype(float) - chal).abs() < 1e-6]
                if not m0.empty:
                    doi_ok = float(row.get(oi_col) or 0) > float(m0.iloc[0].get(oi_col) or 0)
        except (TypeError, ValueError):
            doi_ok = False
    return chal, doi_ok


def active_expiry_from_contracts(contracts: pd.DataFrame | None) -> str | None:
    if contracts is None or not isinstance(contracts, pd.DataFrame) or contracts.empty:
        return None
    if "expiry" not in contracts.columns:
        return None
    vals = sorted({str(x) for x in contracts["expiry"].dropna().unique() if str(x).strip()})
    return vals[0] if vals else None


def build_side_migration(
    *,
    side: str,
    snap: SideSnapshot,
    expiry: str,
    history: Sequence[dict[str, Any]],
    wall_key: str,
    mag_key: str,
    prev_dominance: float | None,
    challenger_strike: float | None,
    challenger_doi_confirm: bool,
    title_just_changed: bool = False,
    character: str | None = None,
    oi_asof: str | None = None,
    now: datetime | None = None,
) -> SideMigration:
    dwell = dwell_minutes_for_strike(
        history, wall_key=wall_key, strike=snap.wall_strike, now=now,
    )
    peak_d = peak_delta_vs_baseline(history, mag_key=mag_key, now=now)
    chal_rising = bool(
        challenger_strike
        and snap.runner_strike
        and abs(float(challenger_strike) - float(snap.runner_strike)) < 1e-6
    )
    state = classify_state(
        dominance=snap.dominance,
        dwell_min=dwell,
        prev_dominance=prev_dominance,
        peak_delta=peak_d,
        challenger_rising=chal_rising,
        near_book_expired=snap.near_book_expired,
        title_just_changed=title_just_changed,
    )
    gap = None
    if snap.dominance is not None:
        gap = round(1.0 - snap.dominance, 4)
    return SideMigration(
        side=_side_label(side),
        expiry=expiry,
        state=state,
        dominance=None if snap.dominance is None else round(float(snap.dominance), 4),
        dwell_min=round(dwell, 1),
        wall_strike=snap.wall_strike,
        wall_mag=float(snap.wall_mag or 0.0),
        runner_strike=snap.runner_strike,
        runner_dominance_gap=gap,
        challenger_strike=challenger_strike,
        challenger_doi_confirm=bool(challenger_doi_confirm),
        peak_delta_30m=None if peak_d is None else round(float(peak_d), 4),
        character=character,
        oi_asof=oi_asof,
    )


# Open/near-balance put|call peaks can flip every poll. A title must hold at
# least this long before the spark treats it as a real migration edge.
MIN_MIGRATE_HOLD_MIN = 5.0


def _row_book_ts(row: dict[str, Any]) -> str:
    """Timestamp for spark edges.

    Prefer explicit ``book_ts`` (chain/OI clock written at persist). Do **not**
    fall back to raw ``oi_asof`` / ``fetched_at`` on older rows — a stale Dec-11
    OI stamp on a Dec-14 poll made the path show the wrong day. Ledger
    ``timestamp_utc`` is the honest fallback for those rows.
    """
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    for raw in (
        row.get("book_ts"),
        (payload or {}).get("book_ts"),
        row.get("timestamp_utc"),
        row.get("ts"),
    ):
        if raw in (None, ""):
            continue
        parsed = _parse_ts(raw)
        if parsed is not None:
            return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return str(raw)
    return ""


def spark_from_history(
    history: Sequence[dict[str, Any]],
    *,
    wall_key: str,
    state_key: str | None = None,
    limit: int = 48,
    min_hold_min: float = MIN_MIGRATE_HOLD_MIN,
) -> list[dict[str, Any]]:
    """Migration-edge path for the expiry spark (oldest → newest).

    Collapses consecutive identical strikes, then drops title flips that did
    not hold for ``min_hold_min`` (open-auction thrash). Timestamps prefer the
    chain/OI book time when the ledger row carried one.
    """
    rows = list(history)
    runs: list[dict[str, Any]] = []
    for row in rows:
        try:
            strike = float(row.get(wall_key) or 0)
        except (TypeError, ValueError):
            continue
        if strike <= 0:
            continue
        ts = _row_book_ts(row) or str(row.get("timestamp_utc") or row.get("ts") or "")
        dom_key = "cw_dom" if "call" in wall_key else "pw_dom"
        dom = None
        if row.get(dom_key) not in (None, ""):
            try:
                dom = round(float(row[dom_key]), 3)
            except (TypeError, ValueError):
                dom = None
        state = str(row[state_key]) if state_key and row.get(state_key) else None

        if runs and abs(float(runs[-1]["strike"]) - strike) < 1e-6:
            runs[-1]["last_seen"] = ts
            if state:
                runs[-1]["state"] = state
            if dom is not None:
                runs[-1]["dom"] = dom
            continue

        runs.append({
            "strike": int(round(strike)),
            "since": ts,
            "last_seen": ts,
            "ts": ts,
            "state": state,
            "dom": dom,
        })

    if not runs:
        return []

    def _held_min(run: dict[str, Any]) -> float:
        a = _parse_ts(run.get("since"))
        b = _parse_ts(run.get("last_seen"))
        if a is None or b is None:
            return 0.0
        return max(0.0, (b - a).total_seconds() / 60.0)

    out: list[dict[str, Any]] = []
    for i, run in enumerate(runs):
        is_last = i == len(runs) - 1
        held = _held_min(run)
        if i == 0:
            pt = {
                "strike": run["strike"],
                "since": run["since"],
                "ts": run["since"],
                "last_seen": run["last_seen"],
            }
            if run.get("state"):
                pt["state"] = run["state"]
            if run.get("dom") is not None:
                pt["dom"] = run["dom"]
            out.append(pt)
            continue
        # Keep stable titles and the current tip (even if still young).
        if held < float(min_hold_min) and not is_last:
            continue
        prev = out[-1]["strike"] if out else None
        # Thrash drops can leave A → (noise) → A. Same strike is not a migrate —
        # refresh status/dom on the existing node and keep its original since.
        if prev is not None and abs(float(prev) - float(run["strike"])) < 1e-6:
            tip = out[-1]
            tip["last_seen"] = run["last_seen"]
            if run.get("state"):
                tip["state"] = run["state"]
            if run.get("dom") is not None:
                tip["dom"] = run["dom"]
            if held < float(min_hold_min) and is_last:
                tip["provisional"] = True
            else:
                tip.pop("provisional", None)
            continue
        pt = {
            "strike": run["strike"],
            "from_strike": prev,
            "migrated_at": run["since"],
            "since": run["since"],
            "ts": run["since"],
            "last_seen": run["last_seen"],
        }
        if run.get("state"):
            pt["state"] = run["state"]
        if run.get("dom") is not None:
            pt["dom"] = run["dom"]
        if held < float(min_hold_min) and is_last:
            pt["provisional"] = True
        out.append(pt)

    if limit and len(out) > limit:
        out = out[-limit:]
    return out


def migration_events_from_history(
    history: Sequence[dict[str, Any]],
    *,
    wall_key: str,
    side: str,
) -> list[dict[str, Any]]:
    """Explicit title-change events with ``migrated_at`` (derived from snapshots)."""
    events: list[dict[str, Any]] = []
    prev: float | None = None
    for row in history:
        try:
            strike = float(row.get(wall_key) or 0)
        except (TypeError, ValueError):
            continue
        if strike <= 0:
            continue
        ts = str(row.get("timestamp_utc") or row.get("ts") or "")
        if prev is not None and abs(strike - prev) >= 1e-6:
            events.append({
                "side": _side_label(side),
                "from_strike": int(round(prev)),
                "to_strike": int(round(strike)),
                "migrated_at": ts,
            })
        prev = strike
    return events


def seal_summary_payload(
    *,
    symbol: str,
    expiry: str,
    history: Sequence[dict[str, Any]],
    final_call_wall: float | None,
    final_put_wall: float | None,
    final_magnet: float | None,
    last_call_state: str | None,
    last_put_state: str | None,
    settled_at: str,
) -> dict[str, Any]:
    """Build the immutable prior-expiry carry payload from ledger history."""

    def _dwell_leader(wall_key: str) -> float | None:
        counts: dict[float, float] = {}
        prev_k: float | None = None
        prev_ts: datetime | None = None
        for row in history:
            ts = _parse_ts(row.get("timestamp_utc") or row.get("ts"))
            try:
                k = float(row.get(wall_key) or 0)
            except (TypeError, ValueError):
                continue
            if k <= 0 or ts is None:
                continue
            if prev_k is not None and prev_ts is not None and abs(prev_k - k) < 1e-6:
                counts[k] = counts.get(k, 0.0) + (ts - prev_ts).total_seconds() / 60.0
            elif prev_k is None:
                counts[k] = counts.get(k, 0.0)
            prev_k, prev_ts = k, ts
        if not counts:
            return final_call_wall if "call" in wall_key else final_put_wall
        return max(counts.items(), key=lambda kv: kv[1])[0]

    def _migrations(wall_key: str) -> int:
        n = 0
        prev = None
        for row in history:
            try:
                k = float(row.get(wall_key) or 0)
            except (TypeError, ValueError):
                continue
            if k <= 0:
                continue
            if prev is not None and abs(prev - k) >= 1e-6:
                n += 1
            prev = k
        return n

    def _corridor(wall_key: str) -> list[float] | None:
        vals = []
        for row in history:
            try:
                k = float(row.get(wall_key) or 0)
            except (TypeError, ValueError):
                continue
            if k > 0:
                vals.append(k)
        if not vals:
            return None
        return [float(min(vals)), float(max(vals))]

    return {
        "symbol": symbol.upper(),
        "expiry": expiry,
        "final_call_wall": final_call_wall,
        "final_put_wall": final_put_wall,
        "final_magnet": final_magnet,
        "high_dwell_call": _dwell_leader("call_wall"),
        "high_dwell_put": _dwell_leader("put_wall"),
        "migration_count_call": _migrations("call_wall"),
        "migration_count_put": _migrations("put_wall"),
        "corridor_call": _corridor("call_wall"),
        "corridor_put": _corridor("put_wall"),
        "last_states": {"call": last_call_state, "put": last_put_state},
        "settled_at": settled_at,
        "dealer_sign_model": SIGN_MODEL,
        "context_only": True,
    }


# Synthetic demo spots (data/demo.DEFAULT_DEMO_SPOTS). A ledger row at these
# prints is not a live chain and must never count as a wall migration.
_DEMO_SPOTS = {
    "NIFTY": 24500.0,
    "BANKNIFTY": 51400.0,
    "SENSEX": 72382.0,
}
_DEMO_SPOT_TOL = 0.51
_FAKE_SOURCE_BITS = ("demo", "synthetic", "mock", "test")


def is_demo_spot(symbol: str | None, spot: float | None) -> bool:
    """True when ``spot`` matches the canned demo print for the index."""
    try:
        px = float(spot or 0)
    except (TypeError, ValueError):
        return False
    if px <= 0:
        return False
    key = (symbol or "").upper()
    demo = _DEMO_SPOTS.get(key)
    if demo is None:
        return False
    return abs(px - demo) <= _DEMO_SPOT_TOL


def is_fake_book_source(source: str | None) -> bool:
    src = str(source or "").lower()
    return any(bit in src for bit in _FAKE_SOURCE_BITS)


def should_persist_wall_ledger(
    *,
    symbol: str | None,
    spot: float | None,
    source: str | None = None,
    market_open: bool = False,
    is_degraded: bool = False,
) -> bool:
    """Gate ledger writes: real chain, market session only.

    Off-session cockpit polls can flip between the last-good book and the
    synthetic demo (Nifty 24,500). Those flips are not wall migrations.
    """
    if not market_open:
        return False
    if is_degraded:
        return False
    if is_fake_book_source(source):
        return False
    if is_demo_spot(symbol, spot):
        return False
    try:
        if float(spot or 0) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    return True


def filter_trusted_history(
    history: Sequence[dict[str, Any]],
    *,
    symbol: str | None,
) -> list[dict[str, Any]]:
    """Drop demo-spot rows so spark/dwell never treat a synthetic book as a migrate."""
    out: list[dict[str, Any]] = []
    for row in history:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        src = payload.get("source") if payload else None
        if is_fake_book_source(src):
            continue
        if is_demo_spot(symbol, row.get("spot")):
            continue
        out.append(row)
    return out


def wall_migration_clause(call: SideMigration | None, put: SideMigration | None) -> str | None:
    """Gated book-line clause — only contested/weakening, map language only."""
    parts: list[str] = []
    for mig, name in ((call, "call wall"), (put, "put wall")):
        if mig is None or mig.state not in ("CONTESTED", "WEAKENING"):
            continue
        bit = f"{name} {int(mig.wall_strike):d} {mig.state}" if mig.wall_strike else f"{name} {mig.state}"
        if mig.challenger_strike:
            bit += f" (challenger {int(round(mig.challenger_strike))})"
        parts.append(bit)
    if not parts:
        return None
    return "; ".join(parts) + " — concentration map, OI lags; not a defend claim"


def compute_wall_expiry_pack(
    *,
    symbol: str,
    spot: float,
    step: float,
    per_strike: pd.DataFrame | None,
    call_wall: float | None,
    put_wall: float | None,
    magnet: float | None,
    near_book_expired: bool,
    active_expiry: str | None,
    oi_asof: str | None = None,
    fetched_at: Any = None,
    strike_frames: Sequence[pd.DataFrame] | None = None,
    persist: bool = True,
    now: datetime | None = None,
    in_blast_window: bool = False,
    source: str | None = None,
    market_open: bool | None = None,
    is_degraded: bool = False,
) -> dict[str, Any]:
    """Full cockpit pack: per-side migration, spark, prior carry, optional persist/seal."""
    from data.journal import wall_expiry_store as store

    now = now or datetime.now(timezone.utc)
    # Prefer the chain/OI clock for ledger stamps so the spark shows book time,
    # not the cockpit poll second (which made open-auction flaps look "live").
    book_dt = _parse_ts(oi_asof) or _parse_ts(fetched_at) or now
    if book_dt.tzinfo is None:
        book_dt = book_dt.replace(tzinfo=timezone.utc)
    ts_utc = book_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    expiry = (active_expiry or "").strip() or "unknown"
    expired = bool(near_book_expired)

    if market_open is None:
        try:
            import config as _cfg
            market_open = bool(_cfg.is_market_open())
        except Exception:
            market_open = False

    allow_persist = bool(persist) and should_persist_wall_ledger(
        symbol=symbol,
        spot=spot,
        source=source,
        market_open=bool(market_open),
        is_degraded=bool(is_degraded),
    )

    cw_snap = wall_side_snapshot(
        per_strike if per_strike is not None else pd.DataFrame(),
        "CALL", spot, step,
        wall_strike=call_wall if call_wall and float(call_wall) > 0 else None,
        near_book_expired=expired,
    )
    pw_snap = wall_side_snapshot(
        per_strike if per_strike is not None else pd.DataFrame(),
        "PUT", spot, step,
        wall_strike=put_wall if put_wall and float(put_wall) > 0 else None,
        near_book_expired=expired,
    )

    if expiry != "unknown":
        try:
            # One-shot hygiene: drop canned-demo prints already written overnight.
            store.delete_demo_spot_rows(symbol, expiry)
        except Exception:
            pass

    raw_history = store.load_expiry_history(symbol, expiry) if expiry != "unknown" else []
    history = filter_trusted_history(raw_history, symbol=symbol)
    prev_cw_dom = None
    prev_pw_dom = None
    prev_cw = None
    prev_pw = None
    if history:
        try:
            prev_cw_dom = float(history[-1]["cw_dom"]) if history[-1].get("cw_dom") is not None else None
        except (TypeError, ValueError):
            prev_cw_dom = None
        try:
            prev_pw_dom = float(history[-1]["pw_dom"]) if history[-1].get("pw_dom") is not None else None
        except (TypeError, ValueError):
            prev_pw_dom = None
        try:
            prev_cw = float(history[-1]["call_wall"] or 0) or None
        except (TypeError, ValueError):
            prev_cw = None
        try:
            prev_pw = float(history[-1]["put_wall"] or 0) or None
        except (TypeError, ValueError):
            prev_pw = None

    frames = list(strike_frames or [])
    cw_chal, cw_doi = challenger_from_strike_tape(
        frames, side="CALL", spot=spot, step=step,
        wall_strike=cw_snap.wall_strike, expiry=expiry if expiry != "unknown" else None,
    )
    pw_chal, pw_doi = challenger_from_strike_tape(
        frames, side="PUT", spot=spot, step=step,
        wall_strike=pw_snap.wall_strike, expiry=expiry if expiry != "unknown" else None,
    )

    cw_changed = bool(
        cw_snap.wall_strike and prev_cw
        and abs(float(cw_snap.wall_strike) - float(prev_cw)) >= 1e-6
    )
    pw_changed = bool(
        pw_snap.wall_strike and prev_pw
        and abs(float(pw_snap.wall_strike) - float(prev_pw)) >= 1e-6
    )
    cw_char = migration_character(
        old_strike=prev_cw, new_strike=cw_snap.wall_strike, spot=spot, side="CALL",
        in_blast_window=in_blast_window,
    ) if cw_changed else None
    pw_char = migration_character(
        old_strike=prev_pw, new_strike=pw_snap.wall_strike, spot=spot, side="PUT",
        in_blast_window=in_blast_window,
    ) if pw_changed else None

    # Tip may refresh the UI off-session from the last-good chain, but never from
    # a synthetic demo print (that invented the overnight 24600↔26000 flap).
    tip_trusted = (
        not is_fake_book_source(source)
        and not is_demo_spot(symbol, spot)
        and not bool(is_degraded)
        and float(spot or 0) > 0
    )
    if not tip_trusted:
        cw_changed = False
        pw_changed = False
        cw_char = None
        pw_char = None

    hist_for_dwell = list(history)
    if tip_trusted:
        hist_for_dwell = list(history) + [{
            "timestamp_utc": ts_utc,
            "call_wall": cw_snap.wall_strike,
            "put_wall": pw_snap.wall_strike,
            "cw_mag": cw_snap.wall_mag,
            "pw_mag": pw_snap.wall_mag,
            "cw_dom": cw_snap.dominance,
            "pw_dom": pw_snap.dominance,
            "spot": spot,
        }]

    call_mig = build_side_migration(
        side="CALL", snap=cw_snap, expiry=expiry, history=hist_for_dwell,
        wall_key="call_wall", mag_key="cw_mag", prev_dominance=prev_cw_dom,
        challenger_strike=cw_chal, challenger_doi_confirm=cw_doi,
        title_just_changed=cw_changed and tip_trusted, character=cw_char if tip_trusted else None,
        oi_asof=oi_asof, now=now,
    )
    put_mig = build_side_migration(
        side="PUT", snap=pw_snap, expiry=expiry, history=hist_for_dwell,
        wall_key="put_wall", mag_key="pw_mag", prev_dominance=prev_pw_dom,
        challenger_strike=pw_chal, challenger_doi_confirm=pw_doi,
        title_just_changed=pw_changed and tip_trusted, character=pw_char if tip_trusted else None,
        oi_asof=oi_asof, now=now,
    )

    if allow_persist and expiry != "unknown":
        try:
            store.append_snapshot(
                symbol, expiry,
                timestamp_utc=ts_utc,
                spot=spot,
                call_wall=cw_snap.wall_strike,
                put_wall=pw_snap.wall_strike,
                magnet=magnet if magnet and float(magnet) > 0 else None,
                cw_dom=cw_snap.dominance,
                pw_dom=pw_snap.dominance,
                cw_runner=cw_snap.runner_strike,
                pw_runner=pw_snap.runner_strike,
                cw_challenger=cw_chal,
                pw_challenger=pw_chal,
                cw_state=call_mig.state,
                pw_state=put_mig.state,
                cw_mag=cw_snap.wall_mag,
                pw_mag=pw_snap.wall_mag,
                payload={
                    "cw_character": cw_char,
                    "pw_character": pw_char,
                    "oi_asof": oi_asof,
                    "fetched_at": str(fetched_at) if fetched_at is not None else None,
                    "book_ts": ts_utc,
                    "source": source,
                    "market_open": bool(market_open),
                    "poll_ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
            )
            history = filter_trusted_history(
                store.load_expiry_history(symbol, expiry), symbol=symbol,
            )
            # Seal any older open expiry when the active book has rolled.
            _maybe_seal_prior_expiries(symbol, expiry, now=now)
        except Exception:
            # Ledger is decision-support; never break the cockpit paint.
            pass

    prior = None
    try:
        prior = store.latest_prior_seal(symbol, expiry) if expiry != "unknown" else None
    except Exception:
        prior = None

    spark_hist = history if history else hist_for_dwell
    clause = wall_migration_clause(call_mig, put_mig)
    ex_call = prev_cw if cw_changed else None
    ex_put = prev_pw if pw_changed else None
    call_dict = call_mig.as_dict()
    put_dict = put_mig.as_dict()
    if cw_changed:
        call_dict["migrated_at"] = ts_utc
        call_dict["from_strike"] = prev_cw
    if pw_changed:
        put_dict["migrated_at"] = ts_utc
        put_dict["from_strike"] = prev_pw

    return {
        "active_expiry": expiry if expiry != "unknown" else None,
        "call": call_dict,
        "put": put_dict,
        "clause": clause,
        "spark": {
            "call": spark_from_history(spark_hist, wall_key="call_wall", state_key="cw_state"),
            "put": spark_from_history(spark_hist, wall_key="put_wall", state_key="pw_state"),
        },
        "migrations": {
            "call": migration_events_from_history(spark_hist, wall_key="call_wall", side="CALL"),
            "put": migration_events_from_history(spark_hist, wall_key="put_wall", side="PUT"),
        },
        "ex_wall": {"call": ex_call, "put": ex_put},
        "prior_carry": prior,
        "oi_asof": oi_asof,
        "dealer_sign_model": SIGN_MODEL,
        "ledger_persisted": bool(allow_persist),
        "ledger_trust": {
            "market_open": bool(market_open),
            "demo_spot": is_demo_spot(symbol, spot),
            "fake_source": is_fake_book_source(source),
            "tip_trusted": bool(tip_trusted),
        },
    }


def _maybe_seal_prior_expiries(symbol: str, active_expiry: str, *, now: datetime) -> None:
    """Seal the most recent unsealed ledger expiry that is strictly before active."""
    from data.journal import wall_expiry_store as store

    ensure = getattr(store, "ensure_schema", None)
    if ensure:
        ensure()
    # Discover distinct expiries in snapshots older than active.
    with store._conn() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT expiry FROM wall_expiry_snapshots
            WHERE symbol=? AND expiry < ?
            ORDER BY expiry DESC
            LIMIT 3
            """,
            (symbol.upper(), str(active_expiry)),
        ).fetchall()
    for row in rows:
        exp = str(row[0])
        if store.get_seal(symbol, exp):
            continue
        hist = store.load_expiry_history(symbol, exp)
        if not hist:
            continue
        last = hist[-1]
        payload = seal_summary_payload(
            symbol=symbol,
            expiry=exp,
            history=hist,
            final_call_wall=_f_or_none(last.get("call_wall")),
            final_put_wall=_f_or_none(last.get("put_wall")),
            final_magnet=_f_or_none(last.get("magnet")),
            last_call_state=last.get("cw_state"),
            last_put_state=last.get("pw_state"),
            settled_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        store.seal_expiry(symbol, exp, payload)


def _f_or_none(val: Any) -> float | None:
    try:
        if val is None or val == "":
            return None
        f = float(val)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None

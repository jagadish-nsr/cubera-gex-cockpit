"""Slice C — point-in-time final-window study and morning-compression health check.

Reuses ``app.expiry_anchors`` and ``app.expiry_regime`` directly so the replay
executes the same calculations as the live expiry desk. Pre-registered labels
only — never tune thresholds on the Dec26+ holdout. Decision-support only.
"""
from __future__ import annotations

import csv
import datetime as dt
import glob
import os
import random
import statistics
from pathlib import Path

import config
from app.expiry_anchors import (
    afternoon_box,
    concentration_distances,
    futures_five_min,
    leg_price,
    synthetic_pack,
    two_sided_decay,
)
from app.expiry_regime import era_order, expiry_era

# Pre-registered study constants (not fitted on Dec26+ holdout).
MIN_ERA_N = 10
BOX_MAX_PCT = 0.40          # afternoon box <= 0.40% of synthetic (~100 pts on 25k Nifty)
NEAR_STRIKE_STEPS = 1.0     # synthetic within 1 strike step of max OI / gamma wall
COVER_THRESHOLD = -0.05     # 5% OI drop over the short lookback
COVER_LOOKBACK_MIN = 10
RVOL_MIN = 1.0
HORIZON_MIN = 15            # forward premium evaluation horizon (minutes)
FLAT_BY_MIN = 15 * 60 + 25  # 15:25 IST hard flat-by
FALLBACK_HALF_SPREAD = 0.01 # 1% fallback if bid/ask absent (logged)

ROOT = Path(__file__).resolve().parents[1]


def _num(val) -> float | None:
    if val is None or val == "":
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return None if out != out else out


def _hhmm_to_min(hhmm: str) -> int | None:
    try:
        parts = str(hhmm).strip().split(":")
        return int(parts[0]) * 60 + int(parts[1])
    except (TypeError, ValueError, IndexError):
        return None


def _parse_ts(day: str, hhmm: str) -> dt.datetime | None:
    try:
        parts = str(hhmm).strip().split(":")
        h, m = int(parts[0]), int(parts[1])
        s = int(float(parts[2])) if len(parts) > 2 else 0
        y, mo, d = [int(x) for x in str(day)[:10].split("-")]
        return dt.datetime(y, mo, d, h, m, s)
    except (TypeError, ValueError, IndexError):
        return None


def _is_expiry_day_for_symbol(symbol: str, day: str) -> bool:
    """Exact symbol lookup (never substring-match NIFTY in BANKNIFTY)."""
    cfg = config.get_index(symbol)
    try:
        d = dt.date.fromisoformat(day)
    except ValueError:
        return False
    wd = 3 if cfg.symbol == "SENSEX" else 1  # Sensex Thu (3); Nifty & BankNifty Tue (1)
    if d.weekday() != wd:
        return False
    if not cfg.has_weekly:
        return (d + dt.timedelta(days=7)).month != d.month
    return True


def morning_compression_health_check(
    symbol: str = "NIFTY",
    timeseries_root: Path | None = None,
    cut_hhmm: str = "13:45",
) -> dict:
    """Re-run morning-range vs afternoon-range on 5-min timeseries, split by era.

    Point-in-time: morning_range uses only bars <= cut_hhmm; aft_range uses bars
    >= cut_hhmm up to blast_close_min (15:30 in Dec26+, 15:40 earlier).
    """
    base = timeseries_root or (ROOT / "data" / "journal" / "timeseries")
    files = sorted(glob.glob(str(base / symbol / "*.csv")))
    cut_min = _hhmm_to_min(cut_hhmm) or (13 * 60 + 45)
    rows = []
    for path in files:
        day = os.path.basename(path)[:-4]
        if not _is_expiry_day_for_symbol(symbol, day):
            continue
        era = expiry_era(day)
        close_cap = (
            config.EXPIRING_INDEX_CEASE_MIN if era == "Dec26+" else config.FNO_CLOSE_MIN
        )
        pre_spots: list[float] = []
        post_spots: list[float] = []
        with open(path, newline="", encoding="utf-8") as fh:
            for rec in csv.DictReader(fh):
                m = _hhmm_to_min(rec.get("time_ist") or "")
                sp = _num(rec.get("spot"))
                if m is None or sp is None or sp <= 0:
                    continue
                if 9 * 60 + 15 <= m <= cut_min:
                    pre_spots.append(sp)
                if cut_min <= m <= close_cap:
                    post_spots.append(sp)
        if len(pre_spots) < 6 or len(post_spots) < 3:
            continue
        s_open = pre_spots[0]
        s_cut = post_spots[0]
        morn_rng = 100.0 * (max(pre_spots) - min(pre_spots)) / s_open
        aft_rng = 100.0 * (max(post_spots) - min(post_spots)) / s_cut
        aft_move = 100.0 * abs(post_spots[-1] - s_cut) / s_cut
        rows.append({
            "day": day,
            "era": era,
            "morning_range_pct": round(morn_rng, 4),
            "aft_range_pct": round(aft_rng, 4),
            "aft_move_pct": round(aft_move, 4),
            "expansion": round(aft_rng / max(morn_rng, 1e-6), 4),
            "tight_lt_1pct": morn_rng < 1.0,
        })

    by_era: dict[str, dict] = {}
    for era in era_order({r["era"] for r in rows}):
        sub = [r for r in rows if r["era"] == era]
        tight = [r for r in sub if r["tight_lt_1pct"]]
        wide = [r for r in sub if not r["tight_lt_1pct"]]
        by_era[era] = {
            "n": len(sub),
            "insufficient_n": len(sub) < MIN_ERA_N,
            "days": [r["day"] for r in sub],
            "median_morning_pct": round(statistics.median(r["morning_range_pct"] for r in sub), 3),
            "median_aft_pct": round(statistics.median(r["aft_range_pct"] for r in sub), 3),
            "median_expansion": round(statistics.median(r["expansion"] for r in sub), 3),
            "tight_n": len(tight),
            "tight_med_aft_pct": round(statistics.median(r["aft_range_pct"] for r in tight), 3) if tight else None,
            "wide_n": len(wide),
            "wide_med_aft_pct": round(statistics.median(r["aft_range_pct"] for r in wide), 3) if wide else None,
        }
    return {"symbol": symbol, "cut": cut_hhmm, "rows": rows, "by_era": by_era}


def _entry_exit_cost(row: dict | None, side: str, is_entry: bool) -> tuple[float | None, str]:
    """Half-spread execution price: ask on entry, bid on exit; fallback if missing."""
    if not row:
        return None, "missing"
    bid = _num(row.get(f"{side}_bid"))
    ask = _num(row.get(f"{side}_ask"))
    if bid is not None and ask is not None and ask >= bid and ask > 0:
        px = ask if is_entry else bid
        return (px if px > 0 else None), "bid_ask"
    ltp = _num(row.get(f"{side}_ltp"))
    if ltp is not None and ltp > 0:
        mult = (1.0 + FALLBACK_HALF_SPREAD) if is_entry else (1.0 - FALLBACK_HALF_SPREAD)
        return round(ltp * mult, 4), "ltp_fallback"
    return None, "missing"


def _load_blast_minutes(path: Path) -> list[tuple[str, float, list[dict]]]:
    """Group 1-min gamma_blast CSV rows by time_ist, sorted chronologically."""
    grouped: dict[str, list[dict]] = {}
    spots: dict[str, float] = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for rec in csv.DictReader(fh):
            t = (rec.get("time_ist") or "").strip()[:5]
            if not t:
                continue
            sp = _num(rec.get("spot"))
            if sp is not None and sp > 0 and t not in spots:
                spots[t] = sp
            grouped.setdefault(t, []).append(rec)
    out = []
    for t in sorted(grouped.keys()):
        if t in spots:
            out.append((t, spots[t], grouped[t]))
    return out


def _load_futures_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _oi_cover(
    history_by_min: dict[int, list[dict]],
    cur_min: int,
    strike: float | None,
    side: str,
) -> float | None:
    """Short-window OI fractional change at ``strike`` using only <= cur_min."""
    if strike is None:
        return None
    target_min = cur_min - COVER_LOOKBACK_MIN
    past_mins = [m for m in history_by_min.keys() if m <= target_min]
    if not past_mins:
        return None
    ref_min = max(past_mins)
    cur_rows = history_by_min.get(cur_min, [])
    ref_rows = history_by_min.get(ref_min, [])

    def _oi_at(rows):
        for r in rows:
            k = _num(r.get("strike"))
            if k is not None and abs(k - strike) < 1e-6:
                return _num(r.get(f"{side}_oi"))
        return None

    cur_oi = _oi_at(cur_rows)
    ref_oi = _oi_at(ref_rows)
    if cur_oi is None or ref_oi is None or ref_oi <= 0:
        return None
    return round((cur_oi - ref_oi) / ref_oi, 4)


def replay_day_pit(
    symbol: str,
    day: str,
    minutes: list[tuple[str, float, list[dict]]],
    futures_rows: list[dict],
    horizon_min: int = HORIZON_MIN,
) -> list[dict]:
    """Point-in-time replay of the four final-window conditions for one expiry day.

    Every feature at minute ``t`` uses strictly data with timestamp <= ``t``.
    Forward premium return uses half-spread entry at ``t`` and exit at ``t + horizon_min``
    (capped at 15:25 IST) on the rising leg at synthetic ATM.
    """
    cfg = config.get_index(symbol)
    step = float(cfg.strike_step)
    era = expiry_era(day)
    close_cap = (
        config.EXPIRING_INDEX_CEASE_MIN if era == "Dec26+" else config.FNO_CLOSE_MIN
    )

    synth_samples: list[dict] = []
    history_by_min: dict[int, list[dict]] = {}
    minute_index: dict[int, tuple[str, float, list[dict]]] = {}
    for t_str, spot, rows in minutes:
        m = _hhmm_to_min(t_str)
        if m is not None and m <= close_cap:
            minute_index[m] = (t_str, spot, rows)

    ordered_mins = sorted(minute_index.keys())
    frozen_atm: float | None = None
    prev_cp_sign: int | None = None
    prev_fwd: float | None = None
    records: list[dict] = []

    for m in ordered_mins:
        t_str, spot, rows = minute_index[m]
        ts = _parse_ts(day, t_str)
        if ts is None:
            continue
        history_by_min[m] = rows

        spack = synthetic_pack(rows, spot)
        fwd = spack.get("forward")
        if fwd is not None:
            synth_samples.append({"ts": ts, "fwd": fwd})

        box = afternoon_box(synth_samples, ts)
        dists = concentration_distances(fwd, None, rows)
        fut = futures_five_min(futures_rows, day, ts, box)

        # Condition 1: tight afternoon box (complete >= 90 min span & width <= BOX_MAX_PCT of synth)
        box_pts = box.get("pts")
        c1_tight = bool(
            box_pts is not None
            and fwd is not None
            and fwd > 0
            and (100.0 * box_pts / fwd) <= BOX_MAX_PCT
        )

        # Condition 2: synthetic near max call OI or max put OI strike
        d_call = dists.get("synth_minus_max_call_oi")
        d_put = dists.get("synth_minus_max_put_oi")
        near_call = d_call is not None and abs(d_call) <= NEAR_STRIKE_STEPS * step
        near_put = d_put is not None and abs(d_put) <= NEAR_STRIKE_STEPS * step
        c2_near_oi = bool(near_call or near_put)

        # Condition 3: synthetic break + single-sided OI cover (not two-sided decay)
        atm_k = spack.get("atm")
        call_cov = _oi_cover(history_by_min, m, atm_k, "call")
        put_cov = _oi_cover(history_by_min, m, atm_k, "put")
        two_sided = two_sided_decay(call_cov, put_cov)
        break_side: str | None = None
        if fwd is not None and prev_fwd is not None:
            if box.get("high") is not None and fwd > box["high"]:
                break_side = "call"
            elif box.get("low") is not None and fwd < box["low"]:
                break_side = "put"
            elif fwd > prev_fwd:
                break_side = "call"
            elif fwd < prev_fwd:
                break_side = "put"
        if break_side == "call":
            c3_break_cover = bool(
                call_cov is not None and call_cov <= COVER_THRESHOLD and not two_sided
            )
        elif break_side == "put":
            c3_break_cover = bool(
                put_cov is not None and put_cov <= COVER_THRESHOLD and not two_sided
            )
        else:
            c3_break_cover = False

        # Condition 4: futures 5-min close beyond afternoon box (+ RVOL >= RVOL_MIN if available)
        vs_box = fut.get("vs_box")
        rvol = fut.get("rvol")
        rvol_ok = True if rvol is None else (rvol >= RVOL_MIN)
        c4_fut_close = bool(vs_box in ("above", "below") and rvol_ok)

        all_four = bool(c1_tight and c2_near_oi and c3_break_cover and c4_fut_close)

        # Control (b): persistence cross on 13:45 frozen ATM
        if frozen_atm is None and m >= 13 * 60 + 45:
            frozen_atm = round(spot / step) * step
        cross_fired = False
        if frozen_atm is not None:
            f_row = next(
                (r for r in rows if _num(r.get("strike")) is not None and abs(_num(r.get("strike")) - frozen_atm) < 1e-6),
                None,
            )
            c_px, _ = leg_price(f_row, "call")
            p_px, _ = leg_price(f_row, "put")
            if c_px is not None and p_px is not None:
                sign = 1 if c_px >= p_px else -1
                if prev_cp_sign is not None and sign != prev_cp_sign:
                    cross_fired = True
                prev_cp_sign = sign

        # Forward return after half-spread costs (computed strictly for evaluation, never fed back)
        eval_side = "call" if (vs_box == "above" or break_side == "call") else "put"
        fwd_ret_pct: float | None = None
        cost_src = "missing"
        exit_min = min(m + horizon_min, FLAT_BY_MIN, close_cap)
        if atm_k is not None and exit_min > m:
            exit_candidates = [em for em in ordered_mins if em >= exit_min]
            if exit_candidates:
                em = exit_candidates[0]
                entry_row = next(
                    (r for r in rows if _num(r.get("strike")) is not None and abs(_num(r.get("strike")) - atm_k) < 1e-6),
                    None,
                )
                exit_row = next(
                    (r for r in minute_index[em][2] if _num(r.get("strike")) is not None and abs(_num(r.get("strike")) - atm_k) < 1e-6),
                    None,
                )
                entry_px, cost_src = _entry_exit_cost(entry_row, eval_side, is_entry=True)
                exit_px, _ = _entry_exit_cost(exit_row, eval_side, is_entry=False)
                if entry_px is not None and exit_px is not None and entry_px > 0:
                    fwd_ret_pct = round(100.0 * (exit_px - entry_px) / entry_px, 2)

        records.append({
            "day": day,
            "era": era,
            "time_ist": t_str,
            "minute": m,
            "spot": spot,
            "synthetic": fwd,
            "atm": atm_k,
            "box_pts": box_pts,
            "c1_tight": c1_tight,
            "c2_near_oi": c2_near_oi,
            "c3_break_cover": c3_break_cover,
            "c4_fut_close": c4_fut_close,
            "all_four": all_four,
            "two_sided_decay": two_sided,
            "cross_fired": cross_fired,
            "eval_side": eval_side,
            "fwd_ret_pct": fwd_ret_pct,
            "cost_src": cost_src,
        })
        prev_fwd = fwd

    return records


def summarize_replay(records: list[dict], seed: int = 42) -> dict:
    """Summarize four-condition performance vs controls, split by era."""
    rng = random.Random(seed)
    by_era: dict[str, dict] = {}
    for era in era_order({r["era"] for r in records}):
        sub = [r for r in records if r["era"] == era and r["fwd_ret_pct"] is not None]
        days = sorted({r["day"] for r in sub})

        def _stats(rows):
            if not rows:
                return {"n": 0, "mean_ret_pct": None, "median_ret_pct": None, "win_rate": None}
            rets = [r["fwd_ret_pct"] for r in rows]
            return {
                "n": len(rets),
                "mean_ret_pct": round(statistics.mean(rets), 2),
                "median_ret_pct": round(statistics.median(rets), 2),
                "win_rate": round(100.0 * sum(1 for x in rets if x > 0) / len(rets), 1),
            }

        all4 = [r for r in sub if r["all_four"]]
        # Clock-matched random control: sample same count as all4 (or up to 20) from sub
        k_rand = min(len(sub), max(len(all4), min(20, len(sub))))
        rand_sample = rng.sample(sub, k_rand) if k_rand > 0 else []

        # Shuffle sanity check: permute all_four flags across sub
        flags = [r["all_four"] for r in sub]
        rng.shuffle(flags)
        shuffled = [r for r, f in zip(sub, flags) if f]

        by_era[era] = {
            "days_n": len(days),
            "days": days,
            "insufficient_n": len(days) < MIN_ERA_N,
            "all_four": _stats(all4),
            "c1_tight": _stats([r for r in sub if r["c1_tight"]]),
            "c2_near_oi": _stats([r for r in sub if r["c2_near_oi"]]),
            "c3_break_cover": _stats([r for r in sub if r["c3_break_cover"]]),
            "c4_fut_close": _stats([r for r in sub if r["c4_fut_close"]]),
            "persistence_cross": _stats([r for r in sub if r["cross_fired"]]),
            "random_control": _stats(rand_sample),
            "shuffled_all_four": _stats(shuffled),
            "two_sided_decay_n": sum(1 for r in sub if r["two_sided_decay"] is True),
        }
    return {"by_era": by_era}


def run_symbol_replay(
    symbol: str = "NIFTY",
    blast_root: Path | None = None,
    futures_root: Path | None = None,
) -> dict:
    """Load all captured expiry days for ``symbol`` and run the PIT replay."""
    b_root = blast_root or (ROOT / "data" / "journal" / "gamma_blast")
    f_root = futures_root or (ROOT / "data" / "journal" / "futures_intraday")
    files = sorted(glob.glob(str(b_root / symbol / "*.csv")))
    all_records: list[dict] = []
    for path_str in files:
        path = Path(path_str)
        day = path.stem
        minutes = _load_blast_minutes(path)
        fut_rows = _load_futures_rows(f_root / symbol / f"{day}.csv")
        all_records.extend(replay_day_pit(symbol, day, minutes, fut_rows))
    return {"symbol": symbol, "records": all_records, **summarize_replay(all_records)}

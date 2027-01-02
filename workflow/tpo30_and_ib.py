"""Point-in-time 30-min TPO brackets, IB15/IB60, Tails, Poor Extremes & 6 Day Types.

Complements ``app/market_profile.py`` (1-min spot stickiness/shape) with traditional
30-minute Market Profile brackets on **Futures** bars:
  * Final period (15:00-15:30 IST) single prints are EXCLUDED from rejection Tails.
  * Poor Highs / Poor Lows are targets/magnets only, never entry triggers.
  * All computations are strictly point-in-time (caller passes bars <= clock t).

Sources: @Skydweller.trades BcptQSTsofg, xA7lpZDprQs, 2xHSakFev-M (+ PDF 10).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Sequence, Tuple

from .models import Candle, ProfileLevels
from .notifications import to_ist_naive


@dataclass(frozen=True)
class TPO30Summary:
    period_count: int
    poc: Optional[float]
    vah: Optional[float]
    val: Optional[float]
    ib15_high: Optional[float]
    ib15_low: Optional[float]
    ib60_high: Optional[float]
    ib60_low: Optional[float]
    has_tail_high: bool
    has_tail_low: bool
    poor_highs: List[float] = field(default_factory=list)
    poor_lows: List[float] = field(default_factory=list)
    single_print_zones: List[Tuple[float, float]] = field(default_factory=list)
    day_type: Optional[str] = None
    two_period_accept_above: bool = False
    two_period_accept_below: bool = False


def _period_index_ist(ts: datetime) -> int:
    """30-min TPO bracket index starting at 09:15 IST (0=09:15-09:45, ..., 12=15:15-15:30)."""
    ist = to_ist_naive(ts)
    mins = (ist.hour * 60 + ist.minute) - (9 * 60 + 15)
    if mins < 0:
        return -1
    return mins // 30


def _is_final_period_ist(ts: datetime) -> bool:
    """True for 30m brackets covering the final 14:45-15:30 IST cash close window."""
    ist = to_ist_naive(ts)
    return (ist.hour, ist.minute) >= (14, 45)


def _expected_closed_5m_bars(pidx: int) -> int:
    """Closed 5m bars in a TPO bracket. Period 12 is the 15-minute cash close (15:15-15:30)."""
    return 3 if int(pidx) >= 12 else 6


def bucket_to_30m_bars(bars: Sequence[Candle]) -> List[Candle]:
    """Aggregate closed intraday Futures bars into chronological 30-min TPO brackets (09:15-15:30).

    A trailing bracket is unfinished until it has its full closed 5m count
    (6 bars for 30-minute periods, 3 bars for the 15:15-15:30 cash-close bracket).
    A later bracket starting also closes the previous period.
    """
    buckets: dict[int, List[Candle]] = {}
    for b in bars:
        if not b.is_closed:
            continue
        pidx = _period_index_ist(b.timestamp)
        if pidx < 0 or pidx > 12:
            continue
        buckets.setdefault(pidx, []).append(b)

    out: List[Candle] = []
    if not buckets:
        return out
    max_pidx = max(buckets)
    for pidx in sorted(buckets):
        grp = sorted(buckets[pidx], key=lambda c: c.timestamp)
        is_complete = (pidx < max_pidx) or (len(grp) >= _expected_closed_5m_bars(pidx))
        out.append(
            Candle(
                timestamp=grp[0].timestamp,  # Stamp with bracket START
                open=grp[0].open,
                high=max(c.high for c in grp),
                low=min(c.low for c in grp),
                close=grp[-1].close,
                volume=sum(c.volume for c in grp),
                is_closed=is_complete,
            )
        )
    return out


def compute_ib_levels(bars_5m_or_1m: Sequence[Candle]) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    """Return ``(ib15_high, ib15_low, ib60_high, ib60_low)`` strictly from session start."""
    ib15: List[Candle] = []
    ib60: List[Candle] = []
    for b in bars_5m_or_1m:
        if not b.is_closed:
            continue
        ist = to_ist_naive(b.timestamp)
        m = ist.hour * 60 + ist.minute
        if 9 * 60 + 15 <= m < 9 * 60 + 30:
            ib15.append(b)
        if 9 * 60 + 15 <= m < 10 * 60 + 15:
            ib60.append(b)

    ib15_h = max((c.high for c in ib15), default=None)
    ib15_l = min((c.low for c in ib15), default=None)
    ib60_h = max((c.high for c in ib60), default=None)
    ib60_l = min((c.low for c in ib60), default=None)
    return ib15_h, ib15_l, ib60_h, ib60_l


def classify_customer_archetype(
    *,
    tpo_count_at_level: float,
    tpo_peak: float,
    vp_at_level: float,
    vp_peak: float,
) -> str:
    """Classify a price level using TPO (time) x Volume Profile (money)."""
    if tpo_peak <= 0 or vp_peak <= 0:
        return "REGULARS"
    hi_tpo = (tpo_count_at_level / tpo_peak) >= 0.55
    hi_vp = (vp_at_level / vp_peak) >= 0.55
    if hi_tpo and hi_vp:
        return "REGULARS"
    if not hi_tpo and not hi_vp:
        return "RUSH"
    if hi_tpo and not hi_vp:
        return "CAMPER"
    return "BIG_SPENDER"


def analyze_tpo_30m(
    bars: Sequence[Candle],
    *,
    bin_pts: float = 5.0,
    expected_daily_move: Optional[float] = None,
    prior_vah: Optional[float] = None,
    prior_val: Optional[float] = None,
) -> TPO30Summary:
    """Compute 30-min TPO structure, tails (excl. 15:00-15:30), poor extremes & day type."""
    bp = max(0.5, float(bin_pts))
    ib15_h, ib15_l, ib60_h, ib60_l = compute_ib_levels(bars)
    # Exclude unfinished trailing stubs from POC/VA/tails/day-type.
    # The 15:15-15:30 cash-close bracket completes at 3 closed 5m bars.
    tpo_bars = [b for b in bucket_to_30m_bars(bars) if b.is_closed]
    if not tpo_bars:
        return TPO30Summary(0, None, None, None, ib15_h, ib15_l, ib60_h, ib60_l, False, False)

    # Track per-bin bracket count, excluding 15:00-15:30 from tail eligibility
    counts: dict[int, int] = {}
    counts_excl_final: dict[int, int] = {}
    for b in tpo_bars:
        lo_i = int(math.floor(b.low / bp))
        hi_i = int(math.floor(b.high / bp))
        is_final = _is_final_period_ist(b.timestamp)
        for bi in range(lo_i, hi_i + 1):
            counts[bi] = counts.get(bi, 0) + 1
            if not is_final:
                counts_excl_final[bi] = counts_excl_final.get(bi, 0) + 1

    all_bins = sorted(counts)
    if not all_bins:
        return TPO30Summary(len(tpo_bars), None, None, None, ib15_h, ib15_l, ib60_h, ib60_l, False, False)

    # POC = highest TPO count (tie-break closest to midpoint)
    mid_bin = 0.5 * (all_bins[0] + all_bins[-1])
    poc_bin = max(all_bins, key=lambda bi: (counts[bi], -abs(bi - mid_bin)))
    poc = round((poc_bin + 0.5) * bp, 2)

    # 70% Value Area expansion
    total = sum(counts.values())
    li = ri = all_bins.index(poc_bin)
    acc = counts[poc_bin]
    while acc < 0.70 * total and (li > 0 or ri < len(all_bins) - 1):
        up = counts[all_bins[ri + 1]] if ri < len(all_bins) - 1 else -1
        dn = counts[all_bins[li - 1]] if li > 0 else -1
        if up >= dn:
            ri += 1
            acc += max(0, up)
        else:
            li -= 1
            acc += max(0, dn)
    val = round(all_bins[li] * bp, 2)
    vah = round((all_bins[ri] + 1) * bp, 2)

    # Rejection Tails (>=2 consecutive single-print TPOs at extreme, EXCLUDING 15:00-15:30)
    tail_hi_cnt = 0
    for bi in reversed(sorted(counts_excl_final)):
        if counts_excl_final[bi] == 1:
            tail_hi_cnt += 1
        else:
            break
    tail_lo_cnt = 0
    for bi in sorted(counts_excl_final):
        if counts_excl_final[bi] == 1:
            tail_lo_cnt += 1
        else:
            break
    has_tail_high = tail_hi_cnt >= 2
    has_tail_low = tail_lo_cnt >= 2

    # Poor Highs / Poor Lows (2+ brackets at extreme with no tail)
    poor_highs: List[float] = []
    poor_lows: List[float] = []
    top_bin = all_bins[-1]
    bot_bin = all_bins[0]
    if counts.get(top_bin, 0) >= 2 and not has_tail_high:
        poor_highs.append(round((top_bin + 1) * bp, 2))
    if counts.get(bot_bin, 0) >= 2 and not has_tail_low:
        poor_lows.append(round(bot_bin * bp, 2))

    # Mid-profile single-print zones (bridge candidates for Double Distribution)
    single_print_zones: List[Tuple[float, float]] = []
    run_start: Optional[int] = None
    run_prev: Optional[int] = None
    for bi in all_bins[1:-1]:
        if counts[bi] == 1:
            if run_start is None:
                run_start = bi
            run_prev = bi
        else:
            if run_start is not None and run_prev is not None and (run_prev - run_start + 1) >= 2:
                single_print_zones.append((round(run_start * bp, 2), round((run_prev + 1) * bp, 2)))
            run_start = run_prev = None
    if run_start is not None and run_prev is not None and (run_prev - run_start + 1) >= 2:
        single_print_zones.append((round(run_start * bp, 2), round((run_prev + 1) * bp, 2)))

    # 2-period (1-hour) acceptance outside prior Value Area
    accept_above = False
    accept_below = False
    if len(tpo_bars) >= 2:
        if prior_vah is not None:
            accept_above = tpo_bars[-1].close > prior_vah and tpo_bars[-2].close > prior_vah
        if prior_val is not None:
            accept_below = tpo_bars[-1].close < prior_val and tpo_bars[-2].close < prior_val

    day_type = classify_day_type(
        tpo_bars=tpo_bars,
        ib60_high=ib60_h,
        ib60_low=ib60_l,
        expected_daily_move=expected_daily_move,
        single_print_zones=single_print_zones,
        has_tail_high=has_tail_high,
        has_tail_low=has_tail_low,
    )

    return TPO30Summary(
        period_count=len(tpo_bars),
        poc=poc,
        vah=vah,
        val=val,
        ib15_high=ib15_h,
        ib15_low=ib15_l,
        ib60_high=ib60_h,
        ib60_low=ib60_l,
        has_tail_high=has_tail_high,
        has_tail_low=has_tail_low,
        poor_highs=poor_highs,
        poor_lows=poor_lows,
        single_print_zones=single_print_zones,
        day_type=day_type,
        two_period_accept_above=accept_above,
        two_period_accept_below=accept_below,
    )


def classify_day_type(
    *,
    tpo_bars: Sequence[Candle],
    ib60_high: Optional[float],
    ib60_low: Optional[float],
    expected_daily_move: Optional[float],
    single_print_zones: Sequence[Tuple[float, float]],
    has_tail_high: bool,
    has_tail_low: bool,
) -> Optional[str]:
    """Classify the 6 Auction Day Types (with NEUTRAL_CENTER vs NEUTRAL_EXTREME)."""
    if ib60_high is None or ib60_low is None or not tpo_bars:
        return None
    ib_width = max(0.0, ib60_high - ib60_low)
    ses_high = max(b.high for b in tpo_bars)
    ses_low = min(b.low for b in tpo_bars)
    ses_span = max(0.01, ses_high - ses_low)
    ext_up = ses_high > ib60_high
    ext_dn = ses_low < ib60_low

    ib_ratio = (ib_width / expected_daily_move) if (expected_daily_move and expected_daily_move > 0) else 0.50

    if ext_up and ext_dn:
        close_pos = (tpo_bars[-1].close - ses_low) / ses_span
        if close_pos >= 0.80 or close_pos <= 0.20:
            return "NEUTRAL_EXTREME"
        return "NEUTRAL_CENTER"

    if not ext_up and not ext_dn:
        if ib_ratio <= 0.30:
            return "NON_TREND"
        return "NORMAL"

    # One-sided extension: check Trend (one-time framing across >= 3 subsequent bars) vs Double-Dist vs Normal Variation
    if single_print_zones and len(tpo_bars) >= 4:
        return "DOUBLE_DISTRIBUTION"

    if len(tpo_bars) >= 4:
        post_ib = [
            b for b in tpo_bars
            if (to_ist_naive(b.timestamp).hour, to_ist_naive(b.timestamp).minute) >= (10, 15)
        ]
        if len(post_ib) >= 2:
            if ext_up and all(post_ib[i].low >= post_ib[i - 1].low for i in range(1, len(post_ib))) and ib_ratio < 0.45:
                return "TREND"
            if ext_dn and all(post_ib[i].high <= post_ib[i - 1].high for i in range(1, len(post_ib))) and ib_ratio < 0.45:
                return "TREND"

    return "NORMAL_VARIATION"


def merge_tpo_into_profile(profile: ProfileLevels, summary: TPO30Summary) -> ProfileLevels:
    """Return a copy of ``ProfileLevels`` enriched with 30-min TPO & IB fields."""
    return ProfileLevels(
        pd_vah=profile.pd_vah,
        pd_poc=profile.pd_poc,
        pd_val=profile.pd_val,
        tpo_poc=summary.poc if summary.poc is not None else profile.tpo_poc,
        vpoc=profile.vpoc,
        dev_vah=summary.vah if summary.vah is not None else profile.dev_vah,
        dev_val=summary.val if summary.val is not None else profile.dev_val,
        overnight_high=profile.overnight_high,
        overnight_low=profile.overnight_low,
        overnight_gap_pct=profile.overnight_gap_pct,
        overnight_heavy_volume=profile.overnight_heavy_volume,
        naked_pocs=list(profile.naked_pocs),
        single_print_zones=list(summary.single_print_zones) or list(profile.single_print_zones),
        poor_highs=list(summary.poor_highs) or list(profile.poor_highs),
        poor_lows=list(summary.poor_lows) or list(profile.poor_lows),
        equal_highs=list(profile.equal_highs),
        equal_lows=list(profile.equal_lows),
        lvn_levels=list(profile.lvn_levels),
        has_tail_high=summary.has_tail_high,
        has_tail_low=summary.has_tail_low,
        day_type=summary.day_type or profile.day_type,
        ib15_high=summary.ib15_high if summary.ib15_high is not None else profile.ib15_high,
        ib15_low=summary.ib15_low if summary.ib15_low is not None else profile.ib15_low,
        ib60_high=summary.ib60_high if summary.ib60_high is not None else profile.ib60_high,
        ib60_low=summary.ib60_low if summary.ib60_low is not None else profile.ib60_low,
        archetype_poc=profile.archetype_poc,
        session_mode=profile.session_mode,
        two_period_accept_above=summary.two_period_accept_above,
        two_period_accept_below=summary.two_period_accept_below,
    )

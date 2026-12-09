"""MTF wick-only strike rejection → cash-index S/R levels.

Rules (locked):
  - Tape is cash index OHLC (never *-FUT).
  - Reject = wick only, body fully on originating side.
  - Two parallel paths, never mixed in one chain:
      * 15m: wick on 15m, confirmed by a same-side 5m wick in the window.
      * 45m: standalone wick on the aggregated 45m bar (no 15m confirm).
    A level needs two rejects on the **same** timeframe (two 15m or two 45m).
  - De-dupe at recommendation level: one (strike, kind) per session. If both
    paths promote, keep the 15m level and drop the 45m as redundant.
  - Adjacent bars are fine (MIN_INTERVENING_15M = 0). The opposite-1-strike void
    between rejects is what keeps a chain honest (scanned on 5m path).
  - Tiers: PROMOTE (2), GOLD (3+), GOLD+ (2nd/3rd after ≥2-strike pullback).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any, Iterable, Sequence

import config

IST = timezone(timedelta(hours=5, minutes=30))
MIN_INTERVENING_15M = 0  # relaxed 2026-12-06: adjacent 15m rejects count (1→2→3 may be back-to-back)
PULLBACK_STEPS_GOLD_PLUS = 2.0
EMA_BAND_FRAC = 0.25  # soft confluence (logged; not a hard gate on every leg)


@dataclass(frozen=True)
class OhlcBar:
    start_ts: datetime
    open: float
    high: float
    low: float
    close: float


@dataclass
class CountedReject:
    ts: datetime
    kind: str  # "upper" | "lower"
    trend: str  # "UP" | "DOWN"
    confirm_5m_ts: datetime  # 5m confirm for 15m rejects; self (45m bar) when HTF standalone
    ohlc: tuple[float, float, float, float]
    ema9_15: float | None = None
    ema21_15: float | None = None
    timeframe: str = "15m"  # "15m" | "45m"


@dataclass
class StrikeSrLevel:
    symbol: str
    strike: float
    kind: str
    side: str  # "R" | "S" at promote time vs spot
    tier: str  # PROMOTE | GOLD | GOLD+
    reject_count: int
    rejects: list[CountedReject]
    max_pullback_steps: float = 0.0
    session_date: str = ""
    status: str = "active"
    notes: list[str] = field(default_factory=list)

    def to_dict(self, spot: float | None = None) -> dict[str, Any]:
        side = self.side
        dist = None
        if spot is not None and spot > 0:
            side = "R" if self.strike >= spot else "S"
            dist = round(self.strike - spot, 1)
        return {
            "symbol": self.symbol,
            "strike": float(self.strike),
            "kind": self.kind,
            "side": side,
            "tier": self.tier,
            "reject_count": int(self.reject_count),
            "reject_times": [r.ts.strftime("%H:%M") for r in self.rejects],
            "reject_ts": [r.ts.isoformat() for r in self.rejects],
            "reject_tfs": [r.timeframe for r in self.rejects],
            "max_pullback_steps": round(float(self.max_pullback_steps), 2),
            "session_date": self.session_date,
            "status": self.status,
            "distance_to_spot": dist,
            "trend": self.rejects[-1].trend if self.rejects else None,
            "notes": list(self.notes),
        }


def _as_bar(raw: Any) -> OhlcBar | None:
    if isinstance(raw, OhlcBar):
        return raw
    try:
        ts = getattr(raw, "start_ts", None) or raw.get("start_ts") or raw.get("ts")
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)
        if ts is not None and ts.tzinfo is None:
            ts = ts.replace(tzinfo=IST)
        o = float(getattr(raw, "open", None) if not isinstance(raw, dict) else raw["open"])
        h = float(getattr(raw, "high", None) if not isinstance(raw, dict) else raw["high"])
        l = float(getattr(raw, "low", None) if not isinstance(raw, dict) else raw["low"])
        c = float(getattr(raw, "close", None) if not isinstance(raw, dict) else raw["close"])
        if ts is None or min(o, h, l, c) <= 0:
            return None
        return OhlcBar(start_ts=ts, open=o, high=h, low=l, close=c)
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def wick_reject_kind(bar: OhlcBar | Any, strike: float) -> str | None:
    """Wick-only reject. Body must stay entirely on the originating side."""
    b = _as_bar(bar)
    if b is None:
        return None
    body_hi = max(b.open, b.close)
    body_lo = min(b.open, b.close)
    if b.high >= strike and body_hi < strike:
        return "upper"
    if b.low <= strike and body_lo > strike:
        return "lower"
    return None


def ema_series(closes: Sequence[float], span: int) -> list[float]:
    if not closes:
        return []
    alpha = 2.0 / (span + 1.0)
    out = [float(closes[0])]
    for val in closes[1:]:
        out.append(alpha * float(val) + (1.0 - alpha) * out[-1])
    return out


def ema_stack(close: float, ema9: float | None, ema21: float | None) -> str | None:
    if ema9 is None or ema21 is None:
        return None
    if ema9 > ema21:
        return "UP"
    if ema9 < ema21:
        return "DOWN"
    return None


def intervening_bars(starts: Sequence[datetime], t1: datetime, t2: datetime) -> int:
    return sum(1 for t in starts if t1 < t < t2)


def mitigation_after_ts(reject_ts: datetime, timeframe: str) -> datetime:
    """Floor for 15m mitigation scans after a counted reject.

    15m: the reject bar itself (``start_ts > reject_ts`` skips that bar).
    45m: reject ``ts`` is the bucket open; skip every 15m child inside the window
    (last child starts at open+30m) so the body-through bar that formed the HTF
    wick cannot self-mitigate the level on the next eval.
    """
    if str(timeframe) == "45m":
        return reject_ts + timedelta(minutes=30)
    return reject_ts


def _nearest_strikes(lo: float, hi: float, step: float) -> list[float]:
    import math
    if hi < lo or step <= 0:
        return []
    first = math.ceil(lo / step - 1e-12) * step
    last = math.floor(hi / step + 1e-12) * step
    if first > last:
        return []
    out: list[float] = []
    s = first
    n = int(round((last - first) / step)) + 1
    for i in range(max(0, n)):
        out.append(float(first + i * step))
    return out


def aggregate_session_bars(bars: Sequence[OhlcBar], minutes: int) -> list[OhlcBar]:
    """Left-labeled completed HTF bars from a finer session grid starting at 09:15.

    A bucket is emitted only when it has the full ``minutes / bar_width`` children so a
    partial tip (e.g. last 45m that would need bars past cash close) is never counted.
    """
    if minutes < 1 or not bars:
        return []
    sorted_bars = sorted(bars, key=lambda b: b.start_ts)
    # Infer child width from the median gap (5 or 15); fall back to 15.
    gaps = [
        (sorted_bars[i].start_ts - sorted_bars[i - 1].start_ts).total_seconds() / 60.0
        for i in range(1, min(len(sorted_bars), 8))
    ]
    child = 15.0
    if gaps:
        # Prefer 5 or 15 when the tape is regular.
        g0 = gaps[0]
        if abs(g0 - 5) < 0.6:
            child = 5.0
        elif abs(g0 - 15) < 0.6:
            child = 15.0
    need = int(round(minutes / child))
    if need < 1:
        return []
    buckets: dict[datetime, list[OhlcBar]] = {}
    for b in sorted_bars:
        ts = b.start_ts.astimezone(IST)
        minute = ts.hour * 60 + ts.minute
        origin = 9 * 60 + 15
        if minute < origin:
            continue
        slot = ((minute - origin) // minutes) * minutes + origin
        sh, sm = divmod(slot, 60)
        key = ts.replace(hour=sh, minute=sm, second=0, microsecond=0)
        buckets.setdefault(key, []).append(b)
    out: list[OhlcBar] = []
    for key in sorted(buckets):
        chunk = buckets[key]
        if len(chunk) < need:
            continue  # incomplete HTF tip
        out.append(
            OhlcBar(
                start_ts=key,
                open=chunk[0].open,
                high=max(x.high for x in chunk),
                low=min(x.low for x in chunk),
                close=chunk[-1].close,
            )
        )
    return out


def _wick_candidates(
    *,
    bars: Sequence[OhlcBar],
    step: float,
    timeframe: str,
    confirm_bars: Sequence[OhlcBar] | None,
    window_minutes: int,
) -> list[dict[str, Any]]:
    """Wick rejects on ``bars``.

    ``confirm_bars`` set → require a same-side wick inside ``window_minutes`` (15m path).
    ``confirm_bars`` None → standalone HTF wick; confirm stamp is the bar itself (45m path).
    """
    if len(bars) < 2:
        return []
    e9 = ema_series([b.close for b in bars], 9)
    e21 = ema_series([b.close for b in bars], 21)
    out: list[dict[str, Any]] = []
    for i, rh in enumerate(bars):
        trend = ema_stack(rh.close, e9[i], e21[i])
        if not trend:
            continue
        end = rh.start_ts + timedelta(minutes=window_minutes)
        for strike in _nearest_strikes(rh.low, rh.high, step):
            kind = wick_reject_kind(rh, strike)
            if not kind:
                continue
            if confirm_bars is None:
                conf = rh
            else:
                inside = [b for b in confirm_bars if rh.start_ts <= b.start_ts < end]
                conf = next((b for b in inside if wick_reject_kind(b, strike) == kind), None)
                if conf is None:
                    continue
            out.append({
                "strike": float(strike),
                "kind": kind,
                "ts": rh.start_ts,
                "trend": trend,
                "bar": rh,
                "confirm": conf,
                "e9": e9[i],
                "e21": e21[i],
                "timeframe": timeframe,
            })
    return out


def _chain_levels_from_candidates(
    *,
    cands: list[dict[str, Any]],
    b5: Sequence[OhlcBar],
    starts_15: Sequence[datetime],
    step: float,
    min_intervening: int,
    symbol: str,
    session: str,
    spot: float | None,
) -> list[StrikeSrLevel]:
    """Build promoted levels from one timeframe's candidates (homogeneous TF chain)."""
    by: dict[tuple[float, str], list[dict[str, Any]]] = {}
    for c in cands:
        by.setdefault((c["strike"], c["kind"]), []).append(c)

    levels: list[StrikeSrLevel] = []
    for (strike, kind), evs in by.items():
        uniq: list[dict[str, Any]] = []
        seen: set[datetime] = set()
        for e in sorted(evs, key=lambda x: x["ts"]):
            if e["ts"] in seen:
                continue
            seen.add(e["ts"])
            uniq.append(e)

        chain: list[dict[str, Any]] = []
        gold_plus = False
        max_pb = 0.0
        notes: list[str] = []
        tf = str(uniq[0]["timeframe"]) if uniq else ""

        for e in uniq:
            if not chain:
                chain.append(e)
                continue
            prev = chain[-1]
            if intervening_bars(starts_15, prev["ts"], e["ts"]) < min_intervening:
                continue

            path = [b for b in b5 if prev["ts"] < b.start_ts <= e["ts"]]
            if kind == "upper":
                broke = any(b.high >= strike + step for b in path)
                pb = ((strike - min(b.low for b in path)) / step) if path else 0.0
            else:
                broke = any(b.low <= strike - step for b in path)
                pb = ((max(b.high for b in path) - strike) / step) if path else 0.0

            if broke:
                notes.append(f"void before {e['ts'].strftime('%H:%M')}")
                chain = [e]
                gold_plus = False
                continue

            chain.append(e)
            if len(chain) in (2, 3) and pb >= PULLBACK_STEPS_GOLD_PLUS:
                gold_plus = True
                max_pb = max(max_pb, pb)
            elif pb >= PULLBACK_STEPS_GOLD_PLUS and len(chain) >= 2:
                max_pb = max(max_pb, pb)

        if len(chain) < 2:
            continue

        if gold_plus:
            tier = "GOLD+"
        elif len(chain) >= 3:
            tier = "GOLD"
        else:
            tier = "PROMOTE"

        if tf == "45m":
            notes.append("tfs=45m")

        rejects = [
            CountedReject(
                ts=c["ts"],
                kind=kind,
                trend=c["trend"],
                confirm_5m_ts=c["confirm"].start_ts,
                ohlc=(c["bar"].open, c["bar"].high, c["bar"].low, c["bar"].close),
                ema9_15=c["e9"],
                ema21_15=c["e21"],
                timeframe=str(c["timeframe"]),
            )
            for c in chain
        ]
        last_close = chain[-1]["bar"].close
        ref_spot = float(spot) if spot and spot > 0 else last_close
        side = "R" if strike >= ref_spot else "S"
        levels.append(
            StrikeSrLevel(
                symbol=symbol,
                strike=float(strike),
                kind=kind,
                side=side,
                tier=tier,
                reject_count=len(chain),
                rejects=rejects,
                max_pullback_steps=max_pb,
                session_date=session,
                status="active",
                notes=notes,
            )
        )
    return levels


def _dedupe_levels_prefer_15m(levels: list[StrikeSrLevel]) -> list[StrikeSrLevel]:
    """One recommendation per (strike, kind): keep 15m when both TFs promoted."""
    by_key: dict[tuple[float, str], list[StrikeSrLevel]] = {}
    for lv in levels:
        by_key.setdefault((lv.strike, lv.kind), []).append(lv)
    out: list[StrikeSrLevel] = []
    for group in by_key.values():
        if len(group) == 1:
            out.append(group[0])
            continue
        fifteen = next(
            (lv for lv in group if lv.rejects and all(r.timeframe == "15m" for r in lv.rejects)),
            None,
        )
        out.append(fifteen or group[0])
    return out


def detect_strike_sr(
    symbol: str,
    bars_5m: Sequence[Any],
    bars_15m: Sequence[Any],
    *,
    spot: float | None = None,
    strike_step: float | None = None,
    min_intervening: int = MIN_INTERVENING_15M,
    include_45m: bool = True,
) -> list[StrikeSrLevel]:
    """Replay closed cash bars → promoted S/R levels (15m and optionally 45m, never mixed)."""
    sym = config.index_key(symbol)
    if "-FUT" in (symbol or "").upper():
        raise ValueError(f"strike_reject_sr requires cash index bars, got {symbol!r}")
    step = float(strike_step if strike_step is not None else config.strike_step_for(sym))

    b5 = [b for b in (_as_bar(x) for x in bars_5m) if b is not None]
    b15 = [b for b in (_as_bar(x) for x in bars_15m) if b is not None]
    b5.sort(key=lambda b: b.start_ts)
    b15.sort(key=lambda b: b.start_ts)
    if len(b5) < 6 or len(b15) < 4:
        return []

    starts_15 = [b.start_ts for b in b15]
    session = b15[0].start_ts.astimezone(IST).strftime("%Y-%m-%d") if b15 else ""

    levels = _chain_levels_from_candidates(
        cands=_wick_candidates(
            bars=b15, step=step, timeframe="15m", confirm_bars=b5, window_minutes=15,
        ),
        b5=b5, starts_15=starts_15, step=step,
        min_intervening=min_intervening, symbol=sym, session=session, spot=spot,
    )
    if include_45m:
        b45 = aggregate_session_bars(b15, 45)
        levels.extend(_chain_levels_from_candidates(
            cands=_wick_candidates(
                bars=b45, step=step, timeframe="45m", confirm_bars=None, window_minutes=45,
            ),
            b5=b5, starts_15=starts_15, step=step,
            min_intervening=min_intervening, symbol=sym, session=session, spot=spot,
        ))
        levels = _dedupe_levels_prefer_15m(levels)

    levels.sort(key=lambda lv: (-lv.strike if lv.side == "R" else lv.strike,))
    return levels


def level_broken_by_path(
    level: StrikeSrLevel,
    bars_5m: Sequence[Any],
    *,
    strike_step: float | None = None,
    after_ts: datetime | None = None,
) -> bool:
    """True if path after last reject (or after_ts) makes the opposite 1-strike cross."""
    step = float(strike_step if strike_step is not None else config.strike_step_for(level.symbol))
    start = after_ts or (level.rejects[-1].ts if level.rejects else None)
    if start is None:
        return False
    path = []
    for raw in bars_5m:
        b = _as_bar(raw)
        if b is None or b.start_ts <= start:
            continue
        path.append(b)
    if not path:
        return False
    s = level.strike
    if level.kind == "upper":
        return any(b.high >= s + step for b in path)
    return any(b.low <= s - step for b in path)


def bars_from_ohlc_rows(
    rows: Iterable[dict[str, Any]],
    *,
    day: str | None = None,
) -> list[OhlcBar]:
    """Build OhlcBar list from parquet/csv-like rows with time_ist + OHLC."""
    out: list[OhlcBar] = []
    for row in rows:
        t = row.get("time_ist") or row.get("ts") or row.get("start_ts")
        if t is None:
            continue
        if isinstance(t, datetime):
            ts = t if t.tzinfo else t.replace(tzinfo=IST)
        else:
            t_str = str(t)
            if day and "T" not in t_str and len(t_str) <= 5:
                ts = datetime.fromisoformat(f"{day} {t_str}:00" if len(t_str) == 5 else f"{day} {t_str}")
            else:
                ts = datetime.fromisoformat(t_str.replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=IST)
        try:
            bar = OhlcBar(
                start_ts=ts,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
            )
        except (KeyError, TypeError, ValueError):
            continue
        out.append(bar)
    out.sort(key=lambda b: b.start_ts)
    return out


def resample_ohlc(bars_1m: Sequence[OhlcBar], minutes: int) -> list[OhlcBar]:
    """Left-labeled closed bars from 1m cash OHLC."""
    if minutes < 1 or not bars_1m:
        return []
    buckets: dict[datetime, list[OhlcBar]] = {}
    for b in bars_1m:
        ts = b.start_ts.astimezone(IST)
        minute = ts.hour * 60 + ts.minute
        # session grid from 09:15
        origin = 9 * 60 + 15
        if minute < origin:
            continue
        slot = ((minute - origin) // minutes) * minutes + origin
        sh, sm = divmod(slot, 60)
        key = ts.replace(hour=sh, minute=sm, second=0, microsecond=0)
        buckets.setdefault(key, []).append(b)
    out: list[OhlcBar] = []
    for key in sorted(buckets):
        chunk = buckets[key]
        out.append(
            OhlcBar(
                start_ts=key,
                open=chunk[0].open,
                high=max(x.high for x in chunk),
                low=min(x.low for x in chunk),
                close=chunk[-1].close,
            )
        )
    return out

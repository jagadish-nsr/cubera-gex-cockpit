"""MTF wick-only strike rejection → cash-index S/R levels.

Rules (locked):
  - Tape is cash index OHLC (never *-FUT).
  - Reject = wick only, body fully on originating side (15m + confirming 5m).
  - Count 15m rejects; adjacent bars are fine (MIN_INTERVENING_15M = 0).
    The opposite-1-strike invalidation below is what keeps a chain honest.
  - Opposite 1-strike cross between rejects invalidates / resets the chain.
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
    confirm_5m_ts: datetime
    ohlc: tuple[float, float, float, float]
    ema9_15: float | None = None
    ema21_15: float | None = None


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


def detect_strike_sr(
    symbol: str,
    bars_5m: Sequence[Any],
    bars_15m: Sequence[Any],
    *,
    spot: float | None = None,
    strike_step: float | None = None,
    min_intervening: int = MIN_INTERVENING_15M,
) -> list[StrikeSrLevel]:
    """Replay closed 5m/15m cash bars → promoted S/R levels for one session."""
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

    e9_15 = ema_series([b.close for b in b15], 9)
    e21_15 = ema_series([b.close for b in b15], 21)
    starts_15 = [b.start_ts for b in b15]

    # Candidate 15m rejects with same-side wick-only 5m confirm
    cands: list[dict[str, Any]] = []
    for i, r15 in enumerate(b15):
        trend = ema_stack(r15.close, e9_15[i], e21_15[i])
        if not trend:
            continue
        end15 = r15.start_ts + timedelta(minutes=15)
        inside = [b for b in b5 if r15.start_ts <= b.start_ts < end15]
        for strike in _nearest_strikes(r15.low, r15.high, step):
            kind = wick_reject_kind(r15, strike)
            if not kind:
                continue
            conf = None
            for r5 in inside:
                if wick_reject_kind(r5, strike) == kind:
                    conf = r5
                    break
            if conf is None:
                continue
            cands.append({
                "strike": float(strike),
                "kind": kind,
                "ts": r15.start_ts,
                "trend": trend,
                "r15": r15,
                "c5": conf,
                "e9": e9_15[i],
                "e21": e21_15[i],
            })

    by: dict[tuple[float, str], list[dict[str, Any]]] = {}
    for c in cands:
        by.setdefault((c["strike"], c["kind"]), []).append(c)

    session = b15[0].start_ts.astimezone(IST).strftime("%Y-%m-%d") if b15 else ""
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

        rejects = [
            CountedReject(
                ts=c["ts"],
                kind=kind,
                trend=c["trend"],
                confirm_5m_ts=c["c5"].start_ts,
                ohlc=(c["r15"].open, c["r15"].high, c["r15"].low, c["r15"].close),
                ema9_15=c["e9"],
                ema21_15=c["e21"],
            )
            for c in chain
        ]
        last_close = chain[-1]["r15"].close
        ref_spot = float(spot) if spot and spot > 0 else last_close
        side = "R" if strike >= ref_spot else "S"
        levels.append(
            StrikeSrLevel(
                symbol=sym,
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

    levels.sort(key=lambda lv: (-lv.strike if lv.side == "R" else lv.strike,))
    # Resistances high→low, supports low→high for card painting done by caller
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

"""Hand-checkable tests for Slice C (app/final_window_study.py)."""
from __future__ import annotations

import copy

from app.final_window_study import (
    MIN_ERA_N,
    morning_compression_health_check,
    replay_day_pit,
    summarize_replay,
)


def _synthetic_minute(spot: float, call_mid: float, put_mid: float, call_oi: float, put_oi: float):
    """Single-strike chain at K=25000 with explicit bid/ask (2-pt spread)."""
    return [
        {
            "strike": 25000.0,
            "call_bid": call_mid - 1.0,
            "call_ask": call_mid + 1.0,
            "call_ltp": call_mid,
            "put_bid": put_mid - 1.0,
            "put_ask": put_mid + 1.0,
            "put_ltp": put_mid,
            "call_oi": call_oi,
            "put_oi": put_oi,
        }
    ]


def test_hand_check_all_four_and_half_spread_cost():
    """Build a 105-min tape (13:00..14:45) where all four conditions fire at 14:30."""
    day = "2026-12-08"  # Dec26+ era
    minutes = []
    # 13:00..14:29 (90 min): synthetic flat at 25000 (K=25000, C=50, P=50), call_oi=100000
    for m in range(13 * 60, 14 * 60 + 30):
        hhmm = f"{m // 60:02d}:{m % 60:02d}"
        minutes.append((hhmm, 25000.0, _synthetic_minute(25000.0, 50.0, 50.0, 100000.0, 80000.0)))

    # 14:30: synthetic breaks up to 25010 (C=55, P=45) -> entry ask = 56.0
    # call_oi drops 10% (100000 -> 90000, cover = -0.10 <= -0.05), put_oi unchanged (not two-sided)
    minutes.append(("14:30", 25010.0, _synthetic_minute(25010.0, 55.0, 45.0, 90000.0, 80000.0)))

    # 14:45 (+15m horizon): call_mid rises to 85 -> exit bid = 84.0
    # Hand-check return: (84 - 56) / 56 = 28 / 56 = +50.0%
    minutes.append(("14:45", 25040.0, _synthetic_minute(25040.0, 85.0, 20.0, 85000.0, 80000.0)))

    # Futures 5-min close at 14:25 bucket = 25020 (> box high 25010)
    fut_rows = [
        {"time_ist": "14:20", "price": "25000", "volume": "100000", "symbol": "NIFTY"},
        {"time_ist": "14:25", "price": "25020", "volume": "150000", "symbol": "NIFTY"},
    ]

    recs = replay_day_pit("NIFTY", day, minutes, fut_rows, horizon_min=15)
    at_1430 = next(r for r in recs if r["time_ist"] == "14:30")
    assert at_1430["era"] == "Dec26+"
    assert at_1430["synthetic"] == 25010.0
    assert at_1430["c1_tight"] is True
    assert at_1430["c2_near_oi"] is True
    assert at_1430["c3_break_cover"] is True
    assert at_1430["c4_fut_close"] is True
    assert at_1430["all_four"] is True
    assert at_1430["two_sided_decay"] is False
    assert at_1430["cost_src"] == "bid_ask"
    assert at_1430["fwd_ret_pct"] == 50.0

    summary = summarize_replay(recs)
    assert summary["by_era"]["Dec26+"]["days_n"] == 1
    assert summary["by_era"]["Dec26+"]["insufficient_n"] is True
    assert summary["by_era"]["Dec26+"]["all_four"]["n"] == 1
    assert summary["by_era"]["Dec26+"]["all_four"]["mean_ret_pct"] == 50.0


def test_point_in_time_no_lookahead():
    """Mutating rows strictly after 14:30 must not change any feature or label at 14:30."""
    day = "2026-12-01"  # Sep25+ era
    minutes = []
    for m in range(13 * 60, 14 * 60 + 35):
        hhmm = f"{m // 60:02d}:{m % 60:02d}"
        minutes.append((hhmm, 25000.0, _synthetic_minute(25000.0, 50.0, 50.0, 100000.0, 80000.0)))

    mutated = copy.deepcopy(minutes)
    # Wildly mutate 14:31..14:34
    for i in range(len(mutated)):
        if mutated[i][0] > "14:30":
            mutated[i] = (mutated[i][0], 25500.0, _synthetic_minute(25500.0, 500.0, 5.0, 1000.0, 1000.0))

    r1 = next(r for r in replay_day_pit("NIFTY", day, minutes, []) if r["time_ist"] == "14:30")
    r2 = next(r for r in replay_day_pit("NIFTY", day, mutated, []) if r["time_ist"] == "14:30")
    for k in ("synthetic", "box_pts", "c1_tight", "c2_near_oi", "c3_break_cover", "c4_fut_close", "all_four"):
        assert r1[k] == r2[k], f"lookahead detected in {k}"


def test_morning_compression_era_split_and_insufficient_n(tmp_path):
    """5-min timeseries health check splits Sep25+ vs Dec26+ and flags n < MIN_ERA_N."""
    nifty_dir = tmp_path / "NIFTY"
    nifty_dir.mkdir()
    for day, post_high in (("2026-12-01", 25200.0), ("2026-12-08", 25100.0)):
        lines = ["time_ist,spot"]
        for m in range(9 * 60 + 15, 13 * 60 + 50, 5):
            lines.append(f"{m // 60:02d}:{m % 60:02d},25000.0")
        lines.append(f"14:30,{post_high}")
        lines.append("15:25,25050.0")
        (nifty_dir / f"{day}.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")

    res = morning_compression_health_check("NIFTY", timeseries_root=tmp_path)
    assert set(res["by_era"].keys()) == {"Sep25+", "Dec26+"}
    assert res["by_era"]["Sep25+"]["n"] == 1
    assert res["by_era"]["Dec26+"]["n"] == 1
    assert res["by_era"]["Dec26+"]["insufficient_n"] is (1 < MIN_ERA_N)

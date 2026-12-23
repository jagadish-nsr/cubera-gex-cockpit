"""Run Slice C — morning-range compression health check + PIT four-condition replay.

  python scripts/run_slice_c_study.py

Decision-support research report only. Never tunes thresholds on the Dec26+
holdout. Prints INSUFFICIENT N when an era has fewer than MIN_ERA_N expiry days.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

from app.final_window_study import (
    MIN_ERA_N,
    morning_compression_health_check,
    run_symbol_replay,
)


def _fmt(v) -> str:
    return "—" if v is None else str(v)


def main() -> None:
    print("== SLICE C (1) MORNING-RANGE COMPRESSION HEALTH CHECK (5-min timeseries) ==")
    for sym in ("NIFTY", "SENSEX", "BANKNIFTY"):
        res = morning_compression_health_check(sym)
        if not res["by_era"]:
            print(f"  {sym}: no expiry days in 5-min timeseries archive.")
            continue
        print(f"\n  {sym} (cut {res['cut']} IST):")
        for era, s in res["by_era"].items():
            tag = f"INSUFFICIENT N (<{MIN_ERA_N})" if s["insufficient_n"] else "OK"
            print(
                f"    {era:<12} n={s['n']:>2} [{tag}]  "
                f"med_morn={_fmt(s['median_morning_pct'])}%  "
                f"med_aft={_fmt(s['median_aft_pct'])}%  "
                f"med_exp={_fmt(s['median_expansion'])}  "
                f"tight(<1%) n={s['tight_n']} aft={_fmt(s['tight_med_aft_pct'])}%  "
                f"wide(>=1%) n={s['wide_n']} aft={_fmt(s['wide_med_aft_pct'])}%"
            )
            print(f"      days: {', '.join(s['days'])}")

    print("\n== SLICE C (2) FOUR-CONDITION POINT-IN-TIME REPLAY (half-spread costs) ==")
    for sym in ("NIFTY", "SENSEX", "BANKNIFTY"):
        rep = run_symbol_replay(sym)
        if not rep["by_era"]:
            print(f"  {sym}: no 1-min gamma_blast ladder archives on disk.")
            continue
        print(f"\n  {sym}:")
        for era, s in rep["by_era"].items():
            tag = f"INSUFFICIENT N (<{MIN_ERA_N})" if s["insufficient_n"] else "OK"
            print(
                f"    Era {era} — {s['days_n']} expiry day(s) [{tag}] "
                f"({', '.join(s['days'])}) · two_sided_decay_mins={s['two_sided_decay_n']}"
            )
            for key in (
                "all_four",
                "c1_tight",
                "c2_near_oi",
                "c3_break_cover",
                "c4_fut_close",
                "persistence_cross",
                "random_control",
                "shuffled_all_four",
            ):
                st = s[key]
                print(
                    f"      {key:<18} n={st['n']:>4}  "
                    f"mean={_fmt(st['mean_ret_pct']):>7}%  "
                    f"med={_fmt(st['median_ret_pct']):>7}%  "
                    f"win={_fmt(st['win_rate']):>5}%"
                )

    print(
        "\nPromotion rule: holdout Dec26+ has insufficient n — stays a quiet location map "
        "(no ALIGNED badge, no threshold tuning)."
    )


if __name__ == "__main__":
    main()

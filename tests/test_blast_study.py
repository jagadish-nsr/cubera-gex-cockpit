"""Hand-checkable tests for the offline gamma-blast study (app/blast_study.py).

Synthetic anchor series with known geometry so every verdict is checkable by eye. Sign-free; these lock
the pin-chop gate, the run-commit, the realized-delta sign, and the exit disciplines."""
import pandas as pd
import pytest

from app import blast_study as bs


def _series(rows, K=100.0):
    """rows = list of (mins, spot, call_ltp, put_ltp). Build the anchor frame the study consumes."""
    df = pd.DataFrame(rows, columns=["mins", "spot", "call_ltp", "put_ltp"])
    df["time_ist"] = df["mins"].map(lambda m: f"{13 + (45 + int(m)) // 60:02d}:{(45 + int(m)) % 60:02d}")
    df["disp"] = df["spot"] - K
    df["call_oi"] = 1000.0
    df["put_oi"] = 1000.0
    return df


def test_persistence_gate_ignores_chop():
    # spot jitters across K by <margin and for <dwell → NOT a real break
    a = _series([(m, 100 + (2 if m % 2 else -2), 5, 5) for m in range(0, 30, 2)])
    assert bs.persistence_cross(a, margin=10, dwell_min=0.75) is None


def test_persistence_gate_fires_on_sustained_break():
    # clears K by >margin and stays up for >dwell → a real up-break, timed at the arm
    rows = [(0, 100, 5, 5), (2, 101, 5, 5)] + [(m, 130, 30, 1) for m in range(4, 40, 2)]
    br = bs.persistence_cross(_series(rows), margin=10, dwell_min=0.75)
    assert br is not None and br["direction"] == "up"


def test_commit_time_none_for_pin():
    # spot ends near K having never sustained >COMMIT_PTS → a pin
    a = _series([(m, 100 + (10 if m % 4 else -10), 5, 5) for m in range(0, 40, 2)])
    assert bs.commit_time(a, thresh=bs.COMMIT_PTS) is None


def test_commit_time_run_up():
    rows = [(m, 100 + min(m, 60), 5 + min(m, 60), max(1, 5 - m)) for m in range(0, 50, 2)]
    c = bs.commit_time(_series(rows), thresh=40)
    assert c is not None and c["direction"] == "up"


def test_realized_delta_sign_and_magnitude():
    # call premium tracks spot 1:1 (deep-ITM up-run) → realized call-delta ≈ 1
    rows = [(m, 100 + m, 5 + m, max(0.1, 5 - m)) for m in range(0, 20, 2)]
    d = bs.realized_delta(_series(rows), "call", win_min=20)
    assert d is not None and 0.8 <= d <= 1.2


def test_realized_delta_put_positive_on_downside():
    # spot falls, put premium rises 1:1 → reported |put-delta| ≈ 1 (positive commitment)
    rows = [(m, 100 - m, max(0.1, 5 - m), 5 + m) for m in range(0, 20, 2)]
    d = bs.realized_delta(_series(rows), "put", win_min=20)
    assert d is not None and 0.8 <= d <= 1.2


def test_exit_hard_time_stop_before_settlement():
    # a run that never retraces → exit is the hard pre-settlement time-stop, not the trail
    rows = [(m, 100 + min(m, 100), 5 + min(m, 100), 1) for m in range(0, 120, 2)]
    ex = bs.exit_signal(_series(rows), "call", entry_mins=0, trail_pts=30, flat_by="15:25")
    assert ex["reason"] == "settlement-time-stop"


def test_exit_spot_trailing_stop_on_retrace():
    # spot runs to +60 then gives back >trail before settlement → trailing stop fires
    up = [(m, 100 + m, 5 + m, 1) for m in range(0, 60, 2)]
    down = [(m, 160 - (m - 58), 60, 1) for m in range(60, 130, 2)]
    ex = bs.exit_signal(_series(up + down), "call", entry_mins=0, trail_pts=30, flat_by="15:55")
    assert ex["reason"] == "spot-trailing-stop"


def test_anchor_strike_uses_parity_not_rounded_spot():
    # spot 24028 rounds to 24050, but call≈put (parity ATM) sits at 24000 → parity wins, robust to
    # the off-by-one that flipped borderline days.
    rows = []
    for K, c, p in [(23950, 90, 5), (24000, 40, 41), (24050, 8, 90)]:
        rows.append({"time_ist": "13:45", "strike": float(K), "spot": 24028.0,
                     "call_ltp": float(c), "put_ltp": float(p), "call_oi": 1e5, "put_oi": 1e5})
    assert bs.anchor_strike(pd.DataFrame(rows)) == 24000.0


def test_hero_verdict_watches_before_3pm_even_on_a_break():
    # a clean sustained up-break BEFORE 15:00 must not be actioned (no reliable early signal) → WATCH+
    rows = [(0, 100, 5, 5), (2, 101, 5, 5)] + [(m, 130, 30, 1) for m in range(4, 40, 2)]
    a = _series(rows)                                 # cut 13:45 → these minutes are all pre-15:00
    v = bs.hero_verdict_at(a, 100.0, float(a["mins"].iloc[-1]))
    assert v["state"] in ("WATCH+", "WATCH") and v["state"] not in ("LEAN", "RUN")


def test_replay_is_point_in_time():
    # a row's verdict must depend ONLY on data up to that minute: truncating the future must not change
    # any earlier row. Guards against accidental lookahead (CLAUDE.md point-in-time correctness).
    a = _series([(m, 100 + min(m, 80), 5 + min(m, 80), max(1, 5 - m)) for m in range(0, 120, 2)])
    full = [bs.hero_verdict_at(a.iloc[: i + 1], 100.0, float(a["mins"].iloc[i]))["state"]
            for i in range(len(a))]
    half = len(a) // 2
    trunc = [bs.hero_verdict_at(a.iloc[: i + 1], 100.0, float(a["mins"].iloc[i]))["state"]
             for i in range(half)]
    assert full[:half] == trunc


def test_move_features_measured_over_the_move_not_the_tail():
    # premium peaks mid-window then fades; measuring over the move must capture the ramp (>0),
    # not the faded tail (which would read ~0 or negative).
    rows = [(m, 100 + m, 5 + m, 1) for m in range(0, 30, 2)]           # ramp up to +28
    rows += [(m, 128 - (m - 28), 33 - (m - 28), 1) for m in range(30, 50, 2)]  # fade back
    mf = bs.move_features(_series(rows), "call", from_m=0)
    assert mf["prem_exp"] is not None and mf["prem_exp"] > 0.5


def test_drop_remap_removes_oi_discontinuity():
    # a final row whose OI leaps >50% above the running median is dropped
    base = [{"time_ist": f"13:{45 + i:02d}", "strike": 100.0, "call_oi": 1000.0, "put_oi": 1000.0}
            for i in range(10)]
    base.append({"time_ist": "13:59", "strike": 100.0, "call_oi": 9000.0, "put_oi": 1000.0})
    out = bs._drop_remap(pd.DataFrame(base))
    assert (out["call_oi"] < 5000).all()


def test_drop_remap_screens_put_oi_too():
    base = [{"time_ist": f"13:{45 + i:02d}", "strike": 100.0, "call_oi": 1000.0, "put_oi": 1000.0}
            for i in range(10)]
    base.append({"time_ist": "13:59", "strike": 100.0, "call_oi": 1000.0, "put_oi": 9000.0})
    out = bs._drop_remap(pd.DataFrame(base))
    assert (out["put_oi"] < 5000).all()


def test_persistence_cross_resets_on_sparse_gap():
    # Two prints 5 minutes apart both beyond margin must not invent a 45s continuous dwell.
    rows = [(0.0, 20.0), (5.0, 25.0)]
    a = _series([(m, 100 + d, 5, 1) for m, d in rows])
    assert bs.persistence_cross(a, margin=10.0, dwell_min=0.75) is None


def test_study_margin_scales_with_step():
    assert bs.study_margin_pts(50) == 10.0
    assert bs.study_margin_pts(100) == 20.0


def test_replay_series_enters_and_exits_on_trail():
    """ENTER on first RUN after 15:00, then EXIT trail on ≥30 pts giveback from best excursion."""
    rows = [(0, 100, 5, 5), (2, 112, 8, 3)]
    for m in range(4, 76, 2):
        rows.append((m, 145, 40, 1))
    for m in range(76, 90, 2):
        s = 145 + (m - 76) * 3
        c = 40 + (m - 76) * 3
        rows.append((m, s, c, 1))
    peak = rows[-1][1]
    for m in range(90, 100, 2):
        rows.append((m, peak - 35, max(1.0, peak - 100 - 35), 1))
    out = bs.replay_series(_series(rows), 100.0)
    actions = [r["action"] for r in out]
    assert any(a.startswith("ENTER") for a in actions)
    assert "EXIT trail" in actions
    assert actions.index(next(a for a in actions if a.startswith("ENTER"))) < actions.index("EXIT trail")


def test_replay_series_exits_settlement_at_1525():
    """Hard flat by 15:25 even when the trail has not fired."""
    rows = [(0, 100, 5, 5), (2, 112, 8, 3)]
    for m in range(4, 76, 2):
        rows.append((m, 145, 40, 1))
    for m in range(76, 96, 2):
        s = 145 + (m - 76) * 2
        rows.append((m, s, 40 + (m - 76) * 2, 1))
    # mild pullback (under trail) through 15:25
    peak = rows[-1][1]
    for m in range(96, 106, 2):
        rows.append((m, peak - 10, max(1.0, peak - 110), 1))
    out = bs.replay_series(_series(rows), 100.0)
    assert any(r["action"].startswith("ENTER") for r in out)
    assert any(r["action"] == "EXIT settlement" for r in out)
    settle = next(r for r in out if r["action"] == "EXIT settlement")
    assert settle["time_ist"][:5] >= "15:25"

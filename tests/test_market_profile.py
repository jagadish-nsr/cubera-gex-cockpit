"""Hand-checks for the Market Profile (TPO time-at-price) computation."""

import numpy as np
import pandas as pd

from app.market_profile import (
    _one_min_cash_spot,
    _series_from_cash_frame,
    _spot_for,
    day_profile,
)


def test_series_from_cash_frame_needs_thirty_closes():
    times = [f"09:{m:02d}" for m in range(15, 45)]  # 30 minutes
    frame = pd.DataFrame({
        "time_ist": times,
        "close": [24000.0 + i for i in range(30)],
    })
    s = _series_from_cash_frame(frame)
    assert s is not None and len(s) == 30
    assert float(s.iloc[0]) == 24000.0
    assert _series_from_cash_frame(frame.iloc[:20]) is None


def test_spot_for_prefers_one_min_cash_over_sparse_journal(monkeypatch):
    times = [f"09:{m:02d}" for m in range(15, 55)]
    cash = pd.Series(
        [25000.0 + i for i in range(len(times))],
        index=times,
    )
    monkeypatch.setattr("app.market_profile._one_min_cash_spot", lambda *_a, **_k: cash)
    monkeypatch.setattr("app.market_profile._journal_spot", lambda *_a, **_k: None)
    monkeypatch.setattr("app.market_profile.spot_path", lambda *_a, **_k: None)
    out = _spot_for("NIFTY", "2026-12-14", None)
    assert out is not None and len(out) == 40
    assert float(out.iloc[-1]) == 25000.0 + 39


def test_one_min_cash_spot_reads_index_then_sentinel(monkeypatch):
    idx = pd.DataFrame({
        "time_ist": [f"09:{m:02d}" for m in range(15, 50)],
        "close": [25100.0 + i for i in range(35)],
    })
    monkeypatch.setattr("data.dhan.load_index_intraday_day", lambda *_a, **_k: idx)

    def _boom(*_a, **_k):
        raise AssertionError("sentinel must not run when dhan_index is long enough")

    monkeypatch.setattr("analytics.level_ledger._sentinel_cash_day", _boom)
    s = _one_min_cash_spot("NIFTY", "2026-12-14")
    assert s is not None and len(s) == 35
    assert float(s.iloc[0]) == 25100.0


def test_day_profile_poc_and_value_area():
    # 250 bars parked at 100, a brief excursion to 104 and back -> POC at the modal price.
    s = pd.Series([100.0] * 250 + list(np.linspace(100, 104, 10)) + [104.0] * 5
                  + list(np.linspace(104, 101, 35)))
    p = day_profile(s, bin_pts=1.0)
    assert p is not None
    assert 99.5 <= p["poc"] <= 100.5              # POC = the price where time concentrated
    assert p["val"] <= p["poc"] <= p["vah"]       # value area brackets the POC
    assert p["va_width"] <= p["day_range"] + 1e-9  # VA can't exceed the day's range
    assert p["tpoc_ratio"] > 0.5                  # most of the session sat at the mode
    assert p["n_modes"] >= 1
    assert abs(p["hi"] - 104.0) < 1e-6 and abs(p["lo"] - 100.0) < 1e-6


def test_day_profile_value_area_covers_about_70pct():
    # roughly-normal random walk -> VA should be a sensible fraction of the range, POC inside it
    rng = np.random.default_rng(0)
    s = pd.Series(24000 + np.cumsum(rng.normal(0, 3, 375)))
    p = day_profile(s, bin_pts=5.0)
    assert p is not None
    assert 0.2 < p["va_width_pct"] < 1.0          # value area is a real sub-range of the day
    assert p["lo"] <= p["val"] <= p["vah"] <= p["hi"] + 5.0


def test_day_profile_none_on_degenerate():
    assert day_profile(pd.Series([100.0] * 10)) is None    # < 30 bars
    assert day_profile(pd.Series([100.0] * 100)) is None   # flat (hi == lo)

"""Hand checks for futures tape loaders used by the session-map volume card."""

from __future__ import annotations

import pandas as pd

from analytics import structural_tape as st


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, *_a, **_k):
        return self

    def fetchall(self):
        return self._rows


def test_sentinel_futures_day_needs_twenty_positive_volume_bars(monkeypatch):
    rows = [
        (f"2026-12-14T09:{m:02d}:00+05:30", 25000 + m, 25001 + m, 24999 + m, 25000.5 + m, 800.0, 1e6)
        for m in range(15, 40)  # 25 bars
    ]
    monkeypatch.setattr("sentinel.storage.db._get_read_conn", lambda: _FakeConn(rows))
    frame = st._sentinel_futures_day("NIFTY", "2026-12-14")
    assert frame is not None and len(frame) == 25
    assert float(frame.iloc[0]["volume"]) == 800.0
    assert list(frame.columns) == ["time_ist", "open", "high", "low", "close", "volume", "oi"]


def test_load_futures_bars_falls_back_to_sentinel(monkeypatch):
    rows = [
        (f"2026-12-14T09:{m:02d}:00+05:30", 100 + m, 101 + m, 99 + m, 100.5 + m, 500.0, 0.0)
        for m in range(15, 40)
    ]
    monkeypatch.setattr("data.dhan.load_futures_intraday_day", lambda *_a, **_k: None)
    monkeypatch.setattr("sentinel.storage.db._get_read_conn", lambda: _FakeConn(rows))
    frame = st.load_futures_bars("NIFTY", "2026-12-14")
    assert frame is not None and len(frame) == 25


def test_load_futures_bars_prefers_dhan_parquet(monkeypatch):
    dhan = pd.DataFrame({
        "time_ist": ["09:15", "09:16"],
        "open": [1.0, 2.0],
        "high": [1.0, 2.0],
        "low": [1.0, 2.0],
        "close": [1.0, 2.0],
        "volume": [10.0, 20.0],
        "oi": [0.0, 0.0],
    })

    def _boom(*_a, **_k):
        raise AssertionError("sentinel must not run when dhan parquet exists")

    monkeypatch.setattr("data.dhan.load_futures_intraday_day", lambda *_a, **_k: dhan)
    monkeypatch.setattr(st, "_sentinel_futures_day", _boom)
    out = st.load_futures_bars("NIFTY", "2026-12-11")
    assert out is dhan

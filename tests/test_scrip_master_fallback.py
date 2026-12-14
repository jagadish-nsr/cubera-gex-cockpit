"""Scrip-master load must fall back to the newest on-disk cache when today's
download is missing — otherwise futures map stays empty and orderbook/footprint stay dark.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest


def test_newest_scrip_master_cache_picks_latest_day(tmp_path):
    from data.dhan import _newest_scrip_master_cache

    older = tmp_path / "scrip_master_2026-12-10.csv"
    newer = tmp_path / "scrip_master_2026-12-12.csv"
    older.write_bytes(b"x" * 1_000_001)
    newer.write_bytes(b"y" * 1_000_001)
    picked = _newest_scrip_master_cache(tmp_path)
    assert picked is not None
    assert picked.name == "scrip_master_2026-12-12.csv"


def test_load_scrip_master_falls_back_to_newest_cache(tmp_path, monkeypatch):
    import data.dhan as dhan

    cache = tmp_path / "data" / ".cache"
    cache.mkdir(parents=True)
    stale = cache / "scrip_master_2026-12-12.csv"
    body = b"SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL\nFUTIDX,NIFTY-Dec2026-FUT\n"
    stale.write_bytes(body + b"#" * 1_000_100)

    monkeypatch.setattr(dhan, "ROOT", tmp_path)
    dhan._SCRIP_MASTER_DF = None
    dhan._SCRIP_MASTER_DAY = None

    # No today-file under ROOT; CDN fails → must use stale.
    with patch("requests.get", side_effect=OSError("cdn down")):
        df = dhan.load_scrip_master()

    assert df is not None
    assert "FUTIDX" in set(df["SEM_INSTRUMENT_NAME"].astype(str))
    # Second call hits process cache (no second CDN attempt).
    with patch("requests.get", side_effect=AssertionError("should not download again")):
        df2 = dhan.load_scrip_master()
    assert df2 is df


def test_load_scrip_master_returns_none_when_no_cache(tmp_path, monkeypatch):
    import data.dhan as dhan

    (tmp_path / "data" / ".cache").mkdir(parents=True)
    monkeypatch.setattr(dhan, "ROOT", tmp_path)
    dhan._SCRIP_MASTER_DF = None
    dhan._SCRIP_MASTER_DAY = None
    with patch("requests.get", side_effect=OSError("cdn down")):
        assert dhan.load_scrip_master() is None

"""Regression: index chain pulls must not align on the same Dhan rate-gate bucket."""

from __future__ import annotations

import app.live_fetcher as live_fetcher


def test_index_chain_phase_offsets_staggered_thirds():
    interval = 30
    symbols = ("NIFTY", "BANKNIFTY", "SENSEX")
    offsets = [
        live_fetcher.chain_fetch_phase_offset_s(sym, interval) for sym in symbols
    ]
    assert len(set(offsets)) == 3, offsets
    assert max(offsets) - min(offsets) >= 18.0, offsets


def test_unknown_symbol_stays_on_the_shared_grid():
    assert live_fetcher.chain_fetch_phase_offset_s("FINNIFTY", 30) == 0.0

"""Cockpit datapoints must have one authentic source — never invent or cross-merge."""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from web_server import (
    _attach_spot_sot,
    _extract_active_pcr,
    _extract_active_spot,
    _extract_chain_spot,
    _fill_pm_walls_from_book,
    _overlay_live_spot,
    _spot_sot_pack,
    _status_day_ohlc,
)


def _levels(**kw):
    base = dict(
        spot=24500.0,
        call_wall=24600.0,
        put_wall=24400.0,
        flip=24550.0,
        magnet=24500.0,
        max_pain=24450.0,
        pcr_oi=1.1,
        pcr_near=0.9,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _dash(**kw):
    d = SimpleNamespace(
        levels=_levels(),
        chain_spot=None,
        spot_source=None,
        day_ohlc=None,
        contracts=None,
        india_vix=None,
        fetched_at=None,
    )
    for k, v in kw.items():
        setattr(d, k, v)
    return d


def test_extract_spot_never_uses_median_strike_or_ohlc():
    contracts = pd.DataFrame({"strike": [24000.0, 24500.0, 25000.0], "type": ["C", "C", "P"], "oi": [1, 1, 1]})
    dash = _dash(
        levels=_levels(spot=0.0),
        day_ohlc={"close": 24999.0, "ltp": 24999.0, "open": 24800.0},
        contracts=contracts,
    )
    assert _extract_active_spot(dash, "NIFTY") == 0.0


def test_extract_spot_prefers_levels_then_chain_spot():
    dash = _dash(levels=_levels(spot=25123.4), chain_spot=25000.0)
    assert _extract_active_spot(dash, "NIFTY") == pytest.approx(25123.4)
    dash.levels.spot = 0.0
    assert _extract_active_spot(dash, "NIFTY") == pytest.approx(25000.0)


def test_overlay_preserves_chain_spot_when_quote_moves(monkeypatch):
    dash = _dash(levels=_levels(spot=24500.0), chain_spot=None, spot_source=None)

    monkeypatch.setattr(
        "app.spot_ticker.latest",
        lambda sym: {"ltp": 24610.5, "vix": {"last": 12.0}},
    )
    out = _overlay_live_spot(dash, "NIFTY")
    assert out.chain_spot == pytest.approx(24500.0)
    assert out.levels.spot == pytest.approx(24610.5)
    assert out.spot_source == "quote"
    assert _extract_chain_spot(out) == pytest.approx(24500.0)
    assert _extract_active_spot(out, "NIFTY") == pytest.approx(24610.5)

    # Second overlay must not overwrite chain_spot with the already-overlaid quote.
    monkeypatch.setattr(
        "app.spot_ticker.latest",
        lambda sym: {"ltp": 24680.0},
    )
    out2 = _overlay_live_spot(out, "NIFTY")
    assert out2.chain_spot == pytest.approx(24500.0)
    assert out2.levels.spot == pytest.approx(24680.0)


def test_external_fresh_ingest_snapshot_is_quote_not_held(monkeypatch):
    """Prod EXTERNAL serve: fresh ws-tick SQLite LTP must paint as live, not held."""
    from datetime import datetime, timezone, timedelta
    from web_server import _ingest_snapshot_quote_fresh

    now = datetime.now(timezone.utc)
    fresh = {
        "spot": 25100.0,
        "source": "ws-tick",
        "updated_at": now.isoformat(),
        "as_of": now.isoformat(),
    }
    stale = {
        "spot": 25100.0,
        "source": "disk-bootstrap",
        "updated_at": (now - timedelta(minutes=10)).isoformat(),
        "as_of": (now - timedelta(minutes=10)).isoformat(),
    }
    assert _ingest_snapshot_quote_fresh(fresh) is True
    assert _ingest_snapshot_quote_fresh(stale) is False

    dash = _dash(levels=_levels(spot=25000.0), chain_spot=None, spot_source=None)
    monkeypatch.setattr("app.spot_ticker.latest", lambda sym: None)
    monkeypatch.setattr("config.is_market_open", lambda: True)
    monkeypatch.setattr("config.is_spot_ingest_open", lambda: True)
    monkeypatch.setattr("data.market_snapshot.get_snapshot", lambda sym: fresh)
    monkeypatch.setattr("app.spot_ticker.latest_quote", lambda sym: None)
    out = _overlay_live_spot(dash, "NIFTY")
    assert out.levels.spot == pytest.approx(25100.0)
    assert out.spot_source == "quote"
    assert out.chain_spot == pytest.approx(25000.0)

    monkeypatch.setattr("data.market_snapshot.get_snapshot", lambda sym: stale)
    out_stale = _overlay_live_spot(dash, "NIFTY")
    assert out_stale.spot_source == "snapshot"


def test_day_ohlc_does_not_mix_quote_and_snapshot_fields():
    dash = _dash(day_ohlc={"open": 100.0, "high": 110.0, "low": 90.0, "close": 105.0, "ltp": 105.0})
    quote = {"spot": 200.0, "open": 190.0, "high": 210.0, "low": 180.0, "prev_close": 195.0}
    snap = {"spot": 300.0, "open": 290.0, "high": 310.0, "low": 280.0, "prev_close": 295.0}

    live = _status_day_ohlc(dash, quote, snap, spot=200.0, market_open=True)
    assert live["source"] == "quote"
    assert live["open"] == pytest.approx(190.0)
    assert live["high"] == pytest.approx(210.0)
    assert live["ltp"] == pytest.approx(200.0)
    # Must not borrow chain open=100 into a quote pack.
    assert live["open"] != pytest.approx(100.0)

    sealed = _status_day_ohlc(dash, quote, snap, spot=105.0, market_open=False)
    assert sealed["source"] == "chain"
    assert sealed["open"] == pytest.approx(100.0)
    assert sealed["high"] == pytest.approx(110.0)
    assert sealed["ltp"] == pytest.approx(105.0)


def test_pcr_does_not_fall_back_to_contracts_or_raw_agg():
    contracts = pd.DataFrame({
        "type": ["C", "C", "P", "P"],
        "oi": [100.0, 100.0, 300.0, 300.0],
    })
    dash = _dash(
        levels=_levels(pcr_oi=None, pcr=None, pcr_near=0.5),
        contracts=contracts,
    )
    dash.oi_volume = {"pcr_oi": 9.9}
    assert _extract_active_pcr(dash) is None


def test_spot_sot_pack_and_attach_are_shared_across_tabs():
    dash = _dash(levels=_levels(spot=25100.0), chain_spot=25050.0, spot_source="quote")
    pack = _spot_sot_pack(dash, "NIFTY")
    assert pack["spot"] == pytest.approx(25100.0)
    assert pack["chain_spot"] == pytest.approx(25050.0)
    assert pack["spot_source"] == "quote"
    out = _attach_spot_sot({"symbol": "NIFTY", "kpis": {}}, dash, "NIFTY")
    assert out["spot"] == pytest.approx(25100.0)
    assert out["chain_spot"] == pytest.approx(25050.0)
    assert out["spot_source"] == "quote"
    assert out["kpis"] == {}


def test_extract_chain_spot_never_uses_quote_overlaid_levels():
    """After quote overlay, levels.spot is LTP — must not be labeled chain_spot."""
    dash = _dash(levels=_levels(spot=24680.0), chain_spot=None, spot_source="quote")
    assert _extract_chain_spot(dash) == 0.0
    dash.spot_source = "snapshot"
    assert _extract_chain_spot(dash) == 0.0
    # Un-overlaid book may still read levels.spot as the geometry print.
    dash.spot_source = "chain"
    assert _extract_chain_spot(dash) == pytest.approx(24680.0)
    dash.spot_source = None
    assert _extract_chain_spot(dash) == pytest.approx(24680.0)


def test_spot_sot_pack_does_not_collapse_missing_chain_onto_display():
    dash = _dash(
        levels=_levels(spot=25100.0),
        chain_spot=None,
        spot_source="quote",
        spot_stale=True,
        spot_held_s=125.0,
    )
    pack = _spot_sot_pack(dash, "NIFTY")
    assert pack["spot"] == pytest.approx(25100.0)
    assert pack["chain_spot"] == 0.0
    assert pack["chain_spot_missing"] is True
    assert pack["spot_stale"] is True
    assert pack["spot_held_s"] == pytest.approx(125.0)


def test_fill_pm_walls_never_overwrites_discovery_seal():
    dash = _dash(levels=_levels(call_wall=26000.0, put_wall=24000.0, flip=25000.0))
    sealed = {"call_wall": 25500.0, "put_wall": 24500.0, "gamma_flip": 24900.0}
    out = _fill_pm_walls_from_book(dict(sealed), dash)
    assert out["call_wall"] == pytest.approx(25500.0)
    assert out["put_wall"] == pytest.approx(24500.0)
    assert out["gamma_flip"] == pytest.approx(24900.0)
    empty = _fill_pm_walls_from_book({}, dash)
    assert empty["call_wall"] == pytest.approx(26000.0)
    assert empty["put_wall"] == pytest.approx(24000.0)
    assert empty["gamma_flip"] == pytest.approx(25000.0)

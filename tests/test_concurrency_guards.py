"""Concurrency isolation: dash clones and active-state store must not tear shared books."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from web_server import _ActiveStateStore, _clone_dash_for_read, _refresh_book_view


def test_clone_dash_for_read_is_independent_of_source():
    levels = SimpleNamespace(spot=25000.0, call_wall=25100.0, put_wall=24900.0)
    view = SimpleNamespace(regime="Normal")
    src = SimpleNamespace(levels=levels, view=view, chain_spot=25000.0, symbol="NIFTY")
    cloned = _clone_dash_for_read(src)
    assert cloned is not src
    assert cloned.levels is not src.levels
    cloned.levels.spot = 1.0
    cloned.chain_spot = 2.0
    assert src.levels.spot == pytest.approx(25000.0)
    assert src.chain_spot == pytest.approx(25000.0)


def test_refresh_book_view_on_clone_does_not_touch_store(monkeypatch):
    levels = SimpleNamespace(
        spot=25000.0,
        call_wall=25100.0,
        put_wall=24900.0,
        flip=25050.0,
        magnet=25000.0,
        total_net_gex=1.0,
        total_net_dex=0.0,
    )
    store = SimpleNamespace(levels=levels, view=SimpleNamespace(regime="Old"), contracts=None, symbol="NIFTY")
    clone = _clone_dash_for_read(store)

    fake_view = SimpleNamespace(regime="Refreshed")

    def _fake_from_levels(*_a, **_k):
        return fake_view

    monkeypatch.setattr("regime.classify.from_levels", _fake_from_levels)
    monkeypatch.setattr("web_server._ensure_dash_dex", lambda d: d)

    out = _refresh_book_view(clone)
    assert out.view is fake_view
    assert store.view.regime == "Old"


def test_active_state_store_is_thread_safe_snapshot():
    st = _ActiveStateStore(symbol="NIFTY", window="current_week")
    st["symbol"] = "BANKNIFTY"
    snap = st.snapshot()
    assert snap["symbol"] == "BANKNIFTY"
    st["window"] = "next_week"
    assert snap["window"] == "current_week"
    assert st.get("window") == "next_week"


def test_live_rec_quotes_accepts_explicit_window(monkeypatch):
    """WS must pass per-client window — not silently fall back only to _ACTIVE_STATE."""
    from web_server import _live_rec_quotes

    seen = {}

    def _fake_batch(sym, win):
        seen["sym"] = sym
        seen["win"] = win
        return None

    monkeypatch.setattr("web_server._latest_rec_batch", _fake_batch)
    assert _live_rec_quotes("NIFTY", 25000.0, "next_week") == []
    assert seen["sym"] == "NIFTY"
    assert seen["win"] == "next_week"


def test_live_rec_quotes_ignores_detached_batch_after_clear(monkeypatch):
    """After withhold pops the latch, WS must not serialize a detached object."""
    from web_server import _REC_BATCH, _REC_LOCK, _live_rec_quotes

    idea = SimpleNamespace(
        rec_id="r1",
        current_ltp=10.0,
        target_1=12.0,
        target_2=14.0,
        stop_loss=8.0,
        live_pnl_pts=1.0,
        live_pnl_pct=10.0,
        is_ws_live=True,
        p_touch_target_1=0.4,
        p_touch_sl=0.2,
        net_ev_pts=0.5,
        risk_reward_ratio="1:2",
    )
    batch = SimpleNamespace(ce_recommendations=[idea], pe_recommendations=[])
    key = ("NIFTY", "current_week")
    with _REC_LOCK:
        _REC_BATCH[key] = batch
    assert len(_live_rec_quotes("NIFTY", 25000.0, "current_week")) == 1
    with _REC_LOCK:
        _REC_BATCH.pop(key, None)

    def _fake_batch(sym, win):
        # Simulate a reader that still holds the old object while latch is empty.
        return batch

    monkeypatch.setattr("web_server._latest_rec_batch", _fake_batch)
    assert _live_rec_quotes("NIFTY", 25000.0, "current_week") == []


def test_rec_windows_to_refresh_includes_latched_windows():
    from web_server import _REC_BATCH, _REC_LOCK, _rec_windows_to_refresh

    with _REC_LOCK:
        _REC_BATCH[("NIFTY", "next_week")] = SimpleNamespace()
        _REC_BATCH[("BANKNIFTY", "current_week")] = SimpleNamespace()
    try:
        wins = _rec_windows_to_refresh("current_week")
        assert "current_week" in wins
        assert "next_week" in wins
    finally:
        with _REC_LOCK:
            _REC_BATCH.pop(("NIFTY", "next_week"), None)
            _REC_BATCH.pop(("BANKNIFTY", "current_week"), None)


def test_live_fetcher_latest_returns_wrapper_copy():
    from app import live_fetcher as lf

    dash = SimpleNamespace(levels=SimpleNamespace(spot=1.0))
    with lf._LOCK:
        lf._STORE[("NIFTY", "current_week")] = {
            "data": dash,
            "as_of": None,
            "fetched": 1.0,
            "err": None,
            "window": "current_week",
        }
    try:
        a = lf.latest("NIFTY", "current_week")
        b = lf.latest("NIFTY", "current_week")
        assert a is not None and b is not None
        assert a is not b
        assert a["data"] is dash
        a["err"] = "mutated"
        assert b.get("err") is None
    finally:
        with lf._LOCK:
            lf._STORE.pop(("NIFTY", "current_week"), None)


def test_overlay_live_spot_uses_locked_quote_helpers(monkeypatch):
    from web_server import _overlay_live_spot

    levels = SimpleNamespace(spot=24500.0, future_price=None)
    dash = SimpleNamespace(levels=levels, chain_spot=24500.0, spot_source="chain", india_vix={"last": 11.0})
    monkeypatch.setattr("app.spot_ticker.latest", lambda sym: {"ltp": 24600.0})
    monkeypatch.setattr(
        "app.spot_ticker.latest_quote",
        lambda sym: {"fut_px": 24610.0, "vix": 12.5, "vix_chg": 0.2},
    )
    # Must not reach into unlocked _STORE.
    monkeypatch.setattr("app.spot_ticker._STORE", {"NIFTY": {"should": "not_be_read"}})
    out = _overlay_live_spot(dash, "NIFTY")
    assert out.levels.spot == pytest.approx(24600.0)
    assert out.levels.future_price == pytest.approx(24610.0)
    assert out.india_vix["last"] == pytest.approx(12.5)

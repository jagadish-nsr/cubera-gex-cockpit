"""A chain whose spot was substituted must say so on the dashboard bundle."""

from __future__ import annotations

from concurrent.futures import Future
from datetime import datetime, timezone

import pytest

import app.data_access as da


def _load(monkeypatch, origin):
    from data.demo import build_demo_payload, build_demo_rows

    fetched = datetime.now(timezone.utc)
    _, spot = build_demo_rows(fetched_at=fetched, symbol="NIFTY")
    payload = build_demo_payload(symbol="NIFTY", spot=spot, fetched_at=fetched)
    if origin:
        payload["records"]["spotSource"] = origin
    fut: Future = Future()
    fut.set_result((payload, "dhan", None, None))
    monkeypatch.setattr(da, "_submit_chain_once", lambda *a, **k: fut)
    monkeypatch.setattr("data.news.fetch_news", lambda *a, **k: None)
    monkeypatch.setattr("data.sectors.fetch_sector_snap", lambda *a, **k: None)
    monkeypatch.setattr(da, "_prefer_dhan", lambda *a, **k: True)
    return da.load_dashboard(symbol="NIFTY", force_live=True)


@pytest.mark.parametrize("origin", ["ws_tick", "index_quote"])
def test_substituted_chain_spot_is_named_on_the_bundle(monkeypatch, origin):
    bundle = _load(monkeypatch, origin)
    assert bundle.chain_spot_origin == origin
    assert origin in (bundle.source_note or "")


def test_vendor_chain_spot_has_no_substitution_note(monkeypatch):
    bundle = _load(monkeypatch, "dhan_chain")
    assert bundle.chain_spot_origin == "dhan_chain"
    assert "substituted" not in (bundle.source_note or "")


def test_demo_bundle_has_no_chain_spot_origin():
    bundle = da.load_dashboard(window="weekly", use_demo=True, symbol="NIFTY")
    assert bundle.chain_spot_origin is None

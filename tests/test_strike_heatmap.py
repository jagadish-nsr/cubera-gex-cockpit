"""Tests for Strike Heatmap analytics, SQLite WAL store, and /api/strike-heatmap."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd
import pytest

from analytics.strike_heatmap import (
    VALID_METRICS,
    build_strike_heatmap_expiry,
    build_strike_heatmap_time,
    extract_strike_snapshot_cells,
)
from app import strike_heatmap_store as store
from app.data_access import load_dashboard
import web_server


def _live_like_bundle(symbol: str = "NIFTY", window: str = "0dte_to_next_monthly"):
    dash = load_dashboard(window=window, use_demo=True, symbol=symbol)
    dash.source = "ci-fixture"
    dash.is_degraded = False
    return dash


def test_expiry_heatmap_sign_and_all_metrics():
    dash = _live_like_bundle("NIFTY")
    # Seed nearest-expiry DOI on oi_strikes to verify net_doi only populates nearest expiry
    atm_stk = round(float(dash.levels.spot) / 50.0) * 50.0
    dash.oi_strikes = [
        {"strike": atm_stk, "call_doi_near": 1200, "put_doi_near": 2500},
    ]

    payload = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric="net_gex", band_steps=6)
    assert payload["symbol"] == "NIFTY"
    assert payload["mode"] == "expiry"
    assert payload["strike_step"] == 50.0
    assert payload["lot_size"] == 65
    assert payload["dealer_sign_model"] == "short_call_short_put"
    assert len(payload["strikes"]) == 13
    assert payload["strikes"][0] > payload["strikes"][-1]
    assert len(payload["x_labels"]) >= 2
    assert abs(payload["min_val"] + payload["max_val"]) < 1e-6

    checked = 0
    for row in payload["cells"]:
        for cell in row:
            if cell.get("v") is None:
                continue
            cg = cell["call_gex"]
            pg = cell["put_gex"]
            assert cg <= 0.0
            assert pg <= 0.0
            assert cell["net_gex"] == pytest.approx(-cg + pg, abs=0.2)
            assert cell["gross_gex"] == pytest.approx(abs(cg) + abs(pg), abs=0.2)
            checked += 1
    assert checked > 0

    if getattr(dash.levels, "expiry_weighting", "equal") == "equal" and dash.levels.per_strike is not None:
        ps_map = {float(r["strike"]): r for r in dash.levels.per_strike.to_dict("records")}
        mid_row = payload["cells"][len(payload["strikes"]) // 2]
        mid_stk = payload["strikes"][len(payload["strikes"]) // 2]
        if mid_stk in ps_map:
            sum_bal = sum(c["net_gex"] for c in mid_row if c.get("net_gex") is not None)
            expected_bal = -float(ps_map[mid_stk]["call_gex"]) + float(ps_map[mid_stk]["put_gex"])
            assert sum_bal == pytest.approx(expected_bal, rel=1e-3, abs=1.0)

    # Verify net_doi uses Call-Put sign (call_doi - put_doi) and only populates nearest expiry
    doi_payload = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric="net_doi", band_steps=4)
    atm_idx = doi_payload["strikes"].index(atm_stk)
    assert doi_payload["cells"][atm_idx][0]["v"] == -1300.0
    assert doi_payload["cells"][atm_idx][1]["v"] is None
    assert doi_payload["oi_timestamp"] is not None
    assert doi_payload["oi_as_of_ist"] is not None
    assert doi_payload["book_spot"] == pytest.approx(float(dash.levels.spot), abs=0.01)

    for metric in VALID_METRICS:
        res = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric=metric, band_steps=4)
        assert res["metric"] == metric
        assert len(res["strikes"]) == 9
        non_null = [c["v"] for r in res["cells"] for c in r if c.get("v") is not None]
        assert len(non_null) > 0
        if metric == "iv":
            assert all(1.0 <= v <= 200.0 for v in non_null)


def test_expiry_heatmap_indices_and_edge_cases():
    for sym, exp_step, exp_lot in (("BANKNIFTY", 100.0, 30), ("SENSEX", 100.0, 20)):
        dash = _live_like_bundle(sym, window="monthly")
        payload = build_strike_heatmap_expiry(dash, symbol=sym, metric="gross_gex", band_steps=4)
        assert payload["symbol"] == sym
        assert payload["strike_step"] == exp_step
        assert payload["lot_size"] == exp_lot
        assert payload["min_val"] >= 0.0

    # Quote spot overlay must not alter book greeks computed at chain_spot
    dash = _live_like_bundle("NIFTY")
    base = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric="net_dex", band_steps=4)
    dash.chain_spot = float(dash.levels.spot)
    dash.levels.spot = dash.chain_spot + 120.0
    dash.spot_source = "quote"
    overlaid = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric="net_dex", band_steps=4)
    assert overlaid["spot"] == base["spot"]
    assert overlaid["cells"] == base["cells"]

    # Expired contracts (T <= 0) & zero/NaN spot fail gracefully
    dash.contracts["T"] = 0.0
    expired = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric="net_gex", band_steps=4)
    assert expired["empty"] is True
    assert expired["x_labels"] == []

    dash.levels.spot = 0.0
    dash.chain_spot = 0.0
    zero_spot = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric="net_gex", band_steps=4)
    assert zero_spot["empty"] is True

    nan_time = build_strike_heatmap_time([], symbol="NIFTY", spot=float("nan"), metric="net_gex")
    assert nan_time["spot"] == 0.0
    assert nan_time["empty"] is True


def test_expiry_weighting_and_missing_iv_uses_parity_forward():
    dash = _live_like_bundle("NIFTY")
    dash.levels.expiry_weighting = "nearest"
    weighted = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric="net_gex", band_steps=4)
    assert "Expiry weighting: nearest" in weighted["note"]

    # Verify missing IV inversion runs with parity-implied forward rather than spot alone
    c_df = dash.contracts.copy()
    c_df["iv"] = float("nan")
    dash.contracts = c_df
    dash.levels.expiry_weighting = "equal"
    inverted = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric="iv", band_steps=3)
    ivs = [c["v"] for r in inverted["cells"] for c in r if c.get("v") is not None]
    assert len(ivs) > 0

    # Failure during missing-IV inversion logs loudly and surfaces a visible note
    with patch("gex.levels._fill_missing_iv", side_effect=RuntimeError("iv boom")):
        failed = build_strike_heatmap_expiry(dash, symbol="NIFTY", metric="iv", band_steps=3)
        assert "Missing-IV inversion failed" in failed["note"]


def test_extract_cells_never_inverts_oi_strikes_net_gex():
    dash = _live_like_bundle("NIFTY")
    atm_stk = round(float(dash.levels.spot) / 50.0) * 50.0
    # Drop per_strike so fallback path is exercised
    dash.levels.per_strike = pd.DataFrame()
    dash.oi_strikes = [
        {"strike": atm_stk, "call_oi": 1000, "put_oi": 500, "net_gex": -42000.0, "net_dex": 1500.0}
    ]
    cells = extract_strike_snapshot_cells(dash, band_steps=4)
    assert len(cells) == 1
    assert cells[0]["net_gex"] is None
    assert cells[0]["gross_gex"] == 42000.0

    # Time builder must not fabricate a negative net_gex balance or inflate 2.5% IV to 250%
    cells[0]["iv"] = 2.5
    hm = build_strike_heatmap_time(
        [{"time_ist": "10:15", "spot": atm_stk, "rows": cells}],
        symbol="NIFTY", spot=atm_stk, metric="iv", band_steps=3,
    )
    mid_idx = hm["strikes"].index(atm_stk)
    assert hm["cells"][mid_idx][0]["iv"] == 2.5
    assert hm["cells"][mid_idx][0]["net_gex"] is None
    assert hm["cells"][mid_idx][0]["gross_gex"] == 42000.0


def test_strike_heatmap_store_roundtrip_guards_upsert_and_prune(tmp_path, monkeypatch):
    db_file = tmp_path / "strike_heatmap.db"
    monkeypatch.setattr(store, "DB_PATH", db_file)
    monkeypatch.setattr(store, "_INITIALIZED_PATHS", set())

    # Read-only load must not create DB_PATH
    assert store.load_time_slices("NIFTY") == []
    assert not db_file.exists()

    # Demo, test-source, degraded, and off-market books must be refused
    demo = load_dashboard(window="weekly", use_demo=True, symbol="NIFTY")
    assert store.record_dashboard_slice(demo) is False

    test_src = _live_like_bundle("NIFTY")
    test_src.source = "test-live"
    assert store.record_dashboard_slice(test_src) is False

    deg = _live_like_bundle("NIFTY")
    deg.is_degraded = True
    deg.fetched_at = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)
    assert store.record_dashboard_slice(deg) is False

    off_market = _live_like_bundle("NIFTY")
    off_market.fetched_at = datetime(2026, 12, 13, 6, 0, tzinfo=timezone.utc)  # Sunday
    assert store.record_dashboard_slice(off_market) is False

    # Old slice gets pruned when a newer slice > RETAIN_DAYS later arrives
    old = _live_like_bundle("NIFTY")
    old.fetched_at = datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)  # Tue 09:30 IST
    assert store.record_dashboard_slice(old) is True

    # Valid live-labeled books persist in chronological order & upsert same minute
    t0 = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)  # Mon 09:30 IST
    for idx in range(3):
        b = _live_like_bundle("NIFTY")
        b.fetched_at = t0 + timedelta(minutes=5 * idx)
        b.chain_spot = b.levels.spot = 24500.0 + idx * 25.0
        assert store.record_dashboard_slice(b) is True

    # Upsert 09:30 IST with updated spot
    upd = _live_like_bundle("NIFTY")
    upd.fetched_at = t0 + timedelta(seconds=30)
    upd.chain_spot = upd.levels.spot = 24510.0
    assert store.record_dashboard_slice(upd) is True

    assert store.load_time_slices("NIFTY", session_date="2026-12-01", limit=10) == []
    slices = store.load_time_slices("NIFTY", session_date="2026-12-14", limit=10)
    assert [s["time_ist"] for s in slices] == ["09:30", "09:35", "09:40"]
    assert [s["spot"] for s in slices] == [24510.0, 24525.0, 24550.0]

    hm = build_strike_heatmap_time(slices, symbol="NIFTY", spot=24550.0, metric="net_gex", band_steps=4)
    assert hm["mode"] == "time"
    assert hm["x_labels"] == ["09:30", "09:35", "09:40"]
    assert hm["spot_series"] == [24510.0, 24525.0, 24550.0]
    assert not hm["empty"]


def test_csv_fallback_latest_day_malformed_and_oi_unit(tmp_path, monkeypatch):
    from app import timeseries

    db_file = tmp_path / "missing.db"
    monkeypatch.setattr(store, "DB_PATH", db_file)
    monkeypatch.setattr(store, "_INITIALIZED_PATHS", set())

    dhan_dir = tmp_path / "oi_strikes_dhan"
    nse_dir = tmp_path / "oi_strikes"
    gb_dir = tmp_path / "gamma_blast"
    gb_dhan_dir = tmp_path / "gamma_blast_dhan"
    monkeypatch.setattr(timeseries, "OISTRIKES_DHAN_DIR", dhan_dir)
    monkeypatch.setattr(timeseries, "OISTRIKES_DIR", nse_dir)
    monkeypatch.setattr(timeseries, "GAMMA_BLAST_DIR", gb_dir)
    monkeypatch.setattr(timeseries, "GAMMA_BLAST_DHAN_DIR", gb_dhan_dir)

    csv_path = dhan_dir / "NIFTY" / "2026-12-11.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    # 10 rows with share-denominated OI (divisible by 65 and large median) + 1 malformed net_gex
    lines = ["time_ist,spot,strike,call_oi,put_oi,call_doi,put_doi,net_gex,call_iv,put_iv"]
    for i in range(10):
        stk = 24400 + i * 50
        gex_str = "bad" if i == 0 else str(-10000 - i * 100)
        lines.append(f"10:00,24500,{stk},{65 * 2000},{65 * 2500},{65 * 100},{65 * 150},{gex_str},0.13,0.14")
    csv_path.write_text("\n".join(lines), encoding="utf-8")

    slices = store.load_time_slices("NIFTY", session_date=None, limit=5)
    assert len(slices) == 1
    assert slices[0]["time_ist"] == "10:00"
    assert slices[0]["csv_fallback"] is True
    # Shares normalized to lots (div 65)
    assert slices[0]["rows"][0]["call_oi"] == pytest.approx(2000.0)
    assert slices[0]["rows"][0]["gross_gex"] is None  # malformed "bad" ignored cleanly
    assert slices[0]["rows"][1]["gross_gex"] == pytest.approx(10100.0)

    hm = build_strike_heatmap_time(slices, symbol="NIFTY", spot=24500.0, metric="net_gex", band_steps=3)
    assert "CSV fallback" in hm["note"]


def test_api_strike_heatmap_endpoint(tmp_path, monkeypatch):
    from tests.test_web_server_endpoints import asgi_request

    db_file = tmp_path / "strike_heatmap.db"
    monkeypatch.setattr(store, "DB_PATH", db_file)
    monkeypatch.setattr(store, "_INITIALIZED_PATHS", set())

    dash = _live_like_bundle("NIFTY")
    dash.fetched_at = datetime(2026, 12, 14, 5, 0, tzinfo=timezone.utc)  # Mon 10:30 IST
    assert store.record_dashboard_slice(dash) is True

    async def _fake_load(sym, win):
        return dash

    with patch.object(web_server, "_aload_active_dashboard", side_effect=_fake_load):
        status, _, body = asyncio.run(
            asgi_request("GET", "/api/strike-heatmap?symbol=NIFTY&mode=expiry&metric=net_gex")
        )
        assert status == 200
        data = json.loads(body.decode())
        assert data["symbol"] == "NIFTY"
        assert data["mode"] == "expiry"
        assert data["metric"] == "net_gex"
        assert len(data["strikes"]) > 0
        assert len(data["x_labels"]) > 0

        status_t, _, body_t = asyncio.run(
            asgi_request("GET", "/api/strike-heatmap?symbol=NIFTY&mode=time&metric=gross_gex")
        )
        assert status_t == 200
        data_t = json.loads(body_t.decode())
        assert data_t["mode"] == "time"
        assert data_t["x_labels"] == ["10:30"]
        assert data_t["oi_as_of_ist"] is not None

    # API attach path: quote LTP spot must NOT clobber book_spot or strike-grid centering
    overlaid = _live_like_bundle("NIFTY")
    book_px = float(overlaid.levels.spot)
    overlaid.chain_spot = book_px
    overlaid.levels.spot = book_px + 200.0
    overlaid.spot_source = "quote"

    async def _fake_overlaid(sym, win):
        return overlaid

    with patch.object(web_server, "_aload_active_dashboard", side_effect=_fake_overlaid):
        st_ov, _, body_ov = asyncio.run(
            asgi_request("GET", "/api/strike-heatmap?symbol=NIFTY&mode=expiry&metric=net_gex&band_steps=4")
        )
        assert st_ov == 200
        ov_data = json.loads(body_ov.decode())
        assert ov_data["book_spot"] == pytest.approx(book_px, abs=0.01)
        assert ov_data["chain_spot"] == pytest.approx(book_px, abs=0.01)
        assert ov_data["spot"] == pytest.approx(book_px + 200.0, abs=0.01)
        mid_stk = ov_data["strikes"][len(ov_data["strikes"]) // 2]
        assert abs(mid_stk - book_px) <= 50.0

        st_ov_t, _, body_ov_t = asyncio.run(
            asgi_request("GET", "/api/strike-heatmap?symbol=NIFTY&mode=time&metric=gross_gex&band_steps=4")
        )
        assert st_ov_t == 200
        ov_t = json.loads(body_ov_t.decode())
        assert ov_t["book_spot"] == pytest.approx(book_px, abs=0.01)
        mid_stk_t = ov_t["strikes"][len(ov_t["strikes"]) // 2]
        assert abs(mid_stk_t - book_px) <= 50.0

    async def _none_load(sym, win):
        return None

    with patch.object(web_server, "_aload_active_dashboard", side_effect=_none_load):
        st_503, _, _ = asyncio.run(asgi_request("GET", "/api/strike-heatmap?symbol=NIFTY&mode=expiry"))
        assert st_503 == 503
        st_200, _, body_fb = asyncio.run(asgi_request("GET", "/api/strike-heatmap?symbol=NIFTY&mode=time"))
        assert st_200 == 200
        assert json.loads(body_fb.decode())["x_labels"] == ["10:30"]

    status_html, _, html_body = asyncio.run(asgi_request("GET", "/"))
    assert status_html == 200
    html_text = html_body.decode()
    assert 'id="strike-heatmap-card"' in html_text
    assert 'id="strike-heatmap-canvas"' in html_text


def test_single_expiry_upgrades_from_term_snap_without_clobbering_primary(tmp_path, monkeypatch):
    from tests.test_web_server_endpoints import asgi_request
    from app import live_fetcher
    from app.latest_snap import snap_path_for, term_snap_path_for

    monkeypatch.setattr(live_fetcher, "_SNAP_DIR", tmp_path)
    monkeypatch.setattr(web_server, "JOURNAL_DIR", tmp_path)

    primary = _live_like_bundle("NIFTY", window="current_week")
    assert len(primary.expiries) == 1
    live_fetcher.publish_snapshot("NIFTY", "current_week", primary)
    assert snap_path_for("NIFTY", tmp_path).exists()

    # Single-expiry note appears when no multi-expiry term snapshot exists yet
    single_hm = build_strike_heatmap_expiry(primary, symbol="NIFTY", metric="net_gex", band_steps=4)
    assert len(single_hm["x_labels"]) == 1
    assert "Single expiry in active snapshot" in single_hm["note"]

    # Publishing term snapshot creates latest_term_snap_NIFTY.pkl without overwriting latest_snap_NIFTY.pkl
    term = _live_like_bundle("NIFTY", window="0dte_to_next_monthly")
    assert len(term.expiries) > 1
    live_fetcher.publish_term_snapshot("NIFTY", term)
    assert term_snap_path_for("NIFTY", tmp_path).exists()

    primary_reloaded = web_server._unpickle_latest_snap("NIFTY", tmp_path)
    assert len(primary_reloaded.expiries) == 1

    async def _fake_single(sym, win):
        return primary

    with patch.object(web_server, "_aload_active_dashboard", side_effect=_fake_single):
        status, _, body = asyncio.run(
            asgi_request("GET", "/api/strike-heatmap?symbol=NIFTY&mode=expiry&metric=net_gex")
        )
        assert status == 200
        data = json.loads(body.decode())
        assert len(data["x_labels"]) == len(term.expiries)
        assert len(data["x_labels"]) > 1

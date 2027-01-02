"""tests/test_web_server_endpoints.py — Comprehensive Integration Tests for FastAPI Web Cockpit.

Validates all 16+ REST and HTML endpoints, payload schemas, 1-click execution,
IST timestamp alignment (+19,800s), and multi-profile popout chart parity.
"""

import asyncio
import json
import re
import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, patch

from web_server import (
    app, _to_ist_chart_timestamp, _fmt_snapshot_as_of, _is_pre_bell_ephemeral,
    _next_session_levels,
)
import config
import web_server
import data.journal.store as journal_store
import sentinel.storage.db as sentinel_db


async def asgi_request(method: str, path: str, body: dict = None, headers: dict = None):
    """Zero-dependency in-memory ASGI caller for FastAPI application testing."""
    clean_path = path.split("?")[0]
    query_str = path.split("?", 1)[1].encode() if "?" in path else b""
    body_bytes = json.dumps(body).encode() if body is not None else b""
    req_headers = {k.lower(): v for k, v in (headers or {}).items()}
    if body is not None and "content-type" not in req_headers:
        req_headers["content-type"] = "application/json"

    scope = {
        "type": "http",
        # spec_version >= 2.4 avoids Starlette FileResponse's disconnect race
        # that cancels streaming before the body is sent (empty HTML in CI).
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method.upper(),
        "path": clean_path,
        "raw_path": clean_path.encode(),
        "query_string": query_str,
        "headers": [[k.encode(), v.encode()] for k, v in req_headers.items()],
        "extensions": {},
    }

    receive_state = {"done": False}

    async def receive():
        if not receive_state["done"]:
            receive_state["done"] = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        # Park until cancelled — do not emit disconnect immediately or newer
        # Starlette FileResponse can cancel mid-stream.
        await asyncio.Future()

    response_headers = {}
    response_body = []
    response_status = [None]

    async def send(message):
        if message["type"] == "http.response.start":
            response_status[0] = message["status"]
            for k, v in message.get("headers", []):
                response_headers[k.decode()] = v.decode()
        elif message["type"] == "http.response.body":
            response_body.append(message.get("body", b""))
        elif message["type"] == "http.response.pathsend":
            # Server-optimized file send; materialize for in-memory tests.
            with open(message["path"], "rb") as fh:
                response_body.append(fh.read())

    await app(scope, receive, send)
    content = b"".join(response_body)
    return response_status[0], response_headers, content


def _seed_ci_dashboard_pickle(symbol: str, journal_dir) -> None:
    """Write a non-DEMO off-market book into a TEMP journal so CI can exercise persistence paths.

    ``/api/status`` ignores ``DEMO-SYNTHETIC`` sources for header spot, so the
    seeded bundle is relabeled ``ci-fixture`` after ``load_dashboard(use_demo)``.
    Also seeds a few Sentinel bars + daily CVD so tape persistence tests work
    without Dhan credentials.

    The fixture book is centred on the demo spot 24,500. It must never reach
    ``data/journal``: the cockpit would serve it as the live book.
    """
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    from app.data_access import load_dashboard
    from app.latest_snap import snap_path_for, write_latest_snap, write_snap_meta
    from sentinel.models import Bar
    from sentinel.storage.db import ensure_sentinel_schema, save_bar, save_daily_cvd

    dash = load_dashboard(window="weekly", use_demo=True, symbol=symbol)
    dash.source = "ci-fixture"
    spot = float(dash.levels.spot or 24500.0)
    dash.day_ohlc = {
        "open": spot - 40.0,
        "high": spot + 60.0,
        "low": spot - 80.0,
        "close": spot,
        "ltp": spot,
    }
    dash.fetched_at = datetime.now(timezone.utc)
    path = snap_path_for(symbol, journal_dir)
    write_latest_snap(path, {"data": dash, "window": "weekly"})
    write_snap_meta(
        symbol,
        fetched_at_epoch=dash.fetched_at.timestamp(),
        window="weekly",
        directory=journal_dir,
    )

    ensure_sentinel_schema()
    inst = f"{symbol.upper()}-FUT"
    # Fixed 10:00 IST on the previous day: always in the past and inside the 09:00-15:40
    # tape window. A "now - 5 min" stamp fails outside market hours.
    ist = timezone(timedelta(hours=5, minutes=30))
    t0 = (datetime.now(ist) - timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    for i in range(5):
        px = spot + i
        save_bar(
            Bar(
                instrument_id=inst,
                timeframe="1m",
                start_ts=t0 + timedelta(minutes=i),
                open=px,
                high=px + 10,
                low=px - 10,
                close=px + 2,
                volume_units=12000,
                volume_lots=180.0,
                buy_vol_est=7000.0,
                sell_vol_est=5000.0,
                delta=2000.0,
                delta_ratio=0.16,
                delta_quality=1.0,
                cvd=2000.0 * (i + 1),
                vwap=px,
                vwap_sigma_1=px + 20,
                vwap_sigma_2=px + 40,
                vwap_lower_1=px - 20,
                vwap_lower_2=px - 40,
                oi=1_000_000,
                delta_oi=500,
            )
        )
    save_daily_cvd(
        {
            "instrument_id": inst,
            "trade_date": datetime.now(timezone.utc).date().isoformat(),
            "closing_cvd": 8000.0,
            "buy_volume": 70000.0,
            "sell_volume": 62000.0,
            "total_volume": 132000.0,
        }
    )


@pytest.fixture(autouse=True)
def fresh_journal_db(tmp_path, monkeypatch):
    """Isolate every write to a temp dir: journal DB, snapshot journal, and Sentinel DB.

    Earlier this seeded ``data/journal/latest_snap_NIFTY.pkl`` and ``data/sentinel.db``
    on every run, so the live cockpit served a 24,500 demo fixture as the market book.
    """
    tmp_db_path = tmp_path / "test_web_journal.db"
    journal_dir = tmp_path / "journal"
    monkeypatch.setattr(journal_store, "_DB_PATH", tmp_db_path)
    monkeypatch.setattr(sentinel_db, "_DB_PATH", tmp_path / "sentinel.db")
    monkeypatch.setattr(web_server, "JOURNAL_DIR", journal_dir)
    monkeypatch.setattr(config, "is_market_open", lambda *args, **kwargs: False)
    journal_store.ensure_schema()
    _seed_ci_dashboard_pickle("NIFTY", journal_dir)
    assert tmp_path in (journal_dir / "x").parents, "test snapshot must stay in tmp_path"
    yield tmp_db_path


def test_cockpit_ladder_net_gex_is_call_minus_put_per_strike():
    """Every ladder row's Net GEX equals call magnitude minus put magnitude at that strike."""
    status, _, content = asyncio.run(asgi_request("GET", "/api/cockpit-data?symbol=NIFTY"))
    assert status == 200
    rows = json.loads(content)["ladder"]
    assert rows
    for r in rows:
        assert r["net_gex"] == pytest.approx(-r["call_gex"] + r["put_gex"], abs=1.0)


def test_get_root_cockpit_html():
    """Verify GET / renders main single-page cockpit app with all 11 tab containers."""
    status, headers, content = asyncio.run(asgi_request("GET", "/"))
    assert status == 200
    assert "text/html" in headers.get("content-type", "")
    html = content.decode("utf-8")
    assert "Cubera GEX Trading Cockpit" in html
    assert 'id="tab-cockpit"' in html
    assert 'id="positioning-headline"' in html
    assert 'id="chop-headline"' in html
    assert 'id="tab-target-engine"' in html
    assert 'id="tab-recommendations"' in html
    assert 'id="tab-sentinel"' in html
    assert 'id="tab-efficiency"' in html
    assert 'id="tab-market-intel"' in html
    assert 'id="tab-analytics"' in html
    assert 'id="tab-journal"' in html
    assert 'id="tab-scorecard"' in html
    assert 'id="tab-ops"' in html
    assert 'id="tab-commentary"' in html
    assert 'id="tab-admin"' in html
    assert 'id="tab-expiry"' in html
    assert 'id="tab-reports"' in html
    assert 'id="orderbook-heatmap-card"' in html
    assert 'id="strike-heatmap-canvas"' in html
    assert 'id="tab-btn-expiry"' not in html

def test_get_status_schema_and_ist_clock():
    """Verify GET /api/status returns valid state and clean IST clock."""
    status, headers, content = asyncio.run(asgi_request("GET", "/api/status?symbol=NIFTY&window=current_week"))
    assert status == 200
    data = json.loads(content)
    assert data["symbol"] == "NIFTY"
    assert "ist_time" in data
    assert re.match(r"^\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2} IST$", data["ist_time"])
    assert not data["ist_time"].endswith(" IST IST")
    assert "spot" in data
    assert "is_market_open" in data
    assert "session_phase" in data
    assert "is_morning_briefing" in data
    assert "pre_market" in data


def test_get_indices():
    """Verify GET /api/indices returns benchmark indices list."""
    status, headers, content = asyncio.run(asgi_request("GET", "/api/indices"))
    assert status == 200
    data = json.loads(content)
    assert isinstance(data, list)
    symbols = [idx["symbol"] for idx in data]
    assert "NIFTY" in symbols
    assert "BANKNIFTY" in symbols


def test_get_cockpit_data_levels_and_tape():
    """Verify GET /api/cockpit-data returns GEX levels, spot, and tape alerts."""
    status, headers, content = asyncio.run(asgi_request("GET", "/api/cockpit-data?symbol=NIFTY&window=current_week"))
    assert status == 200
    data = json.loads(content)
    assert "spot" in data
    assert "chain_spot" in data
    assert "spot_source" in data
    assert float(data["chain_spot"] or 0) > 0 or float(data["spot"] or 0) == 0
    assert "kpis" in data
    assert "call_wall" in data["kpis"]
    assert "put_wall" in data["kpis"]
    assert "gamma_flip" in data["kpis"]
    assert data["kpis"]["gamma_flip"]["val"] > 0
    assert "max_pain" in data["kpis"]
    assert "directional_bias" in data["kpis"]
    assert "direction_confluence" in data
    assert "verdict" in data["direction_confluence"]
    assert "cells" in data["direction_confluence"]
    assert len(data["direction_confluence"]["cells"]) >= 8
    assert "gamma_blast" in data
    assert "participant_holdings" in data
    assert "dealer_sign_hint" not in data["participant_holdings"]
    assert "value_area" in data
    assert isinstance(data["value_area"].get("text"), str)
    assert "crossover_watch" in data
    assert len(data["crossover_watch"]["anchors"]) == 2
    assert "magnet_path" in data
    assert "strike_doi" in data
    assert "prior_marks" in data
    assert "futures_state" in data
    joined = json.dumps(data["crossover_watch"]).lower()
    assert "pin" not in joined
    assert "blast" not in joined
    if data["futures_state"]:
        assert "bias" not in data["futures_state"]
        assert "arrow" not in data["futures_state"]["state"].lower()
    assert "ladder" in data
    # ATM ±6 plus walls/magnet/max-pain so key GEX levels stay on-chart
    assert len(data["ladder"]) >= 11
    assert "is_max_pain" in data["ladder"][0]
    assert "is_magnet" in data["ladder"][0]
    assert "is_gamma_flip" in data["ladder"][0]
    assert any(r["is_gamma_flip"] for r in data["ladder"])
    # Near-book can expire overnight (walls null) — only require wall flags when walls exist.
    cw = (data["kpis"].get("call_wall") or {}).get("val")
    pw = (data["kpis"].get("put_wall") or {}).get("val")
    if cw or pw:
        assert any(r.get("is_call_wall") or r.get("is_put_wall") for r in data["ladder"])
    assert "orderflow_alerts" in data
    assert "strike_step" in data
    assert data["strike_step"] > 0
    assert "market_alert" in data
    assert "pre_market" in data
    assert "cockpit_recommendations" in data
    assert "pinned_count" in data
    assert "fresh_count" in data
    assert "total_cockpit_cards" in data
    assert data["total_cockpit_cards"] == data["pinned_count"] + data["fresh_count"]
    assert data["structures"]["bucket"] in ("calm", "wild", "mid")
    assert data["structures"]["candidates"]
    assert "name" in data["structures"]["candidates"][0]
    assert "legs" in data["structures"]["candidates"][0]
    assert "standing_oi" in data
    assert "available" in data["standing_oi"]
    assert "is_put_oi" in data["ladder"][0]
    assert "is_call_oi" in data["ladder"][0]
    if data["standing_oi"]["available"]:
        assert data["standing_oi"]["put_centre"] > 0
        assert data["standing_oi"]["call_centre"] > 0
        assert any(r["is_put_oi"] for r in data["ladder"])
        assert any(r["is_call_oi"] for r in data["ladder"])
    assert re.match(r"^\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2} IST$", data["as_of_time"] or "")
    assert "snapshot_as_of" in data
    now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    tape_dt = datetime.strptime(data["as_of_time"], "%d-%m-%Y %H:%M:%S IST").replace(tzinfo=now_ist.tzinfo)
    assert abs((now_ist - tape_dt).total_seconds()) < 30, data["as_of_time"]


def test_fmt_snapshot_as_of_always_includes_the_date():
    """Oct 2 21:15 UTC is 03-10-2026 02:45 IST. A same-day print keeps its date too."""
    fetched = datetime(2026, 10, 2, 21, 15, 2, tzinfo=timezone.utc)
    now = datetime(2026, 10, 23, 9, 3, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert _fmt_snapshot_as_of(fetched, now) == "03-10-2026 02:45:02 IST"
    same_day = datetime(2026, 10, 23, 3, 45, 2, tzinfo=timezone.utc)
    assert _fmt_snapshot_as_of(same_day, now) == "23-10-2026 09:15:02 IST"


def test_pre_bell_flag_window():
    ist = timezone(timedelta(hours=5, minutes=30))
    assert not _is_pre_bell_ephemeral(datetime(2026, 10, 23, 7, 0, tzinfo=ist), "PRE_MARKET_SETUP", {})
    assert _is_pre_bell_ephemeral(datetime(2026, 10, 23, 9, 0, tzinfo=ist), "PRE_MARKET_ENTRY", {})
    assert _is_pre_bell_ephemeral(datetime(2026, 10, 23, 9, 3, tzinfo=ist), "PRE_MARKET_ENTRY", {})
    assert _is_pre_bell_ephemeral(datetime(2026, 10, 23, 9, 20, tzinfo=ist), "REGULAR_SESSION", {})
    assert not _is_pre_bell_ephemeral(datetime(2026, 10, 23, 9, 23, tzinfo=ist), "REGULAR_SESSION", {})
    assert not _is_pre_bell_ephemeral(datetime(2026, 10, 23, 10, 0, tzinfo=ist), "REGULAR_SESSION", {})
    assert not _is_pre_bell_ephemeral(datetime(2026, 10, 23, 16, 30, tzinfo=ist), "OFF_HOURS", {})
    # Muhurat Sunday uses the afternoon clock — not the weekday gate.
    assert _is_pre_bell_ephemeral(datetime(2026, 11, 8, 14, 5, tzinfo=ist), "PRE_MARKET_ENTRY", {})
    assert _is_pre_bell_ephemeral(datetime(2026, 11, 8, 14, 20, tzinfo=ist), "REGULAR_SESSION", {})
    assert not _is_pre_bell_ephemeral(datetime(2026, 11, 8, 14, 30, tzinfo=ist), "REGULAR_SESSION", {})


def test_pcr_headline_is_the_full_expiry_and_the_band_is_the_caption():
    from web_server import _extract_active_pcr, _pcr_caption, _pcr_mix_label

    class Levels:
        pcr_oi = 1.13
        pcr_near = 0.96
        expiry_window = "current_week"

    class Dash:
        levels = Levels()

    assert _extract_active_pcr(Dash()) == 1.13
    assert _pcr_caption(Dash()) == "21 strikes around spot 0.96"
    assert _pcr_mix_label(1.13) == "Mixed open interest"
    assert _extract_active_pcr(None) is None
    assert _pcr_mix_label(None) == "Open interest unavailable"

    class Wide:
        pcr_oi = 1.13
        pcr_near = 1.13
        expiry_window = "all"

    class WideDash:
        levels = Wide()

    assert _pcr_caption(WideDash()) == "All strikes in the selected window"


def test_pcr_near_alone_is_never_the_headline():
    """Near-band PCR is caption-only. Missing pcr_oi stays missing."""
    from web_server import _extract_active_pcr, _pcr_caption

    class Levels:
        pcr_oi = None
        pcr = None
        pcr_near = 0.96
        expiry_window = "current_week"

    class Dash:
        levels = Levels()
        contracts = None
        oi_volume = {"pcr_oi": 1.5}

    assert _extract_active_pcr(Dash()) is None
    assert _pcr_caption(Dash()) == "21 strikes around spot 0.96"


def test_missing_atm_iv_is_not_replaced_by_vix_or_fourteen_percent():
    from web_server import _extract_active_atm_iv

    class Levels:
        atm_iv = None
        spot = 23000.0

    class Dash:
        levels = Levels()
        contracts = None
        india_vix = {"last": 14.04}

    assert _extract_active_atm_iv(None) is None
    assert _extract_active_atm_iv(Dash()) is None


def test_standing_oi_centre_matches_the_hand_check():
    from web_server import _standing_oi

    class Dash:
        oi_strikes = [
            {"strike": 23900, "put_oi": 300, "call_oi": 10},
            {"strike": 24000, "put_oi": 100, "call_oi": 100},
            {"strike": 24100, "put_oi": 0, "call_oi": 500},
            {"strike": 25000, "put_oi": 9999, "call_oi": 0},
        ]
        contracts = None

    pack = _standing_oi(Dash(), spot=24000, band_pts=200)
    assert pack["available"] is True
    assert pack["put_centre"] == 23925.0
    assert abs(pack["call_centre"] - 24080.3) < 0.1
    assert pack["put_top"] == 23900.0
    assert pack["call_top"] == 24100.0


def test_standing_oi_says_when_the_snapshot_has_no_open_interest():
    from web_server import _standing_oi

    class Dash:
        oi_strikes = None
        contracts = None

    pack = _standing_oi(Dash(), spot=24000, band_pts=200)
    assert pack["available"] is False
    assert pack["put_centre"] is None
    assert "No per-strike" in pack["note"]


def test_cockpit_structure_calm_short_strangle_at_walls(monkeypatch):
    from web_server import _concentration_structures

    monkeypatch.setattr("app.intraday_features.structure_vol_regime", lambda data: "calm")

    class Levels:
        spot, call_wall, put_wall = 22600, 22700, 22500

    class Dash:
        levels = Levels()
        expiries = []
        view = None

    class Idx:
        lot_size = 65
        strike_step = 50

    pack = _concentration_structures(Dash(), Idx())
    assert pack["bucket"] == "calm"
    assert "strangle" in pack["candidates"][0]["name"].lower()
    sells = {leg["right"]: leg["strike"] for leg in pack["candidates"][0]["legs"] if leg["action"] == "SELL"}
    assert sells["CE"] == 22700  # sell the call wall
    assert sells["PE"] == 22500  # sell the put wall
    # Defined-risk companion keeps shorts one step outside the walls.
    assert len(pack["candidates"]) >= 2
    assert "condor" in pack["candidates"][1]["name"].lower()
    ic_sells = {leg["right"]: leg["strike"] for leg in pack["candidates"][1]["legs"] if leg["action"] == "SELL"}
    assert ic_sells["CE"] == 22750
    assert ic_sells["PE"] == 22450


def test_cockpit_recommendations_pinned_and_fresh_setups():
    """Verify Cockpit recommendations include dual-pipeline pinned and fresh setups."""
    status, headers, content = asyncio.run(asgi_request("GET", "/api/cockpit-data?symbol=NIFTY&window=current_week"))
    assert status == 200
    data = json.loads(content)
    assert isinstance(data["cockpit_recommendations"], list)
    assert isinstance(data["pinned_count"], int)
    assert isinstance(data["fresh_count"], int)
    assert data["pinned_count"] >= 0
    assert data["fresh_count"] >= 0
    for card in data["cockpit_recommendations"]:
        assert "rec_id" in card
        assert "side" in card
        assert "strike" in card
        assert "quality_score" in card
        assert "is_pinned" in card
        assert "is_fresh" in card
        # Ensure expandable details payload fields are present or populated
        assert "current_ltp" in card or "entry_ltp" in card
        assert "spot_invalidation" in card
        assert "target_1" in card


def test_target_engine_candidate_structures_table():
    """Verify GET /api/target-engine returns confluence score and candidate structures."""
    status, headers, content = asyncio.run(asgi_request("GET", "/api/target-engine?symbol=NIFTY&window=current_week"))
    assert status == 200
    data = json.loads(content)
    assert "dial" in data
    assert "targets" in data
    assert "candidates" in data
    # Candidate structures must provide actionable option trade setups
    assert isinstance(data["candidates"], list)
    if data["candidates"]:
        first = data["candidates"][0]
        assert "strike" in first
        assert "target_1" in first
        assert "stop_loss" in first


def test_target_engine_reprice_calculator():
    """Verify POST /api/target-engine/reprice refuses theo entry without a live LTP/IV."""
    payload = {
        "symbol": "NIFTY",
        "spot": 24500.0,
        "dte": 3.0,
        "vol_shift": 0.02,
        "time_decay_pct": 0.25,
        "scenario": "bull",
        "rate": 0.07,
    }
    status, headers, content = asyncio.run(asgi_request("POST", "/api/target-engine/reprice", body=payload))
    assert status == 200
    data = json.loads(content)
    assert "contract" in data
    # Hardened path: no live premium/IV → error (never invent 0.135 IV or theo fill).
    if data.get("error"):
        assert data["error"] in ("market_ltp_unavailable", "implied_vol_unavailable")
        return
    assert "base_fut" in data
    assert "greeks" in data
    assert "p_theo_curr" in data


def test_recommendations_and_1click_execution():
    """Verify GET /api/recommendations and POST /api/recommendations/execute.

    The GET leg is forced into off-market mode to avoid SQLite write-lock
    contention from background GEX/persist threads that generate_trade_recommendations
    spawns during live market hours — making the test deterministic at any time of day.
    The 1-click execution POST is market-state independent and always runs live.
    """
    # Force off-market path: fast, deterministic, no background thread spawning
    with patch("config.is_market_open", return_value=False):
        status, headers, content = asyncio.run(
            asgi_request("GET", "/api/recommendations?symbol=NIFTY&window=current_week&capital=500000&risk=1.5")
        )
    assert status == 200
    rec_data = json.loads(content)
    # Off-market path returns is_market_closed=True with closed_notice; live path returns higher_conviction
    assert "is_market_closed" in rec_data or "higher_conviction" in rec_data or "trade_setups" in rec_data
    assert "tactical_tier" in rec_data
    assert isinstance(rec_data["effectiveness_summary"]["total_tracked"], int)
    # 26-Nov: evidence block (resolved-only win rates) for the Trade Recs strip
    assert "trade_recs" in rec_data["evidence"] and "sentinel" in rec_data["evidence"]
    assert rec_data["evidence"]["trade_recs"].get("min_n") == 30
    assert rec_data["effectiveness_summary"]["avg_realized_rr"] is None or isinstance(
        rec_data["effectiveness_summary"]["avg_realized_rr"], (int, float)
    )

    # Execute 1-click paper trade execution (always live, market-state independent)
    exec_payload = {
        "rec_id": "REC_NIFTY_TEST_SPREAD",
        "symbol": "NIFTY",
        "strike": 24500.0,
        "side": "CE",
        "lots": 2,
        "ltp": 85.5,
        "strategy_name": "⚡ Bull Call Spread",
        "spot": 24500.0,
        "expiry": "2026-11-18",
        "regime": "MOMENTUM_BULL",
    }
    exec_status, _, exec_content = asyncio.run(
        asgi_request("POST", "/api/recommendations/execute", body=exec_payload)
    )
    assert exec_status == 200
    exec_res = json.loads(exec_content)
    assert exec_res["status"] == "success"
    assert "trade_id" in exec_res

    # Assert persisted in SQLite journal store
    open_trades = journal_store.list_open_trades(symbol="NIFTY")
    assert len(open_trades) == 1
    trade = open_trades[0]
    assert trade.trade_id == exec_res["trade_id"]
    assert trade.strategy_name == "⚡ Bull Call Spread"


def test_recommendations_live_tactical_tier():
    """Verify GET /api/recommendations returns tactical_tier in live session."""
    from analytics.trade_ideas import RecommendationBatch, TradeIdea
    mock_batch = RecommendationBatch(
        symbol="NIFTY",
        spot=24500.0,
        session_vwap=24500.0,
        call_wall=24600.0,
        put_wall=24400.0,
        gamma_flip=24500.0,
        directional_bias_score=0.0,
        bias_regime="Neutral",
        tactical_ce_recommendations=[
            TradeIdea(
                symbol="NIFTY",
                side="CE",
                play_type="0DTE Vanna-Charm Theta Compression",
                play_badge="VANNA-CHARM",
                strike=24500.0,
                option_symbol="NIFTY 24500 CE",
                current_ltp=80.0,
                delta_approx=0.30,
                entry_trigger="Theta decay pin",
                spot_invalidation=24400.0,
                spot_invalidation_text="Below put wall",
                target_1=110.0,
                target_1_spot=24550.0,
                target_2=130.0,
                target_2_spot=24600.0,
                stop_loss=60.0,
                risk_reward_ratio="1 : 1.5",
                quality_score=72,
                conviction_label="TACTICAL OPPORTUNITY (Grade B+)",
                conviction_color="var(--spark)",
                rationale="Tactical theta compression near gamma flip",
            )
        ],
        ce_tactical_active=True,
    )
    with patch("config.is_market_open", return_value=True), patch("web_server._latest_rec_batch", return_value=mock_batch):
        status, _, content = asyncio.run(
            asgi_request("GET", "/api/recommendations?symbol=NIFTY&window=current_week&capital=500000&risk=1.5")
        )
    assert status == 200
    rec_data = json.loads(content)
    assert "tactical_tier" in rec_data
    assert "ce_clusters" in rec_data["tactical_tier"]
    assert len(rec_data["tactical_tier"]["ce_clusters"]) == 1
    assert rec_data["ce_tactical_active"] is True


def test_sentinel_tape_ist_timestamps_and_series():
    """Verify GET /api/sentinel-tape returns bars with IST-shifted timestamps and EMA series."""
    status, headers, content = asyncio.run(asgi_request("GET", "/api/sentinel-tape?symbol=NIFTY&timeframe=1m"))
    assert status == 200
    data = json.loads(content)
    assert "bars" in data
    assert "candles" in data
    assert "cvd" in data
    assert "ema9" in data
    assert "ema21" in data
    assert "daily_suite" in data
    assert "block_tape" in data

    if data["bars"]:
        # Verify timestamps are shifted by +19,800s so UTC formatter outputs IST market hours (09:15 - 15:30)
        first_bar = data["bars"][0]
        last_bar = data["bars"][-1]
        dt_last = datetime.fromtimestamp(last_bar["time"], tz=timezone.utc)
        # Session close at 15:30 IST renders as 15:30:00 UTC
        assert dt_last.hour in range(9, 16)


def test_options_analytics_kpi_and_smile():
    """Verify GET /api/options-analytics returns 6 KPI cards and IV smile curve."""
    status, headers, content = asyncio.run(asgi_request("GET", "/api/options-analytics?symbol=NIFTY"))
    assert status == 200
    data = json.loads(content)
    assert "kpis" in data
    assert "iv_skew_curve" in data
    assert "buildup_matrix" in data
    assert "bias_rows" in data
    assert "location_alerts" in data
    mon = data["parity_monitor"]
    assert isinstance(mon["deviations"], list)
    assert isinstance(mon["alerted"], bool)
    assert isinstance(mon["summary"], str)
    # Premium-bloat research card payload (Options Analytics)
    pb = data["premium_bloat"]
    assert pb["research"] is True
    assert pb["claim_ok"] is False
    assert "disclaimer" in pb
    assert "levels" in pb
    text = content.decode()
    assert "23,148" not in text
    assert "Synthetic Spot" not in text
    assert "Box Spread" not in text


def test_options_analytics_html_has_premium_bloat_card():
    from pathlib import Path
    status, _, content = asyncio.run(asgi_request("GET", "/"))
    assert status == 200
    html = content.decode()
    assert 'id="premium-bloat-card"' in html
    assert 'id="premium-bloat-body"' in html
    js = Path(__file__).resolve().parents[1].joinpath("app/static/js/cockpit.js").read_text()
    assert "renderPremiumBloat" in js


def test_journal_and_scorecard():
    """Verify GET /api/journal and GET /api/scorecard endpoints."""
    j_status, _, j_content = asyncio.run(asgi_request("GET", "/api/journal"))
    assert j_status == 200
    j_data = json.loads(j_content)
    assert "open_positions" in j_data
    assert "risk_hud" in j_data

    s_status, _, s_content = asyncio.run(asgi_request("GET", "/api/scorecard"))
    assert s_status == 200
    s_data = json.loads(s_content)
    assert "kpis" in s_data
    assert "equity_curve" in s_data
    assert "strategy_breakdown" in s_data
    assert "sentinel_outcomes" in s_data


def test_sentinel_signals_endpoint_and_alert_audio_controls():
    """Verify /api/sentinel/signals endpoint, classification, gain-node AudioParam safety, and race guards."""
    # 1. Test /api/sentinel/signals and /api/sentinel-signals endpoints
    for route in ("/api/sentinel/signals?symbol=NIFTY", "/api/sentinel-signals?symbol=NIFTY"):
        status, headers, content = asyncio.run(asgi_request("GET", route))
        assert status == 200
        data = json.loads(content)
        assert data["symbol"] == "NIFTY"
        assert "signals" in data
        assert isinstance(data["signals"], list)
        for s in data["signals"]:
            assert "event_id" in s
            assert "category" in s
            assert "bias" in s
            assert "type" in s

    # 2. Test Cockpit Dash Orderflow alerts contain event_id
    status, _, c_content = asyncio.run(asgi_request("GET", "/api/cockpit-data?symbol=NIFTY"))
    assert status == 200
    c_data = json.loads(c_content)
    assert "orderflow_alerts" in c_data
    for a in c_data["orderflow_alerts"]:
        assert "event_id" in a

    # 3. Test index.html contains sentinel audio toggle and audition buttons
    idx_status, _, idx_content = asyncio.run(asgi_request("GET", "/"))
    assert idx_status == 200
    html = idx_content.decode()
    assert 'id="sidebar-audio-toggle"' in html
    assert "testSentinelBullishSound" in html
    assert "testSentinelBearishSound" in html
    assert "testTwinTempleBell" in html
    assert "previewGammaBlastHeartbeat" in html
    assert "previewGammaBlastSiren" in html
    assert "stopGammaBlastPreview" in html
    assert 'id="gb-preview-heartbeat"' in html
    assert 'id="gb-preview-siren"' in html
    assert 'id="sidebar-sentinel-sound-toggle"' not in html
    assert 'id="sidebar-alert-bell-toggle"' not in html
    assert 'id="sidebar-chimes-toggle"' not in html
    assert 'id="sentinel-sound-toggle-btn"' not in html
    assert 'id="cockpit-sentinel-sound-btn"' not in html
    assert 'id="alert-bell-toggle-btn"' not in html

    # 4. Test cockpit.js logic for direction classification, AudioParam safety, and symbol isolation
    js_status, _, js_content = asyncio.run(asgi_request("GET", "/static/js/cockpit.js"))
    assert js_status == 200
    js = js_content.decode()

    # Audio synthesizers exist
    assert "playSentinelBullishSound" in js
    assert "playSentinelBearishSound" in js
    assert "toggleAudio" in js
    assert "setAllAudioEnabled" in js
    assert "processSentinelSignals" in js
    assert "pollSentinelSignals" in js
    assert "playTwinTempleBell" in js
    assert "playIndiaTempleBell" in js
    assert "playStrikeSrWhistle" in js
    assert "testStrikeSrWhistle" in js
    # Bugbot: suspended AudioContext must queue, not burn ALERT_BELL_COOLDOWN_MS silent.
    assert "pendingStrikeSrWhistle" in js
    assert "pendingStrikeSrWhistleTime" in js
    assert "if (playStrikeSrWhistle())" in js
    assert "isStrikeSrRecommendationAlert" in js
    assert "pollWallChaseWatch" in js
    assert "processWallChaseWatches" in js
    assert "testTwinTempleBell" in js
    assert "/api/wall-chase-watch" in js
    assert "ALERT_BELL_COOLDOWN_MS" in js
    assert "WALL_CHASE_BELL_COOLDOWN_MS" in js
    # Must not ring on every scenario flap (20 Nov noise) — enter-WATCH gated
    assert "enteringWatch" in js
    assert 'stance === "CALL WATCH"' in js
    # Gamma-blast audition + live COILING/ACTIVE wiring (heartbeat + engine rev)
    assert "previewGammaBlastHeartbeat" in js
    assert "previewGammaBlastSiren" in js
    assert "stopGammaBlastPreview" in js
    assert "startGammaBlastHeartbeat" in js
    assert "startGammaBlastSiren" in js
    assert "BLAST_SIREN_MAX_GAIN" in js
    assert "setGammaBlastSirenIntensity" in js
    assert "syncGammaBlastAudio" in js
    assert "computeBlastSirenIntensity" in js
    assert "stopGammaBlastAudio" in js
    assert 'blastAudioMode === "coiling"' in js
    assert 'blastAudioMode === "active"' in js
    assert "syncGammaBlastAudio(data.gamma_blast" in js or "syncGammaBlastAudio(gb," in js
    assert "syncGammaBlastAudio(state.lastCockpitDash.gamma_blast" in js
    # Gate-faithful COIL / BLAST / IGNITION chips (never PIN → BLAST)
    assert "describeBlastAudioArm" in js
    assert "blastQuietBlockReason" in js
    assert "syncGammaBlastAudioChip" in js
    assert "renderGammaBlastDeskStrip" in js
    assert 'label: "COIL"' in js
    assert 'label: "BLAST"' in js
    assert 'label: "IGNITION"' in js or 'uiMode = "ignition"' in js
    assert "desk cross ≠ expansion ACTIVE" in js
    assert "concentration map — not expansion" in js
    assert "gamma-blast-audio-chip" in html
    assert "gamma-blast-desk-strip" in html
    assert "blastSignalTrusted(gb)" in js
    assert "blastImminentCoil(gb)" in js
    # PIN/COMPRESS must not map to BLAST label via badge alone
    assert "quiet · PIN/COMPRESS" in js
    # Car-rev synth (not the retired dual-tone siren)
    assert "Car-revving engine" in js or "engine rev" in js
    assert "idleHz" in js or "const idleHz = 58" in js
    assert "58 + clamped * 152" in js
    assert "baseFreqs = [620, 780]" not in js
    assert "lfo.frequency.setValueAtTime(0.45" not in js
    assert "if (!enabled) stopGammaBlastAudio()" in js

    # Gain node AudioParam bug verification: must target .gain AudioParam, not GainNode directly
    assert "g3Sub.gain.linearRampToValueAtTime" in js
    assert "g3Sub.gain.exponentialRampToValueAtTime" in js
    assert "g3Sub.linearRampToValueAtTime" not in js
    assert "g3Sub.exponentialRampToValueAtTime" not in js

    # Direction logic: EXHAUSTION_UP must be classified by category/bias, not type containing UP/DOWN
    assert 'type.includes("UP")' not in js
    assert 'type.includes("DOWN")' not in js
    assert 'cat.includes("BULL") || bias === "LONG"' in js
    assert 'cat.includes("BEAR") || bias === "SHORT"' in js

    # Audition buttons force audio even if muted
    assert "playSentinelBullishSound(true)" in js
    assert "playSentinelBearishSound(true)" in js
    assert "function playSentinelBullishSound(force = false)" in js
    assert "function playSentinelBearishSound(force = false)" in js

    # Active browser session guard: play live sounds, never queue/backlog stale sounds while suspended
    assert "pendingSentinelAlerts" not in js
    assert 'ctx.state === "suspended"' in js
    assert "idx * 1100" not in js
    assert "isLiveAttentionSignal" in js
    assert "SENTINEL_SOUND_MAX_AGE_MS" in js
    assert "clearPendingSentinelSounds" in js
    assert "priorSeenCount <= 0 && newSignals.length > 1" in js
    assert "newSignals[0]" in js
    assert "lastSentinelSoundEventId" in js
    assert "s.ts" in js

    # Empty book initialization & symbol/window race protection
    assert "state.sentinelInitialized" in js
    assert "function isStaleRequest(" in js
    assert "function requestContext(" in js
    assert "markStaleReload(\"sentinelTape\")" in js

    # Lightweight poller carries unix ts so the client can drop stale backlog
    status, _, sig_content = asyncio.run(asgi_request("GET", "/api/sentinel-signals?symbol=NIFTY"))
    assert status == 200
    sig_data = json.loads(sig_content)
    for s in sig_data["signals"]:
        assert "ts" in s


def test_effectiveness_empty_sample_has_no_stand_in_rates(monkeypatch):
    """A zero-count journal must not invent hit rates or a 1:2.8 payoff."""
    from data.journal import recommendations_store as store

    class _Cur:
        def __init__(self, sql):
            self.sql = sql

        def fetchone(self):
            if "AVG" in self.sql:
                return (None,)
            return (0,)

    class _Conn:
        def execute(self, sql, params=()):
            return _Cur(sql)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(store, "ensure_schema", lambda: None)
    monkeypatch.setattr(store, "_get_read_conn", lambda: _Conn())
    rows = store.get_strategy_effectiveness_metrics("NIFTY")
    assert rows
    assert all(row["total"] == 0 and row["avg_rr"] is None for row in rows)
    summary = store.summarize_effectiveness(rows)
    assert summary["total_tracked"] == 0
    assert summary["target_hit_rate"] == 0.0
    assert summary["avg_realized_rr"] is None


def test_effectiveness_reads_realized_rr_from_ml_features(monkeypatch):
    """AVG(realized_rr) is on ml_features_dataset. recommendation_records has no such column."""
    from data.journal import recommendations_store as store

    seen = []

    class _Cur:
        def __init__(self, sql):
            self.sql = sql

        def fetchone(self):
            if "AVG" in self.sql:
                return (1.5,)
            return (2,)

    class _Conn:
        def execute(self, sql, params=()):
            seen.append((sql, params))
            return _Cur(sql)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(store, "ensure_schema", lambda: None)
    monkeypatch.setattr(store, "_get_read_conn", lambda: _Conn())
    rows = store.get_strategy_effectiveness_metrics("NIFTY")
    avg_sql = [sql for sql, _params in seen if "AVG" in sql]
    assert avg_sql
    assert all("ml_features_dataset" in sql for sql in avg_sql)
    assert all("recommendation_records" not in sql for sql in avg_sql)
    assert rows[0]["avg_rr"] == 1.5


def test_commentary_eval_does_not_stack_threads(monkeypatch):
    import web_server

    started = []

    class _Hold:
        def __init__(self, target=None, name=None, daemon=None):
            started.append(name)
            self._target = target

        def start(self):
            return None

    monkeypatch.setattr(web_server, "_COMMENTARY_LOCK", __import__("threading").Lock())
    import threading as _threading
    monkeypatch.setattr(_threading, "Thread", _Hold)

    web_server._kick_commentary_eval("NIFTY", object())
    web_server._kick_commentary_eval("NIFTY", object())
    assert started == ["commentary-eval"]
    web_server._COMMENTARY_LOCK.release()


def test_worker_wait_returns_when_the_pool_task_overruns():
    import concurrent.futures
    from app.data_access import _wait_worker

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(lambda: __import__("time").sleep(2))
        assert _wait_worker(fut, 0.05, "slow chain") is None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def test_missing_option_premium_is_not_invented(monkeypatch):
    from data.journal.recommendations_store import resolve_live_option_ltp

    monkeypatch.setattr(
        "app.spot_ticker.get_option_ws_quote",
        lambda *a, **k: None,
    )
    assert resolve_live_option_ltp("NIFTY", 24500.0, "CE", "NIFTY 24500 CE", {}) is None
    assert resolve_live_option_ltp(
        "NIFTY", 24500.0, "CE", "NIFTY 24500 CE", {"NIFTY 24500 CE": 120.5},
    ) == 120.5


def test_paper_structure_refuses_when_a_leg_has_no_last_price(monkeypatch):
    """Missing chain last prices stay unbooked. Premium is not invented from width."""

    class _Levels:
        spot = 24000.0
        call_wall = 24100.0
        put_wall = 23900.0
        flip = 24000.0
        max_pain = 24000.0

    class _Dash:
        levels = _Levels()
        contracts = None
        view = None

    async def _load(sym, win):
        return _Dash()

    monkeypatch.setattr("web_server._aload_active_dashboard", _load)
    monkeypatch.setattr(
        "web_server._concentration_structures",
        lambda dash, idx, bias_score=0, sentinel_signals=None: {
            "bucket": "middle",
            "candidates": [{
                "name": "Call credit",
                "legs": [{"action": "SELL", "right": "CE", "strike": 24100}],
                "exit_by": "",
            }],
        },
    )
    monkeypatch.setattr(
        "web_server._compute_active_directional_bias",
        lambda dash, sym: type("Bias", (), {"score": 0.0})(),
    )
    status, _, content = asyncio.run(asgi_request(
        "POST",
        "/api/journal/paper-structure",
        body={"symbol": "NIFTY", "window": "weekly", "variant": 0},
    ))
    assert status == 409
    assert b"Nothing was booked" in content


def test_ops_calendar_timeline_windows():
    """Verify GET /api/ops-calendar returns a clock-aware session timeline."""
    status, headers, content = asyncio.run(asgi_request("GET", "/api/ops-calendar"))
    assert status == 200
    data = json.loads(content)
    assert "timeline_windows" in data
    assert len(data["timeline_windows"]) >= 9
    assert data["timeline_windows"][0]["status"] in {"ACTIVE", "COMPLETED", "UPCOMING", "CLOSED"}
    assert "timeline_title" in data
    assert "session_kind" in data
    assert "resilience" in data


def test_standalone_popout_chart_all_profiles():
    """Verify GET /chart/sentinel renders all 4 profiles (Full, Pure, CVD, Trend)."""
    for prof in ["Full", "Pure", "CVD", "Trend"]:
        status, headers, content = asyncio.run(
            asgi_request("GET", f"/chart/sentinel?symbol=NIFTY&timeframe=1m&profile={prof}")
        )
        assert status == 200
        assert "text/html" in headers.get("content-type", "")
        html = content.decode("utf-8")
        assert f'data-profile="{prof}"' in html
        assert "switchProfile(" in html
        assert "candleSeries" in html
        assert "vwapSeries" in html
        assert "ema9Series" in html
        assert "cvdSeries" in html
        assert "popout-time" in html


# ==============================================================================
# RULE OF SINGLE TIMEZONE AUTHORITY (IST ONLY)
# ==============================================================================
class TestSingleTimezoneAuthority:
    """Verifies all timestamps across endpoints and charts conform strictly to IST (UTC+05:30)."""

    def test_to_ist_chart_timestamp_conversion(self):
        """Verify _to_ist_chart_timestamp applies the +19,800s shift to match IST calendar hours."""
        # 1. Aware datetime at 15:30 IST (+05:30)
        dt_close_ist = datetime(2026, 10, 16, 15, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        ts_close = _to_ist_chart_timestamp(dt_close_ist)
        # When formatted using UTC (Lightweight Charts' internal renderer), it displays 15:30:00
        readable_close = datetime.fromtimestamp(ts_close, tz=timezone.utc).strftime("%H:%M:%S")
        assert readable_close == "15:30:00"

        # 2. Aware datetime at 09:15 IST (+05:30)
        dt_open_ist = datetime(2026, 10, 16, 9, 15, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        ts_open = _to_ist_chart_timestamp(dt_open_ist)
        readable_open = datetime.fromtimestamp(ts_open, tz=timezone.utc).strftime("%H:%M:%S")
        assert readable_open == "09:15:00"

        # 3. Naive datetime at 09:15
        dt_naive = datetime(2026, 10, 16, 9, 15)
        ts_naive = _to_ist_chart_timestamp(dt_naive)
        readable_naive = datetime.fromtimestamp(ts_naive, tz=timezone.utc).strftime("%H:%M:%S")
        assert readable_naive == "09:15:00"

        # 4. ISO string with +05:30
        ts_str = _to_ist_chart_timestamp("2026-10-16T15:30:00+05:30")
        readable_str = datetime.fromtimestamp(ts_str, tz=timezone.utc).strftime("%H:%M:%S")
        assert readable_str == "15:30:00"

    def test_api_status_ist_clock_format(self):
        """Verify GET /api/status ist_time is DD-MM-YYYY HH:MM:SS IST, with no double-IST or offset."""
        status, _, content = asyncio.run(asgi_request("GET", "/api/status?symbol=NIFTY"))
        assert status == 200
        data = json.loads(content)
        ist_time = data.get("ist_time", "")
        assert re.match(r"^\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2} IST$", ist_time), f"Invalid clock format: {ist_time}"
        assert not ist_time.endswith(" IST IST")
        assert "+" not in ist_time

    def test_sentinel_signals_and_tape_ist_timestamps(self):
        """Verify Sentinel signals, block tape, and candlestick bars conform to IST formatting."""
        status, _, content = asyncio.run(asgi_request("GET", "/api/sentinel-tape?symbol=NIFTY&timeframe=1m"))
        assert status == 200
        data = json.loads(content)

        # Check signals: must end with ' IST' and not contain double IST
        signals = data.get("signals", [])
        for s in signals[:5]:
            t_str = s.get("time", "")
            assert t_str.endswith(" IST"), f"Signal time missing IST: {t_str}"
            assert not t_str.endswith(" IST IST"), f"Signal time double IST: {t_str}"

        # Check block tape: must be 'HH:MM:SS' format
        tape = data.get("block_tape", [])
        for t in tape[:5]:
            t_str = t.get("time", "")
            assert re.match(r"^\d{2}-\d{2}-\d{4} \d{2}:\d{2}:\d{2} IST$", t_str), f"Invalid tape time: {t_str}"

        # Check candlestick bars: all bars must fall within Indian market hours (09:15 - 15:30)
        bars = data.get("bars", [])
        for b in bars:
            dt_bar = datetime.fromtimestamp(b["time"], tz=timezone.utc)
            assert dt_bar.hour in range(9, 16), f"Bar outside market hours: {dt_bar}"


# ==============================================================================
# RULE OF ZERO SYNTHETIC BARS ON THIS SERVER
# ==============================================================================
class TestZeroSyntheticNoiseOutsideSimulator:
    """This server never writes a synthetic sentinel session."""

    def test_reseed_ignores_a_synthetic_action(self):
        """reseed_sim is not an action on this server, even if a caller sends simulation_mode."""
        status, _, content = asyncio.run(
            asgi_request(
                "POST",
                "/api/sentinel-tape/reseed",
                body={"symbol": "NIFTY", "action": "reseed_sim", "simulation_mode": True},
            )
        )
        assert status == 200
        data = json.loads(content)
        assert data.get("status") == "ignored"
        assert "live feed" in data.get("message", "")

    def test_reseed_default_syncs_the_live_feed(self):
        """A body with no action, including a leftover simulation_mode flag, syncs the live feed."""
        dash = type("Dash", (), {})()
        dash.levels = type("Levels", (), {"call_wall": 23000.0, "put_wall": 22500.0})()
        with patch("web_server._aload_active_dashboard", new=AsyncMock(return_value=dash)):
            with patch("sentinel.feed.live.sync_live_sentinel_if_needed", return_value=True) as sync:
                status, _, content = asyncio.run(
                    asgi_request(
                        "POST",
                        "/api/sentinel-tape/reseed",
                        body={"symbol": "NIFTY", "simulation_mode": True},
                    )
                )
        assert status == 200
        data = json.loads(content)
        assert data.get("status") == "ok"
        assert sync.called
        assert "simulator" not in data.get("message", "").lower()

    def test_reseed_on_serve_does_not_sync(self, monkeypatch):
        monkeypatch.setenv("COCKPIT_INGEST_EXTERNAL", "1")
        with patch("sentinel.feed.live.sync_live_sentinel_if_needed") as sync:
            status, _, content = asyncio.run(
                asgi_request(
                    "POST",
                    "/api/sentinel-tape/reseed",
                    body={"symbol": "NIFTY", "action": "sync_live"},
                )
            )
        assert status == 200
        data = json.loads(content)
        assert data.get("status") == "refused"
        assert sync.called is False

    def test_spot_quote_stability_zero_decimal_flicker(self):
        """Verify each endpoint's spot is stable across rapid reads (no synthetic jitter).

        Status may publish the live quote while cockpit-data publishes the book
        spot — those can differ mid-session. This gate only proves neither path
        invents per-call noise.
        """
        # Make 5 rapid consecutive calls to /api/status
        status_spots = []
        for _ in range(5):
            status, _, content = asyncio.run(asgi_request("GET", "/api/status?symbol=NIFTY"))
            assert status == 200
            status_spots.append(json.loads(content)["spot"])

        # All 5 spot prices must be identical with zero decimal noise or random drift
        assert len(set(status_spots)) == 1, f"Spot jitter detected in status: {status_spots}"

        # Make 5 rapid consecutive calls to /api/cockpit-data
        cockpit_spots = []
        for _ in range(5):
            status, _, content = asyncio.run(asgi_request("GET", "/api/cockpit-data?symbol=NIFTY"))
            assert status == 200
            cockpit_spots.append(json.loads(content)["spot"])

        assert len(set(cockpit_spots)) == 1, f"Spot jitter detected in cockpit-data: {cockpit_spots}"


# ==============================================================================
# RULE OF OFF-MARKET PERSISTENCE
# ==============================================================================
class TestOffMarketPersistence:
    """Verifies all endpoints gracefully load latest database snapshot when market is closed."""

    def test_off_market_status_and_cockpit_data_persistence(self):
        """Verify /api/status and /api/cockpit-data return fully populated data when is_market_open is False."""
        with patch.object(config, "is_market_open", return_value=False):
            # 1. /api/status
            s_status, _, s_content = asyncio.run(asgi_request("GET", "/api/status?symbol=NIFTY"))
            assert s_status == 200
            s_data = json.loads(s_content)
            assert s_data["spot"] is not None and s_data["spot"] > 0
            assert s_data["lot_size"] > 0
            assert s_data["day_ohlc"]["close"] > 0
            assert "ist_time" in s_data

            # 2. /api/cockpit-data
            c_status, _, c_content = asyncio.run(asgi_request("GET", "/api/cockpit-data?symbol=NIFTY"))
            assert c_status == 200
            c_data = json.loads(c_content)
            assert c_data["spot"] is not None and c_data["spot"] > 0
            assert "kpis" in c_data
            assert "gamma_blast" in c_data
            assert "ladder" in c_data
            assert len(c_data["ladder"]) > 0
            assert c_data["fresh_count"] == 0
            assert len([c for c in c_data.get("cockpit_recommendations", []) if c.get("is_fresh")]) == 0

    def test_off_market_recommendations_and_target_engine_persistence(self):
        """Verify recommendations and target engine do not fail or return blank states when market is closed."""
        with patch.object(config, "is_market_open", return_value=False):
            # 1. /api/target-engine
            te_status, _, te_content = asyncio.run(asgi_request("GET", "/api/target-engine?symbol=NIFTY&horizon=120&mode=heuristic"))
            assert te_status == 200
            te_data = json.loads(te_content)
            assert "dial" in te_data
            assert "targets" in te_data
            assert "scenario_set" in te_data
            assert "candidates" in te_data
            # Full TE when the off-market book has usable ATM IV; otherwise the
            # structured refuse (no fabricated 0.15) — never a blank or 5xx.
            if te_data.get("error") in ("target_engine_unavailable", "near_book_expired"):
                assert te_data["scenario_set"] is None
                assert te_data["dial"] is None
                assert te_data["targets"] == {}
                assert te_data["candidates"] == []
                assert "message" in te_data and te_data["message"]
            else:
                assert "dominant_scenario" in te_data["scenario_set"]
                assert "probabilities" in te_data["scenario_set"]
                assert "bull" in te_data["targets"]
                assert "p_touch_target" in te_data["targets"]["bull"]
                assert "p_close_beyond" in te_data["targets"]["bull"]
                assert "forecast_iv" in te_data["targets"]["bull"]
                # Candidates may be empty off-market (filters / no structure fit) —
                # persistence means dial+targets+scenario stay populated, not that
                # a structure list is forced after expiry.
                assert isinstance(te_data["candidates"], list)

            # 2. /api/recommendations
            rec_status, _, rec_content = asyncio.run(
                asgi_request("GET", "/api/recommendations?symbol=NIFTY&window=current_week&capital=500000&risk=1.5")
            )
            assert rec_status == 200
            rec_data = json.loads(rec_content)
            # Must return graceful off-market guidance or cached setups, never HTTP error
            assert "higher_conviction" in rec_data or "closed_notice" in rec_data

    def test_off_market_sentinel_tape_and_commentary_persistence(self):
        """Verify Sentinel tape and session commentary retain completed session records when market is closed."""
        with patch.object(config, "is_market_open", return_value=False):
            # 1. /api/sentinel-tape
            st_status, _, st_content = asyncio.run(asgi_request("GET", "/api/sentinel-tape?symbol=NIFTY"))
            assert st_status == 200
            st_data = json.loads(st_content)
            assert "bars" in st_data
            assert len(st_data["bars"]) > 0
            assert "daily_suite" in st_data
            assert len(st_data["daily_suite"]) > 0

            # 2. /api/session-commentary
            sc_status, _, sc_content = asyncio.run(asgi_request("GET", "/api/session-commentary?symbol=NIFTY"))
            assert sc_status == 200
            sc_data = json.loads(sc_content)
            assert "cards" in sc_data
            assert "session_date" in sc_data

    def test_missing_wall_does_not_block_commentary_levels(self):
        """A missing wall is None. Comparing it with > 0 used to 500 the commentary tab."""
        assert _next_session_levels(None, None) is None
        assert _next_session_levels(None, 22800) is None
        assert _next_session_levels(23000, None) is None
        assert _next_session_levels(23000, 22800) == "23,000 call-gamma / 22,800 put-gamma"

    def test_health_check_endpoint(self):
        """Verify /api/health endpoint returns 200, valid status, and semantic version."""
        status, _, content = asyncio.run(asgi_request("GET", "/api/health"))
        assert status == 200
        data = json.loads(content)
        assert data["status"] == "ok"
        assert data["app"] == "Cubera GEX Cockpit"
        assert "version" in data
        assert "env" in data
        assert "timestamp" in data
        assert "market_open" in data

    def test_documentation_endpoints(self):
        """Verify documentation REST API and rendered HTML endpoints for all mapped guides."""
        from web_server import DOCS_MAP

        # 1. /api/docs/list
        status, _, content = asyncio.run(asgi_request("GET", "/api/docs/list"))
        assert status == 200
        data = json.loads(content)
        assert "guides" in data
        assert len(data["guides"]) == len(DOCS_MAP)
        assert any(g.get("id") == "gamma_blast_scoring_guide" for g in data["guides"])
        assert any(g.get("id") == "wall_chase_guide" for g in data["guides"])

        # 2. /api/docs/{guide_id}
        status, _, content = asyncio.run(asgi_request("GET", "/api/docs/user_guide"))
        assert status == 200
        doc = json.loads(content)
        assert doc["id"] == "user_guide"
        assert "Master User Guide" in doc["title"]
        assert len(doc["content"]) > 100

        # 3. /guide/{guide_id} HTML rendering
        status, headers, content = asyncio.run(asgi_request("GET", "/guide/user_guide"))
        assert status == 200
        assert "text/html" in headers.get("content-type", "")
        html = content.decode("utf-8")
        assert "marked.min.js" in html
        assert "Quick Guide Jump:" in html
        assert "Master User Guide" in html

        # 4. /manuals/{guide_id} alias
        status, _, content = asyncio.run(asgi_request("GET", "/manuals/orderflow_guide"))
        assert status == 200
        html = content.decode("utf-8")
        assert "OrderFlow" in html

        # 5. /?view={guide_id} query parameter
        status, _, content = asyncio.run(asgi_request("GET", "/?view=target_engine_guide"))
        assert status == 200
        html = content.decode("utf-8")
        assert "Target Engine" in html

    def test_all_docs_files_exist_on_disk(self):
        """Verify all markdown source manuals mapped in DOCS_MAP exist on disk and have content."""
        from web_server import DOCS_MAP, ROOT_DIR

        assert "gamma_blast_scoring_guide" in DOCS_MAP
        assert "wall_chase_guide" in DOCS_MAP
        assert len(DOCS_MAP) >= 14
        for doc_id, info in DOCS_MAP.items():
            doc_file = ROOT_DIR / info["file"]
            assert doc_file.exists(), f"Missing docs markdown file: {info['file']} for {doc_id}"
            assert doc_file.stat().st_size > 200, f"Docs file too small or empty: {info['file']}"


def test_commentary_log_market_alert():
    """Verify POST /api/commentary/log-market-alert logs an alert into session commentary with 30m TTL."""
    payload = {
        "symbol": "NIFTY",
        "scenario": "VOLATILITY_EXPANSION",
        "badge": "⚠️ BIG MOVE COMING",
        "headline": "VOLATILITY EXPANSION IMMINENT",
        "body": "Market entering fast accelerator zone.",
        "action_advice": "Buy breakout momentum with tight stops.",
        "diagnostics": "Spot: 24,480 | Flip: 24,545"
    }
    try:
        status, headers, content = asyncio.run(
            asgi_request("POST", "/api/commentary/log-market-alert", body=payload)
        )
        assert status == 200
        data = json.loads(content)
        assert data["status"] == "ok"
        assert "entry_id" in data
        assert data["ttl"] == "30m"
        assert "logged_at" in data
    finally:
        try:
            if "data" in locals() and "entry_id" in data:
                from commentary.storage.db import _get_write_conn
                with _get_write_conn() as conn:
                    conn.execute("DELETE FROM commentary_entries WHERE entry_id = ?", (data["entry_id"],))
                    conn.commit()
        except Exception:
            pass


def test_cockpit_tradingview_chart_in_index_html():
    """Verify that index.html contains the Cockpit Chart card, timeframe controls, and GEX Canvas."""
    status, headers, content = asyncio.run(asgi_request("GET", "/"))
    assert status == 200
    html = content.decode("utf-8")
    assert 'id="cockpit-tv-card"' in html
    assert 'id="btn-cockpit-tf-1m"' in html
    assert 'id="btn-cockpit-tf-5m"' in html
    assert 'id="btn-cockpit-tf-15m"' in html
    assert 'id="cockpit-chart-engine-badge"' in html
    assert 'id="cockpit-chart-viewport"' in html
    assert 'id="cockpit-gex-canvas-container"' in html


def test_standalone_tradingview_popout_endpoint():
    """Verify GET /chart/tradingview returns standalone HTML popout with 1m, 5min, 15m timeframe options."""
    # Test NIFTY 5m
    status, headers, content = asyncio.run(asgi_request("GET", "/chart/tradingview?symbol=NIFTY&timeframe=5m"))
    assert status == 200
    assert "text/html" in headers.get("content-type", "")
    html = content.decode("utf-8")
    assert "NIFTY GEX Index Chart" in html
    assert "switchTf('1m')" in html
    assert "switchTf('5m')" in html
    assert "switchTf('15m')" in html
    assert "gex-mount" in html

    # Test BANKNIFTY 1m
    status, _, content = asyncio.run(asgi_request("GET", "/chart/tradingview?symbol=BANKNIFTY&timeframe=1m"))
    assert status == 200
    assert "BANKNIFTY GEX Index Chart" in content.decode("utf-8")

    # Test SENSEX 15m
    status, _, content = asyncio.run(asgi_request("GET", "/chart/tradingview?symbol=SENSEX&timeframe=15m"))
    assert status == 200
    assert "SENSEX GEX Index Chart" in content.decode("utf-8")
    assert "btn-popout-theme" in content.decode("utf-8")
    assert "theme-light" in content.decode("utf-8")


def test_dark_light_theme_mode_toggle():
    """Verify that index.html contains theme toggle buttons, early FOUC prevention, and static assets define light mode."""
    # 1. Check index.html
    status, headers, content = asyncio.run(asgi_request("GET", "/"))
    assert status == 200
    html = content.decode("utf-8")
    assert 'id="btn-sidebar-theme-toggle"' in html, "Sidebar theme toggle button missing"
    assert 'id="btn-theme-toggle"' not in html, "Header theme toggle should live in the sidebar"
    assert "cubera_theme" in html, "Early theme initializer missing in <head>"
    assert 'data-theme' in html, "data-theme attribute logic missing"
    assert "paper" in html and "ink" in html, "Theme aliases missing from FOUC"
    assert "fonts.css" in html, "Self-hosted fonts stylesheet missing"
    assert 'id="btn-sidebar-menu"' in html, "Mobile rail button missing"

    # 2. Check cockpit.css has light mode tokens
    status, _, content = asyncio.run(asgi_request("GET", "/static/css/cockpit.css"))
    assert status == 200
    css = content.decode("utf-8")
    assert '[data-theme="light"]' in css, "Light theme CSS rules missing in cockpit.css"
    assert "theme-light" in css, "theme-light class missing in cockpit.css"
    assert "--bg: #F4F1EA" in css, "Paper theme background variable missing"
    assert "--call:" in css and "--put:" in css, "Wall color tokens missing"

    # 3. Check cockpit.js has theme functions
    status, _, content = asyncio.run(asgi_request("GET", "/static/js/cockpit.js"))
    assert status == 200
    js = content.decode("utf-8")
    assert "function applyTheme" in js, "applyTheme function missing in cockpit.js"
    assert "function toggleTheme" in js, "toggleTheme function missing in cockpit.js"
    assert "btn-theme-toggle" in js, "Theme toggle event binding missing in cockpit.js"
    assert "cubera_theme" in js, "Theme localStorage persistence missing in cockpit.js"
    assert "function resolveThemeAlias" in js, "Theme alias helper missing"
    assert 't === "paper"' in js and 't === "ink"' in js, "paper/ink aliases missing"
    assert 'refreshOrderbookHeatmap(requestedSym)' in js
    assert 'refreshFootprint5m(requestedSym)' in js
    assert 'refreshStrikeHeatmap(requestedSym)' in js
    assert "/api/cockpit-data?symbol=" in js


def test_wall_chase_watch_endpoint_all_indices():
    """Cross-index wall-chase watch payload for browser notify (any selected index)."""
    status, _, content = asyncio.run(asgi_request("GET", "/api/wall-chase-watch?window=current_week"))
    assert status == 200
    data = json.loads(content)
    assert data.get("window") == "current_week"
    assert "as_of" in data
    assert "notify_count" in data
    watches = data.get("watches") or []
    assert len(watches) == 3
    symbols = {w.get("symbol") for w in watches}
    assert symbols == {"NIFTY", "BANKNIFTY", "SENSEX"}
    for w in watches:
        assert "notify" in w
        assert "active" in w
        assert "stance" in w
        assert "side" in w
        assert "n_events" in w
        assert "stretch" in w
        assert "magnet" in w
        assert "flip" in w
        assert isinstance(w["notify"], bool)
        if w["notify"]:
            st = w["stretch"] or {}
            assert "run_pts" in st
            assert "potential_stretch_pts" in st
            assert "next_map_strike" in st
            # Rising-edge publish into that index's Session Commentary
            assert w.get("commentary") is None or w["commentary"].get("status") in (
                "ok", "deduped", "error",
            )


def test_watch_episodes_endpoint():
    """Watch ledger exposes trigger timestamp + kill/target status fields."""
    status, _, content = asyncio.run(asgi_request("GET", "/api/watch-episodes"))
    assert status == 200
    data = json.loads(content)
    assert "episodes" in data
    assert "as_of" in data
    for ep in data["episodes"]:
        assert "triggered_at" in ep
        assert "kill_level" in ep
        assert "target_level" in ep
        assert ep.get("status") in ("ACTIVE", "TARGET_HIT", "INVALIDATED", "EXPIRED")



def test_wall_chase_watch_polls_share_one_build(monkeypatch):
    """26-Nov: p50 2.2 s from six thread-pool hops per poll. Now one hop, shared inside the TTL."""
    import web_server

    calls = []

    def _row(sym, win):
        calls.append(sym)
        return web_server._wall_chase_empty_row(sym)

    monkeypatch.setattr(web_server, "_wall_chase_watch_row_sync", _row)
    monkeypatch.setattr(web_server, "_WCW_CACHE", {})

    async def _three_polls():
        return await asyncio.gather(*(web_server.get_wall_chase_watch("current_week") for _ in range(3)))

    first, second, third = asyncio.run(_three_polls())
    assert calls == ["NIFTY", "BANKNIFTY", "SENSEX"]
    assert first is second is third
    assert set(first["timing_ms"]) == {"NIFTY", "BANKNIFTY", "SENSEX", "total"}

    monkeypatch.setattr(web_server, "_WCW_TTL_S", 0.0)
    asyncio.run(web_server.get_wall_chase_watch("current_week"))
    assert len(calls) == 6


def _server_timing(headers: dict) -> dict:
    raw = next(v for k, v in headers.items() if k.lower() == "server-timing")
    out = {}
    for part in raw.split(","):
        name, _, rest = part.strip().partition(";")
        out[name] = float(rest.split("=", 1)[1])
    return out


def test_cockpit_and_go_publish_stage_timing(monkeypatch):
    """30 Nov: cockpit-data, GO, and admin status were slow together, with no stage split."""
    import time

    delay = 0.03

    class _Dash:
        levels = object()

    async def _load(*_a, **_k):
        time.sleep(delay)
        return _Dash()

    def _build(*_a, **_k):
        time.sleep(delay)
        return {"symbol": "NIFTY", "kpis": {"spot": 1}, "spot": 1}

    class _Decision:
        def to_dict(self):
            return {"state": "WATCH", "symbol": "NIFTY"}

    async def _compose(*_a, **_k):
        time.sleep(delay)
        return _Decision()

    def _finalize(sym, win, decision):
        time.sleep(delay)
        return {"symbol": sym, "window": win, "decision": decision.to_dict()}

    web_server._reset_cockpit_data_cache()
    monkeypatch.setattr(web_server, "_aload_active_dashboard", _load)
    monkeypatch.setattr(web_server, "_build_cockpit_data_sync", _build)
    status, headers, content = asyncio.run(asgi_request("GET", "/api/cockpit-data?symbol=NIFTY"))
    body = json.loads(content)
    assert status == 200 and body["symbol"] == "NIFTY" and body["kpis"]["spot"] == 1
    timing = _server_timing(headers)
    assert timing["load"] >= delay * 1000 and timing["build"] >= delay * 1000

    monkeypatch.setattr(web_server, "_compose_go_decision", _compose)
    monkeypatch.setattr(web_server, "_finalize_go_decision_sync", _finalize)
    status, headers, content = asyncio.run(asgi_request("GET", "/api/go/decision?symbol=NIFTY"))
    body = json.loads(content)
    assert status == 200 and body["decision"]["state"] == "WATCH"
    timing = _server_timing(headers)
    assert timing["load"] >= delay * 1000 and timing["finalize"] >= delay * 1000


def test_cockpit_unavailable_still_reports_the_load_stage(monkeypatch):
    import time

    async def _load(*_a, **_k):
        time.sleep(0.03)
        return None

    web_server._reset_cockpit_data_cache()
    monkeypatch.setattr(web_server, "_aload_active_dashboard", _load)
    status, headers, content = asyncio.run(asgi_request("GET", "/api/cockpit-data?symbol=NIFTY"))
    body = json.loads(content)
    assert status == 503 and body["error"] == "dashboard_unavailable"
    timing = _server_timing(headers)
    assert timing["load"] >= 30 and "build" not in timing


def test_liquidation_polls_share_one_build(monkeypatch):
    """8 Dec: every cockpit poll rebuilt the SPAN map on the event loop."""
    import time

    calls = {"n": 0}

    def _load(sym):
        calls["n"] += 1
        time.sleep(0.05)
        return {"symbol": sym, "empty": False, "bins": [1]}

    web_server._reset_liquidation_cache()
    monkeypatch.setattr(web_server, "_LIQUIDATION_TTL_S", 4.0)
    monkeypatch.setattr("analytics.liquidation_feed.load_liquidation_map", _load)

    async def _three():
        return await asyncio.gather(
            web_server.get_liquidation_map("NIFTY"),
            web_server.get_liquidation_map("NIFTY"),
            web_server.get_liquidation_map("NIFTY"),
        )

    rows = asyncio.run(_three())
    assert calls["n"] == 1
    assert [row["symbol"] for row in rows] == ["NIFTY", "NIFTY", "NIFTY"]

    monkeypatch.setattr(web_server, "_LIQUIDATION_TTL_S", 0.0)
    again = asyncio.run(web_server.get_liquidation_map("NIFTY"))
    assert calls["n"] == 2
    assert again["bins"] == [1]
    web_server._reset_liquidation_cache()


def test_session_commentary_polls_share_one_build(monkeypatch):
    """15-Dec / CI-0050: Lite polls must share one commentary build inside the TTL."""
    import time

    calls = {"n": 0}

    async def _dash(sym, win):
        return object()

    def _sync(sym, dash):
        calls["n"] += 1
        time.sleep(0.05)
        return {"symbol": sym, "entries": [{"id": 1}], "phase": "Morning"}

    web_server._reset_commentary_cache()
    monkeypatch.setattr(web_server, "_COMMENTARY_TTL_S", 4.0)
    monkeypatch.setattr(web_server, "_aload_active_dashboard", _dash)
    monkeypatch.setattr(web_server, "_get_session_commentary_sync", _sync)

    async def _three():
        return await asyncio.gather(
            web_server.get_session_commentary("NIFTY", "current_week"),
            web_server.get_session_commentary("NIFTY", "current_week"),
            web_server.get_session_commentary("NIFTY", "current_week"),
        )

    rows = asyncio.run(_three())
    assert calls["n"] == 1
    assert all(r["symbol"] == "NIFTY" for r in rows)

    monkeypatch.setattr(web_server, "_COMMENTARY_TTL_S", 0.0)
    again = asyncio.run(web_server.get_session_commentary("NIFTY", "current_week"))
    assert calls["n"] == 2
    assert again["entries"]
    web_server._reset_commentary_cache()


def test_orderflow_insights_polls_share_one_build(monkeypatch):
    """16/17-Dec: orderflow-insights poll stampede shares one build inside the TTL."""
    import time

    calls = {"n": 0}

    def _payload(sym, day=None, refresh=True):
        calls["n"] += 1
        time.sleep(0.05)
        return {"symbol": sym, "insights": [{"k": 1}], "levels": []}

    web_server._reset_of_insights_cache()
    monkeypatch.setattr(web_server, "_OF_INSIGHTS_TTL_S", 4.0)
    monkeypatch.setattr("app.orderflow_insights.get_insights_payload", _payload)

    async def _three():
        return await asyncio.gather(
            web_server.get_orderflow_insights("NIFTY"),
            web_server.get_orderflow_insights("NIFTY"),
            web_server.get_orderflow_insights("NIFTY"),
        )

    rows = asyncio.run(_three())
    assert calls["n"] == 1
    assert all(r["symbol"] == "NIFTY" for r in rows)
    web_server._reset_of_insights_cache()


def test_strike_heatmap_polls_share_one_build(monkeypatch):
    """16/17-Dec: strike-heatmap polls share one build inside the TTL."""
    import time

    calls = {"n": 0}

    async def _impl(**kw):
        calls["n"] += 1
        time.sleep(0.05)
        return {"symbol": kw.get("symbol"), "cells": [1], "empty": False}

    web_server._reset_strike_hm_cache()
    monkeypatch.setattr(web_server, "_STRIKE_HM_TTL_S", 4.0)
    monkeypatch.setattr(web_server, "_strike_heatmap_impl", _impl)

    async def _three():
        return await asyncio.gather(
            web_server.get_strike_heatmap("SENSEX"),
            web_server.get_strike_heatmap("SENSEX"),
            web_server.get_strike_heatmap("SENSEX"),
        )

    rows = asyncio.run(_three())
    assert calls["n"] == 1
    assert all(r["symbol"] == "SENSEX" for r in rows)
    web_server._reset_strike_hm_cache()


def test_market_intel_polls_share_one_build(monkeypatch):
    """15-Dec: market-intel poll stampede must share one build inside the TTL."""
    import time

    calls = {"n": 0}

    async def _dash(sym, win):
        return object()

    def _sync(sym, dash):
        calls["n"] += 1
        time.sleep(0.05)
        return {"symbol": sym, "verdict": "NEUTRAL", "sectors": []}

    web_server._reset_market_intel_cache()
    monkeypatch.setattr(web_server, "_MARKET_INTEL_TTL_S", 4.0)
    monkeypatch.setattr(web_server, "_aload_active_dashboard", _dash)
    monkeypatch.setattr(web_server, "_build_market_intel_sync", _sync)

    async def _three():
        return await asyncio.gather(
            web_server.get_market_intel("BANKNIFTY", "current_week"),
            web_server.get_market_intel("BANKNIFTY", "current_week"),
            web_server.get_market_intel("BANKNIFTY", "current_week"),
        )

    rows = asyncio.run(_three())
    assert calls["n"] == 1
    assert [r["symbol"] for r in rows] == ["BANKNIFTY"] * 3

    monkeypatch.setattr(web_server, "_MARKET_INTEL_TTL_S", 0.0)
    again = asyncio.run(web_server.get_market_intel("BANKNIFTY", "current_week"))
    assert calls["n"] == 2
    assert again["verdict"] == "NEUTRAL"
    web_server._reset_market_intel_cache()


def test_session_checklist_polls_share_one_build(monkeypatch):
    """21-Dec: concurrent /api/admin/session-checklist polls share one build inside TTL."""
    import concurrent.futures
    import time
    from app.admin import routes as admin_routes
    import app.session_checklist as sc

    calls = {"n": 0}

    def _build(version=None):
        calls["n"] += 1
        time.sleep(0.05)
        return {"ok": True, "version": version, "checks": []}

    admin_routes._reset_session_checklist_cache()
    monkeypatch.setattr(admin_routes, "_CHECKLIST_TTL_S", 5.0)
    monkeypatch.setattr(sc, "build_session_checklist", _build)

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(admin_routes._get_cached_session_checklist, "v-test") for _ in range(3)]
        results = [f.result() for f in futs]

    assert calls["n"] == 1
    assert [r["ok"] for r in results] == [True, True, True]

    monkeypatch.setattr(admin_routes, "_CHECKLIST_TTL_S", 0.0)
    again = admin_routes._get_cached_session_checklist("v-test")
    assert calls["n"] == 2
    assert again["ok"] is True
    admin_routes._reset_session_checklist_cache()


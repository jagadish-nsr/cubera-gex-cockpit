"""Cubera GEX Lite — route smoke + static contract tests."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from tests.test_web_server_endpoints import asgi_request

ROOT = Path(__file__).resolve().parents[1]
LITE_HTML = ROOT / "app" / "static" / "lite.html"
LITE_JS = ROOT / "app" / "static" / "js" / "lite.js"
LITE_CSS = ROOT / "app" / "static" / "css" / "lite.css"
PRO_HTML = ROOT / "app" / "static" / "index.html"


def test_lite_route_serves_html():
    status, headers, content = asyncio.run(asgi_request("GET", "/lite"))
    assert status == 200
    assert "text/html" in headers.get("content-type", "")
    html = content.decode("utf-8")
    assert "Cubera GEX Lite" in html
    assert 'id="lite-app"' in html
    assert 'data-tab="home"' in html
    assert 'data-tab="NIFTY"' in html
    assert 'data-tab="BANKNIFTY"' in html
    assert 'data-tab="SENSEX"' in html
    assert "/static/js/lite.js" in html
    assert "/static/css/lite.css" in html
    assert 'href="/"' in html  # Open Pro


def test_lite_static_assets_exist_and_contract():
    assert LITE_HTML.is_file()
    assert LITE_JS.is_file()
    assert LITE_CSS.is_file()

    html = LITE_HTML.read_text(encoding="utf-8")
    assert 'id="home-alert-log"' in html
    assert 'id="home-session-qa-panel"' in html
    assert 'id="home-session-qa-ask-btn"' in html
    assert 'id="home-session-qa-clear-btn"' in html
    assert 'id="home-session-qa-more"' in html
    assert 'id="home-strike-sr-grid"' in html
    assert 'id="home-preopen-narrative"' in html
    assert 'id="home-sector-table"' in html
    assert 'id="home-heavyweight-table"' in html
    assert 'id="home-news-feed"' in html
    assert 'id="lite-dhan-token-input"' in html
    assert 'id="lite-audio-toggle"' in html
    assert "Documentation" in html

    js = LITE_JS.read_text(encoding="utf-8")
    # Index polls must always carry symbol=
    assert "symbol=${encodeURIComponent(sym)}" in js
    assert "/api/wall-chase-watch" in js
    assert "/api/market-intel" in js
    assert "/api/strike-sr?symbol=" in js
    assert "/api/recommendations/alerts" in js
    assert "homeAlertHistory" in js
    assert "mergeHomeAlertRows" in js
    assert "isHomeAlertNoise" in js
    assert "/api/session-qa" in js
    assert "askSessionQa" in js
    assert "clearSessionQa" in js
    assert "ensureSessionQaFaqs" in js
    assert "parseAlertTime" in js and "sortHomeAlerts" in js  # newest-first log
    assert "HOME_ALERT_VISIBLE" in js
    assert "paintHomeKpis" in js and "homeKpiPairs" in js
    assert "STAY OUT" in js and "SESSION CLOSED" in js
    assert "expiry-section" in js
    assert "future_price" in js  # status field (not inventing .futures)
    assert "pcr_oi" in js  # cockpit KPI field
    assert "/api/session-commentary" in js
    assert "/api/options-analytics" not in js  # analytics cards removed from index tabs
    assert "paintPreMarket" in js
    assert "paintStructuralMap" in js
    assert "structural-map-card" in js
    assert "paintCommentary" in js
    assert "cubera_audio_muted" in js
    assert "maybeWatchAlertSound" in js
    assert "processWallChaseSounds" in js
    assert "playIndiaTempleBell" in js
    assert "paintRecommendations" in js
    assert "paintOptionsAnalytics" not in js
    assert "Weights unavailable on this read" in js  # no invented ignition weights
    assert "No auto-execution" in js or "no auto-execution" in js.lower() or "No auto-execution" in html

    for pattern in (
        r"fetchJson\(`/api/cockpit-data\?\$\{q\}`\)",
        r"fetchJson\(`/api/status\?\$\{q\}`\)",
        r"fetchJson\(`/api/go/decision\?\$\{q\}",
        r"fetchJson\(`/api/sentinel/signals\?\$\{q\}`\)",
        r"fetchJson\(`/api/session-commentary\?\$\{q\}`\)",
    ):
        assert re.search(pattern, js), f"missing symbol-scoped poll: {pattern}"

    assert 'const q = `symbol=${encodeURIComponent(sym)}&window=${encodeURIComponent(state.window)}`' in js
    assert "pre-market analysis" in js.lower() or "Pre-market analysis" in js
    assert "Session commentary" in js
    assert "Active recommendations" in js
    assert "Options analytics" not in js
    assert "comm-top3" in js
    assert "noa-kpi-grid" not in js


def test_pro_root_untouched_by_lite():
    """Pro SPA at / still serves index.html and is distinct from Lite."""
    status, _, content = asyncio.run(asgi_request("GET", "/"))
    assert status == 200
    html = content.decode("utf-8")
    assert 'id="app-layout"' in html
    assert 'id="lite-app"' not in html
    assert PRO_HTML.is_file()
    pro = PRO_HTML.read_text(encoding="utf-8")
    assert "Trading Cockpit" in pro
    assert 'id="lite-tabs"' not in pro


def test_schedule_exposes_next_open_for_session_boundary():
    """Friday evening -> next open is Monday 09:15 IST (regular weekday clock)."""
    from datetime import datetime, timedelta, timezone

    from web_server import compute_session_schedule_info

    ist = timezone(timedelta(hours=5, minutes=30))
    info = compute_session_schedule_info(datetime(2026, 12, 4, 16, 0, tzinfo=ist))
    iso = info["next_open_iso"]
    parsed = datetime.fromisoformat(iso)
    assert parsed.utcoffset() == timedelta(hours=5, minutes=30)
    assert parsed.hour == 9 and parsed.minute == 15
    assert parsed > datetime(2026, 12, 4, 16, 0, tzinfo=ist)
    assert parsed.date() > datetime(2026, 12, 4).date()


def test_lite_session_boundary_contract():
    js = LITE_JS.read_text(encoding="utf-8")
    assert "applySessionBoundary" in js and "clearHomeAlertLog" in js
    assert "ALERT_CLEAR_LEAD_MS = 60 * 1000" in js  # 09:14:00 for a 09:15 open
    assert "next_open_iso" in js and "st && st.session_schedule" in js
    assert "alertFloorMs" in js


def test_strike_sr_card_shows_full_information():
    js = LITE_JS.read_text(encoding="utf-8")
    for needle in (
        "pickStrikeSr",          # prefers the cockpit read that carries spot
        "distance_to_spot",      # distance column
        "reject_times",          # reject times
        "max_pullback_steps",    # pullback
        "carried",               # carried-over marker
        "next_above", "chase",   # ladder: next unmitigated + chase line
        "Recommendation (paper)",  # idea block (Pro label)
        "option_entry", "option_sl", "spot_invalidation", "max_loss_inr",
        "broken",                # invalidated levels
        "Paper today",           # efficiency tally
    ):
        assert needle in js, needle
    # Nearest resistances are the tail of the far→near list, not the head.
    assert "resAll.slice(-SR_LEVELS_PER_SIDE)" in js
    # Read-only: no paper-confirm or order action from Lite's S/R card.
    assert "confirm-paper" not in js


def test_strike_sr_endpoint_passes_book_spot(monkeypatch):
    """/api/strike-sr must read spot from dash.levels (DashboardData has no .spot)."""
    import types

    import web_server
    from data.journal import strike_sr_store

    seen = {}

    async def fake_dash(sym, win):
        return types.SimpleNamespace(levels=types.SimpleNamespace(spot=24512.5))

    def fake_payload(sym, spot=None):
        seen["spot"] = spot
        return {"symbol": sym, "spot": spot, "resistances": [], "supports": []}

    monkeypatch.setattr(web_server, "_aload_active_dashboard", fake_dash)
    monkeypatch.setattr(strike_sr_store, "cockpit_payload", fake_payload)
    status, _, content = asyncio.run(asgi_request("GET", "/api/strike-sr?symbol=NIFTY"))
    assert status == 200
    assert seen["spot"] == 24512.5


def test_schedule_exposes_current_session_open():
    """session_open_iso is the latest live open at or before now (first-load alert floor)."""
    from datetime import datetime, timedelta, timezone

    from web_server import compute_session_schedule_info

    ist = timezone(timedelta(hours=5, minutes=30))
    fri_eve = compute_session_schedule_info(datetime(2026, 12, 4, 16, 0, tzinfo=ist))
    assert datetime.fromisoformat(fri_eve["session_open_iso"]) == datetime(2026, 12, 4, 9, 15, tzinfo=ist)
    mon_pre = compute_session_schedule_info(datetime(2026, 12, 7, 8, 0, tzinfo=ist))
    sess = datetime.fromisoformat(mon_pre["session_open_iso"])
    nxt = datetime.fromisoformat(mon_pre["next_open_iso"])
    assert sess < datetime(2026, 12, 7, 8, 0, tzinfo=ist) < nxt
    assert (sess.hour, sess.minute) == (9, 15)


def test_market_intel_fallback_is_flagged(monkeypatch):
    """When the build fails, the static template must say it is a fallback."""
    import data.sectors as sectors
    import web_server

    def boom():
        raise RuntimeError("sector feed down")

    monkeypatch.setattr(sectors, "fetch_sector_snap", boom)
    out = web_server._build_market_intel_sync("NIFTY", None)
    assert out["is_fallback"] is True
    assert "sector feed down" in out["fallback_reason"]

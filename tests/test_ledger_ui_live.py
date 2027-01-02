"""Lock the live Pro/Lite ledger UI contracts after the signed-off redesign."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
LITE = (ROOT / "app/static/lite.html").read_text(encoding="utf-8")
JS = (ROOT / "app/static/js/cockpit.js").read_text(encoding="utf-8")
LITE_JS = (ROOT / "app/static/js/lite.js").read_text(encoding="utf-8")
CHROME = (ROOT / "app/static/js/desk_chrome.js").read_text(encoding="utf-8")
LEDGER = (ROOT / "app/static/css/ledger.css").read_text(encoding="utf-8")
COCKPIT_CSS = (ROOT / "app/static/css/cockpit.css").read_text(encoding="utf-8")


def test_expiry_placeholder_is_not_a_stale_date():
    assert "15-Oct-2026" not in HTML
    assert 'id="active-expiry-target"' in HTML
    assert ">0DTE" not in HTML.split('id="active-dte-badge"', 1)[1][:220]


def test_chart_badge_uses_status_market_open_flag():
    assert "state.isMarketOpen === false" in JS
    assert "state.is_market_open === false" not in JS.split("function renderCockpitChart", 1)[1][:900]


def test_flow_does_not_drive_the_cockpit_poller():
    end = JS.index('shouldSkipVisualPoll("cockpit"')
    start = JS.rfind("setInterval(() => {", 0, end)
    block = JS[start: JS.index("}, 20000);", end)]
    assert "tab-sentinel" not in block
    assert "tab-cockpit" in block
    assert "refreshCockpitSurfaceMaps" in JS
    assert 'refreshOrderbookHeatmap(requestedSym)' in JS
    assert 'id="flow-widget-bar"' in HTML
    assert 'id="desk-widgets"' in HTML
    assert 'id="desk-widget-bar"' in HTML
    assert "FLOW_WIDGETS" in CHROME
    assert "cubera_desk_layout_v2" in CHROME
    assert "desk-resize" in CHROME
    assert "assembleDeskBoard" in CHROME
    assert "grid-template-columns: repeat(12, minmax(0, 1fr))" in LEDGER
    desk_board = LEDGER.split("#desk-widgets,", 1)[1][:280]
    assert "align-items: start" in desk_board
    assert "desk-widget-head" in LEDGER
    assert "cursor: grab" in LEDGER
    assert 'span: 7' in CHROME
    assert 'span: 5' in CHROME
    assert "bindPointerMove" in CHROME
    assert "desk-widget-placeholder" in CHROME
    assert "desk-widget-placeholder" in LEDGER
    assert "MIN_HEIGHT = 72" in CHROME
    assert 'handle.setAttribute("draggable", "false")' in CHROME
    assert 'container.className =`alert-tape ${alert.theme}` + (deskId ? " desk-widget": "");' in JS
    assert 'id="tab-expiry" class="expiry-desk-module ladder-card"' in HTML
    assert 'class="session-desk-title wall-path-title"' in HTML
    assert 'class="session-desk-title">Direction confluence</span>' in HTML
    assert "#tab-expiry" in LEDGER
    side = HTML.split('id="sidebar"', 1)[1].split('id="main-viewport"', 1)[0]
    assert side.index('id="nav-tabs"') < side.index('id="window-select"')
    assert side.index('id="day-hl-display"') < side.index('id="basis-display"')
    assert 'id="te-contract-strip"' in HTML
    assert "rgba(15, 23, 42" not in HTML
    assert "rgba(15,23,42" not in HTML
    assert ".tf button.btn-primary" in LEDGER
    assert "chartWarn()" in JS
    assert 'color:var(--go)">DEX FLIP' in JS
    assert ".topic-bullish { background: var(--go-bg) !important;" in LEDGER
    assert ".bite-standaside { background: var(--surface-2) !important;" in LEDGER
    assert ".ck-ladder-table tr.atm-row td.col-strike" in LEDGER
    assert "color:var(--warn);border:1px solid var(--warn)" in JS
    assert "#tab-cockpit .kpi-card small" in LEDGER
    assert "min-height: 2.5em" in LEDGER
    assert "@media (max-width: 1240px)" in LEDGER
    assert '+" IST"' in JS or '+ " IST"' in JS


def test_session_map_keeps_preview_level_table_and_tpo_board():
    assert "session-level-table" in JS
    assert "session-level-table" in LITE_JS
    assert "sd-stack" in JS
    assert "Not a pin." in JS


def test_ledger_tokens_and_docs_remain():
    assert "--bg: #F4F1EA" in COCKPIT_CSS
    assert 'id="btn-sidebar-theme-toggle"' in HTML
    assert 'id="btn-theme-toggle"' not in HTML
    assert "Cubera GEX Trading Cockpit" in HTML
    assert "/guide/user_guide" in HTML
    assert "/guide/gex_playbook" in HTML
    assert "ledger.css" in LITE
    assert "session-level-table" in LEDGER


def test_preview_card_order_keeps_live_ids():
    go = HTML.split('id="tab-recommendations"', 1)[1].split('id="tab-sentinel"', 1)[0]
    assert go.index('id="go-sizer-card"') < go.index('id="strategy-effectiveness-card"')
    assert go.index('id="go-desk-feed"') < go.index('id="go-pin-structure-row"')
    assert go.index('id="cockpit-recommendations-wrapper"') < go.index('id="book-structure-card"')
    assert 'id="sizer-cap-select"' in go
    assert 'id="hud-lot-size"' in go
    assert 'id="higher-ce-container"' in go
    assert 'id="sentinel-rec-tbody"' in go
    assert 'id="rec-history-tbody"' in go

    flow = HTML.split('id="tab-sentinel"', 1)[1].split('id="tab-efficiency"', 1)[0]
    assert flow.index('id="sentinel-kpi-regime"') < flow.index('id="sentinel-chart-card"')
    assert flow.index('id="sentinel-chart-card"') < flow.index('id="flow-widget-bar"')
    assert flow.index('id="flow-widget-bar"') < flow.index('id="orderbook-heatmap-card"')
    assert 'id="kpi-10d-net-cvd"' in flow
    assert 'id="block-tape-body"' in flow

    chain = HTML.split('id="tab-analytics"', 1)[1].split('id="tab-journal"', 1)[0]
    assert chain.index('id="noa-kpi-iv"') < chain.index('id="gamma-ladder-card"')
    assert chain.index('id="gamma-ladder-card"') < chain.index('id="strike-leaders-card"')
    assert 'id="participant-card"' in chain
    assert 'id="participant-body"' in chain
    assert 'id="magnet-path-body"' in chain

    assert 'id="te-scenario-row"' in HTML
    assert 'id="te-strike-ladder-card"' in HTML
    assert "strategy-effectiveness-card" in JS
    assert "useIndex" in CHROME
    assert ".tab-pane > .tab-head { display: none; }" in LEDGER


def test_static_chrome_has_no_pictograph_emoji():
    import re
    pict = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
    assert pict.search(HTML) is None
    assert pict.search(LITE) is None
    assert "plainChrome" in JS
    assert "plainChrome" in LITE_JS
    assert "plainChrome(a.insight_text)" in JS
    assert "plainChrome(s.insight_text)" in JS
    assert "plainChrome(r.text)" in LITE_JS
    assert "plainChrome(data.kpis.directional_bias.sub)" in JS
    assert 'window.location.protocol === "https:"' in JS
    assert 'replace(" ", "T")' in JS
    assert 'uiMode = "ignition"' in JS


def test_toasts_and_sticky_header_leave_audition_controls_clickable():
    toast_rule = LEDGER.split("#toast-container,", 1)[1][:180]
    assert "pointer-events: none" in toast_rule
    assert "scroll-padding-top: var(--sticky-header-h, 72px)" in LEDGER
    assert "function syncStickyHeaderPad()" in JS
    assert "viewport.scrollTop = 0" in JS
    assert "pointer-events: none" in (ROOT / "app/static/css/lite.css").read_text(encoding="utf-8").split(".lite-toast {", 1)[1][:220]


def test_boot_placeholders_are_not_invented_reads():
    assert "BULL (62.4%)" not in HTML
    assert "9/11 Green" not in HTML
    assert "42.5 ms" not in HTML
    assert "76.4%" not in HTML
    assert "INSTITUTIONAL ACCUMULATION" not in HTML
    assert "33 Wins / 9 Losses" not in HTML
    assert "Power Hour Session Narrative" not in HTML

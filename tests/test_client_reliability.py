"""Pillar F — client ReliabilityController wiring (static fixture, no browser)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COCKPIT_JS = ROOT / "app" / "static" / "js" / "cockpit.js"
INDEX_HTML = ROOT / "app" / "static" / "index.html"

# Audio-only empty catches are allowlisted. Money-adjacent prefs must use notePrefCatch.
_AUDIO_ALLOW_MARKERS = (
    "audioCtx.resume()",
    "ctx.resume()",
    "playSentinel",
    "startGammaBlast",
    "requestFullscreen",
)


def test_reliability_controller_modes_present():
    js = COCKPIT_JS.read_text(encoding="utf-8")
    assert "ReliabilityController" in js
    for mode in ("OK", "DEGRADED", "NOT_READY", "OFF_SESSION"):
        assert f"{mode}:" in js or f'"{mode}"' in js
    assert "stale_while_revalidate" in js
    assert "rememberBook" in js
    # 8-Dec: BOOK_NSE_SCRAPE must paint DEGRADED, not collapse to OK while ready=true.
    assert "BOOK_NSE_SCRAPE" in js
    assert "return MODES.OK;\n      }\n      if (dm === \"FEED_DOWN\"" not in js
    assert 'dm === "BOOK_NSE_SCRAPE"' in js and "MODES.DEGRADED" in js.split("BOOK_NSE_SCRAPE", 1)[1][:200]
    assert "scheduleWsReconnect" in js
    assert "TELEMETRY_WARN_S" in js
    assert "TELEMETRY_CRIT_S" in js
    assert "notePrefCatch" in js


def test_telemetry_chip_in_html():
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert 'id="telemetry-stale-chip"' in html
    assert 'id="reliability-banner"' in html


def test_go_prefs_not_silent_catch():
    js = COCKPIT_JS.read_text(encoding="utf-8")
    # Every /api/go/prefs POST must route failures through notePrefCatch.
    # cockpit.js may insert a space after '('; the fail-loud catch is the contract.
    fetches = list(re.finditer(r'fetch\(\s*"/api/go/prefs"', js))
    assert fetches, "missing /api/go/prefs fetch"
    assert re.search(r'notePrefCatch\(\s*"GO prefs"', js)
    # No bare empty catch immediately after prefs in the committed tree.
    # Scan windows around prefs fetches.
    for match in fetches:
        window = js[match.start() : match.start() + 350]
        assert "notePrefCatch" in window, "prefs fetch missing notePrefCatch in nearby window"
        assert ".catch(() => {})" not in window


def test_empty_catch_allowlist_audio_only():
    """Remaining `.catch(() => {})` must sit near audio/fullscreen allowlist markers."""
    js = COCKPIT_JS.read_text(encoding="utf-8")
    lines = js.splitlines()
    offenders = []
    for n, line in enumerate(lines, 1):
        if ".catch(() => {})" not in line and ".catch(() => { })" not in line:
            continue
        window = "\n".join(lines[max(0, n - 8) : n])
        if any(m in window for m in _AUDIO_ALLOW_MARKERS):
            continue
        # json().catch(() => ({})) is a parse fallback, not fire-and-forget prefs.
        if "json().catch(() => ({}))" in line or "json().catch(() => ({" in line:
            continue
        offenders.append(f"L{n}: {line.strip()}")
    assert offenders == [], "non-allowlisted empty catches:\n" + "\n".join(offenders)

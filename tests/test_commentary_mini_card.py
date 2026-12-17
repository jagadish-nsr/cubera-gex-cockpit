"""Cockpit session-commentary mini card paints stored narrator prose (GenAI or heuristic).

The mini list must not call the LLM on poll; it surfaces headline + body snippet + source
badge from /api/session-commentary.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COCKPIT_JS = ROOT / "app" / "static" / "js" / "cockpit.js"
COCKPIT_CSS = ROOT / "app" / "static" / "css" / "cockpit.css"
INDEX_HTML = ROOT / "app" / "static" / "index.html"


def test_mini_card_markup_present():
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert 'id="cockpit-comm-mini"' in html
    assert 'id="cockpit-comm-mini-list"' in html


def test_mini_card_paints_body_snippet_and_llm_source_badge():
    js = COCKPIT_JS.read_text(encoding="utf-8")
    assert "function paintCockpitCommentaryMini" in js
    assert "function _commMiniBodySnippet" in js
    assert "cockpit-comm-mini-body" in js
    assert "session-read-llm-source" in js
    assert "cockpit-comm-mini-src" in js
    assert "text_source" in js
    assert "c.body" in js
    # Poll only — no commentary LLM purpose on the mini refresh path.
    paint_start = js.index("async function refreshCockpitCommentaryMini")
    refresh = js[paint_start : paint_start + 900]
    assert "/api/session-commentary" in refresh
    assert "complete_chat" not in refresh
    assert "commentary_story" not in refresh


def test_mini_card_css_has_body_and_source_styles():
    css = COCKPIT_CSS.read_text(encoding="utf-8")
    assert ".cockpit-comm-mini-body" in css
    assert ".cockpit-comm-mini-src" in css
    assert ".cockpit-comm-mini-main" in css

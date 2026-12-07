"""The bias KPI names what moves it. Only skew (s3) and India VIX (s8) carry weight.

PCR, wall alignment, max pain and OI velocity are shown as facts and add no points, so a
card called just "Directional Bias" overstated what the number knows.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import web_server as ws
from analytics.directional_bias import compute_directional_bias

ROOT = Path(__file__).resolve().parent.parent


def test_only_skew_and_vix_contribute_to_the_score():
    """If this fails, the 'Skew + VIX only' copy is wrong; update the label with the engine."""
    # Skew and VIX are live here, so the score is non-zero and the test is not vacuous.
    # Hand check: skew +0.03 > 0.015 -> +1.0 * 1.5; VIX 11 < 12 -> +1.0 * 1.0; total 2.5.
    live = {"skew_25d": 0.03, "india_vix": {"last": 11.0}}
    bare = compute_directional_bias(
        spot=24000.0, call_wall=24500, put_wall=23500, max_pain=24100, pcr=1.1,
        call_doi=5_000.0, put_doi=-2_000.0, pcr_15m_ago=1.0, **live,
    )
    moved = compute_directional_bias(
        spot=24000.0, call_wall=24300, put_wall=23100, max_pain=23700, pcr=0.6,
        call_doi=-9_000.0, put_doi=40_000.0, pcr_15m_ago=1.4,
        oi_strikes=[{"call_doi": 0.0, "put_doi": 500.0}], **live,
    )
    assert bare.score == moved.score == 2.5  # walls, max pain, PCR and OI moved; score did not
    contributing = {s.key for s in moved.signals if abs(s.contribution) > 0}
    assert contributing == {"s3_iv_skew", "s8_iv_rank"}


def test_label_is_shared_by_the_payload_and_both_front_ends():
    assert ws.BIAS_SCOPE_LABEL == "Skew + VIX only"
    assert "BIAS_SCOPE_LABEL" in inspect.getsource(ws._build_cockpit_data_sync)

    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    assert "Directional Bias (Skew + VIX only)" in html
    assert "Directional Bias (IOAS)</small>" not in html

    lite = (ROOT / "app/static/js/lite.js").read_text(encoding="utf-8")
    assert "Directional bias (skew + VIX only)" in lite
